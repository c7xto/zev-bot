"""The 90-day limit on driver ID photos and gate pass files (M16). OFF unless the config says otherwise.

config: "retention": {"enabled": false (delete on this PC), "usb": false (the same limit for the USB copy), "days": 90}
(days under 90 are read as 90).

What counts: photos and PDFs inside a sub-folder of gatepass.work_dir and of the drafts folders (plus a draft's own
.json), last changed more than `days` ago. Of the received attachments (paths.work_dir/senders) only the gate pass ones:
a file there counts only when the same bytes are a file in gatepass.work_dir (the bot copies there just what goes to a
gate pass request). Every other received photo and PDF stays, also the PDF a request's page pictures were made from, and
also a gate pass photo whose work copy was removed by an earlier run or by hand. What never does: links and
junctions (never followed), any folder with "Accounts" in its name, the driver register and its cards, the ledger, the
approvals store (the pass list: number, date, status), the signatures, the message databases, and the files of a pass or
request that is still open. When the open ones cannot be read, nothing at all is chosen (Unsafe).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from pathlib import Path

from zevbot.approvals.settings import settings as approval_settings
from zevbot.approvals.store import sha256_file
from zevbot.config import REPO, SESSIONS, resolve_repo_path
from zevbot.jobs import bridge_messages_db, inbox_path

DAYS = 90
TYPES = (".jpg", ".jpeg", ".png", ".webp", ".pdf")
OPEN_STATES = ("AWAIT_PROCEED", "AWAIT_CM", "AWAIT_RE")


class Unsafe(Exception):
    """Why nothing may be chosen. Never holds a file name or a path."""


def settings(cfg: dict) -> dict:
    r = cfg.get("retention") if isinstance(cfg.get("retention"), dict) else {}
    try:
        days = max(DAYS, int(r.get("days", DAYS)))
    except (TypeError, ValueError):
        days = DAYS
    return {"enabled": r.get("enabled") is True, "usb": r.get("usb") is True, "days": days}


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p).removeprefix("\\\\?\\")))


def _under(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def _is_link(path) -> bool:                                  # symlinks and Windows junctions
    st = os.lstat(path)
    return os.path.islink(path) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


class Rules:
    """Which files are past the limit, for one config at one moment."""

    def __init__(self, cfg: dict, now: float | None = None):
        gp = cfg.get("gatepass") if isinstance(cfg.get("gatepass"), dict) else {}
        paths = cfg.get("paths") if isinstance(cfg.get("paths"), dict) else {}
        apv = approval_settings(cfg)
        self.now = time.time() if now is None else now
        self.cut = self.now - settings(cfg)["days"] * 86400
        at = lambda v: _norm(os.path.realpath(resolve_repo_path(v))) if v else ""          # noqa: E731
        work, drafts = at(gp.get("work_dir")), [at(gp.get("out_dir")), at(apv["drafts_dir"])]
        media = at(paths.get("work_dir"))
        self.prefix = str(gp.get("number_prefix", "GP-"))
        self.sidecar = re.compile(re.escape(self.prefix) + r"\d+(\.rev)?\.json", re.I)
        inbox = inbox_path(cfg, SESSIONS)
        self.protected = [p for p in [at(gp.get("registry_dir")), at(gp.get("cards_dir")), at(gp.get("ledger_path")),
                                      at(apv["store_dir"]), at(apv["signatures_dir"]), at(inbox),
                                      at(bridge_messages_db(cfg).parent)] if p]
        roots = [("work", work, False)] + [("drafts", d, True) for d in dict.fromkeys(drafts)]
        roots += [("media", os.path.join(media, "senders") if media else "", False)]
        repo, home = _norm(REPO), _norm(Path.home())
        self.roots = [(label, root, side) for label, root, side in roots
                      if root and os.path.dirname(root) != root                          # never a whole drive,
                      and not _under(repo, root) and not _under(home, root)              # the code or the user folder
                      and not any(_under(root, p) for p in self.protected)
                      and not any("accounts" in part.lower() for part in Path(root).parts)]
        self.keep = self._open_files(cfg, apv, inbox, work) if self.roots else set()
        self.gate = self._gate_hashes()

    def _gate_hashes(self) -> set:
        """The content of every file in the gate pass work folders, less that of the open requests' photos."""
        root = next((r for label, r, _s in self.roots if label == "work"), "")
        if not root or not any(label == "media" for label, _r, _s in self.roots):
            return set()
        found, held = set(), set()
        for path, _st in self._walk(root):
            p = _norm(path)
            if _norm(os.path.dirname(p)) == root or not p.endswith(TYPES) or any(_under(p, x) for x in self.protected):
                continue
            try:
                (held if p in self.keep else found).add(sha256_file(path))
            except OSError:
                continue                      # unreadable: its twin among the attachments simply stays
        return found - held

    def _open_files(self, cfg: dict, apv: dict, inbox: Path, work: str) -> set:
        keep: set = set()
        try:
            store = Path(apv["store_dir"]) / "passes.json" if apv["store_dir"] else None
            if store is not None:          # configured: a missing list stops too, the open passes are unknown
                for rec in json.loads(store.read_text(encoding="utf-8"))["passes"].values():
                    if rec["state"] in OPEN_STATES:
                        for f in (rec.get("files") or {}).values():
                            if f:
                                keep.add(_norm(os.path.realpath(f)))
                                keep.add(_norm(os.path.realpath(Path(f).with_suffix(".json"))))
            if work:
                if not Path(inbox).is_file():
                    raise Unsafe("the inbox database is not there, so the open requests are not known")
                con = sqlite3.connect(f"{Path(inbox).resolve().as_uri()}?mode=ro", uri=True, timeout=5)
                try:
                    if con.execute("SELECT 1 FROM sqlite_master WHERE name='gp_requests'").fetchone():
                        for skey, data in con.execute("SELECT skey, data FROM gp_requests"):
                            for pid in json.loads(data).get("photos") or []:
                                keep.add(_norm(os.path.join(work, str(skey), str(pid))))
                finally:
                    con.close()
        except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as e:
            raise Unsafe(f"the open passes could not be read ({type(e).__name__})") from None
        return keep

    def label(self, path, mtime: float, digest: str = "") -> str | None:
        """'work' | 'drafts' | 'media' when this file is past the limit, else None. By name and time only, so it also
        answers for a file that is already gone (the USB copy). `digest`: the content of a file that is gone, which an
        attachment needs (it counts by content) and which a work file leaves behind for its attachment."""
        if mtime >= self.cut:
            return None
        p = _norm(path)
        name = os.path.basename(p)
        if p in self.keep or any(_under(p, x) for x in self.protected):
            return None
        for label, root, side in self.roots:
            if not _under(p, root) or _norm(os.path.dirname(p)) == root:     # only inside a sub-folder
                continue
            if any("accounts" in part.lower() for part in Path(p[len(root):]).parts):
                return None
            if name.endswith(TYPES) or (side and self.sidecar.fullmatch(name)):
                if label == "media":
                    try:
                        return label if (digest or sha256_file(path)) in self.gate else None
                    except OSError:
                        return None
                if label == "work" and digest:
                    self.gate.add(digest)
                return label
        return None

    def scan(self) -> dict:
        """{label: [(path, size)]} of what is past the limit now. Links are never followed or listed."""
        found: dict = {label: [] for label, _r, _s in self.roots}
        seen: set = set()
        for _label, root, _side in self.roots:
            for path, st in self._walk(root):
                label = self.label(path, st.st_mtime)
                if label and _norm(path) not in seen:
                    seen.add(_norm(path))
                    found[label].append((path, st.st_size))
        return found

    @staticmethod
    def _walk(root: str):
        """(path, stat) of every file under `root`; links and Accounts folders are not entered."""
        if not os.path.isdir(root) or _is_link(root):
            return
        todo = [root]
        while todo:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    try:
                        if _is_link(e.path):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            if "accounts" not in e.name.lower():
                                todo.append(e.path)
                            continue
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    yield e.path, st


def delete(found: dict) -> tuple[int, int]:
    """Remove the files of Rules.scan(). Folders stay. -> (removed, failed)."""
    removed = failed = 0
    for files in found.values():
        for path, _size in files:
            try:
                if _is_link(path):
                    continue
                os.unlink(path)
                removed += 1
            except OSError:
                failed += 1
    return removed, failed
