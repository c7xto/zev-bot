"""One small, tool-less `claude -p` call that must answer with strict JSON. Owner's subscription only.

Used by the intent router (classify a message: gate pass / submittal / chat) and by the gate pass flow (pull
plate / driver / material out of free text when the regexes cannot). Same isolation as the responder:
child_env() strips every paid-API switch, the auth check must report claude.ai + firstParty, the stream init
must report apiKeySource "none" (otherwise PAID_LATCH is set and nothing calls Claude until restart), no
tools at all, the prompt on stdin. Any failure returns None; callers fall back to code. Never retried.
"""
from __future__ import annotations

import json
import re
import shutil
import time

from zevbot import responder as R

DEFAULT_TIMEOUT_S = 25.0
COLD_TIMEOUT_S = 150.0        # the first big call after process start (the CLI is cold)
WARM_TIMEOUT_S = 90.0         # every one after it
BIG_SET_TIMEOUT_S = 120.0     # a warm read of 6 or more photos
BIG_SET_PHOTOS = 6
MAX_IMAGES = 12
_JSON_RX = re.compile(r"\{.*\}", re.S)


class JsonCall:
    """call(prompt) -> dict | None. `runner` / `auth_check` are injectable (tests never start Claude)."""

    def __init__(self, cfg: dict | None = None, runner=None, auth_check=None, claude_path: str | None = None,
                 clock=time.time, log=None, model: str | None = None, timeout_s: float | None = None):
        r = (cfg or {}).get("router") if isinstance((cfg or {}).get("router"), dict) else {}
        self.model = model or str(r.get("model") or "haiku")
        self.timeout = float(timeout_s or r.get("timeout_s") or DEFAULT_TIMEOUT_S)
        self.runner = runner or R.default_runner
        self.claude = claude_path if claude_path is not None else shutil.which("claude")
        self.auth_check = auth_check or (lambda claude, env: R.run_demo.auth_fields(claude, env))
        self.clock = clock
        self.log = log or (lambda m: None)
        self._auth_ok_at: float | None = None
        self.calls = 0
        self.warm = False             # set once any call of this process has come back (cold-start timeouts)

    def _auth_ok(self, env: dict) -> bool:
        now = self.clock()
        if self._auth_ok_at is not None and 0 <= now - self._auth_ok_at < R.AUTH_RECHECK_S:
            return True
        try:
            a = self.auth_check(self.claude, env)
        except Exception:
            a = {}
        ok = a.get("authMethod") == "claude.ai" and a.get("apiProvider") == "firstParty"
        self._auth_ok_at = now if ok else None
        return ok

    def __call__(self, prompt: str) -> dict | None:
        return self._run(prompt, "text", self.model, self.timeout)

    def image(self, prompt: str, image_path, model: str | None = None, timeout_s: float | None = None) -> dict | None:
        """Same call with ONE image (read-only, downscaled, sent as an image block on stdin; the model gets no file
        or tool access). Used to read a handwritten list. Any failure -> None."""
        try:
            block = _image_block(image_path)
        except (OSError, ValueError):
            return None
        msg = {"type": "user", "message": {"role": "user", "content": [block, {"type": "text", "text": prompt}]}}
        return self._run(json.dumps(msg) + "\n", "stream-json", model or self.model, float(timeout_s or self.timeout))

    def big_timeout(self, n_photos: int = 1) -> float:
        """Timeout of a multi-photo read: 150 s for the first call after process start; once warm, 120 s for a set of
        6 or more photos and 90 s for a smaller one."""
        if not self.warm:
            return COLD_TIMEOUT_S
        return BIG_SET_TIMEOUT_S if n_photos >= BIG_SET_PHOTOS else WARM_TIMEOUT_S

    def images(self, prompt: str, paths, model: str | None = None, timeout_s: float | None = None,
               max_side: int | None = None) -> dict | None:
        """Same call with SEVERAL images (at most 12, each downscaled to max_side, default 1568 px, base64 JPEG blocks) in ONE
        stream-json user message, then the prompt as the last block. Same isolation as every call here: no tools,
        --restricted, subscription auth check, PAID_LATCH, everything on stdin. Any failure -> None."""
        paths = list(paths or [])[:MAX_IMAGES]
        if not paths:
            return None
        try:
            blocks = [_image_block(p, max_side or IMAGE_MAX_SIDE) for p in paths]
        except (OSError, ValueError):
            return None
        msg = {"type": "user", "message": {"role": "user", "content": [*blocks, {"type": "text", "text": prompt}]}}
        return self._run(json.dumps(msg) + "\n", "stream-json", model or self.model,
                         float(timeout_s or self.big_timeout(len(paths))))

    def warm_up(self, timeout_s: float | None = None) -> bool:
        """Auth check plus one tiny text call, so the first real read does not pay the cold start. True when the
        model answered. Never raises."""
        try:
            got = self._run('Reply with exactly this JSON and nothing else: {"ok": true}', "text", self.model,
                            float(timeout_s or COLD_TIMEOUT_S))
        except Exception:
            return False
        return bool(got and got.get("ok") is True)

    def _run(self, stdin_text: str, input_format: str, model: str, timeout: float) -> dict | None:
        if R.PAID_LATCH.is_set() or not self.claude:
            return None
        env = R.child_env()
        if not self._auth_ok(env):
            return None
        cmd = [self.claude, "-p", "--input-format", input_format, "--output-format", "stream-json", "--verbose",
               "--no-session-persistence", "--model", model, "--tools", "", "--permission-mode", "dontAsk",
               "--restricted", "--disable-slash-commands", "--strict-mcp-config"]
        self.calls += 1
        out = self.runner(cmd, env, timeout, stdin_text)
        if out is None:
            self.log("llm: json call timeout")
            return None
        self.warm = True
        code, stdout = out
        key_source, result = R.parse_stream(stdout)
        if key_source is not None and key_source != "none":
            R.PAID_LATCH.set()
            return None
        if code != 0 or not result or result.get("is_error") or result.get("subtype") != "success":
            self.log(f"llm: json call failed code={code} result={'none' if not result else result.get('subtype')}")
            return None
        if key_source != "none":
            R.PAID_LATCH.set()
            return None
        return parse_json(str(result.get("result") or ""))


IMAGE_MAX_SIDE = 1568


def jpeg_bytes(image_path, max_side: int = IMAGE_MAX_SIDE) -> bytes:
    """The photo as JPEG bytes, long side <= max_side, EXIF orientation applied (never enlarged)."""
    import io
    from PIL import Image, ImageOps
    with Image.open(image_path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
    s = min(1.0, max_side / max(im.size))
    if s < 1.0:
        im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _image_block(image_path, max_side: int = IMAGE_MAX_SIDE) -> dict:
    """An Anthropic image content block (base64 JPEG, long side <= 1568 px, EXIF orientation applied)."""
    import base64
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(jpeg_bytes(image_path, max_side)).decode("ascii")}}


def parse_json(text: str) -> dict | None:
    m = _JSON_RX.search(text or "")
    if not m:
        return None
    try:
        v = json.loads(m.group(0))
    except ValueError:
        return None
    return v if isinstance(v, dict) else None
