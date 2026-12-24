"""Knowledge vault (brain phase 1): an Obsidian-compatible folder of cited markdown notes, built from local sources.

    python -m zevbot.brain.vault build [--vault DIR] [--config FILE] [--dry-run]
    python -m zevbot.brain.vault stats [--vault DIR]

Sources (all read-only):
  * the owner's skills (SKILL.md + reference files): rule / step / example / lesson / term notes, one per heading
    chunk or numbered step, every line cited as `file § heading Lnn`;
  * MASTER LOGS through zevbot.dc.masterlogs (byte-copy then parse the copy; the workbook is never opened for writing):
    one submittal note per reference key (all revisions, each row cited `sheet + row`), letter notes when the
    workbook has a letter log, term notes per reference type;
  * the Gmail index (sqlite, opened read-only): subject / refs / date / direction / sender DOMAIN only, never a body
    or an address. Mails are cited by index id and attach to submittal notes; frequent external domains become
    sub-contractor notes;
  * (brain.vault.files) the file index, metadata only, never file contents: server files under the submittals tree
    and mail attachments that carry a reference (name, folder under the tree, revision, kind, date). They attach to the
    submittal note; a reference MASTER LOGS does not hold gets its own `file` note.

Excluded by hard rule: anything whose path or sheet name contains "Accounts" (Accounts Data), plus passwords,
verification codes, phone numbers / JIDs, personal ID numbers and vehicle plates (`redact`).

Each note has YAML frontmatter (type, ref, source, updated, hash) and `[[wiki links]]`. The build is incremental:
a note is rewritten only when its content hash changed; notes no source produces any more are removed. Output
lives outside Git (zevbot-state/brain/vault). The brain only reads this; nothing here sends or approves.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

if __name__ == "__main__":      # the profile follows --config; it must be chosen before any module reads it
    from zevbot import profile as _profile
    _profile.select_from_argv()

from zevbot import profile as P

SKILL_NAMES = P.get_strs("vault.skill_names")
NOTE_TYPES = ("rule", "step", "example", "lesson", "term", "submittal", "letter", "subcontractor", "file")
INDEX_NAME = ".recall.sqlite"
CHUNK_CHARS = 1600
MAX_LINKS = 8
MAIL_PER_REF = 8
OWN_DOMAINS = set(P.get_strs("mail.own_domains"))
FREE_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "yahoo.com", "icloud.com",
                "email.openai.com", ""}
_LETTER_TYPES = {"LTR", "LET", "LTT", "LETTER"}


# --------------------------------------------------------------------------- exclusion + redaction

def excluded(*parts) -> bool:
    """True when any path / sheet / label contains 'Accounts' (the owner's Accounts Data is never read)."""
    return any("accounts" in str(p or "").lower() for p in parts)


_RX_JID = re.compile(r"\b\d[\d-]{6,}@(?:s\.whatsapp\.net|g\.us|lid)\b")
_RX_EID = re.compile(r"\b784[-\s]?\d{4}[-\s]?\d{7}[-\s]?\d\b")
_RX_PLUS_PHONE = re.compile(r"(?<![\w])\+\d[\d ()\-]{7,}\d")
_RX_LOCAL_PHONE = re.compile(r"\b(?:00)?971[\d ]{8,12}\b|\b0\d{2}[\s-]?\d{3}[\s-]?\d{4}\b")
_RX_LONG_DIGITS = re.compile(r"(?<![\w.-])\d{9,}(?![\w-])")
_RX_PLATE = re.compile(r"(?i)\b(plates?(?:\s*(?:no|number)\b)?|number plate|veh(?:icle)?\.?\s*(?:no|number|#))(?![A-Za-z])(\s*[.:#=-]{0,2}\s*)"
                       r"(?:[A-Z]{1,3}[\s-]?)?\d{1,5}(?:[\s-]?[A-Z])?\b")
_RX_SECRET = re.compile(r"(?i)\b(password|passcode|passwd|pwd|pin|otp|api[ _-]?key|token|secret)\b(\s*(?:is|=|:)\s*)\S+")
_RX_CODE = re.compile(r"(?i)\b(verification code|security code|one[- ]time code|otp|code)\b(\s*(?:is|=|:)?\s*)\d{4,8}\b")
# any other wording ("password for the portal is X", "pw X", "الرقم السري X"): everything after the word goes, to the end of
# the line or the citation. Too much hidden is better than a password shown.
_RX_PASSWORD_REST = re.compile(
    r"(?i)(\b(?:pass-?words?|passcode|passwd|pwd|credentials)\b(?![\s-]*(?:protect|policy|reader))"
    r"|\bpw\b(?=\s*(?:[:=]|is\b)|\s+\S*[\d@#$!%&*])"
    r"|\bpin\b(?=[^\n.;]{0,40}?(?:\bis\b|[:=])\s*\d)|\blog-?in(?:\s+details)?(?=\s*[:=])"
    r"|كلم(?:[ةه]|ات)\s*(?:ال)?(?:مرور|سر)|(?:ال)?(?:رقم|رمز)\s*(?:ال)?سري|(?:ال)?باسو?ورد)"
    r"((?:[^\S\n]*[:=-]?[^\S\n]*\n)?(?:(?!\(src:)[^\n])+)")
_RX_CODE_LINE = re.compile(r"(?i)verification code|security code|one[- ]time code|\botp\b|(?:login|log-in|sign-in) code|"
                           r"code to (?:log|sign)[- ]?in|your code|\bcode\b[^\n]{0,30}?(?:\bis\b|[:=])\s*\d{4,8}\b|"
                           r"رمز\s*(?:التحقق|الدخول)")
_RX_CODE_NUMBER = re.compile(r"(?<![\w./-])\d{4,8}(?![\w/-]|\.\d)")
_RX_KEYS = re.compile(r"\b(?:sk|ghp|gho|xox[abp])[-_A-Za-z0-9]{16,}")
_RX_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_FREEMAIL = re.compile(r"^(?:gmail|googlemail|hotmail|outlook|yahoo|ymail|icloud|me|mac|live|msn|aol|proton|"
                       r"protonmail|pm|gmx|yandex|zoho|mail|inbox)\.")
def is_freemail(domain: str) -> bool:
    return bool(_FREEMAIL.match(domain.lower() + "."))


class Allow(frozenset):
    """Email policy for `redact(allow=)`: the business domains whose mailboxes may appear in notes, plus `mask_free`
    (default True): False keeps free-mail addresses as written too (the owner's choice; everything else stays masked)."""
    mask_free = True


def norm_allow(domains, mask_free: bool = True):
    """None = every non-free-mail domain is kept (and free-mail masked); else an Allow set."""
    if domains is None:
        return None
    out = Allow(str(d).lower().lstrip("@") for d in domains)
    out.mask_free = bool(mask_free)
    return out


def _mask_email(allow):
    mask_free = getattr(allow, "mask_free", True)

    def mask(m) -> str:
        if not mask_free:
            return m.group(0)                      # the owner keeps every address; phones/IDs/secrets are masked later
        dom = m.group(1).lower()
        if is_freemail(dom):
            return "<name>@<freemail>"
        if allow is not None and dom not in allow:
            return f"<name>@{dom}"
        return m.group(0)
    return mask


def email_domains(text: str) -> set:
    return {m.group(1).lower() for m in _RX_EMAIL.finditer(text or "") if not is_freemail(m.group(1))}


_RX_ACC_TOKEN = re.compile(r"""[^\s"'`<>|]*[Aa]ccounts[^\s"'`<>|]*""")


def redact(text: str, allow=None) -> str:
    """Mask phones / JIDs / ID numbers / plates / secrets / Accounts paths. Dates and references are untouched."""
    t = str(text or "")
    t = _RX_JID.sub("[jid]", t)
    t = _RX_EMAIL.sub(_mask_email(allow), t)
    t = _RX_EID.sub("[id]", t)
    t = _RX_SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[secret]", t)
    t = _RX_CODE.sub(lambda m: f"{m.group(1)}{m.group(2)}[secret]", t)
    t = _RX_KEYS.sub("[secret]", t)
    t = _RX_PLUS_PHONE.sub("[phone]", t)
    t = _RX_LOCAL_PHONE.sub("[phone]", t)
    t = _RX_LONG_DIGITS.sub("[number]", t)
    t = _RX_PLATE.sub(lambda m: f"{m.group(1)}{m.group(2)}[plate]", t)
    t = _RX_ACC_TOKEN.sub("[excluded]", t)
    t = "\n".join(_RX_CODE_NUMBER.sub("[secret]", ln) if _RX_CODE_LINE.search(ln) else ln for ln in t.split("\n"))
    t = _RX_PASSWORD_REST.sub(lambda m: f"{m.group(1)} [secret]" + "".join(      # the other masks' tags stay readable
        " " + x for x in re.findall(r"\[(?:plate|phone|id|jid|number|excluded)\]", m.group(2))), t)
    return t


# --------------------------------------------------------------------------- note model

def slug(s: str, maxlen: int = 60) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(s).lower()).strip("-")
    return s[:maxlen].strip("-") or "x"


@dataclass
class Note:
    id: str
    type: str
    title: str
    ref: str
    source: str
    facts: list[str] = field(default_factory=list)      # every fact line already carries its (src: ...) citation
    links: set = field(default_factory=set)             # ids of related notes
    keywords: str = ""                                  # extra search text (not shown as facts)


def cite_skill(rel: str, heading: str, line: int) -> str:
    return f"(src: {rel} § {heading} L{line})"


def cite_row(label: str, sheet: str, row: int) -> str:
    return f"(src: {label} | sheet {sheet} | row {row})"


def cite_mail(mid: str) -> str:
    return f"(src: mail-index id={mid})"


def cite_file(sha: str | None, row: int | None = None) -> str:
    return f"(src: file-index sha={sha[:12]})" if sha else f"(src: file-index row={row})"


# --------------------------------------------------------------------------- skills

_H = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_NUM = re.compile(r"^\s{0,3}\d+[.)]\s+")
_RX_LESSON = re.compile(r"(?i)lesson|mistake|do not repeat|learned")
_RX_EXAMPLE = re.compile(r"(?i)example|worked|sample|e\.g\.|case study")
_RX_STEP = re.compile(r"(?i)\bsteps?\b|workflow|procedure|how to|checklist|process")
_RX_GLOSSARY_HEAD = re.compile(r"(?i)terms|glossary|abbrev|definitions?|legend|codes|vocabulary")
_RX_TERM_LINE = re.compile(r"^\s*[-*]?\s*\*\*([^*]{2,40})\*\*\s*(?:=|–|—)\s*(.{5,})")
_RX_ACRONYM = re.compile(r"\b([A-Z]{2,5})\s*\(([A-Z][A-Za-z/ ]{4,45})\)")


def skill_files(home: Path | None = None) -> list[tuple[str, Path, str]]:
    """[(skill name, file, label)] for the six skills: SKILL.md first, then reference .md files. Accounts paths skipped."""
    home = home or Path.home()
    root = home / ".claude"
    out: list[tuple[str, Path, str]] = []
    for name in SKILL_NAMES:
        base = root / "skills" / name
        if not (base / "SKILL.md").is_file():
            found = [p for pat in (f"skills/*/*/{name}/SKILL.md", f"plugins/*/*/*/{name}/SKILL.md",
                                   f"plugins/*/*/*/*/{name}/SKILL.md")
                     for p in sorted(root.glob(pat))]
            base = found[0].parent if found else base
        if not (base / "SKILL.md").is_file():
            continue
        files = [base / "SKILL.md"] + sorted((base / "references").glob("*.md"))
        for f in files:
            if excluded(f):
                continue
            out.append((name, f, f"{name}/{f.relative_to(base).as_posix()}"))
    return out


def _classify(path_heads: list[str], numbered: bool) -> str:
    joined = " > ".join(path_heads[1:])           # the document's own h1 title never decides the type
    if _RX_LESSON.search(joined):
        return "lesson"
    if _RX_EXAMPLE.search(joined):
        return "example"
    if numbered:
        return "step"
    return "rule"


def _strip_frontmatter(lines: list[str]) -> tuple[list[str], int, dict]:
    if lines and lines[0].strip() == "---":
        for i in range(1, min(len(lines), 40)):
            if lines[i].strip() == "---":
                meta = {}
                for ln in lines[1:i]:
                    k, _, v = ln.partition(":")
                    if _ and k.strip() in ("name", "description"):
                        meta[k.strip()] = v.strip()
                return lines[i + 1:], i + 1, meta
    return lines, 0, {}


def parse_skill(skill: str, text: str, rel: str, allow=None) -> list[Note]:
    """One skill file -> rule / step / example / lesson / term notes. Pure function of the text."""
    raw = text.splitlines()
    body, offset, meta = _strip_frontmatter(raw)
    notes: list[Note] = []
    stack: list[tuple[int, str]] = []
    seq: dict[str, int] = {}
    units: list[tuple[list[str], str, list[tuple[int, str]]]] = []   # (heading path, kind, [(lineno, line)])
    cur: list[tuple[int, str]] = []
    cur_path: list[str] = []
    in_code = False

    def flush(path):
        nonlocal cur
        lines = [(n, l) for n, l in cur if l.strip()]
        if lines:
            units.append((list(path), "", lines))
        cur = []

    if meta.get("description"):
        units.append(([meta.get("name") or skill, "Overview"], "rule",
                      [(2, "description: " + meta["description"])]))
    for i, line in enumerate(body, start=offset + 1):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else _H.match(line)
        if m:
            flush(cur_path)
            lvl = len(m.group(1))
            stack = [(l, h) for l, h in stack if l < lvl] + [(lvl, m.group(2).strip())]
            cur_path = [h for _, h in stack]
            continue
        cur.append((i, line))
    flush(cur_path)

    for path, _kind, lines in units:
        shown = path[1:] if len(path) > 1 else path
        heading = " > ".join(shown) if shown else skill
        short = path[-1] if path else skill
        glossary = bool(_RX_GLOSSARY_HEAD.search(heading))
        # numbered items inside a section = one step note each; everything else chunks into rules
        groups: list[tuple[bool, list[tuple[int, str]]]] = []
        for n, l in lines:
            if _NUM.match(l):
                groups.append((True, [(n, l)]))
            elif groups and groups[-1][0] and l.startswith((" ", "	", "-", "*")):
                groups[-1][1].append((n, l))                  # continuation / sub-bullet of a numbered step
            elif groups and not groups[-1][0]:
                groups[-1][1].append((n, l))
            else:
                groups.append((False, [(n, l)]))
        for numbered, glines in groups:
            chunks, curc, size = [], [], 0
            for n, l in glines:
                if size + len(l) > CHUNK_CHARS and curc:
                    chunks.append(curc)
                    curc, size = [], 0
                curc.append((n, l))
                size += len(l) + 1
            if curc:
                chunks.append(curc)
            for chunk in chunks:
                ntype = _classify(path, numbered) if not _is_explicit_overview(path) else "rule"
                k = seq[heading] = seq.get(heading, 0) + 1
                first_num = chunk[0][0]
                tag = "" if rel.endswith("SKILL.md") else "-" + slug(rel.split("/")[-1].replace(".md", ""), 14)
                nid = f"{ntype}-{slug(skill, 16)}-{slug(short, 34)}{tag}-{k}"
                title = f"{skill}: {short}" + (f" (step)" if ntype == "step" else "")
                if ntype == "step":
                    mm = _NUM.match(chunk[0][1])
                    title = f"{skill}: {short} – step {chunk[0][1].strip()[:50]}" if mm else title
                facts = [redact(l.rstrip(), allow) + " " + cite_skill(rel, heading, n) for n, l in chunk if l.strip()]
                notes.append(Note(id=nid, type=ntype, title=redact(title, allow), ref=skill, source=rel, facts=facts,
                                  keywords=heading))
        # terms: explicit `**X** = meaning` lines in glossary-like sections, and `ABC (Full Name)` anywhere
        for n, l in lines:
            mt = _RX_TERM_LINE.match(l) if glossary else None
            if mt:
                notes.append(_term(mt.group(1).strip(), mt.group(2).strip(), rel, heading, n, skill, allow))
            for ma in _RX_ACRONYM.finditer(l):
                if _is_expansion(ma.group(1), ma.group(2)):
                    notes.append(_term(ma.group(1), ma.group(2).strip(), rel, heading, n, skill, allow))
    return notes


def _is_expansion(acr: str, meaning: str) -> bool:
    """`WIR (Work Inspection Request)`: the capitalised words of the meaning must spell the acronym."""
    initials = "".join(w[0].upper() for w in re.split(r"[\s/]+", meaning) if w and w[0].isupper())
    return len(acr) >= 2 and acr in initials


def _is_explicit_overview(path: list[str]) -> bool:
    return len(path) == 2 and path[-1] == "Overview"


def _term(term: str, meaning: str, rel: str, heading: str, line: int, skill: str, allow=None) -> Note:
    meaning = redact(meaning, allow)
    return Note(id=f"term-{slug(term, 30)}", type="term", title=redact(term), ref=term.upper() if len(term) <= 6 else term,
                source=rel, facts=[f"{redact(term)} = {meaning} {cite_skill(rel, heading, line)}"], keywords=skill)


def merge_terms(notes: list[Note]) -> list[Note]:
    """Several sources can define one term: keep one note with every cited definition (stable order, de-duplicated)."""
    by: dict[str, Note] = {}
    out: list[Note] = []
    for n in notes:
        if n.type != "term":
            out.append(n)
            continue
        if n.id in by:
            for f in n.facts:
                if f not in by[n.id].facts:
                    by[n.id].facts.append(f)
            by[n.id].keywords = " ".join(sorted(set((by[n.id].keywords + " " + n.keywords).split())))
        else:
            by[n.id] = n
            out.append(n)
    return out


# --------------------------------------------------------------------------- MASTER LOGS

def masterlog_notes(rows: list[dict], label: str, max_per_note: int = 40, allow=None) -> list[Note]:
    """Parsed MASTER LOGS rows (zevbot.dc.masterlogs) -> submittal / letter notes + one term note per reference type."""
    by_key: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        if excluded(r.get("sheet"), r.get("ref")):
            continue
        by_key.setdefault((r["ref_key"], r.get("sheet") or ""), []).append(r)
    notes: list[Note] = []
    types: dict[str, dict] = {}
    for (key, sheet), rs in sorted(by_key.items()):
        rs.sort(key=lambda r: (r.get("rev_num", -1), r.get("row", 0)))
        rtype = rs[0].get("ref_type") or key.split("-")[0]
        is_letter = rtype.upper() in _LETTER_TYPES or re.search(r"(?i)letter|correspond", sheet or "")
        ntype = "letter" if is_letter else "submittal"
        title = redact(f"{key} – {rs[-1].get('title') or ''}".strip(" –"), allow)
        facts = []
        for r in rs[-max_per_note:]:
            bits = [f"Rev {r['rev']}" if r.get("rev") not in (None, "") else "Rev -"]
            if r.get("sent"):
                bits.append(f"submitted {r['sent']}")
            if r.get("returned"):
                bits.append(f"returned {r['returned']}")
            if r.get("status_raw"):
                bits.append(f"status {redact(str(r['status_raw']), allow)}")
            if r.get("discipline"):
                bits.append(f"discipline {redact(str(r['discipline']), allow)}")
            if r.get("is_latest"):
                bits.append("latest")
            line = f"{key}: " + ", ".join(bits) + (f" – {redact(r['title'], allow)}" if r.get("title") else "")
            facts.append(line + " " + cite_row(label, sheet, int(r.get("row") or 0)))
        nid = f"{ntype}-{slug(key, 40)}" + (f"-{slug(sheet, 12)}" if len(by_key) and _multi(by_key, key) else "")
        notes.append(Note(id=nid, type=ntype, title=title, ref=key, source=f"{label} | sheet {sheet}", facts=facts,
                          keywords=f"{rtype} {sheet} {rs[-1].get('discipline') or ''}"))
        t = types.setdefault(rtype, {"rows": 0, "sheets": set(), "first": (sheet, int(rs[0].get("row") or 0))})
        t["rows"] += len(rs)
        t["sheets"].add(sheet)
    for rtype, t in sorted(types.items()):
        sheets = ", ".join(sorted(t["sheets"])[:12])
        notes.append(Note(id=f"term-{slug(rtype, 20)}", type="term", title=rtype, ref=rtype, source=label,
                          facts=[f"{rtype} is a reference type logged in MASTER LOGS: {t['rows']} rows across sheets "
                                 f"{sheets} {cite_row(label, t['first'][0], t['first'][1])}"],
                          keywords=f"reference type {rtype}"))
    return notes


def _multi(by_key, key) -> bool:
    return sum(1 for (k, _s) in by_key if k == key) > 1


# --------------------------------------------------------------------------- Gmail index (read-only)

def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def gmail_data(db_path: Path, counts: dict | None = None, allow=None) -> tuple[dict[str, list[dict]], dict[str, dict]]:
    """-> (mails per ref_key, stats per sender domain). Reads only message_id, date, subject, direction, status and
    the sender DOMAIN. Never a body, snippet or address."""
    mails: dict[str, list[dict]] = {}
    doms: dict[str, dict] = {}
    if excluded(db_path) or not Path(db_path).is_file():
        return mails, doms
    con = _ro(db_path)
    try:
        for mid, date, subj, direction, status, dom, refs in con.execute(
                "select message_id, date, subject, direction, status, from_domain, refs from gmail order by date desc"):
            if counts is not None:
                counts["mail_items"] = counts.get("mail_items", 0) + 1
            if excluded(subj):
                if counts is not None:
                    counts["excluded"] = counts.get("excluded", 0) + 1
                continue
            try:
                rl = [str(x).upper() for x in json.loads(refs or "[]") if isinstance(x, str)]
            except ValueError:
                rl = []
            m = {"id": mid, "date": (date or "")[:10], "subject": redact(subj or "", allow), "direction": direction or "",
                 "status": status or "", "domain": (dom or "").lower()}
            for k in dict.fromkeys(rl):
                lst = mails.setdefault(k, [])
                if len(lst) < MAIL_PER_REF:
                    lst.append(m)
            d = doms.setdefault(m["domain"], {"n": 0, "first": m["date"], "last": m["date"],
                                              "ids": [], "refs": {}, "types": {}, "dirs": {}})
            d["n"] += 1
            d["dirs"][m["direction"] or "other"] = d["dirs"].get(m["direction"] or "other", 0) + 1
            d["first"] = min(d["first"] or m["date"], m["date"] or d["first"])
            d["last"] = max(d["last"], m["date"])
            if len(d["ids"]) < 3:
                d["ids"].append(mid)
            for k in dict.fromkeys(rl):
                d["refs"][k] = d["refs"].get(k, 0) + 1
                d["types"][k.split("-")[0]] = d["types"].get(k.split("-")[0], 0) + 1
    finally:
        con.close()
    return mails, doms


FILES_PER_REF = 12


def files_data(db_path: Path, allow=None, counts: dict | None = None) -> dict[str, list[str]]:
    """{ref_key: up to 12 fact lines} from the file index (server files and mail attachments), read-only, metadata only:
    revision, kind, code, source, date, the name (and, for the server, the folder under the submittals tree) and the
    first 12 characters of the sha. Never file contents, never a full path, never an address or sender; anything with
    'Accounts' in it is skipped. Copies of the same bytes are listed once."""
    out: dict[str, list[str]] = {}
    if excluded(db_path) or not Path(db_path).is_file():
        return out
    seen: set = set()
    con = _ro(db_path)
    try:
        for r in con.execute(
                "SELECT f.id, f.ref_key, f.rev, f.kind, f.code, f.source, f.name, f.sha256, d.rel, r.path, f.locator, "
                "f.mtime, f.mail_date FROM files f "
                "LEFT JOIN dirs d ON d.id=f.dir_id LEFT JOIN roots r ON r.id=f.root_id "
                "WHERE f.present=1 AND f.ref_key IS NOT NULL AND (r.id IS NULL OR r.active=1) "
                "ORDER BY f.ref_key, COALESCE(f.rev,-1) DESC, f.conf DESC, f.id"):
            _id, key, rev, kind, code, src, name, sha, rel, r_path, locator, mtime, mail_date = r
            lst = out.setdefault(key, [])
            same = (key, sha or (src, rel, name))
            if len(lst) >= FILES_PER_REF or same in seen or excluded(name, rel, r_path, locator):
                continue
            seen.add(same)
            where = redact(f"{rel + '/' if rel and src == 'server' else ''}{name or ''}", allow)
            bits = [f"Rev {rev}" if rev is not None else "Rev -", kind or "other"]
            if code:
                bits.append(f"code {code}")
            bits.append("mail attachment" if src == "gmail" else "on the server")
            day = str(mail_date or "")[:10] if src == "gmail" else _day(mtime)
            if day:
                bits.append(f"dated {day}")
            lst.append("File: " + ", ".join(bits) + f", {where[:200]} " + cite_file(sha, _id))
            if counts is not None:
                k = "mail_attachments" if src == "gmail" else "server_files"
                counts[k] = counts.get(k, 0) + 1
    finally:
        con.close()
    return {k: v for k, v in out.items() if v}


def _day(ts) -> str:
    try:
        return _dt.date.fromtimestamp(float(ts)).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def attach_files(notes: list[Note], files: dict[str, list[str]]) -> None:
    for n in notes:
        if n.type == "submittal":
            n.facts.extend(files.get(n.ref, []))


def file_notes(notes: list[Note], files: dict[str, list[str]]) -> list[Note]:
    """One `file` note per reference that has files but no MASTER LOGS note."""
    logged = {n.ref for n in notes if n.type in ("submittal", "letter")}
    out = []
    for key, lines in sorted(files.items()):
        if key in logged or excluded(key):
            continue
        out.append(Note(id=f"file-{slug(key, 40)}", type="file", title=f"{key} – files (not in MASTER LOGS)", ref=key,
                        source="file-index", facts=list(lines), keywords=f"{key.split('-')[0]} files"))
    return out


def attach_mail(notes: list[Note], mails: dict[str, list[dict]]) -> None:
    for n in notes:
        if n.type not in ("submittal", "letter"):
            continue
        for m in mails.get(n.ref, []):
            dom = m["domain"] or "unknown"
            n.facts.append(f"Mail {m['date']} {m['direction'] or 'mail'} from {dom}: {m['subject'][:160]}"
                           + (f" [status {m['status']}]" if m["status"] else "") + " " + cite_mail(m["id"]))


def domain_notes(doms: dict[str, dict], min_mails: int = 2, own: set | None = None) -> list[Note]:
    own = OWN_DOMAINS if own is None else own
    out = []
    for dom, d in sorted(doms.items()):
        if dom in FREE_DOMAINS or dom in own or d["n"] < min_mails or excluded(dom) or not d["refs"]:
            continue
        types = ", ".join(f"{t} {c}" for t, c in sorted(d["types"].items(), key=lambda x: (-x[1], x[0]))[:8]) or "none"
        cite = cite_mail(d["ids"][0]) if d["ids"] else ""
        dirs = ", ".join(f"{k} {v}" for k, v in sorted(d["dirs"].items(), key=lambda x: (-x[1], x[0])))
        facts = [f"{dom}: {d['n']} mails in the index ({dirs}), {d['first']} to {d['last']} {cite}",
                 f"{dom}: reference types mentioned: {types} {cite}"]
        n = Note(id=f"subcontractor-{slug(dom, 40)}", type="subcontractor", title=dom, ref=dom,
                 source="mail-index (sender domain)", facts=facts, keywords=dom.split(".")[0])
        n.links = {f"__ref:{k}" for k, _ in sorted(d["refs"].items(), key=lambda x: (-x[1], x[0]))[:5]}
        out.append(n)
    return out


# --------------------------------------------------------------------------- links

def link_notes(notes: list[Note]) -> None:
    """Fill `links` (both directions, capped): ref keys -> submittal notes, terms by word, domain stems, siblings."""
    by_id = {n.id: n for n in notes}
    by_ref: dict[str, list[str]] = {}
    for n in notes:
        if n.type in ("submittal", "letter"):
            by_ref.setdefault(n.ref, []).append(n.id)
    terms = {n.title: n.id for n in notes if n.type == "term" and 2 <= len(n.title) <= 6 and n.title.isupper()}
    stems = {n.keywords: n.id for n in notes if n.type == "subcontractor" and len(n.keywords) >= 4}
    ref_rx = re.compile(r"\b([A-Z]{2,5}-[A-Z]{2,4}-\d{3,5})\b")
    edges: dict[str, set] = {n.id: set() for n in notes}

    def add(a, b):
        if a != b and a in edges and b in edges:
            edges[a].add(b)
            edges[b].add(a)

    for n in notes:
        for l in list(n.links):
            if l.startswith("__ref:"):
                for tid in by_ref.get(l[6:], []):
                    add(n.id, tid)
        n.links = set()
        text = " ".join(n.facts)
        if n.type in ("submittal", "letter", "file"):
            rt = n.ref.split("-")[0]
            if rt in terms:
                add(n.id, terms[rt])
            for m in re.finditer(r"from ([a-z0-9.-]+):", text):
                dom = m.group(1)
                add(n.id, f"subcontractor-{slug(dom, 40)}")
        elif n.type != "subcontractor":
            for m in ref_rx.finditer(text.upper()):
                for tid in by_ref.get(m.group(1), []):
                    add(n.id, tid)
            for w in set(re.findall(r"\b[A-Z]{2,6}\b", " ".join(f.split(" (src:")[0] for f in n.facts))):
                if w in terms:
                    add(n.id, terms[w])
            low = text.lower().replace(" ", "")
            for stem, sid in stems.items():
                if stem.lower() in low:
                    add(n.id, sid)
    # neighbouring chunks of one skill file
    skill_notes = [n for n in notes if n.type in ("rule", "step", "example", "lesson")]
    for a, b in zip(skill_notes, skill_notes[1:]):
        if a.source == b.source and a.title.split(" (")[0] == b.title.split(" (")[0]:
            add(a.id, b.id)
    for nid, es in edges.items():
        by_id[nid].links = set(sorted(es)[:MAX_LINKS])


# --------------------------------------------------------------------------- rendering + incremental write

def render(n: Note, updated: str, hash_: str) -> str:
    fm = ["---", f"type: {n.type}", f"ref: {json.dumps(n.ref, ensure_ascii=False)}",
          f"source: {json.dumps(n.source, ensure_ascii=False)}", f"updated: {updated}", f"hash: {hash_}", "---"]
    body = [f"# {n.title}", ""] + [f"- {f}" for f in n.facts]
    if n.links:
        body += ["", "Related: " + " ".join(f"[[{l}]]" for l in sorted(n.links))]
    return "\n".join(fm + [""] + body) + "\n"


def content_hash(n: Note) -> str:
    h = hashlib.sha256()
    for part in (n.type, n.ref, n.source, n.title, "\n".join(n.facts), ",".join(sorted(n.links)), n.keywords):
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


def _ref_of(path: Path) -> str:
    try:
        m = re.search(r'^ref:\s*"(.*)"\s*$', path.read_text(encoding="utf-8")[:600], re.M)
        return json.loads('"' + m.group(1) + '"') if m else ""
    except (OSError, ValueError):
        return ""


def _source_of(path: Path) -> str:
    try:
        m = re.search(r'^source:\s*"(.*)"\s*$', path.read_text(encoding="utf-8")[:600], re.M)
        return json.loads('"' + m.group(1) + '"') if m else ""
    except (OSError, ValueError):
        return ""


_HASH_RX = re.compile(r"^hash:\s*([0-9a-f]+)\s*$", re.M)


def _existing(vault: Path) -> dict[str, tuple[Path, str]]:
    out = {}
    for t in NOTE_TYPES:
        d = vault / t
        if not d.is_dir():
            continue
        for p in d.glob("*.md"):
            try:
                head = p.read_text(encoding="utf-8")[:600]
            except OSError:
                continue
            m = _HASH_RX.search(head)
            out[p.stem] = (p, m.group(1) if m else "")
    return out


def write_vault(notes: list[Note], vault: Path, dry_run: bool = False, today: str | None = None,
                protect=frozenset(), protect_refs=frozenset()) -> dict:
    """Write only changed notes, remove notes no source produces any more. -> counts.
    `protect`: note types whose source could not be read this run: their notes are neither rewritten nor removed."""
    today = today or _dt.date.today().isoformat()
    protect_ids: set = set()
    uniq: dict[str, Note] = {}
    for n in notes:
        if n.id in uniq:                           # id clash (two sheets, same slug): keep both, number the later one
            k = 2
            while f"{n.id}-{k}" in uniq:
                k += 1
            n.id = f"{n.id}-{k}"
        uniq[n.id] = n
    old = _existing(vault)
    if protect_refs:                                   # a skill whose file is missing keeps its notes (others refresh)
        for nid, (pp, _h) in list(old.items()):
            kind = pp.parent.name
            if kind in ("rule", "step", "example", "lesson") and _ref_of(pp) in protect_refs:
                protect_ids.add(nid)
            elif kind == "term" and any(_source_of(pp).startswith(sk + "/") for sk in protect_refs):
                protect_ids.add(nid)
    uniq = {k: n for k, n in uniq.items() if n.type not in protect and k not in protect_ids}
    stats = {"written": 0, "unchanged": 0, "removed": 0, "total": len(uniq), "kept": 0,
             "by_type": {t: 0 for t in NOTE_TYPES}}
    for nid, (pp, _h) in old.items():                 # notes of an unreadable source stay and still count
        if pp.parent.name in protect or nid in protect_ids:
            stats["by_type"][pp.parent.name] += 1
            stats["total"] += 1
            stats["kept"] += 1
    for n in uniq.values():
        stats["by_type"][n.type] += 1
        h = content_hash(n)
        if n.id in old and old[n.id][1] == h and old[n.id][0].parent.name == n.type:
            stats["unchanged"] += 1
            continue
        stats["written"] += 1
        if not dry_run:
            d = vault / n.type
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / f".{n.id}.tmp"
            tmp.write_text(render(n, today, h), encoding="utf-8", newline="\n")
            os.replace(tmp, d / f"{n.id}.md")
    for nid, (p, _h) in old.items():
        n = uniq.get(nid)
        if p.parent.name in protect or nid in protect_ids:
            continue
        if n is None or p.parent.name != n.type:
            stats["removed"] += 1
            if not dry_run:
                try:
                    p.unlink()
                except OSError:
                    pass
    return stats


# --------------------------------------------------------------------------- build

def default_vault_dir() -> Path:
    from zevbot.brain import paths
    return paths.state_root() / "brain" / "vault"


SOURCE_TYPES = {"skills": ("rule", "step", "example", "lesson"), "master_logs": ("submittal", "letter", "file"),
                "gmail": ("subcontractor",), "files": ("submittal", "file")}


def protected_types(failed: set) -> set:
    """Note types that must not be rewritten or removed because a source they depend on failed this run."""
    out: set = set()
    for src in failed:
        out |= set(SOURCE_TYPES.get(src, ()))
    if "skills" in failed or "master_logs" in failed:
        out.add("term")                                    # terms come from both
    if "gmail" in failed:
        out |= {"submittal", "letter"}                     # their mail facts would silently vanish
    return out


def collect(cfg: dict, home: Path | None = None, log=print) -> tuple[list[Note], dict]:
    """Read every source and return (linked notes, info). A source that is missing, excluded or fails is reported in
    info["skipped"] and its name is put in info["failed"] (the build then keeps that source's old notes); one failing
    source never aborts the others."""
    from zevbot.brain import paths
    info = {"skipped": [], "skills": 0, "master_logs_rows": 0, "mail_items": 0, "excluded": 0, "failed": set(), "missing_skills": set()}
    notes: list[Note] = []
    files = skill_files(home)
    texts = []
    for skill, f, rel in files:
        try:
            texts.append((skill, f.read_text(encoding="utf-8"), rel))
        except (OSError, UnicodeDecodeError):
            info["skipped"].append(f"skill file unreadable: {rel}")
            info["failed"].add("skills")
    found = {s for s, _f, _r in files}
    info["skills"] = len(found)
    for s in SKILL_NAMES:
        if s not in found:
            info["skipped"].append(f"skill not found: {s}")          # not a failure: the other skills still refresh
            info["missing_skills"].add(s)
    vcfg = ((cfg.get("brain") or {}).get("vault") or {}) if isinstance(cfg.get("brain"), dict) else {}
    allow = vcfg.get("email_domains")
    if not (isinstance(allow, list) and allow):
        allow = sorted(set().union(*(email_domains(t) for _s, t, _r in texts))) if texts else []   # seeded from the skills
    allow = norm_allow(allow, vcfg.get("mask_freemail", True) is not False)
    for skill, text, rel in texts:
        try:
            notes += parse_skill(skill, text, rel, allow)
        except Exception as e:
            info["skipped"].append(f"skill parse failed: {rel} ({type(e).__name__})")
            info["failed"].add("skills")
    p = (cfg.get("paths") or {})
    ml_path = paths.resolve(p.get("master_logs"))
    if ml_path is None or not Path(ml_path).is_file():
        info["skipped"].append("MASTER LOGS: path missing")
        info["failed"].add("master_logs")
    elif excluded(ml_path):
        info["skipped"].append("MASTER LOGS: path contains 'Accounts' (excluded)")
        info["failed"].add("master_logs")
    else:
        try:
            from zevbot.dc.masterlogs import MasterLogs
            rows = MasterLogs(ml_path).rows()                 # byte-copy -> parse the copy -> delete the copy
            info["master_logs_rows"] = len(rows)
            info["excluded"] += sum(1 for r in rows if excluded(r.get("sheet"), r.get("ref")))
            notes += masterlog_notes(rows, Path(ml_path).stem, allow=allow)
        except Exception as e:
            info["skipped"].append(f"MASTER LOGS: read failed ({type(e).__name__})")
            info["failed"].add("master_logs")
    gm = paths.resolve(p.get("gmail_index"))
    mails, doms = {}, {}
    ffacts: dict = {}
    if gm is None or not Path(gm).is_file():
        info["skipped"].append("Gmail index: path missing")
        info["failed"].add("gmail")
    elif excluded(gm):
        info["skipped"].append("Gmail index: path contains 'Accounts' (excluded)")
        info["failed"].add("gmail")
    else:
        try:
            cnt: dict = {}
            mails, doms = gmail_data(Path(gm), cnt, allow)
            info["mail_items"], info["excluded"] = cnt.get("mail_items", 0), info["excluded"] + cnt.get("excluded", 0)
        except Exception as e:
            mails, doms = {}, {}
            info["skipped"].append(f"Gmail index: read failed ({type(e).__name__})")
            info["failed"].add("gmail")
    if vcfg.get("files") is True:      # opt in: brain.vault.files (default false): server files + mail attachments
        try:
            from zevbot import fileindex
            fdb = fileindex.settings(cfg).get("db")
            if fdb is not None and not Path(Path(fdb).anchor).exists():
                info["skipped"].append("File index: drive unavailable")  # temporary: keep the old file entries
                info["failed"].add("files")
            elif fdb is None or not Path(fdb).is_file():
                info["skipped"].append("File index: store missing")      # an absent index is a lasting state: skip, never freeze
            else:
                ffacts = files_data(Path(fdb), allow, info)
        except Exception as e:
            info["skipped"].append(f"File index: read failed ({type(e).__name__})")
            info["failed"].add("files")
    else:
        info["skipped"].append("A: drive submittal tree and mail attachments: off (brain.vault.files)")
    notes = merge_terms(notes)
    attach_mail(notes, mails)
    attach_files(notes, ffacts)
    notes += file_notes(notes, ffacts)
    notes += domain_notes(doms)
    link_notes(notes)
    return notes, info


def build(cfg: dict | None = None, vault: Path | None = None, dry_run: bool = False, home: Path | None = None,
          today: str | None = None, log=print) -> dict:
    cfg = cfg if cfg is not None else __import__("zevbot.brain.paths", fromlist=["x"]).find_config()
    vault = Path(vault) if vault else default_vault_dir()
    if excluded(vault):
        raise ValueError("vault path contains 'Accounts'")
    t0 = time.monotonic()
    notes, info = collect(cfg, home, log)
    protect = protected_types(info["failed"])
    stats = write_vault(notes, vault, dry_run=dry_run, today=today, protect=protect,
                        protect_refs=frozenset(info["missing_skills"]))
    stats["skipped"] = info["skipped"]
    stats["failed_sources"] = sorted(info["failed"])
    stats["dry_run"] = dry_run
    stats["sources"] = {k: info[k] for k in ("skills", "master_logs_rows", "mail_items", "server_files",
                                             "mail_attachments") if k in info}
    stats["skipped_excluded"] = info["excluded"] + sum(1 for x in info["skipped"] if "excluded" in x)
    if not dry_run:
        from zevbot.brain import recall
        marker = vault / DIRTY_MARKER
        needs = stats["written"] or stats["removed"] or not (vault / INDEX_NAME).is_file() or marker.exists()
        if needs:
            try:
                vault.mkdir(parents=True, exist_ok=True)
                marker.write_text("index refresh pending", encoding="utf-8")   # removed only after the swap succeeds
                recall.build_index(vault)
                marker.unlink(missing_ok=True)
                stats["index_rebuilt"] = True
            except OSError as e:                           # index held open elsewhere: old index stays, next run retries
                stats["index_error"] = type(e).__name__
                stats["skipped"].append(f"recall index not refreshed ({type(e).__name__})")
        write_stats(vault, stats, time.monotonic() - t0)
    return stats


STATS_NAME = "_stats.json"
DIRTY_MARKER = ".index_dirty"


def _atomic_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def write_stats(vault: Path, stats: dict, duration_s: float, now: _dt.datetime | None = None) -> dict:
    """Counts only (never note text) for the control panel; temp file then rename. Keeps an earlier bench block."""
    path = Path(vault) / STATS_NAME
    prev = {}
    try:
        prev = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    now = now or _dt.datetime.now().astimezone()
    out = {"schema": 1, "built_at": now.isoformat(timespec="seconds"), "duration_s": round(duration_s, 1),
           "notes_total": stats["total"], "notes_by_type": dict(stats["by_type"]),
           "sources": dict(stats.get("sources") or {}), "changed": stats["written"] + stats["removed"], "failed_sources": len(stats.get("failed_sources") or []),
           "skipped_excluded": int(stats.get("skipped_excluded", 0))}
    if isinstance(prev.get("bench"), dict):
        out["bench"] = prev["bench"]
    Path(vault).mkdir(parents=True, exist_ok=True)
    _atomic_json(path, out)
    return out


def record_bench(vault: Path, res: dict, now: _dt.datetime | None = None) -> None:
    """Add / replace the bench block in _stats.json (counts only). No-op when there is no stats file yet."""
    path = Path(vault) / STATS_NAME
    try:
        cur = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    cur["bench"] = {"run_at": (now or _dt.datetime.now().astimezone()).isoformat(timespec="seconds"),
                    "questions": res["questions"], "recall_at_3": res.get("recall@3", 0.0)}
    _atomic_json(path, cur)


def stats_of(vault: Path) -> dict:
    return {t: len(list((vault / t).glob("*.md"))) if (vault / t).is_dir() else 0 for t in NOTE_TYPES}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m zevbot.brain.vault")
    ap.add_argument("cmd", choices=("build", "stats"))
    ap.add_argument("--vault")
    ap.add_argument("--config")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    vault = Path(a.vault) if a.vault else default_vault_dir()
    if a.cmd == "stats":
        print(json.dumps(stats_of(vault)))
        return 0
    from zevbot.brain import paths
    cfg = paths.find_config(a.config)
    s = build(cfg, vault, dry_run=a.dry_run)
    print(json.dumps({k: v for k, v in s.items()}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
