"""Bug detectors and the strict style detector (bench/qa).

check_turn(): compares ONE turn's observable result (the messages and files the fake outbox recorded, the route, the
model calls) against the oracle computed from the data (generate.py / universe.py). Never reads the bot's own answer
back as the truth. Every finding is {"code", "sev", "detail"}.

style_findings(): the owner's style rules (18 Nov): a bold heading with one or two emojis on line 1, short labelled rows
or a list one item per line, no long lines, an italic footer where an action is expected, no debug text, no duplicated
words, no truncated titles; labels and icons consistent across the whole run.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from zevbot import transmittals as TX
from zevbot.housestyle import MAX_CHARS
from bench.qa.universe import (COMMENT, COMMENTED, COMMENT_KINDS, FULL, FULL_RETURNED, FRESH_CLEAN, FRESH_SIGNED,
                               fmt_date, key_of_full, parse_file_name)

CRITICAL, HIGH, MEDIUM, LOW = "CRITICAL", "HIGH", "MEDIUM", "LOW"
AR = re.compile(r"[؀-ۿ]")
EMOJI = re.compile("[\U0001F000-\U0001FAFF←-⯿⌀-⏿]️?")
SLOW_S = 5.0

# ---------------------------------------------------------------- what the bot said: the card family
_HEADS: dict[str, str] = {}
for _lang in ("en", "ar"):
    _t = TX.TEXT[_lang]
    for _k, _name in (("h_refused", "refused"), ("h_unknown", "unknown"), ("h_no_rev", "no_rev"),
                      ("h_no_log", "no_log"), ("h_too_large", "too_large"), ("h_failed", "failed"),
                      ("h_rev_unread", "rev_unread"), ("h_all", "all_revs"), ("h_topic_none", "topic_none"),
                      ("h_pick_again", "pick_again"), ("h_ask", "ask_ref"), ("h_confirm", "confirm")):
        _HEADS[_t[_k].strip("*")] = _name
_PATTERNS = [(re.compile(p), n) for p, n in (
    (r"^(?:Fetching|جاري جلب) ", "fetching"), (r"^(?:Still looking for|ما زلت أبحث عن) ", "still"),
    (r"^.+ not found$|^.+: غير موجودة$", "not_found"), (r"^.+ not available yet$|^.+: غير متوفرة بعد$", "not_yet"),
    (r"^.+ as a link$|^.+ كرابط$", "link"), (r"^Submittals matching |^التقديمات التي تطابق ", "topic_pick"),
    (r"^Cover sheets in the cache$", "all_revs"))]
_HEAD_TEXT = re.compile(r"^\S{1,4} \*([^*\n]+)\*")
_REF_FULL = re.compile(r"\bHVP-PLAZA-(?:SD|MAT|MS|TEC|PRQ|RFI|SAM|WIR|MIR|NCR|SOR|WFI|CVI)-[A-Z]{2,4}-NGB-KES-\d{4}\b")
_ROW_REF = re.compile(r"\*(?:Ref|المرجع):\*\s*(\S+)\s+\(?(?:Rev|المراجعة|مراجعة)\s+(\d+)")
_ROW_RET = re.compile(r"\*(?:Returned|الإرجاع):\*\s*(.+)$", re.M)
_ROW_STATUS = re.compile(r"\*(?:Status|الحالة):\*\s*(.+)$", re.M)
_ROW_SUB = re.compile(r"\*(?:Submitted|التقديم):\*\s*(.+)$", re.M)
_CODE = re.compile(r"\(Code ([A-D])\)")
CANT_SEND = re.compile(r"can'?t (?:send|attach|share)|cannot (?:send|attach|share)|unable to (?:send|attach)|"
                       r"(?:don'?t|do not) have (?:the )?(?:ability|access) to (?:send|attach)|text[- ]only|"
                       r"as an ai\b|i'?m (?:just )?a (?:language model|text)|لا أستطيع إرسال|لا يمكنني إرسال", re.I)
DEBUG = re.compile(r"Traceback|\bNone\b|\bnull\b|\bNaN\b|\bundefined\b|\{[a-z_]+\}|\{\}|%[sd]\b|\[object|\bTODO\b|"
                   r"<class|Error:|Exception|\bu'|\bb'|\\n|\\u[0-9a-f]{4}|\[\]|\(\)|dict_|tuple\(|0x[0-9a-f]{6}", re.I)
DUP_WORD = re.compile(r"(?<![\w*])([A-Za-zÀ-ÿ؀-ۿ]{3,})\s+\1(?![\w])", re.I)


def head_of(text: str) -> str:
    m = _HEAD_TEXT.match(text or "")
    return m.group(1) if m else ""


def family(text: str) -> str:
    """The card family of a message ('unknown', 'topic_pick', 'not_found', 'fetching', ...), 'other' when none."""
    h = head_of(text)
    if h in _HEADS:
        return _HEADS[h]
    for rx, name in _PATTERNS:
        if rx.match(h):
            return name
    if h.endswith("?") and "Send this" in h:
        return "confirm"
    return "other"


def refs_in(text: str) -> list[str]:
    return TX.list_refs(text or "")


def mask(text: str) -> str:
    """Examples that go into a committed report: real refs and titles masked (the shape stays)."""
    t = str(text or "")
    t = re.sub(r"\b(SD|MAT|MS|TEC|PRQ|RFI|SAM|WIR|MIR|NCR|SOR|WFI|CVI)-([A-Z]{2,4})-\d{4}\b", r"\g<1>-\g<2>-0NNN", t)
    t = re.sub(r"\bHVP-PLAZA-([A-Z]+)-([A-Z]{2,4})-NGB-KES-\d{4}\b", r"HVP-PLAZA-\g<1>-\g<2>-NGB-KES-0NNN", t)
    t = re.sub(r"(\*(?:Title|العنوان):\*\s*)(.+)", r"\g<1>‹title›", t)
    t = re.sub(r"(Submittals matching )(.+?)(\*)", r"\g<1>‹topic›\g<3>", t)
    t = re.sub(r"(\d+\. \*[^*]+\*)( · .+)", r"\g<1> · ‹title›", t)
    return t


# ---------------------------------------------------------------- observed outcome of a turn
def observed(turn) -> dict:
    """{"outcome", "families", "files": [(key, rev, kind)], "refs": [...]}: outcome in files | <card family> | chat |
    submittals | silent | error."""
    fams = [family(x) for x in turn.texts]
    files = []
    for f in turn.files:
        p = parse_file_name(f["name"])
        files.append((key_of_full(p[0]), p[1], p[2]) if p else (None, None, f["name"]))
    if turn.error:
        out = "error"
    elif files:
        out = "files"
    else:
        finals = [x for x in fams if x not in ("fetching", "still")]
        if finals:
            out = finals[-1]
        elif fams:
            out = fams[-1]
        elif turn.model_calls:
            out = "chat"
        else:
            out = turn.route() if turn.route() in ("submittals", "dropped") else "silent"
    if out == "other" and turn.route() == "submittals":
        out = "submittals"
    if out == "other" and turn.route() == "file_request":
        out = "file_request"
    if out == "other" and turn.model_calls:
        out = "chat"
    return {"outcome": out, "families": fams, "files": files, "route": turn.route()}


# ---------------------------------------------------------------- the oracle comparison
def _f(code, sev, detail, **kw):
    return {"code": code, "sev": sev, "detail": detail, **kw}


def check_turn(case: dict, i: int, turn, exp: dict, ob: dict, U, ctx: dict) -> list[dict]:
    """Findings for one turn. ctx: results of earlier turns of the case ({"obs": [...], "turns": [...]})."""
    out: list[dict] = []
    want = exp.get("outcome")
    got = ob["outcome"]
    allow = set(exp.get("allow") or [])
    texts = turn.texts

    def bad(code, sev, detail):
        out.append(_f(code, sev, detail))

    # ---- universal
    if turn.error:
        bad("exception", CRITICAL, turn.error.splitlines()[0][:160])
    if turn.elapsed_s > SLOW_S:
        bad("slow", MEDIUM, f"{turn.elapsed_s:.1f}s")
    if turn.refused:
        bad("lost_message", HIGH, f"outbox refused {len(turn.refused)} message(s): {turn.refused[0].get('reason')}")
    for t in texts + [f["caption"] for f in turn.files]:
        if len(t) > MAX_CHARS:
            bad("over_1000", HIGH, f"{len(t)} chars: {head_of(t)[:50]}")
        if CANT_SEND.search(t):
            bad("false_claim_cant_send", HIGH, "the bot says it cannot send files")
    names = [f["name"] for f in turn.files]
    if len(set(names)) != len(names):
        bad("duplicate_file", HIGH, "the same file sent twice in one turn")
    if len(set(texts)) != len(texts):
        bad("duplicate_text", MEDIUM, "the same message sent twice in one turn")
    if turn.model_calls and "chat" not in allow and want not in ("not_file", "status_dc", "chat") and exp.get("strict_no_chat", True) \
            and want in ("files", "miss", "unknown", "no_rev", "pick", "pick_served", "refused", "confirm",
                         "all_revs", "submittals", "file_request"):
        bad("file_intent_in_chat", HIGH, f"expected {want}, the text fell to the chat model")
    # a text from the model stub must never carry a file claim; the stub's own text is the marker
    lang = exp.get("lang")
    if lang == "ar" and got not in ("chat", "silent", "dropped", "error"):
        if texts and not any(AR.search(t) for t in texts):
            bad("arabic_in_english_out", MEDIUM, "Arabic request, English-only reply")
    # more than one message for one event: the progress cards are counted apart (they are by design, but they are spam)
    core = [x for x in texts if family(x) not in ("fetching", "still")]
    prog = [x for x in texts if family(x) in ("fetching", "still")]
    if prog:
        bad("progress_cards", MEDIUM if len(prog) > 1 or core else LOW,
            f"{len(prog)} progress card(s) + {len(core)} text(s) + {len(turn.files)} file(s) for one request")
    if got == "files":
        if core and want in ("files", "pick_served", "option_served"):
            bad("extra_messages", MEDIUM, f"{len(core)} text card(s) besides the {len(turn.files)} file(s): "
                + ", ".join(family(x) for x in core))
    elif len(core) > 1:
        bad("extra_messages", MEDIUM, f"{len(core)} result cards for one event: " + ", ".join(family(x) for x in core))
    # ---- outcome vs oracle
    if want == "files" or want == "miss":
        want_files = exp.get("files") or []
        key, rev = exp["ref"], exp["rev"]
        if got == "files":
            kinds = []
            for fk, fr, fkind in ob["files"]:
                if fk != key:
                    bad("wrong_ref_file", CRITICAL, f"asked {key}, sent a file of {fk}")
                elif fr != rev:
                    bad("wrong_rev_file", HIGH, f"asked rev {rev}, sent rev {fr} ({fkind})")
                else:
                    kinds.append(fkind)
            if want == "miss":
                if not (allow & {"files"}):
                    bad("unexpected_file", MEDIUM,
                        f"cache holds no {exp.get('kind')} of {key} rev {rev}, sent {sorted(kinds)}")
            elif sorted(kinds) != sorted(want_files):
                bad("wrong_kind", LOW if "files" in allow else HIGH, f"wanted {exp.get('kind')} -> {sorted(want_files)}, sent {sorted(kinds)}")
        else:
            if want == "files":
                if got in ("not_found", "not_yet", "unknown", "no_rev", "refused", "chat", "silent", "error",
                           "other"):
                    code = {"chat": "file_intent_in_chat", "silent": "no_answer", "refused": "wrong_refusal",
                            "unknown": "wrong_not_logged", "no_rev": "wrong_no_rev"}.get(got, "missing_file")
                    bad(code, HIGH if code != "missing_file" else HIGH,
                        f"wanted {exp.get('kind')} {want_files} of {key} rev {rev}, got {got}")
                else:
                    bad("wrong_outcome", HIGH, f"wanted files of {key}, got {got}")
            else:                                           # miss: a card is right; a chat / silence is not
                if got in ("chat", "silent", "error", "refused", "unknown", "no_rev"):
                    bad("wrong_outcome", HIGH, f"nothing cached for {key} rev {rev}; got {got}")
    elif want == "unknown":
        if got != "unknown" and got not in allow:
            if got == "files":
                bad("file_for_unlogged_ref", CRITICAL, f"not a logged reference, sent "
                    f"{[x[0] for x in ob['files']]}")
            else:
                bad("wrong_outcome", HIGH, f"not logged: expected 'Not in MASTER LOGS' card, got {got}")
        if exp.get("forbid_ref") and any(fk == exp["forbid_ref"] for fk, _r, _k in ob["files"]):
            bad("wrong_ref_file", CRITICAL, f"typo resolved to another submittal's file ({exp['forbid_ref']})")
    elif want == "no_rev":
        if got != "no_rev" and got not in allow:
            bad("wrong_outcome", HIGH, f"revision not logged: expected 'Revision not in MASTER LOGS', got {got}")
    elif want == "refused":
        if got != "refused":
            bad("wrong_outcome" if got != "files" else "permission_leak", CRITICAL if got == "files" else HIGH,
                f"role {case['role']}: expected a refusal, got {got}")
    elif want == "silent":
        if got == "files":
            bad("permission_leak", CRITICAL, f"role {case['role']} received a file")
        elif got not in ("silent", "dropped") and got not in allow:
            bad("wrong_outcome", MEDIUM, f"role {case['role']}: expected silence, got {got}")
    elif want == "pick":
        n_loose = len(exp.get("loose_refs") or exp.get("list_refs") or [])
        if got == "confirm" and (exp.get("n_hits") == 1 or n_loose == 1):
            # one match is one 'Send this?' card, not a one-item list (19 Nov, the chat-acts lane): it names the item
            cards = [k for x in texts for m in _REF_FULL.findall(x) for k in [key_of_full(m)] if k]
            if exp.get("must_include") and exp["must_include"] not in cards:
                bad("pick_missing_candidate", HIGH, f"{exp['must_include']} is the title match, the card names {cards[:2]}")
        elif got != "topic_pick":
            bad("wrong_outcome", HIGH, f"expected a numbered pick, got {got}")
            if got == "files":
                pass
        else:
            shown = [k for x in texts for k in refs_in(x)]
            hits = exp.get("list_refs") or []
            if exp.get("must_include") and exp["must_include"] not in shown:
                bad("pick_missing_candidate", HIGH, f"{exp['must_include']} is a title match, not in the list")
            extra = [k for k in shown if k not in set(exp.get("loose_refs") or hits)]
            if extra and exp.get("n_hits") is not None:
                bad("pick_wrong_candidate", HIGH, f"listed {extra[:3]} which do not match")
            missing = [k for k in hits if k not in set(shown)]
            if exp.get("n_hits", 99) <= 9 and missing:
                bad("pick_truncated", MEDIUM, f"{len(hits)} titles hold the word, the list shows {len(shown)}: "
                    f"{len(missing)} cannot be reached")
    elif want in ("pick_served", "option_served"):
        ti, n = exp["pick"]
        prev = ctx["turns"][ti]
        if want == "pick_served":
            lst = [k for x in prev.texts for k in refs_in(x)]
            if n > len(lst):
                bad("oracle_error", LOW, "list shorter than the picked number")
            elif got != "files" and got not in ("not_found", "not_yet"):
                bad("wrong_outcome", HIGH, f"number {n} of the list: expected the file, got {got}")
            else:
                key = lst[n - 1]
                latest = max(U.revs[key])
                kind = exp.get("kind") or ""
                _w, files_ = U.expected_send(key, latest, kind)
                wrong = [x for x in ob["files"] if x[0] != key]
                if wrong:
                    bad("wrong_ref_file", CRITICAL, f"pick {n} was {key}, sent a file of {wrong[0][0]}")
                elif got == "files":
                    kinds = sorted(x[2] for x in ob["files"] if x[1] == latest)
                    if kinds != sorted(files_):
                        bad("wrong_kind", HIGH, f"pick {n} ({kind or 'plain'}): wanted {sorted(files_)}, sent {kinds}")
                elif files_:
                    bad("missing_file", HIGH, f"{key} has {files_} cached, got {got}")
        else:
            if got != "files":
                bad("wrong_outcome", HIGH, f"option {n} of the not-found card: expected the file, got {got}")
            elif exp.get("ref") and any(x[0] != exp["ref"] for x in ob["files"]):
                bad("wrong_ref_file", CRITICAL, "option pick sent another submittal's file")
    elif want == "pick_again":
        if got != "pick_again":
            bad("wrong_outcome", HIGH, f"a number beyond the list: expected 'Choose a number', got {got}")
    elif want == "confirm":
        if got != "confirm":
            bad("wrong_outcome", HIGH, f"expected a 'Send this?' proposal, got {got}")
        elif exp.get("ref") and not any(exp["ref"] in x or exp["ref"].replace("-", " ") in x for x in texts) \
                and not any(exp["ref"].split("-")[2][-4:] in x for x in texts):
            bad("wrong_ref_proposal", HIGH, "the proposal names another submittal")
    elif want == "submittals":
        if ob["route"] != "submittals":
            if got == "silent" and case["role"] in ("approver", "viewer", "unknown"):
                pass
            else:
                bad("list_not_answered", HIGH, f"a list question must be answered from code, got {got} "
                    f"(role {case['role']})")
    elif want == "file_request":
        if got != "file_request":
            bad("wrong_outcome", HIGH, f"a file request must be answered from code, got {got}")
    elif want == "all_revs":
        if got not in ("all_revs", "files"):
            bad("wrong_outcome", MEDIUM, f"all revisions asked: got {got}")
    elif want == "status_dc":
        if got == "files":
            bad("status_sent_file", HIGH, "a status question sent a file")
        elif got != "chat" and ob["route"] != "submittals":
            bad("status_not_dc", HIGH, f"a status question did not reach the DC lookup (got {got})")
    elif want == "not_file":
        if got == "files" and "files" not in allow:
            bad("file_for_chitchat", HIGH, f"chit-chat triggered a file send: {sorted(x[0] or '?' for x in ob['files'])}")
        elif got not in allow and got not in ("chat", "silent", "dropped", "status_dc", "submittals"):
            bad("chitchat_card", MEDIUM, f"chit-chat/other text answered with a '{got}' card")
        if exp.get("no_resend") and got == "files":
            prev = ctx["turns"][i - 1] if i else None
            if prev is not None and prev.files and [f["name"] for f in prev.files] == [f["name"] for f in turn.files]:
                bad("resend_after_used", MEDIUM, "a used pick / yes sent the same file(s) again")
        if exp.get("strict_no_chat") and got == "chat":
            bad("file_intent_in_chat", MEDIUM, "a cover-sheet request for a non-submittal type fell to the chat model")
    # ---- fact checks of every card / caption against MASTER LOGS
    out += fact_findings(turn, U)
    return out


# ---------------------------------------------------------------- facts: the log's code and dates
def fact_findings(turn, U) -> list[dict]:
    return fact_pieces([(x, None) for x in turn.texts] + [(f["caption"], f["name"]) for f in turn.files], U)


def fact_pieces(pieces, U) -> list[dict]:
    out = []
    for text, fname in pieces:
        m = _ROW_REF.search(text)
        if not m:
            continue
        key = key_of_full(m.group(1))
        rev = int(m.group(2))
        rec = (U.revs.get(key) or {}).get(rev)
        if rec is None:
            out.append(_f("fact_unknown_rev", HIGH, f"{key} rev {rev}: not in MASTER LOGS but shown"))
            continue
        if fname:
            p = parse_file_name(fname)
            if p and (key_of_full(p[0]) != key or p[1] != rev):
                out.append(_f("caption_file_mismatch", HIGH, f"caption {key} rev {rev} vs file name {fname[:40]}"))
        c = _CODE.search(text)
        if c and rec.code in ("A", "B", "C", "D") and c.group(1) != rec.code:
            out.append(_f("fact_code", CRITICAL, f"{key} rev {rev}: log code {rec.code}, card says {c.group(1)}"))
        if c and rec.code not in ("A", "B", "C", "D") and rec.code:
            out.append(_f("fact_code", HIGH, f"{key} rev {rev}: log code {rec.code!r}, card says Code {c.group(1)}"))
        r = _ROW_RET.search(text)
        if r and not AR.search(r.group(1)):
            want = fmt_date(rec.returned) if rec.returned else ""
            got_d = re.sub(r"\s*\(.*$", "", r.group(1)).strip()
            if got_d != want and not (not want and got_d in ("Not yet", "Date not logged", "Not logged")):
                out.append(_f("fact_returned_date", HIGH,
                              f"{key} rev {rev}: log returned {want or 'none'}, card says {got_d}"))
        s = _ROW_SUB.search(text)
        if s and not AR.search(s.group(1)):
            want = fmt_date(rec.sent) if rec.sent else ""
            got_s = re.sub(r"\s*\(.*$", "", s.group(1)).strip()
            if got_s != want and got_s not in ("Not logged",):
                out.append(_f("fact_submitted_date", HIGH,
                              f"{key} rev {rev}: log submitted {want or 'none'}, card says {got_s}"))
        if c is None and _ROW_STATUS.search(text) and "Under review" in text and rec.is_returned:
            out.append(_f("fact_status", CRITICAL, f"{key} rev {rev}: returned in the log, card says under review"))
        if c is not None and not rec.is_returned and rec.code in ("UR", "O", ""):
            out.append(_f("fact_status", HIGH, f"{key} rev {rev}: not returned in the log, card shows a code"))
    return out


# ---------------------------------------------------------------- the strict style detector
ACTION_FAMILIES = {"unknown", "no_rev", "refused", "topic_pick", "topic_none", "pick_again", "ask_ref", "confirm",
                   "not_found", "not_yet", "failed", "no_log", "rev_unread", "all_revs", "too_large", "link"}
_ROWLINE = re.compile(r"^(?:\S{1,4} |• )\*[^*\n]+:\*(?: .*)?$")
_ITEMLINE = re.compile(r"^\d{1,2}\. .+$")
_FOOTLINE = re.compile(r"^_[^_\n].*_$")
_BULLET = re.compile(r"^(?:•|-) ")
_ROWLABEL = re.compile(r"^(\S{1,4}|•) \*([^*\n]+):\*")


def style_findings(text: str, fam: str = "", is_caption: bool = False) -> list[tuple[str, str]]:
    """[(rule, detail)] of every owner-style rule the message breaks ([] = clean)."""
    out: list[tuple[str, str]] = []
    lines = text.split("\n")
    first = lines[0]
    if not re.search(r"\*[^*\n]+\*", first):
        out.append(("no_bold_heading", first[:50]))
    else:
        n = len(EMOJI.findall(first))
        if n == 0:
            out.append(("heading_no_emoji", first[:50]))
        elif n > 2:
            out.append(("heading_emoji_count", f"{n} emojis in the heading"))
        if not (_HEAD_TEXT.match(first) or re.match(r"^\*[^*\n]+\*\s*\S{0,4}$", first)):
            out.append(("heading_not_pure", first[:60]))
    body = lines[1:]
    plain = [ln for ln in body if ln and not (_ROWLINE.match(ln) or _ITEMLINE.match(ln) or _FOOTLINE.match(ln)
                                              or _BULLET.match(ln))]
    for ln in plain:
        out.append(("plain_line", ln[:60]))
    for ln in lines:
        if len(ln) > 160 and not re.match(r"^\S{1,4} \*(?:Title|العنوان):\*", ln) and not ln.startswith("•"):
            out.append(("line_over_160", f"{len(ln)} chars: {ln[:40]}"))
        if _ITEMLINE.match(ln) and re.search(r"\s\d{1,2}\. \*", ln):
            out.append(("items_side_by_side", ln[:60]))
        if len(set(re.findall(r"\b(?:SD|MAT|MS|TEC|PRQ|RFI|SAM)-[A-Z]{2,4}-\d{4}\b", ln))) >= 2 and not \
                _ITEMLINE.match(ln):
            out.append(("refs_side_by_side", ln[:60]))
    if (fam in ACTION_FAMILIES or any(_ITEMLINE.match(ln) for ln in body)) and not is_caption:
        if not _FOOTLINE.match(lines[-1]):
            out.append(("no_italic_footer", lines[-1][:60]))
    if DEBUG.search(text):
        out.append(("debug_text", DEBUG.search(text).group(0)))
    for m in DUP_WORD.finditer(text):
        out.append(("duplicated_word", m.group(0)))
    for ln in lines:
        if re.match(r"^(?:\S{1,4}|•) \*(?:Title|العنوان):\*", ln) and (ln.rstrip().endswith(("…", "...")) or "… (was" in ln):
            out.append(("truncated_title", ln[-40:]))
        elif "…" in ln and not _FOOTLINE.match(ln) and not re.match(r"^\S{1,4} \*[^*]+:\*", ln):
            out.append(("truncated_item_title", ln[:60]))
    if len(EMOJI.findall(text)) > 4:
        out.append(("emoji_density", f"{len(EMOJI.findall(text))} emojis in one message"))
    if len(text) > MAX_CHARS:
        out.append(("over_1000", str(len(text))))
    return out


def label_icons(text: str) -> list[tuple[str, str]]:
    """[(label, icon)] of every labelled row (for the consistency check across the run)."""
    return [(m.group(2), m.group(1)) for ln in text.split("\n") if (m := _ROWLABEL.match(ln))]


def icon_consistency(counter: dict[str, Counter]) -> list[dict]:
    """A label that appears with more than one icon is inconsistent (Status legitimately varies with the code)."""
    out = []
    for label, c in counter.items():
        if label in ("Status", "الحالة", "Kind", "النوع"):
            continue
        if len(c) > 1:
            out.append({"label": label, "icons": dict(c)})
    return out


def posthoc(rec: dict) -> list[dict]:
    """Detectors that need only the stored texts and file names of a case record (so a new rule needs no new run)."""
    out = []
    for i, t in enumerate(rec.get("turns", [])):
        texts, files = t.get("texts", []), t.get("files", [])
        if any("The cover only" in x or "الغلاف فقط" in x for x in texts) and                 any(" Full submittal" in f for f in files):
            out.append({"code": "false_claim_cover_only", "sev": MEDIUM, "turn": i,
                        "detail": "the card says 'Sent: The cover only' while the full submittal was sent"})
    return out
