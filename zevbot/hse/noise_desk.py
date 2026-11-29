"""The noise report on WhatsApp (Phase 5 F3; docs/HSE_NOISE.md).

Who: owner / admin / hse roles, in a direct chat only (never a group, nothing captured, nothing scheduled or sent
on its own). How:
  * meter photos they send are read once (burned-in time, zevbot/hse/noise_ocr.py) and kept in a small index under
    the HSE state folder; a photo that is not a meter photo is left to the normal path;
  * "noise day [date]" / "noise night [date]" builds that report from the sender's own meter photos and answers with
    ONE message: the report file with a caption naming the empty slots.
The form is a .docx (python-docx). A PDF is made only if LibreOffice is already installed (soffice on PATH); never
Word COM, nothing installed. Config (hse.noise): enabled, dir (default ../zevbot-state/hse, templates in
<dir>/templates), next_number {"day": n, "night": n} (required: no number is ever guessed), limit_day_db /
limit_night_db (the form's SOP day / night limits; without them the "exceeded?" answer is left blank), file_day /
file_night (optional name patterns). The command words, replies and caption texts are in the message catalogue
(zevbot/messages.py, keys noise.*)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from zevbot import names
from zevbot import profile as P
from zevbot.config import resolve_repo_path
from zevbot.hse import noise as N
from zevbot.messages import msg, words
from zevbot.roles import ADMIN, HSE, OWNER

NOISE_ROLES = frozenset({OWNER, ADMIN, HSE})
DEFAULT_DIR = names.rel_state("hse")


def _alt(*keys: str) -> str:
    """The command words of these catalogue lists (noise.words.*) as one regex alternation."""
    return "|".join(P.rx_literal(w.lower()) for k in keys for w in words(f"noise.words.{k}"))


def _word_set(key: str) -> frozenset[str]:
    return frozenset(w.lower() for w in words(f"noise.words.{key}"))


_CMD = re.compile(rf"^\s*(?:{_alt('noise')})\s+(?P<kind>{_alt('day', 'night')})\b\s*(?:(?:{_alt('report')}))?\s*"
                  rf"(?:(?:{_alt('for')})\s+)?(?P<date>.*?)\s*[.!?]*\s*$", re.I)
# what may follow the command: nothing, or something that looks like a date ("noise day and night is too loud" is chat)
_DATE_LIKE = re.compile(rf"^(?:{_alt('today', 'yesterday')}|\d[\d/.\- ]*(?:\s*[a-z]{{3,9}}(?:\s+\d{{4}})?)?|"
                        rf"\d{{1,2}}\s*[a-z]{{3,9}}(?:\s+\d{{4}})?)$", re.I)
_NIGHT_WORDS = _word_set("night")
_TODAY_WORDS = _word_set("today")
_YESTERDAY_WORDS = _word_set("yesterday")
_MONTH_ABBR = {m[:3].lower(): i + 1 for i, m in enumerate(N.MONTHS)}
_NUMBER_REFUSALS = frozenset({"sunday", "before_last", "next_number_missing"})    # NumberError codes with their own reply

MIN_PHOTOS = 3                                   # legacy: fewer than 3 meter photos (no work) -> no report


def parse_command(text: str, today: _dt.date, now_hour: int):
    """-> (kind, date | None) for 'noise day [date]' / 'noise night [date]'; None when it is not the command.
    date None: given but unreadable. No date: day = today; night = last night before noon, tonight after."""
    m = _CMD.match(text or "")
    if not m:
        return None
    kind = N.NIGHT if m.group("kind").lower() in _NIGHT_WORDS else N.DAY
    raw = m.group("date").strip().lower()
    if raw and not _DATE_LIKE.match(raw.replace(",", " ")):
        return None
    if not raw:
        if kind == N.NIGHT and now_hour < 12:
            return kind, today - _dt.timedelta(days=1)
        return kind, today
    return kind, parse_date(raw, today)


def parse_date(raw: str, today: _dt.date) -> _dt.date | None:
    raw = raw.strip().lower().replace(",", " ")
    if raw in _TODAY_WORDS:
        return today
    if raw in _YESTERDAY_WORDS:
        return today - _dt.timedelta(days=1)
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return _dt.date.fromisoformat(raw)
        m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?", raw)
        if m:
            if m.group(3):
                y = int(m.group(3))
                return _dt.date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
            return _no_year(today, int(m.group(2)), int(m.group(1)))
        m = re.fullmatch(r"(\d{1,2})\s*([a-z]{3,9})(?:\s+(\d{4}))?", raw)
        if m and m.group(2)[:3] in _MONTH_ABBR:
            if m.group(3):
                return _dt.date(int(m.group(3)), _MONTH_ABBR[m.group(2)[:3]], int(m.group(1)))
            return _no_year(today, _MONTH_ABBR[m.group(2)[:3]], int(m.group(1)))
    except ValueError:
        return None
    return None


def _no_year(today: _dt.date, month: int, day: int) -> _dt.date:
    """A date written without a year is the latest one not after today (a report is never for the future)."""
    d = _dt.date(today.year, month, day)
    return d if d <= today else _dt.date(today.year - 1, month, day)


class StateError(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    reply: str                     # the caption with the file, or the one refusal line
    path: Path | None = None       # the report file (inside the recipient's out folder) or None


def soffice() -> str | None:
    """LibreOffice only if it is already installed (never installed or downloaded here)."""
    return shutil.which("soffice") or shutil.which("soffice.exe")


class NoiseDesk:
    def __init__(self, cfg: dict, hid, clock, reader=None, out_folder=None, log=print):
        n = ((cfg.get("hse") or {}).get("noise") or {}) if isinstance(cfg.get("hse"), dict) else {}
        self.cfg = n if isinstance(n, dict) else {}
        self.dir = Path(resolve_repo_path(str(self.cfg.get("dir") or DEFAULT_DIR)))
        self.templates = self.dir / "templates"
        self.hid = hid
        self.clock = clock
        self.reader = reader                      # photo path -> noise_ocr.Reading (tests inject one)
        self.out_folder = out_folder              # recipient -> the outbox's folder for their files
        self.log = log
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, cfg: dict, hid, clock, out_folder, log=print):
        n = ((cfg.get("hse") or {}).get("noise") or {}) if isinstance(cfg.get("hse"), dict) else {}
        if not isinstance(n, dict) or n.get("enabled") is not True:
            return None
        desk = cls(cfg, hid, clock, out_folder=out_folder, log=log)
        if not all((desk.templates / N.KIND[k]["template"]).is_file() for k in N.KIND):
            log("noise: templates missing, noise reports off")
            return None
        return desk

    @staticmethod
    def allowed(role) -> bool:
        return role in NOISE_ROLES

    # ---------- state ----------
    def _load(self, name: str) -> dict:
        """{} only when the file does not exist; an unreadable or damaged file raises StateError (a numbering book
        read as empty would reuse next_number and then overwrite the real book)."""
        p = self.dir / name
        if not p.exists():
            return {}
        try:
            v = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise StateError(name) from e
        if not isinstance(v, dict):
            raise StateError(name)
        return v

    def _save(self, name: str, data: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / (name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.dir / name)

    def _read(self, path: str):
        if self.reader is not None:
            return self.reader(path)
        from zevbot.hse import noise_ocr
        return noise_ocr.read(path)

    # ---------- photos ----------
    def take_photo(self, sender: str, path: str) -> bool:
        """Read one saved photo. A meter photo is remembered for its sender (time = burned-in time or none) and
        True is returned (it is consumed: no other path answers it); anything else -> False."""
        try:
            r = self._read(path)
        except Exception as e:                        # an unreadable image is left to the normal path
            self.log(f"noise: photo not read ({type(e).__name__})")
            return False
        if not r.is_meter:
            return False
        with self._lock:
            try:
                idx = self._load("noise_photos.json")
            except StateError:
                self.log("noise: photo index unreadable, photo left to the normal path")
                return False
            rows = idx.setdefault(self.hid(sender), [])
            if not any(x.get("path") == str(path) for x in rows):
                rows.append({"path": str(path), "stamp": r.stamp.isoformat() if r.stamp else None,
                             "meter": r.meter})
            self._save("noise_photos.json", idx)
        return True

    def _photos(self, sender: str) -> list[N.Photo]:
        rows = self._load("noise_photos.json").get(self.hid(sender), [])
        out = []
        for x in rows:
            if not os.path.isfile(x.get("path") or ""):
                continue
            st = x.get("stamp")
            m = x.get("meter")
            meter = float(m) if isinstance(m, (int, float)) and not isinstance(m, bool) else None
            out.append(N.Photo(x["path"], _dt.datetime.fromisoformat(st) if st else None, meter))
        return out

    # ---------- the report ----------
    def build(self, sender: str, kind: str, d: _dt.date | None) -> Result:
        if d is None:
            return Result(msg("noise.reply.date"))
        if d.weekday() == 6:
            return Result(msg("noise.reply.sunday_night" if kind == N.NIGHT else "noise.reply.sunday"))
        with self._lock:
            try:
                return self._build(sender, kind, d)
            except StateError as e:
                self.log(f"noise: state file unreadable ({e})")
                return Result(msg("noise.reply.failed"))

    def _build(self, sender: str, kind: str, d: _dt.date) -> Result:
        """Called with the lock held."""
        p = N.plan(kind, d, self._photos(sender))
        lo, hi = N.window(kind, d)
        if not p.filled:
            return Result(msg("noise.reply.no_photos", kind=msg(f"noise.kind.{kind}"),
                              span=f"{lo:%d %b %H:%M}-{hi:%d %b %H:%M}", date=f"{d:%d/%m}"))
        if len(p.filled) < MIN_PHOTOS:
            return Result(msg("noise.reply.too_few", n=len(p.filled), kind=msg(f"noise.kind.{kind}")))
        book = self._load("noise_numbers.json")
        try:
            number = N.report_number(kind, d, book, (self.cfg.get("next_number") or {}).get(kind)
                                     if isinstance(self.cfg.get("next_number"), dict) else None)
        except N.NumberError as e:
            code = str(e) if str(e) in _NUMBER_REFUSALS else "next_number_missing"
            return Result(msg(f"noise.reply.{code}"))
        folder = self.out_folder(sender) if self.out_folder else None
        if folder is None:
            return Result(msg("noise.reply.failed"))
        exc = N.exceeded(p, self.cfg.get("limit_day_db"), self.cfg.get("limit_night_db"))
        name = N.file_name(kind, d, number, self.cfg.get(f"file_{kind}"))
        out = Path(folder) / "hse-noise" / name
        try:
            N.fill(self.templates / N.KIND[kind]["template"], p, number, out, exc.answer)
        except N.TemplateError as e:
            self.log(f"noise: template check failed ({e})")
            return Result(msg("noise.reply.template"))
        except Exception as e:
            self.log(f"noise: build failed ({type(e).__name__})")
            return Result(msg("noise.reply.failed"))
        book.setdefault(kind, {})[d.isoformat()] = number    # numbered only once a file exists
        self._save("noise_numbers.json", book)
        path = self._pdf(out) or out
        return Result(N.caption(p, number, exc), path)

    def _pdf(self, docx: Path) -> Path | None:
        exe = soffice()
        if not exe:
            return None
        try:
            subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", str(docx.parent), str(docx)],
                           check=True, timeout=120, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            return None
        pdf = docx.with_suffix(".pdf")
        return pdf if pdf.is_file() else None
