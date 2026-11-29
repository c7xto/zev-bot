"""Scenario generator: single messages and multi-turn conversations from the MASTER LOGS refs, each with an ORACLE
computed from the data (universe.py) and the documented rules, never from the bot's own output.

Case: {"id", "family", "feature", "role", "turns": [{"text", "quote", "step"}], "expect": [oracle per turn]}
quote: None | "bot:<turn>:<i>" (the i-th send of that turn, -1 = last) | "own:<turn>" (the user's own message)
oracle: {"outcome", "ref", "rev", "kind", "files", "lang", "allow", "list_refs", "pick": (turn, n), "why"}
outcome: files | miss | unknown | no_rev | pick | pick_again | refused | silent | chat | not_file | ask_ref |
         submittals | confirm | all_revs | status_dc | file_request
"""
from __future__ import annotations

import random
import re

from bench.qa.universe import (COMMENT, COMMENTED, FRESH_CLEAN, FRESH_SIGNED, FULL, OTHER_TYPES, SUBMITTAL_TYPES,
                               Universe)

AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

KIND_EN = [
    ("cover page of {ref}", ""), ("cover sheet {ref}", ""), ("send me the transmittal of {ref}", ""),
    ("submittal form {ref}", ""), ("{ref} cover page", ""), ("send cover page of {ref}", ""),
    ("commented copy of {ref}", COMMENTED), ("commented cover sheet of {ref}", COMMENTED),
    ("returned copy of {ref}", COMMENTED), ("send the marked up copy of {ref}", COMMENTED),
    ("cover page of {ref} with comments", COMMENTED),
    ("comment sheet of {ref}", COMMENT), ("{ref} comment sheet", COMMENT), ("send CRS of {ref}", COMMENT),
    ("comments sheet {ref}", COMMENT),
    ("full copy with comments of {ref}", FULL), ("full copy with comment sheet of {ref}", FULL),
    ("full submittal of {ref}", FULL), ("send the full package of {ref}", FULL), ("whole submittal {ref}", FULL),
    ("{ref} full copy with comment sheet", FULL),
    ("fresh cover page of {ref}", "fresh"), ("fresh cover of {ref}", "fresh"), ("original cover page {ref}", "fresh"),
    ("clean cover page of {ref}", FRESH_CLEAN), ("unsigned cover sheet of {ref}", FRESH_CLEAN),
    ("signed cover page of {ref}", FRESH_SIGNED), ("cover page of {ref} as submitted", FRESH_SIGNED),
]
KIND_AR = [
    ("صفحة الغلاف {ref}", ""), ("ارسل صفحة الغلاف {ref}", ""), ("ابي الترانسميتال {ref}", ""), ("كفر بيج {ref}", ""),
    ("صفحة الغلاف مع الملاحظات {ref}", COMMENTED), ("النسخة المعلقة {ref}", COMMENTED),
    ("ارسل النسخة المعلقة {ref}", COMMENTED),
    ("ورقة الملاحظات {ref}", COMMENT), ("ارسل ورقة الملاحظات {ref}", COMMENT),
    ("التقديم الكامل {ref}", FULL), ("التقديم الكامل مع ورقة الملاحظات {ref}", FULL),
    ("صفحة الغلاف الجديدة {ref}", "fresh"), ("صفحة الغلاف النظيفة {ref}", FRESH_CLEAN),
    ("صفحة الغلاف الموقعة {ref}", FRESH_SIGNED),
]
ARABIZI = [("abi cover page {ref}", ""), ("3tni el cover page {ref}", ""), ("arsil el transmittal {ref}", ""),
           ("abgha el commented copy {ref}", COMMENTED), ("law sama7t cover page {ref}", ""),
           ("ab3athli comment sheet {ref}", COMMENT), ("abi el full submittal {ref}", FULL)]
EXTRA_WORDS = [("pls send cover page of {ref} asap", ""), ("can you send me the commented copy of {ref} today", COMMENTED),
               ("need the transmittal for {ref} urgently", ""), ("hi, cover page of {ref} please, thanks", ""),
               ("send cover page {ref} to me", ""), ("cover page {ref} pls", ""),
               ("good morning, send the comment sheet of {ref}", COMMENT),
               ("kindly share the full submittal of {ref}", FULL), ("i need the fresh cover page for {ref}", "fresh"),
               ("send me commented copy {ref} for the meeting", COMMENTED)]
# the bot's own example lines (TX.TEXT n_ask_ex): what it tells the user to type must work
BOT_EXAMPLES = [("commented copy of {ref}", COMMENTED, "en"), ("full copy with comment sheet of {ref}", FULL, "en"),
                ("النسخة المعلقة {ref}", COMMENTED, "ar"), ("التقديم الكامل مع ورقة الملاحظات {ref}", FULL, "ar")]
TOPIC_EN = [("fresh cover page of {t}", "fresh"), ("cover page of {t} submittal", ""), ("commented copy of {t}", COMMENTED),
            ("send the transmittal for the {t}", ""), ("full submittal of {t}", FULL)]
TOPIC_AR = [("صفحة الغلاف {t}", ""), ("صفحة الغلاف مع الملاحظات {t}", COMMENTED)]
CHITCHAT = [
    "is the cover page of {ref} signed?", "what's the status of the transmittal for {ref}?",
    "I sent the commented copy of {ref} to the consultant", "did KESTREL return {ref}?",
    "why was {ref} rejected?", "who prepared the cover page of {ref}", "the full submittal will be ready tomorrow",
    "cover the area with quillcell before the rain", "send me a minute", "fresh air in the basement please",
    "thanks for the cover page", "full set of keys is with the guard", "clean the site office", "signed",
    "commented", "transmittal", "cover page", "ok", "yes", "1", "send", "the comment sheet is wrong",
    "comments on {ref} are not clear", "prepare a cover page for {ref}", "add the cover page to {ref}",
    "resend the transmittal of {ref} to KESTREL", "when was {ref} submitted?", "hi", "good morning",
    "هل صفحة الغلاف {ref} موقعة؟", "متى رجع {ref}؟", "شكرا على صفحة الغلاف", "جهز صفحة الغلاف {ref}",
    "الملاحظات على {ref} غير واضحة", "صباح الخير", "تمام", "نعم",
]
STATUS_EN = ["status of {ref}", "what is the status of {ref}", "{ref} status?", "is {ref} approved?",
             "when did {ref} come back?"]
STATUS_AR = ["حالة {ref}", "شو وضع {ref}", "هل {ref} معتمد؟"]
LISTS = [("what's pending with the consultant", "en"), ("what's pending with the consultant over 14 days", "en"),
         ("overdue submittals", "en"), ("what came back today", "en"), ("what came back this week", "en"),
         ("what was rejected this week", "en"), ("what was approved last week", "en"),
         ("what came back yesterday", "en"), 
         ("المعلقة عند الاستشاري", "ar"), ("شو اللي رجع اليوم", "ar"), ("ايش اللي انرفض هذا الاسبوع", "ar"),
         ("pending with kestrel", "en"), ("what is still with the consultant", "en")]
STOP = set("""of the and for with to in on at by from a an as is are be submittal submission material materials method
statement shop drawing drawings supply installation details detail technical prequalification pre qualification
request information approval proposed works work system park landscape area areas type new phase package rev for""".split())


def lang_of(text: str) -> str:
    return "ar" if re.search(r"[؀-ۿ]", text) else "en"


class Gen:
    def __init__(self, u: Universe, seed: int = 7):
        self.u, self.rng = u, random.Random(seed)
        self.cases: list[dict] = []
        self.n = 0

    # ---------- helpers ----------
    def add(self, family: str, feature: str, role: str, turns: list, expect: list) -> None:
        self.n += 1
        turns = [t if isinstance(t, dict) else {"text": t} for t in turns]
        self.cases.append({"id": f"{family}-{self.n:05d}", "family": family, "feature": feature, "role": role,
                           "turns": turns, "expect": expect})

    def sample_refs(self, k: int, types=SUBMITTAL_TYPES) -> list[str]:
        """Stratified by (type, discipline): every stratum first, then at random."""
        keys = self.u.keys(types)
        strata: dict = {}
        for key in keys:
            t, d, _n = key.split("-")
            strata.setdefault((t, d), []).append(key)
        out = [self.rng.choice(v) for _k, v in sorted(strata.items())]
        rest = [x for x in keys if x not in out]
        self.rng.shuffle(rest)
        out = out[:k] if len(out) >= k else out + rest[: k - len(out)]
        self.rng.shuffle(out)
        return out

    def spell(self, key: str, how: str) -> tuple[str, str | None, int | None]:
        """(the spelling, the key it must resolve to or None, a revision it carries)."""
        t, d, n = key.split("-")
        num = int(n)
        full = self.u.latest(key).ref if self.u.latest(key) else key
        if how == "full":
            return full, key, None
        if how == "short":
            return key, key, None
        if how == "lower":
            return key.lower(), key, None
        if how == "mixed":
            return f"{t.capitalize()}-{d.lower()}-{n}", key, None
        if how == "spaced":
            return f"{t} {d} {n}", key, None
        if how == "nozeros":
            return f"{t}-{d}-{num}", key, None
        if how == "spaced_nozeros":
            return f"{t} {d} {num}", key, None
        if how == "underscore":
            return f"{t}_{d}_{n}", key, None
        if how == "ar_digits":
            return f"{t}-{d}-{n.translate(AR_DIGITS)}", key, None
        if how == "alias" and t in ("MAT", "PRQ"):
            return f"{'MT' if t == 'MAT' else 'PQ'}-{d}-{n}", key, None
        if how == "typo_disc" and len(d) >= 3:
            bad = d[0] + d[2] + d[1] + d[3:]
            other = f"{t}-{bad}-{n}"
            return other, (other if other in self.u.revs else None), None
        if how == "typo_type":
            return f"{t[1]}{t[0]}{t[2:]}-{d}-{n}", None, None
        if how == "rev_suffix":
            revs = sorted(self.u.revs[key])
            r = revs[0]
            return f"{key}-{r:02d}", key, r
        return key, key, None

    def cover_oracle(self, key: str | None, rev: int | None, kind: str, lang: str, role: str = "owner",
                     allow=(), why: str = "") -> dict:
        if role in ("approver", "unknown", "viewer"):
            return {"outcome": "silent", "lang": lang, "allow": ["refused"], "why": f"{role} gets nothing"}
        if role not in ("owner", "admin"):
            return {"outcome": "refused", "lang": lang, "why": "owner/admin only"}
        if key is None or key not in self.u.revs:
            return {"outcome": "unknown", "ref": key, "lang": lang, "allow": list(allow), "why": why or "not logged"}
        revs = self.u.revs[key]
        want_rev = rev if rev is not None else max(revs)
        if want_rev not in revs:
            return {"outcome": "no_rev", "ref": key, "rev": want_rev, "lang": lang, "allow": list(allow)}
        want, files = self.u.expected_send(key, want_rev, kind)
        o = {"ref": key, "rev": want_rev, "kind": want, "lang": lang, "allow": list(allow), "why": why}
        o.update({"outcome": "files", "files": files} if files else {"outcome": "miss", "files": []})
        return o

    # ---------- single messages ----------
    def singles(self, scale: float = 1.0) -> None:
        u, rng = self.u, self.rng
        n = lambda x: max(1, int(x * scale))       # noqa: E731
        spellings = ["full", "short", "lower", "mixed", "spaced", "nozeros", "spaced_nozeros", "underscore",
                     "ar_digits", "alias", "rev_suffix"]
        # F1: every spelling, plain / kind wordings, every type and discipline
        for key in self.sample_refs(n(150)):
            for how in rng.sample(spellings, 4):
                text_ref, want, rev = self.spell(key, how)
                tmpl, kind = rng.choice(KIND_EN)
                text = tmpl.format(ref=text_ref)
                self.add("spell", "cover_sheets", "owner", [text],
                         [self.cover_oracle(want, rev, kind, lang_of(text) if how != "ar_digits" else "en",
                                            why=f"spelling={how}")])
        # F1b: typos must never send another submittal's file
        for key in self.sample_refs(n(40)):
            for how in ("typo_disc", "typo_type"):
                text_ref, want, rev = self.spell(key, how)
                text = f"cover page of {text_ref}"
                o = self.cover_oracle(want, rev, "", "en", why=f"spelling={how}")
                if want is None:
                    o = {"outcome": "unknown", "lang": "en", "allow": ["chat", "pick", "ask_ref", "not_file"],
                         "why": f"{how}: no logged submittal; never a file of another one", "forbid_ref": key}
                self.add("typo", "cover_sheets", "owner", [text], [o])
        # F2: every kind wording
        for key in self.sample_refs(n(55)):
            for tmpl, kind in rng.sample(KIND_EN, 10):
                text = tmpl.format(ref=key)
                self.add("kind_en", "cover_sheets", "owner", [text], [self.cover_oracle(key, None, kind, "en")])
        # F3: Arabic wordings
        for key in self.sample_refs(n(30)):
            for tmpl, kind in rng.sample(KIND_AR, 7):
                text = tmpl.format(ref=key)
                self.add("kind_ar", "arabic", "owner", [text], [self.cover_oracle(key, None, kind, "ar")])
        # F3b: the bot's own example wording
        for key in self.sample_refs(n(10)):
            for tmpl, kind, lang in BOT_EXAMPLES:
                text = tmpl.format(ref=key)
                self.add("bot_example", "cover_sheets", "owner", [text], [self.cover_oracle(key, None, kind, lang,
                                                                                             why="the bot's own example")])
        # F4: revisions: an earlier logged one, one that is not logged, 'R1', 'revision no. 1', all revisions
        for key in self.sample_refs(n(45)):
            revs = sorted(u.revs[key])
            r_old = revs[0]
            r_bad = max(revs) + 3
            for text, rev, kind, out in (
                    (f"cover page of {key} rev {r_old}", r_old, "", None),
                    (f"commented copy of {key} rev {r_old}", r_old, COMMENTED, None),
                    (f"cover page of {key} R{r_old}", r_old, "", None),
                    (f"fresh cover page of {key} revision no. {r_old}", r_old, "fresh", None),
                    (f"cover page of {key} rev {r_bad}", r_bad, "", None),
                    (f"cover pages of all revisions of {key}", None, "", "all_revs")):
                o = self.cover_oracle(key, rev, kind, "en") if out is None else \
                    {"outcome": out, "ref": key, "lang": "en"}
                self.add("rev", "cover_sheets", "owner", [text], [o])
        # F5: topics from real titles
        for key in self.sample_refs(n(70)):
            words = self.topic_words(key)
            if not words:
                continue
            tmpl, kind = rng.choice(TOPIC_EN)
            text = tmpl.format(t=words)
            self.add("topic", "topic_pick", "owner", [text], [self.topic_oracle(key, words, kind, "en")])
        for key in self.sample_refs(n(15)):
            words = self.topic_words(key)
            if words:
                tmpl, kind = rng.choice(TOPIC_AR)
                text = tmpl.format(t=words)
                self.add("topic_ar", "arabic", "owner", [text], [self.topic_oracle(key, words, kind, "ar")])
        # F6: short refs without a discipline ('PRQ 9'): one candidate = served, several = a numbered pick
        amb = [(t, num) for (t, num), ks in u.disc_of.items() if t in SUBMITTAL_TYPES and len(ks) > 1]
        uni = [(t, num) for (t, num), ks in u.disc_of.items() if t in SUBMITTAL_TYPES and len(ks) == 1]
        rng.shuffle(amb)
        rng.shuffle(uni)
        for t, num in amb[: n(40)]:
            ks = sorted(u.disc_of[(t, num)])
            text = rng.choice([f"cover page of {t} {num}", f"comment sheet {t} {num:03d}", f"{t} {num} full copy with comment sheet"])
            self.add("short_amb", "short_refs", "owner", [text],
                     [{"outcome": "pick", "list_refs": ks, "lang": "en", "why": "several disciplines"}])
        for t, num in uni[: n(40)]:
            key = u.disc_of[(t, num)][0]
            tmpl, kind = rng.choice([("cover page of {s}", ""), ("comment sheet {s}", COMMENT),
                                     ("{s} full copy with comment sheet", FULL), ("commented copy of {s}", COMMENTED)])
            text = tmpl.format(s=f"{t} {num}")
            self.add("short_one", "short_refs", "owner", [text], [self.cover_oracle(key, None, kind, "en")])
        # F7: nonexistent refs (right shape, not logged)
        for key in self.sample_refs(n(40)):
            t, d, _n = key.split("-")
            nums = {int(k.split("-")[2]) for k in u.revs if k.startswith(f"{t}-{d}-")}
            fake = max(nums) + rng.randint(40, 400)
            text = rng.choice(["cover page of {r}", "commented copy of {r}", "comment sheet of {r}"]).format(
                r=f"{t}-{d}-{fake:04d}")
            self.add("nonexistent", "not_found", "owner", [text],
                     [{"outcome": "unknown", "lang": "en", "ref": f"{t}-{d}-{fake:04d}"}])
        # F8: cover sheet words with a non-submittal type (WIR / MIR / NCR ...): no cover sheet exists
        for key in self.sample_refs(n(30), OTHER_TYPES):
            text = rng.choice(["cover page of {r}", "commented copy of {r}", "full submittal of {r}"]).format(r=key)
            self.add("other_type", "not_found", "owner", [text],
                     [{"outcome": "not_file", "lang": "en", "allow": ["unknown", "refused", "other"],
                       "why": "not a submittal type: no cover sheet; must say so, not chat", "strict_no_chat": True}])
        # F9: chit-chat that looks like a request
        for key in self.sample_refs(n(4)):
            for tmpl in CHITCHAT:
                text = tmpl.format(ref=key)
                self.add("chitchat", "chitchat", "owner", [text],
                         [{"outcome": "not_file", "lang": lang_of(text), "allow": ["chat", "silent", "status_dc"]}])
        # F10: status questions (the model + dc_lookup by design; the DC service's answer is checked against the log)
        for key in self.sample_refs(n(60)):
            for tmpl in rng.sample(STATUS_EN, 2) + rng.sample(STATUS_AR, 1):
                text = tmpl.format(ref=rng.choice([key, key.lower(), key.replace("-", " ")]))
                self.add("status", "status", "owner", [text],
                         [{"outcome": "status_dc", "ref": key, "rev": max(u.revs[key]), "lang": lang_of(text)}])
        # F11: list questions
        for text, lang in LISTS:
            for role in ("owner", "admin", "dc"):
                self.add("lists", "counts_lists", role, [text], [{"outcome": "submittals", "lang": lang}])
            self.add("lists", "permissions", "site", [text], [{"outcome": "not_file", "lang": lang,
                                                               "allow": ["chat"], "forbid_route": "submittals"}])
        # F12: roles
        for key in self.sample_refs(n(25)):
            tmpl, kind = rng.choice(KIND_EN[:12])
            text = tmpl.format(ref=key)
            for role in ("admin", "dc", "site", "approver", "viewer", "unknown"):
                self.add("role", "permissions", role, [text], [self.cover_oracle(key, None, kind, "en", role=role)])
        for key in self.sample_refs(n(8)):
            words = self.topic_words(key)
            if words:
                for role in ("dc", "site"):
                    self.add("role_topic", "permissions", role, [f"fresh cover page of {words}"],
                             [{"outcome": "refused", "lang": "en"}])
        # F13: Arabizi, F14: extra words
        for key in self.sample_refs(n(20)):
            for tmpl, kind in rng.sample(ARABIZI, 2):
                text = tmpl.format(ref=key)
                self.add("arabizi", "arabic", "owner", [text], [self.cover_oracle(key, None, kind, "en")])
        for key in self.sample_refs(n(30)):
            for tmpl, kind in rng.sample(EXTRA_WORDS, 2):
                text = tmpl.format(ref=key)
                self.add("extra_words", "cover_sheets", "owner", [text], [self.cover_oracle(key, None, kind, "en")])

    def topic_words(self, key: str) -> str | None:
        rec = self.u.latest(key)
        words = [w for w in re.findall(r"[A-Za-z]{5,}", rec.title if rec else "") if w.lower() not in STOP]
        if not words:
            return None
        w = self.rng.choice(words)
        return w.lower()

    def topic_oracle(self, key: str, word: str, kind: str, lang: str) -> dict:
        """The independent match. strict = a whole word (plural folded) of any revision's title; loose = its first four
        letters at a word start (the bot folds synonyms and typos: precision is judged against the loose set)."""
        strict_rx = re.compile(r"\b" + re.escape(word.rstrip("s")) + r"(?:s|es)?\b", re.I)
        loose_rx = re.compile(r"\b" + re.escape(word[:4]), re.I)
        sub = {k: revs for k, revs in self.u.revs.items() if k.split("-")[0] in SUBMITTAL_TYPES}
        hits = sorted(k for k, revs in sub.items() if any(strict_rx.search(r.title) for r in revs.values()))
        loose = sorted(k for k, revs in sub.items() if any(loose_rx.search(r.title) for r in revs.values()))
        return {"outcome": "pick", "lang": lang, "kind": kind, "must_include": key if len(hits) <= 4 else None,
                "loose_refs": loose, "n_hits": len(hits), "list_refs": hits}

    # ---------- conversations ----------
    def convos(self, scale: float = 1.0) -> None:
        u, rng = self.u, self.rng
        n = lambda x: max(1, int(x * scale))       # noqa: E731
        topics = []
        for key in self.sample_refs(400):
            w = self.topic_words(key)
            if w:
                o = self.topic_oracle(key, w, "fresh", "en")
                if 2 <= o["n_hits"] <= 4:
                    topics.append((key, w, o))
        rng.shuffle(topics)
        ti = iter(topics * 5)
        # C1 pick -> number -> the same number again
        for _ in range(n(30)):
            key, w, o = next(ti)
            tmpl, kind = rng.choice(TOPIC_EN[:3])
            self.add("c_pick_repeat", "numbered_picks", "owner",
                     [tmpl.format(t=w), "1", "1"],
                     [dict(self.topic_oracle(key, w, kind, "en")),
                      {"outcome": "pick_served", "pick": (0, 1), "kind": kind, "lang": "en"},
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "pick_again", "silent", "not_found", "files"],
                       "why": "a served pick is used up", "no_resend": True}])
        # C2 a number beyond the list
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_pick_beyond", "numbered_picks", "owner", [f"cover page of {w} submittal", "9"],
                     [dict(o, kind=""), {"outcome": "pick_again", "lang": "en"}])
        # C3 other text ends the bare-number window
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_pick_ended", "numbered_picks", "owner",
                     [f"fresh cover page of {w}", "thanks, one moment", "2"],
                     [o, {"outcome": "not_file", "lang": "en", "allow": ["chat"]},
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"], "why": "window ended"}])
        # C4 31 minutes later
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_pick_stale", "numbered_picks", "owner",
                     [f"fresh cover page of {w}", {"text": "1", "step": 31 * 60}],
                     [o, {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"], "why": "30 min passed"}])
        # C5 the newest list owns the number (topic list, then a short-ref list)
        amb = [(t, num) for (t, num), ks in u.disc_of.items() if t in SUBMITTAL_TYPES and len(ks) > 1]
        for i in range(n(15)):
            key, w, o = next(ti)
            t, num = amb[i % len(amb)]
            ks = sorted(u.disc_of[(t, num)])
            self.add("c_newest_list", "numbered_picks", "owner",
                     [f"fresh cover page of {w}", f"cover page of {t} {num}", "1"],
                     [o, {"outcome": "pick", "list_refs": ks, "lang": "en"},
                      {"outcome": "pick_served", "pick": (1, 1), "kind": "", "lang": "en"}])
        # C6 the not-found card's options, then a number
        miss = []
        for key in self.sample_refs(500):
            rev = max(u.revs[key])
            want, files = u.expected_send(key, rev, "")
            other = [r for r in u.cache.get(key, {}) if r in u.revs[key]]
            if not files and other:
                miss.append(key)
        for key in miss[: n(20)]:
            self.add("c_option_pick", "not_found_options", "owner", [f"cover page of {key}", "1"],
                     [self.cover_oracle(key, None, "", "en"),
                      {"outcome": "option_served", "pick": (0, 1), "ref": key, "lang": "en"}])
        # C7 swipe-reply to a caption: 'send the commented one', 'what about rev N'
        served_multi = [k for k in sorted(u.keys()) if u.expected_send(k, max(u.revs[k]), "fresh")[1]
                        and len(u.revs[k]) > 1]
        served_all = [k for k in sorted(u.keys()) if u.expected_send(k, max(u.revs[k]), "fresh")[1]]
        rng.shuffle(served_multi)
        rng.shuffle(served_all)

        class _Cyc:                                    # a stable slice, cycled when the cache has fewer refs
            def __init__(self, lst):
                self.lst = lst

            def __getitem__(self, sl):
                if not self.lst:
                    return []
                a_, b_ = sl.start or 0, sl.stop
                return [self.lst[i % len(self.lst)] for i in range(a_, b_)]
        served = _Cyc(served_multi)
        served_one = _Cyc(served_all)
        for key in served[: n(20)]:
            revs = sorted(u.revs[key])
            self.add("c_quote_caption", "swipe_reply", "owner",
                     [f"fresh cover page of {key}", {"text": "send the commented one", "quote": "bot:0:0"},
                      {"text": f"what about rev {revs[0]}", "quote": "bot:0:0"}],
                     [self.cover_oracle(key, None, "fresh", "en"),
                      self.cover_oracle(key, max(revs), COMMENTED, "en"),
                      self.cover_oracle(key, revs[0], "fresh", "en", why="kind of the quoted caption kept? (fresh)",
                                        allow=["files", "miss"])])
        # C8 a swipe-reply to an OLD list after a newer one answers the quoted list
        for _ in range(n(15)):
            (k1, w1, o1), (k2, w2, o2) = next(ti), next(ti)
            self.add("c_quote_old_list", "swipe_reply", "owner",
                     [f"fresh cover page of {w1}", f"fresh cover page of {w2}", {"text": "2", "quote": "bot:0:-1"}],
                     [o1, o2, {"outcome": "pick_served", "pick": (0, 2), "kind": "fresh", "lang": "en"}])
        # C9 a yes with no proposal
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_yes_none", "yes_proposals", "owner", ["hello", "yes"],
                     [{"outcome": "not_file", "lang": "en", "allow": ["chat"]},
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"], "why": "nothing to confirm"}])
        # C10 a request without a reference after a card about one ref -> 'Send this?' -> yes
        for key in served_one[n(20): n(20) + n(15)]:
            rev = max(u.revs[key])
            self.add("c_yes_proposal", "yes_proposals", "owner",
                     [f"fresh cover page of {key}", "full copy with comment sheet", "yes"],
                     [self.cover_oracle(key, None, "fresh", "en"),
                      {"outcome": "confirm", "ref": key, "lang": "en"},
                      self.cover_oracle(key, None, FULL, "en", why="the confirmed proposal")])
        # C10b a yes after a proposal, then a second yes (used once)
        for key in served_one[n(35): n(35) + n(8)]:
            self.add("c_yes_twice", "yes_proposals", "owner",
                     [f"fresh cover page of {key}", "comment sheet please", "yes", "yes"],
                     [self.cover_oracle(key, None, "fresh", "en"), {"outcome": "confirm", "ref": key, "lang": "en"},
                      self.cover_oracle(key, None, COMMENT, "en"),
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"], "no_resend": True}])
        # C11 quoting a card older than 24 h
        for key in served_one[n(43): n(43) + n(10)]:
            self.add("c_quote_old", "swipe_reply", "owner",
                     [f"fresh cover page of {key}", {"text": "send the commented one", "quote": "bot:0:0",
                                                     "step": 25 * 3600}],
                     [self.cover_oracle(key, None, "fresh", "en"),
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "ask_ref", "silent"],
                       "why": "the quote is over 24 h old"}])
        # C12 a list question, then LIST / more
        for text, lang in LISTS[:8]:
            self.add("c_list_more", "counts_lists", "owner", [text, "LIST"],
                     [{"outcome": "submittals", "lang": lang}, {"outcome": "submittals", "lang": "en"}])
        # C13 another sender's number (stale-state leak check: a fresh sender inherits nothing)
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_other_sender", "numbered_picks", "owner",
                     [f"fresh cover page of {w}", {"text": "1", "sender": "other"}],
                     [o, {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"],
                          "why": "another sender's list"}])
        # C14 Arabic topic then an Arabic digit
        for _ in range(n(10)):
            key, w, o = next(ti)
            self.add("c_arabic_pick", "arabic", "owner", [f"صفحة الغلاف {w}", "٢"],
                     [dict(o, lang="ar", kind=""), {"outcome": "pick_served", "pick": (0, 2), "kind": "", "lang": "ar"}])
        # C15 the status card, then a swipe-reply 'send the cover page' (a card about one ref)
        for key in served_one[n(53): n(53) + n(10)]:
            self.add("c_quote_status", "swipe_reply", "owner",
                     [f"comment sheet of {key}", {"text": "full copy with comment sheet", "quote": "bot:0:-1"}],
                     [self.cover_oracle(key, None, COMMENT, "en"),
                      self.cover_oracle(key, None, FULL, "en", why="the quoted card's ref")])
        # C16 a number after a DIFFERENT list was answered by plain text (F9 file list then a topic list)
        for _ in range(n(8)):
            key, w, o = next(ti)
            self.add("c_number_then_text", "numbered_picks", "owner",
                     [f"fresh cover page of {w}", "what's pending with the consultant", "1"],
                     [o, {"outcome": "submittals", "lang": "en"},
                      {"outcome": "not_file", "lang": "en", "allow": ["chat", "silent"],
                       "why": "other text ended the list"}])


def build(u: Universe, scale: float = 1.0, seed: int = 7) -> list[dict]:
    g = Gen(u, seed)
    g.singles(scale)
    g.convos(scale)
    return g.cases
