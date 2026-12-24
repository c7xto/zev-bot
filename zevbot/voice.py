"""Voice notes: a WhatsApp voice note becomes the text the sender would have typed (docs/VOICE.md).

The pilot turns the note into an ordinary text event BEFORE routing, so the router, the permissions and the file /
DC / gate pass paths see exactly what a typed message would have been. Nothing here sends or routes anything.

  bridge audio  ->  zevbot.media.MediaStore.fetch (POST /api/download_bytes: the bridge downloads and decrypts)
                ->  duration from the Ogg/Opus header (over voice.max_seconds: refused before any decoding)
                ->  faster-whisper, local, ONE transcription at a time, with a time budget
                ->  text  |  a low-confidence card ("I heard ... reply yes")  |  a "please type it" card
                ->  the audio file is deleted whatever happened

The model is loaded on first use, stays warm, and is unloaded after voice.idle_unload_s without a note, so the GPU is
free for a local LLM. CUDA first (float16), CPU int8 when CUDA is missing or fails. No network: a model that is not
in the local cache is an error unless voice.allow_download is true. The transcript is never logged; it lives only in
the job's text event and, for a low-confidence note, in a small proposal file in the state folder (15 minutes).
"""
from __future__ import annotations

import gc
import math
import os
import re
import shutil
import struct
import subprocess
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import names
from zevbot import profile as P
from zevbot import transmittals as TX
from zevbot.media import MediaSettings

SAMPLE_RATE = 16000
OPUS_RATE = 48000
ENGINES = ("faster-whisper", "whisper-turbo")
TURBO_DIR_NAME = "deepdml__faster-whisper-large-v3-turbo-ct2"
DEFAULT_TURBO_MODEL = str(names.pick(Path(__file__).resolve().parents[2], "state") / "bench" / "voice" / "models" / TURBO_DIR_NAME)
# (only the fallback when no state directory is configured: voice_settings builds it from the folder that holds paths.work_dir)
# English project vocabulary only: a hint that mixed in Arabic words made Arabic transcripts far worse (bench, 23 Nov)
DEFAULT_HINT = P.get_str("voice.hint")
RESTRICT_LANGS = ("en", "ar")
LANG_PLAUSIBLE = 0.2                  # p(en) + p(ar) at least this, or one of them in the top two, to force a language
DEFAULTS = {"model": "small", "device": "auto", "compute_type": "auto", "max_seconds": 180, "max_bytes": 5 << 20,
            "time_budget_s": 45, "idle_unload_s": 300, "min_confidence": 0.25, "desk_min_confidence": 0.45,
            "turbo_beam": 5, "min_free_vram_mb": 1700,
            "turbo_min_confidence": 0.45, "turbo_desk_min_confidence": 0.60}
ICON_VOICE = "\U0001F399️"            # the studio microphone, as the owner wrote it
ICON_HEARD, ICON_NOTE_ROW = "\U0001F4AC", "ℹ️"
PROPOSAL_TTL_S = 15 * 60
STUCK_DISABLE_BUDGETS = 5              # an abandoned transcription still running after this many time budgets never returns:
                                       # voice is disabled until restart (a slow one that finishes earlier is forgiven)
CPU_SECONDS_PER_AUDIO_SECOND = 0.5     # extra budget per second of audio on the CPU (measured: about 0.3 s)
HEARD_MAX_CHARS = 300
_MODEL_NAME = re.compile(r"^[A-Za-z0-9_./\\:-]{1,200}$")
_MODEL_PATH = re.compile(r"^[A-Za-z0-9_./\\: -]{1,240}$")          # a folder: spaces allowed
_LANG = re.compile(r"^[a-z]{2,3}$")


# ---------- settings ----------
@dataclass(frozen=True)
class VoiceSettings:
    enabled: bool
    reason: str
    model: str = DEFAULTS["model"]
    device: str = "auto"                     # auto | cuda | cpu
    compute_type: str = "auto"               # auto: float16 on CUDA, int8 on CPU
    max_seconds: float = DEFAULTS["max_seconds"]
    max_bytes: int = DEFAULTS["max_bytes"]
    time_budget_s: float = DEFAULTS["time_budget_s"]
    idle_unload_s: float = DEFAULTS["idle_unload_s"]
    min_confidence: float = DEFAULTS["min_confidence"]
    desk_min_confidence: float = DEFAULTS["desk_min_confidence"]   # the higher bar for desks that WRITE state
    language: str | None = None              # None = detect (English, Arabic or mixed)
    beam_size: int = 1
    allow_download: bool = False
    cuda_dll_dirs: tuple = field(default_factory=tuple)
    # whisper-turbo engine (voice.engine): large-v3-turbo on the GPU (int8_float16) with a processing chain, and the
    # plain `model` (small) on the CPU as the automatic fallback. The default engine is the old one.
    engine: str = "faster-whisper"
    turbo_model: str = DEFAULT_TURBO_MODEL    # a local folder, never downloaded at run time
    turbo_beam: int = DEFAULTS["turbo_beam"]
    normalize: bool = True                    # ffmpeg dynaudnorm before the model (raw audio when it fails)
    restrict_language: bool = True            # detect, then force the better of English / Arabic
    hint: str = DEFAULT_HINT                  # initial prompt, used ONLY when the language is English; "" = none
    min_free_vram_mb: float = DEFAULTS["min_free_vram_mb"]   # less free GPU memory than this: this note runs on the fallback
    # the turbo chain (beam 5, forced language, hint) raises avg_logprob, so its confidence has its OWN bars: measured 24 Nov on
    # 312 bench clips, small @0.25/0.45 caught 11 % / 39 % of wrong transcripts; turbo @0.45/0.60 catches 12 % / 43 % (bench conf)
    turbo_min_confidence: float = DEFAULTS["turbo_min_confidence"]
    turbo_desk_min_confidence: float = DEFAULTS["turbo_desk_min_confidence"]
    rejected: tuple = field(default_factory=tuple)     # names of settings that were refused (logged, never the values)

    def min_conf(self, engine: str = "") -> float:
        return self.turbo_min_confidence if engine == "turbo" else self.min_confidence

    def desk_min_conf(self, engine: str = "") -> float:
        return self.turbo_desk_min_confidence if engine == "turbo" else self.desk_min_confidence


def _num(v: dict, key: str, lo: float, hi: float) -> float:
    try:
        x = float(v.get(key, DEFAULTS[key]))
    except (TypeError, ValueError):
        return float(DEFAULTS[key])
    return min(hi, max(lo, x)) if x == x else float(DEFAULTS[key])


def voice_settings(cfg: dict, media: MediaSettings) -> VoiceSettings:
    """Voice is OFF unless config has voice.enabled true AND media is on (the audio comes through the media store)."""
    v = cfg.get("voice") if isinstance(cfg.get("voice"), dict) else {}
    model = v.get("model") if isinstance(v.get("model"), str) and _MODEL_NAME.match(v.get("model")) else DEFAULTS["model"]
    device = str(v.get("device") or "auto").lower()
    ctype = str(v.get("compute_type") or "auto").lower()
    lang = str(v.get("language") or "").lower()
    dirs = tuple(str(d) for d in (v.get("cuda_dll_dirs") or []) if isinstance(d, str) and d.strip())
    try:
        beam = min(5, max(1, int(v.get("beam_size", 1))))
    except (TypeError, ValueError):
        beam = 1
    engine = str(v.get("engine") or "faster-whisper").lower()
    rejected = []
    if v.get("model") is not None and model == DEFAULTS["model"] and v.get("model") != DEFAULTS["model"]:
        rejected.append("voice.model")
    if v.get("engine") is not None and engine not in ENGINES:
        rejected.append("voice.engine")
    state_default = DEFAULT_TURBO_MODEL
    if getattr(media, "work_dir", None):                 # the models live beside the work folder, in the state directory
        state_default = str(Path(media.work_dir).parent / "bench" / "voice" / "models" / TURBO_DIR_NAME)
    tm = v.get("turbo_model")
    if tm is not None and not (isinstance(tm, str) and _MODEL_PATH.match(tm)):
        rejected.append("voice.turbo_model")
    try:
        tbeam = min(8, max(1, int(v.get("turbo_beam", DEFAULTS["turbo_beam"]))))
    except (TypeError, ValueError):
        tbeam = DEFAULTS["turbo_beam"]
    hint = v.get("hint")
    base = dict(
        engine=engine if engine in ENGINES else "faster-whisper",
        turbo_model=tm if isinstance(tm, str) and _MODEL_PATH.match(tm) else state_default,
        turbo_min_confidence=_num(v, "turbo_min_confidence", 0, 1),
        turbo_desk_min_confidence=_num(v, "turbo_desk_min_confidence", 0, 1), rejected=tuple(rejected),
        turbo_beam=tbeam, normalize=v.get("normalize") is not False, restrict_language=v.get("restrict_language") is not False,
        hint=hint.strip()[:400] if isinstance(hint, str) else DEFAULT_HINT,
        min_free_vram_mb=_num(v, "min_free_vram_mb", 0, 6000),
        model=model, device=device if device in ("auto", "cuda", "cpu") else "auto",
        compute_type=ctype if re.match(r"^[a-z0-9_]{2,20}$", ctype) else "auto",
        max_seconds=_num(v, "max_seconds", 5, 600), time_budget_s=_num(v, "time_budget_s", 5, 300),
        idle_unload_s=_num(v, "idle_unload_s", 0, 86400), min_confidence=_num(v, "min_confidence", 0, 1),
        desk_min_confidence=_num(v, "desk_min_confidence", 0, 1),
        max_bytes=int(_num(v, "max_bytes", 16 << 10, 16 << 20)), language=lang if _LANG.match(lang) else None,
        beam_size=beam, allow_download=v.get("allow_download") is True, cuda_dll_dirs=dirs)
    base["max_bytes"] = min(base["max_bytes"], int(media.max_bytes.get("audio", base["max_bytes"]) or 0) or base["max_bytes"])
    if v.get("enabled") is not True:
        return VoiceSettings(False, "voice_disabled", **base)
    if not media.enabled:
        return VoiceSettings(False, "media_disabled", **base)
    return VoiceSettings(True, "ok", **base)


# ---------- audio header ----------
def ogg_opus_seconds(data: bytes) -> float | None:
    """Duration of an Ogg/Opus file from its headers alone (pre-skip from OpusHead, granule position of the last page,
    48 kHz), without decoding. None when it is not Ogg/Opus or the end of the stream cannot be read: such a file is
    refused (WhatsApp voice notes are always Ogg/Opus)."""
    if data[:4] != b"OggS":
        return None
    i = data.find(b"OpusHead", 0, 512)
    if i < 0 or i + 12 > len(data):
        return None
    pre_skip = struct.unpack_from("<H", data, i + 10)[0]
    j = len(data)
    for _ in range(16):                        # a payload may hold the bytes "OggS": step back to a real page header
        j = data.rfind(b"OggS", 0, j)
        if j < 0 or j + 14 > len(data):
            return None
        if data[j + 4] == 0:
            granule = struct.unpack_from("<q", data, j + 6)[0]
            if granule >= 0:
                return max(0.0, (granule - pre_skip) / OPUS_RATE)
    return None


# ---------- the model ----------
class VoiceError(Exception):
    """reason: too_long | busy | timeout | failed | unreadable | model_missing"""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str
    language_probability: float
    confidence: float            # exp(duration-weighted average log-probability), 0..1
    duration_s: float
    speech: bool                 # False: the voice-activity filter / no-speech score found no speech
    engine: str = ""             # "turbo" when the large-v3-turbo chain produced it (its own confidence bars apply)


def _site_dirs() -> list[str]:
    try:
        import site
        return [*site.getsitepackages(), site.getusersitepackages()]
    except Exception:
        return []


def _cuda_dirs(extra=(), site_dirs=None, local=None) -> list[str]:
    """Folders that may hold cublas64_12.dll (ctranslate2 needs CUDA 12 cuBLAS), in a FIXED order: the config list
    (absolute folders only), the pip `nvidia-cublas-cu12` package in the interpreter's site-packages, then the Ollama
    install. Only folders that really hold the DLL are returned. Nothing from sys.path or the environment's PATH."""
    cands = [Path(d) for d in extra if Path(d).is_absolute()]
    for base in (_site_dirs() if site_dirs is None else site_dirs):
        cands.append(Path(base) / "nvidia" / "cublas" / "bin")
    local = os.environ.get("LOCALAPPDATA") if local is None else local
    if local:
        for sub in ("cuda_v12", "cuda_v13"):
            cands.append(Path(local) / "Programs" / "Ollama" / "lib" / "ollama" / sub)
    out = []
    for c in cands:
        try:
            if (c / "cublas64_12.dll").is_file() and str(c) not in out:
                out.append(str(c))
        except OSError:
            continue
    return out[:1]


def _prepare_cuda(settings: VoiceSettings, log) -> str | None:
    """Make cublas64_12.dll findable. os.add_dll_directory is tried first (the safe, per-process way), and the folder
    is also put on PATH because ctranslate2 loads cuBLAS late with a plain LoadLibrary, which only reads PATH (tested
    on this PC: add_dll_directory alone is not enough). Logs which folder was chosen (a path, never message content)."""
    dirs = _cuda_dirs(settings.cuda_dll_dirs)
    if not dirs:
        log("voice: no cuBLAS folder found, CUDA may fail and fall back to the CPU")
        return None
    d = dirs[0]
    try:
        os.add_dll_directory(d)
    except (OSError, AttributeError):
        pass
    if d not in os.environ.get("PATH", "").split(os.pathsep):
        os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
    log(f"voice: cuBLAS folder {d}")
    return d


def _default_factory(settings: VoiceSettings, device: str, compute_type: str, log=None):
    if device == "cuda":
        _prepare_cuda(settings, log or (lambda m: None))
    from faster_whisper import WhisperModel
    return WhisperModel(settings.model, device=device, compute_type=compute_type,
                        local_files_only=not settings.allow_download)


def _default_vram_free_mb() -> float | None:
    """Free memory of GPU 0 in MiB (NVML), None when it cannot be read (then the model simply tries to load)."""
    try:
        import pynvml
        pynvml.nvmlInit()
        try:
            return pynvml.nvmlDeviceGetMemoryInfo(pynvml.nvmlDeviceGetHandleByIndex(0)).free / (1 << 20)
        finally:
            pynvml.nvmlShutdown()
    except Exception:
        return None


def normalize_audio(audio, timeout: float = 15.0):
    """Loudness-normalise 16 kHz mono float32 samples with ffmpeg dynaudnorm (a quiet or far-away voice note is
    otherwise dropped by the voice-activity filter: bench, 23 Nov). ANY problem (no ffmpeg, a failing filter, a timeout,
    odd output) returns the audio unchanged."""
    try:
        import numpy as np
        exe = shutil.which("ffmpeg")
        if not exe:
            return audio
        raw = np.asarray(audio, dtype=np.float32).tobytes()
        p = subprocess.run([exe, "-hide_banner", "-loglevel", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1",
                            "-i", "pipe:0", "-af", "dynaudnorm=f=250:g=15:p=0.9:m=20", "-f", "f32le", "-ar", str(SAMPLE_RATE),
                            "pipe:1"], input=raw, capture_output=True, timeout=timeout)
        if p.returncode != 0 or not p.stdout:
            return audio
        out = np.frombuffer(p.stdout, dtype=np.float32)
        return out if len(out) > 0 and bool(np.isfinite(out).all()) else audio
    except Exception:
        return audio


def _default_cuda_count() -> int:
    try:
        import ctranslate2
        return int(ctranslate2.get_cuda_device_count())
    except Exception:
        return 0


def _default_loader(path, max_samples: int | None = None):
    """-> (16 kHz mono float32 samples, seconds). Decodes with PyAV and STOPS at max_samples: VoiceError('too_long')
    as soon as the decoded audio is longer than that, so a forged Ogg header cannot make the bot decode hours of audio.
    VoiceError('unreadable') for a file that does not decode."""
    import numpy as np
    chunks, total = [], 0
    try:
        import av
        resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        with av.open(str(path), mode="r", metadata_errors="ignore") as container:
            def take(frames):
                nonlocal total
                for fr in (frames if isinstance(frames, list) else [frames]):
                    if fr is None:
                        continue
                    arr = fr.to_ndarray().reshape(-1)
                    total += len(arr)
                    if max_samples is not None and total > max_samples:
                        raise VoiceError("too_long")
                    chunks.append(arr)
            for frame in container.decode(audio=0):
                take(resampler.resample(frame))
            take(resampler.resample(None))
    except VoiceError:
        raise
    except Exception:
        raise VoiceError("unreadable") from None
    audio = (np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.int16)).astype(np.float32) / 32768.0
    return audio, len(audio) / SAMPLE_RATE


class Transcriber:
    """faster-whisper behind a lock. One transcription at a time; the model is loaded on first use, kept warm and
    unloaded by maybe_unload() once it has been idle for settings.idle_unload_s (a daemon timer calls it; the
    pilot's tick calls it too). factory / cuda_count / loader / clock are injectable for the tests."""

    def __init__(self, settings: VoiceSettings, factory=None, cuda_count=None, loader=None, clock=time.monotonic,
                 auto_unload: bool = True, log=None, vram_free=None, normalizer=None):
        self.s = settings
        self._factory = factory or (lambda st, dev, ct: _default_factory(st, dev, ct, self._log))
        self._cuda_count = cuda_count or _default_cuda_count
        self._loader = loader or _default_loader
        self._clock = clock
        self._auto = auto_unload
        self._log = log or (lambda msg: None)
        for name in getattr(settings, "rejected", ()):
            self._log(f"voice: setting {name} was refused (unsupported characters or value), using the default")
        self._lock = threading.Lock()
        self._model = None
        self._device = ""
        self._compute = ""
        self._cpu_only = settings.device == "cpu"
        self._turbo = settings.engine == "whisper-turbo"
        self._fb_retried = False               # the one re-check of the turbo engine after an idle unload
        self._fb = False                       # the turbo engine failed (load / CUDA / run error): `model` on the CPU for good
        self._low_vram = False                 # not enough free GPU memory right now: the fallback, until the next unload
        self._loaded_turbo = False
        self._vram_free = vram_free or _default_vram_free_mb
        self._normalizer = normalizer or normalize_audio
        self._abandoned: list[threading.Thread] = []   # hung transcription threads that cannot be interrupted
        self._disabled = False
        self._last_used = 0.0
        self._timer: threading.Timer | None = None
        self.loads = 0                         # how many times the model was (re)loaded: the tests and the log

    # -- state --
    @property
    def loaded(self) -> bool:
        return self._model is not None

    @property
    def device(self) -> str:
        return self._device

    @property
    def stuck(self) -> int:
        """How many abandoned transcriptions are still running (the finished ones are forgotten here)."""
        self._abandoned = [t for t in self._abandoned if t.is_alive()]
        return len(self._abandoned)

    def _stuck_too_long(self) -> bool:
        """An abandoned transcription is still running STUCK_DISABLE_BUDGETS time budgets after it was abandoned: it
        will never return (a merely slow one has finished by then and is forgotten by `stuck`)."""
        now, limit = self._clock(), STUCK_DISABLE_BUDGETS * self.s.time_budget_s
        return any(t.is_alive() and now - getattr(t, "abandoned_at", now) > limit for t in self._abandoned)

    @property
    def disabled(self) -> bool:
        return self._disabled

    @property
    def busy(self) -> bool:
        return self._lock.locked()

    @property
    def turbo_active(self) -> bool:
        return self._turbo and not self._fb and not self._low_vram

    def _idle_recheck(self) -> None:
        """Called after an IDLE unload: a turbo engine that fell back gets ONE more try (a transient CUDA / memory error
        should not cost the better engine until the bot restarts). If it fails again it stays on the fallback."""
        if self._turbo and self._fb and not self._fb_retried:
            self._fb_retried = True
            self._fb = False
            self._cpu_only = self.s.device == "cpu"
            self._log("voice: idle, the turbo engine will be tried once more")

    def _fall_back(self, why: str) -> None:
        if self._turbo and not self._fb:
            self._fb = True
            self._log(f"voice: turbo engine unusable ({why}), using the {self.s.model} model on the CPU")

    def _pick_device(self) -> tuple[str, str]:
        want_cuda = not self._cpu_only and self.s.device in ("auto", "cuda") and self._cuda_count() > 0
        if self._turbo and not self._fb:
            if not want_cuda:
                self._fall_back("no usable CUDA")
            else:                              # never push the local LLM out of the GPU: need real headroom first
                free = self._vram_free()
                if free is not None and free < self.s.min_free_vram_mb:
                    if not self._low_vram:
                        self._log(f"voice: only {int(free)} MiB of GPU memory free, this note uses the {self.s.model} model on the CPU")
                    self._low_vram = True
                else:
                    self._low_vram = False
                    return "cuda", ("int8_float16" if self.s.compute_type in ("auto", "float16") else self.s.compute_type)
        if self._turbo and (self._fb or self._low_vram):
            return "cpu", "int8"
        if want_cuda:
            return "cuda", ("float16" if self.s.compute_type == "auto" else self.s.compute_type)
        return "cpu", ("int8" if self.s.compute_type in ("auto", "float16", "int8_float16") else self.s.compute_type)

    def _ensure_model(self):
        if self._model is not None:
            return self._model
        device, compute = self._pick_device()
        turbo = self.turbo_active
        # the turbo folder is local only (never downloaded at run time); the fallback keeps its old rules
        st = replace(self.s, model=self.s.turbo_model, allow_download=False) if turbo else self.s
        try:
            self._model = self._factory(st, device, compute)
        except Exception as e:
            if turbo:                                         # missing folder, out of memory, anything: the fallback
                self._fall_back(f"load failed: {type(e).__name__}")
                return self._ensure_model()
            if device == "cuda":                              # CUDA present but unusable: CPU int8
                self._log(f"voice: CUDA model load failed ({type(e).__name__}), using the CPU")
                self._cpu_only = True
                return self._ensure_model()
            raise VoiceError("model_missing" if _is_missing(e) else "failed") from None
        self._device, self._compute = device, compute
        self._loaded_turbo = turbo
        self.loads += 1
        self._log(f"voice: model {'large-v3-turbo' if turbo else self.s.model} loaded on {device} {compute}")
        return self._model

    def unload(self, timeout: float = 5.0) -> None:
        """Free the model now. Waits at most `timeout` for a transcription in progress, then gives up (a hung
        transcription must never block shutdown)."""
        lock = self._lock
        if not lock.acquire(timeout=timeout):
            self._log("voice: unload skipped, a transcription is still running")
            return
        try:
            self._drop()
        finally:
            lock.release()

    def _drop(self) -> None:
        self._low_vram = False                 # the GPU is looked at again at the next load
        if self._model is not None:
            self._model = None
            self._loaded_turbo = False
            self._device = self._compute = ""
            gc.collect()
            self._log("voice: model unloaded")

    def maybe_unload(self) -> bool:
        """Unload when idle for idle_unload_s (never while a transcription runs). -> True when it unloaded."""
        if self._model is None or not self._lock.acquire(blocking=False):
            return False
        try:
            if self._model is not None and self._clock() - self._last_used >= self.s.idle_unload_s:
                self._drop()
                self._idle_recheck()
                return True
            return False
        finally:
            self._lock.release()

    def _arm(self) -> None:
        if not self._auto:
            return
        if self._timer is not None:
            self._timer.cancel()
        t = threading.Timer(max(1.0, self.s.idle_unload_s) + 1.0, self._on_timer)
        t.daemon = True
        t.start()
        self._timer = t

    def _on_timer(self) -> None:
        if not self.maybe_unload() and self._model is not None:
            self._arm()                       # used again meanwhile: look again after another idle period

    # -- transcription --
    def transcribe(self, path) -> Transcript:
        """The text of one audio file. VoiceError: too_long, busy (another note kept the model for the whole budget),
        timeout, unreadable, model_missing, failed. The budget is real: the model runs in a daemon thread that is
        abandoned when the budget ends (ctranslate2 cannot be interrupted), and the next note gets a fresh model."""
        start = self._clock()
        deadline = start + self.s.time_budget_s
        while True:                                               # a waiter on a lock that was replaced retries on the new one
            lock = self._lock
            if not lock.acquire(timeout=max(0.0, deadline - self._clock())):
                raise VoiceError("busy")
            if self._lock is lock:
                break
            lock.release()
        try:
            if self._clock() >= deadline:                         # the wait for the lock used up the whole budget
                raise VoiceError("busy")
            if self._disabled:
                raise VoiceError("disabled")
            if self.stuck:                                        # an abandoned transcription is still running in the
                if self._stuck_too_long():                        # background: never start a second one next to it
                    self._disabled = True
                    self._log(f"voice: a transcription is still stuck after {STUCK_DISABLE_BUDGETS} time budgets, "
                              "voice is DISABLED until the bot restarts")
                    raise VoiceError("disabled")
                raise VoiceError("stuck")
            audio, seconds = self._loader(path, int(self.s.max_seconds * SAMPLE_RATE))
            if seconds > self.s.max_seconds:
                raise VoiceError("too_long")
            model = self._ensure_model()
            if self._device == "cpu":                            # the CPU is slower than real time on a long note
                deadline += CPU_SECONDS_PER_AUDIO_SECOND * seconds
            failed = ""
            try:
                return self._run_limited(model, audio, seconds, deadline)
            except VoiceError:
                raise
            except Exception as e:
                if self._device != "cuda":
                    raise VoiceError("failed") from None
                failed = type(e).__name__
            # CUDA loaded but cannot run (missing cuBLAS / out of memory): one retry on the CPU, and stay there.
            # Outside the except block and with the model reference deleted, so the GPU copy is really freed first.
            self._log(f"voice: CUDA run failed ({failed}), retrying on the CPU")
            self._cpu_only = True
            self._fall_back(f"CUDA run failed: {failed}")
            del model
            self._drop()
            model = self._ensure_model()
            deadline += CPU_SECONDS_PER_AUDIO_SECOND * seconds
            try:
                return self._run_limited(model, audio, seconds, deadline)
            except VoiceError:
                raise
            except Exception:
                raise VoiceError("failed") from None
        finally:
            self._last_used = self._clock()
            if self.s.idle_unload_s <= 0 and self._lock is lock:
                self._drop()
                self._idle_recheck()
            lock.release()
            if self._model is not None:
                self._arm()

    def _run_limited(self, model, audio, seconds: float, deadline: float) -> Transcript:
        """_run in a daemon thread, waited for until the deadline. On a timeout the thread is abandoned: this
        transcriber forgets the model (the stuck thread keeps its own reference) and gets a new lock, so one hung
        transcription never blocks every later note. VoiceError("timeout")."""
        box: dict = {}

        def work():
            try:
                box["value"] = self._run(model, audio, seconds, deadline)
            except BaseException as e:                           # handed to the caller below
                box["error"] = e
        th = threading.Thread(target=work, name="zevbot-voice-run", daemon=True)
        th.start()
        th.join(max(0.0, deadline - self._clock()))
        if th.is_alive():
            self._log("voice: transcription over its time budget, abandoned")
            self._model = None
            self._device = self._compute = ""
            self._lock = threading.Lock()
            th.abandoned_at = self._clock()               # a slow note that returns later is just slow: it is judged by
            self._abandoned.append(th)                    # being STILL alive STUCK_DISABLE_BUDGETS budgets on (transcribe)
            raise VoiceError("timeout")
        if "error" in box:
            raise box.pop("error")
        return box["value"]

    def _turbo_language(self, model, audio) -> str | None:
        """The turbo chain's language policy: the configured language when set, else the better of English / Arabic by
        the model's own detection (a free-for-all detection wrote Gulf notes as other languages and hallucinated)."""
        if self.s.language:
            return self.s.language
        if not self.s.restrict_language:
            return None
        try:
            _lang, _prob, allp = model.detect_language(audio, vad_filter=True)
            probs = dict(allp)
            top2 = [k for k, _ in sorted(probs.items(), key=lambda kv: -kv[1])[:2]]
            p_en, p_ar = float(probs.get("en", 0.0)), float(probs.get("ar", 0.0))
            # Urdu, Hindi, Malayalam... on a UAE site: forcing English would TRANSLATE them into fluent English text, so
            # a language is forced only when English or Arabic is plausible; otherwise the old open detection runs
            if p_en + p_ar >= LANG_PLAUSIBLE or "en" in top2 or "ar" in top2:
                return "ar" if p_ar > p_en else "en"
            return None
        except Exception:
            return None

    def _run(self, model, audio, seconds: float, deadline: float) -> Transcript:
        if self._loaded_turbo:
            if self.s.normalize:
                audio = self._normalizer(audio)
            lang = self._turbo_language(model, audio)
            kw = {"beam_size": self.s.turbo_beam, "language": lang}
            if lang == "en" and self.s.hint:                 # project vocabulary helps English and hurts Arabic
                kw["initial_prompt"] = self.s.hint
        else:
            kw = {"beam_size": self.s.beam_size, "language": self.s.language}
        segments, info = model.transcribe(audio, vad_filter=True, condition_on_previous_text=False, temperature=0.0, **kw)
        parts, weight, logp, no_speech = [], 0.0, 0.0, []
        for seg in segments:                  # lazy: the decoding happens here, so the budget is checked per segment
            if self._clock() > deadline:
                raise VoiceError("timeout")
            text = str(getattr(seg, "text", "") or "").strip()
            span = max(0.05, float(getattr(seg, "end", 0.0)) - float(getattr(seg, "start", 0.0)))
            no_speech.append(float(getattr(seg, "no_speech_prob", 0.0) or 0.0))
            if text:
                parts.append(text)
                weight += span
                logp += float(getattr(seg, "avg_logprob", -1.0)) * span
        text = " ".join(parts).strip()
        conf = math.exp(logp / weight) if weight else 0.0
        speech = bool(text) and not (no_speech and min(no_speech) > 0.8)
        lang = str(getattr(info, "language", "") or "")
        return Transcript(text, lang, float(getattr(info, "language_probability", 0.0) or 0.0),
                          max(0.0, min(1.0, conf)), seconds, speech, "turbo" if self._loaded_turbo else "")


def _is_missing(e: Exception) -> bool:
    return type(e).__name__ in ("LocalEntryNotFoundError", "RepositoryNotFoundError", "OfflineModeIsEnabled") \
        or "snapshot folder" in str(e)


# ---------- the cards (house style) ----------
CARDS = {
    "en": {
        "heard": ("Voice note", "I heard", "Reply yes to continue, or type it."),
        "unclear": ("Voice note unclear", "I could not make out the audio", "Please type your message."),
        "too_long": ("Voice note too long", "Please keep it under {limit}", "Send a shorter note, or type it."),
        "busy": ("Voice note not read", "I am busy with another voice note", "Please try again, or type it."),
        "failed": ("Voice note not read", "I could not read it just now", "Please type your message."),
        "download": ("Voice note not received", "The audio did not come through", "Please send it again, or type it."),
        "typeit": ("Voice note not used", "I could not be sure I heard it right", "Please type your message."),
        "approval": ("Voice note not used", "Approvals cannot be given by voice", "Please type it."),
        "status": ("Voice note not used", "Pass status has to be typed", "Please type status and the pass number."),
    },
    "ar": {
        "heard": ("رسالة صوتية", "سمعت", "رد بـ نعم للمتابعة، أو اكتب الرسالة."),
        "unclear": ("الرسالة الصوتية غير واضحة", "لم أتمكن من فهم الصوت", "يرجى كتابة رسالتك."),
        "too_long": ("الرسالة الصوتية طويلة", "يرجى ألا تتجاوز {limit}", "أرسل رسالة أقصر، أو اكتبها."),
        "busy": ("لم أقرأ الرسالة الصوتية", "أنا مشغول برسالة صوتية أخرى", "حاول مرة أخرى، أو اكتب الرسالة."),
        "failed": ("لم أقرأ الرسالة الصوتية", "لم أتمكن من قراءتها الآن", "يرجى كتابة رسالتك."),
        "download": ("لم تصل الرسالة الصوتية", "لم يصل الصوت", "يرجى إرسالها مرة أخرى، أو اكتبها."),
        "typeit": ("لم أستخدم الرسالة الصوتية", "لم أكن متأكدا مما سمعت", "يرجى كتابة رسالتك."),
        "approval": ("لم أستخدم الرسالة الصوتية", "لا يمكن إعطاء الموافقة بالصوت", "يرجى كتابتها."),
        "status": ("لم أستخدم الرسالة الصوتية", "حالة التصاريح تُكتب نصا", "يرجى كتابة الحالة ورقم التصريح."),
    },
}
_LABEL = {"en": {"heard": "I heard", "note": "Note"}, "ar": {"heard": "سمعت", "note": "ملاحظة"}}


def _limit_text(seconds: float, lang: str) -> str:
    s = int(round(seconds))
    if lang == "ar":
        return f"{s // 60} دقيقة" if s % 60 == 0 else f"{s} ثانية"
    return f"{s // 60} min" if s % 60 == 0 else f"{s} s"


def card(kind: str, lang: str, heard: str = "", max_seconds: float = 180) -> str:
    """One finished message in the house style: a heading with one emoji, one labelled row, an italic next step."""
    lang = lang if lang in CARDS else "en"
    head, row, foot = CARDS[lang][kind]
    if kind == "heard":
        text = " ".join(str(heard or "").replace("*", " ").split())
        if len(text) > HEARD_MAX_CHARS:
            text = text[:HEARD_MAX_CHARS].rstrip() + "…"
        return HS.card(ICON_VOICE, head, [(ICON_HEARD, _LABEL[lang]["heard"], text)], footer=foot)
    return HS.card(ICON_VOICE, head, [(ICON_NOTE_ROW, _LABEL[lang]["note"], row.format(
        limit=_limit_text(max_seconds, lang)))], footer=foot)


# ---------- the stored "I heard ... reply yes" proposal ----------
def _quote_keep(q) -> dict | None:
    """The few fields of a quote worth storing (id, text, is_from_me), or None."""
    if not isinstance(q, dict) or not isinstance(q.get("text"), str):
        return None
    return {"id": str(q.get("id") or ""), "text": q["text"], "is_from_me": bool(q.get("is_from_me"))}



@dataclass(frozen=True)
class VoiceAsk:
    text: str
    lang: str
    quote: dict | None = None     # what the ORIGINAL note swipe-replied to ({"id", "text", "is_from_me"}), restored on yes
    extra: dict | None = None     # a few plain facts the asker keeps (the admin sign card: the PDF path and its pass number)


class VoiceProposals(TX.Proposals):
    """The low-confidence notes the bot asked about, per sender, in a small file outside Git (15 minutes). Same rules
    as the file proposals (zevbot.transmittals.Proposals): a short "yes" confirms ONLY the card the bot itself sent,
    matched to the bot's message by its id or its whole text, and it is consumed when used."""

    EXPIRY_S = PROPOSAL_TTL_S

    def put(self, skey: str, ask: VoiceAsk, card_text: str, mid: str = "") -> None:           # type: ignore[override]
        with self._lock:
            d = self._load()
            entry = {"ts": self.clock(), "text": self.norm(card_text), "mid": str(mid or ""),
                     "ask": {"voice": ask.text, "lang": ask.lang, "quote": _quote_keep(ask.quote),
                             "extra": {k: str(v) for k, v in (ask.extra or {}).items()} or None}}
            d[skey] = (d.get(skey, []) + [entry])[-self.KEEP:]
            self._save(d)

    def find(self, skey: str, text: str, mid: str = "", max_age_s: float | None = None):    # type: ignore[override]
        with self._lock:
            es = self._load().get(skey) or []
        want = self.norm(text)
        for e in reversed(es):
            if max_age_s is not None and self.clock() - e["ts"] > max_age_s:
                continue
            if (mid and e.get("mid") and mid == e["mid"]) or (want and want == e["text"]):
                a = e.get("ask") or {}
                if isinstance(a.get("voice"), str) and a["voice"].strip():
                    extra = a.get("extra") if isinstance(a.get("extra"), dict) else None
                    return e, VoiceAsk(a["voice"], str(a.get("lang") or "en"), _quote_keep(a.get("quote")), extra)
        return None


class SignProposals(VoiceProposals):
    """The admin sign cards ("Sign as RE?"): a typed or swiped YES signs for 24 hours (like the file proposals)."""
    EXPIRY_S = 24 * 3600


# ---------- one voice note, start to finish ----------
@dataclass(frozen=True)
class Outcome:
    kind: str            # text | confirm | unclear | too_long | busy | failed | download
    text: str = ""       # kind text: the transcript; kind confirm: the transcript to hold
    lang: str = "en"
    card: str = ""       # what to send (empty for kind text)
    reason: str = ""     # for the log, never any content
    confidence: float = 1.0
    engine: str = ""     # the engine that produced the transcript (see Transcript.engine)


class VoiceDesk:
    def __init__(self, settings: VoiceSettings, transcriber: Transcriber, proposals: VoiceProposals, log=None):
        self.s = settings
        self.tr = transcriber
        self.proposals = proposals
        self.log = log or (lambda msg: None)

    def _card(self, kind: str, lang: str, reason: str, heard: str = "") -> Outcome:
        return Outcome(kind, heard, lang, card(kind, lang, heard, self.s.max_seconds), reason)

    def handle(self, store, bridge, ev: dict, sender: str, default_lang: str = "en") -> Outcome:
        """Fetch the note through the bridge, transcribe it, delete the file. Never raises."""
        from zevbot.media import Saved
        res = store.fetch(bridge, ev["message_id"], sender, "audio", store.sender_dir(sender, ev["ts"]))
        if not isinstance(res, Saved):
            why = res.reason
            from zevbot.media import download_failed
            if download_failed(why):
                return self._card("download", default_lang, why)
            if why in ("too_large", "media_too_large"):
                return self._card("too_long", default_lang, why)
            return self._card("unclear", default_lang, why)
        path = store.base / res.rel_path
        try:
            return self._transcribe(path, res.size, default_lang)
        finally:
            try:
                path.unlink()
            except OSError:
                pass

    def _transcribe(self, path: Path, size: int, lang: str) -> Outcome:
        if size > self.s.max_bytes:
            return self._card("too_long", lang, "too_large")
        try:
            seconds = ogg_opus_seconds(path.read_bytes())
        except OSError:
            return self._card("failed", lang, "read_failed")
        if seconds is None:
            return self._card("unclear", lang, "not_ogg_opus")
        if seconds > self.s.max_seconds:
            return self._card("too_long", lang, "too_long")
        t0 = time.monotonic()
        try:
            tr = self.tr.transcribe(path)
        except VoiceError as e:
            kind = {"too_long": "too_long", "busy": "busy", "unreadable": "unclear"}.get(e.reason, "failed")
            return self._card(kind, lang, e.reason)
        except Exception as e:                           # a broken model never takes the job down
            return self._card("failed", lang, type(e).__name__)
        took = time.monotonic() - t0
        text = " ".join(tr.text.split())
        lang = _lang_of(text, tr.language, lang)
        self.log(f"voice: transcribed dur={tr.duration_s:.0f}s took={took:.1f}s lang={tr.language or '-'} "
                 f"conf={tr.confidence:.2f} chars={len(text)} device={self.tr.device or '-'}")
        if not tr.speech or not re.search(r"\w", text):
            return self._card("unclear", lang, "no_speech")
        # the ONLY thing that asks for a confirmation: a confidence below voice.min_confidence. A note that leads to a
        # file send or a gate pass action (or anything else) runs directly above the threshold.
        low = tr.confidence < self.s.min_conf(tr.engine)
        if low:
            return Outcome("confirm", text, lang, card("heard", lang, text), "low_confidence", tr.confidence, tr.engine)
        return Outcome("text", text, lang, "", "ok", tr.confidence, tr.engine)


def _lang_of(text: str, whisper_lang: str, default: str) -> str:
    """'ar' when the words are mostly Arabic script, else 'en' (the bot's two reply languages)."""
    letters = [c for c in text if c.isalpha()]
    if letters:
        arabic = sum(1 for c in letters if "؀" <= c <= "ۿ" or "ݐ" <= c <= "ݿ")
        return "ar" if arabic * 2 >= len(letters) else "en"
    return "ar" if whisper_lang == "ar" else (default if default in CARDS else "en")
