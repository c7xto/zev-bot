"""Direct checks of the DC pieces the pilot hands to the model (topic lists, MORE paging, LIST) and of the correction
learner, which the chat stub cannot exercise. Same record shape as run.py so the report treats them alike."""
from __future__ import annotations

import random
import re
import time

from bench.qa import detect as DT
from bench.qa.generate import STOP
from bench.qa.universe import SUBMITTAL_TYPES

STEM = lambda w: re.compile(r"\b" + re.escape(w[:4]), re.I)     # noqa: E731


def _rec(cid, family, feature, text, fnd, texts, sty=(), elapsed=0.0, role="admin"):
    return {"id": cid, "family": family, "feature": feature, "role": role, "multi": False,
            "pass": not fnd, "findings": [{**f, "turn": 0} for f in fnd],
            "turns": [{"text": text, "outcome": "", "texts": list(texts), "files": [], "captions": [],
                       "style": list(sty), "findings": [f["code"] for f in fnd], "elapsed": round(elapsed, 3)}]}


def _style(texts, fam):
    out = []
    for x in texts:
        for r, d in DT.style_findings(x, fam):
            out.append({"rule": r, "detail": d, "family": fam, "kind": "text", "example": DT.mask(x[:300])})
    return out


def topic_words(U, n: int, seed: int = 11, min_hits: int = 1):
    rng = random.Random(seed)
    cnt: dict[str, set] = {}
    for key, revs in U.revs.items():
        if key.split("-")[0] not in SUBMITTAL_TYPES + ("WIR",):
            continue
        for r in revs.values():
            for w in sorted(set(re.findall(r"[A-Za-z]{5,}", r.title))):     # sorted: a set iterates in hash-seed order
                if w.lower() not in STOP:
                    cnt.setdefault(w.lower(), set()).add(key)
    words = [w for w, ks in cnt.items() if len(ks) >= min_hits]
    rng.shuffle(words)
    return [(w, cnt[w]) for w in words[:n]]


def dc_topic_and_more(env, U, n_topic: int = 60, n_more: int = 25) -> list[dict]:
    from zevbot.dc.service import DCService
    svc = DCService(env.pilot.cfg, clock=time.time, state_dir=env.pilot.state.path.parent)
    out = []
    for i, (w, hits) in enumerate(topic_words(U, n_topic, min_hits=1)):
        t0 = time.perf_counter()
        sender = f"qa-topic-{i}"
        try:
            res = svc.lookup(w, "admin", sender)
        except Exception as e:                                   # noqa: BLE001
            out.append(_rec(f"dctopic-{i:03d}", "dc_topic", "dc_topic", w,
                            [{"code": "exception", "sev": DT.CRITICAL, "detail": f"{type(e).__name__}: {e}"[:160]}], []))
            continue
        el = time.perf_counter() - t0
        disp = str(res.get("display") or "")
        fnd = []
        rx = STEM(w)
        shown = [m for m in (res.get("matches") or [])]
        if res.get("status") in ("not_found", "ambiguous") and hits:
            fnd.append({"code": "topic_missing", "sev": DT.HIGH,
                        "detail": f"{len(hits)} logged titles hold the word; dc_lookup said {res.get('status')}"})
        for m in shown:
            k = DT.key_of_full(str(m.get("ref") or ""))
            if k and k not in hits and not rx.search(str(m.get("title") or "")):
                fnd.append({"code": "topic_wrong_item", "sev": DT.HIGH, "detail": f"{k} listed, no title match"})
        if res.get("count") is not None and 0 < res.get("count") < len(hits) * 0.6 and len(hits) >= 4:
            fnd.append({"code": "topic_count_low", "sev": DT.MEDIUM,
                        "detail": f"count {res.get('count')} vs {len(hits)} titles holding the word"})
        fnd += DT.fact_pieces([(disp, None)], U) if disp else []
        if len(disp) > DT.MAX_CHARS:
            fnd.append({"code": "over_1000", "sev": DT.HIGH, "detail": f"{len(disp)} chars"})
        if el > DT.SLOW_S:
            fnd.append({"code": "slow", "sev": DT.MEDIUM, "detail": f"{el:.1f}s"})
        out.append(_rec(f"dctopic-{i:03d}", "dc_topic", "dc_topic", w, fnd, [disp], _style([disp], "dc_topic"), el))
    # MORE paging: words with several hits; the refs are read from the printed blocks (the matches field is not the page)
    shown_rx = re.compile(r"^\*([A-Z]{2,4}-[A-Z]{2,4}-\d{3,4})\*$", re.M)
    big = [(w, h) for w, h in topic_words(U, 4000, seed=5, min_hits=7)][:n_more]
    for i, (w, hits) in enumerate(big):
        sender = f"qa-more-{i}"
        seen, pages, fnd = [], [], []
        try:
            res = svc.lookup(w, "admin", sender)
            pages.append(str(res.get("display") or ""))
            seen += shown_rx.findall(pages[-1])
            m = re.search(r"of (?:the )?(\d+)(?: listed)?\. Reply MORE", pages[0])
            listed = int(m.group(1)) if m else None
            for _ in range(8):
                if "Reply MORE" not in pages[-1]:
                    break
                r2 = svc.lookup("MORE", "admin", sender)
                pages.append(str(r2.get("display") or ""))
                new = shown_rx.findall(pages[-1])
                if not new:
                    fnd.append({"code": "more_empty", "sev": DT.HIGH, "detail": "MORE offered, next page had no items"})
                    break
                seen += new
            dup = [k for k in set(seen) if seen.count(k) > 1]
            if dup:
                fnd.append({"code": "more_repeats_items", "sev": DT.HIGH, "detail": f"{len(dup)} item(s) shown twice"})
            if listed is not None and len(set(seen)) != listed:
                fnd.append({"code": "more_incomplete", "sev": DT.MEDIUM,
                            "detail": f"first page promised {listed} listed items, paging showed {len(set(seen))}"})
            for p in pages:
                if len(p) > DT.MAX_CHARS:
                    fnd.append({"code": "over_1000", "sev": DT.HIGH, "detail": f"{len(p)} chars"})
        except Exception as e:                                   # noqa: BLE001
            fnd.append({"code": "exception", "sev": DT.CRITICAL, "detail": f"{type(e).__name__}: {e}"[:160]})
        out.append(_rec(f"dcmore-{i:03d}", "dc_more", "dc_more", w + " / MORE", fnd, pages, _style(pages, "dc_more")))
    return out


def dc_lists(env, U) -> list[dict]:
    """The LIST follow-up and broad questions: the reply is one message; the owner's style rules apply."""
    from zevbot.dc.service import DCService
    svc = DCService(env.pilot.cfg, clock=time.time, state_dir=env.pilot.state.path.parent)
    out = []
    qs = ["shop drawings under review", "material submittals under review", "method statements under review",
          "which submittals are still under review", "open NCRs", "what is pending", "rejected submittals",
          "approved material submittals", "landscape submittals under review", "civil submittals pending"]
    for i, q in enumerate(qs):
        sender = f"qa-list-{i}"
        fnd, pages = [], []
        try:
            res = svc.lookup(q, "admin", sender)
            pages.append(str(res.get("display") or ""))
            if "LIST" in pages[0]:
                r2 = svc.lookup("LIST", "admin", sender)
                pages.append(str(r2.get("display") or ""))
        except Exception as e:                                   # noqa: BLE001
            fnd.append({"code": "exception", "sev": DT.CRITICAL, "detail": f"{type(e).__name__}: {e}"[:160]})
        for p in pages:
            if len(p) > DT.MAX_CHARS:
                fnd.append({"code": "over_1000", "sev": DT.HIGH, "detail": f"{len(p)} chars"})
        out.append(_rec(f"dclist-{i:03d}", "dc_list", "counts_lists", q, fnd, pages, _style(pages, "dc_list")))
    return out


CORRECTION_CASES = [
    ("wrong", True), ("wrong, it was code C", True), ("incorrect", True), ("غلط", True), ("خطأ", True),
    ("wrong, rev 2", True), ("❌", True),
    ("nothing wrong", False), ("what went wrong?", False), ("gate pass has the wrong plate", False),
    ("wrong chat", False), ("wrong, remind me tomorrow", False), ("not right now", False),
    ("wrong date on the delivery note", False), ("thanks", False), ("ok", False), ("it is wrong?", False),
]


def corrections() -> list[dict]:
    from zevbot.dc import corrections as C
    out = []
    for i, (text, want) in enumerate(CORRECTION_CASES):
        got = C.is_correction(text, "MAT-LAN-0042")
        fnd = [] if got == want else [{"code": "correction_misread", "sev": DT.MEDIUM,
                                       "detail": f"{text!r}: expected taken={want}, got {got}"}]
        out.append(_rec(f"learn-{i:03d}", "learn", "learning", text, fnd, [], role="owner"))
    return out


def races(data_dir, U, n: int = 6) -> list[dict]:
    """Two requests for the same reference while the first lookup is still running (a slow share / Gmail: the fake
    fetcher sleeps). Each request must end with its own answer (a file or a 'not found' card of its kind)."""
    from bench.qa.env import QAEnv
    from bench.qa.universe import FULL, FULL_RETURNED
    cand = []
    for key, revs in sorted(U.cache.items()):
        if key not in U.revs:
            continue
        rev = max(U.revs[key])
        have = revs.get(rev, {})
        if not any(k in have for k in (FULL, FULL_RETURNED)) and not any(k.startswith("comment") for k in have):
            cand.append((key, rev))
    out = []
    env = QAEnv(data_dir, senders_per_role=n + 2, gmail_fetch=True, fetch_delay_s=1.2, od_patience_s=60.0)
    try:
        for i, (key, rev) in enumerate(cand[:n]):
            env.reset_cache()
            s = env.new_sender("owner")
            t1 = env.say(s, "owner", f"full submittal of {key}", wait_od=0)
            t2 = env.say(s, "owner", f"comment sheet of {key}", wait_od=0)
            env.pilot.wait_on_demand(20)
            late = env.pilot.outbox.dry.records
            final = [DT.family(x) for t in (t1, t2) for x in t.texts]
            # whatever the workers sent after the say() calls returned is in the dry-run records, not in the turns
            env._collect(t2, s)
            allt = t1.texts + t2.texts
            results = [x for x in allt if DT.family(x) in ("not_found", "not_yet", "link", "unknown")]
            fnd = []
            if len(results) < 2 and not t1.files and not t2.files:
                fnd.append({"code": "race_second_request_unanswered", "sev": DT.HIGH,
                            "detail": f"2 requests for the same ref while a lookup ran: {len(results)} result card(s), "
                                      f"{len(allt)} message(s) in all (families: {[DT.family(x) for x in allt]})"})
            out.append(_rec(f"race-{i:02d}", "race", "concurrency", "full submittal / comment sheet (overlapping)", fnd,
                            allt, role="owner"))
    finally:
        env.close()
    return out


def share_cases(data_dir, U, n: int = 5) -> list[dict]:
    """The office share offline (a missing local folder: nothing on the network is ever touched) and reachable but
    empty: a miss must end with ONE result card that says where it looked, within a few seconds."""
    import tempfile
    from pathlib import Path
    from bench.qa.env import QAEnv
    miss = []
    for key in sorted(U.revs):
        if key.split("-")[0] in SUBMITTAL_TYPES and key not in U.cache:
            miss.append(key)
    out = []
    empty = Path(tempfile.mkdtemp(prefix="zevbot-qa-share-"))
    for label, roots in (("offline", [str(empty / "not-there")]), ("empty_share", [str(empty)])):
        env = QAEnv(data_dir, senders_per_role=n + 2, server_roots=roots, gmail_fetch=True)
        try:
            for i, key in enumerate(miss[:n]):
                env.reset_cache()
                s = env.new_sender("owner")
                t = env.say(s, "owner", f"commented copy of {key}")
                fams = [DT.family(x) for x in t.texts]
                fnd = []
                results = [x for x in t.texts if DT.family(x) in ("not_found", "not_yet")]
                if len(results) != 1:
                    fnd.append({"code": "share_no_single_result", "sev": DT.HIGH,
                                "detail": f"{label}: {len(results)} result card(s), families {fams}"})
                elif label == "offline" and "not reachable" not in results[0].lower():
                    fnd.append({"code": "share_down_not_said", "sev": DT.MEDIUM,
                                "detail": "the share is down; the card does not say so"})
                if t.elapsed_s > DT.SLOW_S:
                    fnd.append({"code": "slow", "sev": DT.MEDIUM, "detail": f"{t.elapsed_s:.1f}s"})
                sty = _style(t.texts, "share")
                out.append(_rec(f"share-{label}-{i:02d}", "share", "offline_share", "commented copy (uncached)", fnd,
                                t.texts, sty, t.elapsed_s, role="owner"))
        finally:
            env.close()
    import shutil
    shutil.rmtree(empty, ignore_errors=True)
    return out
