"""Past gate pass photo sets from the bot's own WhatsApp chats (owner's personal number and Sami) for the vision bench.

    python -m bench.gatepass_chat_sets [--config PATH] [--state DIR] [--gap-s 240] [--window-min 60]
                                       [--redownload] [--max-download 40] [--dry-run]

READ-ONLY toward WhatsApp: it never sends, never marks anything read. Sources, in order:
  1. the bridge's message store (bridge_data/store/messages.db, opened mode=ro): the INCOMING image rows of the two chats
     (id, time, file sha256);
  2. images already on this PC, found by their sha256 (the bot's media work_dir, the bridge's own per-chat folders, the
     gate pass work folders): no network;
  3. only with --redownload and only for a set that HAS a truth: the missing images through the bridge's own
     /api/download_bytes (zevbot.bridge.BridgeClient.download_media), one at a time, 6-12 s apart like a normal media fetch,
     at most --max-download per run. Without --redownload nothing is fetched.
Sets: images of one chat no more than --gap-s seconds apart (albums and bursts). Truth: the gate pass draft sidecar of that
chat created within --window-min minutes AFTER the set (chat = learned from which chat's photos sit in the sidecar's work
folder), tier "issued" when the pass reached DONE / RE-approved.
Output: <state>/bench/gatepass/chats/<hash>/NN.jpg + truth.json (the bench's --extra-root format, "source": "chat"). Folder
names are hashes. stdout and nothing else here carry COUNTS ONLY: no number, name, text or id is ever printed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

from bench.gatepass_vision_bench import IMG_EXT, issued_stems
from zevbot import names

PACE_S = (6.0, 12.0)


def parse_ts(v) -> float | None:
    try:
        return datetime.fromisoformat(str(v).strip()).timestamp()
    except ValueError:
        return None


def targets(cfg: dict) -> dict[str, str]:
    """{jid: 'owner' | 'sami'}: the owner's personal chat and the chat of the person named Sami (config people)."""
    out = {}
    if cfg.get("owner_jid"):
        out[cfg["owner_jid"]] = "owner"
    for jid, p in (cfg.get("people") or {}).items():
        if str((p or {}).get("first_name", "")).strip().lower() == "sami":
            out[jid] = "sami"
    return out


def image_rows(db_path: Path, jids) -> list[dict]:
    """Incoming image rows of the chats, oldest first (the store is opened read-only)."""
    con = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        q = ("SELECT chat_jid, id, timestamp, file_sha256 FROM messages WHERE media_type='image' AND is_from_me=0 "
             f"AND chat_jid IN ({','.join('?' * len(jids))})")
        rows = con.execute(q, list(jids)).fetchall()
    finally:
        con.close()
    out = []
    for chat, mid, ts, sha in rows:
        t = parse_ts(ts)
        if t is not None:
            out.append({"chat": chat, "id": mid, "t": t, "sha": bytes(sha).hex() if sha else ""})
    return sorted(out, key=lambda r: (r["chat"], r["t"]))


def group_sets(rows: list[dict], gap_s: float = 240.0) -> list[list[dict]]:
    sets: list[list[dict]] = []
    for r in rows:
        if sets and sets[-1][0]["chat"] == r["chat"] and r["t"] - sets[-1][-1]["t"] <= gap_s:
            sets[-1].append(r)
        else:
            sets.append([r])
    return sets


def local_index(roots) -> dict[str, Path]:
    """sha256 -> an image file under the roots (read only)."""
    out: dict[str, Path] = {}
    for root in roots:
        root = Path(root)
        if not root.is_dir():
            continue
        for p in root.rglob("*"):
            if p.is_file() and p.suffix.lower() in IMG_EXT:
                try:
                    out.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), p)
                except OSError:
                    pass
    return out


def sidecars(state: Path, work_dir: Path, sha_chat: dict[str, str]) -> list[dict]:
    """Every draft sidecar with its chat (the chat whose photos sit in its work folder), time and truth."""
    issued = issued_stems(state)
    folder_chat: dict[str, str] = {}
    out = []
    for f in sorted((state / "gatepass" / "drafts").glob("*/*.json")):
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        d = f.parent.name
        if d not in folder_chat:
            votes: dict[str, int] = {}
            for p in (work_dir / d).glob("*") if (work_dir / d).is_dir() else []:
                try:
                    c = sha_chat.get(hashlib.sha256(p.read_bytes()).hexdigest())
                except OSError:
                    continue
                if c:
                    votes[c] = votes.get(c, 0) + 1
            folder_chat[d] = max(votes, key=votes.get) if votes else ""
        t = parse_ts(s.get("created"))
        if folder_chat[d] and t is not None and (s.get("plate") or s.get("items")):
            out.append({"chat": folder_chat[d], "t": t, "plate": s.get("plate", ""), "driver": s.get("driver", ""),
                        "items": s.get("items", []), "tier": "issued" if s.get("draft_id") in issued else "draft"})
    return out


_PLATE_L = re.compile(r"^\W*(?:Plate|اللوحة)\W*:\s*(.+)$", re.I)
_DRIVER_L = re.compile(r"^\W*(?:Driver|السائق)\W*:\s*(.+)$", re.I)
_MAT_L = re.compile(r"^\W*(?:Material|المواد)\W*:\s*(.*)$", re.I)
_PASS_L = re.compile(r"^\W*(?:Pass|التصريح)\W*:\s*\*?([A-Za-z]+-?\d+)\*?\s*$", re.I)
_FILE_CARD = re.compile(r"^Gate Pass (\S+?)(?: - (.+?))? - (?:Draft|For CM|For RE|Approved)\.pdf$", re.I)
_YES = re.compile(r"^\s*(?:✅\s*)?(?:yes|y|ok|okay|approve)\b[\s.!]*(\d+)?\s*$", re.I)


def parse_card(text: str) -> dict | None:
    """The bot's stacked draft caption (Pass / Plate / Driver / Material, values in WhatsApp bold) -> {label, plate, driver,
    items}, None when it is not one. The caption is what the requester saw and then approved."""
    lines = [ln.replace("*", "").strip() for ln in str(text or "").splitlines()]
    label = next((m.group(1) for m in (_PASS_L.match(ln) for ln in lines) if m), None)
    if not label:
        return None
    out = {"label": label, "plate": "", "driver": "", "items": []}
    i = 0
    while i < len(lines):
        ln = lines[i]
        if (m := _PLATE_L.match(ln)):
            out["plate"] = m.group(1).strip()
        elif (m := _DRIVER_L.match(ln)):
            out["driver"] = m.group(1).strip()
        elif (m := _MAT_L.match(ln)):
            if m.group(1).strip():
                out["items"].append(m.group(1).strip())
            else:                                        # several items: one per line until the blank line
                j = i + 1
                while j < len(lines) and lines[j]:
                    out["items"].append(re.sub(r"^\d{1,2}\)\s*", "", lines[j]))
                    j += 1
                i = j
        i += 1
    return out if (out["plate"] or out["items"]) else None


def approved_cards(db_path: Path, jids) -> list[dict]:
    """Draft cards the bot sent in these chats that a YES (bare, or YES <n>) from the same chat followed: human-approved.
    A card is its caption (full truth) or, when the store keeps no caption, the file name of the draft PDF (plate only).
    The newest version of a pass number before the YES is the one approved. [{chat, t, plate, driver, items}]"""
    con = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        rows = con.execute("SELECT chat_jid, timestamp, is_from_me, content, filename FROM messages WHERE chat_jid IN "
                           f"({','.join('?' * len(jids))}) ORDER BY timestamp", list(jids)).fetchall()
    finally:
        con.close()
    latest: dict[str, list[dict]] = {}              # chat -> cards in order
    out: dict[tuple, dict] = {}
    for chat, ts, me, content, fname in rows:
        t = parse_ts(ts)
        if t is None:
            continue
        if me:
            card = parse_card(content)
            if card is None and fname and (m := _FILE_CARD.match(str(fname).strip())):
                card = {"label": m.group(1), "plate": (m.group(2) or "").strip(), "driver": "", "items": []}
            if card and (card["plate"] or card["items"]):
                latest.setdefault(chat, []).append({**card, "chat": chat, "t": t})
            continue
        m = _YES.match(str(content or ""))
        if not m or not latest.get(chat):
            continue
        cards = latest[chat]
        if m.group(1):                                    # YES <n>: the newest card with that number
            pick = next((c for c in reversed(cards) if re.sub(r"\D", "", c["label"]) == m.group(1)), None)
        else:                                             # a bare YES: the newest card of the chat
            pick = cards[-1]
        if pick and 0 <= t - pick["t"] <= 86400:
            out[(chat, pick["label"])] = pick
    return sorted(out.values(), key=lambda c: c["t"])


def match_truth(group: list[dict], cars: list[dict], window_min: float = 60.0) -> dict | None:
    """The sidecar of this chat created 0..window_min minutes after the set's last image (the nearest one)."""
    end = group[-1]["t"]
    cand = [c for c in cars if c["chat"] == group[0]["chat"] and 0 <= c["t"] - end <= window_min * 60]
    return min(cand, key=lambda c: c["t"] - end) if cand else None


def set_name(group: list[dict]) -> str:
    return hashlib.sha256(f"{group[0]['chat']}|{group[0]['id']}".encode()).hexdigest()[:16]


def build(cfg: dict, bridge_store: Path, state: Path, work_roots, gap_s=240.0, window_min=60.0, redownload=False,
          max_download=40, client=None, sleep=time.sleep, rand=random.uniform, write=True) -> dict:
    """Save every truth-bearing set; returns counts only."""
    who = targets(cfg)
    if not who:                                       # no chat configured: nothing to read, nothing to count
        return {"images": 0, "sets": 0, "with_truth": 0, "saved": 0, "complete_local": 0, "downloaded": 0,
                "download_failed": 0, "skipped_missing": 0, "issued": 0, "approved_cards": 0, "approved_draft": 0}
    rows = image_rows(bridge_store / "messages.db", who)
    sets = group_sets(rows, gap_s)
    idx = local_index(work_roots)
    sha_chat = {r["sha"]: r["chat"] for r in rows if r["sha"]}
    cars = sidecars(state, Path(cfg["gatepass"]["work_dir"]), sha_chat)
    approved = [{**c, "tier": "approved_draft"} for c in approved_cards(bridge_store / "messages.db", list(who))]
    n_approved = len(approved)
    out_dir = state / "bench" / "gatepass" / "chats"
    n = {"images": len(rows), "sets": len(sets), "with_truth": 0, "saved": 0, "complete_local": 0, "downloaded": 0,
         "download_failed": 0, "skipped_missing": 0, "issued": 0, "approved_cards": n_approved, "approved_draft": 0}
    for who_name in set(who.values()):
        n[f"sets_{who_name}"] = 0
        n[f"saved_{who_name}"] = 0
    done = 0
    for g in sets:
        label = who[g[0]["chat"]]
        n[f"sets_{label}"] += 1
        truth = match_truth(g, cars, window_min) or match_truth(g, approved, window_min)
        if truth is None:
            continue
        n["with_truth"] += 1
        files = []
        missing = [r for r in g if r["sha"] not in idx]
        if not missing:
            n["complete_local"] += 1
        if missing and (not redownload or client is None or done + len(missing) > max_download):
            n["skipped_missing"] += 1
            continue
        for r in g:
            if r["sha"] in idx:
                files.append(idx[r["sha"]].read_bytes())
                continue
            if done:
                sleep(rand(*PACE_S))
            done += 1
            try:
                blob = client.download_media(r["id"], r["chat"], 10 << 20)
                if not blob.data[:3] == b"\xff\xd8\xff" and not blob.data[:4] == b"\x89PNG":
                    raise ValueError("not an image")
                files.append(blob.data)
                n["downloaded"] += 1
            except Exception:
                n["download_failed"] += 1
        if len(files) < len(g):
            n["skipped_missing"] += 1
            continue
        if write:
            d = out_dir / set_name(g)
            d.mkdir(parents=True, exist_ok=True)
            for i, b in enumerate(files, 1):
                (d / f"{i:02d}.jpg").write_bytes(b)
            (d / "truth.json").write_text(json.dumps({"plate": truth["plate"], "driver": truth["driver"],
                                                      "items": truth["items"], "source": "chat",
                                                      "tier": truth["tier"]}), encoding="utf-8")
        n["saved"] += 1
        n[f"saved_{label}"] += 1
        n["issued"] += truth["tier"] == "issued"
        n["approved_draft"] += truth["tier"] == "approved_draft"
    return n


def main(argv=None) -> int:
    here = Path(__file__).resolve().parents[2]
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=str(Path(__file__).resolve().parents[1] / "config.local.json"))
    ap.add_argument("--state", default=str(names.pick(here, "state")))
    ap.add_argument("--bridge-store", default=str(Path(__file__).resolve().parents[1] / "bridge_data" / "store"))
    ap.add_argument("--gap-s", type=float, default=240.0)
    ap.add_argument("--window-min", type=float, default=60.0)
    ap.add_argument("--redownload", action="store_true")
    ap.add_argument("--max-download", type=int, default=40)
    ap.add_argument("--dry-run", action="store_true", help="count only, write nothing")
    a = ap.parse_args(argv)
    cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    state, store = Path(a.state), Path(a.bridge_store)
    roots = [cfg["paths"]["work_dir"], store, cfg["gatepass"]["work_dir"]]
    client = None
    if a.redownload:
        from zevbot.bridge import BridgeClient
        client = BridgeClient(cfg["bridge"]["host"], cfg["bridge"]["port"])
    res = build(cfg, store, state, roots, a.gap_s, a.window_min, a.redownload, a.max_download, client,
                write=not a.dry_run)
    print(" ".join(f"{k}={v}" for k, v in res.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
