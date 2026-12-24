"""Chat sets for the vision bench: grouping, truth matching by time + chat, local-sha lookup, paced re-download only on
request, counts-only output. Synthetic store, synthetic JPEGs; nothing real, no network."""
from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from bench import gatepass_chat_sets as C
from zevbot.bridge import BridgeError, MediaBlob

OWNER, SAMI, BOT = "100000000001@s.whatsapp.net", "100000000002@s.whatsapp.net", "100000000009@s.whatsapp.net"


def jpg_bytes(colour) -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(b, "JPEG")
    return b.getvalue()


class World:
    """store (messages.db), work folders, a sidecar, passes.json: one owner album of 2 images + 1 Sami image + 1 lone."""

    def __init__(self, root: Path, local_second=True):
        self.root = root
        self.imgs = [jpg_bytes((10, 10, 10)), jpg_bytes((20, 20, 20)), jpg_bytes((30, 30, 30)), jpg_bytes((40, 40, 40))]
        store = root / "bridge_data" / "store"
        store.mkdir(parents=True)
        con = sqlite3.connect(store / "messages.db")
        con.execute("CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT, timestamp TIMESTAMP, "
                    "is_from_me BOOLEAN, media_type TEXT, filename TEXT, file_sha256 BLOB)")
        rows = [("m1", OWNER, "2026-11-20 10:00:00+04:00", 0, self.imgs[0]), ("m2", OWNER, "2026-11-20 10:01:00+04:00", 0, self.imgs[1]),
                ("m3", SAMI, "2026-11-20 10:00:30+04:00", 0, self.imgs[2]), ("m4", OWNER, "2026-11-20 18:00:00+04:00", 0, self.imgs[3]),
                ("m5", OWNER, "2026-11-20 10:00:10+04:00", 1, self.imgs[0])]
        for mid, chat, ts, me, data in rows:
            con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                        (mid, chat, chat, "", ts, me, "image", "", hashlib.sha256(data).digest()))
        con.commit()
        con.close()
        self.work = root / "work"
        wd = root / "state" / "gatepass" / "work" / "reqA"
        wd.mkdir(parents=True)
        (wd / "a.jpg").write_bytes(self.imgs[0])                  # this folder holds the owner chat's photo
        if local_second:
            (wd / "b.jpg").write_bytes(self.imgs[1])
        dd = root / "state" / "gatepass" / "drafts" / "reqA"
        dd.mkdir(parents=True)
        (dd / "GP-1.json").write_text(json.dumps({"draft_id": "GP-1", "created": "2026-11-20T10:20:00+04:00",
                                                  "plate": "DUBAI-C-11111", "driver": "TEST PERSON", "items": ["Pipe: 2"]}))
        (dd / "GP-2.json").write_text(json.dumps({"draft_id": "GP-2", "created": "2026-11-20T23:00:00+04:00",
                                                  "plate": "DUBAI-C-22222", "driver": "", "items": []}))
        (root / "state" / "approvals").mkdir()
        (root / "state" / "approvals" / "passes.json").write_text(json.dumps({"passes": {"1": {
            "id": "1", "state": "DONE", "approved": {"re": {}}, "files": {"draft": "x/GP-1.pdf"}}}}))
        self.cfg = {"owner_jid": OWNER, "people": {SAMI: {"first_name": "Sami"}, BOT: {"first_name": "Other"}},
                    "paths": {"work_dir": str(self.work)}, "gatepass": {"work_dir": str(root / "state" / "gatepass" / "work")},
                    "bridge": {"host": "127.0.0.1", "port": 1}}
        self.store, self.state = store, root / "state"

    def build(self, **kw):
        return C.build(self.cfg, self.store, self.state, [self.state / "gatepass" / "work", self.store], **kw)


CARD = ("\U0001F4C4 Pass: *{label}*\n\U0001F69A Plate: *{plate}*\n\U0001F464 Driver: *{driver}*\n"
        "\U0001F4E6 Material:\n1) Pipe: 2\n2) Beam: 3\n\n\u2705 YES - send for approval\n\u274c NO - cancel")


def add_msgs(store: Path, rows):
    con = sqlite3.connect(store / "messages.db")
    for i, (chat, ts, me, content, fname, media) in enumerate(rows):
        con.execute("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?)",
                    (f"x{i}-{ts}", chat, chat, content, ts, me, media, fname, None))
    con.commit()
    con.close()


class FakeClient:
    def __init__(self, data, fail=False):
        self.data, self.calls, self.fail = data, [], fail

    def download_media(self, mid, chat, max_bytes):
        self.calls.append(mid)
        if self.fail:
            raise BridgeError("download_unreachable")
        return MediaBlob(self.data[mid], "image/jpeg", "image", "x.jpg")


class TestApprovedDrafts(unittest.TestCase):
    def card(self, n, plate="DUBAI-C-33333"):
        return CARD.format(label=f"GP-{n}", plate=plate, driver="SOME DRIVER")

    def test_card_is_parsed(self):
        c = C.parse_card(self.card(7))
        self.assertEqual((c["label"], c["plate"], c["driver"], c["items"]),
                         ("GP-7", "DUBAI-C-33333", "SOME DRIVER", ["Pipe: 2", "Beam: 3"]))
        self.assertIsNone(C.parse_card("hello there"))
        one = C.parse_card("Pass: *GP-8*\nPlate: *AJMAN-B-1*\nMaterial: *Excavator (Hyundai): 1*")
        self.assertEqual(one["items"], ["Excavator (Hyundai): 1"])

    def test_only_a_yes_after_the_card_makes_it_approved(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            add_msgs(w.store, [
                (SAMI, "2026-11-21 09:05:00+04:00", 1, self.card(5), "", "document"),
                (SAMI, "2026-11-21 09:06:00+04:00", 0, "YES 5", "", ""),
                (SAMI, "2026-11-21 11:05:00+04:00", 1, self.card(6, "DUBAI-C-44444"), "", "document"),     # no YES
                (OWNER, "2026-11-21 12:00:00+04:00", 1, self.card(9, "DUBAI-C-55555"), "", "document"),
                (OWNER, "2026-11-21 12:01:00+04:00", 0, "yes", "", ""),                                     # bare YES
                (OWNER, "2026-11-21 13:00:00+04:00", 1, self.card(10, "DUBAI-C-66666"), "", "document"),
                (OWNER, "2026-11-21 13:01:00+04:00", 0, "YES 99", "", ""),                                  # another number
                (OWNER, "2026-11-21 14:00:00+04:00", 1, "x", "Gate Pass TEST-4 - SHARJAH-55158 - Draft.pdf", "document"),
                (OWNER, "2026-11-21 14:02:00+04:00", 0, "YES", "", ""),                                     # file-name card
            ])
            got = C.approved_cards(w.store / "messages.db", [OWNER, SAMI])
        self.assertEqual(sorted(c["plate"] for c in got), ["DUBAI-C-33333", "DUBAI-C-55555", "SHARJAH-55158"])
        self.assertEqual([c["items"] for c in got if c["plate"] == "SHARJAH-55158"], [[]])     # plate only from a file name

    def test_a_yes_over_a_day_later_does_not_count(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            add_msgs(w.store, [(SAMI, "2026-11-21 09:05:00+04:00", 1, self.card(5), "", "document"),
                               (SAMI, "2026-11-23 09:06:00+04:00", 0, "YES", "", "")])
            self.assertEqual(C.approved_cards(w.store / "messages.db", [OWNER, SAMI]), [])

    def test_a_set_without_a_sidecar_gets_approved_draft_truth_and_its_own_tier(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            add_msgs(w.store, [(SAMI, "2026-11-20 10:10:00+04:00", 1, self.card(5), "", "document"),
                               (SAMI, "2026-11-20 10:11:00+04:00", 0, "YES 5", "", "")])
            (w.state / "gatepass" / "work" / "reqM").mkdir()
            (w.state / "gatepass" / "work" / "reqM" / "m.jpg").write_bytes(w.imgs[2])   # Sami's image is on this PC
            n = w.build()
            self.assertEqual((n["approved_cards"], n["approved_draft"], n["saved_sami"]), (1, 1, 1))
            dirs = list((w.state / "bench" / "gatepass" / "chats").iterdir())
            tiers = sorted(json.loads((d / "truth.json").read_text())["tier"] for d in dirs)
        self.assertEqual(tiers, ["approved_draft", "issued"])


class TestChatSets(unittest.TestCase):
    def test_targets_are_owner_and_sami_only(self):
        w = World(Path(tempfile.mkdtemp()))
        self.assertEqual(C.targets(w.cfg), {OWNER: "owner", SAMI: "sami"})

    def test_incoming_images_are_grouped_into_sets(self):
        w = World(Path(tempfile.mkdtemp()))
        rows = C.image_rows(w.store / "messages.db", [OWNER, SAMI])
        self.assertEqual(len(rows), 4)                          # the bot's own outgoing image is not a request
        sets = C.group_sets(rows)
        self.assertEqual(sorted(len(s) for s in sets), [1, 1, 2])

    def test_truth_by_time_and_chat_and_local_save(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            n = w.build()
            self.assertEqual((n["sets"], n["with_truth"], n["saved"], n["issued"]), (3, 1, 1, 1))
            self.assertEqual((n["sets_owner"], n["sets_sami"], n["saved_owner"], n["saved_sami"]), (2, 1, 1, 0))
            out = list((w.state / "bench" / "gatepass" / "chats").iterdir())
            self.assertEqual(len(out), 1)
            self.assertRegex(out[0].name, r"^[0-9a-f]{16}$")
            self.assertEqual(sorted(p.name for p in out[0].glob("*.jpg")), ["01.jpg", "02.jpg"])
            t = json.loads((out[0] / "truth.json").read_text())
            self.assertEqual((t["plate"], t["source"], t["tier"]), ("DUBAI-C-11111", "chat", "issued"))

    def test_the_bench_reads_the_saved_set_as_a_chat_case(self):
        from bench import gatepass_vision_bench as B
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            w.build()
            cases = B.extra_cases(w.state / "bench" / "gatepass" / "chats")
        self.assertEqual([c["tier"] for c in cases], ["chat"])
        self.assertEqual(cases[0]["truth"]["plate_number"], "11111")

    def test_missing_images_are_not_fetched_without_the_flag(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td), local_second=False)
            client = FakeClient({"m2": w.imgs[1]})
            n = w.build(client=client)
            self.assertEqual((n["saved"], n["skipped_missing"], n["downloaded"]), (0, 1, 0))
            self.assertEqual(client.calls, [])

    def test_redownload_is_paced_capped_and_only_for_a_set_with_truth(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td), local_second=False)
            client, slept = FakeClient({"m2": w.imgs[1]}), []
            n = w.build(client=client, redownload=True, sleep=slept.append, rand=lambda a, b: 7.0)
            self.assertEqual((n["saved"], n["downloaded"]), (1, 1))
            self.assertEqual(client.calls, ["m2"])              # the sami / lone sets (no truth) are never fetched
            self.assertEqual(slept, [])                         # one fetch: nothing to wait for
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td), local_second=False)
            (w.state / "gatepass" / "work" / "reqA" / "a.jpg").unlink()     # both missing: 2 fetches, one pause
            (w.state / "gatepass" / "work" / "reqB").mkdir()
            (w.state / "gatepass" / "work" / "reqB" / "x.jpg").write_bytes(w.imgs[0])   # keeps the folder -> chat mapping
            client, slept = FakeClient({"m1": w.imgs[0], "m2": w.imgs[1]}), []
            n = w.build(client=client, redownload=True, sleep=slept.append, rand=lambda a, b: 7.0, max_download=5)
            self.assertEqual(slept, [7.0] if n["downloaded"] == 2 else slept)
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td), local_second=False)
            client = FakeClient({"m2": w.imgs[1]})
            n = w.build(client=client, redownload=True, max_download=0)
            self.assertEqual((n["saved"], client.calls), (0, []))

    def test_a_failed_download_saves_nothing(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td), local_second=False)
            n = w.build(client=FakeClient({}, fail=True), redownload=True, sleep=lambda s: None)
            self.assertEqual((n["saved"], n["download_failed"]), (0, 1))
            self.assertFalse((w.state / "bench" / "gatepass" / "chats").exists())

    def test_no_target_chat_configured_gives_empty_counts(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            w.cfg = {**w.cfg, "owner_jid": "", "people": {BOT: {"first_name": "Other"}}}
            n = w.build()
            self.assertEqual((n["images"], n["sets"], n["saved"]), (0, 0, 0))
            self.assertTrue(all(v == 0 for v in n.values()))
            self.assertFalse((w.state / "bench").exists())

    def test_dry_run_writes_nothing_and_counts_are_numbers_only(self):
        with tempfile.TemporaryDirectory() as td:
            w = World(Path(td))
            n = w.build(write=False)
            self.assertEqual(n["saved"], 1)
            self.assertFalse((w.state / "bench").exists())
        self.assertTrue(all(isinstance(v, int) for v in n.values()))


if __name__ == "__main__":
    unittest.main()
