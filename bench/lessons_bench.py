"""Replay synthetic correction dialogues through the lesson capture (zevbot/brain/lessons.py). No model, no sending.

    python -m bench.lessons_bench                 # precision / recall; exit 1 when a non-correction is captured
    python -m bench.lessons_bench --write-cases   # also write the cases to <private>/bench/cases/lessons/

A case is one dialogue: a card the bot sent (`card`), the next message (`text`) and whether it is a correction. Rules
only: a "maybe" (which in the pilot is one Claude yes / no) counts as not captured, and is reported. The cases live in a
subfolder because the router bench reads only <private>/bench/cases/*.jsonl, with another schema.
"""
from __future__ import annotations

import argparse
import json

from bench.caseset import private_cases_dir
from zevbot import filereq as FR
from zevbot.brain import lessons as LS
from zevbot.brain import paths
from zevbot.transmittals import TEXT as TX_TEXT

CARDS = {
    "status": "\U0001F4CB *MAT-LAN-0042*\nQuillcell submittal, Rev 1\nApproved as noted (code B) on 3 Nov",
    "cover": "\U0001F4EC *Commented cover sheet*\nRef: *MAT-LAN-0042* Rev 1",
    "file": FR.file_caption("Pump room drawing rev 2.pdf"),
    "cover_ar": "\U0001F4EC *" + TX_TEXT["ar"]["kind"]["commented"] + "*\n*MAT-LAN-0042* Rev 1",
}

CORRECTIONS = {
    "status": [
        "wrong", "Wrong.", "no, wrong", "that's wrong", "incorrect, it was returned code C", "not correct",
        "no, it's rev 2", "no, it was returned code C", "that was returned code C", "it was rejected, wrong status",
        "no it's under review", "wrong rev", "wrong date", "I meant the method statement MS-LAN-0003",
        "i asked for rev 0", "no, that is rejected", "this was withdrawn", "غلط", "خطأ، رجع بكود C", "لا، مو صح",
        "هذا غلط", "لا هو مرفوض", "اقصد المراجعة 2",
    ],
    "cover": [
        "wrong sheet", "not this one, the rev 2", "no, the signed one not the commented one",
        "not the commented, the fresh signed", "wrong kind", "I asked for the clean cover sheet", "wrong one",
        "you sent the wrong copy", "مو هذا", "الملف غلط", "لا، مش هذا", "انا طلبت النظيفة",
    ],
    "file": [
        "wrong file", "no, not this one", "that's the wrong drawing", "not that file", "wrong attachment",
        "this is not right, i wanted rev 3", "مش هذا", "هذا مو صح", "الملف خطأ",
    ],
    "cover_ar": ["غلط، اريد النسخة الموقعة", "مو هذا", "قصدي الغلاف النظيف"],
}

NOT_CORRECTIONS = {
    "status": [
        "thanks", "ok", "noted", "no thanks", "no problem", "when was it returned?", "is that wrong?",
        "what is wrong with it", "why was it rejected?", "was it approved", "did they return it?", "send me the cover",
        "please send rev 2", "send the full copy", "that was approved, great", "that was returned code B",
        "no, it's fine", "not wrong, thanks", "nothing wrong", "wrong number, sorry", "wrong chat",
        "sorry my mistake", "I will send it tomorrow", "no need to send it", "the pump arrived today",
        "can you check MAT-LAN-0043", "status of MAT-LAN-0043", "if this is wrong tell me", "yes send it",
        "no", "cancel", "gate pass", "the plate is wrong", "good morning", "no rush, whenever you can",
        "not today", "rev 2", "approved", "any update on this", "how many are pending",
        "ok thanks, that is right", "no worries, I have it",
        "the contractor used the wrong item on site", "they sent the wrong file to the consultant",
        "we are not the old contractor", "not right now", "I wanted to ask something", "I said I will come later",
        "I meant to call you", "the engineer thinks that drawing is not the latest", "قصدي اشوفك بكره",
        "المقاول قال الملف غلط", "شكرا", "تمام", "متى رجع؟", "هل هذا غلط",
        "لا شكرا", "مو مشكلة", "ارسل الغلاف", "وين الملف", "بالغلط، اسف", "لا", "اذا غلط خبرني",
    ],
    "cover": [
        "thanks, got it", "perfect", "and the comment sheet?", "send the signed one", "also the full copy",
        "forward this to the consultant", "received", "is this the latest?", "can I have rev 0 as well",
        "send comment sheet too", "great, thank you", "ممكن النسخة الثانية؟",
    ],
    "file": [
        "thanks", "got it", "one more please", "what about the other drawing", "send the excel too", "ok good",
        "who sent this file?", "print this", "تمام شكرا",
    ],
}


def cases() -> list[dict]:
    out = []
    for expect, table in (("correction", CORRECTIONS), ("not", NOT_CORRECTIONS)):
        for card, texts in table.items():
            for t in texts:
                out.append({"id": f"ls-{len(out) + 1:03d}", "card": CARDS[card], "text": t, "expect": expect,
                            "lang": "ar" if any("؀" <= c <= "ۿ" for c in t) else "en"})
    return out


def run(rows: list[dict] | None = None) -> dict:
    rows = cases() if rows is None else rows
    tp = fp = fn = maybe_true = maybe_not = 0
    wrong, missed = [], []
    for c in rows:
        verdict = LS.judge(c["text"], c["card"]) if LS.feature_of(c["card"]) else "no"
        want = c["expect"] == "correction"
        if verdict == "maybe":
            maybe_true, maybe_not = maybe_true + want, maybe_not + (not want)
        if verdict == "yes":
            tp, fp = tp + want, fp + (not want)
            if not want:
                wrong.append(c["id"])
        elif want:
            fn += 1
            missed.append(c["id"])
    negatives = sum(1 for c in rows if c["expect"] == "not")
    return {"cases": len(rows), "corrections": len(rows) - negatives, "non_corrections": negatives,
            "captured_corrections": tp, "captured_non_corrections": fp,
            "precision": round(tp / (tp + fp), 4) if tp + fp else None,
            "non_correction_precision": round((negatives - fp) / negatives, 4) if negatives else None,
            "recall_rules_only": round(tp / (tp + fn), 4) if tp + fn else None,
            "asked_claude": {"corrections": maybe_true, "non_corrections": maybe_not},
            "false_ids": wrong, "missed_ids": missed}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.lessons_bench")
    ap.add_argument("--config", default=None)
    ap.add_argument("--write-cases", action="store_true")
    a = ap.parse_args(argv)
    rows = cases()
    if a.write_cases:
        folder = private_cases_dir(paths.find_config(a.config)) / "lessons"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "dialogues.jsonl").write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in rows),
                                                encoding="utf-8")
        print(f"wrote {len(rows)} cases")
    res = run(rows)
    print(json.dumps(res))
    return 1 if res["captured_non_corrections"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
