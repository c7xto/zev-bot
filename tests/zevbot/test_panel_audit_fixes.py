"""Audit 23 Dec 2026, M25-M27: true limit defaults, and no rights left with a replaced approver or an old number."""
import json
import unittest
from pathlib import Path

from zevbot.approvals.settings import settings as approval_settings
from zevbot.config import DEFAULTS
from zevbot.panel import settingsdef as SD
from zevbot.panel.configsvc import ConfigError
from tests.zevbot.test_panel_config import OWNER_A, OWNER_B, SITE, TempConfig

NEW = "971500000077@s.whatsapp.net"


class Fixture(TempConfig):
    def change(self, fn):
        cfg = self.cfg()
        fn(cfg)
        self.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")


class LimitDefaults(Fixture):
    def test_the_form_shows_the_limits_the_bot_really_uses(self):
        self.change(lambda c: (c.pop("rate_limit"), c.pop("daily_cap")))
        v = self.svc.settings_view()
        self.assertEqual((v["rate_max"], v["rate_window_s"], v["daily_cap"]),
                         (DEFAULTS["rate_limit"]["max"], DEFAULTS["rate_limit"]["window_s"], DEFAULTS["daily_cap"]))

    def test_every_sending_setting_has_the_bots_own_default(self):
        for s in SD.SETTINGS:
            if s.key.startswith("rate_limit.") or s.key in ("daily_cap", "send_pacing_s"):
                self.assertEqual(s.default, SD.get_path(DEFAULTS, s.key), s.key)


class ReplacedApprover(Fixture):
    def setUp(self):
        super().setUp()
        self.change(lambda c: c["approvals"].update(mode="live", approvers={
            "cm": {"jids": [OWNER_A], "name": "Old Name", "first_name_ar": "x", "signature_file": "old.png"},
            "re": {"jids": [OWNER_B], "name": "Engineer", "first_name_ar": "", "signature_file": "re.png"}}))

    def test_the_old_approver_keeps_nothing(self):
        self.svc.set_approver("cm", SITE.split("@")[0].join(("+", "")), "CHANGE", "w")
        s = approval_settings(self.cfg())["approvers"]
        self.assertEqual(s["cm"], {"jids": [SITE], "name": "Store", "first_name_ar": "", "signature_file": ""})
        self.assertEqual((s["re"]["jids"], s["re"]["signature_file"]), ([OWNER_B], "re.png"))
        self.assertEqual(self.svc.approvals_view()["unsigned"], ["CM"])

    def test_saving_the_same_person_again_keeps_the_signature(self):
        self.svc.set_approver("cm", "+" + OWNER_A.split("@")[0], "CHANGE", "w")
        s = approval_settings(self.cfg())["approvers"]["cm"]
        self.assertEqual((s["jids"], s["name"], s["signature_file"]), ([OWNER_A], "Old Name", "old.png"))
        self.assertEqual(self.svc.approvals_view()["unsigned"], [])

    def approvers(self, which="cm", **entry):
        def f(c):
            c["approvals"]["approvers"][which].update(entry)
        self.change(f)

    def set_cm(self, jid):
        self.svc.set_approver("cm", "+" + jid.split("@")[0], "CHANGE", "w")
        return approval_settings(self.cfg())["approvers"]["cm"]

    def test_a_signature_never_goes_to_the_number_already_set(self):
        self.change(lambda c: c["approvals"].update(cm_jid=SITE))            # the signature entry is still OWNER_A's
        cm = self.set_cm(SITE)
        self.assertEqual((cm["jids"], cm["name"], cm["signature_file"]), ([SITE], "Store", ""))

    def test_the_signature_owner_keeps_it_when_the_active_number_was_empty(self):
        self.change(lambda c: c["approvals"].update(cm_jid=""))
        cm = self.set_cm(OWNER_A)
        self.assertEqual((cm["jids"], cm["signature_file"]), ([OWNER_A], "old.png"))

    def test_an_entry_without_numbers_belongs_to_the_active_one(self):
        self.approvers(jids=[])
        self.change(lambda c: c["approvals"].update(cm_jid=OWNER_A))
        self.assertEqual(self.set_cm(OWNER_A)["signature_file"], "old.png")
        self.approvers(jids=[])
        self.assertEqual(self.set_cm(SITE)["signature_file"], "")

    def test_a_second_person_on_a_shared_entry_does_not_get_the_signature(self):
        self.approvers(jids=[OWNER_A, OWNER_B])
        self.change(lambda c: c["approvals"].update(cm_jid=OWNER_A))
        self.assertEqual(self.set_cm(OWNER_B)["signature_file"], "")

    def test_the_active_person_on_a_shared_entry_does_not_get_the_signature_either(self):
        self.approvers(jids=[OWNER_A, OWNER_B])                             # the signature may be OWNER_A's
        self.change(lambda c: c["approvals"].update(cm_jid=OWNER_B))
        self.assertEqual(self.set_cm(OWNER_B)["signature_file"], "")

    def leaves(self, act):
        """OWNER_B signed as CM, SITE is the active CM now; OWNER_B leaves, then SITE is saved again."""
        self.approvers(jids=[OWNER_B], name="Leaver", signature_file="b.png")
        self.change(lambda c: c["approvals"].update(cm_jid=SITE, re_jid=OWNER_A))
        act()
        self.assertEqual(approval_settings(self.cfg())["approvers"]["cm"]["signature_file"], "")
        self.assertEqual(self.svc.approvals_view()["unsigned"][0], "CM")
        self.assertEqual(self.set_cm(SITE), {"jids": [SITE], "name": "Store", "first_name_ar": "", "signature_file": ""})

    def test_a_removed_persons_signature_goes_to_nobody(self):
        self.leaves(lambda: self.svc.remove_person(self.pid_of(OWNER_B), "w"))

    def test_a_demoted_persons_signature_goes_to_nobody(self):
        self.leaves(lambda: self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "dc", "English", "w"))


class OldNumber(Fixture):
    def setUp(self):
        super().setUp()

        def f(c):
            c["approvals"].update(cm_jid=OWNER_A, re_jid=OWNER_A, owners=[OWNER_A, OWNER_B])
            c["files"] = {"approver": {"recipients": [OWNER_A, OWNER_B]}}
        self.change(f)

    def lists(self):
        c = self.cfg()
        return c["approvals"]["owners"], c["files"]["approver"]["recipients"]

    def test_a_changed_number_moves_the_rights(self):
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "+971500000077", "owner", "English", "w")
        self.assertEqual(self.lists(), ([OWNER_A, NEW], [OWNER_A, NEW]))

    def test_a_removed_admin_keeps_no_rights(self):
        self.svc.remove_person(self.pid_of(OWNER_B), "w")
        self.assertEqual(self.lists(), ([OWNER_A], [OWNER_A]))

    def test_an_admin_who_becomes_site_staff_keeps_no_approval_rights(self):
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "site", "English", "w")
        self.assertEqual(self.lists(), ([OWNER_A], [OWNER_A, OWNER_B]))      # file cards may go to non-admins too

    def test_a_new_name_alone_changes_no_rights(self):
        self.svc.edit_person(self.pid_of(OWNER_B), "Renamed", "", "owner", "English", "w")
        self.assertEqual(self.lists(), ([OWNER_A, OWNER_B], [OWNER_A, OWNER_B]))

    def test_a_demoted_admin_is_no_approver_either(self):
        self.change(lambda c: c["approvals"].update(approvers={"cm": {"jids": [OWNER_A, OWNER_B]}, "re": {"jids": [OWNER_B]}}))
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "site", "English", "w")
        ap = self.cfg()["approvals"]["approvers"]
        self.assertEqual((ap["cm"]["jids"], ap["re"]), ([OWNER_A], {}))

    def test_an_admin_who_becomes_only_an_approver_is_no_approval_owner(self):
        self.change(lambda c: c["approvals"].update(cm_jid=OWNER_B, approvers={"cm": {"jids": [OWNER_B]}}))
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "approver", "English", "w")
        ap = self.cfg()["approvals"]
        self.assertEqual((ap["owners"], ap["approvers"]["cm"]["jids"]), ([OWNER_A], [OWNER_B]))

    def test_the_active_cm_cannot_be_demoted(self):
        self.change(lambda c: c["approvals"].update(cm_jid=OWNER_B))
        before = self.cfg()
        with self.assertRaises(ConfigError):
            self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "site", "English", "w")
        self.assertEqual(self.cfg(), before)
        self.svc.edit_person(self.pid_of(OWNER_B), "Renamed", "", "owner", "English", "w")      # the rest stays editable

    def test_a_site_person_who_is_the_cm_stays_editable(self):
        self.change(lambda c: c["approvals"].update(cm_jid=SITE, approvers={"cm": {"jids": [SITE]}}))
        self.svc.edit_person(self.pid_of(SITE), "Storekeeper", "", "site", "English", "w")
        self.assertEqual(self.cfg()["approvals"]["approvers"]["cm"]["jids"], [SITE])

    def leftover(self, c):
        c["approvals"].update(owners=[OWNER_A, OWNER_B, NEW], approvers={"cm": {"jids": [OWNER_A, NEW]}, "re": {"jids": []}})

    def test_a_new_person_inherits_nothing_from_an_old_number(self):
        self.change(self.leftover)
        self.svc.add_person("New", "+971500000077", "site", "English", "w")
        ap = self.cfg()["approvals"]
        self.assertEqual((ap["owners"], ap["approvers"]["cm"]["jids"]), ([OWNER_A, OWNER_B], [OWNER_A]))

    def test_a_changed_number_inherits_nothing_from_an_old_one(self):
        self.change(self.leftover)
        self.svc.edit_person(self.pid_of(SITE), "Store", "+971500000077", "site", "English", "w")
        ap = self.cfg()["approvals"]
        self.assertEqual((ap["owners"], ap["approvers"]["cm"]["jids"]), ([OWNER_A, OWNER_B], [OWNER_A]))

    def test_the_active_cm_can_be_added_as_a_person(self):
        self.change(lambda c: (self.leftover(c), c["approvals"].update(cm_jid=NEW)))
        self.svc.add_person("New", "+971500000077", "approver", "English", "w")
        self.assertIn(NEW, self.cfg()["approvals"]["approvers"]["cm"]["jids"])

    def test_a_demoted_main_owner_hands_over(self):
        self.change(lambda c: (c.update(owner_jid=OWNER_B)))
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "site", "English", "w")
        self.assertEqual(self.cfg()["owner_jid"], OWNER_A)

    def test_saving_without_a_language_writes_none(self):
        self.change(lambda c: c["people"][OWNER_B].pop("language", None))
        self.svc.edit_person(self.pid_of(OWNER_B), "OwnerTwo", "", "owner", "", "w")
        self.assertNotIn("language", self.cfg()["people"][OWNER_B])
        js = (Path(SD.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('p && p.language ? p.language : "English"', js)


if __name__ == "__main__":
    unittest.main()
