"""Inbound media: images, PDFs and voice notes from allowed senders (video and everything else ignored).

Bytes come only from the bridge's POST /api/download_bytes (zevbot.bridge.BridgeClient.download_media) and
land under paths.work_dir, which must be OUTSIDE the Git repo:

  <work_dir>/senders/<keyed hash of sender JID>/<YYYY-MM-DD>/<hash of message id>.<ext>
  <work_dir>/capture/<keyed hash of group JID>/<YYYY-MM-DD>/<hash of message id>.<ext>

No part of a stored path comes from the sender: the folder is a keyed hash, the day comes from the
verified event timestamp, the name is a hash of the message id, and the extension must be on the
allow-list. The bridge's X-Filename is used for its extension only. Every file is checked against the
extension allow-list, the bridge's MIME type, its magic bytes and the per-type size cap, and the final
path must resolve inside the work dir. Only metadata is recorded (type, size, time, message id, sha256,
caption as DATA); captions never become instructions.
"""
from __future__ import annotations

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from zevbot import housestyle as H
from zevbot.bridge import INLINE_DOWNLOAD_CAP, BridgeError
from zevbot.config import REPO, resolve_repo_path

# bridge media_type (extractMediaInfo in main.go) -> our kind. "video" is deliberately absent.
KIND_OF = {"image": "image", "document": "document", "audio": "audio"}
DEFAULT_EXTENSIONS = {"image": ["jpg", "jpeg", "png", "webp"], "document": ["pdf"], "audio": ["ogg", "opus"]}
ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp", "pdf", "ogg", "opus"}  # config can only narrow this
DEFAULT_MAX_BYTES = {"image": 10 << 20, "document": 20 << 20, "audio": 16 << 20}
# bridge default extension when X-Filename has none (extractMediaInfo names images .jpg, audio .ogg)
DEFAULT_EXT = {"image": "jpg", "audio": "ogg"}
MIME_OK = {
    "jpg": {"image/jpeg"}, "jpeg": {"image/jpeg"}, "png": {"image/png"}, "webp": {"image/webp"},
    "pdf": {"application/pdf"}, "ogg": {"audio/ogg", "audio/opus"}, "opus": {"audio/ogg", "audio/opus"},
}
CANONICAL_EXT = {"jpeg": "jpg"}
# Rejection reasons that mean the bytes could not be fetched or stored (not a policy refusal such as type, size or
# content). Shared with the watchdog's hourly count (zevbot.watchdog).
DOWNLOAD_FAIL_PREFIXES = ("download_", "no_bridge_client", "write_failed")
# ONE line to the sender when their media could not be downloaded (never a second request for photos).
MEDIA_FAILED_TEXT = {                              # house-style cards (zevbot/housestyle.py): heading, one footer
    "en": {"image": H.card("⚠️", "Photo not opened", footer="Please send it again."),
           "file": H.card("⚠️", "File not opened", footer="Please send it again.")},
    "ar": {"image": H.card("⚠️", "تعذر فتح الصورة", footer="يرجى إرسالها مرة أخرى."),
           "file": H.card("⚠️", "تعذر فتح الملف", footer="يرجى إرساله مرة أخرى.")},
}


def download_failed(reason) -> bool:
    return str(reason or "").startswith(DOWNLOAD_FAIL_PREFIXES)


def media_failed_text(attachments: list[dict], lang: str = "en") -> str | None:
    """The one warning line for a batch of attachments where at least one download failed and NONE was saved
    (nothing usable arrived), else None."""
    if not attachments or any(a.get("status") == "saved" for a in attachments):
        return None
    failed = [a for a in attachments if download_failed(a.get("reason"))]
    if not failed:
        return None
    t = MEDIA_FAILED_TEXT.get(lang) or MEDIA_FAILED_TEXT["en"]
    return t["image"] if all(a.get("kind") == "image" for a in failed) else t["file"]


def _magic_ok(ext: str, b: bytes) -> bool:
    if ext in ("jpg", "jpeg"):
        return b[:3] == b"\xff\xd8\xff"
    if ext == "png":
        return b[:8] == b"\x89PNG\r\n\x1a\n"
    if ext == "webp":
        return b[:4] == b"RIFF" and b[8:12] == b"WEBP"
    if ext == "pdf":
        return b[:5] == b"%PDF-"
    if ext in ("ogg", "opus"):
        return b[:4] == b"OggS"
    return False


def inside_repo(p: Path) -> bool:
    try:
        rp, repo = p.resolve(), REPO.resolve()
    except OSError:
        return True
    return rp == repo or repo in rp.parents


@dataclass(frozen=True)
class MediaSettings:
    enabled: bool
    reason: str
    work_dir: Path | None = None
    window_s: float = 60.0
    extensions: dict = field(default_factory=dict)
    max_bytes: dict = field(default_factory=dict)
    capture_group: str = ""


def media_settings(cfg: dict) -> MediaSettings:
    """Media is OFF unless config has media.enabled true AND paths.work_dir outside the repo."""
    m = cfg.get("media") if isinstance(cfg.get("media"), dict) else {}
    exts, caps = {}, {}
    for kind, default in DEFAULT_EXTENSIONS.items():
        want = (m.get("extensions") or {}).get(kind, default)
        want = want if isinstance(want, list) else default
        exts[kind] = frozenset(str(e).lower() for e in want if str(e).lower() in ALLOWED_EXTENSIONS
                               and str(e).lower() in DEFAULT_EXTENSIONS[kind])
        try:
            cap = int((m.get("max_bytes") or {}).get(kind, DEFAULT_MAX_BYTES[kind]))
        except (TypeError, ValueError):
            cap = DEFAULT_MAX_BYTES[kind]
        caps[kind] = max(0, min(cap, INLINE_DOWNLOAD_CAP))
    group = m.get("capture_group")
    group = group if isinstance(group, str) and group.endswith("@g.us") and group[:-5].replace("-", "").isdigit() \
        else ""
    try:
        window = max(0.0, float(m.get("album_window_s", 60)))
    except (TypeError, ValueError):
        window = 60.0
    base = dict(window_s=window, extensions=exts, max_bytes=caps, capture_group=group)
    if m.get("enabled") is not True:
        return MediaSettings(False, "media_disabled", **base)
    wd = (cfg.get("paths") or {}).get("work_dir")
    if not isinstance(wd, str) or not wd.strip():
        return MediaSettings(False, "work_dir_missing", **base)
    work = resolve_repo_path(wd)
    if inside_repo(work):
        return MediaSettings(False, "work_dir_inside_repo", **base)
    return MediaSettings(True, "ok", work_dir=work, **base)


def kind_of(media_type: str) -> str | None:
    return KIND_OF.get(str(media_type or "").lower())


@dataclass(frozen=True)
class Saved:
    kind: str
    ext: str
    size: int
    rel_path: str       # relative to work_dir, forward slashes
    sha256: str


@dataclass(frozen=True)
class Rejected:
    reason: str


def _ext_from(filename: str) -> str:
    name = str(filename or "")
    if "/" in name or "\\" in name or "\x00" in name:
        return "?"           # a path in X-Filename: refuse rather than guess
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


class MediaStore:
    def __init__(self, settings: MediaSettings, hid):
        if not settings.enabled or settings.work_dir is None:
            raise ValueError("media store needs enabled media settings")
        self.s = settings
        self.base = Path(settings.work_dir)
        self.hid = hid       # StateStore.hid: the existing keyed hash

    @staticmethod
    def day(ts_epoch: float) -> str:
        return datetime.fromtimestamp(ts_epoch).strftime("%Y-%m-%d")

    def sender_dir(self, sender_jid: str, ts_epoch: float) -> Path:
        return self.base / "senders" / self.hid(sender_jid) / self.day(ts_epoch)

    def capture_dir(self, group_jid: str, ts_epoch: float) -> Path:
        return self.base / "capture" / self.hid(group_jid) / self.day(ts_epoch)

    def file_name(self, message_id: str, ext: str) -> str:
        return f"{self.hid('media-file:' + str(message_id))[:24]}.{ext}"

    def validate(self, kind: str, blob) -> tuple[str | None, str]:
        """(canonical ext, 'ok') or (None, reason)."""
        if kind not in KIND_OF.values():
            return None, "media_type_not_allowed"
        ext = _ext_from(blob.filename) or DEFAULT_EXT.get(kind, "")
        if ext not in self.s.extensions.get(kind, ()):
            return None, "extension_not_allowed"
        if blob.media_type and blob.media_type.lower() != kind:
            return None, "media_type_mismatch"
        mime = blob.content_type.split(";", 1)[0].strip().lower()
        if mime not in MIME_OK[ext]:
            return None, "mime_not_allowed"
        size = len(blob.data)
        if size == 0:
            return None, "empty_file"
        if size > self.s.max_bytes.get(kind, 0):
            return None, "too_large"
        if not _magic_ok(ext, blob.data):
            return None, "content_mismatch"
        return CANONICAL_EXT.get(ext, ext), "ok"

    def write(self, folder: Path, name: str, data: bytes) -> Path:
        """Atomic write (temp file + replace). The target must resolve inside the work dir."""
        base = self.base.resolve() if self.base.exists() else None
        folder.mkdir(parents=True, exist_ok=True)
        base = base or self.base.resolve()
        target = (folder / name).resolve()
        if base not in target.parents:
            raise ValueError("path_escape")
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".part-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return target

    def fetch(self, client, message_id: str, chat_jid: str, media_type: str, folder: Path) -> Saved | Rejected:
        kind = kind_of(media_type)
        if kind is None:
            return Rejected("media_type_not_allowed")
        if client is None:
            return Rejected("no_bridge_client")
        try:
            blob = client.download_media(message_id, chat_jid, self.s.max_bytes.get(kind, 0))
        except BridgeError as e:
            return Rejected(str(e))
        ext, why = self.validate(kind, blob)
        if ext is None:
            return Rejected(why)
        try:
            path = self.write(folder, self.file_name(message_id, ext), blob.data)
        except (OSError, ValueError) as e:
            return Rejected(f"write_failed:{type(e).__name__}")
        rel = path.relative_to(self.base.resolve()).as_posix()
        return Saved(kind, ext, len(blob.data), rel, hashlib.sha256(blob.data).hexdigest())
