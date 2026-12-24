"""Page counts of a submittal: "how many pages total for the C one", then "check it yourself".

Live 24 Nov: the owner asked for a page count and the chat model answered "not logged" and offered to send the file; the
follow-up "check it yourself" (open it and count) became a send offer. A page count is a question about the FILES: the
code finds them through the same transmittal lookup (cache, office server, Gmail), counts the PDF pages locally with
PyMuPDF (already a dependency; no network, nothing paid) and answers in ONE card. It never sends the file.

- parse(text): is this a page-count question, or a follow-up that only makes sense after one ("check it yourself",
  "count them", "open it and check")? A follow-up is a follow-up ONLY while a page-count question is pending
  (the pilot keeps it for PENDING_S); alone it is nothing.
- PageAsk: a TxAsk (full submittal + comment sheets of a return) marked `pages`; the transmittal path serves it as a
  count card instead of sending files.
- PageCounts: page counts cached by file path + modification time + size (a small JSON file outside Git), so a file
  that did not change is never opened twice (the office share is slow).
- count_text(): the one card: Ref, Title, Pages total, a row per file where useful, and the comment sheet that is not in
  yet with where it was looked for.
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import transmittals as TX

PENDING_S = 5 * 60                                # a "check it yourself" answers a page-count question this recent
MAX_CACHED = 2000                                 # counts kept (oldest dropped)

_I = re.IGNORECASE
_AR = "؀-ۿ"
_AR_START = rf"(?<![{_AR}])"                      # an Arabic word starts here ("عدها" never matches inside "بعدها")
_AR_END = rf"(?![{_AR}])"
# a REAL count phrase is a question; "open it", "check the file" are not
_Q_EN = re.compile(r"\b(?:how\s+many\s+pages?|page\s*count|number\s+of\s+pages?|no\.?\s+of\s+pages?|total\s+pages?|"
                   r"pages?\s+(?:in\s+total|total|altogether)|count\s+(?:the\s+)?pages)\b", _I)
_Q_AR = re.compile(_AR_START + r"(?:كم\s+(?:عدد\s+)?(?:ال)?(?:صفح|ورق)|عدد\s+(?:ال)?(?:صفحات|اوراق|أوراق)|"
                   r"مجموع\s+(?:ال)?صفحات)")
# a follow-up is the WHOLE message, in a tight form, and only ever the very next message after a count
_FOLLOW_EN = re.compile(r"^(?:(?:please|pls|plz)[ ,]+)?(?:check\s+(?:it\s+|them\s+)?yourself|check\s+your\s*self|"
                        r"count\s+(?:them|it)(?:\s+yourself)?|count\s+yourself|open\s+(?:it|them)\s+and\s+(?:check|count))"
                        r"(?:[ ,]+(?:please|pls|plz))?\s*[.!?]*$", _I)
_FOLLOW_AR = re.compile(rf"^(?:(?:لو\s+سمحت|من\s+فضلك)\s+)?(?:تحقق\s+بنفسك|شيك\s+بنفسك|تأكد\s+بنفسك|"
                        rf"عد(?:ّ)?(?:ها|هم|ه)|احسب(?:ها|هم|ه)|افتح(?:ها|هم|ه)\s+(?:و)?(?:شوف|تحقق|عدها))\s*[.!؟?]*$")
# the letter is read only when it is a capital: "a one" is the article, never code A
_CODE = re.compile(r"\bthe\s+(?-i:([A-D]))\s+(?:one|item|submittal)\b|\bcode\s+(?-i:([A-D]))\b", _I)
_ORD = (("first", 0), ("1st", 0), ("second", 1), ("2nd", 1), ("third", 2), ("3rd", 2), ("last", -1), ("latter", -1))
_REV = re.compile(r"\brev(?:ision)?\s*\.?\s*(\d{1,2})\b", _I)
# a message that asks for a file is never a page count (the file path or the chat owns it)
_SEND = re.compile(r"\b(?:send|forward|share|email|mail|attach|give\s+me|get\s+me|pass\s+me|resend)\b|" + _AR_START +
                   r"(?:و|ف)?(?:ارسل|أرسل|ابعث|ابعثي|ارسلي|اعطني|أعطني|هات|شارك)" + _AR_END, _I)

TEXT = {
    "en": {"head": "Page count", "l_total": "Pages total", "l_file": "File", "l_pages": "Pages",
           "n_pages": "{n} pages", "n_page": "1 page", "n_unread": "could not be read",
           "n_total_unread": "not available (a file could not be read)",
           "h_which": "Which submittal?", "f_which": "Reply with the reference, e.g. “how many pages in SD-LAN-0043”.",
           "l_part": "{name} {i} of {n}", "n_unavailable": "Not available locally",
           "n_too_large": "{mb} MB, too large to keep here", "n_link_only": "Only a link in our submission mail"},
    "ar": {"head": "عدد الصفحات", "l_total": "مجموع الصفحات", "l_file": "الملف", "l_pages": "الصفحات",
           "n_pages": "{n} صفحات", "n_page": "صفحة واحدة", "n_unread": "تعذّرت قراءته",
           "n_total_unread": "غير متاح (تعذّرت قراءة ملف)",
           "h_which": "أي تقديم؟", "f_which": "أرسل المرجع، مثل «كم صفحة في SD-LAN-0043».",
           "l_part": "{name} {i} من {n}", "n_unavailable": "غير متاح محلياً",
           "n_too_large": "{mb} ميغابايت، أكبر من أن يُحفظ هنا", "n_link_only": "رابط فقط في بريد التقديم"},
}


@dataclass(frozen=True)
class PageQ:
    lang: str
    follow: bool                    # a follow-up ("check it yourself"), not the question itself
    code: str = ""                  # "C": "the C one"
    ordinal: int | None = None      # 0 = first, 1 = second, -1 = last
    rev: int | None = None


@dataclass(frozen=True)
class PageAsk(TX.TxAsk):
    """A TxAsk the transmittal path answers with a page count (never a file)."""
    pages: bool = True


def parse(text: str) -> PageQ | None:
    """A page-count question, a page-count follow-up, or None. Reads words only: which submittal is meant is decided by
    the pilot (the reference named, the list quoted, the pending question). A message with a send verb, or that the
    file-request parsers read as a request, is never a page count."""
    t = " ".join((text or "").split())
    if not t or len(t) > 200:
        return None
    lang = "ar" if re.search(rf"[{_AR}]", t) else "en"
    low = t.lower()
    q = bool(_Q_EN.search(t) or _Q_AR.search(t))
    f = bool(not q and (_FOLLOW_EN.match(t) or _FOLLOW_AR.match(t)))
    if not (q or f):
        return None
    if _SEND.search(t) or _reads_as_file_request(t):
        return None
    m = _CODE.search(t)
    code = ((m.group(1) or m.group(2)) if m else "").upper()
    ordinal = next((i for w, i in _ORD if re.search(rf"\b{w}\b", low)), None)
    r = _REV.search(t)
    return PageQ(lang, f, code, ordinal, int(r.group(1)) if r else None)


def _reads_as_file_request(text: str) -> bool:
    from zevbot import filereq as FR
    try:
        return bool(TX.parse(text) is not None or TX.parse_request(text, allow_noref=True) is not None
                    or FR.parse(text) is not None)
    except Exception:
        return False


class PageCounts:
    """path -> page count, valid while the file's mtime and size are unchanged. A damaged or missing file is empty."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._d: dict = {}
        self.reads = 0                                  # files really opened (the tests count them)
        if self.path is not None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._d = {k: v for k, v in data.items() if isinstance(v, list) and len(v) == 3}
            except Exception:
                self._d = {}

    @staticmethod
    def _sig(path: Path) -> tuple | None:
        try:
            st = os.stat(path)
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def count(self, path, sha: str | None = None, index=None) -> int | None:
        """The PDF's page count, from the cache when the file is unchanged, else (index first) the count the file index
        stored for this sha256 and size (`index(sha, size) -> pages | None`, a store lookup: the file is not opened), else
        opened (PyMuPDF) and kept. None when the file is missing, not a PDF or encrypted. An index that fails or has no
        answer changes nothing."""
        path = Path(path)
        sig = self._sig(path)
        if sig is None:
            return None
        key = os.path.normcase(str(path))
        with self._lock:
            hit = self._d.get(key)
            if hit and list(hit[:2]) == list(sig):
                return int(hit[2])
        if sha and index is not None:
            try:
                n = index(sha, sig[1])
            except Exception:
                n = None
            if n and int(n) >= 1:
                with self._lock:
                    self.from_index = getattr(self, "from_index", 0) + 1
                    self._d[key] = [sig[0], sig[1], int(n)]
                    self._save()
                return int(n)
        try:
            import pymupdf
            with pymupdf.open(str(path), filetype="pdf") as doc:
                if doc.needs_pass or doc.is_encrypted:
                    return None
                n = int(doc.page_count)
        except Exception:
            return None
        if n < 1:
            return None
        with self._lock:
            self.reads += 1
            self._d[key] = [sig[0], sig[1], n]
            if len(self._d) > MAX_CACHED:
                for k in list(self._d)[: len(self._d) - MAX_CACHED]:
                    self._d.pop(k, None)
            self._save()
        return n

    def _save(self) -> None:
        if self.path is None:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._d), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass


def _pages_word(lang: str, n: int) -> str:
    t = TEXT[lang]
    return t["n_page"] if n == 1 else t["n_pages"].format(n=n)


def file_rows(lang: str, files: list) -> tuple[list, int | None]:
    """([row per file], total) for [(kind, pages or None)]: comment sheet parts are numbered when there are several; the
    total is None when any file could not be counted (never a partial sum presented as the total)."""
    t, tx = TEXT[lang], TX.TEXT[lang]
    sheets = [k for k, _ in files if k in TX.COMMENT_KINDS]
    rows, total, unread = [], 0, False
    for kind, n in files:
        name = tx["kind"].get(TX.COMMENT if kind in TX.COMMENT_KINDS else kind) or kind
        if kind in TX.COMMENT_KINDS and len(sheets) > 1:
            name = t["l_part"].format(name=name, i=sheets.index(kind) + 1, n=len(sheets))
        if n is None:
            unread = True
            rows.append((TX.QUIET, name, t["n_unread"]))
        else:
            total += n
            rows.append((TX.QUIET, name, _pages_word(lang, n)))
    return rows, (None if unread else total)


def count_text(lang: str, ref_label: str, rev: int, rec: dict | None, files: list, gap: tuple | None = None,
               max_chars: int = HS.MAX_CHARS) -> str:
    """The ONE card of a page count: Ref, Title, 'Pages total: N', a row per file (the sheet that is not in yet as a
    row of its own) and nothing else; it never offers or sends the file."""
    t = TEXT[lang]
    rows = TX.rec_rows(lang, ref_label, rev, rec, status=False)
    per_file, total = file_rows(lang, files)
    rows.append((HS.ICON_COUNT, t["l_total"], str(total) if total is not None else t["n_total_unread"]))
    if len(per_file) > 1 or gap is not None:
        rows += per_file
    elif per_file:
        rows.append((TX.QUIET, t["l_file"], per_file[0][1]))
    if gap is not None:
        rows.append(gap)
    return TX._house_card(HS.ICON_COUNT, t["head"], rows, max_chars=max_chars)


def unavailable_text(lang: str, ref_label: str, rev: int, rec: dict | None, where: dict | None = None,
                     size_mb=None, link: bool = False, max_chars: int = HS.MAX_CHARS) -> str:
    """The ONE card of a page count whose file is not here to count (not found anywhere, only a link in our mail, or too
    large to keep): says so and where it looked. Never a link, a file or a numbered pick."""
    t = TEXT[lang]
    w = where or {}
    rows = TX.rec_rows(lang, ref_label, rev, rec, status=False)
    rows.append((HS.ICON_COUNT, t["l_total"], t["n_unavailable"]))
    if size_mb:
        rows.append((HS.ICON_SIZE, TX.TEXT[lang]["l_size"], t["n_too_large"].format(mb=size_mb)))
    elif link:
        rows.append((HS.ICON_LINK, t["l_file"], t["n_link_only"]))
    if w.get("server") is not None:
        rows.append((HS.ICON_CHECKED, TX.TEXT[lang]["l_checked"], TX._cap1(TX.TEXT[lang]["src_server"])))
    if w.get("mail") is not None:
        rows.append((TX.ICON_MAIL, TX.TEXT[lang]["l_checked"], "Gmail" + (f" ({w['mail']})" if w["mail"] else "")))
    return TX._house_card(HS.ICON_COUNT, t["head"], rows, max_chars=max_chars)


def is_card(text: str) -> bool:
    """Whether a bot message is a page count card (by its heading), so a swipe-reply 'check again' counts again."""
    first = (text or "").lstrip().splitlines()[0] if (text or "").strip() else ""
    return any(f"*{t['head']}*" in first for t in TEXT.values())


def which_text(lang: str) -> str:
    """Asked when the words are a page-count question but no single submittal can be told (one card)."""
    t = TEXT[lang]
    return TX._house_card(HS.ICON_ASK, t["h_which"], [], footer=t["f_which"])
