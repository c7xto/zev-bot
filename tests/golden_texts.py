"""Every HSE noise and closeout text the user can see, produced through the public functions, for a golden comparison.

    python -m tests.golden_texts CONFIG.json      prints {case: output} as JSON, under the profile CONFIG names

tests/golden/hse_closeout_texts.json holds the outputs captured BEFORE the texts moved to the message catalogue
(zevbot/messages.py); tests/test_golden_texts.py compares. All data here is synthetic.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
from pathlib import Path

COMMANDS = ("noise day", "Noise night", "noise night report 14/11", "noise day report for 2026-11-12",
            "noise dayreport", "noise day for 12 Nov", "noise day 12 november 2026", "noise day today",
            "noise night tonight", "noise day yesterday", "noise night last night", "noise day 12/11.", "NOISE DAY!",
            "noise day 31/02", "noise", "day noise", "noise day blah", "noise day and night is too loud",
            "noise night was terrible", "the noise day")


def noise_cases(out: dict, tmp: Path) -> None:
    from zevbot.hse import noise as N
    from zevbot.hse import noise_desk as ND

    today = dt.date(2026, 11, 16)
    for t in COMMANDS:
        for hour in (9, 20):
            out[f"noise.parse {t!r} @{hour}"] = repr(ND.parse_command(t, today, hour))

    def photo(d, day_off, h, minute=5, meter=60.0, stamped=True):
        st = dt.datetime.combine(d + dt.timedelta(days=day_off), dt.time(h, minute)) if stamped else None
        return N.Photo(f"p{day_off}-{h}-{minute}-{meter}-{stamped}.jpg", st, meter)

    for kind, d in ((N.DAY, today), (N.NIGHT, today), (N.NIGHT, dt.date(2026, 11, 30))):
        full = [photo(d, 1 if h < 6 and kind == N.NIGHT else 0, h) for h in N.hours_of(kind)]
        gap_hour = 13 if kind == N.DAY else 1
        gap_off = 1 if kind == N.NIGHT else 0
        messy = full[2:] + [photo(d, gap_off, gap_hour), photo(d, gap_off, gap_hour, 7),
                            N.Photo("again.jpg", full[2].stamp.replace(minute=30), 91.5),
                            photo(d, 0, 0, 1, stamped=False), photo(d, 5, 10)]
        unread = full[:-1] + [N.Photo("u.jpg", full[-1].stamp, None)]
        sets = {"full": full, "empty_two": full[2:], "messy": messy, "unread": unread, "none": []}
        for name, photos in sets.items():
            p = N.plan(kind, d, photos)
            for limits in ((70, 70), (50, 50), (None, None), (50, None)):
                exc = N.exceeded(p, *limits)
                out[f"noise.caption {kind} {d} {name} {limits}"] = N.caption(p, 207, exc)
        out[f"noise.caption {kind} {d} no number, no answer"] = N.caption(N.plan(kind, d, full[2:]))

    sender = "synthetic-sender"
    real_fill = N.fill
    holder = {"raise": None}

    def fake_fill(template, p, number, path, answer=None):
        if holder["raise"] is not None:
            raise holder["raise"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        return path

    def desk(name, next_number={"day": 200, "night": 150}, out_folder=True):
        root = tmp / name
        root.mkdir(parents=True, exist_ok=True)
        cfg = {"hse": {"noise": {"dir": str(root), "next_number": next_number}}}
        d = ND.NoiseDesk(cfg, lambda s: "k1", lambda: 0,
                         out_folder=(lambda who: root / "out") if out_folder else None, log=lambda m: None)
        d._pdf = lambda docx: None
        return d

    def give(d, kind, day, n):
        rows = []
        for i, h in enumerate(N.hours_of(kind)[:n]):
            f = d.dir / f"{kind}-{day}-{i}.jpg"
            f.write_bytes(b"x")
            st = dt.datetime.combine(day + dt.timedelta(days=1 if h < 6 and kind == N.NIGHT else 0), dt.time(h, 5))
            rows.append({"path": str(f), "stamp": st.isoformat(), "meter": 60.0})
        old = d._load("noise_photos.json").get("k1", [])
        d._save("noise_photos.json", {"k1": old + rows})

    N.fill = fake_fill
    try:
        d = desk("a")
        for kind in (N.DAY, N.NIGHT):
            out[f"noise.build {kind} no date"] = d.build(sender, kind, None).reply
            out[f"noise.build {kind} sunday"] = d.build(sender, kind, dt.date(2026, 11, 15)).reply
            out[f"noise.build {kind} no photos"] = d.build(sender, kind, today).reply
            for n in (1, 2):
                dd = desk(f"few-{kind}-{n}")
                give(dd, kind, today, n)
                out[f"noise.build {kind} {n} photos"] = dd.build(sender, kind, today).reply
        d = desk("ok")
        for kind in (N.DAY, N.NIGHT):
            give(d, kind, today, 5)
            out[f"noise.build {kind} built"] = d.build(sender, kind, today).reply
        give(d, N.DAY, today - dt.timedelta(days=2), 5)
        out["noise.build before last"] = d.build(sender, N.DAY, today - dt.timedelta(days=2)).reply
        d = desk("nonum", next_number={})
        give(d, N.DAY, today, 5)
        out["noise.build no next number"] = d.build(sender, N.DAY, today).reply
        d = desk("nofolder", out_folder=False)
        give(d, N.DAY, today, 5)
        out["noise.build no folder"] = d.build(sender, N.DAY, today).reply
        for label, exc in (("template", N.TemplateError("slots")), ("crash", OSError("x"))):
            d = desk(label)
            give(d, N.DAY, today, 5)
            holder["raise"] = exc
            out[f"noise.build {label}"] = d.build(sender, N.DAY, today).reply
            holder["raise"] = None
        d = desk("damaged")
        (d.dir / "noise_numbers.json").write_text("{", encoding="utf-8")
        give(d, N.DAY, today, 5)
        out["noise.build damaged book"] = d.build(sender, N.DAY, today).reply
    finally:
        N.fill = real_fill


def closeout_cases(out: dict, tmp: Path) -> None:
    from zevbot.closeouts import commands as C
    from zevbot.closeouts import reminders as RM
    from zevbot.closeouts import rules as R
    from zevbot.closeouts import tracker as T

    class Clock:
        t = dt.datetime(2026, 11, 10, 9, 30, tzinfo=R.DUBAI).timestamp()

        def __call__(self):
            return self.t

    for lang in ("en", "ar", "fr"):
        clock = Clock()
        tr = T.Tracker(T.Store(tmp / f"close-{lang}.json"), clock)

        def say(label, text):
            out[f"closeout.{lang} {label}"] = C.handle(tr, "owner", text, lang)

        say("list empty", "list open")
        say("add sor", "add SOR HSE-1 oil leak at the gate")
        say("add ncr", "add NCR NCR-2 a very long description of the missing toe boards on the scaffold by the east stair")
        say("add exists", "add SOR HSE-1 again")
        say("add exists ncr", "add NCR NCR-2")
        say("list two", "list open")
        say("close", "close HSE-1")
        say("close again", "close HSE-1")
        say("close unknown", "close HSE-99")
        say("close not ours", "close MIR-0045")
        for i in range(3, 20):
            tr.add("SOR", f"S-{i}", "z" if i % 2 else "")
        clock.t += 3 * 3600 * 24 + 3600
        say("list overdue under a day", "list open")
        clock.t += 6 * 3600 * 24
        say("list overdue days", "list open")
        job = RM.ReminderJob({"closeouts": {"language": lang}}, type("O", (), {"max_chars": 1000})(), tr, clock)
        out[f"closeout.{lang} reminder"] = job.text(tr.open_items(), clock.t)
        out[f"closeout.{lang} bad ref"] = C.bad_ref_text(lang)
        out[f"closeout.{lang} error"] = C.error_text(lang)


def capture() -> dict:
    out: dict = {}
    with tempfile.TemporaryDirectory(prefix="golden-texts-") as t:
        noise_cases(out, Path(t))
        closeout_cases(out, Path(t))
    return out


if __name__ == "__main__":
    from zevbot import profile as P
    P.select_config(sys.argv[1])
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(capture(), ensure_ascii=False, indent=1, sort_keys=True))
