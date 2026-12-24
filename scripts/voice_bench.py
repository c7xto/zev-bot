"""Benchmark the voice-note model on SYNTHETIC speech (Windows SAPI voices -> ffmpeg -> Ogg/Opus like WhatsApp).

    python -m scripts.voice_bench [--model small] [--out <folder outside the repo>]

Nothing private is used or written into the repo: the clips are generated text-to-speech, in --out (default: the
temp folder). Needs ffmpeg on PATH and the model in the local cache. Prints load time, warm time per clip, the
confidence and the text for CUDA float16, CUDA int8_float16 and CPU int8 (docs/VOICE.md has the owner's results).
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

CLIPS = [
    ("c1", "Zira", 0, "Send me the latest R F I log please."),
    ("c2", "David", 0, "I need a gate pass for the truck with plate A 12345 Dubai, it is bringing cement and steel bars to the site."),
    ("c3", "Zira", 2, "What is the status of the quillcell method statement submittal and when did the consultant reply?"),
    ("c4", "David", -1, "Please send the commented copy of shop drawing S D L A N zero zero four three, revision one, and tell the "
                        "document controller that the material approval is still pending with the engineer."),
    ("c5", "Zira", 3, "Yes send it."),
    ("c6", "David", 1, "Add S O R number twelve, noise level above the limit near the east gate, and close S O R number nine."),
]


def make_clips(out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    ps = ["Add-Type -AssemblyName System.Speech", "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer"]
    for name, voice, rate, text in CLIPS:
        ps += [f'$s.SelectVoice("Microsoft {voice} Desktop")', f"$s.Rate = {rate}",
               f'$s.SetOutputToWaveFile("{(out / (name + ".wav")).as_posix()}")', f'$s.Speak("{text}")', "$s.SetOutputToNull()"]
    subprocess.run(["powershell", "-NoProfile", "-Command", "; ".join(ps)], check=True)
    files = []
    for name, *_ in CLIPS:
        ogg = out / f"{name}.ogg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(out / f"{name}.wav"), "-ac", "1", "-ar", "16000",
                        "-c:a", "libopus", "-b:a", "24k", "-application", "voip", str(ogg)], check=True)
        files.append(ogg)
    return files


def main() -> int:
    from zevbot import voice as VC
    from zevbot.media import media_settings
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="small")
    ap.add_argument("--out", default=str(Path(tempfile.gettempdir()) / "zevbot-voice-bench"))
    a = ap.parse_args()
    files = make_clips(Path(a.out))
    media = media_settings({"media": {"enabled": True}, "paths": {"work_dir": "../w"}})
    for device, ctype in (("cuda", "float16"), ("cuda", "int8_float16"), ("cpu", "int8")):
        s = VC.voice_settings({"voice": {"enabled": True, "model": a.model, "device": device, "compute_type": ctype}}, media)
        t = VC.Transcriber(s, auto_unload=False, log=lambda m: None)
        t0 = time.time()
        try:
            t.transcribe(files[0])                      # cold: model load + first run
        except VC.VoiceError as e:
            print(f"== {device} {ctype}: {e.reason}")
            continue
        print(f"== {device} {ctype} (actual {t.device}): cold first note {time.time() - t0:.1f}s")
        total = 0.0
        for f in files:
            t0 = time.time()
            r = t.transcribe(f)
            dt = time.time() - t0
            total += dt
            print(f"  {f.stem} {r.duration_s:5.1f}s audio  {dt:5.2f}s  conf={r.confidence:.2f}  {r.text}")
        print(f"  warm total {total:.2f}s for {len(files)} clips")
        t.unload()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
