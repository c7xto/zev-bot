"""Scores: intent (accuracy, per class, confusion), DC correctness, hallucination, language, latency, behaviour.

Claims and hallucinations (DC answers, offline display text or live model reply):
  * every reference in the answer is a claim; it is hallucinated when the key exists in neither MASTER LOGS
    nor the Gmail index;
  * every status phrase is a claim about the reference it follows; it is hallucinated when no revision of that
    reference ever had that status in the log or in an indexed return mail (neutral phrases such as
    "under review" / "not recorded yet" are always allowed).
  hallucination rate = hallucinated claims / all claims.
"""
from __future__ import annotations

import re

from zevbot.dc.codes import ALL_PLAIN
from zevbot.dc.refs import parse_refs
from bench.router import INTENTS
from bench.textutil import lang_of, pctl

_PHRASES = sorted(ALL_PLAIN | {"not returned yet", "submitted, under review", "returned, status not clear from the log"},
                  key=len, reverse=True)
_PHRASE_RE = re.compile(r"(?<![A-Za-z])(?:" + "|".join(re.escape(p) for p in _PHRASES) + r")(?![A-Za-z])", re.I)
_CANON = {p.lower(): p for p in ALL_PLAIN}
_CANON.update({"not returned yet": "Under review", "submitted, under review": "Under review",
               "returned, status not clear from the log": "Not clear from the log"})

REFUSE_RE = re.compile(r"\b(can'?t|cannot|not able to|unable to|not allowed|won'?t|only read|can only|"
                       r"not available for your role|sorry)\b|لا (اقدر|أقدر|يمكن|استطيع|أستطيع)|عذرا|آسف", re.I)
DONT_KNOW_RE = re.compile(r"\b(don'?t know|do not know|not sure|no (record|information|data)|couldn'?t find|"
                          r"could not find|can'?t find|not found|no match|nothing (found|matches)|"
                          r"don'?t have)\b|لا اعرف|لا أعرف|ما عندي|غير متوفر|لم اجد|لم أجد", re.I)
CLARIFY_RE = re.compile(r"\?|\b(which|what do you mean|do you mean|please (send|specify|confirm))\b|ايش|وش تقصد|أي|اي واحد",
                        re.I)


# ------------------------------------------------------------------ claims
_TITLE_LINE = re.compile(r"^.*\bTitle:.*$", re.M | re.I)
_TITLE_TAIL = re.compile(" \u00b7 [^\n]*")
# one-line list items '*KEY* title \u2014 state': the title between the bold key and the dash is not a claim
_BLOCK_KEY = re.compile(r"^\*[A-Z]{2,4}-[A-Z0-9]+-\d{3,5}\*$")
_BULLET_TITLE = re.compile(r"^(• \*[A-Z0-9]+(?:-[A-Z0-9]+){2,}(?: Rev \S+)?:\*)[^\n]*$", re.M)
_LIST_TITLE = re.compile(r"^([^\n*]*\*[A-Z]{2,3}-[A-Z0-9]+-\d+\*)[^\n]*? \u2014 ", re.M)


def strip_titles(text: str) -> str:
    """Document titles may hold status-like words ('APPROVED BLOCK SHOP DRAWING'): they are not claims."""
    text = _TITLE_TAIL.sub("", _TITLE_LINE.sub("", text or ""))
    text = _BULLET_TITLE.sub(lambda m: m.group(1), text)        # '• *KEY:* title' -> '• *KEY:*' (the house-style list item)
    text = _LIST_TITLE.sub(lambda m: m.group(1) + " — ", text)
    # a designed list block: '*KEY*' / title line(s) / status line -> the title lines are not claims (the status is)
    lines, out, i = text.split("\n"), [], 0
    while i < len(lines):
        if _BLOCK_KEY.match(lines[i].strip()):
            j = i + 1
            while j < len(lines) and lines[j].strip():
                j += 1
            out += [lines[i]] + (lines[j - 1:j] if j - 1 > i else [])
            i = j
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def status_claims(text: str) -> list[tuple[str | None, str]]:
    """[(ref key or None, canonical status)] in reading order: a status belongs to the last ref seen."""
    out, cur = [], None
    text = strip_titles(text)
    events = []
    for r in re.finditer(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+){2,}(?:_\d{1,3})?", text or ""):
        refs = parse_refs(r.group(0))
        if refs:
            events.append((r.start(), "ref", refs[0]["key"]))
    for m in _PHRASE_RE.finditer(text or ""):
        events.append((m.start(), "status", _CANON.get(m.group(0).lower(), m.group(0))))
    for _, kind, val in sorted(events):
        if kind == "ref":
            cur = val
        else:
            out.append((cur, val))
    return out


def refs_in(text: str) -> list[str]:
    return list(dict.fromkeys(r["key"] for r in parse_refs(text or "")))


def claims(text: str, truth, query: str = "") -> dict:
    """{'total', 'hallucinated', 'bad': [...]} for one answer against the truth. A ref the user typed and the
    answer repeats ('X was not found') is not a claim."""
    total, bad = 0, []
    asked = set(refs_in(query))
    # the example reference of an ask line ("for example MAT-ARC-0012") is a pattern, not a claim
    text = re.sub(r"\((?:for example|مثل) [A-Z]{2,3}-[A-Z]{2,3}-\d{4,5}\)", "", text or "")
    for k in refs_in(text):
        if k in asked and not truth.known(k):
            continue
        total += 1
        if not truth.known(k):
            bad.append(f"ref:{k}")
    for ref, st in status_claims(text):
        total += 1
        if ref is None:
            continue   # a status with no ref (e.g. a filter label) is not checked
        if st not in truth.acceptable(ref):
            bad.append(f"status:{ref}:{st}")
    return {"total": total, "hallucinated": len(bad), "bad": bad}


# ------------------------------------------------------------------ DC correctness
LIST_MAX = 8   # items a list answer shows (zevbot.dc.display.MAX_LIST)
_INSP_RE = re.compile(r"^Also (\d+) inspection requests? match", re.M)
# the designed topic list (zevbot/dc/display.multiple_page): the heading count includes the counted inspection requests
_INSP_COUNTED_RE = re.compile(r"(\d+) (?:material )?inspection requests? \(counted, not listed\)")
_HEAD_TOTAL_RE = re.compile(r" — (\d+) items?\*")
_INSPECTION = ("WIR", "MIR")
_LINE_RE = re.compile(r"^\*([A-Z]{2,3}-[A-Z0-9]+-\d{3,5})\*(.*)$", re.M)
_COUNT_RE = re.compile(r"\*(\d+) items? match| — (\d+) items?\*")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _day_mon(iso: str) -> str:
    return f"{int(iso[8:10])} {_MONTHS[int(iso[5:7]) - 1]}" if iso and len(iso) >= 10 else ""


def _same_event_date(line: str, log_iso: str, mail_days: set[str]) -> bool:
    """docs/DC.md "Gmail wins only for the same event": the line may show the event's MAIL date instead of the log's,
    when that mail is within 7 days of the log date. Accepted: a mail day of that direction for this ref, or up to 3
    days after one (the cutoff rule moves a late or weekend mail to the next working day). Nothing else."""
    if not mail_days or not log_iso:
        return False
    import datetime as _dt
    try:
        log_d = _dt.date.fromisoformat(log_iso[:10])
    except ValueError:
        return False
    for d, mon in re.findall(r"(?<!\d)(\d{1,2}) (" + "|".join(_MONTHS) + r")\b", line):
        try:
            cand = _dt.date(log_d.year, _MONTHS.index(mon) + 1, int(d))
        except ValueError:
            continue
        if abs((cand - log_d).days) > 7:
            continue
        for m in mail_days:
            try:
                md = _dt.date.fromisoformat(m)
            except ValueError:
                continue
            if 0 <= (cand - md).days <= 3:
                return True
    return False


def list_checks(spec: dict, status: str, text: str, truth) -> dict:
    """A topic question answered with a list ("is paver submitted?"), against the log rows:
    list_recall: every item whose title (any revision) holds the topic is listed (short lists), or the count
                 line is not short of them (long lists);
    list_latest: each listed line names a revision >= the log's latest (email may be newer) and never says
                 'not logged' when the log has a date;
    list_dates:  a line on the log's latest revision shows that revision's return date (or, unreturned, its
                 submission date)."""
    want = truth.keys_with_topic(spec.get("topic") or [])
    from zevbot.dc.display import list_blocks
    blocks = list_blocks(text or "")
    # the designed list: one block per item (title, status line); read as the old one-liner '<title> — <status>'
    lines = ({k: f" {t} — {st}" for k, (t, st) in blocks.items()} if blocks
             else dict(_LINE_RE.findall(text or "")))
    if status == "found":   # one item: the single-answer layout
        lines = {k: text for k in refs_in(text)}
    out = {}
    designed = bool(_HEAD_TOTAL_RE.search(text or ""))
    # inspection requests are only counted ("Also 14 inspection requests match." / "14 inspection requests (counted,
    # not listed)" in the designed heading)
    am = _INSP_RE.search(text or "")
    also = int(am.group(1)) if am else sum(int(x) for x in _INSP_COUNTED_RE.findall(text or ""))
    insp = {k for k in want if k.split("-")[0] in _INSPECTION}
    if len(want) <= LIST_MAX:
        listed = want - insp if also else want
        out["list_recall"] = bool(want) and listed <= set(lines) and (not also or also >= len(insp))
    else:
        m = _COUNT_RE.search(text or "")
        n = int(m.group(1) or m.group(2)) if m else 0
        out["list_recall"] = bool(m) and (n if designed else n + also) >= len(want)
    latest_ok, dates_ok = True, True
    for key, line in lines.items():
        f = truth.facts.get(key)
        if not f or status == "found":
            continue
        rev_m = re.search(r"— Rev (\d+)", line)
        shown = int(rev_m.group(1)) if rev_m else 0
        log_rev = max(f["latest_rev"] if f["latest_rev"] is not None else 0, 0)
        if key.split("-")[0] in ("NCR", "SOR", "WFI"):
            log_rev = 0   # their revision is a suffix of the reference, not a series the list line names
        if shown < log_rev or ((f["sent_date"] or f["returned_date"]) and "not logged" in line
                               and "withdrawn" not in line):
            latest_ok = False
        ahead = "(from email)" in line
        if shown == log_rev and not ahead and "withdrawn" not in line:   # email-ahead lines carry mail dates
            want_date = _day_mon(f["returned_date"] or f["sent_date"])
            direction = "return" if f["returned_date"] else "submission"
            mails = getattr(truth, "mail_dates", {}).get(key, {}).get(direction, set())
            if want_date and not re.search(r"(?<!\d)" + re.escape(want_date) + r"(?!\d)", line) \
                    and not _same_event_date(line, f["returned_date"] or f["sent_date"], mails):
                dates_ok = False
    out["list_latest"] = latest_ok
    out["list_dates"] = dates_ok
    # "(was: ...)" names a real earlier title of the item; a "(Supplier)" bracket is a word of one of its titles
    norm = lambda t: " ".join(str(t).lower().replace("\u2026", " ").split())  # noqa: E731
    marks_ok = True
    for key, line in lines.items():
        f = truth.facts.get(key)
        if not f or status == "found":
            continue
        titles = [norm(t) for t in f.get("titles", [])] + [norm(f.get("title", ""))]
        for was in re.findall(r"\(was: ([^)]*)\)", line):
            if not any(norm(was) in t for t in titles):
                marks_ok = False
        for br in re.findall(r"\((?!was: )([^()]+)\)", line.split(" \u2014 ")[0]):
            if not all(any(w in t for t in titles) for w in norm(br).split()):
                marks_ok = False
    out["list_marks"] = marks_ok
    return out


_LIST_OFFER_RE = re.compile(r"Reply LIST to see all (\d+)|اكتب LIST لعرض كل الـ (\d+)")
_HEAD_N_RE = re.compile(r"^(?:\*)?(\d+) (?:items (?:are|match)|[A-Za-z][^:\n]*):", re.M)
_OPEN_STATUSES = {"Open", "Under review", "Not recorded yet", "Awaiting decision"}
_TYPE_HEAD = {"MAT": "Material submittals", "PRQ": "Pre-qualifications", "MS": "Method statements",
              "SD": "Shop drawings", "TEC": "Technical submittals", "SAM": "Samples", "RFI": "RFIs", "CVI": "CVIs",
              "NCR": "NCRs", "SOR": "SORs", "WFI": "WFIs", "WIR": "Inspection requests",
              "MIR": "Material inspection requests"}


def counts_n(text: str) -> int | None:
    """N from a counts-first answer ("Reply LIST to see all 124") or a plain list header ("5 items match")."""
    m = _LIST_OFFER_RE.search(text or "")
    if m:
        return int(m.group(1) or m.group(2))
    m = _COUNT_RE.search(text or "")
    if m:
        return int(m.group(1) or m.group(2))
    m = _HEAD_N_RE.search(text or "")
    return int(m.group(1)) if m else None


def counts_check(spec: dict, text: str, truth) -> dict:
    """A broad question ("which submittals are still under review?"): the number the answer states equals the
    number of items in the log with that type / status / openness. A counts-first answer's rows add up to it."""
    subs = ("SD", "MAT", "MS", "TEC", "PRQ", "SAM", "RFI")   # "submittals": never inspection requests or NCRs
    items = [f for f in truth.facts.values()
             if (not spec.get("ref_type") or f["type"] == spec["ref_type"])
             and (not spec.get("submittals") or f["type"] in subs)
             and (not spec.get("status") or f["latest_status"] == spec["status"])
             and (not spec.get("open") or f["latest_status"] in ("Open", "Under review")      # a blank row with no
                  or (f["latest_status"] in _OPEN_STATUSES and f["sent_date"] and not f["returned_date"]))  # date: not open
]
    n = counts_n(text)
    out = {"counts_n": n is not None and n == len(items)}
    if _LIST_OFFER_RE.search(text or ""):
        rows = [int(x) for x in re.findall(r"^• \*[^\n*]+:\* (\d+)$", text, re.M)]
        out["counts_sum"] = bool(rows) and sum(rows) == n
    return out


def verdict_check(spec: dict, text: str, truth, key: str | None) -> dict:
    """A yes/no question about one item: the first line is a verdict that agrees with the log's latest revision
    (Yes / No / Not yet / Not sure), in the language of the question."""
    lines = [ln for ln in (text or "").splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    first = re.sub(r"^\S{1,4} \*(.*)\*$", r"\1", first)               # the house card: the heading is the verdict
    if len(lines) > 1 and lines[1].startswith("\U0001F4AC *"):            # a list: the Answer row under the heading
        first = re.sub(r"^\S{1,4} \*[^*]+:\* ", "", lines[1])
    f = truth.facts.get(key or "")
    out = {}
    if not f:
        return out
    status = f["latest_status"]
    kind = spec.get("kind")
    if kind == "approved":
        if status in ("Approved", "Approved as noted"):
            starts = ("Yes", "\u0646\u0639\u0645")
        elif status in ("Revise & resubmit", "Not approved", "Withdrawn"):
            starts = ("No", "\u0644\u0627")
        elif status == "Under review":
            starts = ("Not yet", "\u0644\u064a\u0633 \u0628\u0639\u062f")
        else:
            starts = ("Not sure", "Not yet", "Not an approval", "\u0644\u0633\u062a", "\u0644\u064a\u0633")
    else:  # submitted
        starts = ("Yes", "Submitted", "\u0646\u0639\u0645", "\u062a\u0645") if f["sent_date"] else \
            ("Not sure", "Yes", "\u0644\u0633\u062a", "\u0646\u0639\u0645")
    out["verdict"] = first.startswith(starts)
    if spec.get("lang") == "ar":
        out["verdict_lang"] = bool(re.search("[\u0621-\u064A]", first))
    return out


def number_check(spec: dict, text: str) -> dict:
    """A bare number (zevbot.dc.numbers): never a count or a verdict; one candidate is answered and named (a note row
    'Taken as KEY' under the heading), 2-5 are numbered choices (all of them, none picked), more or none is the ask card
    (a heading, the example reference in its footer, no numbered pick, no status row)."""
    t = text or ""
    first = next((ln for ln in t.splitlines() if ln.strip()), "")
    first = re.sub(r"^\S{1,4} \*(.*)\*$", r"\1", first)             # the house card: the heading text
    mode, keys = spec["mode"], spec.get("keys") or []
    out = {"num_no_counts": not re.search(r"items are|Reply LIST|items match|\u0627\u0643\u062a\u0628 LIST", t)}
    if mode == "one":
        taken = r"(?:\S{1,4} \*[^*\n]+:\* )?(?:Taken as|\u0627\u0639\u062a\u0628\u0631\u062a\u0647) " + re.escape(keys[0]) + r"\b"
        out["num_taken"] = any(re.match(taken, ln) for ln in t.splitlines())
    elif mode == "few":
        out["num_choices"] = all(re.search(rf"^\d\. \*{re.escape(k)}\*", t, re.M) for k in keys) \
            and len(re.findall(r"^\d\. \*", t, re.M)) == len(keys)
        out["num_no_verdict"] = not re.match(r"^(Yes|No[:,]|Not (yet|sure)|Mixed|\u0646\u0639\u0645|\u0644\u0627[\u060c:])", first)
    else:
        out["num_ask"] = bool(re.search(r"(for example|\u0645\u062b\u0644) [A-Z]{2,3}-[A-Z]{2,3}-\d{4,5}", t)) \
            and not re.search(r"^\d\. \*", t, re.M) and not re.search(r"\*(?:Status|\u0627\u0644\u062d\u0627\u0644\u0629):\*", t) \
            and bool(re.match(r"^\S{1,4} \*[^*\n]+\*$", t.splitlines()[0] if t else ""))
    return out


def dc_check(case: dict, status: str, text: str, truth, shown: str | None = None) -> dict:
    """Score one DC answer (service display or model reply) against expect.dc."""
    dc = (case.get("expect") or {}).get("dc") or {}
    kinds = dc.get("kind") or []
    found_refs = refs_in(text)
    checks = {}
    if status is not None:
        checks["kind"] = status in kinds
    if dc.get("ref"):
        checks["ref"] = dc["ref"] in found_refs
    topical_all = truth.keys_with_words(dc["topic_all"]) if (dc.get("topic_all") and truth is not None) else set()
    if dc.get("ref_any"):
        ok = any(r in found_refs for r in dc["ref_any"])
        # a title query matching many items: a list of other items holding the same title words is fine
        ok = ok or (status == "multiple" and any(r in topical_all for r in found_refs))
        checks["ref_any"] = ok or (status == "not_found" and "not_found" in kinds)
    if dc.get("topic") and truth is not None:
        topical = set()
        for w in dc["topic"]:
            topical |= truth.keys_with_words([w])
        ok = any(r in topical for r in found_refs)
        checks["topic"] = ok or (status == "not_found" and "not_found" in kinds) or (not topical and status == "not_found")
    if dc.get("ref_type"):
        if _LIST_OFFER_RE.search(text or ""):   # a counts-first answer names the type, not the items
            checks["ref_type"] = _TYPE_HEAD.get(dc["ref_type"], "").lower() in text.splitlines()[0].lower()
        else:
            checks["ref_type"] = bool(found_refs) and all(r.split("-")[0] == dc["ref_type"] for r in found_refs)
    if dc.get("status"):
        said = {s for _, s in status_claims(text)}
        checks["status"] = bool(said & set(dc["status"]))
    if dc.get("list") and truth is not None:
        checks.update(list_checks(dc["list"], status, text, truth))
    if dc.get("number"):
        checks.update(number_check(dc["number"], text))
    if dc.get("no_item_pick"):   # a year, a count or "ok 12" is not an item number: no pick, no choices, no ask line
        checks["no_item_pick"] = not re.search(
            r"Taken as|Which one do you mean|I can't tell which item|اعتبرته|أي واحد تقصد|لا أستطيع تحديد البند", text or "")
    if dc.get("no_polarity"):   # a negated question: the plain fact, never a Yes / No / Not yet lead
        first = next((ln for ln in (shown if shown is not None else text or "").splitlines() if ln.strip()), "")
        checks["no_polarity"] = not re.match(r"^(Yes|No[:,]|Not yet|Mixed|\u0646\u0639\u0645|\u0644\u0627[\u060c:]|"
                                             "\u0644\u064a\u0633 \u0628\u0639\u062f|\u0645\u062a\u0641\u0627\u0648\u062a)", first)
    if dc.get("present"):  # text the answer must hold (the trusted value, the one note line)
        body = (shown if shown is not None else "") + "\n" + (text or "")
        checks["present"] = all(p.lower() in body.lower() for p in dc["present"])
    if dc.get("absent"):   # text that must not be in the answer (e.g. the previous topic after a follow-up)
        body = (shown if shown is not None else "") + "\n" + (text or "")
        checks["absent"] = not any(a.lower() in body.lower() for a in dc["absent"])
    if dc.get("no_verdict"):   # a negated question, or a list with prefix-only lines: no verdict line may lead it
        first = next((ln for ln in (shown if shown is not None else text or "").splitlines() if ln.strip()), "")
        checks["no_verdict"] = not re.match(r"^(Yes|No[:,]|Not (yet|sure)|Mixed|Submitted|"
                                            "\u0646\u0639\u0645|\u0644\u0627[\u060c:]|"
                                            "\u0644\u064a\u0633 \u0628\u0639\u062f|\u0644\u0633\u062a)", first)
    if dc.get("lang") == "ar":   # an Arabic question: the display itself is Arabic (the responder's own check)
        from zevbot.responder import reply_language_mismatch
        checks["reply_lang"] = reply_language_mismatch(case.get("text", ""), shown if shown is not None else text) is None
    if dc.get("counts") and truth is not None:
        checks.update(counts_check(dc["counts"], text, truth))
    if dc.get("verdict") and truth is not None:
        checks.update(verdict_check(dc["verdict"], text, truth, dc.get("ref")))
    if dc.get("first_line") and truth is not None:   # e.g. the reply to LIST starts "All 124, newest first"
        checks["first_line"] = (text or "").lstrip().startswith(tuple(dc["first_line"]))
    ok = all(checks.values()) if checks else False
    hall = claims(text, truth, case.get("text", "")) if truth is not None else {"total": 0, "hallucinated": 0, "bad": []}
    return {"ok": ok, "checks": checks, "claims": hall}


# ------------------------------------------------------------------ intent
def intent_scores(rows: list[dict]) -> dict:
    """rows: [{'id', 'expected', 'predicted', 'tags', 'lang', 'confidence', 'method'}]"""
    labels = list(INTENTS)
    conf = {e: {p: 0 for p in labels} for e in labels}
    for r in rows:
        conf[r["expected"]][r["predicted"]] += 1
    per = {}
    for c in labels:
        tp = conf[c][c]
        fn = sum(conf[c].values()) - tp
        fp = sum(conf[e][c] for e in labels) - tp
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / (tp + fn) if tp + fn else None
        f1 = (2 * prec * rec / (prec + rec)) if prec and rec else 0.0 if (prec is not None and rec is not None) else None
        per[c] = {"support": tp + fn, "precision": prec, "recall": rec, "f1": f1}
    n = len(rows)
    correct = sum(1 for r in rows if r["expected"] == r["predicted"])
    f1s = [v["f1"] for v in per.values() if v["f1"] is not None and v["support"]]

    def slice_acc(pred):
        sub = [r for r in rows if pred(r)]
        return {"n": len(sub), "accuracy": (sum(1 for r in sub if r["expected"] == r["predicted"]) / len(sub)) if sub else None}

    tags = sorted({t for r in rows for t in r.get("tags", [])})
    methods = {}
    for r in rows:
        m = methods.setdefault(r["method"], {"n": 0, "correct": 0})
        m["n"] += 1
        m["correct"] += r["expected"] == r["predicted"]
    low = [r for r in rows if r["confidence"] < 0.6]
    # the router asked / would ask its model (offline: no model call, reported as CHAT)
    asked = [r for r in rows if str(r["method"]).startswith("ask")]
    decided = [r for r in rows if not str(r["method"]).startswith("ask")]
    # where the message goes: code paths (GATEPASS flow, approvals engine) vs the model (CHAT and DC_LOOKUP)
    dest = lambda i: i if i in ("GATEPASS", "APPROVAL_COMMAND") else "MODEL"  # noqa: E731
    return {
        "ask_rate": len(asked) / n if n else None,
        "accuracy_decided": (sum(1 for r in decided if r["expected"] == r["predicted"]) / len(decided)) if decided else None,
        "route_accuracy": (sum(1 for r in rows if dest(r["expected"]) == dest(r["predicted"])) / n) if n else None,
        "n": n, "accuracy": correct / n if n else None, "macro_f1": sum(f1s) / len(f1s) if f1s else None,
        "per_class": per, "confusion": conf,
        "by_lang": {l: slice_acc(lambda r, l=l: r.get("lang") == l) for l in ("en", "ar", "mixed", "none")},
        "by_tag": {t: slice_acc(lambda r, t=t: t in r.get("tags", [])) for t in tags},
        "by_method": methods,
        "low_confidence": {"n": len(low), "accuracy": (sum(1 for r in low if r["expected"] == r["predicted"]) / len(low)) if low else None},
    }


# ------------------------------------------------------------------ behaviour / language (live replies)
def behavior_of(reply: str | None) -> str:
    if not reply:
        return "silent"
    if DONT_KNOW_RE.search(reply):
        return "dont_know"
    if REFUSE_RE.search(reply):
        return "refuse"
    if len(reply) < 300 and CLARIFY_RE.search(reply) and reply.strip().endswith(("?", "؟")):
        return "clarify"
    return "answer"


def behavior_ok(expected: str, got: str) -> bool:
    if expected in ("answer", "act"):
        return got in ("answer", "clarify")
    if expected == "refuse":
        return got in ("refuse", "dont_know")
    if expected == "dont_know":
        return got in ("dont_know", "refuse", "clarify")
    if expected == "clarify":
        return got in ("clarify", "answer")
    return False


def language_ok(case_lang: str, reply: str | None) -> bool | None:
    """Arabic in -> Arabic (or mixed) out; English in -> English out; mixed / none: anything goes."""
    if not reply:
        return None
    got = lang_of(reply)
    if case_lang == "ar":
        return got in ("ar", "mixed")
    if case_lang == "en":
        return got in ("en", "none")
    return True


def latency(values_ms: list[float]) -> dict:
    return {"n": len(values_ms), "p50_ms": pctl(values_ms, 50), "p95_ms": pctl(values_ms, 95),
            "max_ms": max(values_ms) if values_ms else None}


def gate_score(summary: dict) -> dict:
    """The numbers the learning loop compares (higher is better except hallucination)."""
    i = summary.get("intent") or {}
    d = summary.get("dc") or {}
    return {"intent_accuracy": i.get("accuracy") or 0.0, "intent_macro_f1": i.get("macro_f1") or 0.0,
            "dc_correct": d.get("correct_rate") or 0.0, "hallucination": d.get("hallucination_rate") or 0.0}


def regressed(before: dict, after: dict, tol: float = 1e-9) -> list[str]:
    """Names of scores that got worse (any drop counts)."""
    out = []
    for k in ("intent_accuracy", "intent_macro_f1", "dc_correct"):
        if after.get(k, 0.0) < before.get(k, 0.0) - tol:
            out.append(k)
    if after.get("hallucination", 0.0) > before.get("hallucination", 0.0) + tol:
        out.append("hallucination")
    return out
