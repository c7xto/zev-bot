"""QA scenarios for a choice the chat model offers in free text (24 Nov, after the live "Which one should I send, 0003 or
0006?" exchange): the offered references become a numbered pick, a short reply resolves it, the card heading names none of
the candidates and a greeting is not an "Answer:" row.

Driven like bench/qa/chat_acts.py: the real Pilot of bench/qa/env.py, the chat model is the recording stub. Records:

  chat_pick_card     the offer card: neutral heading, no "Answer:" row for the greeting, house style
  chat_pick_reply    003 / 0003 / 3 / full reference / "the first" / "the second" serve that document, never the router's
                     "Gate pass or submittal status?" question, never the chat model
  chat_pick_nomatch  a number that is none of the two refs serves nothing
"""
from __future__ import annotations

import time

from bench.qa import detect as DT
from bench.qa.chat_acts import _bad, _says, _sample, _tags
from bench.qa.extra import _rec, _style
from zevbot import responder as RS

GATE_Q = ("Gate pass or", "تصريح بوابة")


def _num(key: str) -> str:
    return key.rsplit("-", 1)[-1]


def chat_pick(env, U, n: int = 6) -> list[dict]:
    out: list[dict] = []
    pairs = []
    for w, keys in _sample(U, n * 6, 31):
        if len(keys) >= 2:
            pairs.append((w, keys[:2]))
        if len(pairs) >= n:
            break
    saved = env.model.reply
    try:
        for i, (w, (k1, k2)) in enumerate(pairs):
            offer = (f"Doing fine, thanks!\n{k1} first {w} submittal.\n{k2} second {w} submittal.\n"
                     f"Which one should I send, {_num(k1)} or {_num(k2)}?")
            card = RS.style_card(offer, f"hi how are you, any news on the {w} submittals?")
            fnd = []
            if card.split("\n")[0].find(k1) >= 0 or card.split("\n")[0].find(k2) >= 0:
                fnd.append(_bad("choice_heading_names_candidate", DT.HIGH, "the heading names one of the candidates"))
            if "Answer:" in card:
                fnd.append(_bad("greeting_as_answer_row", DT.MEDIUM, "small talk laid out as an Answer row"))
            out.append(_rec(f"chat-pickcard-{i:03d}", "chat_pick_card", "chat_pick", "card", fnd, [card], _style([card], "chat"),
                            0.0, "owner"))
            replies = ((_num(k1), 1), (_num(k1).lstrip("0") or "0", 1), (k1, 1), ("the first", 1), ("the second", 2),
                       (_num(k2), 2), (k2, 2))
            for j, (text, which) in enumerate(replies):
                t0 = time.perf_counter()
                owner = env.new_sender("owner")
                env.model.reply = card
                a = _says(env, owner, "owner", f"hi how are you, any news on the {w} submittals?")
                fnd = _tags(a.texts)
                calls = len(a.model_calls) if hasattr(a.model_calls, "__len__") else int(bool(a.model_calls))
                r = _says(env, owner, "owner", text)
                texts = list(a.texts) + list(r.texts)
                if r.model_calls:
                    fnd.append(_bad("pick_to_chat", DT.HIGH, f"{text!r} reached the chat model"))
                if any(x.lstrip().startswith(GATE_Q) or "Gate pass or" in x for x in r.texts):
                    fnd.append(_bad("pick_got_router_question", DT.HIGH, f"{text!r} got the gate pass / submittal question"))
                if not r.files and DT.observed(r)["outcome"] not in ("not_yet", "not_found", "fetching", "still", "no_rev"):
                    fnd.append(_bad("pick_not_resolved", DT.HIGH, f"{text!r} did not resolve the pick"))
                out.append(_rec(f"chat-pickreply-{i:03d}-{j}", "chat_pick_reply", "chat_pick", text, fnd, texts,
                                _style(texts, "chat"), time.perf_counter() - t0, "owner"))
                del calls
            owner = env.new_sender("owner")
            env.model.reply = card
            _says(env, owner, "owner", f"hi how are you, any news on the {w} submittals?")
            r = _says(env, owner, "owner", "0" + "9" * 3)
            fnd = [_bad("nomatch_sent_a_file", DT.CRITICAL, "a number that is none of the refs sent a file")] if r.files else []
            out.append(_rec(f"chat-picknomatch-{i:03d}", "chat_pick_nomatch", "chat_pick", "9999", fnd, r.texts, [], 0.0, "owner"))
    finally:
        env.model.reply = saved
    return out
