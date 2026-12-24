"""File requests (Phase 5 F9): an owner or admin asks on WhatsApp ("send me the latest SD-LAN-0043 drawing", "send the
MASTER LOGS", "ارسل لي ملف SD-LAN-0043") and gets the file back as ONE message.

Guard, in order:
  * request    only a CLEAR file request is taken: a send verb first, then a file word (file / drawing / pdf / copy /
               MASTER LOGS ...) or a DC reference with nothing else around it. Anything that asks for information
               (status, comments, code, returns, approved ...) or names another flow keeps its old path.
  * role       owner / admin only (zevbot.roles.PRIVILEGED); every other role gets one short refusal (logged without
               names)
  * flag       files.enabled must be exactly true; off = the feature does not exist (the message takes its old path)
  * roots      files.request_roots: folders that are only ever READ; none valid = "File requests are not set up yet."
               A root inside the Git repo, holding / held by one of the bot's own state folders, or with a denied
               folder name in its own path is dropped.
  * Accounts   nothing under a folder whose name contains "Accounts" (any case, depth or root) is listed, found,
               copied or sent (accounts_path; such a folder is never entered)
  * each file  regular file with one link (no hardlink), reached from its root without any symlink / junction or
               '..', real path inside the root and equal to the path walked (no 8.3 alias, stream or trailing dot),
               not inside the repo or a state folder, nothing on the deny list in the file or any folder name
               (config*, *.json, *.sqlite, .env*, bridge_data, signatures, ava_data, .git, tokens, keys, secrets,
               credentials, passwords, logins ...), extension on the request class allow-list, at most 64 MB (and
               the class cap). Checked when found AND again right before the copy, and the copy checks that the file
               it opened is the file it checked.
  * sending    the original is never moved or edited: it is COPIED to paths.out_dir/<recipient key>/requests/ and sent
               through the outbox (class 'request', origin 'files'), so pacing, rate limits and the daily cap apply.

Finding: a DC reference (zevbot.dc.refs, plus TYPE-DISC-NNNN prefixes such as "SD-LAN-0043-01 Planting") matches files
whose name carries the same reference; otherwise every name word must appear in the file name. "latest" (one
reference asked) = highest revision of THAT reference, then newest file time. Several matches: up to 5 numbered, the
user replies with a number 1-5 (PickMemory, 10 minutes). No match: said plainly, never a guess.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import stat
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import roles as RL

MAX_BYTES = 64 << 20             # the bridge's media cap (zevbot.bridge.BRIDGE_MEDIA_CAP)
MAX_CHOICES = 5
PICK_TTL_S = 600
WALK_MAX_FILES = 200_000
WALK_MAX_S = 15.0
WALK_MAX_DEPTH = 12
COPY_KEEP_S = 24 * 3600


def write_state(path, text: str, log=None) -> bool:
    """Write a small state file whole and atomically. The temporary name is unique per write (two writers never share
    one), a failure is logged (error type and file name only, never the content), the temporary file is removed and the
    old file is left as it was. -> whether the file was written."""
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        for attempt in range(3):                       # Windows: a scanner or a reader may hold the target a moment
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05 * (attempt + 1))
        return True
    except OSError as ex:
        try:
            tmp.unlink()
        except OSError:
            pass
        try:
            (log or (lambda m: print(m, file=sys.stderr, flush=True)))(
                f"state save failed file={path.name} error={type(ex).__name__}")
        except Exception:
            pass
        return False

DENY_DIRS = frozenset({".git", "bridge_data", "signatures", "ava_data", ".sessions", "__pycache__", "node_modules",
                       ".venv", "venv", "whatsapp-bridge", "store", "key", "keys", "zevbot-state", "zevbot-secure"})
DENY_DIR_PREFIX = (".git", ".env", ".ssh", ".aws")
DENY_DIR_PATTERNS = ("config*", "*token*", "*secret*", "*credential*", "*password*", "*login*", "*signature*")
DENY_FILE_PATTERNS = ("config*", "*.json", "*.sqlite", "*.sqlite3", "*.db", "*.db-*", ".env*", "*token*", "*secret*",
                      "*credential*", "*password*", "*login*", "*.key", "*.key.*", "*.pem", "*.pem.*", "*.pfx",
                      "*.p12", "*.crt", "*.cer", "id_rsa*", "id_ed25519*", "*apikey*", "*api_key*", "*api-key*",
                      "*_key.*", "*-key.*", "* key.*", "key.*", "keys.*", "*_keys.*", "*-keys.*", "* keys.*",
                      "*.lnk", "~$*", "*signature*")

TEXT = {
    "en": {
        "l_search": "Search", "l_note": "Note", "l_size": "Size", "l_more": "More", "l_name": "Name",
        "h": {"refused": "Owner and admins only", "not_set_up": "File requests not set up", "offline": "Server not reachable", "none": "No file found",
              "partial": "No file found yet", "many": "{n} files match {q}", "pick": "Choose a number",
              "too_large": "Too large to send", "failed": "Could not send", "gone": "File no longer available",
              "file": "File"},
        "n": {"refused": "File requests are for the owner and admins only.",
              "not_set_up": "File requests are not set up yet.",
              "offline": "The file server cannot be reached now.",
              "partial": "I could not search every folder in time.",
              "partial_some": "I could not search every folder in time; these are the matches found so far.",
              "too_large": "{mb} MB (limit {lim} MB).", "failed": "I could not send that file.",
              "gone": "That file is no longer available.",
              "only_old": "Not sent: only draft, backup or old copies found.",
              "newer_old": "A higher revision is only in a draft, backup or old copy.",
              "more": "Showing {k} of {n}. {r} more: reply MORE, or add more of the name to narrow it."},
        "f": {"refused": "Ask the owner or an admin for the file.", "not_set_up": "Ask the owner to set it up.",
              "offline": "Please ask again later.",
              "none": "Try again with more of the file name.", "partial": "Ask again with more of the name.",
              "many": "Reply with the number.", "many_more": "Reply with the number, or MORE.",
              "pick": "Reply with a number from the list.",
              "too_large": "Ask for another file.", "failed": "Please ask again later.", "gone": "Search for it again."},
    },
    "ar": {
        "l_search": "البحث", "l_note": "ملاحظة", "l_size": "الحجم", "l_more": "المزيد", "l_name": "الاسم",
        "h": {"refused": "للمالك والمسؤولين فقط", "not_set_up": "طلب الملفات غير مفعّل", "offline": "تعذر الوصول إلى الخادم", "none": "لا يوجد ملف",
              "partial": "لا يوجد ملف حتى الآن", "many": "{n} ملفات تطابق {q}", "pick": "اختر رقماً",
              "too_large": "كبير جداً للإرسال", "failed": "تعذر الإرسال", "gone": "الملف لم يعد متاحاً",
              "file": "ملف"},
        "n": {"refused": "طلب الملفات متاح للمالك والمسؤولين فقط.",
              "not_set_up": "طلب الملفات غير مفعّل بعد.",
              "offline": "لا يمكن الوصول إلى خادم الملفات الآن.",
              "partial": "لم أتمكن من البحث في كل المجلدات في الوقت المتاح.",
              "partial_some": "لم أتمكن من البحث في كل المجلدات في الوقت المتاح؛ هذه النتائج حتى الآن.",
              "too_large": "{mb} ميجابايت (الحد {lim} ميجابايت).", "failed": "لم أتمكن من إرسال الملف.",
              "gone": "هذا الملف لم يعد متاحاً.",
              "only_old": "لم أرسله: وجدت فقط نسخ مسودة أو احتياطية أو قديمة.",
              "newer_old": "توجد مراجعة أعلى في نسخة مسودة أو احتياطية أو قديمة فقط.",
              "more": "أعرض {k} من {n}. بقي {r}: اكتب المزيد (MORE)، أو اكتب جزءاً أكبر من الاسم لتضييق البحث."},
        "f": {"refused": "اطلب الملف من المالك أو أحد المسؤولين.", "not_set_up": "اطلب من المالك تفعيله.",
              "offline": "حاول مرة أخرى لاحقاً.",
              "none": "حاول مرة أخرى بجزء أكبر من اسم الملف.", "partial": "اطلب مرة أخرى بجزء أكبر من الاسم.",
              "many": "رد بالرقم.", "many_more": "رد بالرقم، أو اكتب المزيد (MORE).", "pick": "رد برقم من القائمة.",
              "too_large": "اطلب ملفاً آخر.", "failed": "حاول مرة أخرى لاحقاً.", "gone": "ابحث عنه مرة أخرى."},
    },
}
_ICON = {"refused": "\U0001F512", "not_set_up": "⚠️", "offline": "⚠️", "none": "\U0001F50E", "partial": "\U0001F50E",
         "many": "\U0001F4C2", "pick": "\U0001F522", "too_large": "\U0001F4E6", "failed": "⚠️", "gone": "⚠️",
         "file": "\U0001F4CE"}


def message(lang: str, key: str, **fmt) -> str:
    """One reply of the file path, in the house style (zevbot/housestyle.py): a bold heading with one emoji, labelled
    rows, an italic next step."""
    t = TEXT[lang]
    q = str(fmt.get("q") or "")
    rows = []
    if key in ("none", "partial") and q:
        rows.append(("\U0001F50E", t["l_search"], q))
    if key in ("refused", "not_set_up", "offline", "partial", "too_large", "failed", "gone"):
        rows.append((HS.ICON_SIZE if key == "too_large" else HS.ICON_NOTE,
                     t["l_size"] if key == "too_large" else t["l_note"], t["n"][key].format(**fmt)))
    return HS.card(_ICON[key], t["h"][key].format(**fmt), rows, footer=t["f"].get(key, "").format(**fmt))


def file_caption(name: str, lang: str = "en") -> str:
    """The caption of a sent file: a heading and its name (kept whole up to 200 characters)."""
    t = TEXT[lang]
    nm = name if len(name) <= 200 else name[:197] + "..."
    return HS.card(_ICON["file"], t["h"]["file"], [("\U0001F4C4", t["l_name"], nm)])

# ---------------------------------------------------------------- parsing
_AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIC = re.compile(r"[؀-ۿ]")
_POLITE_EN = r"(?:(?:please|pls|plz|kindly)\s+)?(?:(?:can|could|would)\s+(?:you|u)\s+)?(?:(?:please|pls|plz|kindly)\s+)?"
# a real send verb ("send / share / forward") may carry a bare reference; "give" needs a file word
_EN_SEND = re.compile(r"^\W*" + _POLITE_EN + r"(?:send|share|forward)\s+(?:(?:me|us)\s+)?(?P<rest>.+)$", re.I)
_EN_GIVE = re.compile(r"^\W*" + _POLITE_EN + r"(?:give|get)\s+(?:(?:me|us)\s+)?(?P<rest>.+)$", re.I)
_POLITE_AR = r"(?:(?:ممكن|لو\s+سمحت|من\s+فضلك|رجاء)\s+)?"
_AR_SEND = re.compile(r"^\W*" + _POLITE_AR + r"(?:ارسل(?:\s*لي)?|ارسللي|ارسلي|ابعث(?:\s*لي)?|ابعثلي|ابعتلي"
                      r"|ابعت(?:\s*لي)?|شارك(?:ني)?)\s+(?P<rest>.+)$")
# "ابي / ابغى / عطني" (I want / give me) is also the normal way to ask for a status: only with a file word
_AR_GIVE = re.compile(r"^\W*" + _POLITE_AR + r"(?:عطني|اعطني|ابي|ابغى|ابغي|ابا)\s+(?P<rest>.+)$")
_LATEST = re.compile(r"\b(?:latest|last|newest|most\s+recent|current|recent)\b|(?:^|\s)(?:اخر|احدث|الاخير|الاخيره"
                     r"|الجديد|الجديده|الحالي)(?=\s|$)", re.I)
# a request for information, a list, a decision, a pass or the LIST follow-up is not a file request
_EN_NOT_FILE = re.compile(
    r"\b(?:status|staus|update|updates|news|details?|info|information|list|summary|overview|reminder|message|text|"
    r"answer|reply|link|location|pass|passes|gate|contact|number|phone|photo|picture|pic|price|quotation|whats?|"
    r"when|why|how|who|where|approved|approval|approve|rejected|reject|returned|returns?|pending|open|closed|"
    r"comments?|thoughts?|remarks?|notes?|code|codes|count|review|reviewed|today|tonight|tomorrow|yesterday|week|"
    r"month|minute|minutes|help|password|passwords|out|ncrs?|rfis?|mirs?|wirs?|it|them|yours?|our)\b", re.I)
_AR_NOT_FILE = re.compile(r"حال[هة]|وضع|تصريح|تصاريح|قائم[هة]|موقع|رقم|صور[هة]|تحديث|ملخص|متى|ليش|كيف|وين|مين|تفاصيل"
                          r"|كود|ملاحظات|تعليقات|معتمد|مرفوض|راجع|رجع|معلق|اليوم|بكره|امس")
_EN_FILLER = frozenset("""
latest last newest most recent current the a an of for to me us please pls plz kindly file files copy copies document
documents doc docs pdf pdfs version on whatsapp here now this that its my one again soft hard and with in
drawing drawings excel spreadsheet sheet rev revision
""".split())
_AR_FILLER = frozenset("""
اخر احدث الاخير الاخيره الجديد الجديده الحالي ملف الملف ملفات الملفات نسخه النسخه مخطط المخطط مخططات المخططات
لي من حق تبع على الواتس هنا الان الحين فضلك لو سمحت ممكن و ال اللي عن
""".split())
_AR_ALIASES = ((re.compile(r"(?:ال)?ماستر\s*(?:لوق|لوج|لوغ|لوقز|لوجز)"), "master logs"),)
_TOKEN = re.compile(r"[a-z0-9]+")
# "send this to Ahmed" asks to send something to someone else: never a file request
_EN_TO_OTHER = re.compile(r"\b(?:to|with)\s+(?!me\b|us\b)\w+|\basked\b|\bi\s+(?:said|sent|mentioned)\b", re.I)
_FILE_WORD = re.compile(r"\b(?:files?|drawings?|pdfs?|cop(?:y|ies)\s+of|documents?|docs?|excel|xlsx|dwg|master\s*logs?|"
                        r"register)\b|(?:^|\s)(?:ملف|الملف|نسخه|مخطط|المخطط|ماستر|الماستر)(?=\s|$)", re.I)
_REF_TYPES = r"(?:SD|MAT|MT|PRQ|PQ|MS|TEC|RFI|NCR|SOR|WFI|WIR|MIR|SAM|CVI)"
# TYPE-DISC[-ORG-ORG]-NNNN[-RR] anywhere in a file name, also with _ or space separators and a suffix after it. The
# number has 3-4 digits; a revision is bare digits only after - or _ ("-01", "_02", "-R1"), after a space only with
# r / rev ("SD-LAN-0070 12 May" has no revision 12).
_LOOSE_REF = re.compile(r"(?<![A-Za-z0-9])(" + _REF_TYPES + r")[-_ ]([A-Za-z]{2,4})(?:[-_ ][A-Za-z]{2,4}){0,3}[-_ ]"
                        r"(\d{3,4})(?:[-_](?:r|rev)?\.?\s?(\d{1,2})|\s+(?:r|rev)\.?\s?(\d{1,2}))?(?![0-9])", re.I)
_TYPE_ALIAS = {"MT": "MAT", "PQ": "PRQ"}
# a token ending in <digits>-<1-2 digits>: the last part is a revision, never the document number (Fable F9 round 3)
_HYPHEN_REV = re.compile(r"([-_]\d+)[-_](\d{1,2})(?![A-Za-z0-9])")


_AR_MARKS = re.compile("[ً-ْٰـ]")          # vowel marks, shadda, dagger alef, tatweel


def _norm_ar(t: str) -> str:
    return _AR_MARKS.sub("", t.translate(_AR_DIGITS).replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
                         .replace("ى", "ي").replace("ة", "ه"))


def lang_of(text: str) -> str:
    return "ar" if _ARABIC.search(text or "") else "en"


def _stem(w: str) -> str:
    w = w.lower()
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


@dataclass(frozen=True)
class FileAsk:
    lang: str
    query: str                       # what the user asked for, for the reply ("SD-LAN-0043", "master logs")
    latest: bool = False
    refs: tuple = ()                 # (type, discipline, number) of every DC reference named
    words: tuple = ()                # name words (lower case, stemmed) when no reference is named


def _ref_tuples(text: str) -> tuple:
    """(type, discipline, number) of every reference in a text or file name. The TYPE-DISC-NNNN reading wins; the
    strict parser is used only when it finds none (it reads "SD-LAN-0050-01" as document 01: Fable F9 round 2)."""
    from zevbot.dc.refs import parse_refs
    out = []
    loose = list(_LOOSE_REF.finditer(text))
    if not loose:                 # "...-0050-01": the trailing 1-2 digits after a number part are the revision
        for r in parse_refs(_HYPHEN_REV.sub(r"\1", text)):
            t, d, n = r["key"].split("-", 2)
            try:
                out.append((t, d, int(n)))
            except ValueError:
                continue
    for m in loose:
        t = m.group(1).upper()
        out.append((_TYPE_ALIAS.get(t, t), m.group(2).upper(), int(m.group(3))))
    return tuple(dict.fromkeys(out))


def parse(text: str) -> FileAsk | None:
    """A clear file request, or None (the message is something else: the existing path answers it). Never a guess."""
    t = " ".join((text or "").split())
    if not t or len(t) > 200:
        return None
    lang = lang_of(t)
    if lang == "ar":
        t = _norm_ar(t)
        m, send = _AR_SEND.match(t), True
        if not m:
            m, send = _AR_GIVE.match(t), False
        if not m or _AR_NOT_FILE.search(m.group("rest")):
            return None
    else:
        m, send = _EN_SEND.match(t), True
        if not m:
            m, send = _EN_GIVE.match(t), False
        if not m:
            return None
    rest = m.group("rest").strip(" ?؟.!،,")
    if _EN_NOT_FILE.search(rest) or _EN_TO_OTHER.search(rest):
        return None
    file_word = bool(_FILE_WORD.search(rest))
    latest = bool(_LATEST.search(rest))
    refs = _ref_tuples(rest)
    if refs:
        from zevbot.dc.refs import parse_refs
        bare = re.sub(r"(?<![A-Za-z0-9])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+){2,}", " ", rest)     # the reference token(s)
        bare = re.sub(r"\b(?:rev(?:ision)?|r)\s*\.?\s*\d{1,3}\b", " ", bare, flags=re.I)        # "rev 2", "R02"
        left = [w for w in _TOKEN.findall(bare.lower()) if w not in _EN_FILLER]
        left += [w for w in re.findall(r"[؀-ۿ]+", bare) if w not in _AR_FILLER]
        if left or not (send or file_word):          # "send me SD-LAN-0043 comments" is not a file request
            return None
        q = ", ".join(f"{a}-{b}-{c:04d}" for a, b, c in refs)   # the label is what is searched for
        return FileAsk(lang, q, latest, refs)
    if not file_word:                                # name words alone ("send help", "give me a minute"): not a file
        return None
    if lang == "ar":
        for rx, name in _AR_ALIASES:
            rest = rx.sub(f" {name} ", rest)
        if [w for w in re.findall(r"[؀-ۿ]+", rest) if w not in _AR_FILLER]:
            return None                              # Arabic words we cannot match against file names: no guess
    words = [w for w in _TOKEN.findall(rest.lower()) if w not in _EN_FILLER and len(w) >= 2]
    if not words:
        return None
    return FileAsk(lang, " ".join(words), latest, (), tuple(_stem(w) for w in words))


def pick_number(text: str) -> int | None:
    """A single digit 1-9 alone (a choice from the numbered list; beyond the list gets "Reply with a number")."""
    m = re.fullmatch(r"\s*#?\s*([1-9])\s*[.)]?\s*", (text or "").translate(_AR_DIGITS))
    return int(m.group(1)) if m else None


# ---------------------------------------------------------------- settings and the guard
def _real(p) -> Path | None:
    try:
        return Path(os.path.realpath(p))
    except (OSError, ValueError):
        return None


def _inside(child: Path, parent: Path) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(str(child)), os.path.normcase(str(parent))]) == \
            os.path.normcase(str(parent))
    except ValueError:                               # different drives on Windows
        return False


def _is_link(p) -> bool:
    return os.path.islink(p) or (hasattr(os.path, "isjunction") and os.path.isjunction(p))


# the bot's own state folders (the data folder that holds MASTER LOGS is NOT one: the owner may ask for that file; its
# index / database files are denied by name)
_STATE_KEYS = (("paths", ("out_dir", "outbox_dir", "work_dir", "dc_discrepancies")),
               ("gatepass", ("registry_dir", "cards_dir", "out_dir", "work_dir", "ledger_path")),
               ("approvals", ("store_dir", "drafts_dir", "signatures_dir")),
               ("media", ("store_dir", "work_dir")))


def _deny_paths(cfg: dict, extra=()) -> list[Path]:
    """The repo, every state / data folder the config names, the bridge data and anything passed in (the pilot's
    state folder): never a root, never served."""
    from zevbot.config import REPO, resolve_repo_path
    out = [_real(REPO)]
    for section, keys in _STATE_KEYS:
        sec = cfg.get(section) if isinstance(cfg.get(section), dict) else {}
        for k in keys:
            v = sec.get(k)
            if isinstance(v, str) and v.strip():
                p = _real(resolve_repo_path(v))
                out.append(p.parent if p is not None and p.suffix else p)   # a file: its folder
    v = cfg.get("bridge_data_dir")
    if isinstance(v, str) and v.strip():
        out.append(_real(resolve_repo_path(v)))
    out += [_real(p) for p in extra if p]
    return [d for d in dict.fromkeys(out) if d is not None]


def settings(cfg: dict, extra_deny=()) -> dict:
    """{'enabled': bool, 'roots': [real Path], 'deny': [real Path]}. A root is dropped when it is not a plain folder,
    is reached through a link, lies inside the repo, contains / sits inside a state folder, or has a denied folder
    name anywhere in its own path."""
    f = cfg.get("files") if isinstance(cfg.get("files"), dict) else {}
    deny = _deny_paths(cfg, extra_deny)
    roots, offline = [], 0
    raw = f.get("request_roots")
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, str) or not r.strip() or "\x00" in r:
            continue
        p = Path(r)
        if not p.is_absolute() or ".." in p.parts or accounts_path(p, True) or _is_link(p):
            continue
        if not p.is_dir():                    # configured, but not reachable now (the server is off)
            offline += not any(denied_dir(part) for part in p.parts[1:])
            continue
        rp = _real(p)
        if rp is None or any(_inside(rp, d) or _inside(d, rp) for d in deny):
            continue
        if any(denied_dir(part) for part in rp.parts[1:]):
            continue
        roots.append(rp)
    given = len(raw) if isinstance(raw, list) else 0
    return {"enabled": f.get("enabled") is True, "roots": list(dict.fromkeys(roots)), "deny": deny,
            "dropped": given - len(roots), "offline": offline}


def denied_name(name: str) -> bool:
    n = name.lower()
    return any(fnmatch.fnmatchcase(n, pat) for pat in DENY_FILE_PATTERNS)


def accounts_dir(name: str) -> bool:
    return "accounts" in str(name).lower()


def accounts_path(path, is_dir: bool = False) -> bool:
    """Is this file (or, with is_dir, this folder) inside a folder whose name contains "Accounts"? Lexical, so the disk
    is never touched. A FILE that only has the word in its own name is not one."""
    parts = Path(path).parts
    return any(accounts_dir(part) for part in (parts if is_dir else parts[:-1]))


def denied_dir(name: str) -> bool:
    n = name.lower()
    if accounts_dir(n):
        return True
    return n in DENY_DIRS or n.startswith(DENY_DIR_PREFIX) or any(fnmatch.fnmatchcase(n, p) for p in DENY_DIR_PATTERNS)


def _odd_part(part: str) -> bool:
    """A name Windows would read as something else: a stream (':'), a trailing dot or space, an 8.3 alias ('~1')."""
    return ":" in part or part != part.rstrip(". ") or bool(re.search(r"~\d", part))


def guard(path, roots: list[Path], deny: list[Path], extensions, max_bytes: int = MAX_BYTES) -> tuple[bool, str, int]:
    """(ok, reason, size) for one file: inside a root by its real path, no link or '..' on the way, nothing denied."""
    if not isinstance(path, (str, Path)) or not str(path) or "\x00" in str(path):
        return False, "bad_path", 0
    p = Path(path)
    if not p.is_absolute() or ".." in p.parts:
        return False, "bad_path", 0
    lex = Path(os.path.normpath(str(p)))
    if accounts_path(lex):
        return False, "denied", 0                    # before any look at the disk, whatever the root is
    root = next((r for r in roots if _inside(lex, r)), None)
    if root is None:
        return False, "outside_roots", 0
    rel = Path(os.path.relpath(lex, root))
    if rel.parts[:1] == ("..",) or str(rel) == ".":
        return False, "outside_roots", 0
    if any(_odd_part(part) for part in rel.parts):
        return False, "odd_name", 0
    node = root
    for part in rel.parts:
        node = node / part
        if _is_link(node):
            return False, "link_in_path", 0
    for part in rel.parts[:-1]:
        if denied_dir(part):
            return False, "denied", 0
    if denied_name(rel.parts[-1]):
        return False, "denied", 0
    real = _real(lex)
    if real is None or not _inside(real, root) or real == root:
        return False, "outside_roots", 0
    if os.path.normcase(str(real)) != os.path.normcase(str(lex)):
        return False, "alias", 0                     # the walked name is not the real name (alias, case trick)
    if any(_inside(real, d) for d in deny):
        return False, "denied", 0
    try:
        st = os.lstat(real)
    except OSError:
        return False, "missing", 0
    if not stat.S_ISREG(st.st_mode):
        return False, "not_regular_file", 0
    if st.st_nlink > 1:
        return False, "hardlink", 0                  # another name for the same bytes may live outside the root
    if real.suffix.lower().lstrip(".") not in extensions:
        return False, "extension_not_allowed", 0
    if st.st_size <= 0:
        return False, "empty", 0
    if st.st_size > min(MAX_BYTES, max_bytes):
        return False, "too_large", st.st_size
    return True, "ok", st.st_size


# ---------------------------------------------------------------- finding
@dataclass
class Found:
    path: Path
    name: str
    rev: int
    mtime: float
    size: int
    old: bool = False       # it sits in a draft, backup, old or superseded folder


@dataclass
class Search:
    items: list = field(default_factory=list)
    complete: bool = True


_REV = re.compile(r"(?:\brev(?:ision)?|(?<![A-Za-z])r)[\s._-]*(\d{1,3})(?!\d)", re.I)


def file_rev(stem: str, refs: tuple = ()) -> int:
    """The revision in a file name, of the asked reference when one is given; -1 when the name shows none."""
    from zevbot.dc.refs import parse_refs
    loose = list(_LOOSE_REF.finditer(stem))
    for m in loose:
        t = m.group(1).upper()
        if refs and (_TYPE_ALIAS.get(t, t), m.group(2).upper(), int(m.group(3))) not in refs:
            continue
        if m.group(4) or m.group(5):
            return int(m.group(4) or m.group(5))
    if not loose:
        h = _HYPHEN_REV.search(stem)
        if h and (not refs or set(_ref_tuples(stem)) & set(refs)):
            return int(h.group(2))
        for r in parse_refs(stem):
            t, d, n = r["key"].split("-", 2)
            if refs and (t, d, int(n) if n.isdigit() else n) not in refs:
                continue
            if r.get("rev") not in (None, ""):
                try:
                    return int(r["rev"])
                except ValueError:
                    pass
    m = _REV.search(stem)
    return int(m.group(1)) if m else -1


def _matches(ask: FileAsk, stem: str) -> bool:
    if ask.refs:
        return bool(set(_ref_tuples(stem)) & set(ask.refs))
    words = {_stem(w) for w in _TOKEN.findall(stem.lower())}
    joined = " ".join(_TOKEN.findall(stem.lower()))
    return all(w in words or (len(w) >= 4 and w in joined) for w in ask.words)


_OLD_WORDS = frozenset({"draft", "drafts", "backup", "backups", "superseded", "old", "archive", "archives",
                        "archived", "wip",
                        "unsigned"})
_OLD_NEUTRAL = frozenset({"drawing", "drawings", "submittal", "submittals", "file", "files", "copy", "copies",
                          "revision", "revisions", "version", "versions", "rev", "r"})
_OLD_ANYWHERE = frozenset({"draft", "drafts", "superseded", "unsigned", "wip", "obsolete", "outdated"})   # anywhere
_NOT_A_DRAFT = re.compile(r"back[\W_]*draft|draft[\W_]*(?:curtain|stop)s?")                       # building parts
_OLD_PREFIX = re.compile(r"[\W\d_]*(?:old|backups?|archived?)[\W_]+", re.I)
_DO_NOT_USE = re.compile(r"(?<![a-z])do[^a-z]*not[^a-z]*use(?![a-z])")                           # in a name


def old_folder_name(name: str) -> bool:
    """A folder of drafts or old copies: it says draft / superseded / obsolete ... anywhere, or its WHOLE name, numbers and
    punctuation aside, is old / backup / archive words plus neutral ones ("02- Old drawings"); those words as one word
    of a title ("Backup Generator") do not count."""
    words = set(re.findall(r"[^\W\d_]+", _NOT_A_DRAFT.sub("damper", name.lower()).replace("_", " ")))
    m = _OLD_PREFIX.match(name)
    if m and _ref_tuples((name[m.end():].split() or [""])[0]):   # "OLD_<reference>": the reference right after the word
        return True
    return bool(words & _OLD_ANYWHERE or _DO_NOT_USE.search(name.lower())) \
        or bool(words & _OLD_WORDS) and words <= _OLD_WORDS | _OLD_NEUTRAL


def old_file_name(stem: str) -> bool:
    """A file marked as a draft or old copy: draft / superseded / obsolete ... anywhere in its name, or "old",
    "backup", "archive" as its last word ("... Planting OLD", never "Old Town planting")."""
    words = re.findall(r"[a-z]+", _NOT_A_DRAFT.sub("damper", stem.lower()))
    return bool(words) and (bool(_OLD_ANYWHERE & set(words) or _DO_NOT_USE.search(stem.lower()))
                            or words[-1] in _OLD_WORDS)


def _old_copy(path: str, roots: list[Path]) -> bool:
    for root in roots:
        try:
            parts = Path(path).relative_to(root).parts
        except ValueError:
            continue
        if any(old_folder_name(p) for p in parts[:-1]):
            return True
    return old_file_name(Path(path).stem)


def find(ask: FileAsk, roots: list[Path], deny: list[Path], extensions, clock=time.monotonic) -> Search:
    """Every guarded file whose name matches, best first (highest revision, then newest). Links are never followed;
    denied folders are never entered. Size is judged when sending (a too-large match is still found and said)."""
    out, seen, n, t0 = Search(), set(), 0, clock()
    stack = [(r, 0) for r in roots if not accounts_path(r, True)]
    while stack:
        d, depth = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            n += 1
            if n > WALK_MAX_FILES or clock() - t0 > WALK_MAX_S:
                out.complete = False
                stack = []
                break
            try:
                if e.is_symlink() or _is_link(e.path):
                    continue
                if e.is_dir(follow_symlinks=False):
                    if depth < WALK_MAX_DEPTH and not denied_dir(e.name):
                        stack.append((Path(e.path), depth + 1))
                    continue
                if not e.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            stem, ext = os.path.splitext(e.name)
            if ext.lower().lstrip(".") not in extensions or denied_name(e.name) or not _matches(ask, stem):
                continue
            ok, why, size = guard(e.path, roots, deny, extensions)
            if not ok and why != "too_large":
                continue
            real = _real(e.path)
            if real in seen:
                continue
            seen.add(real)
            try:
                mtime = e.stat(follow_symlinks=False).st_mtime
            except OSError:
                continue
            out.items.append(Found(Path(e.path), e.name, file_rev(stem, ask.refs), mtime, size,
                                   _old_copy(e.path, roots)))
    out.items.sort(key=lambda f: (f.rev, f.mtime, f.name), reverse=True)
    if ask.latest and ask.refs:       # "latest": an old copy stays only when no proper copy has its revision or a higher
        best: dict = {}
        for f in out.items:
            if not f.old:
                for t in _ref_tuples(f.name):
                    best[t] = max(f.rev, best.get(t, f.rev))
        out.items = [f for f in out.items if not f.old or not any(
            t in best and f.rev <= best[t] for t in set(_ref_tuples(f.name)) & set(ask.refs))]
    return out


def auto_pick(ask: FileAsk, items: list[Found]) -> bool:
    """Send the best match without asking: only one match, or "latest" of ONE reference (every match is a revision of
    the same document). "latest" with name words or several references lists the matches, newest first."""
    if all(f.old for f in items) or (ask.latest and any(f.old for f in items)):
        return False                  # never sent unasked: only old copies, or an old copy with a higher revision
    return len(items) == 1 or (ask.latest and len(ask.refs) == 1)


# ---------------------------------------------------------------- replies
_MORE_WORD = re.compile(
    r"^(?:(?:show|send|give)\s+(?:me\s+)?)?(?:the\s+)?(?:more|next|rest|others?)(?:\s+(?:please|pls|plz|ones?|options?|"
    r"results?|items?|files?|matches|submittals?|page))?$|^(?:ziyada|zyada)$"
    r"|^(?:المزيد|مزيد|زياده|كمل|التالي|الباقي|باقي)(?:\s+(?:لو\s+سمحت|من\s+فضلك))?$", re.I)


def more_word(text: str) -> bool:
    """MORE: the reply that asks for the next page of a capped list ('more', 'MORE', 'next', 'show me more', المزيد)."""
    t = " ".join(str(text or "").split())[:40]
    t = re.sub(r"[.!?،؟]+$", "", t).strip()
    return bool(t) and bool(_MORE_WORD.match(_norm_ar(t) if lang_of(t) == "ar" else t))


def old_note(ask: FileAsk, items: list[Found]) -> str:
    """The note about old copies for a whole list of matches ('' = none); kept for the pages after MORE."""
    old = [getattr(f, "old", False) for f in items]
    if old and all(old):
        return "only_old"
    return "newer_old" if old and old[0] and ask.latest else ""


def list_text(ask: FileAsk, items: list[Found], complete: bool = True, total: int | None = None,
              hidden: int | None = None, note: str | None = None) -> str:
    """The numbered choices (at most MAX_CHOICES shown). A page after MORE passes the whole count (total) and how many
    are still hidden after it; the first page works both out itself. A capped list says how many more there are."""
    t = TEXT[ask.lang]
    shown = items[:MAX_CHOICES]
    total = len(items) if total is None else total
    hidden = (len(items) - len(shown)) if hidden is None else hidden
    rows = [] if complete else [(HS.ICON_NOTE, t["l_note"], t["n"]["partial_some"])]
    note = old_note(ask, items) if note is None else note
    if note:
        rows.append((HS.ICON_NOTE, t["l_note"], t["n"][note]))
    lines = [HS.item(i, f.name) for i, f in enumerate(shown, 1)]
    if hidden > 0:
        lines.append(HS.row("➕", t["l_more"], t["n"]["more"].format(k=len(shown), n=total, r=hidden)))
    return HS.card(_ICON["many"], t["h"]["many"].format(n=total, q=ask.query), rows, lines,
                   t["f"]["many_more" if hidden > 0 else "many"])


def too_large_text(lang: str, size: int, cap: int) -> str:
    return message(lang, "too_large", mb=round(size / (1 << 20), 1), lim=min(cap, MAX_BYTES) >> 20)


def is_privileged(role) -> bool:
    return RL.normalize_role(role) in RL.PRIVILEGED


# ---------------------------------------------------------------- the copy that is sent
def copy_for_send(src: Path, folder: Path, tag: str, clock=time.time, max_bytes: int = MAX_BYTES,
                  name: str | None = None) -> Path:
    """Copy the original (never moved, never edited) into <recipient folder>/requests/<tag>/<safe name>, atomically.
    The file opened must be the file just checked (same identity, still one link, no link in its place) and no more
    than max_bytes are copied. Copies older than a day in that requests folder are removed first."""
    from zevbot.outbox import sanitize_file_name
    if accounts_path(src):
        raise OSError("accounts_folder")
    base = folder / "requests"
    _prune(base, clock())
    dest_dir = base / (re.sub(r"[^A-Za-z0-9]", "", tag)[:24] or "x")
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem, ext = os.path.splitext(name or src.name)
    stem = re.sub(r"^[^A-Za-z0-9]+", "", stem) or "file"          # the outbox wants a letter or digit first
    dest = dest_dir / sanitize_file_name(stem, ext.lstrip(".") or "bin")
    tmp = dest.with_name(dest.name + ".part")
    before = os.lstat(src)
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode) or _is_link(src):
        raise OSError("not_a_regular_file")
    try:
        with open(src, "rb") as fi:
            now = os.fstat(fi.fileno())
            if (now.st_ino, now.st_dev, now.st_size) != (before.st_ino, before.st_dev, before.st_size) \
                    or now.st_nlink > 1 or now.st_size > max_bytes:
                raise OSError("file_changed")
            with open(tmp, "wb") as fo:
                copied = 0
                while True:
                    chunk = fi.read(1 << 20)
                    if not chunk:
                        break
                    copied += len(chunk)
                    if copied > max_bytes:
                        raise OSError("file_grew")
                    fo.write(chunk)
        if copied != before.st_size:
            raise OSError("copy_size_mismatch")
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return dest


def _prune(base: Path, now: float) -> None:
    if not base.is_dir() or _is_link(base):
        return
    for d in base.iterdir():
        try:
            if _is_link(d) or not d.is_dir():
                continue
            files = list(d.iterdir())
            if all(f.is_file() and not _is_link(f) and now - f.stat().st_mtime > COPY_KEEP_S for f in files):
                for f in files:
                    f.unlink()
                d.rmdir()
        except OSError:
            continue


# ---------------------------------------------------------------- the numbered choice
class PickMemory:
    """sender key -> the numbered choices of the last list (real paths, outside Git, 10 minutes). A damaged file is
    treated as empty, never a crash."""

    def __init__(self, path: Path | str, clock=time.time, ttl_s: int = PICK_TTL_S, log=None):
        self.path, self.clock, self.ttl, self.log = Path(path), clock, ttl_s, log
        self._lock = threading.Lock()

    def _live(self, v) -> bool:
        if not isinstance(v, dict) or not isinstance(v.get("paths"), list):
            return False
        ts = v.get("ts")
        return isinstance(ts, (int, float)) and 0 <= self.clock() - ts <= self.ttl

    def _load(self) -> dict:
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {k: v for k, v in d.items() if self._live(v)} if isinstance(d, dict) else {}

    def _save(self, d: dict) -> None:
        write_state(self.path, json.dumps(d), self.log)

    def put(self, key: str, lang: str, query: str, paths: list[Path], rest: list[Path] | None = None,
            total: int | None = None, complete: bool = True, note: str = "") -> None:
        """The choices shown (paths), the matches not shown yet (rest: the next pages, MORE), the whole count."""
        with self._lock:
            d = self._load()
            d[key] = {"ts": self.clock(), "lang": lang if lang in TEXT else "en", "query": query,
                      "paths": [str(p) for p in paths], "rest": [str(p) for p in (rest or [])],
                      "total": total if total is not None else len(paths) + len(rest or []), "complete": bool(complete),
                      "note": note}
            self._save(d)

    def get(self, key: str) -> dict | None:
        with self._lock:
            v = self._load().get(key)
            return v if v and all(isinstance(p, str) for p in v["paths"]) else None

    def clear(self, key: str) -> None:
        with self._lock:
            d = self._load()
            if key in d:
                d.pop(key)
                self._save(d)
