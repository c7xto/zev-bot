"""Panel password, login lockout and sessions.

Password: PBKDF2-HMAC-SHA256 with a random 16-byte salt, stored as JSON in the panel state folder
(outside Git). Lockout: 5 failed logins lock the panel for 15 minutes (persisted, so a restart does
not reset it). Sessions: random token in an HttpOnly SameSite=Strict cookie, per-session CSRF token,
idle logout after 30 minutes. Sessions live in memory only: restarting the panel logs everyone out.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from pathlib import Path

from zevbot.panel.configsvc import _atomic_write_text

ITERATIONS = 600_000
MIN_PASSWORD = 10
MAX_PASSWORD = 200
MAX_FAILS = 5
LOCK_S = 15 * 60
IDLE_S = 30 * 60


class AuthError(ValueError):
    pass


class Auth:
    def __init__(self, state_dir: Path | str, clock=time.time, iterations: int | None = None):
        self.dir = Path(state_dir)
        self.pw_path = self.dir / "password.json"
        self.lock_path = self.dir / "lockout.json"
        self.clock = clock
        self.iterations = iterations or ITERATIONS
        self.sessions: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ---------- password ----------
    def has_password(self) -> bool:
        return self.pw_path.exists()

    def _hash(self, password: str, salt: bytes, iterations: int) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)

    def set_password(self, password: str, confirm: str) -> None:
        if not isinstance(password, str) or len(password) < MIN_PASSWORD:
            raise AuthError(f"Use at least {MIN_PASSWORD} characters.")
        if len(password) > MAX_PASSWORD:
            raise AuthError("That password is too long.")
        if password != confirm:
            raise AuthError("The two passwords do not match.")
        with self._lock:
            if self.pw_path.exists():
                raise AuthError("A password is already set.")
            salt = secrets.token_bytes(16)
            rec = {"algo": "pbkdf2_sha256", "iterations": self.iterations, "salt": salt.hex(),
                   "hash": self._hash(password, salt, self.iterations).hex()}
            _atomic_write_text(self.pw_path, json.dumps(rec))

    def _check_password(self, password: str) -> bool:
        try:
            rec = json.loads(self.pw_path.read_text(encoding="utf-8"))
            salt, want, it = bytes.fromhex(rec["salt"]), bytes.fromhex(rec["hash"]), int(rec["iterations"])
        except (OSError, ValueError, KeyError, TypeError):
            return False
        if not isinstance(password, str) or len(password) > MAX_PASSWORD:
            return False
        return hmac.compare_digest(self._hash(password, salt, it), want)

    # ---------- lockout ----------
    def _lock_state(self) -> dict:
        try:
            d = json.loads(self.lock_path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def locked_for(self) -> int:
        """Seconds left in the lockout (0 = not locked)."""
        until = float(self._lock_state().get("locked_until") or 0)
        return max(0, int(until - self.clock() + 0.999))

    def login(self, password: str) -> dict:
        """New session dict on success. Raises AuthError (wrong password or locked)."""
        with self._lock:
            left = self.locked_for()
            if left:
                raise AuthError(f"Too many failed attempts. Try again in {left // 60 + 1} minutes.")
            st = self._lock_state()
            if not self._check_password(password):
                fails = int(st.get("fails") or 0) + 1
                st = {"fails": fails}
                if fails >= MAX_FAILS:
                    st = {"fails": 0, "locked_until": self.clock() + LOCK_S}
                _atomic_write_text(self.lock_path, json.dumps(st))
                if fails >= MAX_FAILS:
                    raise AuthError("Too many failed attempts. The panel is locked for 15 minutes.")
                raise AuthError(f"Wrong password. {MAX_FAILS - fails} attempts left.")
            if st:
                _atomic_write_text(self.lock_path, json.dumps({}))
            return self._new_session()

    # ---------- sessions ----------
    def _new_session(self) -> dict:
        now = self.clock()
        s = {"token": secrets.token_urlsafe(32), "csrf": secrets.token_urlsafe(32),
             "id": secrets.token_hex(3), "created": now, "seen": now}
        self.sessions[s["token"]] = s
        return s

    def session(self, token, touch: bool = True) -> dict | None:
        """Valid session for this cookie value, touching its idle timer (unless touch=False: a background poll must not
        keep an unattended session alive); None if missing or expired."""
        if not isinstance(token, str) or not token:
            return None
        now = self.clock()
        with self._lock:
            for t in [t for t, s in self.sessions.items() if now - s["seen"] > IDLE_S]:
                del self.sessions[t]
            s = self.sessions.get(token)
            if s is None:
                return None
            if touch:
                s["seen"] = now
            return s

    def logout(self, token) -> None:
        with self._lock:
            self.sessions.pop(token, None)
