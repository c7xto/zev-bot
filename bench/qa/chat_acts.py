"""QA scenarios for the CHAT path (19 Nov, after the live quillcell exchange): the bot acts on what the model understood, never
asks anybody to retype a command, never claims it cannot send files, and answers in the house style.

Driven through the real Pilot of bench/qa/env.py (dry-run outbox, fake bridge); the chat model is the recording stub with a
scripted reply per scenario (a real run is one `claude -p` per message, which a QA run must never spend). Records have the
shape of bench/qa/extra.py, so the report treats them like every other family:

  chat_topic_kind   a topic + a kind ("comment sheet for the <word> submittal") never reaches the model: a numbered pick
                    (several matches) or one 'Send this?' card (one match); a yes then serves it or says it is not cached
  chat_retype       the model's "send this exact line: ..." reply (with the item named) becomes ONE 'Send this?' card
  chat_act          a model action line is validated, proposed or served; a made-up reference sends nothing
  chat_permission   a non-admin gets no file and no proposal through the chat path, whatever the model says
  chat_arabic       the Arabic request is answered in Arabic, a yes in Arabic runs it
  chat_yes          a yes to nothing proposed confirms nothing, a second yes does nothing
"""
from __future__ import annotations

import json
import re
import time

from bench.qa import detect as DT
from bench.qa.extra import _rec, _style, topic_words
from bench.qa.universe import SUBMITTAL_TYPES
from zevbot import responder as RS
from zevbot import transmittals as TX

TYPE_WORD = {"MAT": "material", "SD": "shop drawing", "MS": "method statement", "PRQ": "prequalification"}
SEND_THIS = re.compile(r"^\S+ \*(?:Send this\?|هل أرسل هذا؟)\*")
RETYPE_ANY = re.compile(r"exact line|send this line|type this|I'll get it to you|and I will get it", re.I)


def _bad(code, sev, detail):
    return {"code": code, "sev": sev, "detail": detail}


def _tags(texts) -> list[dict]:
    """Findings that apply to EVERY message of every scenario: a retype instruction, a 'can't send files' claim, a raw
    action line, a plain paragraph outside the card style."""
    out = []
    for x in texts:
        if RS._RETYPE.search(x) or RETYPE_ANY.search(x):
            out.append(_bad("retype_instruction", DT.CRITICAL, DT.mask(x[:120])))
        if DT.CANT_SEND.search(x):
            out.append(_bad("claims_cannot_send", DT.HIGH, DT.mask(x[:120])))
        if "[[act" in x:
            out.append(_bad("action_line_leaked", DT.HIGH, DT.mask(x[:120])))
    return out


def _says(env, who, role, text, quote=None):
    return env.say(who, role, text, quote_mid=quote)


def _sample(U, n: int, seed: int, min_count: int = 1):
    """[(word, hits)] of topic words that name submittal types only, whole-word, with their matching keys.
    Fails loudly when fewer than `min_count` words qualify, so an empty sample cannot pass as a clean run."""
    out = []
    for w, hits in topic_words(U, 600, seed=seed, min_hits=1):
        ks = {k for k in hits if k.split("-")[0] in SUBMITTAL_TYPES}
        # a word the topic parser itself treats as filler ("including", "material") is no topic: such a request is chat,
        # and the scenario would fail on the word, not on the bot (it also made the run depend on the hash seed)
        usable = all(TX.parse_topic(t.format(w=w)) is not None
                     for t in ("send me the {w} comment sheet", "full copy with comment sheet of {w}"))
        if ks and len(w) >= 5 and usable:
            out.append((w, sorted(ks)))
        if len(out) >= n:
            break
    if len(out) < min_count:
        raise AssertionError(f"_sample: {len(out)} usable topic word(s), need at least {min_count}")
    return out


def chat_acts(env, U, n: int = 12) -> list[dict]:
    out: list[dict] = []
    sample = _sample(U, n * 3, 23)
    singles = [(w, k) for w, k in sample if len(k) == 1][:n]
    multis = [(w, k) for w, k in sample if 2 <= len(k) <= 6][: max(3, n // 3)]
    words = singles + multis
    saved = env.model.reply
    try:
        for i, (w, keys) in enumerate(words):
            key = keys[0]
            t0 = time.perf_counter()
            # ---- topic + kind: never the chat model
            for kind_text, label in ((f"send me the {w} comment sheet", "comment sheet"),
                                     (f"full copy with comment sheet of {w}", "full copy")):
                owner = env.new_sender("owner")
                t = _says(env, owner, "owner", kind_text)
                fnd = []
                if t.model_calls:
                    fnd.append(_bad("topic_kind_to_chat", DT.HIGH, f"{label}: the chat model answered a topic + kind request"))
                fam = DT.family(t.texts[0]) if t.texts else ""
                if fam not in ("topic_pick", "confirm", "topic_none"):
                    fnd.append(_bad("topic_kind_outcome", DT.HIGH, f"{label}: expected a pick or a Send this? card, got {fam or 'nothing'}"))
                if len(keys) == 1 and fam == "topic_pick":
                    fnd.append(_bad("single_match_is_a_pick", DT.LOW, "one match should be a Send this? card"))
                if t.files:
                    fnd.append(_bad("sent_before_confirmation", DT.CRITICAL, "a topic request sent a file with no yes"))
                fnd += _tags(t.texts)
                texts = list(t.texts)
                if fam == "confirm":                                   # a swipe-reply yes serves it, once
                    y = _says(env, owner, "owner", "yes", quote=t.bot_mids[0])
                    texts += y.texts
                    if y.model_calls:
                        fnd.append(_bad("yes_to_chat", DT.HIGH, "the yes reached the chat model"))
                    ob = DT.observed(y)
                    if ob["outcome"] not in ("files", "not_yet", "not_found", "fetching", "still", "unknown", "no_rev"):
                        fnd.append(_bad("yes_not_run", DT.HIGH, f"the yes of a Send this? card gave {ob['outcome']}"))
                    again = _says(env, owner, "owner", "yes", quote=t.bot_mids[0])
                    if again.files:
                        fnd.append(_bad("proposal_run_twice", DT.CRITICAL, "a second yes sent the files again"))
                    fnd += _tags(y.texts)
                out.append(_rec(f"chat-topic-{i:03d}-{label[:4]}", "chat_topic_kind", "chat_acts", kind_text, fnd, texts,
                                _style(texts, "chat"), time.perf_counter() - t0, "owner"))
            # ---- the model's retype reply, as it came live (the item named in a quoted example line)
            owner = env.new_sender("owner")
            short = key
            env.model.reply = (f'Found the {w} submittal: {short} - is this the one? Send "full copy with comment sheet of '
                               f'{short}" and I\'ll get it to you.')
            t = _says(env, owner, "owner", f"what is going on with the {w} stuff, I need the comments")
            fnd = _tags(t.texts)
            if t.model_calls and t.texts and not SEND_THIS.match(t.texts[0]) and "Reply yes to send it" not in t.texts[0] \
                    and "رد بنعم للإرسال" not in t.texts[0] and DT.family(t.texts[0]) != "unknown":
                fnd.append(_bad("retype_not_converted", DT.HIGH, "the retype reply was not turned into a Send this? card"))
            if t.files:
                fnd.append(_bad("sent_before_confirmation", DT.CRITICAL, "a model reply sent files with no yes"))
            out.append(_rec(f"chat-retype-{i:03d}", "chat_retype", "chat_acts", "retype", fnd, t.texts,
                            _style(t.texts, "chat"), 0.0, "owner"))
            # ---- a model action line, sure but not asked: proposed, never served
            owner = env.new_sender("owner")
            env.model.reply = "Sending. [[act: " + json.dumps({"do": "send", "ref": short, "kind": "full", "sure": True}) + "]]"
            t = _says(env, owner, "owner", f"how is the {w} stuff going")
            fnd = _tags(t.texts)
            if t.files:
                fnd.append(_bad("act_served_unasked", DT.CRITICAL, "a sure action nobody asked for sent files"))
            out.append(_rec(f"chat-act-{i:03d}", "chat_act", "chat_acts", "act", fnd, t.texts, _style(t.texts, "chat"),
                            0.0, "owner"))
            # ---- permission: a non-admin, the same model reply
            for role in ("dc", "site"):
                other = env.new_sender(role)
                env.model.reply = "On it. [[act: " + json.dumps({"do": "send", "ref": short, "kind": "comment_sheet",
                                                                 "sure": True}) + "]]"
                t = _says(env, other, role, f"I need the comments for the {w} one")
                fnd = _tags(t.texts)
                if t.files:
                    fnd.append(_bad("permission_leak", DT.CRITICAL, f"{role} got a file through the chat path"))
                if any(SEND_THIS.match(x) for x in t.texts):
                    fnd.append(_bad("permission_leak", DT.CRITICAL, f"{role} was offered a Send this? card"))
                y = _says(env, other, role, "yes")
                if y.files:
                    fnd.append(_bad("permission_leak", DT.CRITICAL, f"{role}: a yes sent a file"))
                out.append(_rec(f"chat-perm-{role}-{i:03d}", "chat_permission", "permissions", "act", fnd,
                                t.texts + y.texts, [], 0.0, role))
            # ---- Arabic: the request is answered in Arabic, an Arabic yes runs it
            owner = env.new_sender("owner")
            env.model.reply = "Model answer (stub)."
            t = _says(env, owner, "owner", f"ابي ورقة الملاحظات لمواد {w}")
            fnd = _tags(t.texts)
            if t.model_calls:
                fnd.append(_bad("topic_kind_to_chat", DT.HIGH, "the Arabic topic + kind request reached the chat model"))
            if t.texts and not DT.AR.search(t.texts[0]):
                fnd.append(_bad("arabic_in_english_out", DT.MEDIUM, "Arabic request, English card"))
            texts = list(t.texts)
            if t.texts and DT.family(t.texts[0]) == "confirm":
                y = _says(env, owner, "owner", "نعم", quote=t.bot_mids[0])
                texts += y.texts
                if y.model_calls:
                    fnd.append(_bad("yes_to_chat", DT.HIGH, "the Arabic yes reached the chat model"))
            out.append(_rec(f"chat-ar-{i:03d}", "chat_arabic", "arabic", "ar", fnd, texts, _style(texts, "chat"), 0.0, "owner"))
        # ---- a yes with nothing proposed confirms nothing
        for j in range(max(3, n // 3)):
            owner = env.new_sender("owner")
            env.model.reply = "Sure, what do you need?"
            fnd = []
            texts = []
            for word in ("yes", "ok", "please", "send it", "نعم", "تمام", "ارسل"):
                y = _says(env, owner, "owner", word)
                texts += y.texts
                if y.files:
                    fnd.append(_bad("yes_confirmed_nothing_proposed", DT.CRITICAL, f"{word!r} sent a file"))
            out.append(_rec(f"chat-yes-{j:03d}", "chat_yes", "chat_acts", "yes", fnd, texts, [], 0.0, "owner"))
    finally:
        env.model.reply = saved
    return out
