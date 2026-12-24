"""An admin's on-demand Document Control sync from WhatsApp ("/sync", "sync now", "sync mail", "حدّث البيانات").

Parse (strict: the WHOLE message is the ask, so "the sync failed yesterday?" or "lip sync" is never one), the rules
(who, what runs, the mail rate limit) and the cards (house style, English and Arabic). The pilot runs it in a
background thread; the round itself is zevbot.dc.autosync.locked_round with a force flag (same lock, same hard
timeouts, STOP_BOT / ZEVBOT_KILL skip it).

Modes: "auto" (sync / sync now / refresh the data: MASTER LOGS + indexes always, mail only when it is older than
`dc_sync.ondemand_mail_age_minutes`, 30), "logs" (sync the logs / update master logs: never mail), "mail"
(sync mail / sync email: the mail fetch is included, whatever its age).
Mail spends the owner's claude subscription: at most one forced fetch per `ondemand_mail_gap_minutes` (15) globally
(an automatic attempt counts) and the same per admin; inside the gap the mail row says when the next one is allowed
and MASTER LOGS still run. State: state/dc_sync_ondemand.json (times and a masked sender key only).
Log: logs/dc_sync.log, counts only plus the trigger and the masked sender.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import threading
import time
from pathlib import Path

from zevbot import housestyle as HS
from zevbot.config import REPO, mask_id, resolve_repo_path
from zevbot.dc import autosync as AS

DUBAI = AS.DUBAI
DEFAULTS = {"on_demand": True, "ondemand_mail_age_minutes": 30, "ondemand_mail_gap_minutes": 15}

# ---------------------------------------------------------------- parse
_AR_DIAC = re.compile("[ً-ْٰـ]")
_PRE = r"(?:(?:hey|hi|hello|ok|okay)[ ,]+)?(?:(?:please|pls|plz)[ ,]+)?(?:(?:can|could|would|will) you (?:please )?)?(?:go (?:and )?)?"
_POST = r"(?: (?:now|please|pls|plz|again|right now|asap|for me))*"
_DATA = r"(?:data|everything|all|dc|document control|dc data|index(?:es)?|database|db)"
_LOGS = r"(?:master ?logs?|logs?|master)"
_MAIL = r"(?:e-?mails?|mails?|inbox|gmail)"
_BOTH = rf"(?:(?:{_LOGS}|{_DATA}) (?:and|&|\+) {_MAIL})"
_EN = re.compile(
    rf"^{_PRE}(?P<verb>resync|sync|refresh|update|reload)"
    rf"(?: (?:the |our |all |my )?(?P<obj>{_BOTH}|{_LOGS}|{_MAIL}|{_DATA}))?{_POST}$")
_SLASH = re.compile(rf"^/sync(?: (?P<obj>{_BOTH}|{_LOGS}|{_MAIL}|{_DATA}|now))?{_POST}$")
_AR_SYNC = {"زامن", "مزامنه", "المزامنه"}
_AR_UPDATE = {"حدث", "تحديث", "التحديث", "حدثي"}             # "حدث" is also "happened": it needs a real object
_AR_VERB = _AR_SYNC | _AR_UPDATE
_AR_DATA = {"بيانات", "البيانات", "الداتا", "داتا"}
_AR_ALL = {"كل", "شيء", "الكل", "كله"}                         # "sync everything" only; never an object of حدث
_AR_LOGS = {"سجلات", "السجلات", "سجل", "السجل", "ماستر", "الماستر", "لوج", "اللوج", "لوغ"}
_AR_MAIL = {"بريد", "البريد", "ايميل", "الايميل", "ايميلات", "الايميلات", "ميل", "الميل", "الميلات"}
_AR_FILL = {"و", "لو", "سمحت", "من", "فضلك", "ممكن", "الان", "يا", "بوت", "تقدر", "الي", "ال", "لي", "ليه"}


def _norm_ar(t: str) -> str:
    t = _AR_DIAC.sub("", t)
    for a, b in (("أ", "ا"), ("إ", "ا"), ("آ", "ا"), ("ى", "ي"), ("ة", "ه")):
        t = t.replace(a, b)
    return t


def parse(text) -> dict | None:
    """{'mode': 'auto' | 'logs' | 'mail'} when the whole message is a sync ask, else None."""
    t = " ".join(str(text or "").strip().lower().split())
    t = t.strip(" .!?؟،,")
    if not t or len(t) > 60:
        return None
    if t.startswith("/"):
        m = _SLASH.match(t)
        obj = (m.group("obj") if m else None) or ""
        return {"mode": _mode(obj)} if m else None
    if re.search("[؀-ۿ]", t):
        toks = _norm_ar(t).replace("-", " ").split()
        verbs = [x for x in toks if x in _AR_VERB]
        rest = [x for x in toks if x not in verbs]
        real = _AR_DATA | _AR_LOGS | _AR_MAIL
        syncing = any(v in _AR_SYNC for v in verbs)
        known = real | _AR_FILL | (_AR_ALL if syncing else set())
        if not verbs or any(x not in known for x in rest):
            return None
        if not syncing and not any(x in real for x in rest):
            return None                                    # حدث / تحديث alone or with only "all": not an ask
        if any(x in _AR_MAIL for x in rest):
            return {"mode": "mail"}
        return {"mode": "logs" if any(x in _AR_LOGS for x in rest) else "auto"}
    m = _EN.match(t)
    if not m:
        return None
    verb, obj = m.group("verb"), m.group("obj") or ""
    if not obj and verb not in ("sync", "resync"):
        return None
    return {"mode": _mode(obj)}


def _mode(obj: str) -> str:
    if re.search(_MAIL, obj):
        return "mail"
    return "logs" if re.fullmatch(_LOGS, obj or "-") else "auto"


# ---------------------------------------------------------------- cards
def _ago(minutes: float, lang: str) -> str:
    m = max(0, int(minutes))
    if lang == "ar":
        return f"قبل {m} دقيقة" if m < 120 else f"قبل {m // 60} ساعة"
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago"


def _when(ts: _dt.datetime, lang: str) -> str:
    d = ts.astimezone(DUBAI)
    return f"{d.day} {d.strftime('%b')} {d:%H:%M} (UAE)" if lang == "en" else f"{d.day} {d.strftime('%b')} {d:%H:%M} (الإمارات)"


def refusal_card(lang: str) -> str:
    if lang == "ar":
        return HS.card("🔒", "المزامنة للمسؤولين فقط",
                       [(HS.ICON_NOTE, "ملاحظة", "يمكن للمالكين فقط تشغيل مزامنة البيانات")],
                       footer="البيانات تتحدّث تلقائياً كل ٣٠ دقيقة تقريباً")
    return HS.card("🔒", "Admins only",
                   [(HS.ICON_NOTE, "Note", "Only the owners can start a data sync")],
                   footer="The data refreshes by itself about every 30 minutes")


def busy_card(lang: str) -> str:
    if lang == "ar":
        return HS.card("⏳", "المزامنة قيد التشغيل",
                       [(HS.ICON_NOTE, "ملاحظة", "هناك جولة مزامنة تعمل الآن ولن أبدأ جولة ثانية")],
                       footer="جرّب بعد بضع دقائق")
    return HS.card("⏳", "Sync already running",
                   [(HS.ICON_NOTE, "Note", "A sync round is already in progress, so I did not start a second one")],
                   footer="Try again in a few minutes")


def progress_card(lang: str, with_mail: bool) -> str:
    if lang == "ar":
        what = "السجلات الرئيسية والفهارس" + (" والبريد (قد يستغرق دقائق)" if with_mail else "")
        return HS.card("🔄", "جارٍ المزامنة", [(HS.ICON_PENDING, "الحالة", f"تحديث {what}")],
                       footer="سأرسل النتيجة هنا عند الانتهاء")
    what = "MASTER LOGS and the indexes" + (" and mail (this can take a few minutes)" if with_mail else "")
    return HS.card("🔄", "Syncing", [(HS.ICON_PENDING, "Status", f"Updating {what}")],
                   footer="I will send the result here when it is done")


def result_card(rec: dict, plan: dict, lang: str, now: _dt.datetime) -> str:
    """The ONE result card. rec: the round's log record (counts only); plan: what the desk decided about mail."""
    ml = rec.get("masterlogs") or {}
    mail = rec.get("mail") or {}
    n = ml.get("docs")
    cnt = ""
    if isinstance(n, (int, float)) and not isinstance(n, bool):
        cnt = (f" · {int(n):,} مستند" if lang == "ar" else f" · {int(n):,} documents")
    state = ml.get("masterlogs")
    ml_bad = ml.get("rc") not in (0, None) or state in ("unreadable", "missing", "not_configured") or "error" in ml
    partial = mail.get("rc") == 10                    # complete pages imported, the cursor held: the next round goes on
    mail_bad = bool(plan.get("mail_asked")) and mail.get("due") and (
        mail.get("rc") not in (0, None, 10) or "error" in mail)
    if ml_bad:
        ml_row = "تعذّرت قراءة الملف، أبقيت البيانات السابقة" if lang == "ar" else "Could not be read, kept the previous data"
        if ml.get("rc") == "timeout":
            ml_row = "استغرقت وقتاً طويلاً، أبقيت البيانات السابقة" if lang == "ar" else "Took too long, kept the previous data"
    elif state == "reindexed":
        ml_row = ("تم التحديث" if lang == "ar" else "Updated") + cnt
    else:
        ml_row = ("لا تغيير" if lang == "ar" else "No change") + cnt
    lost, signed_out = 0, False
    if mail.get("due"):
        if mail_bad:
            mail_row = "فشل الجلب، سيُعاد تلقائياً لاحقاً" if lang == "ar" else "The fetch failed, it will retry by itself later"
            if mail.get("rc") == "timeout":
                mail_row = "استغرق وقتاً طويلاً، سيُعاد لاحقاً" if lang == "ar" else "The fetch took too long, it will retry later"
            if mail.get("rc") == 12:                  # mail.connector imap without a host / user / password (docs/MAIL_IMAP.md)
                mail_row = ("الاتصال بالبريد غير مكتمل الإعداد، راجع docs/MAIL_IMAP.md" if lang == "ar" else
                            "The mail connection is not set up yet (see docs/MAIL_IMAP.md)")
            if mail.get("rc") == 3:                   # scripts/dc_gmail_fetch.py: no subscription login
                signed_out = True
                mail_row = ("برنامج Claude غير مسجل الدخول على جهاز المكتب، شغّل claude auth login" if lang == "ar" else
                            "Claude is signed out on the office PC. It needs claude auth login")
            if mail.get("rc") == 11:                  # an empty answer the canary did not believe: nothing marked fresh
                mail_row = ("بدا البحث غير سليم، لم أعتبر البريد محدّثاً وسيُعاد لاحقاً" if lang == "ar" else
                            "The mailbox search looked wrong, mail was not marked up to date, it will retry later")
        else:
            k = mail.get("fetched_messages")
            k = int(k) if isinstance(k, (int, float)) and not isinstance(k, bool) else 0
            mail_row = (f"{k} رسالة جديدة" if k else "لا رسائل جديدة") if lang == "ar" else \
                (f"{k} new message{'s' * (k != 1)}" if k else "No new messages")
            if partial:
                mail_row = (f"{mail_row}، جلب جزئياً ويكمل في الجولة التالية" if lang == "ar" else
                            f"{mail_row}. Partly fetched, continues next round")
            lost = sum(int(mail[x]) for x in ("incomplete_threads", "bad_date_given_up")
                       if isinstance(mail.get(x), (int, float)) and not isinstance(mail.get(x), bool))
            if lost:                                  # never a silent skip: say how many could not be read
                mail_row += (f"، تعذّرت قراءة {lost} محادثة" if lang == "ar" else
                             f". {lost} thread{'s' * (lost != 1)} could not be read")
            skipped = int(mail.get("given_up") or 0)          # IMAP: single messages the server keeps refusing
            if skipped:
                lost += skipped
                mail_row += (f"، تعذّرت قراءة {skipped} رسالة" if lang == "ar" else
                             f". {skipped} message{'s' * (skipped != 1)} could not be read")
    else:
        age = plan.get("mail_age_min")
        nxt = plan.get("next_mail_at")
        if nxt is not None:
            mail_row = f"تخطّيت، التالي مسموح {_when(nxt, lang)}" if lang == "ar" else f"Skipped, next fetch allowed {_when(nxt, lang)}"
        elif age is not None:
            logs_only = plan.get("mode") == "logs"
            if lang == "ar":
                mail_row = ("لم يُطلب، " if logs_only else "تخطّيت، ") + f"آخر مزامنة {_ago(age, lang)}"
            else:
                mail_row = f"Not requested, synced {_ago(age, lang)}" if logs_only else f"Skipped, synced {_ago(age, lang)}"
        else:
            mail_row = "لم تُطلب" if lang == "ar" else "Not requested"
    bad = ml_bad or mail_bad or bool(lost)
    if lang == "ar":
        rows = [(HS.ICON_COUNT, "السجلات الرئيسية", ml_row), (HS.ICON_RETURNED, "البريد", mail_row),
                (HS.ICON_DATE, "آخر مزامنة", _when(now, lang))]
        head, foot = ("اكتملت المزامنة مع مشكلة" if bad else "اكتملت المزامنة"), \
            ("حاول مرة أخرى لاحقاً أو انتظر الجولة التلقائية" if bad else "البيانات تتحدّث تلقائياً كل ٣٠ دقيقة")
    else:
        rows = [(HS.ICON_COUNT, "MASTER LOGS", ml_row), (HS.ICON_RETURNED, "Mail", mail_row),
                (HS.ICON_DATE, "Last sync", _when(now, lang))]
        head, foot = ("Sync finished with a problem" if bad else "Sync complete"), \
            ("Please try again later, or wait for the automatic round" if bad
             else "The data also refreshes by itself every 30 minutes")
    if signed_out:
        foot = "سجّل الدخول على جهاز المكتب: claude auth login" if lang == "ar" else \
            "Sign in on the office PC, then send sync again"
    return HS.card("⚠️" if bad else "✅", head, rows, footer=foot)


def paused_card(lang: str) -> str:
    if lang == "ar":
        return HS.card("⏸️", "متوقف مؤقتاً", [(HS.ICON_NOTE, "ملاحظة", "البوت متوقف الآن فلم أبدأ المزامنة")],
                       footer="جرّب مرة أخرى بعد استئناف البوت")
    return HS.card("⏸️", "Paused", [(HS.ICON_NOTE, "Note", "The bot is paused, so I did not start a sync")],
                   footer="Try again once the bot is running again")


def failed_card(lang: str) -> str:
    """The round could not run at all (an unexpected error): what failed, nothing technical."""
    if lang == "ar":
        return HS.card("⚠️", "تعذّرت المزامنة", [(HS.ICON_NOTE, "ملاحظة", "حدثت مشكلة أثناء المزامنة ولم تتغيّر البيانات")],
                       footer="حاول مرة أخرى لاحقاً أو انتظر الجولة التلقائية")
    return HS.card("⚠️", "Sync failed", [(HS.ICON_NOTE, "Note", "Something went wrong during the sync, the data was not changed")],
                   footer="Please try again later, or wait for the automatic round")


# ---------------------------------------------------------------- rules
class SyncDesk:
    def __init__(self, cfg: dict, repo: Path | None = None, clock=time.time, log=lambda m: None, runner=None,
                 stop_file=None):
        raw = cfg.get("dc_sync") if isinstance(cfg.get("dc_sync"), dict) else {}
        self.cfg = cfg
        self.enabled = raw.get("on_demand", True) is not False
        self.age_min = _num(raw.get("ondemand_mail_age_minutes"), 30.0, 1.0)
        self.gap_min = _num(raw.get("ondemand_mail_gap_minutes"), 15.0, 1.0)
        self.repo = Path(repo) if repo else REPO
        self.clock, self.log, self.stop_file = clock, log, stop_file
        self.runner = runner            # tests: (force_mail, no_mail, now, extra) -> a round record
        self._lock = threading.Lock()
        self.poll_s = 1.0
        self.running = False
        self.threads: list = []

    def may(self, role, jid) -> bool:
        """Owners only: the owner / admin role, or a jid listed in approvals.owners."""
        from zevbot.roles import PRIVILEGED, normalize_role
        if normalize_role(role) in PRIVILEGED:
            return True
        try:
            from zevbot.approvals.settings import settings as approval_settings
            return bool(jid) and jid in (approval_settings(self.cfg).get("owners") or [])
        except Exception:
            return False

    # -- state
    @property
    def _file(self) -> Path:
        return self.repo / "state" / "dc_sync_ondemand.json"

    def _state(self) -> dict:
        return AS._load(self._file)

    def _now(self) -> _dt.datetime:
        return _dt.datetime.fromtimestamp(self.clock(), DUBAI)

    def mail_age_min(self, now: _dt.datetime) -> float | None:
        gi = (self.cfg.get("paths") or {}).get("gmail_index")
        last = AS.last_mail_sync(Path(resolve_repo_path(gi)) if gi else None)
        return max(0.0, (now - last).total_seconds() / 60) if last else None

    def next_mail_at(self, key: str, now: _dt.datetime) -> _dt.datetime | None:
        """None when a forced mail fetch is allowed now, else when the next one is (global and per admin)."""
        st = self._state()
        times = [AS._ts((st.get("by") or {}).get(key)), AS._ts(st.get("last_mail")),
                 AS._ts(AS._load(self.repo / "state" / "dc_autosync.json").get("last_attempt"))]
        gap = _dt.timedelta(minutes=self.gap_min)
        ok_at = max((t + gap for t in times if t is not None and t.tzinfo), default=None)
        return ok_at if ok_at is not None and ok_at > now else None

    def plan(self, mode: str, key: str, now: _dt.datetime) -> dict:
        """What this ask runs: {mode, force_mail, no_mail, mail_age_min, next_mail_at, mail_asked}."""
        age = self.mail_age_min(now)
        want = mode == "mail" or (mode == "auto" and (age is None or age >= self.age_min))
        nxt = self.next_mail_at(key, now) if want else None
        return {"mode": mode, "mail_age_min": age, "next_mail_at": nxt, "mail_asked": want,
                "force_mail": want and nxt is None, "no_mail": not (want and nxt is None)}

    def _record_mail(self, key: str, now: _dt.datetime) -> None:
        st = self._state()
        by = {k: v for k, v in (st.get("by") or {}).items()
              if (AS._ts(v) or now) + _dt.timedelta(hours=1) > now}
        by[key] = now.isoformat()
        st.update(last_mail=now.isoformat(), by=by)
        try:
            AS._save(self._file, st)
        except OSError:
            pass

    # -- run
    def claim(self) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
            return True

    def release(self) -> None:
        with self._lock:
            self.running = False

    def run(self, jid: str, mode: str, hid_key: str, send, lang: str, progress_s: float = 3.0) -> str:
        """The whole on-demand sync (called in a thread; the caller has claim()ed). send(text, suffix) sends one card.
        -> 'done' | 'failed' | 'busy' | 'stopped'. Never raises."""
        who = mask_id(jid)
        timer = None
        gate = threading.Lock()
        sent = {"progress": False, "final": False}
        try:
            now = self._now()
            plan = self.plan(mode, hid_key, now)

            def tell():
                with gate:
                    if sent["final"]:
                        return
                    sent["progress"] = True
                    try:
                        send(progress_card(lang, plan["force_mail"]), "start")
                    except Exception:
                        pass
            if progress_s <= 0:
                tell()
            else:
                timer = threading.Timer(progress_s, tell)
                timer.daemon = True
                timer.start()
            extra = {"trigger": "on_demand", "by": who, "mode": mode}
            try:
                if self.runner is not None:
                    rec = self.runner(plan["force_mail"], plan["no_mail"], now, extra)
                else:
                    rec = self._detached(plan, extra, now)         # the child logs its own line
            except Exception as e:                       # never a path or a trace to the chat or the log
                rec = {"ts": now.isoformat(timespec="seconds"), **extra, "error": type(e).__name__}
            if timer is not None:
                timer.cancel()
            skipped = rec.get("skipped")
            with gate:
                sent["final"] = True
            if self.runner is not None or rec.get("error"):
                AS.write_log(self.repo / "logs", rec)
            if skipped == "STOP_BOT":
                self.log(f"sync: stopped by the kill switch by={who}")
                try:
                    send(paused_card(lang), "paused")                # the outbox refuses it while the switch is on
                except Exception:
                    pass
                return "stopped"
            if skipped:
                self.log(f"sync: round already running by={who}")
                send(busy_card(lang), "busy")
                return "busy"
            if rec.get("error"):
                self.log(f"sync: failed {rec['error']} by={who}")
                send(failed_card(lang), "failed")
                return "failed"
            if (rec.get("mail") or {}).get("due"):
                self._record_mail(hid_key, self._now())
            self.log(f"sync: done by={who} mode={mode} mail={'yes' if (rec.get('mail') or {}).get('due') else 'no'}")
            send(result_card(rec, plan, lang, self._now()), "done")
            return "done"
        except Exception as e:
            self.log(f"sync: error {type(e).__name__} by={who}")
            try:
                send(failed_card(lang), "failed")
            except Exception:
                pass
            return "failed"
        finally:
            if timer is not None:
                timer.cancel()
            self.release()


    def _detached(self, plan: dict, extra: dict, now: _dt.datetime) -> dict:
        """The round as its OWN process (python -m zevbot.dc.autosync): the round lock then holds that process's PID, so a
        bot restart mid-round leaves a live lock owner (never a second fetch on the same index). The result comes back
        through a small file in state/; the child writes the dc_sync.log line itself."""
        import uuid
        sdir = self.repo / "state"
        sdir.mkdir(parents=True, exist_ok=True)
        for old in sdir.glob("dc_sync_result_*.json"):                 # leftovers of a bot that restarted mid-round
            try:
                if time.time() - old.stat().st_mtime > 86400:
                    old.unlink()
            except OSError:
                pass
        res = sdir / f"dc_sync_result_{uuid.uuid4().hex[:12]}.json"
        args = ["--repo", str(self.repo), "--result", str(res), "--trigger", extra["trigger"], "--by", extra["by"],
                "--mode", extra["mode"]]
        args += ["--force-mail"] if plan["force_mail"] else ["--no-mail"]
        proc = self.launcher(args)
        deadline = time.time() + AS.ROUND_BUDGET_S + 240
        try:
            while True:
                rec = AS._load(res) if res.exists() else {}
                if rec:
                    return rec
                if proc is not None and proc.poll() is not None:
                    rec = AS._load(res) if res.exists() else {}
                    return rec or {"ts": now.isoformat(timespec="seconds"), **extra, "error": "ChildExited"}
                if time.time() > deadline:
                    return {"ts": now.isoformat(timespec="seconds"), **extra, "error": "Timeout"}
                time.sleep(self.poll_s)
        finally:
            try:
                res.unlink()
            except OSError:
                pass

    def launcher(self, args: list):
        """Start the autosync round detached from this process (survives a bot restart). -> the Popen."""
        import subprocess
        import sys
        kw = {"creationflags": 0x00000008 | 0x00000200 | getattr(subprocess, "CREATE_NO_WINDOW", 0)}             if sys.platform == "win32" else {"start_new_session": True}
        return subprocess.Popen([sys.executable, "-m", "zevbot.dc.autosync"] + args, cwd=str(REPO), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)


def _num(v, default: float, lo: float) -> float:
    try:
        return max(lo, float(v))
    except (TypeError, ValueError):
        return default
