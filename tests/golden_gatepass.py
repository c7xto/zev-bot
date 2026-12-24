"""Every gate pass card, question, warning and command word of zevbot/gatepass (and the gate-pass-off card), produced
through the public functions, for a golden comparison.

    python -m tests.golden_gatepass CONFIG.json      prints {case: output} as JSON, under the profile CONFIG names

tests/golden/gatepass_texts.json holds the outputs captured BEFORE the texts moved to the message catalogue;
tests/test_golden_texts.py compares. tests/golden/gatepass_calls.json holds the card calls (arguments only) that the
scenarios of tests/qa/gatepass_qa.py made, so every flow state they reach is replayed in English and Arabic; the
cases written out below add what the scenarios do not reach. All data here is synthetic.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

CALLS = Path(__file__).resolve().parent / "golden" / "gatepass_calls.json"
LANGS = ("en", "ar", "fr")

CARD_KEYS = ("preparing", "working", "material", "photos", "plate", "plate_unread", "plate_emirate", "plate_confirm",
             "plate_pick", "plate_range", "driver_pick", "driver_range", "driver", "vehicle", "cancelled", "expired",
             "mode", "renamed", "which", "edit_what", "edit_none", "edit_which", "edit_gone", "edit_same", "which_pass",
             "edit_unclear", "edit_not_found", "blocked", "unavailable", "approvals_off", "list_unread",
             "plate_conflict", "material_hint")
CHECKS = ("item_vehicle", "item_photo", "plate_number", "plate_emirate", "plate_code", "driver_missing", "driver",
          "vehicle", "material", "expiry", "photo", "unclear", "truncated", "not_a_code")
OPS = ("set_plate", "set_material", "add_item", "set_driver", "set_vtype", "swap_photos", "add_photo", "remove_photo")
COMMANDS = ("/gp", "/GP", " /gp. ", "gate pass", "Gate Pass!", "gatepass", "gate-pass", "تصريح خروج",
            "‏تصريح  خروج", "gate pass for a pump", "/gatepass", "/gate_pass", "/gate-pass", "/cancel", "cancel",
            "تصريح", "gate  pass", "gp", "")
PHRASES = ("Wood (quantity not stated)", "Wood, qty not given", "Cement - quantity is missing", "Sand no quantity",
           "Pipes (without qty mentioned)", "Pipes [as shown in the photos, quantity unknown]", "خشب (الكمية غير محددة)",
           "خشب الكميه مش معروفه", "Generator qty not known; Pump 2", "quantity surveyor desk", "no qty",
           "Qty unspecified", "Wood 5 logs", "الكمية كاملة", "n/a", "unknown", "quantity not provided", "")


def capture() -> dict:
    from zevbot.gatepass import correct as C
    from zevbot.gatepass import flow as F
    from zevbot.gatepass import health as H
    from zevbot.gatepass import rules as R

    out: dict = {}
    full = {"gp_checked": {"photos": 3, "mulkiya": True, "id": True}, "gp_read": "DUBAI-A-12345",
            "plate": "DUBAI-C-54321", "read_plate": "AJMAN-B-91234"}
    kw = {"n": 3, "opts": ["DUBAI A 1", "DUBAI A 2"], "first": "TEST-4", "ids": ["TEST-4", "TEST-5"], "label": "TEST-4",
          "why": "driving licence expired on 1 Jan 2026", "seen": "pipes, boards", "listed": "DUBAI A 111",
          "found": "DUBAI-A-222", "plate": "DUBAI C 54321", "passes": "TEST-4, TEST-5"}
    datas = {"none": {}, "full": full, "one photo": {"gp_checked": {"photos": 1}}, "read": {"read_plate": "AJMAN 9"}}
    for lang in LANGS:
        for key in CARD_KEYS:
            for name, d in datas.items():
                out[f"card {lang} {key} {name}"] = F.T(lang, key, d, **kw)
        for kind in ("list", "card", "register", "photos", "other", None):
            out[f"card {lang} plate_conflict kind={kind}"] = F.T(lang, "plate_conflict", {}, kind=kind, listed="A 1",
                                                               found="B 2")
        info = {"plate": "DUBAI C 54321", "vehicle": "Flatbed", "items": ["Pump: 1", "Cable: 3"], "driver": "ALPHA TESTER",
                "offline": True}
        out[f"draft {lang} full"] = F.draft_card(lang, "TEST-4", "4", info)
        out[f"draft {lang} empty"] = F.draft_card(lang, "TEST-4", "4", {})
        out[f"draft {lang} one item"] = F.draft_card(lang, "TEST-4", "4", {"items": ["Pump: 1"]})
        for code in CHECKS:
            out[f"draft {lang} check {code}"] = F.draft_card(lang, "TEST-4", "4", {"checks": [code]})
        out[f"draft {lang} three checks"] = F.draft_card(lang, "TEST-4", "4", {"checks": ["nope", "driver", "photo", "expiry"]})
        for missing in (["plate"], ["material"], ["plate", "material"], ["driver"]):
            out[f"draft {lang} missing {missing}"] = F.draft_card(lang, "TEST-4", "4", {"missing": missing})
        words = C.labels([{"op": o} for o in OPS] + [{"op": "set_plate"}, {"op": "unknown"}], lang)
        out[f"labels {lang}"] = words
        out[f"draft {lang} updated"] = F.draft_card(lang, "TEST-4", "4", info, updated=words)
        out[f"off card {lang}"] = H.card(lang)

    recorded = json.loads(CALLS.read_text(encoding="utf-8"))
    for i, c in enumerate(recorded["cards"]):
        for lang in ("en", "ar"):
            out[f"qa card {i:03d} {lang} {c['key']}"] = F.T(lang, c["key"], c["d"], **c["kw"])
    for i, c in enumerate(recorded["drafts"]):
        for lang in ("en", "ar"):
            updated = C.labels([{"op": o} for o in c["updated"]], lang) if c["updated"] else None
            out[f"qa draft {i:03d} {lang}"] = F.draft_card(lang, c["label"], c["n"], c["info"], updated=updated)

    out["TEXTS"] = F.TEXTS
    for t in COMMANDS:
        out[f"command {t!r}"] = F.GatepassFlow.mode_command(t)
    out["start words"] = sorted(F.GatepassFlow.START_WORDS)
    for display in ("", "*Pass not prepared*\nWARNING: driving licence expired on 1 Jan 2026", "WARNING:   x",
                    "Pass not prepared\n\n*Something else*", "pass not prepared"):
        out[f"why {display!r}"] = F._why(display)

    today = dt.date(2026, 11, 20)
    for key in ("dl", "licence", "mulkiya", "vl", "eid", "id_card", "insurance_card"):
        for when, value in (("expired", "01/01/2026"), ("soon", "01/12/2026"), ("fine", "01/01/2030"), ("bad", "??")):
            for policy in ("warn", "block"):
                got = R.expiry_decision(R.expiry_findings({key: value}, today), policy)
                out[f"expiry {key} {when} {policy}"] = [got[0], got[1], F._why("\n".join(got[0]))]
    out["doc labels"] = dict(R.DOC_LABELS)
    out["questions"] = dict(R.MISSING_QUESTIONS)
    for items in (["material items"], ["plate or driver name", "plate number", "driver name"], ["vehicle type", "photos"],
                  ["emirate", "emirate", " "], ["material items", "photos", "driver name", "plate number"], []):
        out[f"missing {items}"] = R.missing_line(items)
    out["no qty patterns"] = [[rx.pattern, rx.flags] for rx in R.NO_QTY]
    out["banned pattern"] = [R.BANNED_RE.pattern, R.BANNED_RE.flags]
    for phrase in PHRASES:
        out[f"phrase {phrase!r}"] = [R.contains_banned(phrase), R.clean_text(phrase), R.clean_quantity(phrase),
                                     R.format_item(phrase), R.format_item("Wood", phrase)]
    return out


if __name__ == "__main__":
    from zevbot import profile as P
    P.select_config(sys.argv[1])
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(capture(), ensure_ascii=False, indent=1, sort_keys=True))
