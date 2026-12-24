"""The chat mode switch: `general` (a plain Claude chatbot) or `project` (the document control assistant).

Config key `chat.mode`:
  "general"  every message of an allowed sender goes straight to the owner's own Claude (the claude CLI on their
             subscription), as a short plain WhatsApp reply in the sender's language, with the chat history. No project
             persona, no lookup tools, no gate pass / document control / file / mail / HSE handlers.
  "project"  everything the bot did before this switch existed.

A missing key, a missing `chat` block or any other value means "project": a config written before the switch behaves
exactly as it always did. Only config.example.json says "general", so a fresh copy of it is a general chatbot.
All the safety gates (allowed senders, roles, pacing, rate limit, daily cap, kill switch, masking) are the same in
both modes: they live below this switch.
"""
from __future__ import annotations

GENERAL = "general"
PROJECT = "project"


def mode(cfg) -> str:
    chat = cfg.get("chat") if isinstance(cfg, dict) else None
    raw = chat.get("mode") if isinstance(chat, dict) else None
    return GENERAL if isinstance(raw, str) and raw.strip().lower() == GENERAL else PROJECT


def is_general(cfg) -> bool:
    return mode(cfg) == GENERAL
