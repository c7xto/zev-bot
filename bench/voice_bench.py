"""Voice-note transcription bench (zevbot): reproducible, data stays OUTSIDE git.

    python -m bench.voice_bench prepare  [--root DIR] [--per-set 12]
    python -m bench.voice_bench run      [--root DIR] --engine ENGINE [--chain CHAIN] [--sets a,b] [--conds x,y]
    python -m bench.voice_bench report   [--root DIR]

ROOT (default env ZEVBOT_VOICE_BENCH or ../zevbot-state/bench/voice) holds, none of it in git:
    datasets/fleurs/{en_us,ar_eg}/test.tar.gz + test.tsv      (Google FLEURS, CC-BY-4.0)
    datasets/casablanca_uae/*.parquet                          (UBC-NLP Casablanca, UAE = Gulf; CC-BY-NC-ND: eval only)
    datasets/demand/*_16k.zip                                  (DEMAND noise, CC-BY-4.0)
    models/<owner>__<name>/                                    (weights from the model owner's Hugging Face repo)
    private/*.ogg + private/*.txt                              (owner's own notes: scored, NEVER printed or logged)
    cases/                                                     (generated: clean 16 kHz wavs, Opus .ogg per condition, manifest.json)
    results/                                                   (transcripts cache, scores)

Pipeline per clip = what the bot does (zevbot.voice._default_loader decodes the Opus file to 16 kHz mono) followed by a
CHAIN of preprocessing (hp, norm, rnnoise, afftdn), the language policy (auto | restrict en/ar | forced) and the engine.

Conditions (all re-encoded to Opus mono ~16 kbps like WhatsApp): clean, snr10, snr0 (DEMAND noise), fast (x1.35),
low (-30 dB), far (room reverb + low-pass + distance + noise). Scores: WER, CER (Arabic-normalised), intent agreement
(zevbot router run on the transcript vs on the reference text), project-reference number hit, latency per 10 s, peak
VRAM (NVML, measured above the baseline taken before the model loads, Qwen stays loaded).
Untrusted data: audio is only decoded by ffmpeg / PyAV; archives are read with tarfile/zipfile member reads (no extract,
no code from a dataset is imported or run).
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import random
import re
import subprocess
import sys
import tarfile
import threading
import time
import unicodedata
import wave
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from zevbot import names  # noqa: E402

SR = 16000
HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_ROOT = Path(names.getenv("ZEVBOT_VOICE_BENCH") or (names.pick(REPO.parent, "state") / "bench" / "voice"))
CONDS = ("clean", "snr10", "snr0", "fast", "low", "far")
SETS = ("en", "ar_msa", "ar_gulf", "cmd_en", "mixed", "private")

# project vocabulary for hints (names only; taken from the bot's own docs/cases, never phone numbers)
HINT_PROMPT = ("Northgate Builders, Harbour View, Kestrel, Quillcell, Fernside Gardens, Tideway MEP, gate pass, submittal, "
               "shop drawing, material approval, method statement, HVP-PLAZA, SD, MAT, WIR, MIR, RFI, "
               "تصريح دخول, اعتماد, مراجعة")

COMMANDS = [  # (text spoken by the local TTS, gold intent). Intent agreement is vs the router on THIS text.
    ("I need a gate pass for the truck with plate A 1 2 3 4 5 Dubai, it is bringing cement and steel bars to the site.", "GATEPASS"),
    ("Please issue a gate pass for the flatbed carrying Quillcell rolls tomorrow morning.", "GATEPASS"),
    ("Gate pass for the tipper truck with sand, the driver arrives at nine.", "GATEPASS"),
    ("Fernside Gardens is delivering irrigation pipes today, make the gate pass for Harbour View security.", "GATEPASS"),
    ("What is the status of the Quillcell method statement submittal?", "DC_LOOKUP"),
    ("What is the status of HVP-PLAZA-MAT-LAN-NGB-KES-0016?", "DC_LOOKUP"),
    ("Did Kestrel return the material approval for the light fittings?", "DC_LOOKUP"),
    ("When did the consultant reply on shop drawing SD LAN 0043 revision 1?", "DC_LOOKUP"),
    ("Please send me the commented copy of HVP-PLAZA-SD-LAN-NGB-KES-0043.", "DC_LOOKUP"),
    ("Are there any open NCRs for the Tideway MEP works?", "DC_LOOKUP"),
    ("Approve 1 0 0 1.", "APPROVAL_COMMAND"),
    ("Yes, approve gate pass 1 0 0 2.", "APPROVAL_COMMAND"),
    ("Yes 1 0 0 3.", "APPROVAL_COMMAND"),
    ("Please sign the transmittal as resident engineer.", "CHAT"),
    ("Run sync now.", "CHAT"),
    ("Sync the document control log please.", "CHAT"),
]
# Arabic / mixed command texts: used only when an Arabic TTS voice is installed (see tts_ar); otherwise skipped.
COMMANDS_AR = [
    ("أحتاج تصريح دخول لشاحنة تحمل أسمنت وحديد إلى الموقع.", "GATEPASS"),
    ("وش وضع اعتماد الكويلسيل؟", "DC_LOOKUP"),
    ("وافق على التصريح رقم ١٠٠١.", "APPROVAL_COMMAND"),
    ("حدّث السجل الآن.", "CHAT"),
]


# ------------------------------------------------------------------ text scoring
_AR_DIAC = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_AR_DIG = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def norm_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower().translate(_AR_DIG)
    s = _AR_DIAC.sub("", s)
    s = s.translate(str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}))
    s = _PUNCT.sub(" ", s.replace("-", " "))
    return re.sub(r"\s+", " ", s).strip()


def _edit(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer_cer(ref: str, hyp: str) -> tuple[float, float, int, int]:
    """-> (wer, cer, ref_words, ref_chars) on normalised text. Counts are returned so sets can be pooled."""
    r, h = norm_text(ref), norm_text(hyp)
    rw, hw = r.split(), h.split()
    w = _edit(rw, hw) / max(1, len(rw))
    c = _edit(list(r.replace(" ", "")), list(h.replace(" ", ""))) / max(1, len(r.replace(" ", "")))
    return w, c, len(rw), len(r.replace(" ", ""))


def digits(s: str) -> str:
    return "".join(re.findall(r"\d", unicodedata.normalize("NFKC", s or "").translate(_AR_DIG)))


# ------------------------------------------------------------------ audio helpers
def ffmpeg(args: list[str], stdin: bytes | None = None, cwd=None, timeout: float = 120.0) -> bytes:
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", *args], input=stdin, capture_output=True, cwd=cwd,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"ffmpeg timed out after {timeout:.0f}s") from None
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[:300])
    return p.stdout


def to_f32(data: bytes, ext_hint: str = "") -> "np.ndarray":
    import numpy as np
    raw = ffmpeg(["-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", str(SR), "pipe:1"], data)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def write_wav(path: Path, x) -> None:
    import numpy as np
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def read_wav(path: Path):
    import numpy as np
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0


def opus_encode(x, out: Path, kbps: int = 16) -> None:
    """Encode like WhatsApp: mono Ogg/Opus, voip tuning, low bitrate."""
    import numpy as np
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
    out.write_bytes(ffmpeg(["-f", "s16le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0", "-c:a", "libopus", "-b:a", f"{kbps}k",
                            "-application", "voip", "-f", "ogg", "pipe:1"], pcm))


def mix_snr(x, noise, snr_db: float, rng):
    import numpy as np
    if len(noise) < len(x):
        noise = np.tile(noise, len(x) // len(noise) + 1)
    s = rng.randrange(0, len(noise) - len(x) + 1)
    n = noise[s:s + len(x)]
    px, pn = float(np.mean(x ** 2)) + 1e-9, float(np.mean(n ** 2)) + 1e-9
    return x + n * np.sqrt(px / (pn * 10 ** (snr_db / 10)))


def peak_norm(x, dbfs: float):
    import numpy as np
    return x * (10 ** (dbfs / 20) / (float(np.abs(x).max()) + 1e-9))


def degrade(x, cond: str, noise_bank: list, rng):
    import numpy as np
    from scipy import signal
    if cond == "clean":
        return x
    if cond in ("snr10", "snr0"):
        return mix_snr(x, rng.choice(noise_bank), 10 if cond == "snr10" else 0, rng)
    if cond == "fast":
        y = ffmpeg(["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0", "-filter:a", "atempo=1.35", "-f", "f32le",
                    "-ar", str(SR), "pipe:1"], x.astype(np.float32).tobytes())
        return np.frombuffer(y, dtype=np.float32)
    if cond == "low":
        return peak_norm(x, -26) + np.random.default_rng(rng.randrange(1 << 30)).normal(0, 4e-4, len(x)).astype(np.float32)
    if cond == "far":
        g = np.random.default_rng(rng.randrange(1 << 30))
        n = int(0.5 * SR)
        rir = g.normal(0, 1, n) * np.exp(-np.arange(n) / (0.12 * SR))
        rir[0] = 1.0
        rir /= np.abs(rir).sum() / 2
        y = signal.fftconvolve(x, rir)[:len(x)]
        b, a = signal.butter(4, 3400 / (SR / 2))
        y = peak_norm(signal.lfilter(b, a, y).astype(np.float32), -24)
        return mix_snr(y, rng.choice(noise_bank), 12, rng)
    raise ValueError(cond)


# ------------------------------------------------------------------ prepare
def load_noise(root: Path) -> list:
    out = []
    for z in sorted((root / "datasets" / "demand").glob("*_16k.zip")):
        try:
            with zipfile.ZipFile(z) as zf:
                names = sorted(n for n in zf.namelist() if n.lower().endswith("ch01.wav"))[:1]
                for n in names:
                    out.append(to_f32(zf.read(n)))
        except zipfile.BadZipFile:                     # a download still in progress
            print(f"skipping incomplete {z.name}")
    if not out:
        raise SystemExit("no DEMAND noise found under datasets/demand")
    return out


def fleurs_clips(root: Path, loc: str, n: int, rng) -> list[tuple[str, "np.ndarray", str]]:
    d = root / "datasets" / "fleurs" / loc
    rows = {}
    for line in (d / "test.tsv").read_text(encoding="utf-8").splitlines():
        p = line.split("\t")
        if len(p) >= 6:
            rows[p[1]] = (p[2], int(p[5]) / SR)           # file -> (raw transcription, seconds)
    ok = [f for f, (t, s) in rows.items() if 4 <= s <= 14]
    rng.shuffle(ok)
    pick = set(ok[:n])
    got = []
    with tarfile.open(d / "test.tar.gz") as tf:
        for m in tf:
            base = os.path.basename(m.name)
            if m.isfile() and base in pick:
                got.append((base, to_f32(tf.extractfile(m).read()), rows[base][0]))
            if len(got) >= n:
                break
    return got


def casablanca_clips(root: Path, n: int, rng) -> list:
    import pyarrow.parquet as pq
    out = []
    files = sorted((root / "datasets" / "casablanca_uae").glob("*.parquet"))
    for f in files:
        t = pq.read_table(f).to_pylist()
        for r in t:
            a = r.get("audio") or {}
            txt = r.get("transcription") or r.get("text") or r.get("sentence") or ""
            if a.get("bytes") and txt:
                try:
                    x = to_f32(a["bytes"])
                except Exception:
                    continue
                if 3 <= len(x) / SR <= 15:
                    out.append((hashlib.md5(a["bytes"]).hexdigest()[:10], x, txt))
        if len(out) > n * 4:
            break
    rng.shuffle(out)
    return out[:n]


def tts_en(text: str, voice: str) -> "np.ndarray":
    """Windows SAPI (local, offline). voice: 'David' or 'Zira'."""
    tmp = Path(os.environ.get("TEMP", ".")) / f"vb_tts_{os.getpid()}.wav"
    ps = ("Add-Type -AssemblyName System.Speech;$s=New-Object System.Speech.Synthesis.SpeechSynthesizer;"
          "$s.SelectVoice($env:VB_VOICE);$s.Rate=1;$s.SetOutputToWaveFile($env:VB_OUT);"
          "$s.Speak($env:VB_TEXT);$s.Dispose()")
    if voice not in ("David", "Zira"):
        raise ValueError("unknown SAPI voice")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, timeout=120,
                   env={**os.environ, "VB_TEXT": text, "VB_VOICE": f"Microsoft {voice} Desktop", "VB_OUT": str(tmp)})
    x = to_f32(tmp.read_bytes())
    tmp.unlink(missing_ok=True)
    return x


def prepare(root: Path, per_set: int, seed: int = 7, only_conds: tuple = ()) -> None:
    import numpy as np
    rng = random.Random(seed)
    cases = root / "cases"
    (cases / "clean").mkdir(parents=True, exist_ok=True)
    noise = load_noise(root)
    if only_conds:                                    # regenerate some conditions from the existing clean clips
        manifest = json.loads((cases / "manifest.json").read_text(encoding="utf-8"))
        pool = [read_wav(cases / "clean" / f"{m['id']}.wav") for m in manifest if m["set"] in ("en", "ar_msa")][-12:]
        for k in range(3):
            b = np.zeros(SR * 30, dtype=np.float32)
            for x in random.Random(k).sample(pool, 5):
                b[:min(len(b), len(x))] += x[:len(b)]
            noise.append(b)
        for c in only_conds:
            (cases / c).mkdir(exist_ok=True)
            for m in manifest:
                x = read_wav(cases / "clean" / f"{m['id']}.wav")
                opus_encode(degrade(x, c, noise, random.Random(f"{seed}:{m['id']}:{c}")), cases / c / f"{m['id']}.ogg")
        print(f"regenerated {only_conds}")
        return
    manifest: list[dict] = []

    def add(set_: str, cid: str, x, ref: str, gold: str | None = None):
        write_wav(cases / "clean" / f"{cid}.wav", x)
        manifest.append({"id": cid, "set": set_, "ref": ref, "gold": gold, "seconds": round(len(x) / SR, 2)})

    en = fleurs_clips(root, "en_us", per_set, rng)
    ar = fleurs_clips(root, "ar_eg", per_set, rng)
    pool = [x for _, x, _ in fleurs_clips(root, "en_us", 40, random.Random(99))[-12:] + fleurs_clips(root, "ar_eg", 40, random.Random(99))[-12:]]
    for k in range(3):                                           # babble noise: 5 overlapping talkers not used as test clips
        L = SR * 30
        b = np.zeros(L, dtype=np.float32)
        for x in random.Random(k).sample(pool, 5):
            b[:min(L, len(x))] += x[:L]
        noise.append(b)
    for b, x, t in en:
        add("en", "en_" + b[:-4], x, t)
    for b, x, t in ar:
        add("ar_msa", "arm_" + b[:-4], x, t)
    if (root / "datasets" / "casablanca_uae").exists():
        for h, x, t in casablanca_clips(root, per_set, rng):
            add("ar_gulf", "arg_" + h, x, t)
    for i in range(min(per_set, len(en), len(ar)) // 1):          # code-switch: an English clip then an Arabic clip
        if i >= per_set // 2 + 2:
            break
        gap = np.zeros(int(0.3 * SR), dtype=np.float32)
        (b1, x1, t1), (b2, x2, t2) = en[i], ar[i]
        add("mixed", f"mix_{i:02d}", np.concatenate([x1, gap, x2]), t1 + " " + t2)
    for i, (text, gold) in enumerate(COMMANDS):
        add("cmd_en", f"cmd_{i:02d}", tts_en(text, "David" if i % 2 == 0 else "Zira"), text, gold)
    for f in sorted((root / "private").glob("*.ogg")):             # private owner notes: clean file only, no ref in manifest
        x = to_f32(f.read_bytes())
        write_wav(cases / "clean" / f"private_{f.stem}.wav", x)
        ref = f.with_suffix(".txt")
        manifest.append({"id": f"private_{f.stem}", "set": "private", "ref": ref.read_text(encoding="utf-8") if ref.exists() else "",
                         "gold": None, "seconds": round(len(x) / SR, 2)})
    for c in CONDS:                                                # one Opus file per clip x condition
        d = cases / c
        d.mkdir(exist_ok=True)
        for m in manifest:
            x = read_wav(cases / "clean" / f"{m['id']}.wav")
            r = random.Random(f"{seed}:{m['id']}:{c}")
            opus_encode(degrade(x, c, noise, r), d / f"{m['id']}.ogg")
    (cases / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"prepared {len(manifest)} clips x {len(CONDS)} conditions under {cases}")


# ------------------------------------------------------------------ preprocessing chain
def chain_apply(x, chain: str, root: Path):
    """chain = '+'-joined: none | hp | norm | rnnoise | afftdn. Runs in ffmpeg on the decoded 16 kHz audio."""
    import numpy as np
    steps = [s for s in chain.split("+") if s and s != "none"]
    if not steps:
        return x
    flt = []
    for s in steps:
        if s == "hp":
            flt.append("highpass=f=80")
        elif s == "norm":
            flt.append("dynaudnorm=f=250:g=15:p=0.9:m=20")
        elif s == "rnnoise":
            flt.append("aresample=48000,arnndn=m=sh.rnnn,aresample=16000")             # relative to the cwd below: a drive letter breaks the filter syntax
        elif s == "afftdn":
            flt.append("afftdn=nr=12:nf=-30")
        else:
            raise ValueError(f"unknown chain step {s}")
    y = ffmpeg(["-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", "pipe:0", "-af", ",".join(flt), "-f", "f32le", "-ar", str(SR),
                "pipe:1"], x.astype(np.float32).tobytes(), cwd=root / "models" / "rnnoise")
    return np.frombuffer(y, dtype=np.float32)


# ------------------------------------------------------------------ engines
class VramProbe:
    """Peak GPU memory used (whole device, so Qwen counts) above the baseline taken at start()."""

    def __init__(self):
        self.peak = 0
        self.base = 0
        self._stop = threading.Event()
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nv, self._h = pynvml, pynvml.nvmlDeviceGetHandleByIndex(0)
        except Exception:
            self._nv = None

    def used(self) -> int:
        return self._nv.nvmlDeviceGetMemoryInfo(self._h).used // (1 << 20) if self._nv else 0

    def start(self):
        self.base = self.used()
        self.peak = self.base
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while not self._stop.is_set():
            self.peak = max(self.peak, self.used())
            time.sleep(0.05)

    def stop(self):
        self._stop.set()
        return {"base_mb": self.base, "peak_mb": self.peak, "delta_mb": self.peak - self.base}


class FWEngine:
    """faster-whisper. spec: fw:<model dir or name>:<device>:<compute>[:<lang policy>[:<hints>]]
    lang policy: auto | restrict (best of en/ar by detection) | ar | en ; hints: hint | nohint"""

    def __init__(self, spec: str, root: Path):
        p = spec.split(":", 1)[1] if spec.startswith("fw:") else spec
        parts = p.split("|")
        self.model_id, self.device, self.compute = parts[0], parts[1], parts[2]
        self.lang = parts[3] if len(parts) > 3 else "auto"
        self.hint = (parts[4] if len(parts) > 4 else "nohint") == "hint"
        self.vad = (parts[5] if len(parts) > 5 else "vad") == "vad"
        self.beam = int(parts[6]) if len(parts) > 6 else 1
        from faster_whisper import WhisperModel
        mp = root / "models" / self.model_id.replace("/", "__")
        path = str(mp) if mp.exists() else self.model_id
        if self.device == "cuda":
            _cuda_path()
        self.m = WhisperModel(path, device=self.device, compute_type=self.compute, local_files_only=True)

    def transcribe(self, audio) -> tuple[str, str]:
        lang = None
        if self.lang == "restrict":
            _, prob, allp = self.m.detect_language(audio, vad_filter=self.vad)
            d = dict(allp)
            lang = "ar" if d.get("ar", 0) > d.get("en", 0) else "en"
        elif self.lang in ("ar", "en"):
            lang = self.lang
        segs, info = self.m.transcribe(audio, beam_size=self.beam, language=lang, vad_filter=self.vad,
                                       condition_on_previous_text=False, temperature=0.0,
                                       initial_prompt=HINT_PROMPT if self.hint else None)
        return " ".join(s.text.strip() for s in segs).strip(), info.language


class QwenEngine:
    """Qwen3-ASR via the official qwen-asr package (transformers backend). spec: qwen:<model dir>|<device>[|<lang or auto>]"""

    def __init__(self, spec: str, root: Path):
        p = spec.split(":", 1)[1].split("|")
        self.model_id, self.device = p[0], p[1]
        self.lang = p[2] if len(p) > 2 else "auto"
        import torch
        from qwen_asr import Qwen3ASRModel
        mp = root / "models" / self.model_id.replace("/", "__")
        dtype = torch.bfloat16 if self.device == "cuda" else torch.float32
        self.m = Qwen3ASRModel.from_pretrained(str(mp), dtype=dtype, device_map=self.device, max_new_tokens=256)

    def transcribe(self, audio) -> tuple[str, str]:
        lang = None if self.lang == "auto" else {"ar": "Arabic", "en": "English"}[self.lang]
        r = self.m.transcribe(audio=(audio, SR), language=lang)[0]
        return r.text.strip(), str(getattr(r, "language", "") or "")


def _cuda_path():
    try:
        from zevbot.voice import _prepare_cuda, VoiceSettings
        _prepare_cuda(VoiceSettings(True, "ok"), lambda m: None)
    except Exception:
        pass


def make_engine(spec: str, root: Path):
    return QwenEngine(spec, root) if spec.startswith("qwen:") else FWEngine(spec, root)


# ------------------------------------------------------------------ run
def _router():
    sys.path.insert(0, str(REPO))
    from bench.router import load_router
    return load_router("v2")


def _label(cache: dict, rt, text: str) -> str:
    if text not in cache:
        cache[text] = rt.classify(text, [], {}).get("intent", "CHAT")
    return cache[text]


def run(root: Path, engine_spec: str, chain: str, sets: list[str], conds: list[str], tag: str, limit: int = 0) -> None:
    sys.path.insert(0, str(REPO))
    from zevbot.voice import _default_loader
    manifest = json.loads((root / "cases" / "manifest.json").read_text(encoding="utf-8"))
    items = [m for m in manifest if m["set"] in sets]
    if limit:
        by: dict[str, int] = {}
        keep = []
        for m in items:
            by[m["set"]] = by.get(m["set"], 0) + 1
            if by[m["set"]] <= limit:
                keep.append(m)
        items = keep
    out = root / "results" / f"{tag}.jsonl"
    done = set()
    if out.exists():
        lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x.strip()]
        keep = [r for r in lines if not r.get("err") and not r.get("meta")]        # failed clips (OOM...) are retried
        if len(keep) != len(lines):
            out.write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in keep), encoding="utf-8")
        done = {(r["id"], r["cond"]) for r in keep}
    probe = VramProbe()
    probe.start()
    t0 = time.time()
    eng = make_engine(engine_spec, root)
    load_s = time.time() - t0
    # warm-up (CUDA kernels, first-call costs) on a short clean clip so latency excludes them
    eng.transcribe(read_wav(root / "cases" / "clean" / f"{items[0]['id']}.wav")[:SR * 3])
    with out.open("a", encoding="utf-8") as fh:
        for cond in conds:
            for m in items:
                if (m["id"], cond) in done:
                    continue
                path = root / "cases" / cond / f"{m['id']}.ogg"
                audio, secs = _default_loader(path)
                t = time.time()
                try:
                    audio = chain_apply(audio, chain, root)
                except RuntimeError:                      # a filter that fails on a clip: the bot would use the raw audio
                    pass
                pre_s = time.time() - t
                t = time.time()
                try:
                    text, lang = eng.transcribe(audio)
                    err = ""
                except Exception as e:                       # one bad clip must not stop the run
                    text, lang, err = "", "", type(e).__name__
                dt = time.time() - t
                rec = {"id": m["id"], "set": m["set"], "cond": cond, "secs": round(secs, 2), "lat_s": round(dt + pre_s, 3),
                       "lang": lang, "err": err, "text": text if m["set"] != "private" else ""}
                if m["set"] == "private":                    # the words stay in private/hyp (outside git), never in results
                    hd = root / "private" / "hyp"
                    hd.mkdir(parents=True, exist_ok=True)
                    (hd / f"{tag}__{cond}.txt").write_text(text, encoding="utf-8")
                    rec.update({"private_scored": True, "wer": None, "cer": None, "nw": 0, "nc": 0,
                                "n_hyp_words": len(norm_text(text).split()), "hyp_chars": len(text)})
                else:
                    w, c, nw, nc = wer_cer(m["ref"], text)
                    rec.update({"wer": w, "cer": c, "nw": nw, "nc": nc})
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                fh.flush()
    v = probe.stop()
    meta = {"meta": True, "engine": engine_spec, "chain": chain, "load_s": round(load_s, 1), **v}
    with out.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(meta) + "\n")
    print(f"{tag}: done  load {load_s:.1f}s  vram +{v['delta_mb']} MB (peak {v['peak_mb']} MB)")


def conf_run(root: Path, engine: str, tag: str, conds: list[str], sets: list[str]) -> None:
    """Per clip: the confidence the BOT would see (zevbot.voice.Transcriber, the real engine and chain), the transcript's WER and,
    for commands, whether the router reads the same intent as for the reference. -> results/conf_<tag>.jsonl. The private
    note is skipped (no reference, never stored)."""
    sys.path.insert(0, str(REPO))
    from zevbot import voice as VC
    from zevbot.media import media_settings
    manifest = [m for m in json.loads((root / "cases" / "manifest.json").read_text(encoding="utf-8"))
                if m["set"] in sets and m["set"] != "private"]
    media = media_settings({"media": {"enabled": True}, "paths": {"work_dir": str(REPO.parent / "voice-bench-work")}})
    cfg = {"voice": {"enabled": True, "engine": engine, "idle_unload_s": 86400, "max_seconds": 120, "time_budget_s": 120,
                     "turbo_model": str(root / "models" / "deepdml__faster-whisper-large-v3-turbo-ct2")}}
    t = VC.Transcriber(VC.voice_settings(cfg, media), log=lambda m: None)
    rt, cache = _router(), {}
    out = root / "results" / f"conf_{tag}.jsonl"
    done = set()
    if out.exists():
        done = {(r["id"], r["cond"]) for r in map(json.loads, out.read_text(encoding="utf-8").splitlines())}
    with out.open("a", encoding="utf-8") as fh:
        for cond in conds:
            for m in manifest:
                if (m["id"], cond) in done:
                    continue
                try:
                    r = t.transcribe(root / "cases" / cond / f"{m['id']}.ogg")
                except Exception as e:
                    continue
                w, c, nw, nc = wer_cer(m["ref"], r.text)
                intent_ok = None
                if m["set"] == "cmd_en":
                    intent_ok = _label(cache, rt, r.text) == _label(cache, rt, m["ref"])
                fh.write(json.dumps({"id": m["id"], "set": m["set"], "cond": cond, "conf": round(r.confidence, 4),
                                     "engine": r.engine or "plain", "lang": r.language, "wer": round(w, 4),
                                     "intent_ok": intent_ok}) + "\n")
                fh.flush()
    t.unload()
    print(f"conf {tag}: done")


def conf_report(root: Path, small: str = "small", turbo: str = "turbo") -> None:
    """Right vs wrong transcripts by confidence. WRONG = WER > 30 % (a command also when the router's intent changed).
    For each engine: median confidence of right and of wrong transcripts, and for a few bars the share of WRONG ones
    caught (confidence below the bar) and of RIGHT ones needlessly asked (false alarms)."""
    def load(tag):
        f = root / "results" / f"conf_{tag}.jsonl"
        return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()] if f.exists() else []

    def wrong(r):
        return r["wer"] > 0.30 or r["intent_ok"] is False
    for tag in (small, turbo):
        rs = [r for r in load(tag) if r["set"] != "mixed"]
        if not rs:
            continue
        right = sorted(r["conf"] for r in rs if not wrong(r))
        bad = sorted(r["conf"] for r in rs if wrong(r))
        med = lambda a: a[len(a) // 2] if a else float("nan")
        print(f"{tag}: n={len(rs)} right={len(right)} (median conf {med(right):.2f}) wrong={len(bad)} (median conf {med(bad):.2f}); "
              f"engines {sorted({r['engine'] for r in rs})}")
        print("  bar   caught-wrong%  false-alarm%")
        for bar in (0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.75, 0.80):
            c = 100 * sum(x < bar for x in bad) / max(1, len(bad))
            f = 100 * sum(x < bar for x in right) / max(1, len(right))
            print(f"  {bar:.2f}  {c:6.1f}         {f:6.1f}")


def _intent_score(root: Path, rec: dict, ref: str, rt, cache) -> tuple[bool, bool]:
    ref_i, hyp_i = _label(cache, rt, ref), _label(cache, rt, rec["text"])
    return ref_i == hyp_i, digits(ref) != "" and digits(ref) in digits(rec["text"])


# ------------------------------------------------------------------ report
def report(root: Path) -> None:
    manifest = {m["id"]: m for m in json.loads((root / "cases" / "manifest.json").read_text(encoding="utf-8"))}
    rt, cache = _router(), {}
    rows = []
    for f in sorted((root / "results").glob("*.jsonl")):
        recs = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
        meta = next((r for r in recs if r.get("meta")), {})
        data = [r for r in recs if not r.get("meta")]
        if not data:
            continue
        groups: dict[tuple, list] = {}
        for r in data:
            groups.setdefault((r["set"], r["cond"]), []).append(r)
        for (s, c), rs in groups.items():
            if s == "private":
                continue
            nw, nc = sum(r["nw"] for r in rs) or 1, sum(r["nc"] for r in rs) or 1
            wer = sum((r["wer"] or 0) * r["nw"] for r in rs) / nw
            cer = sum((r["cer"] or 0) * r["nc"] for r in rs) / nc
            intent = num = None
            if s == "cmd_en":
                ok = [_intent_score(root, r, manifest[r["id"]]["ref"], rt, cache) for r in rs]
                intent = sum(a for a, _ in ok) / len(ok)
                num = sum(b for _, b in ok if True) / max(1, sum(1 for r in rs if digits(manifest[r["id"]]["ref"])))
            lat = sum(r["lat_s"] for r in rs) / max(1e-9, sum(r["secs"] for r in rs)) * 10
            rows.append({"run": f.stem, "set": s, "cond": c, "n": len(rs), "wer": round(wer * 100, 1), "cer": round(cer * 100, 1),
                         "intent": None if intent is None else round(intent * 100), "num": None if num is None else round(num * 100),
                         "lat10": round(lat, 2), "vram": meta.get("delta_mb"), "load_s": meta.get("load_s")})
    rows += private_rows(root, rt, cache)
    (root / "results" / "scores.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print("run | set | cond | n | WER% | CER% | intent% | refnum% | s/10s | VRAM+MB | (private: words/s, agree%, intent)")
    for r in rows:
        print(" | ".join(str(r.get(k)) for k in ("run", "set", "cond", "n", "wer", "cer", "intent", "num", "lat10", "vram", "words_per_s", "agree_consensus", "router_intent") if r.get(k) is not None or k in ("wer",)))


def private_rows(root: Path, rt, cache) -> list[dict]:
    """The owner's private note has no reference text, so only NUMBERS that need none are reported: speech rate (words per
    second of audio; a scrambled / truncated result is far below the consensus), agreement with the consensus transcript
    (the longest hypothesis over all runs of the same condition; 1 - WER of the run against it), the router's intent, and
    the language Whisper-family models detected. No word of the note is printed or stored in results."""
    hd = root / "private" / "hyp"
    if not hd.exists():
        return []
    secs = {m["id"]: m["seconds"] for m in json.loads((root / "cases" / "manifest.json").read_text(encoding="utf-8")) if m["set"] == "private"}
    sec = sum(secs.values()) or 1
    by_cond: dict[str, dict[str, str]] = {}
    for f in hd.glob("*__*.txt"):
        tag, cond = f.stem.rsplit("__", 1)
        by_cond.setdefault(cond, {})[tag] = f.read_text(encoding="utf-8")
    rows = []
    for cond, d in by_cond.items():
        cons = max(d.values(), key=lambda t: len(norm_text(t).split()))
        for tag, text in d.items():
            n = len(norm_text(text).split())
            agree = 1 - wer_cer(cons, text)[0] if cons.strip() else 0
            rows.append({"run": tag, "set": "private", "cond": cond, "n": 1, "wer": None, "cer": None,
                         "intent": None, "num": None, "lat10": None, "vram": None, "words_per_s": round(n / sec, 2),
                         "agree_consensus": round(max(0.0, agree) * 100), "router_intent": _label(cache, rt, text) if text.strip() else "EMPTY"})
    return rows


def summary(root: Path) -> None:
    """Compact table: per run, WER% pooled per set on CLEAN and over the HARD conditions
    (snr0, low, far); intent% (cmd_en) and the latency / VRAM."""
    rows = json.loads((root / "results" / "scores.json").read_text(encoding="utf-8"))
    easy, hard = ("clean",), ("snr0", "low", "far")
    runs = sorted({r["run"] for r in rows if r["set"] != "private"})
    sets = ("en", "ar_msa", "ar_gulf", "mixed", "cmd_en")

    def pool(run, s, conds, key):
        rs = [r for r in rows if r["run"] == run and r["set"] == s and r["cond"] in conds and r.get(key) is not None]
        return round(sum(r[key] * r["n"] for r in rs) / max(1, sum(r["n"] for r in rs)), 1) if rs else None
    hdr = ["run"] + [f"{s}:easy/hard" for s in sets[:4]] + ["cmd WER e/h", "intent e/h", "s/10s", "VRAM"]
    print(" | ".join(hdr))
    for run in runs:
        cells = [run]
        for s in sets[:4]:
            cells.append(f"{pool(run, s, easy, 'wer')}/{pool(run, s, hard, 'wer')}")
        cells.append(f"{pool(run, 'cmd_en', easy, 'wer')}/{pool(run, 'cmd_en', hard, 'wer')}")
        cells.append(f"{pool(run, 'cmd_en', easy, 'intent')}/{pool(run, 'cmd_en', hard, 'intent')}")
        lat = [r["lat10"] for r in rows if r["run"] == run and r.get("lat10")]
        vr = next((r["vram"] for r in rows if r["run"] == run and r.get("vram")), None)
        cells += [str(round(sum(lat) / len(lat), 2)) if lat else "-", str(vr)]
        print(" | ".join(cells))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["prepare", "run", "report", "summary", "conf", "confreport"])
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--per-set", type=int, default=12)
    ap.add_argument("--engine", help="fw:<model>|<device>|<compute>[|auto|restrict|ar|en[|hint|nohint[|vad|novad[|beam]]]] or qwen:<model>|<device>[|lang]")
    ap.add_argument("--chain", default="none")
    ap.add_argument("--sets", default=",".join(SETS))
    ap.add_argument("--conds", default=",".join(CONDS))
    ap.add_argument("--tag", default="")
    ap.add_argument("--limit", type=int, default=0, help="max clips per set (quick runs)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    if a.cmd == "prepare":
        prepare(root, a.per_set, only_conds=tuple(c for c in a.conds.split(",") if a.sets == ",".join(SETS) and a.conds != ",".join(CONDS)))
    elif a.cmd == "run":
        tag = a.tag or re.sub(r"[^A-Za-z0-9_.+-]+", "_", f"{a.engine}__{a.chain}")
        run(root, a.engine, a.chain, a.sets.split(","), a.conds.split(","), tag, a.limit)
    elif a.cmd == "summary":
        summary(root)
    elif a.cmd == "conf":
        conf_run(root, a.engine or "faster-whisper", a.tag or "small", a.conds.split(","), a.sets.split(","))
    elif a.cmd == "confreport":
        conf_report(root)
    else:
        report(root)


if __name__ == "__main__":
    main()
