"""Every message the approval flow sends, in one place so the owners can edit wording.

Rules (tests check them): messages to the CM / RE are short formal Arabic, "مهندس <first name>", no emoji,
no "يا", and always carry the pass number. Requester texts are English or Arabic per profile ('en'/'ar').
Owner notes are one line. English approver texts (APPROVER_EN) are used for anyone
whose language is not Arabic, except real CM / RE in live mode (formal Arabic unless configured otherwise). Placeholders: {n} pass number, {eng} "مهندس <first name>", {desc} plate/driver/
item, {role} CM/RE, {h} hours, {reason}, {state}, {ids}, {lines}.
"""
from __future__ import annotations

import re

# ---- to the CM / RE (Arabic, formal) -------------------------------------------------------------------------
APPROVER = {
    "ask": "السلام عليكم {eng}\nتصريح خروج رقم {n} للاعتماد{desc_ar}\nهل التصريح معتمد؟",
    "remind": "تذكير {eng}\nتصريح الخروج رقم {n} بانتظار اعتمادكم\nهل التصريح معتمد؟",
    "thanks": "شكراً {eng}، تم اعتماد التصريح رقم {n}.",
    "how_no": "{eng}، لرفض التصريح رقم {n} أرسل NO {n} فقط، وسأسألكم عن السبب.",
    "not_typed": "{eng}، لم تُحتسب الرسالة لأنها ليست مكتوبة منكم مباشرة. للتصريح رقم {n} يرجى كتابة OK {n} أو NO {n} مع السبب.",
    "why": "{eng}، ما سبب عدم اعتماد التصريح رقم {n}؟",
    "one_at_a_time": "{eng}، لم يتم رفض التصريح رقم {n} ولا غيره. أرسل تصريحاً واحداً في كل رسالة: {cmds}",
    "noted": "شكراً {eng}، تم تسجيل الرفض للتصريح رقم {n}.",
    "hint": "{eng}، للموافقة على التصريح رقم {n} يرجى الرد بكلمة OK فقط.",
    "pick": "{eng}، يوجد أكثر من تصريح بانتظار اعتمادكم:\n{lines}\nللموافقة يرجى الرد بكلمة OK مع رقم التصريح، مثل: OK {first}",
    "which": "{eng}، يوجد أكثر من تصريح بانتظار اعتمادكم، مثل التصريح رقم {first}:\n{lines}\nللرفض يرجى ذكر رقم التصريح والسبب.",
    "pick_one": "{eng}، التصريح رقم {first} بانتظار اعتمادكم:\n{lines}\nللموافقة يرجى الرد بكلمة OK مع رقم التصريح: OK {first}",
    "which_one": "{eng}، التصريح رقم {first} بانتظار اعتمادكم:\n{lines}\nللرفض يرجى ذكر رقم التصريح والسبب.",
    "all_failed": "{eng}، تعذر اعتماد التصريح رقم {n}، سيتم التواصل معكم.",
    "already_signed": "التصريح رقم {n} معتمد مسبقاً، شكراً {eng}.",
    "not_waiting": "{eng}، لا يوجد تصريح رقم {n} بانتظار اعتمادكم. للموافقة يرجى الرد بكلمة OK على رسالة التصريح.",
    "no_such": "{eng}، لا يوجد تصريح رقم {n} بانتظار اعتمادكم. للموافقة يرجى الرد بكلمة OK على رسالة التصريح.",
    "expired": "التصريح رقم {n} انتهت مدته ولم يعد بانتظار ردكم، شكراً {eng}.",
    "resend": "{eng}، يرجى إرسال الرد مرة أخرى مع رقم التصريح {n}.",
    "double_tap": "{eng}، موافقتكم على التصريح رقم {n} وصلت خلال {window} من اعتمادكم كمدير المشروع، فلم تُحتسب. "
                  "يرجى إرسال APPROVE (أو موافق) مرة أخرى للتوقيع كمهندس مقيم.",
    "before_ask": "{eng}، ردكم كُتب قبل وصول التصريح رقم {n} إليكم، فلم يُحتسب. للموافقة يرجى الرد بكلمة OK.",
    "reason_old": "{eng}، رسالتكم كُتبت قبل طلب سبب الرفض، فلم تُعتمد كسبب. يرجى إرسال سبب عدم اعتماد التصريح رقم {n}.",
}

# ---- the same, in English (test phase owners playing CM / RE, or anyone who writes English) ---------------
# One short line each, emoji first; {label} is the pass label (number prefix + number, e.g. TEST-4).
APPROVER_EN = {
    "ask": "📄 {label}{desc_ar}\n✅ APPROVE   ❌ REJECT {n} + reason",
    "remind": "⏰ {label} still waiting · ✅ APPROVE   ❌ REJECT {n} + reason",
    "thanks": "✅ {label} signed",
    "why": "❓ Reason for rejecting {label}?",
    "one_at_a_time": "❓ Nothing was rejected. One pass per message: {cmds}",
    "how_no": "❓ To reject {label}, send just NO {n}. I will ask for the reason.",
    "not_typed": "ℹ️ Not counted: only your own typed message counts. Type OK {n} or NO {n} + reason",
    "noted": "❌ {label} rejection recorded",
    "hint": "❓ To approve gate pass {n}, reply OK",
    "pick": "❓ Several passes waiting:\n{lines}\nReply OK and the pass number, e.g. OK {first}",
    "which": "❓ Several passes waiting:\n{lines}\nReply NO {first} + reason",
    "pick_one": "❓ Gate pass {first} is waiting:\n{lines}\nReply OK {first}",
    "which_one": "❓ Gate pass {first} is waiting:\n{lines}\nReply NO {first} + reason",
    "all_failed": "⚠️ {label} could not be signed. The owners will contact you.",
    "already_signed": "ℹ️ {label} is already signed",
    "not_waiting": "❓ No pending gate pass {n}. Reply OK to the gate pass message.",
    "no_such": "❓ No pending gate pass {n}. Reply OK to the gate pass message.",
    "expired": "⌛ {label} expired",
    "resend": "❓ Send your reply again with the number {n}",
    "double_tap": "ℹ️ Your APPROVE for {label} came within {window} of your CM approval, so it wasn't counted. "
                  "Send APPROVE again to sign as RE.",
    "before_ask": "ℹ️ Your reply was written before {label} reached you, so it wasn't counted. Reply APPROVE to sign.",
    "reason_old": "❓ That message was written before I asked, so it isn't the reason. Reason for rejecting {label}?",
}

# ---- to the requester: one short line each (the draft is a PDF with the stacked caption, see card()) -----
REQUESTER = {
    "en": {
        "which": "❓ Which pass? {ids}. Reply NO {first}",
        "pick": "❓ Several passes waiting: {ids}. Reply OK and the pass number, e.g. OK {first}",
        "which_one": "❓ {ids} is waiting. Reply NO {first}",
        "pick_one": "❓ {ids} is waiting. Reply OK {first}",
        "hint": "❓ To send {label}, reply OK (or EDIT to change it)",
        "how_no": "❓ To cancel {label}, send just NO {n}",
        "one_at_a_time": "❓ Nothing was cancelled. One pass per message: {cmds}",
        "not_typed": "ℹ️ Not counted: only your own typed message counts. Type OK {n} or NO {n}",
        "two_yes": "❓ Which one? {ids} and another question are waiting for a yes. Swipe-reply to the one you mean, or type OK {first} for the pass",
        "sent_cm": "📤 {label} sent to the CM",
        "cancelled": "❌ {label} cancelled",
        "cm_ok": "✍️ CM approved, now with the RE",
        "rejected": "❌ {label} rejected by {role}: {reason}",
        "already": "ℹ️ {label} is already {state}",
        "before_ready": "ℹ️ That message was sent before {label} was ready. Reply now if you still want to act on it.",
        "resend": "❓ Send your reply for {label} again",
        "double_tap": "ℹ️ Your APPROVE for {label} came within {window} of your CM approval, so it wasn't counted. "
                      "Send APPROVE again to sign as RE.",
        "no_such": "❓ No pending gate pass {n}. Reply OK to the gate pass message.",
        "changed": "⚠️ {label} changed after it was built. Not sent.",
        "unsafe": "⛔ {label} cannot be sent (file check failed). The owners are told.",
        "licence": "⚠️ {label}: licence expired. An owner must OVERRIDE {n}.",
        "licence_warn": "⚠️ {label}: licence expired",
        "cleared": "✅ {label}: owner allowed it. Reply YES to send it.",
        "remind": "⏰ {label} is waiting for your YES",
        "expired_proceed": "⌛ {label} expired: no YES within {h} h",
        "expired_wait": "⌛ {label} expired: no reply from the {role} within {h} h",
    },
    "ar": {
        "which": "❓ أي تصريح؟ {ids}. رد NO {first}",
        "pick": "❓ عدة تصاريح بانتظارك: {ids}. أرسل OK مع رقم التصريح، مثل: OK {first}",
        "which_one": "❓ {ids} بانتظارك. رد NO {first}",
        "pick_one": "❓ {ids} بانتظارك. أرسل OK {first}",
        "hint": "❓ لإرسال {label}، أرسل OK (أو EDIT للتعديل)",
        "how_no": "❓ لإلغاء {label}، أرسل NO {n} فقط",
        "one_at_a_time": "❓ لم يتم إلغاء شيء. أرسل تصريحاً واحداً في كل رسالة: {cmds}",
        "not_typed": "ℹ️ لم تُحتسب: فقط رسالتك المكتوبة تُحتسب. أرسل OK {n} أو NO {n}",
        "two_yes": "❓ أيّهما تقصد؟ {ids} وسؤال آخر بانتظار موافقتك. رد على الرسالة المقصودة، أو أرسل OK {first} للتصريح",
        "sent_cm": "📤 تم إرسال {label} إلى مدير المشروع",
        "cancelled": "❌ تم إلغاء {label}",
        "cm_ok": "✍️ وافق مدير المشروع، الآن عند المهندس المقيم",
        "rejected": "❌ {label} مرفوض من {role}: {reason}",
        "already": "ℹ️ {label} حالته: {state}",
        "before_ready": "ℹ️ هذه الرسالة أُرسلت قبل تجهيز {label}. إذا كنت ما زلت تريد ذلك، رد الآن.",
        "resend": "❓ أرسل ردك على {label} مرة أخرى",
        "double_tap": "ℹ️ موافقتك على {label} وصلت خلال {window} من موافقتك كمدير المشروع، فلم تُحتسب. "
                      "أرسل APPROVE (أو موافق) مرة أخرى للتوقيع كمهندس مقيم.",
        "no_such": "❓ لا يوجد تصريح رقم {n} بانتظارك. أرسل OK على رسالة التصريح.",
        "changed": "⚠️ {label} تغير بعد إنشائه. لم يتم الإرسال.",
        "unsafe": "⛔ لا يمكن إرسال {label} (فشل فحص الملف). تم إبلاغ الإدارة.",
        "licence": "⚠️ {label}: الرخصة منتهية. يلزم OVERRIDE {n} من المالك.",
        "licence_warn": "⚠️ {label}: الرخصة منتهية",
        "cleared": "✅ {label}: وافق المالك. رد YES للإرسال.",
        "remind": "⏰ {label} بانتظار ردك YES",
        "expired_proceed": "⌛ انتهت مدة {label}: لا رد YES خلال {h} ساعة",
        "expired_wait": "⌛ انتهت مدة {label}: لا رد من {role} خلال {h} ساعة",
    },
}

STATE_WORDS = {
    "en": {"AWAIT_PROCEED": "waiting for your YES", "AWAIT_CM": "with the CM", "AWAIT_RE": "with the RE",
           "DONE": "approved and signed", "REJECTED": "rejected", "CANCELLED": "cancelled", "EXPIRED": "expired"},
    "ar": {"AWAIT_PROCEED": "بانتظار موافقتك", "AWAIT_CM": "عند مدير المشروع", "AWAIT_RE": "عند المهندس المقيم",
           "DONE": "معتمد وموقع", "REJECTED": "مرفوض", "CANCELLED": "ملغى", "EXPIRED": "منتهي"},
}
ROLE_WORDS = {"en": {"cm": "CM", "re": "RE"}, "ar": {"cm": "مدير المشروع", "re": "المهندس المقيم"}}

# ---- to the owners (one line) --------------------------------------------------------------------------------
OWNER = {
    "waited": "Pass {n} has waited {h} h for the {role}.",
    "waited_proceed": "Pass {n} has waited {h} h for the requester's YES.",
    "expired": "Pass {n} expired after {h} h waiting for the {role}.",
    "rejected": "Pass {n} ({desc}) was rejected by the {role}: {reason}",
    "done": "Pass {n} is approved and signed by the CM and the RE: {desc}.",
    "licence": "Pass {n} has an expired vehicle licence and is held. Reply OVERRIDE {n} to allow it.",
    "override_ok": "Pass {n}: override recorded. The requester can now send it.",
    "override_bad": "Pass {n} is not held for an expired licence.",
    "approver_chat": "{role} sent a message that is not an approval reply: {snippet}",
    "unsafe": "Pass {n} was blocked: {why}.",
}


# ---- PDF captions ---------------------------------------------------------------------------------------
CARD_LABELS = {"en": ("📄 Pass", "🚚 Plate", "👤 Driver", "📦 Material"),
               "ar": ("📄 التصريح", "🚚 اللوحة", "👤 السائق", "📦 المواد")}
CARD_FOOTERS = {
    "en": {"created": ("✅ YES — send for approval", "✏️ EDIT — change material, plate or driver", "❌ NO {n} — cancel"),
           "ask": ("✅ APPROVE", "❌ REJECT {n} + reason")},
    "ar": {"created": ("✅ YES — إرسال للاعتماد", "✏️ EDIT — تعديل المواد أو اللوحة أو السائق", "❌ NO {n} — إلغاء"),
           "ask": ("✅ APPROVE — اعتماد", "❌ REJECT {n} + السبب")},
}
# the status line under the 4 stacked lines, per stage
CARD_STATUS = {
    "en": {"ask_cm": "🕐 Waiting for CM approval", "ask_re": "✍️ CM approved · waiting for RE",
           "done": "✅ Approved by CM and RE", "rejected": "❌ Rejected by {role}: {reason}"},
    "ar": {"ask_cm": "🕐 بانتظار اعتماد مدير المشروع", "ask_re": "✍️ وافق مدير المشروع · بانتظار المهندس المقيم",
           "done": "✅ تم الاعتماد من مدير المشروع والمهندس المقيم", "rejected": "❌ مرفوض من {role}: {reason}"},
}
FINAL_CAPTION = {"en": "✅ {label} approved", "ar": "✅ تم اعتماد {label}"}   # (old one-line form, kept for reference)
# the file name WhatsApp shows for each stage: 'Gate Pass TEST-4 - SHARJAH-55158 - Draft.pdf'
FILE_STAGES = {"draft": "Draft", "for_cm": "For CM", "for_re": "For RE", "final": "Approved"}
STATUS = {"en": {"head": "📋 Your passes", "none": "📋 No open passes", "line": "{label} · {desc} · {state} · {wait}"},
          "ar": {"head": "📋 تصاريحك", "none": "📋 لا توجد تصاريح مفتوحة", "line": "{label} · {desc} · {state} · {wait}"}}
LICENCE_NOTE = {"en": "⚠️ Licence expired: owner must OVERRIDE {n}", "ar": "⚠️ الرخصة منتهية: يلزم موافقة المالك OVERRIDE {n}"}
LICENCE_WARN_NOTE = {"en": "⚠️ Licence expired", "ar": "⚠️ الرخصة منتهية"}


def _bold(v) -> str:
    """WhatsApp bold; a '*' inside the value would end the bold early, so it is dropped."""
    v = str(v).replace("*", "").strip()
    return f"*{v}*" if v else ""


def card(lang: str, kind: str, label: str, n, plate="", driver="", item="", notes=(), role="", reason="") -> str:
    """Every pass caption uses the same stacked layout: Pass / Plate / Driver / Material (values in WhatsApp bold),
    then per stage:
      created   optional ⚠️ lines, a blank line, YES / EDIT / NO (the requester's draft)
      ask_cm    '🕐 Waiting for CM approval', blank, APPROVE / REJECT + reason (to the CM)
      ask_re    '✍️ CM approved · waiting for RE', blank, APPROVE / REJECT + reason (to the RE)
      done      '✅ Approved by CM and RE' (the requester's final)
      rejected  '❌ Rejected by <CM/RE>: <reason>'
    remind stays one line. 'ask' (no role) is ask_cm."""
    lang = lang if lang in CARD_LABELS else "en"
    if kind == "remind":
        desc = "".join(f" · {v}" for v in (plate, item) if v)
        return APPROVER_EN[kind].format(label=label, desc_ar=desc, n=n)
    kind = "ask_cm" if kind == "ask" else kind
    labels = CARD_LABELS[lang]
    items = [str(x).strip() for x in item if str(x).strip()] if isinstance(item, (list, tuple)) else []
    if len(items) == 1:
        item, items = items[0], []
    elif items:
        item = ""                                  # several items: EVERY one on its own line under the Material label
    lines = [f"{labels[0]}: {_bold(label)}"] + [f"{lab}: {_bold(v)}" for lab, v in zip(labels[1:], (plate, driver, item))
                                                if str(v or "").replace("*", "").strip()]
    if items:
        lines.append(f"{labels[3]}:")
        lines += [re.sub(r"^\d{1,2}\)\s*", "", x).replace("*", "") for x in items]
        lines[-len(items):] = [f"{i}) {x}" for i, x in enumerate(lines[-len(items):], 1)]
    if kind == "created":
        lines += [str(x) for x in notes or [] if str(x).strip()]
        footer = CARD_FOOTERS[lang]["created"]
        return "\n".join(lines) + "\n\n" + "\n".join(f.format(n=n) for f in footer)
    status = CARD_STATUS[lang][kind].format(role=role, reason=reason)
    if kind in ("ask_cm", "ask_re"):              # the document cross-check notes (🔎), for the approver only
        return "\n".join(lines + [str(x) for x in notes or [] if str(x).strip()] + [status]) + "\n\n" + "\n".join(f.format(n=n) for f in CARD_FOOTERS[lang]["ask"])
    return "\n".join(lines + [status])


def file_name(label: str, plate: str, stage: str) -> str:
    """'Gate Pass TEST-4 - SHARJAH-55158 - Draft.pdf': only letters, digits, space, '_', '.', '-' (what the
    outbox accepts; anything else, e.g. Arabic, becomes '_'); the plate part is left out when unknown."""
    from zevbot.outbox import sanitize_file_name
    parts = ["Gate Pass " + str(label or "").strip()] + ([str(plate).strip()] if str(plate or "").strip() else [])
    return sanitize_file_name(" - ".join(parts + [FILE_STAGES.get(stage, stage)]), "pdf")


def eng(first_name_ar: str) -> str:
    return ("مهندس " + (first_name_ar or "").strip()).strip()


def requester(lang: str, key: str, **kw) -> str:
    table = REQUESTER.get(lang) or REQUESTER["en"]
    kw.setdefault("label", kw.get("n", ""))
    return table[key].format(**kw)


def window(seconds: float, lang: str = "en") -> str:
    """The double-tap window in words: 'a minute', '30 seconds', '2 minutes' (Arabic: دقيقة / 30 ثانية / 2 دقائق)."""
    sec = int(round(float(seconds or 0)))
    if sec == 60:
        return "دقيقة" if lang == "ar" else "a minute"
    if sec % 60 == 0 and sec > 60:
        m = sec // 60
        return f"{m} دقائق" if lang == "ar" else f"{m} minutes"
    return f"{sec} ثانية" if lang == "ar" else f"{sec} seconds"


def approver(key: str, **kw) -> str:
    return APPROVER[key].format(**kw)


def approver_en(key: str, **kw) -> str:
    kw.pop("eng", None)
    kw.setdefault("label", kw.get("n", ""))
    kw.setdefault("desc_ar", "")
    return APPROVER_EN[key].format(**kw)


def owner(key: str, **kw) -> str:
    return OWNER[key].format(**kw)
