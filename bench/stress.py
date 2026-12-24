"""Stress test: the real Pilot + JobStore + Outbox against the loopback stub bridges (tests/zevbot), fake ids,
fake responder, fake clock. No model, no real bridge, no real state.

    python -m bench.stress [--scale 1.0] [--seed 7] [--no-write]

Scenarios (each returns checks that must all hold, plus metrics):
  burst          20 senders x 10 messages, shuffled arrival, 4 concurrent workers, gates sized for the burst
  burst_default  20 senders x 3 messages at once with the default outbox gates (zevbot.config.DEFAULTS): replies over
                 the rate limit are held and sent when the window allows - all within 5 minutes, in order per
                 person, never over the global / per-person limits; a small daily cap still blocks the rest
  album          6 photos of one sender arriving out of order + a caption + a text; then the same album delivered
                 twice: one job, one model call, one reply
  duplicates     every message delivered 3x (stream, message-db scan, late replay): each processed once
  bridge_drop    sends fail mid-way (HTTP 500 and a socket closed mid-response): never resent, not after a
                 restart either; uncertain deliveries are marked 'unknown'; once the bridge is healthy each
                 affected sender gets ONE 'may not have arrived' line (none while it is down)
  restart        power cut after a job was claimed, and after a reply was sent but before the job finished:
                 every message answered exactly once, no duplicate send, no second model call
  gatepass_v2    the v2 request state machine (real router, flow, service, approvals hook): out-of-order album +
                 material, duplicates, a DC question while a request is open, restart mid-request: one draft
                 per request, the model never sees a gate pass message, no duplicate or stray sends
  gates          dry run sends nothing on the network; kill switch stops intake; a stranger gets nothing
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from bench.harness import EchoResponder, Harness, run_workers
from zevbot import names
from zevbot.gatepass.flow import TEXTS as GP_TEXTS
from zevbot.jobs import ACK_TEXT
from zevbot.outbox import cap_notice_text

# system notes that are not model replies (ack, v2 flow lines)
SYSTEM_TEXTS = {ACK_TEXT} | {v for lang in GP_TEXTS.values() for v in lang.values() if isinstance(v, str)}

REPORTS = names.private_path("bench", "reports")


def _events_in_inbox(h: Harness, name: str = "inbox.db") -> list[dict]:
    con = sqlite3.connect(h.tmp / name)
    try:
        rows = con.execute("SELECT message_id, state FROM events").fetchall()
    finally:
        con.close()
    return [{"message_id": m, "state": s} for m, s in rows]


def _jobs(h: Harness, name: str = "inbox.db") -> Counter:
    con = sqlite3.connect(h.tmp / name)
    try:
        return Counter(s for (s,) in con.execute("SELECT state FROM jobs"))
    finally:
        con.close()


def _traceable(h: Harness, resp: EchoResponder) -> dict:
    """Map every network send back to the responder call that produced it."""
    tags = {f"re:{EchoResponder.tag(s, t)}": s for s, t in resp.calls}
    callers = {s for s, _ in resp.calls}
    sends = h.network_sends()
    system = [x for x in sends if x["body"].get("message") in SYSTEM_TEXTS]
    replies = [x for x in sends if x not in system]
    stray = [x for x in replies if tags.get(x["body"].get("message")) != x["body"].get("recipient")]
    stray += [x for x in system if x["body"].get("recipient") not in callers]
    pairs = Counter((x["body"].get("recipient"), x["body"].get("message")) for x in replies)
    return {"sends": len(sends), "replies": len(replies), "system_notes": len(system), "stray": len(stray),
            "duplicate_sends": sum(v - 1 for v in pairs.values() if v > 1)}


def _result(name: str, checks: dict, metrics: dict, findings: list[str] | None = None) -> dict:
    return {"name": name, "ok": all(checks.values()), "checks": checks, "metrics": metrics,
            "findings": findings or []}


# ------------------------------------------------------------------ scenarios
def burst(scale: float = 1.0, seed: int = 7) -> dict:
    n_send, n_msg = max(2, int(20 * scale)), max(2, int(10 * scale))
    h = Harness(n_send, live=True)
    try:
        resp = EchoResponder()
        p = h.pilot(resp)
        evs = [(s, i, h.text(s, f"b{si:02d}x{i:02d}", f"burst msg {i} from sender {si}"))
               for si, s in enumerate(h.senders) for i in range(n_msg)]
        rng = random.Random(seed)
        # shuffle senders but keep each sender's own order (WhatsApp delivers one chat in order)
        queues = {s: [e for e in evs if e[0] == s] for s in h.senders}
        order = []
        while any(queues.values()):
            s = rng.choice([k for k, v in queues.items() if v])
            order.append(queues[s].pop(0))
        t0 = time.perf_counter()
        actions = Counter(p.intake(e)["action"] for _, _, e in order)
        run_workers(p, 4)
        wall = time.perf_counter() - t0
        inbox = _events_in_inbox(h)
        jobs = _jobs(h)
        joined = "\n".join(t for _, t in resp.calls)
        per_text = Counter()
        for _, i, e in evs:
            per_text[e["content"]] = sum(1 for _, t in resp.calls if e["content"] in t.split("\n"))
        # per-sender order: the i-th message never answered before an earlier one
        order_ok = True
        for s in h.senders:
            seen = [int(line.split()[2]) for snd, t in resp.calls if snd == s for line in t.split("\n")
                    if line.startswith("burst msg")]
            order_ok &= seen == sorted(seen)
        tr = _traceable(h, resp)
        rows = h.outbox_rows()
        blocked = [r for r in rows if r["status"] == "blocked"]
        n = len(evs)
        checks = {
            "all_persisted": len(inbox) == n and actions["queued"] == n,
            "none_lost": all(v == 1 for v in per_text.values()) and "burst msg" in joined,
            "jobs_finished": jobs.get("queued", 0) == 0 and jobs.get("running", 0) == 0,
            "no_stray_replies": tr["stray"] == 0,
            "no_duplicate_sends": tr["duplicate_sends"] == 0,
            "per_sender_order": order_ok,
        }
        findings = []
        checks["one_reply_per_job"] = tr["replies"] == len(resp.calls) == sum(jobs.values())
        metrics = {"senders": n_send, "messages": n, "model_calls": len(resp.calls), "jobs": sum(jobs.values()),
                   "network_sends": tr["sends"], "blocked": len(blocked),
                   "messages_per_event": round(tr["sends"] / n, 3), "wall_s": round(wall, 3),
                   "events_per_s": round(n / wall, 1) if wall else None}
        return _result("burst", checks, metrics, findings)
    finally:
        h.close()


def _max_in_window(times: list[float], window: float) -> int:
    times = sorted(times)
    best, j = 0, 0
    for i, t in enumerate(times):
        while times[j] < t - window:
            j += 1
        best = max(best, i - j + 1)
    return best


def _burst_gated(n_send: int, n_msg: int, seed: int, over: dict, horizon_s: float = 900.0) -> dict:
    """20 people x a few messages at once through the given gates; the clock then moves on in 5 s steps (the
    worker tick pumps held replies) until every reply went out or horizon_s passed."""
    h = Harness(n_send, live=True, cfg_over=over)
    try:
        resp = EchoResponder()
        p = h.pilot(resp)
        evs = {s: [h.text(s, f"bd{si:02d}x{i:02d}", f"burst msg {i} from sender {si}") for i in range(n_msg)]
               for si, s in enumerate(h.senders)}
        rng = random.Random(seed)
        queues = {s: list(v) for s, v in evs.items()}
        while any(queues.values()):
            p.intake(queues[rng.choice([k for k, v in queues.items() if v])].pop(0))
        run_workers(p, 4)
        t0, last_at, seen = h.clock.t, h.clock.t, len(h.network_sends())
        while h.clock.t - t0 < horizon_s and p.outbox.deferred:
            h.clock.t += 5
            p.run_ready()
            if len(h.network_sends()) != seen:
                seen, last_at = len(h.network_sends()), h.clock.t
        tags = {f"re:{EchoResponder.tag(s, t)}": (s, int(t.split()[2])) for s, t in resp.calls}
        order_ok = True
        for s in h.senders:
            got = [tags[x["body"]["message"]][1] for x in h.network_sends()
                   if x["body"]["recipient"] == s and x["body"]["message"] in tags]
            order_ok &= got == sorted(got)
        rows = h.state.con.execute("SELECT status, reason, attempted_at, recipient_key FROM outbox").fetchall()
        attempted = [r for r in rows if r[2] is not None]
        per_rcpt: dict = defaultdict(list)
        for r in attempted:
            per_rcpt[r[3]].append(r[2])
        rl = h.cfg["rate_limit"]
        return {"h_cfg": h.cfg, "messages": n_send * n_msg, "model_calls": len(resp.calls),
                "sends": len(h.network_sends()), "drain_s": round(last_at - t0, 1), "held_left": len(p.outbox.deferred),
                "order_ok": order_ok, "status": Counter(r[0] for r in rows),
                "daily_blocked": sum(1 for r in rows if "daily_cap" in (r[1] or "")),
                "cap_notices": sum(1 for x in h.network_sends()
                                   if x["body"]["message"] == cap_notice_text(h.cfg["daily_cap"])),
                "max_global": _max_in_window([r[2] for r in attempted], float(rl["window_s"])),
                "min_gap": min((b - a for v in per_rcpt.values() for a, b in zip(sorted(v), sorted(v)[1:])),
                               default=None),
                "max_per_rcpt": max((_max_in_window(v, float(rl.get("per_recipient_window_s", rl["window_s"])))
                                     for v in per_rcpt.values()), default=0)}
    finally:
        h.close()


def burst_default(scale: float = 1.0, seed: int = 7) -> dict:
    """The default outbox gates (zevbot.config.DEFAULTS): 20 people send 3 messages each at the same moment.
    Replies over the rate limit are held and go out when the window allows - all within a few minutes, in order
    per person, never over the global / per-person limits; the daily cap still stops sending (second run with a
    small cap: the rest is blocked, nothing held forever)."""
    from zevbot.config import DEFAULTS
    n_send, n_msg = max(2, int(20 * scale)), max(2, int(3 * scale))
    over = {"rate_limit": dict(DEFAULTS["rate_limit"]), "daily_cap": DEFAULTS["daily_cap"],
            "send_pacing_s": list(DEFAULTS["send_pacing_s"])}
    a = _burst_gated(n_send, n_msg, seed, over)
    rl = a["h_cfg"]["rate_limit"]
    cap = max(2, (n_send * n_msg) // 2)
    b = _burst_gated(n_send, n_msg, seed, {**over, "daily_cap": cap})
    checks = {
        "every_reply_sent": a["sends"] == a["messages"] == a["model_calls"] and a["held_left"] == 0,
        "within_5_minutes": a["drain_s"] <= 300,
        "per_sender_order": a["order_ok"],
        "global_limit_held": a["max_global"] <= int(rl["max"]),
        "per_person_limit_held": a["max_per_rcpt"] <= int(rl.get("per_recipient_max", rl["max"])),
        "same_chat_gap_at_least_1s": a["min_gap"] is None or a["min_gap"] >= 1.0,
        # the owner's one cap notice (I17) uses the slot the outbox keeps free: still never more than the cap
        "daily_cap_held": b["sends"] <= cap and b["daily_blocked"] == b["messages"] - (b["sends"] - b["cap_notices"])
                          and b["held_left"] == 0 and b["cap_notices"] == 1,
    }
    findings = []
    if a["sends"] < a["messages"]:
        findings.append(f"{a['messages'] - a['sends']} of {a['messages']} replies never went out with the default gates")
    metrics = {"senders": n_send, "messages": a["messages"], "sends": a["sends"], "drain_s": a["drain_s"],
               "rate": f"{rl['max']}/{rl['window_s']}s global, {rl.get('per_recipient_max')}/"
                       f"{rl.get('per_recipient_window_s')}s per person",
               "max_in_window": a["max_global"], "max_per_person_window": a["max_per_rcpt"],
               "min_same_chat_gap_s": a["min_gap"],
               "daily_cap_run": f"cap={cap} sent={b['sends']} (owner notice {b['cap_notices']}) "
                                f"blocked={b['daily_blocked']}"}
    return _result("burst_default", checks, metrics, findings)


def album(scale: float = 1.0, seed: int = 7) -> dict:
    h = Harness(1, live=True)
    try:
        resp = EchoResponder()
        p = h.pilot(resp)
        s = h.senders[0]
        n_ph = 6
        photos = [h.photo(s, f"ph{i}", caption="truck front" if i == 2 else "", age_s=60 - 8 * i) for i in range(n_ph)]
        txt = h.text(s, "ph-text", "these are for one gate pass", age_s=4)
        arrival = photos[:]
        random.Random(seed).shuffle(arrival)
        arrival.insert(3, txt)
        acts = [p.intake(e)["action"] for e in arrival]
        dup = [p.intake(e)["action"] for e in arrival]          # whole album delivered again
        h.clock.t += 120                                        # past the album window
        p.run_ready()
        calls = resp.calls
        tr = _traceable(h, resp)
        attached = sum(1 for _, t in calls if f"attached {n_ph} photo" in t)
        checks = {
            "all_accepted_once": acts.count("queued") == len(arrival) and all(a == "drop" for a in dup),
            "one_model_call": len(calls) == 1,
            "all_photos_in_one_job": attached == 1,
            "caption_and_text_kept": bool(calls) and "truck front" in calls[0][1] and "one gate pass" in calls[0][1],
            "one_reply": tr["replies"] == 1 and tr["system_notes"] <= 1 and tr["stray"] == 0,
        }
        return _result("album", checks, {"photos": n_ph, "model_calls": len(calls), "sends": tr["sends"],
                                         "acks": tr["system_notes"],
                                         "messages_per_event": round(tr["sends"] / (n_ph + 1), 3)})
    finally:
        h.close()


def duplicates(scale: float = 1.0, seed: int = 7) -> dict:
    n_send, n_msg = 3, max(2, int(5 * scale))
    h = Harness(n_send, live=True)
    try:
        resp = EchoResponder()
        p = h.pilot(resp)
        evs = [h.text(s, f"d{si}x{i}", f"dup msg {i} from {si}") for si, s in enumerate(h.senders) for i in range(n_msg)]
        first = [p.intake(e, "stream")["action"] for e in evs]
        again = [p.intake(e, "db")["action"] for e in evs]
        run_workers(p, 3)
        late = [p.intake(e, "stream")["action"] for e in evs]  # replay after processing
        run_workers(p, 3)
        tr = _traceable(h, resp)
        n = len(evs)
        checks = {"first_accepted": first.count("queued") == n,
                  "replays_dropped": all(a == "drop" for a in again + late),
                  "one_call_each": len(resp.calls) == n,
                  "one_send_each": tr["sends"] == n and tr["duplicate_sends"] == 0 and tr["stray"] == 0}
        return _result("duplicates", checks, {"messages": n, "deliveries": 3 * n, "model_calls": len(resp.calls),
                                              "sends": tr["sends"]})
    finally:
        h.close()


def bridge_drop(scale: float = 1.0, seed: int = 7) -> dict:
    from zevbot.outbox import FAILURE_TEXT
    notes_txt = set(FAILURE_TEXT.values())
    h = Harness(4, live=True, kind="basic")
    try:
        resp = EchoResponder()
        store = h.jobstore()
        p = h.pilot(resp, jobs=store)
        evs = [h.text(s, f"bd{si}", f"drop test {si}") for si, s in enumerate(h.senders)]
        modes = [200, 500, "partial", 200]
        for e, mode in zip(evs, modes):
            h.stub.send_status = mode
            p.intake(e)
            p.run_ready()
        h.stub.send_status = 200
        replies = lambda: [x for x in h.stub.sends if x["body"].get("message") not in notes_txt]  # noqa: E731
        notes = lambda: [x for x in h.stub.sends if x["body"].get("message") in notes_txt]        # noqa: E731
        first = len(replies())
        rows = {r["key"]: r for r in h.outbox_rows()}
        statuses = Counter(r["status"] for r in rows.values())
        failed_to = {x["body"]["recipient"] for x, m in zip(h.stub.sends, modes) if m != 200}
        # the bridge drops: no note while it is down
        h.stub.connected = False
        h.clock.t += 15
        p.run_ready()
        notes_while_down = len(notes())
        h.stub.connected = True
        # restart on the same inbox: nothing may be resent; the bridge is healthy again -> one note per failure
        p2 = h.pilot(EchoResponder(), jobs=h.jobstore())
        p2.start()
        p2.run_ready()
        for e in evs:
            p2.intake(e)
        p2.run_ready()
        h.clock.t += 15
        p2.run_ready()                                   # a later check: no second note
        pairs = Counter((x["body"].get("recipient"), x["body"].get("message")) for x in replies())
        noted = Counter(x["body"]["recipient"] for x in notes())
        # bridge disconnected: the health gate blocks
        h.stub.connected = False
        extra = h.text(h.senders[0], "bd-off", "while bridge is down")
        p2.intake(extra)
        p2.run_ready()
        off_sent = len(replies()) - first
        h.stub.connected = True
        checks = {"each_key_attempted_once": first == len(evs) and all(v == 1 for v in pairs.values()),
                  "nothing_resent_after_restart": len(replies()) == first,
                  "uncertain_marked_unknown": statuses.get("unknown", 0) >= 1,
                  "no_note_while_bridge_down": notes_while_down == 0,
                  "one_note_per_failed_reply": set(noted) == failed_to and all(v == 1 for v in noted.values()),
                  "disconnected_bridge_blocks": off_sent == 0}
        findings = []
        failed = statuses.get("unknown", 0) + statuses.get("failed", 0)
        if failed and not noted:
            findings.append(f"{failed} of {len(evs)} replies hit a send failure and are left for manual review "
                            f"(by design never retried); the user gets no answer and no 'try again' note")
        return _result("bridge_drop", checks, {"sends_attempted": first, "outbox_status": dict(statuses),
                                               "failure_notes": sum(noted.values())}, findings)
    finally:
        h.close()


def restart(scale: float = 1.0, seed: int = 7) -> dict:
    h = Harness(3, live=True)
    try:
        r1 = EchoResponder()
        s1 = h.jobstore("inbox.db")
        p1 = h.pilot(r1, jobs=s1)
        a, b, c = h.senders
        evs = [h.text(a, "r1", "restart one"), h.text(b, "r2", "restart two"), h.text(c, "r3", "restart three")]
        for e in evs:
            p1.intake(e)
        j1 = s1.claim_next(5)
        p1.run_job(j1)                       # r1 fully done
        s1.claim_next(5)                     # r2 claimed, crash before it runs
        j3 = s1.claim_next(5)                # r3: crash after the reply went out, before the job finished
        orig = p1._finish

        class PowerCut(Exception):
            pass

        def cut(*a, **k):
            raise PowerCut()
        p1._finish = cut
        try:
            p1.run_job(j3)
        except PowerCut:
            pass
        p1._finish = orig
        s1.close()
        sent_before = len(h.network_sends())
        r2 = EchoResponder()
        s2 = h.jobstore("inbox.db")
        p2 = h.pilot(r2, jobs=s2)
        p2.start()
        p2.run_ready()
        for e in evs:
            p2.intake(e)                     # stream replays everything after reconnect
        p2.run_ready()
        pairs = Counter(x["body"].get("recipient") for x in h.network_sends())
        jobs = _jobs(h)
        checks = {"every_message_answered_once": all(pairs[j] == 1 for j in (a, b, c)),
                  "no_duplicate_send_after_cut": len(h.network_sends()) == 3,
                  "jobs_finished": jobs.get("queued", 0) == 0 and jobs.get("running", 0) == 0}
        findings = []
        recalled = sum(1 for s, _ in r2.calls if s == c)
        checks["no_model_call_for_sent_reply"] = recalled == 0
        if recalled:
            findings.append("after a power cut between send and job finish, the model is called again for the same "
                            "message (the outbox key stops the duplicate send, but quota is spent twice)")
        return _result("restart", checks, {"sent_before_restart": sent_before, "model_calls_after": len(r2.calls),
                                           "repeat_model_calls": recalled}, findings)
    finally:
        h.close()


def held_restart(scale: float = 1.0, seed: int = 7) -> dict:
    """#6: replies held by the rate limit when the pilot stops (power cut, no drain) are saved; after the restart
    they go out exactly once, in order per person, and nothing stays saved. A held reply that the cut caught after
    its commit point ('sending') is never resent."""
    from zevbot.state import StateStore
    n_send = max(2, int(4 * scale))
    h = Harness(n_send, live=True, cfg_over={"rate_limit": {"max": 1, "window_s": 60, "per_recipient_max": 1}})
    try:
        resp = EchoResponder()
        p1 = h.pilot(resp)
        evs = [h.text(snd, f"hr{si}x{i}", f"held msg {i} from sender {si}") for si, snd in enumerate(h.senders)
               for i in range(2)]
        for e in evs:
            p1.intake(e)
        run_workers(p1, 4)
        held_before = len(p1.outbox.deferred)
        cut = p1.outbox.deferred[-1]["key"] if p1.outbox.deferred else None
        if cut:
            h.state.mark_sending(cut)                # the cut lands right after this one's commit point
        sent_before = len(h.network_sends())
        h.state.close()                              # power cut: no drain, the in-memory queue is gone
        h.state = StateStore(h.tmp / "state.db", clock=h.clock)
        p2 = h.pilot(EchoResponder())
        restored = p2.outbox.restore_pending()
        for _ in range(4 * len(evs)):
            if not p2.outbox.deferred:
                break
            h.clock.t += 61
            p2.pump()
        sends = [x["body"]["message"] for x in h.network_sends()]
        replies = [m for m in sends if m.startswith("re:")]
        left = h.state.pending_count()
        checks = {"held_replies_saved": restored["resumed"] == held_before - (1 if cut else 0),
                  "every_reply_out_once": len(replies) == len(set(replies)) == len(evs) - (1 if cut else 0),
                  "cut_after_commit_never_resent": cut is None or h.state.outbox_get(cut)["status"] == "unknown",
                  "nothing_left_saved": left == 0 and not p2.outbox.deferred}
        return _result("held_restart", checks, {"messages": len(evs), "held_at_cut": held_before,
                                                "sent_before_cut": sent_before, "resumed": restored["resumed"],
                                                "sends_after": len(sends) - sent_before})
    finally:
        h.close()


def gatepass_v2(scale: float = 1.0, seed: int = 7) -> dict:
    """The v2 request state machine end to end (real router, flow, gate pass service, approvals hook) on the
    synthetic setup of tests/zevbot/flow_support.py: an out-of-order album + material in the same batch, duplicate
    deliveries, a second sender asking a DC question while their request is open, and a restart mid-request."""
    from tests.zevbot.flow_support import FlowCase
    from tests.zevbot.helpers import OWNER, SECOND, event
    from tests.fixtures.gatepass_synthetic import truck_photo

    class _Run(FlowCase):
        def runTest(self):
            pass

    t = _Run()
    t.setUp()
    try:
        T = GP_TEXTS["en"]
        n = 0

        def mk_photo(who, ts):
            nonlocal n
            n += 1
            mid = f"SP{n}"
            path = t.tmp / "src" / f"stress{n}.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            truck_photo(path, (1200 - 40 * n, 900 - 30 * n), sharp=True, seed=100 + n)
            t.gp.ocr.register(path, [("90001", 0.97)])
            t.mstub.add(mid, who, path.read_bytes(), "image/jpeg", "image", f"image_{n}.jpg")
            return event(chat=who, mid=mid, media="image", content="", ts=ts)

        # 1. OWNER: 4 photos delivered in reverse order, material text in the same album batch, then all again
        t.ensure_mode(OWNER)                                  # a gate pass is a mode: /gp first (silently)
        t.ensure_mode(SECOND)
        base = t.clock.t
        evs = [mk_photo(OWNER, base - 10 + i) for i in range(4)]
        evs.append(event(chat=OWNER, mid="ST1", content="Wood, 5 logs", ts=base - 2))
        arrival = list(reversed(evs[:4])) + [evs[4]]
        random.Random(seed).shuffle(arrival)
        first = [t.p.intake(e)["action"] for e in arrival]
        t.settle()
        dup = [t.p.intake(e)["action"] for e in arrival]
        t.settle()
        owner_pdfs = [f for f, _ in t.transcript(OWNER) if f.endswith(".pdf")]
        owner_texts = t.texts(OWNER)
        # 2. SECOND: photos only -> one material question; a DC question while open -> the model; restart; material
        mark_model = len(t.model.calls)
        for i in range(2):
            t.p.intake(mk_photo(SECOND, t.clock.t - 1))
            t.clock.t += 1
        t.settle()
        asked = t.texts(SECOND).count(T["material"])
        t.say("is quillcell submitted?", who=SECOND)
        dc_to_model = len(t.model.calls) - mark_model
        skey2 = t.model.sender_key(SECOND)
        still_open = t.p.flow.open_request(skey2) is not None
        db = t.p.jobs.path                                   # power cut + restart on the same inbox db
        t.p.close()
        t.p.jobs.close()
        t.stores.remove(t.p.jobs)
        t.p = t.make_pilot(jobs=t.jobstore(db.name))
        t.p.start()
        survived = t.p.flow.open_request(skey2) is not None
        t.say("Steel pipes, 20 pcs", who=SECOND)
        second_pdfs = [f for f, _ in t.transcript(SECOND) if f.endswith(".pdf")]
        sends = t.sends()
        pairs = Counter((b["recipient"], b["message"], b.get("media_path", "")) for b in sends)
        gp_model_calls = [c for c in t.model.calls if "Wood" in c[1] or "Steel pipes" in c[1]]
        checks = {
            "album_accepted_once": first.count("queued") == len(arrival) and all(a == "drop" for a in dup),
            "one_draft_per_request": len(owner_pdfs) == 1 and len(second_pdfs) == 1,
            "material_question_at_most_once": owner_texts.count(T["material"]) <= 1,
            "material_before_album_joined": T["material"] not in owner_texts,
            "preparing_once": owner_texts.count(T["preparing"]) == 1,
            "material_asked_once": asked == 1,
            "dc_question_answered_separately": dc_to_model == 1 and still_open,
            "request_survives_restart": survived,
            "model_never_sees_gatepass": not gp_model_calls,
            "no_duplicate_sends": all(v == 1 for v in pairs.values()),
            "no_stray_recipients": all(b["recipient"] in (OWNER, SECOND) for b in sends),
        }
        findings = []
        if T["material"] in owner_texts:
            findings.append("v2 flow: a material text that arrives just before the album photos (same batch window) "
                            "is not joined to them; the requester is asked 'What material and quantity?' although "
                            "they already said it (one PDF in the end)")
        metrics = {"sends": len(sends), "owner_lines": len(owner_texts), "model_calls": len(t.model.calls),
                   "router_log_lines": len(t.router_log())}
        return _result("gatepass_v2", checks, metrics, findings)
    finally:
        t.doCleanups()
        t.tearDown()


def gates(scale: float = 1.0, seed: int = 7) -> dict:
    out = {}
    h = Harness(2, live=False)               # dry run
    try:
        resp = EchoResponder()
        p = h.pilot(resp)
        for i, s in enumerate(h.senders):
            p.intake(h.text(s, f"g{i}", "dry run message"))
        p.run_ready()
        out["dry_run_no_network"] = len(h.network_sends()) == 0 and len(h.dry()) == 2
        # stranger
        from tests.zevbot.helpers import event as ev
        stranger = "000000099999@s.whatsapp.net"
        res = p.intake(ev(chat=stranger, mid="st1", content="hi", ts=h.clock.t - 5))
        p.run_ready()
        out["stranger_dropped"] = res["action"] == "drop" and all(s != stranger for s, _ in resp.calls)
        # kill switch
        h.stop_file.write_text("stop", encoding="utf-8")
        res = p.intake(h.text(h.senders[0], "g-kill", "after kill"))
        out["kill_switch_halts"] = res["action"] == "halted"
        h.stop_file.unlink()
        # too old message: not answered by the model
        res = p.intake(h.text(h.senders[0], "g-old", "very old", age_s=40 * 86400))
        p.run_ready()
        out["too_old_not_answered"] = all(t != "very old" for _, t in resp.calls)
    finally:
        h.close()
    return _result("gates", out, {})


SCENARIOS = {"burst": burst, "burst_default": burst_default, "album": album,
             "duplicates": duplicates, "bridge_drop": bridge_drop, "restart": restart, "held_restart": held_restart,
             "gatepass_v2": gatepass_v2,
             "gates": gates}


def run_all(scale: float = 1.0, seed: int = 7, only: list[str] | None = None) -> list[dict]:
    out = []
    for name, fn in SCENARIOS.items():
        if only and name not in only:
            continue
        try:
            out.append(fn(scale=scale, seed=seed))
        except Exception as e:  # a crash is a failed scenario, never a silent pass
            out.append(_result(name, {"no_crash": False}, {"error": f"{type(e).__name__}: {str(e)[:200]}"}))
    return out


def markdown(results: list[dict]) -> str:
    lines = ["## Stress test", "", "| Scenario | Result | Failed checks | Key metrics |", "|---|---|---|---|"]
    for r in results:
        failed = ", ".join(k for k, v in r["checks"].items() if not v) or "-"
        m = ", ".join(f"{k}={v}" for k, v in r["metrics"].items())
        lines.append(f"| {r['name']} | {'PASS' if r['ok'] else 'FAIL'} | {failed} | {m} |")
    f = [x for r in results for x in r["findings"]]
    if f:
        lines += ["", "Findings (gates held, but worth fixing):"] + [f"- {x}" for x in f]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m bench.stress")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--no-write", action="store_true")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    results = run_all(a.scale, a.seed, a.only)
    md = markdown(results)
    sys.stdout.write(md)
    if not a.no_write:
        REPORTS.mkdir(parents=True, exist_ok=True)
        day = datetime.now().strftime("%Y-%m-%d")
        (REPORTS / f"stress-{day}.md").write_text(f"# Stress test {day}\n\n" + md, encoding="utf-8")
        (REPORTS / f"stress-{day}.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
