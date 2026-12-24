"""Audit 23 Dec, M13: a login-code card never reaches the chat model. Synthetic code and ids only."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from zevbot import codes as C
from zevbot import quotes as QU
from zevbot import responder as RSP
from zevbot.bridge import MESSAGE_COLUMNS, read_chat_tail

CHAT = "000000000001@s.whatsapp.net"


class CodeCardStaysOut(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "messages.db"
        cols = list(MESSAGE_COLUMNS) + [c for c in ("reply_to_message_id", "reply_to_sender_jid", "filename")
                                        if c not in MESSAGE_COLUMNS]
        con = sqlite3.connect(self.db)
        con.execute(f"CREATE TABLE messages ({', '.join(cols)})")

        def row(mid, text, mine, reply_to=""):
            v = {"id": mid, "chat_jid": CHAT, "content": text, "is_from_me": mine, "reply_to_message_id": reply_to,
                 "timestamp": "2026-12-01 10:00:00+04:00"}
            con.execute(f"INSERT INTO messages ({', '.join(v)}) VALUES ({', '.join('?' * len(v))})", list(v.values()))

        self.cards = [C.CodesDesk.card(C.Msg("1", "s", "no-reply@example.com", 1_800_000_000.0, ""), "918273", lang)
                      for lang in ("en", "ar")]
        row("Q1", "send me the example code", 0)
        row("B1", self.cards[0], 1)
        row("B2", self.cards[1], 1)
        row("B3", "An ordinary answer", 1)
        row("Q2", "what is this", 0, reply_to="B1")
        con.commit()
        con.close()

    def test_m13_the_chat_tail_the_model_reads_has_no_code_card(self):
        tail = read_chat_tail(self.db, CHAT, 12)
        self.assertFalse(any("918273" in str(e.get("content")) for e in tail))
        self.assertIn("An ordinary answer", [e.get("content") for e in tail])
        self.assertNotIn("918273", " ".join(RSP.bot_thread(tail, 1_796_104_800.0 + 30)))

    def test_m13_a_reply_that_quotes_the_code_card_carries_no_code(self):
        q = QU.quoted_message(self.db, CHAT, "Q2", now=1_796_104_800.0 + 30)
        self.assertIsNotNone(q)
        self.assertNotIn("918273", q["text"])
