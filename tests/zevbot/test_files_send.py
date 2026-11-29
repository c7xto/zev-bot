"""File sending: recipient classes, per-class file rules, folder/realpath checks, model file ids,
dry-run payload, uncertain delivery. Offline: loopback stub bridge, synthetic files and ids."""
from __future__ import annotations

import os
import unittest

from zevbot.outbox import file_settings, sanitize_file_name
from tests.zevbot.helpers import OWNER, SECOND, STRANGER, T0, FakeResponder, event
from tests.zevbot.test_media_support import PDF, MediaCase


class FileCase(MediaCase):
    def setUp(self):
        super().setUp()
        self.files_cfg = {"reply": {"extensions": ["pdf", "docx"], "max_bytes": 1000},
                          "approver": {"extensions": ["pdf", "docx"], "max_bytes": 1000, "recipients": [SECOND]},
                          "scheduled": {"extensions": ["docx"], "max_bytes": 1000, "recipients": [SECOND]}}

    def ob(self, live=True, **over):
        return self.outbox(self.mcfg(live=live, files=self.files_cfg, **over))

    def folder(self, recipient):
        d = self.out / self.state.hid(recipient)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def put(self, recipient, name, data=PDF):
        p = self.folder(recipient) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


class TestFileRules(FileCase):
    def test_settings(self):
        fs = file_settings(self.mcfg(files=self.files_cfg))
        self.assertEqual(fs["classes"]["approver"]["extensions"], frozenset({"pdf"}))  # hard PDF-only
        self.assertEqual(file_settings(self.mcfg(paths={"out_dir": "out"}))["reason"], "out_dir_inside_repo")
        self.assertEqual(file_settings(self.cfg())["reason"], "out_dir_missing")
        self.assertEqual(sanitize_file_name("../Gate pass: #12/../x", "PDF"), "Gate pass_ _12_._x.pdf")

    def test_live_reply_file_send_payload(self):
        ob = self.ob()
        f = self.put(OWNER, "Gate Pass 0012.pdf")
        item = ob.enqueue_file(OWNER, f, "file:k1", T0, klass="reply", origin="engine", caption="Draft pass")
        self.assertEqual(item["status"], "queued")
        done = ob.flush()
        self.assertEqual(done[0]["status"], "sent")
        self.assertEqual(len(self.mstub.sends), 1)
        body = self.mstub.sends[0]["body"]
        self.assertEqual(body, {"recipient": OWNER, "message": "Draft pass", "media_path": str(f.resolve())})
        self.assertIn("delivery_timeout_seconds=60", self.mstub.sends[0]["query"])

    def test_dry_run_records_masked_recipient_and_file_name_only(self):
        ob = self.ob(live=False)
        f = self.put(OWNER, "Report.pdf")
        ob.enqueue_file(OWNER, f, "file:d1", T0, klass="reply", origin="engine")
        ob.flush()
        rec = self.dry()[-1]
        self.assertEqual(rec["payload"], {"recipient": "***0001", "message": "", "media_path": "Report.pdf"})
        self.assertNotIn(str(self.out), str(rec))
        self.assertEqual(self.mstub.sends, [])

    def refuse(self, ob, recipient, path, klass="reply", origin="engine", key=None, caption=""):
        item = ob.enqueue_file(recipient, path, key or f"file:{os.urandom(4).hex()}", T0, klass=klass, origin=origin,
                               caption=caption)
        self.assertEqual(item["status"], "refused")
        return item["reason"]

    def test_refusals_make_zero_posts(self):
        ob = self.ob()
        ok = self.put(OWNER, "ok.pdf")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "tool.exe")), "extension_not_allowed")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "pack.zip")), "extension_not_allowed")
        self.assertEqual(self.refuse(ob, OWNER, self.put(SECOND, "theirs.pdf")), "outside_recipient_folder")
        stray = self.out / "loose.pdf"
        stray.write_bytes(PDF)
        self.assertEqual(self.refuse(ob, OWNER, stray), "outside_recipient_folder")
        self.assertEqual(self.refuse(ob, OWNER, self.folder(OWNER) / ".." / self.state.hid(SECOND) / "theirs.pdf"),
                         "dotdot_in_path")
        self.assertEqual(self.refuse(ob, OWNER, "ok.pdf"), "path_not_absolute")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "big.pdf", PDF + b"0" * 2000)), "file_too_large")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "empty.pdf", b"")), "file_empty")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "-bad$name.pdf")), "unsafe_file_name")
        self.assertEqual(self.refuse(ob, OWNER, self.folder(OWNER) / "missing.pdf"), "file_missing")
        self.assertEqual(self.refuse(ob, STRANGER, ok), "recipient_not_allowed")
        self.assertEqual(self.refuse(ob, OWNER, ok, klass="broadcast"), "class_unknown")
        self.assertEqual(self.refuse(ob, OWNER, ok, caption="x" * 5000), "caption_invalid")
        self.stop_file.write_text("stop")
        self.assertEqual(self.refuse(ob, OWNER, ok), "kill_switch")
        self.stop_file.unlink()
        self.assertEqual(ob.flush(), [])
        self.assertEqual(self.mstub.sends, [])

    def test_symlink_escape_refused(self):
        ob = self.ob()
        secret = self.tmp / "secret.pdf"
        secret.write_bytes(PDF)
        link = self.folder(OWNER) / "innocent.pdf"
        try:
            os.symlink(secret, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not permitted on this machine")
        self.assertEqual(self.refuse(ob, OWNER, link), "symlink_in_path")
        dlink = self.folder(OWNER) / "sub"
        os.symlink(self.tmp, dlink, target_is_directory=True)
        self.assertEqual(self.refuse(ob, OWNER, dlink / "secret.pdf"), "symlink_in_path")
        self.assertEqual(self.mstub.sends, [])

    @unittest.skipUnless(os.name == "nt", "Windows junction")
    def test_junction_escape_refused(self):
        import _winapi
        ob = self.ob()
        target = self.tmp / "elsewhere"
        target.mkdir()
        (target / "secret.pdf").write_bytes(PDF)
        _winapi.CreateJunction(str(target), str(self.folder(OWNER) / "j"))
        self.assertEqual(self.refuse(ob, OWNER, self.folder(OWNER) / "j" / "secret.pdf"), "symlink_in_path")
        self.assertEqual(self.mstub.sends, [])

    def test_recipient_classes(self):
        ob = self.ob()
        pdf2 = self.put(SECOND, "Pass 7.pdf")
        docx2 = self.put(SECOND, "Report.docx", b"PK\x03\x04docx")
        self.assertEqual(self.refuse(ob, SECOND, pdf2, klass="approver", origin="model"),
                         "class_origin_refused:approver")
        self.assertEqual(self.refuse(ob, SECOND, pdf2, klass="approver", origin="engine"),
                         "class_origin_refused:approver")
        self.assertEqual(self.refuse(ob, SECOND, docx2, klass="approver", origin="approvals"), "extension_not_allowed")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "p.pdf"), klass="approver", origin="approvals"),
                         "recipient_not_in_class:approver")
        self.assertEqual(self.refuse(ob, SECOND, docx2, klass="scheduled", origin="model"),
                         "class_origin_refused:scheduled")
        self.assertEqual(self.refuse(ob, OWNER, self.put(OWNER, "x.pdf"), klass="reply", origin="approvals"),
                         "class_origin_refused:reply")
        self.assertEqual(self.mstub.sends, [])
        self.assertEqual(ob.enqueue_file(SECOND, pdf2, "appr:1", T0, klass="approver", origin="approvals")["status"],
                         "queued")
        self.assertEqual(ob.enqueue_file(SECOND, docx2, "sched:1", T0, klass="scheduled", origin="scheduler")["status"],
                         "queued")
        self.assertEqual([d["status"] for d in ob.flush()], ["sent", "sent"])
        self.assertEqual(len(self.mstub.sends), 2)

    def test_uncertain_file_delivery_is_unknown_and_never_retried(self):
        ob = self.ob()
        f = self.put(OWNER, "Plan.pdf")
        self.mstub.send_status = 500
        ob.enqueue_file(OWNER, f, "file:u1", T0, klass="reply", origin="engine")
        self.assertEqual(ob.flush()[0]["status"], "unknown")
        self.assertEqual(ob.flush(), [])
        self.assertEqual(ob.enqueue_file(OWNER, f, "file:u1", T0, klass="reply", origin="engine")["reason"],
                         "duplicate_key")
        self.assertEqual(len(self.mstub.sends), 1)
        self.assertEqual(self.state.outbox_get("file:u1")["status"], "unknown")

    def test_file_changed_after_enqueue_is_rechecked_before_send(self):
        ob = self.ob()
        f = self.put(OWNER, "Draft.pdf")
        ob.enqueue_file(OWNER, f, "file:t1", T0, klass="reply", origin="engine")
        f.write_bytes(PDF + b"0" * 5000)
        self.assertEqual(ob.flush()[0]["reason"], "file_check:file_too_large")
        self.assertEqual(self.mstub.sends, [])


class TestModelFileRequests(FileCase):
    def test_model_can_only_name_a_file_id_from_its_own_job(self):
        cfg = self.mcfg(live=True, files=self.files_cfg)
        jid_holder = {}

        class ModelLike(FakeResponder):
            def answer(inner, sender_jid, text):
                inner.calls.append((sender_jid, text))
                jid = jid_holder["jid"]
                ids = list(p.files.list_files(OWNER, jid))
                return type(super(ModelLike, inner).answer(sender_jid, text))(
                    "ok", "Here is the draft. [[send_file:%s]] [[send_file:../../secret.pdf]] "
                          "[[send_file:C:/Windows/win.ini]]" % ids[0])

        p, ob = self.pilot(cfg, ModelLike())
        res = p.intake(event(mid="F1", content="send me the pass"))
        jid_holder["jid"] = res["job"]
        jobdir = p.files.job_dir(OWNER, res["job"])
        jobdir.mkdir(parents=True)
        (jobdir / "Gate Pass 0001.pdf").write_bytes(PDF)
        other = p.files.job_dir(OWNER, res["job"] + 99)
        other.mkdir(parents=True)
        (other / "Other.pdf").write_bytes(PDF)
        out = p.run_ready()[res["job"]]
        self.assertEqual([f["reason"] or f["status"] for f in out["files"]],
                         ["queued", "file_id_invalid", "file_id_invalid"])
        bodies = [s["body"] for s in self.mstub.sends]
        self.assertEqual([b.get("media_path", "").endswith("Gate Pass 0001.pdf") for b in bodies], [True, False])
        self.assertEqual({b["recipient"] for b in bodies}, {OWNER})
        self.assertEqual(bodies[1]["message"], "Here is the draft.")  # directives stripped from the text

    def test_request_function_refuses_paths_and_foreign_ids(self):
        p, ob = self.pilot(self.mcfg(live=True, files=self.files_cfg), FakeResponder())
        jobdir = p.files.job_dir(OWNER, 5)
        jobdir.mkdir(parents=True)
        (jobdir / "A.pdf").write_bytes(PDF)
        fid = next(iter(p.files.list_files(OWNER, 5)))
        for bad in (str(jobdir / "A.pdf"), "../A.pdf", fid.upper(), fid + "0", None, 123):
            self.assertEqual(p.files.request_reply_file(ob, OWNER, 5, bad, T0)["reason"], "file_id_invalid")
        self.assertEqual(p.files.request_reply_file(ob, OWNER, 6, fid, T0)["reason"], "file_id_unknown")
        self.assertEqual(p.files.request_reply_file(ob, SECOND, 5, fid, T0)["reason"], "file_id_unknown")
        self.assertEqual(self.mstub.sends, [])
        self.assertEqual(p.files.request_reply_file(ob, OWNER, 5, fid, T0)["status"], "queued")


if __name__ == "__main__":
    unittest.main()
