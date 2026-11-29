"""Arabic for Document Control: topic words (question -> English title words) from an owner-editable data file.

The title index is English and its folding keeps only a-z0-9, so an Arabic question used to reach the lookup as "no
topic". The profile's arabic_topics.json (profiles/<name>/) maps Arabic site words and short phrases to the English title words;
config `dc.arabic_topics` (a dict) adds entries on top. Latin text (a reference) is kept.

A question with an Arabic content word that is in none of the lists is never guessed ("control panel" is not
"panel"): the text is returned unchanged and the lookup asks which document.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from zevbot import housestyle as HS
from zevbot import profile as P

log = logging.getLogger("zevbot.dc.arabic")

DATA_FILE = P.active().root / "arabic_topics.json"   # in the profile folder, not under a data/ folder: .gitignore keeps data/ out of git
AR_LETTER = r"[ء-ي]"
_AR_DIACRITICS = re.compile(r"[ً-ٰٟـ]")
_AR_LETTERS = re.compile(r"[ء-ي]+|[^\sء-ي]+")
MAX_PHRASE = 3


def ar_norm(w: str) -> str:
    """One Arabic word, folded: no diacritics, أإآ -> ا, ى -> ي, ة -> ه, a leading ال removed."""
    w = _AR_DIACRITICS.sub("", w)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        w = w.replace(a, b)
    for pre in ("وبال", "وال", "بال", "فال", "كال", "لل"):  # and-the / with-the / for-the: "للسطح" is "سطح", "للري" is "ري"
        if w.startswith(pre) and len(w) - len(pre) >= 2:
            rest = w[len(pre):]
            return w if rest in _FUNCTION_WORDS else rest
    if w.startswith("ال") and len(w) >= 4:                      # "الري" (the irrigation) is "ري": short words too
        return w if w[2:] in _FUNCTION_WORDS else w[2:]
    return w


# a two-letter function word an article-strip must not manufacture ("الما" is the water, not "ما" what; "والده" is not "ده")
_FUNCTION_WORDS = {"ما", "في", "ده", "دي", "لي", "من", "مع", "عن", "لا", "اي", "او"}


def _norm_phrase(p: str) -> str:
    return " ".join(ar_norm(w) for w in str(p).split())


class ArabicData:
    """fillers, drop words and topic words (single words and phrases), all folded."""

    def __init__(self, fillers=(), drop=(), topics=None):
        # a one-word filler is a word; a several-word filler ("الجدول الزمني", the timeline) counts only as that phrase,
        # so its words alone ("الجدول", a schedule) stay unknown
        self.fillers = {ar_norm(f) for f in fillers if len(str(f).split()) == 1}
        self.filler_phrases = {_norm_phrase(f) for f in fillers if len(str(f).split()) > 1}
        self.drop = {ar_norm(w) for d in drop for w in str(d).split()}
        self.topics = {_norm_phrase(k): str(v) for k, v in (topics or {}).items() if str(k).strip() and str(v).strip()}

    def merged(self, extra: dict | None) -> "ArabicData":
        """A copy with the owner's `dc.arabic_topics` entries added (they win over the data file)."""
        if not extra:
            return self
        out = ArabicData()
        out.fillers, out.drop, out.filler_phrases = set(self.fillers), set(self.drop), set(self.filler_phrases)
        out.topics = dict(self.topics)
        for k, v in extra.items():
            if str(k).strip() and str(v).strip():
                out.topics[_norm_phrase(k)] = str(v)
        return out


def load_data(path: Path | None = None) -> ArabicData:
    """The data file. A missing or unreadable file gives empty lists (every Arabic word is then unknown, so every
    Arabic topic question is ambiguous): that is logged as an ERROR, loudly, never silent."""
    f = Path(path or DATA_FILE)
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("the top level must be an object")
    except (OSError, ValueError) as e:
        log.error("Arabic topic words NOT loaded from %s (%s): Arabic questions will not resolve", f.name, e)
        return ArabicData()
    out = ArabicData(data.get("fillers") or (), data.get("drop") or (), data.get("topics") or {})
    if not out.topics:
        log.error("Arabic topic words file %s holds no topics: Arabic questions will not resolve", f.name)
    return out


DEFAULT = load_data()


def has_arabic(text: str) -> bool:
    return bool(re.search(AR_LETTER, text or ""))


# "how many" in Arabic ("كم", "كام", "عدد"): the translated question must keep it, or a count question reads as a title search
COUNT_WORDS = {"كم", "كام", "عدد"}
# the Arabic wording of lane D-A's out-of-scope answer ("I only hold the document register for <project> (submittals,
# RFIs, inspections); I don't have cost, programme or manpower data."): cost, price, budget, programme, manpower, other projects
OUT_OF_SCOPE_AR = HS.card(
    "🗂️", "خارج نطاق السجل",
    [(HS.ICON_NOTE, "ملاحظة", P.get_str("replies.out_of_scope_note_ar"))],
    footer="ليس لدي بيانات التكلفة أو البرنامج الزمني أو العمالة.")


def out_of_scope_text(lang: str = "ar") -> str:
    """The out-of-scope card in Arabic (the English one is in zevbot/dc/service.py); `lang` other than "ar" returns it in English."""
    if lang == "ar":
        return OUT_OF_SCOPE_AR
    from zevbot.dc.service import OUT_OF_SCOPE
    return OUT_OF_SCOPE


_PRONOUN_SUFFIXES = ("ها", "هم", "كم", "ه", "ك")   # "اعتماده" (its approval) is the filler "اعتماد" + "ه"


def _is_filler(w: str, d: ArabicData) -> bool:
    if w in d.drop or w in d.fillers:
        return True
    return any(w.endswith(sfx) and len(w) - len(sfx) >= 3 and w[: -len(sfx)] in d.fillers for sfx in _PRONOUN_SUFFIXES)


def _scan(text: str, d: ArabicData) -> tuple[list[str], list[str], list[str]]:
    """(English words and Latin tokens in order, Latin tokens, Arabic words in none of the lists)."""
    toks = _AR_LETTERS.findall(text)
    out, latin, unknown, i = [], [], [], 0
    while i < len(toks):
        tok = toks[i]
        if re.search(AR_LETTER, tok):
            hit = None
            for n in range(min(MAX_PHRASE, len(toks) - i), 0, -1):  # the longest phrase first
                group = toks[i:i + n]
                if all(re.fullmatch(AR_LETTER + "+", g) for g in group):
                    phrase = " ".join(ar_norm(g) for g in group)
                    if phrase in d.topics:
                        hit = (n, d.topics[phrase])
                        break
                    if n > 1 and phrase in d.filler_phrases:
                        hit = (n, None)
                        break
            if hit:
                if hit[1] is not None:
                    out.append(hit[1])
                i += hit[0]
                continue
            if not _is_filler(ar_norm(tok), d):
                unknown.append(tok)
        elif re.search("[A-Za-z0-9]", tok):
            out.append(tok)
            latin.append(tok)
        i += 1
    return out, latin, unknown


def unknown_words(text: str, extra: dict | None = None, data: ArabicData | None = None) -> list[str]:
    """Arabic words of the text that are in none of the lists (a topic the bot cannot read). A question holding one
    is never answered from the previous question's topic (zevbot.dc.service: no follow-up carry-over)."""
    if not has_arabic(text):
        return []
    return _scan(text, (data or DEFAULT).merged(extra))[2]


def arabic_topic_query(text: str, extra: dict | None = None, data: ArabicData | None = None) -> str:
    """An Arabic question as English title words plus any Latin text (a reference) it holds. Unchanged when the
    text has no Arabic, or when an Arabic content word is in none of the lists and no reference is there to decide."""
    if not has_arabic(text):
        return text
    out, latin, unknown = _scan(text, (data or DEFAULT).merged(extra))
    if unknown:
        # a content word the lists lack: never search on the mapped words alone ("control panel" is not "panel",
        # with or without "status" / "pls" / "2" beside it). Only a reference in the text can still decide.
        from zevbot.dc.refs import parse_refs
        refs = [t for t in latin if parse_refs(t)]
        return " ".join(refs) if refs else text
    if any(ar_norm(t) in COUNT_WORDS for t in _AR_LETTERS.findall(text) if re.fullmatch(AR_LETTER + "+", t)):
        money = any(w in ("cost", "price", "budget") for w in out)
        out = ["how much" if money else "how many"] + out   # "كم مخطط معتمد" is a count question; "كم تكلفة" is how much
    return " ".join(out) if out else text
