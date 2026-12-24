"""QA scenarios for the file watcher (24 Nov, after the live "Please inform me when the comment sheet comes" exchange:
the bot said it cannot set up alerts). zevbot/watcher.py registers the watch from the words, checks it after a sync and
sends the file once.

Driven like bench/qa/chat_pick.py: the real Pilot of bench/qa/env.py (dry-run outbox, fake bridge, recording model that
must never be asked). Records:

  watch_register   "notify me when <ref> comment sheet is in" (English and Arabic): ONE 'Watching' card in the house
                   style, a watch in the store, the chat model never asked, never "can't set up alerts"
  watch_swipe      a swipe-reply "inform me when the comment sheet comes" to the not-found card registers the same watch
  watch_notify     the sheet arrives in the cache: the next round sends exactly ONE file with the arrival card, the next
                   rounds send nothing, the watch is done
  watch_permission a document controller gets one refusal card and no watch
  watch_manage     "what are you watching" lists it, "stop watching NNNN" stops it, a stopped watch never notifies
  watch_not_taken  ordinary words are never a watch request (Opus review 24 Nov): a site user's gate-pass phrases, the
                   owner's "cancel it, the truck is waiting", Arabic "وقف الطلب انا بانتظار السائق", "tell me if X is ready?"
                   (a status question): no watch card, no refusal card, no "Nothing to stop", a live watch stays
"""
from __future__ import annotations

import re
import tempfile
import time
from pathlib import Path

from bench.qa import detect as DT
from bench.qa.chat_acts import _bad, _says, _tags
from bench.qa.extra import _rec, _style
from bench.qa.universe import SUBMITTAL_TYPES
from zevbot import transmittals as TX
from zevbot import watcher as FW

CANT_ALERT = re.compile(r"can'?t\s+(?:set\s+up\s+)?(?:alerts?|notif\w*)|cannot\s+(?:set\s+up\s+)?(?:alerts?|notif\w*)|"
                        r"only\s+reply\s+when|don'?t\s+(?:send|have)\s+(?:alerts?|notif\w*)|لا أستطيع|لا يمكنني", re.I)
WATCHING = re.compile(r"^\U0001F514 \*(?:Watching|المراقبة شغالة)\*")
ARRIVED = re.compile(r"^\U0001F514 \*(?:Comment sheet arrived|وصلت ورقة الملاحظات)\*")
REFUSED = re.compile(r"^\U0001F512 \*(?:Owner and admins only|للمالك والمشرفين فقط)\*")


def _sheet_pdf() -> bytes:
    import pymupdf
    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((60, 80), "ENGINEER'S COMMENT SHEET  1. Provide the samples.", fontsize=9)
    data = doc.tobytes()
    doc.close()
    return data


def _targets(env, U, n: int, seed: int = 41) -> list[tuple]:
    """[(key, ref tuple, latest rev)] of submittals with no comment sheet cached (so a watch has something to wait for),
    spread over the universe."""
    keys = [k for k in sorted(U.revs) if k.split("-")[0] in SUBMITTAL_TYPES and TX.ref_of_key(k) is not None]
    out = []
    step = max(1, len(keys) // (n * 4 + 1))
    for k in keys[(seed % step)::step]:
        rev = max(U.revs[k])
        have = TX.Cache(env.tx_dir).sheets(TX.ref_of_key(k)).get(rev, {})      # the LIVE cache: earlier scenarios fill it
        if any(x in have for x in TX.COMMENT_KINDS) or TX.FULL_RETURNED in have:
            continue
        out.append((k, TX.ref_of_key(k), rev))
        if len(out) >= n:
            break
    if not out:
        raise AssertionError("file_watch: no submittal without a cached comment sheet in the universe")
    return out


SITE_PHRASES = ("cancel it, the truck is waiting outside", "forget it, I'm waiting at the gate",
                "let me know when the truck arrives", "tell me when it's done", "let me know when it is ready",
                "check the alerts on the generator", "ابعثلي الجيت باس اذا جاهز", "وقف الطلب انا بانتظار السائق",
                "تابع معي الموضوع", "ممكن تراقب العمال")
OWNER_PHRASES = ("cancel it, the truck is waiting outside", "forget it, I'm waiting at the gate",
                 "check the alerts on the generator", "وقف الطلب انا بانتظار السائق", "تابع", "ممكن تراقب العمال",
                 "let me know when you are done with it", "tell me when it's done")
TAKEN = re.compile(r"^(?:🔔|🔕|🔒 \*(?:Owner and admins only|للمالك والمشرفين فقط))")


def _watches(env, who: str) -> list[dict]:
    return env.pilot.watcher.store.active(env.pilot.state.hid(who))


def _all_texts(*turns) -> list[str]:
    return [x for t in turns for x in list(t.texts) + [f["caption"] for f in t.files]]


def file_watch(env, U, n: int = 4) -> list[dict]:
    out: list[dict] = []
    env.pilot.watcher.threaded = False
    for i, (key, ref, rev) in enumerate(_targets(env, U, n)):
        short = key
        # 1. registered from the words alone (English)
        t0 = time.perf_counter()
        owner = env.new_sender("owner")
        r = _says(env, owner, "owner", f"notify me when {short} rev {rev} comment sheet is in")
        texts = _all_texts(r)
        fnd = _tags(texts)
        if r.model_calls:
            fnd.append(_bad("watch_to_chat", DT.CRITICAL, "a watch request reached the chat model"))
        if len(texts) != 1 or not WATCHING.match(texts[0]):
            fnd.append(_bad("watch_not_registered", DT.HIGH, f"expected one Watching card, got {len(texts)} message(s)"))
        if any(CANT_ALERT.search(x) for x in texts):
            fnd.append(_bad("claims_cannot_alert", DT.CRITICAL, DT.mask(texts[0][:120] if texts else "")))
        w = _watches(env, owner)
        if len(w) != 1 or (tuple(w[0]["ref"]), w[0]["rev"], w[0]["kind"]) != (ref, rev, "comment_sheet"):
            fnd.append(_bad("watch_wrong_item", DT.HIGH, f"the store holds {len(w)} watch(es)"))
        out.append(_rec(f"watch-register-{i:03d}", "watch_register", "file_watch", f"notify me when {short} ...", fnd, texts,
                        _style(texts, "chat"), time.perf_counter() - t0, "owner"))

        # 2. Arabic wording, the reference in the words
        t0 = time.perf_counter()
        owner2 = env.new_sender("owner")
        r = _says(env, owner2, "owner", f"بلغني لما توصل ورقة الملاحظات {short}")
        texts = _all_texts(r)
        fnd = _tags(texts)
        if r.model_calls or len(texts) != 1 or not re.match(r"^\U0001F514 \*", texts[0] if texts else ""):
            fnd.append(_bad("watch_ar_not_registered", DT.HIGH, "the Arabic watch request was not answered by code"))
        out.append(_rec(f"watch-registerar-{i:03d}", "watch_register", "file_watch", "Arabic", fnd, texts,
                        _style(texts, "chat"), time.perf_counter() - t0, "owner"))

        # 3. a document controller: one refusal, no watch
        dc = env.new_sender("dc")
        r = _says(env, dc, "dc", f"notify me when {short} comment sheet is in")
        texts = _all_texts(r)
        fnd = _tags(texts)
        if len(texts) != 1 or not REFUSED.match(texts[0]) or _watches(env, dc):
            fnd.append(_bad("watch_not_refused", DT.HIGH, "a non-privileged sender was not refused once, or got a watch"))
        out.append(_rec(f"watch-permission-{i:03d}", "watch_permission", "file_watch", "dc", fnd, texts, [], 0.0, "dc"))

        # 4. list, stop, and a stopped watch stays silent
        owner3 = env.new_sender("owner")
        _says(env, owner3, "owner", f"inform me when {short} rev {rev} comment sheet comes")
        rl = _says(env, owner3, "owner", "what are you watching")
        fnd = []
        if not rl.texts or short not in rl.texts[0]:
            fnd.append(_bad("list_missing_watch", DT.HIGH, "the list does not show the watch"))
        rs = _says(env, owner3, "owner", f"stop watching {key.rsplit('-', 1)[-1]}")
        if _watches(env, owner3) or not rs.texts or "Stopped watching" not in rs.texts[0]:
            fnd.append(_bad("stop_not_done", DT.HIGH, "the watch was not stopped"))
        if rl.model_calls or rs.model_calls:
            fnd.append(_bad("manage_to_chat", DT.HIGH, "a list / stop request reached the chat model"))
        out.append(_rec(f"watch-manage-{i:03d}", "watch_manage", "file_watch", "list / stop", fnd + _tags(_all_texts(rl, rs)),
                        _all_texts(rl, rs), _style(_all_texts(rl, rs), "chat"), 0.0, "owner"))

        # 5. last: the sheet arrives (the other watches of this reference are stopped, so ONE message is the answer)
        for wch in env.pilot.watcher.store.active(env.pilot.state.hid(owner2)):
            env.pilot.watcher.store.end(wch['id'], 'cancelled')
        t0 = time.perf_counter()
        before = len(env.outbox.dry.records)
        r1 = env.pilot.watcher.check()
        quiet = len(env.outbox.dry.records) == before
        fnd = [] if (quiet and r1["found"] == 0) else [_bad("notified_before_arrival", DT.CRITICAL,
                                                            "a message went out while the file was missing")]
        Path(env.tx_dir).mkdir(parents=True, exist_ok=True)
        cache = TX.Cache(env.tx_dir)
        cache.put_comment(ref, rev, _sheet_pdf(), 1, TX.RANK_LOCAL, "qa", 1.0)
        env.clock.t += 60
        before = len(env.outbox.dry.records)
        env.pilot.watcher.check()
        sent = env.outbox.dry.records[before:]
        caps = [(s.get("payload") or {}).get("message") or "" for s in sent]
        if len(sent) != 1 or not ARRIVED.match(caps[0] if caps else ""):
            fnd.append(_bad("notify_not_once", DT.CRITICAL, f"{len(sent)} message(s) when the sheet arrived"))
        if _watches(env, owner):
            fnd.append(_bad("watch_not_done", DT.HIGH, "the watch is still active after the notification"))
        before = len(env.outbox.dry.records)
        for _ in range(2):
            env.clock.t += 31 * 60
            env.pilot.watcher.check()
        if len(env.outbox.dry.records) != before:
            fnd.append(_bad("notified_twice", DT.CRITICAL, "a second notification went out"))
        env._sent_seen = len(env.outbox.dry.records)        # the harness' turn accounting skips what the rounds sent
        out.append(_rec(f"watch-notify-{i:03d}", "watch_notify", "file_watch", "the sheet arrives", fnd, caps,
                        _style(caps, "chat"), time.perf_counter() - t0, "owner"))
    return out


def not_taken(env, U, n: int = 2) -> list[dict]:
    """Ordinary words that look a little like a watch request: nothing is taken (no card of the watcher, no refusal)."""
    out: list[dict] = []
    env.pilot.watcher.threaded = False
    for i, (key, ref, rev) in enumerate(_targets(env, U, n, seed=29)):
        site = env.new_sender("site")
        fnd, texts = [], []
        for ph in SITE_PHRASES + (f"tell me if {key} is ready?",):
            r = _says(env, site, "site", ph)
            texts += _all_texts(r)
            if any(TAKEN.match(x) for x in _all_texts(r)):
                fnd.append(_bad("site_phrase_taken", DT.HIGH, f"{ph[:40]!r} was taken by the watcher"))
        if _watches(env, site):
            fnd.append(_bad("site_watch_created", DT.HIGH, "a site user got a watch"))
        out.append(_rec(f"watch-nottaken-site-{i:03d}", "watch_not_taken", "file_watch", "site phrases", fnd, texts, [], 0.0,
                        "site"))
        owner = env.new_sender("owner")
        _says(env, owner, "owner", f"inform me when {key} rev {rev} comment sheet comes")
        fnd, texts = [], []
        for ph in OWNER_PHRASES + (f"can you tell me if {key} is ready?",):
            r = _says(env, owner, "owner", ph)
            texts += _all_texts(r)
            if any(TAKEN.match(x) or "Nothing to stop" in x for x in _all_texts(r)):
                fnd.append(_bad("owner_phrase_taken", DT.HIGH, f"{ph[:40]!r} was taken by the watcher"))
        if len(_watches(env, owner)) != 1:
            fnd.append(_bad("owner_watch_lost", DT.HIGH, "the live watch was changed by an ordinary message"))
        out.append(_rec(f"watch-nottaken-owner-{i:03d}", "watch_not_taken", "file_watch", "owner phrases", fnd, texts, [],
                        0.0, "owner"))
    return out


def swipe(env, U, n: int = 2) -> list[dict]:
    """The owner's live exchange: a swipe-reply to a 'not found' card. Only the targets whose request really ends in a
    'not found' / 'not available yet' card take part (the data decides; a request that was served is skipped)."""
    out: list[dict] = []
    env.pilot.watcher.threaded = False
    done = 0
    for i, (key, ref, rev) in enumerate(_targets(env, U, n * 6, seed=17)):
        owner = env.new_sender("owner")
        r = _says(env, owner, "owner", f"comment sheet of {key} rev {rev}")
        env.pilot.wait_on_demand(10)
        gap_file = bool(r.files) and not r.texts and FW.sheet_gap_in(r.files[-1]["caption"])    # one-message rule: the gap is a caption row
        if not gap_file and (r.files or not r.texts or DT.family(r.texts[-1]) not in ("not_found", "not_yet")):
            continue                                  # served (or answered otherwise): nothing that says the sheet is missing
        r2 = _says(env, owner, "owner", "Please inform me when the comment sheet comes", quote=r.bot_mids[-1])
        texts = _all_texts(r2)
        fnd = _tags(texts)
        if r2.model_calls or len(texts) != 1 or not WATCHING.match(texts[0]):
            fnd.append(_bad("swipe_watch_not_registered", DT.CRITICAL, "the swipe-reply was not a watch request"))
        if any(CANT_ALERT.search(x) for x in texts):
            fnd.append(_bad("claims_cannot_alert", DT.CRITICAL, "the live failure: the bot says it cannot alert"))
        out.append(_rec(f"watch-swipe-{i:03d}", "watch_swipe", "file_watch", "swipe-reply", fnd, texts, _style(texts, "chat"),
                        0.0, "owner"))
        done += 1
        if done >= n:
            break
    return out
