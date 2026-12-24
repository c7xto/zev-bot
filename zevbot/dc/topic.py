"""Title matching without a ref (synonyms, plural folding, typo/fuzzy) and per-sender follow-up topics.

- Synonyms / related words: one list per topic (config `dc.synonyms` extends the defaults below).
  Word pairs count too ("light fittings" is the same topic as "lighting").
- Conservative stemming (stem()): "-ing"/"-ed" endings and a final "e" are dropped from longer words,
  for both the query and the titles ("coated" ~ "coating"). Only exact stems match; the one prefix rule
  is has_prefix_word(): a 7+ letter word also finds the same word plus up to 4 letters ("sanitary" ~ "sanitaryware").
- A title is a hit only when it holds every content word exactly (after plural folding and stemming)
  or via a synonym. A typo-corrected or fuzzy match is only ever offered as a "closest title", never a status.
- Follow-ups ("any update?", "is it returned?") reuse the sender's last topic for 30 minutes,
  per sender, never shared. TopicMemory keeps it in memory; FileTopicMemory keeps the last topic
  per sender key in a local gitignored file (.sessions/dc_topic.json) so it survives the fresh
  process each message starts. The key is a keyed hash made by the responder, never a phone number.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path

from zevbot import profile as P

# The project's topic words live in the profile (`topics.synonyms`): one list per topic. Related-word pairs ("light fittings"
# is "lighting") are listed as phrases; a bare generic word ("fittings") appears only inside pairs.
DEFAULT_SYNONYMS = {k: list(v) for k, v in P.get("topics.synonyms").items()}

STOP = set("""status rev revision latest current approved approval returned return submitted submit sent code where is
are the of for what whats what's find in logs log gmail email emails mail check search look submittal submittals
submission submissions any update updates our my please pls show me a an and on to master with about tell consultant
it this that has have been was were did do does who when why whom give get item items us we can you how there now at
by from which list all yet still already not no yes ok okay hi hello thanks thank dc document documents control
doc docs date dates info details detail quick know if be will would could should happened happen
open outstanding pending closed rejected withdrawn under review noted revise resubmit cancelled responded
news timeline history withdraw withdrew withdrawal same one
so uh um or they them their thing things stuff guys got
how many number count total much
say says said saying answered answer answers far up
so far doing done going doe anything everything something staus staut
isn aren wasn weren didn doesn don hasn haven hadn won wouldn couldn shouldn never""".split())
# Question words that ARE words of some titles (stand pipe, overall layout, 3 month look ahead): kept in the first search, left
# out only when the AND of all words finds nothing ("irrigation pump room - where does it stand?"). "cost" is no stop word: a
# question about cost must not turn into a list of the other words' items (the out-of-scope answer is lane D-A's).
SOFT_STOP = set("stand stands standing overall month months week weeks".split())
# ... and only when the question USES the word as a question word ("where does it stand", "stand on", "overall status");
# "hose stand" or "overall layout playground" keep the word: it is the noun, and dropping it would answer another question
_SOFT_QUESTION_RE = {
    # a verb before it, nothing but "on / with ..." after it: "where does it stand", "where do we stand on screed", "how does
    # the park stand". NOT "where is the bike stand?" (the noun) or "stand pipe".
    "stand": re.compile(r"\b(where|how)\s+(does|do|did|will|would|are\s+we|we)\b[^?.!]*?\bstand(s|ing)?\s*(?:(on|with)\b[^?.!]*)?[?.!]*\s*$",
                        re.I),
    "overall": re.compile(r"\boverall\s+(status|progress|picture|position|summary|state)\b", re.I),
}
# "this week", "last month": a time phrase, not a title search ("anything rejected this week?" has no title word)
_TIME_PHRASE = re.compile(r"\b(this|last|next|past|every|each)\s+(week|month)s?\b(?!\s+look\s*-?\s*ahead)", re.I)   # "this week look ahead" is a title


def soft_question_word(w: str, text: str) -> bool:
    """True when the SOFT_STOP word `w` is used as a question word in `text` (and may be left out of a failed search)."""
    key = "stand" if sing(w) in ("stand", "standing") or w.startswith("stand") else "overall" if w == "overall" else None
    return bool(key and _SOFT_QUESTION_RE[key].search(text or ""))


TYPEW = set("""material materials method statement statements statment statments shop drawing drawings rfi rfis ncr ncrs wir wirs mir mirs
pq prq prequalification pre qualification tec technical sample samples inspection inspections request requests sor
sors wfi""".split())

FOLLOWUP_RE = re.compile(
    r"^\s*(ok\s*,?\s*|please\s+|pls\s+|can\s+you\s+|and\s+)?("
    r"(find|check|search|look)(\s+(it|this|that|for\s+it))?(\s+up)?(\s+(again|in\s+(the\s+)?(master\s*)?logs?|"
    r"in\s+gmail|in\s+(the\s+)?e-?mails?|(the\s+)?(master\s*)?logs?|gmail|e-?mails?))*"
    r"|(search|try|check)\s+again|any\s+updates?|anything\s+new|what\s+about\s+now|still\s+nothing"
    r")\s*(please|pls)?\s*[?.!]*\s*$", re.I)
_PRONOUN_RE = re.compile(r"\b(it|its|this|that|same|one)\b", re.I)


@lru_cache(maxsize=65536)
def sing(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        return w[:-2]
    if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def stem(w: str) -> str:
    """Conservative stem: plural folded, then '-ing' (7+ letters) or '-ed' (6+), then a final 'e' (5+)."""
    w = sing(w)
    if w.startswith("syn") or not w.isalpha():
        return w
    if len(w) >= 7 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) >= 6 and w.endswith("ed"):
        w = w[:-2]
    if len(w) >= 5 and w.endswith("e"):
        w = w[:-1]
    return w


def has_word(w: str, toks) -> bool:
    """w (a query token) is in a title's token set, directly or by its stem."""
    return w in toks or (not w.startswith("syn") and stem(w) in toks)


PREFIX_MIN, PREFIX_SUFFIX_MAX = 5, 4


def has_prefix_word(w: str, toks) -> bool:
    """A 5+ letter query word that starts a title word with at most 4 more letters: 'sanitary' ~ 'sanitaryware',
    'block' ~ 'blockwork', 'electric' ~ 'electrical'. Shorter words stay exact. A title reached only this way is a
    prefix-only hit: listed after the direct ones, kept out of every verdict, and never an answer on its own
    (TitleIndex.match returns suggestions when no title is a direct hit)."""
    if len(w) < PREFIX_MIN or w.startswith("syn") or not w.isalpha():
        return False
    return any(t != w and t.startswith(w) and len(t) - len(w) <= PREFIX_SUFFIX_MAX for t in toks)


def syn_map(extra: dict | None = None) -> list[tuple[str, str]]:
    topics = {k: list(v) for k, v in DEFAULT_SYNONYMS.items()}
    for canon, phrases in (extra or {}).items():
        if str(canon).startswith("_") or not isinstance(phrases, list):
            continue
        topics.setdefault(str(canon).lower(), []).extend(str(p).lower() for p in phrases)
    m = {}
    for canon, phrases in topics.items():
        tok = "syn" + re.sub(r"[^a-z0-9]", "", canon.lower())
        for p in set(phrases + [canon]):
            m[p.lower()] = tok
    return sorted(m.items(), key=lambda kv: -len(kv[0]))  # longest phrase first


@lru_cache(maxsize=65536)
def _fold(s: str) -> str:
    return " " + " ".join(sing(w) for w in re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).split()) + " "


def _title_syns(title: str, syn) -> set[str]:
    """Every synonym token a title holds, each phrase on its own: "Landscape Planting Plan" holds both the planting and the
    landscape synonym (norm_tokens replaces the longer phrase first and would hide the shorter one)."""
    t = _fold(title)
    return {tok for phrase, tok in syn if _fold(phrase) in t}


def norm_tokens(s: str, syn) -> list[str]:
    t = _fold(s)  # plural folding first, so "cells" == "cell"
    for phrase, tok in syn:
        t = t.replace(_fold(phrase), " " + tok + " ")
    return t.split()


def content_tokens(text: str, syn) -> list[str]:
    text = _TIME_PHRASE.sub(" ", text or "")
    return [w for w in norm_tokens(text, syn) if w not in STOP and sing(w) not in STOP and w not in TYPEW
            and (len(w) > 2 or w.startswith("syn")) and not re.fullmatch(r"\d+", w)]


def content_words(text: str) -> list[str]:
    """The user's own content words (unfolded), for labels and messages."""
    return [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]*", text or "")
            if w.lower() not in STOP and w.lower() not in TYPEW and not w.isdigit() and len(w) > 1]


def _lev(a: str, b: str, cap: int = 3) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _fuzzy(q: str, toks) -> bool:
    if len(q) < 5 or q.startswith("syn"):
        return False
    cap = 1 if len(q) <= 7 else 2
    return any(t[:1] == q[:1] and len(t) >= 5 and not t.startswith("syn") and _lev(q, t, cap) <= cap for t in toks)


MAX_RETRY_HITS = 1   # the drop-unknown-words retry offers a suggestion only for a clear match (one title); never an answer


def _fuzzy_any(w: str, items) -> bool:
    """A word one typo away from a word of some title is not 'unknown': the typo path handles it."""
    return any(_fuzzy(w, toks) for _, _, toks, _ in items)


def _compounds(title: str) -> set[str]:
    """Adjacent word pairs written together: 'Water Proofing' also counts as 'waterproofing'."""
    words = _fold(title).split()
    return {a + b for a, b in zip(words, words[1:]) if a.isalpha() and b.isalpha()}


def _uniq(pairs):
    seen, out = set(), []
    for k, t in pairs:
        if k not in seen:
            seen.add(k)
            out.append((k, t))
    return out


class TitleIndex:
    """Titles per ref key (the latest first, older revisions' titles after it), tokenised once per set of rows."""

    def __init__(self, titles: list[tuple[str, str, str]], synonyms: dict | None = None):
        """titles: [(ref_key, title, ref_type)]; a key may have several titles (renamed between revisions)."""
        self.syn = syn_map(synonyms)
        self.syn_words = {sing(x) for phrase, _ in self.syn for x in re.findall(r"[a-z0-9]+", phrase)}
        self.last_was: dict[str, str] = {}   # key -> the earlier title that matched the last query (not its current one)
        self.last_words: list[str] = []      # the content words of that query (to show the matching part of the old title)
        self.last_prefix_only: set[str] = set()   # keys of the last hits that matched only by a word start
        self.last_dropped: list[str] = []    # words left out of the last query (a question word of SOFT_STOP, or a word no
                                             # title holds: then only a suggestion was made); nothing shows it to the user yet
        items = [(k, t, set(norm_tokens(t, self.syn)) | set(norm_tokens(t, [])) | _title_syns(t, self.syn), (rt or "").upper())
                 for k, t, rt in titles if t]
        self.vocab = {tok for _, _, toks, _ in items for tok in toks if not tok.startswith("syn")}
        # stems and joined pairs are added after the vocabulary is taken, so typo correction never proposes them
        self.items = [(k, t, toks | {stem(x) for x in toks} | _compounds(t), rt) for k, t, toks, rt in items]

    def _join_split_words(self, q: list[str]) -> list[str]:
        """'water proofing' asked where the titles say 'waterproofing': the pair becomes one word."""
        out, i = [], 0
        while i < len(q):
            if i + 1 < len(q) and q[i].isalpha() and q[i + 1].isalpha() and q[i] + q[i + 1] in self.vocab:
                out.append(q[i] + q[i + 1])
                i += 2
                continue
            out.append(q[i])
            i += 1
        return out

    def correct_word(self, w: str) -> str:
        """A word missing from the vocabulary is a typo only when exactly one vocabulary word of 6+ letters
        with the same first letter is one edit away ('pavr' -> 'paver')."""
        f = sing(w)
        if len(f) < 6 or f in self.vocab or w in self.vocab or f in STOP or not f.isalpha() or f in self.syn_words or f in TYPEW:
            return w     # (a synonym phrase word such as "planting" is not a typo of "planing" when no title holds it)
        cands = [t for t in self.vocab if len(t) >= 6 and t[:1] == f[:1] and abs(len(t) - len(f)) <= 1
                 and _lev(f, t, 1) == 1]
        return cands[0] if len(cands) == 1 else w

    def correct_text(self, text: str) -> str:
        return re.sub(r"[A-Za-z]+", lambda m: self.correct_word(m.group(0).lower())
                      if self.correct_word(m.group(0).lower()) != m.group(0).lower() else m.group(0), text or "")

    def _verbatim_words(self, q: list[str]) -> set[str]:
        """Query words to match as typed, not by stem: the word is in the titles, and titles holding only its
        stem outnumber them, so the stem is a different word here ('flooring' is not 'floor': 18 vs 101
        titles), while a rarer stem stays a variant ('fencing' / 'fence')."""
        out = set()
        for w in q:
            s = stem(w)
            if w.startswith("syn") or s == w or w not in self.vocab:
                continue
            n_word = sum(1 for _, _, toks, _ in self.items if w in toks)
            n_stem = sum(1 for _, _, toks, _ in self.items if s in toks and w not in toks)
            if n_stem > n_word:
                out.add(w)
        return out

    def relevance(self, text: str) -> dict[str, int]:
        """key -> how many of the user's own words (plural-folded) are literally in the title; lists put the
        closest titles first ('light fittings' before every lighting item)."""
        words = {sing(w.lower()) for w in content_words(text or "")}
        out = {}
        for k, t, _, _ in self.items:
            if k in out:
                continue  # the current (first) title only: a match on an old revision's name ranks last
            title = {sing(x) for x in re.findall(r"[a-z0-9]+", t.lower())} | _compounds(t)
            out[k] = len(words & title)
        return out

    def match(self, text: str) -> tuple[list[str], list[tuple[str, str]], bool]:
        """(hits, closest, corrected). hits: keys whose title holds every content word (may state a status).
        closest: up to 3 (key, title) suggestions (never shown with a status)."""
        fixed = self.correct_text(text)
        corrected = fixed.lower() != (text or "").lower()
        q = list(dict.fromkeys(self._join_split_words(content_tokens(fixed, self.syn))))
        stood = [w for w in q if w in SOFT_STOP and w.startswith("stand") and soft_question_word(w, fixed)]
        if stood:
            # "where does the pump room stand": the verb shape is a question about the rest, so "stand" is left out of the
            # search at once and the rest ANSWERS ("where is the bike stand?" has no verb shape and keeps its noun)
            q = [w for w in q if w not in stood]
            if not q:
                return [], [], corrected
        if not q:
            return [], [], corrected
        rawq = set(re.findall(r"[a-z0-9]+", fixed.lower()))

        def rank(k, title, score):
            direct = len(rawq & set(re.findall(r"[a-z0-9]+", title.lower())))
            return (-score, -direct, k)

        verbatim = self._verbatim_words(q)

        def direct(w, toks):
            return (w in toks) if w in verbatim else has_word(w, toks)

        def hit(w, toks):
            return direct(w, toks) or has_prefix_word(w, toks)

        exact = sorted((rank(k, t, 1), k, t) for k, t, toks, _ in self.items if all(hit(w, toks) for w in q))
        self.last_was, self.last_words, self.last_prefix_only, self.last_dropped = {}, list(q), set(), list(stood)
        if not exact and len(q) > 1:
            # the AND of every word found nothing; first the SOFT_STOP words, then (below) the words no title holds
            soft = [w for w in q if w in SOFT_STOP and soft_question_word(w, fixed)]
            if soft and len(soft) < len(q):
                # a question word that is also a title word ("stand", "overall"): drop it only now, and answer on the rest
                rest = [w for w in q if w not in soft]
                again = sorted((rank(k, t, 1), k, t) for k, t, toks, _ in self.items if all(hit(w, toks) for w in rest))
                if again:
                    # "where does the irrigation pump room stand": the rest may be what was asked, but the reply cannot say
                    # that a word was left out, so it is a suggestion ("closest"), never a direct answer
                    self.last_dropped = soft
                    return [], _uniq((k, t) for _, k, t in again)[:3], corrected
        if not exact and len(q) > 1:
            unknown = [w for w in q if not w.startswith("syn") and not any(hit(w, toks) for _, _, toks, _ in self.items)
                       and not _fuzzy_any(w, self.items)]
            rest = [w for w in q if w not in unknown]
            if unknown and len(rest) >= 2:
                # a word no title holds ("mamsha", "price"): the rest may point at ONE title, offered as a suggestion only,
                # never as an answer (the reply could not say what was left out: "irrigation layout mamsha" is not SD-LAN-0006)
                again = sorted((rank(k, t, 1), k, t) for k, t, toks, _ in self.items if all(hit(w, toks) for w in rest))
                if again and len(again) <= MAX_RETRY_HITS:
                    self.last_dropped = unknown
                    return [], _uniq((k, t) for _, k, t in again)[:3], corrected
        if exact:
            direct_keys = {k for _, k, t in exact
                           if all(direct(w, next(tk for kk, tt, tk, _ in self.items if kk == k and tt == t)) for w in q)}
            self.last_prefix_only = {k for _, k, _t in exact if k not in direct_keys}
            if not direct_keys:
                # every title was reached by a word start only ("signa" ~ Signage, Signal): suggestions, never an answer
                self.last_prefix_only = set()
                return [], _uniq((k, t) for _, k, t in exact)[:3], False
            # a key whose CURRENT title (the first one indexed) does not hold the words matched only through an
            # earlier revision's title: remember that title, the answer says "(was: ...)"
            current = {}
            for k, t, _toks, _rt in self.items:
                current.setdefault(k, t)
            now = {k for _, k, t in exact if t == current.get(k)}
            for _, k, t in exact:
                if k not in now:
                    self.last_was.setdefault(k, t)
            found = _uniq((k, t) for _, k, t in exact)
            if corrected:
                return [], found[:3], True
            if len(found) == 1:
                # one title that only a prefix reached ("contact" ~ "Contactor") is a suggestion, never a status
                toks1 = next(tk for k, t, tk, _ in self.items if k == found[0][0] and t == found[0][1])
                if not all(has_word(w, toks1) for w in q):
                    return [], found, False
            return [k for k, _ in found], [], False
        near = []
        for k, t, toks, _ in self.items:
            n_ex = sum(1 for w in q if has_word(w, toks))
            n_fz = 0 if any(w.startswith("syn") for w in q) else \
                sum(1 for w in q if not has_word(w, toks) and _fuzzy(w, toks))
            if n_ex + n_fz:
                near.append((rank(k, t, (n_ex * 2 + n_fz) / len(q)), k, t))
        close = _uniq((k, t) for _, k, t in sorted(near))[:3]
        if not close:
            close = self.similar(q)
        return [], close, corrected

    def similar(self, q: list[str], n: int = 3) -> list[tuple[str, str]]:
        """Closest titles by character similarity, for a 'nothing found' reply."""
        words = [w for w in q if not w.startswith("syn")] or q
        scored = []
        for k, t, toks, _ in self.items:
            best = max((difflib.SequenceMatcher(None, w, tok).ratio() for w in words for tok in toks
                        if not tok.startswith("syn")), default=0.0)
            if best >= 0.6:
                scored.append((-best, k, t))
        return _uniq((k, t) for _, k, t in sorted(scored))[:n]


def is_followup(text: str) -> bool:
    """'any update?', 'check again', 'look it up', 'find it in the logs', 'is it returned?' ..."""
    t = text or ""
    if FOLLOWUP_RE.match(t):
        return True
    return bool(_PRONOUN_RE.search(t)) and not content_tokens(t, [])


def _clean_item(item) -> dict | None:
    """{'key', 'rev' (int or None), 'label'} or None. Anything else is dropped."""
    if not isinstance(item, dict) or not isinstance(item.get("key"), str) or not item["key"]:
        return None
    rev = item.get("rev")
    return {"key": item["key"][:40], "rev": rev if isinstance(rev, int) and not isinstance(rev, bool) else None,
            "label": str(item.get("label") or "")[:60]}


class TopicMemory:
    """Last lookup topic and last single item shown, per sender, in memory only; expires after ttl
    seconds; never shared. The item lets 'it' / 'that one' / 'the same' point at the last card."""

    def __init__(self, ttl_seconds: float = 1800, clock=time.time):
        self.ttl = float(ttl_seconds)
        self.clock = clock
        self._topics: dict[str, tuple[str, float, dict | None]] = {}
        self._lock = threading.Lock()

    def remember(self, sender: str, topic: str, item: dict | None = None, lang: str | None = None) -> None:
        """item: the single item just shown, or None (a list or nothing: 'it' is then not an item).
        lang: 'ar' / 'en', the language the question was asked in (a LIST reply keeps it)."""
        if sender and topic:
            with self._lock:
                self._topics[sender] = (topic, self.clock(), _clean_item(item), lang if lang in ("ar", "en") else None)

    def _entry(self, sender: str):
        with self._lock:
            v = self._topics.get(sender)
            if not v:
                return None
            if self.clock() - v[1] > self.ttl:
                self._topics.pop(sender, None)
                return None
            return v

    def recall(self, sender: str) -> str | None:
        v = self._entry(sender)
        return v[0] if v else None

    def recall_item(self, sender: str) -> dict | None:
        v = self._entry(sender)
        return v[2] if v else None

    def recall_lang(self, sender: str) -> str | None:
        v = self._entry(sender)
        return v[3] if v and len(v) > 3 else None


class FileTopicMemory(TopicMemory):
    """Last topic (and last single item) per sender key in one small JSON file; expired entries are
    dropped on every write. Entry: [topic, time, item or null, language or null]. Only the last entry per key is kept.
    Unreadable files count as empty; write errors are ignored."""

    def __init__(self, path, ttl_seconds: float = 1800, clock=time.time):
        super().__init__(ttl_seconds, clock)
        self.path = Path(path)

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: [v[0], v[1], _clean_item(v[2]) if len(v) > 2 else None,
                    v[3] if len(v) > 3 and v[3] in ("ar", "en") else None] for k, v in data.items()
                if isinstance(k, str) and isinstance(v, list) and len(v) in (2, 3, 4)
                and isinstance(v[0], str) and isinstance(v[1], (int, float)) and not isinstance(v[1], bool)}

    def _live(self, data: dict) -> dict:
        now = self.clock()
        return {k: v for k, v in data.items() if 0 <= now - v[1] <= self.ttl}

    def remember(self, sender: str, topic: str, item: dict | None = None, lang: str | None = None) -> None:
        if not (sender and topic):
            return
        with self._lock:
            data = self._live(self._load())
            data[sender] = [str(topic)[:300], self.clock(), _clean_item(item), lang if lang in ("ar", "en") else None]
            tmp = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".dc_topic_", suffix=".tmp", dir=self.path.parent)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False)
                os.replace(tmp, self.path)
                tmp = None
            except OSError:
                pass
            finally:
                if tmp:
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass

    def _entry(self, sender: str):
        if not sender:
            return None
        with self._lock:
            return self._live(self._load()).get(sender)


class MorePages:
    """The next page of the topic list last shown, per sender: {q, offset, at, lang, kind, negated, full}. With a path it lives
    in one small JSON file, because the lookup server is started anew for each message (a dict in memory would forget
    the page before the user's MORE arrives); without one (tests with an in-memory topic memory) in memory. Expired
    pages are dropped on every write; an unreadable file counts as empty; write errors are ignored."""

    FIELDS = ("q", "offset", "at", "lang", "kind", "negated", "full")

    def __init__(self, path=None, ttl_seconds: float = 1800, clock=time.time):
        self.path = Path(path) if path else None
        self.ttl = float(ttl_seconds)
        self.clock = clock
        self._mem: dict = {}
        self._lock = threading.Lock()

    @staticmethod
    def _valid(v) -> bool:
        return (isinstance(v, dict) and isinstance(v.get("q"), str) and v["q"]
                and isinstance(v.get("offset"), int) and not isinstance(v.get("offset"), bool) and v["offset"] > 0
                and isinstance(v.get("at"), (int, float)) and not isinstance(v.get("at"), bool))

    def _load(self) -> dict:
        if self.path is None:
            return dict(self._mem)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and self._valid(v)}

    def _save(self, data: dict) -> None:
        if self.path is None:
            self._mem = data
            return
        tmp = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".dc_more_", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
            tmp = None
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _live(self, data: dict) -> dict:
        now = self.clock()
        return {k: v for k, v in data.items() if 0 <= now - v["at"] <= self.ttl}

    def get(self, sender: str) -> dict | None:
        if not sender:
            return None
        with self._lock:
            return self._live(self._load()).get(sender)

    def put(self, sender: str, page: dict) -> None:
        if not sender:
            return
        page = {k: page.get(k) for k in self.FIELDS}
        page["q"] = str(page.get("q") or "")[:300]
        page["at"] = self.clock()
        page["lang"] = page["lang"] if page.get("lang") in ("ar", "en") else None
        page["negated"] = bool(page.get("negated"))
        page["kind"] = page["kind"] if isinstance(page.get("kind"), str) else None
        if page.get("full"):
            page["full"] = True                       # the page belongs to a LIST, not to a topic list
        else:
            page.pop("full", None)
        if not self._valid(page):
            return
        with self._lock:
            data = self._live(self._load())
            data[sender] = page
            self._save(data)

    def drop(self, sender: str) -> None:
        if not sender:
            return
        with self._lock:
            data = self._load()
            if sender in data:
                data.pop(sender)
                self._save(self._live(data))


# ---------------------------------------------------------------- Arabic topic words
# The Arabic word lists live in the profile (arabic_topics.json, owner-editable); zevbot/dc/arabic.py reads them.
from zevbot.dc.arabic import arabic_topic_query  # noqa: E402,F401  (re-exported: callers import it from here)
