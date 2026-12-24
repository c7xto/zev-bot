"""Gate pass batch 2, part A: I9 material from delivery-note PDF tables, I4 plate from the vehicle registration card.
Synthetic PDFs / OCR lines only; one chat line per event, nothing new in the pass PDF but the plate and the material."""
from __future__ import annotations

import json
import unittest

import pymupdf

from zevbot.gatepass import builder, flow as F, pdfpages, rules
from tests.zevbot.flow_support import FlowCase
from tests.zevbot.helpers import OWNER

H = ["No", "Description", "Qty", "Unit"]


def table_pdf(header, rows, widths=(30, 220, 50, 50), top=60, extra_text="") -> bytes:
    """A one-page delivery note with ruled cells (so PyMuPDF's table finder sees a table)."""
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=700)
    page.insert_text((40, 40), "DELIVERY NOTE", fontsize=14)
    y = top
    for r in [header] + rows:
        x = 40
        for w, cell in zip(widths, r):
            page.draw_rect(pymupdf.Rect(x, y, x + w, y + 20), color=(0, 0, 0), width=0.6)
            if cell:
                page.insert_text((x + 3, y + 14), str(cell), fontsize=9)
            x += w
        y += 20
    if extra_text:
        page.insert_text((40, y + 30), extra_text, fontsize=10)
    data = doc.tobytes()
    doc.close()
    return data


def txt(rows):
    """Table rows as the one-line texts 'name quantity'."""
    return [" ".join(x for x in (r["name"], r["quantity"]) if x) for r in rows]


class TestRowsFromTable(unittest.TestCase):
    def test_description_qty_unit_rows(self):
        rows = [H, ["1", "Timber", "5", "pcs"], ["2", "Rebar 12mm", "2", "t"]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)), ["Timber 5 pcs", "Rebar 12mm 2 t"])

    def test_a_row_without_a_quantity_shows_the_item_only(self):
        rows = [H, ["1", "Timber", "", ""], ["2", "Cable drum", "TBC", "nos"], ["3", "Pipe", "0", "m"],
                ["4", "Sand", "1,200", "kg"], ["5", "Gravel", "2.5", "t"]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)),
                         ["Timber", "Cable drum", "Pipe", "Sand 1,200 kg", "Gravel 2.5 t"])

    def test_no_quantity_column_gives_items_only(self):
        self.assertEqual(txt(pdfpages.rows_from_table([["Item"], ["Timber"], ["Rebar"]])), ["Timber", "Rebar"])

    def test_total_serial_and_empty_rows_are_skipped(self):
        rows = [H, ["1", "Timber", "5", "pcs"], ["", "", "", ""], ["2", "7", "9", ""], ["", "Total", "5", ""]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)), ["Timber 5 pcs"])

    def test_header_may_come_after_a_title_row(self):
        rows = [["DELIVERY NOTE", "", "", ""], H, ["1", "Timber", "5", "pcs"]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)), ["Timber 5 pcs"])

    def test_arabic_headers_and_digits(self):
        rows = [["م", "البيان", "الكمية", "الوحدة"], ["1", "خشب", "٥", "قطعة"]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)), ["خشب 5 قطعة"])

    def test_no_description_column_is_not_a_delivery_table(self):
        self.assertEqual(txt(pdfpages.rows_from_table([["A", "B"], ["1", "2"]])), [])
        self.assertEqual(txt(pdfpages.rows_from_table([])), [])
        self.assertEqual(txt(pdfpages.rows_from_table(None)), [])

    def test_ragged_rows_and_none_cells(self):
        rows = [H, ["1", "Timber"], [None, "Rebar", None, None], ["3", "Sand", "4", None]]
        self.assertEqual(txt(pdfpages.rows_from_table(rows)), ["Timber", "Rebar", "Sand 4"])

    def test_long_cells_are_cut(self):
        rows = [H, ["1", "X" * 300, "5", "pcs"]]
        self.assertLessEqual(len(pdfpages.rows_from_table(rows)[0]["name"]), pdfpages.MAX_CELL)

    def test_row_cap(self):
        rows = [H] + [[str(i), f"Item {i}", "1", "pcs"] for i in range(200)]
        self.assertEqual(len(pdfpages.rows_from_table(rows)), pdfpages.MAX_TABLE_ROWS)


class TestTableItemsFromPdf(FlowCase):
    def write(self, data, name="dn.pdf"):
        p = self.tmp / name
        p.write_bytes(data)
        return p

    def test_a_real_ruled_table_is_read(self):
        p = self.write(table_pdf(H, [["1", "Timber", "5", "pcs"], ["2", "Rebar 12mm", "2", "t"]]))
        self.assertEqual(txt(pdfpages.table_items(p)), ["Timber 5 pcs", "Rebar 12mm 2 t"])

    def test_a_name_signature_block_is_not_the_material(self):
        """LESSONS: 'Name' was a description header: a person's name came out as the material."""
        p = self.write(table_pdf(["Name", "Signature"], [["Anwar Sample", ""]], widths=(150, 150)))
        self.assertEqual(pdfpages.table_items(p), [])

    def test_a_bare_details_header_is_not_a_delivery_table(self):
        self.assertEqual(pdfpages.rows_from_table([["Details", "Signature"], ["Anwar Sample", ""]]), [])

    def test_description_wins_over_an_item_code_column(self):
        got = pdfpages.rows_from_table([["Item", "Description", "Qty"], ["A-101", "Timber", "5"], ["A-102", "Rebar", "2"]])
        self.assertEqual(txt(got), ["Timber 5", "Rebar 2"])

    def test_only_the_first_matching_table_is_read(self):
        doc = pymupdf.open()
        page = doc.new_page(width=420, height=700)
        y = 40
        for tbl in ([["Description", "Qty"], ["Timber", "5"]], [["Description", "Qty"], ["Other site", "9"]]):
            for r in tbl:
                x = 40
                for cell in r:
                    page.draw_rect(pymupdf.Rect(x, y, x + 150, y + 20), color=(0, 0, 0), width=0.6)
                    page.insert_text((x + 3, y + 14), cell, fontsize=9)
                    x += 150
                y += 20
            y += 60
        p = self.write(doc.tobytes(), "two.pdf")
        doc.close()
        self.assertEqual(txt(pdfpages.table_items(p)), ["Timber 5"])

    def test_pdf_without_a_table_gives_nothing(self):
        doc = pymupdf.open()
        doc.new_page().insert_text((40, 60), "Steel Bars 5", fontsize=12)
        p = self.write(doc.tobytes(), "plain.pdf")
        doc.close()
        self.assertEqual(txt(pdfpages.table_items(p)), [])

    def test_unreadable_pdf_gives_nothing(self):
        self.assertEqual(txt(pdfpages.table_items(self.write(b"%PDF-1.4 broken", "bad.pdf"))), [])


class TestTableMaterial(unittest.TestCase):
    def test_up_to_six_lines_then_plus_n_more(self):
        rows = [f"Item {i} {i} pcs" for i in range(1, 10)]
        self.assertEqual(F.table_material(rows).split(chr(10)),
                         [f"Item {i} {i} pcs" for i in range(1, 7)] + ["+3 more"])

    def test_exactly_six_has_no_more_line(self):
        self.assertEqual(len(F.table_material([f"I{i}" for i in range(6)]).split(chr(10))), 6)

    def test_plus_n_more_is_not_numbered_nor_an_item(self):
        lines = rules.format_items(F._shown_rows([{"name": f"Timber {i}", "quantity": "1"} for i in range(1, 9)]))
        self.assertEqual(lines[-1], "+2 more")
        self.assertEqual(lines[0], "1) Timber 1: 1")
        self.assertEqual(len(lines), 7)

    def test_a_row_without_a_quantity_is_the_item_only_in_the_pass_line(self):
        rows = [{"name": "Cable drum", "quantity": "", "verbatim": True},
                {"name": "Timber", "quantity": "5 pcs", "verbatim": True}]
        self.assertEqual(rules.format_items(rows), ["1) Cable drum", "2) Timber: 5 pcs"])

    def test_a_name_ending_in_a_number_never_gains_a_quantity(self):
        """LESSONS: normalise_line read the trailing number of 'Rebar 12' as its quantity."""
        for name in ("Rebar 12", "Pipe 110", "Timber 2 x 4", "Plywood 18mm 12"):
            rows = [{"name": name, "quantity": x, "verbatim": True} for x in ("", "TBC", "0")]
            self.assertEqual(rules.format_items(rows[:1]), [name], name)
        got = pdfpages.rows_from_table([H, ["1", "Rebar 12", "", ""], ["2", "Pipe 110", "TBC", ""], ["3", "Timber 2 x 4", "0", ""]])
        self.assertEqual(rules.format_items(got), ["1) Rebar 12", "2) Pipe 110", "3) Timber 2 x 4"])

    def test_the_unit_is_kept_with_the_quantity(self):
        got = pdfpages.rows_from_table([H, ["1", "Timber", "5", "pcs"]])
        self.assertEqual(rules.format_items(got), ["Timber: 5 pcs"])


class TestMaterialLayout(unittest.TestCase):
    """The PDF material field must hold 6 lines + "+N more" (long names wrap) inside its box, with or without the photo."""

    def render(self, lines, photo=None):
        data = builder.material_exit_pdf({"pass_no": "GP-9", "date": "03/11/2026", "plate": "DUBAI 1", "driver_name": "T",
                                          "lines": lines, "reason": "FINISH", "page1_photo": photo}, {})
        return pymupdf.open(stream=data, filetype="pdf")

    def test_seven_lines_fit_the_material_box(self):
        lines = rules.format_items(F._shown_rows(
            [{"name": f"Galvanised steel scaffolding tube {i}.5m", "quantity": f"{i * 10} pcs"} for i in range(1, 10)]))
        with self.render(lines) as doc:
            top, bottom = builder.ROW_BODY
            words = doc[0].get_text("words")
            body = [w for w in words if top <= w[1] <= bottom and w[0] < builder.X[3]]
            self.assertTrue(any(w[4] == "more" for w in body), "the +N more line is in the field")
            for w in body:
                self.assertLessEqual(w[3], bottom + 0.5)
                self.assertGreaterEqual(w[1], top - 0.5)
                self.assertLessEqual(w[2], builder.X[3])
            self.assertEqual(len(doc), 2)
            sizes = {round(s["size"], 1) for b in doc[0].get_text("dict")["blocks"] if b.get("lines")
                     for ln in b["lines"] for s in ln["spans"] if top <= ln["bbox"][1] <= bottom and ln["bbox"][0] < builder.X[3]}
            self.assertGreaterEqual(min(sizes), 6.5, sizes)             # still legible at the gate


class TestTableInRequest(FlowCase):
    def register_plate(self, data, plate="90001"):
        probe = self.tmp / "probe"
        probe.mkdir(exist_ok=True)
        (probe / "x.pdf").write_bytes(data)
        page, _ = pdfpages.render(probe / "x.pdf", probe, f"x{len(list(probe.iterdir()))}")
        self.gp.ocr.register(probe / page[0], [(plate, 0.97)])

    def sidecar(self, n=4):
        return json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / f"TEST-{n}.json").read_text(encoding="utf-8"))

    def test_table_rows_become_the_material_no_question(self):
        data = table_pdf(H, [["1", "Timber", "5", "pcs"], ["2", "Rebar 12mm", "2", "t"], ["3", "Cable drum", "", ""]])
        self.register_plate(data)
        self.pdf(data)
        self.assertEqual(self.texts(), [PREPARING], "no material question: the table had it")
        items = self.sidecar()["items"]
        self.assertEqual(items, ["1) Timber: 5 pcs", "2) Rebar 12mm: 2 t", "3) Cable drum"])
        cap = [m for f, m in self.transcript() if f == "TEST-4.pdf"][0]
        self.assertIn("📦 Material:", cap)

    def test_nine_rows_show_six_and_plus_three_more(self):
        names = ["Timber", "Rebar", "Cable", "Sand", "Gravel", "Cement", "Paint", "Tiles", "Pipes"]
        rows = [[str(i), n, str(i), "pcs"] for i, n in enumerate(names, 1)]
        data = table_pdf(H, rows)
        self.register_plate(data)
        self.pdf(data)
        items = self.sidecar()["items"]
        self.assertEqual(len(items), 7)
        self.assertEqual(items[-1], "+3 more")
        self.assertEqual(items[0], "1) Timber: 1 pcs")

    def test_a_second_table_pdf_in_a_later_message_keeps_quantities_missing(self):
        """LESSONS: the structured rows were used only while material == table text; a second PDF broke the match."""
        rows = [["1", "Rebar 12", "", ""], ["2", "Timber 2 x 4", "TBC", ""]]
        data = table_pdf(H, rows)
        self.register_plate(data, plate="DUBAI A 77777")                  # an unregistered plate, read clearly: valid, the driver is asked
        self.pdf(data)
        self.assertEqual(head(self.texts()[-1]), HEAD_DRIVER)
        data2 = table_pdf(H, [["1", "Pipe 110", "", ""]])
        self.register_plate(data2, plate="DUBAI A 77777")
        self.pdf(data2)
        self.say("Alpha Tester")
        items = self.sidecar()["items"]
        self.assertEqual(items[:2], ["1) Rebar 12", "2) Timber 2 x 4"], items)
        self.assertTrue(all(":" not in i for i in items), items)

    def test_typed_material_beats_the_table(self):
        data = table_pdf(H, [["1", "Timber", "5", "pcs"]])
        self.register_plate(data)
        self.pdf(data, caption="gate pass, Wood 5 logs")
        self.assertEqual(self.sidecar()["items"], ["Wood 5 logs"])

    def test_pdf_with_text_but_no_table_keeps_the_old_120_char_material(self):
        doc = pymupdf.open()
        doc.new_page().insert_text((40, 60), "Steel Bars 5", fontsize=12)
        data = doc.tobytes()
        doc.close()
        self.register_plate(data)
        self.pdf(data)
        self.assertEqual(self.texts(), [PREPARING])
        self.assertIn("Steel Bars", self.sidecar()["items"][0])



# ---------------------------------------------------------------------------------------------------- I4
import datetime as _dt

from zevbot.gatepass import ocr
from tests.fixtures.gatepass_synthetic import TODAY, truck_photo
from tests.zevbot.gp_texts import HEAD_DRIVER, HEAD_PLATE_UNREAD, MATERIAL, PREPARING, head

TODAY_D = TODAY


def mulkiya(plate="90001", emirate="Dubai", expiry="15/05/2027", conf=0.95, extra=()):
    """The OCR lines of a synthetic vehicle registration card (label line, value line)."""
    rows = [("Vehicle Licence", conf), ("Traffic Plate No", conf), (plate, conf), ("Place of Issue", conf),
            (emirate, conf), ("Exp. Date", conf), (expiry, conf), ("Chassis No", conf), ("SYNTHETIC0000", conf)]
    return rows + list(extra)


def L(rows):
    return [{"text": t, "confidence": c, "box": [0, 0, 10, 10], "height": 10.0} for t, c in rows]


class TestPlateFromCard(unittest.TestCase):
    def read(self, rows, conf=0.85):
        return ocr.plate_from_card(L(rows), TODAY_D, conf)

    def test_plate_emirate_and_expiry(self):
        got = self.read(mulkiya())
        self.assertEqual(got["plate"], "DUBAI 90001")
        self.assertEqual(got["expiry"], _dt.date(2027, 5, 15))

    def test_label_and_value_on_one_line_and_arabic_digits(self):
        rows = [("Vehicle Licence", .95), ("Traffic Plate No: ٩٠٠٠١", .95), ("Place of issue SHARJAH", .95),
                ("Expiry Date 2027-05-15", .95)]
        got = self.read(rows)
        self.assertEqual((got["plate"], got["expiry"]), ("SHARJAH 90001", _dt.date(2027, 5, 15)))

    def test_low_confidence_line_never_counts(self):
        rows = mulkiya(conf=0.7)
        self.assertEqual(self.read(rows), {"reason": "low_confidence"})
        rows = mulkiya()
        rows[2] = ("90001", 0.6)                      # the number itself is a weak read
        self.assertEqual(self.read(rows)["reason"], "no_plate")

    def test_past_expiry_is_refused(self):
        self.assertEqual(self.read(mulkiya(expiry="08/11/2026"))["reason"], "expired_card")
        self.assertEqual(self.read(mulkiya(expiry="09/11/2026"))["plate"], "DUBAI 90001")    # today is not past

    def test_no_expiry_or_only_the_insurance_expiry_is_refused(self):
        rows = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")
        rows += [("Ins. Exp.", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")

    def test_two_emirates_on_the_card_give_a_plate_without_an_emirate(self):
        rows = mulkiya(extra=[("Dubai Police", .95), ("Sharjah", .95)])
        self.assertEqual(self.read(rows)["plate"], "90001")

    def test_a_weak_plate_line_never_takes_its_neighbours_value(self):
        """LESSONS: dropping weak lines first made 'Model 2019' the line right after the plate label."""
        rows = [("Vehicle Licence", .95), ("Traffic Plate No", .6), ("Model 2019", .95), ("Place of Issue", .95),
                ("Dubai", .95), ("Exp. Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_plate")
        rows[1], rows[2] = ("Traffic Plate No", .95), ("Model 2019", .95)       # a label line followed by a label line
        self.assertEqual(self.read(rows)["reason"], "no_plate")

    def test_an_insurance_block_with_a_policy_line_is_not_the_registration_expiry(self):
        base = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")]
        rows = base + [("Exp. Date", .6), ("08/11/2026", .95), ("Insurance", .95), ("Policy 123", .95),
                       ("Expiry Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")      # weak registration expiry: refused outright
        rows = base + [("Insurance", .95), ("Policy 123", .95), ("Expiry Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")      # insurance section only

    def test_a_policy_only_block_is_not_the_registration_expiry(self):
        """LESSONS: the label regexes held literal backspace bytes, so 'Policy' never matched."""
        from zevbot.gatepass import ocr as O
        self.assertTrue(O._POLICY.search("Policy 123"))
        self.assertTrue(O._REG_LABEL.search("Registration"))
        for rx in (O._POLICY, O._REG_LABEL):
            self.assertNotIn(chr(8), rx.pattern)
        base = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")]
        rows = base + [("Policy No", .95), ("P123", .95), ("Exp. Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")

    def test_a_weak_expiry_line_never_takes_the_next_date(self):
        rows = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")]
        rows += [("Exp. Date", .6), ("08/11/2026", .95), ("Insurance", .95), ("Exp. Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")                 # insurance block + weak expired date
        rows = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")] + [("Exp. Date", .6), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")                 # weak label, strong future date
        rows = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")] + [("Exp. Date", .95), ("15/05/2027", .6)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")                 # strong label, weak date

    def test_insurance_label_on_its_own_line_before_expiry_date_is_not_the_registration_expiry(self):
        rows = [r for r in mulkiya() if r[0] not in ("Exp. Date", "15/05/2027")]
        rows += [("Insurance", .95), ("Expiry Date", .95), ("15/05/2027", .95)]
        self.assertEqual(self.read(rows)["reason"], "no_expiry")
        rows += [("Registration", .95), ("Expiry Date", .95), ("16/05/2027", .95)]
        self.assertEqual(self.read(rows)["expiry"], _dt.date(2027, 5, 16))

    def test_no_plate_label_no_plate(self):
        self.assertEqual(self.read([("Vehicle Licence", .95), ("Exp. Date 15/05/2027", .95), ("90001", .95)])["reason"],
                         "no_plate")


class TestPlateFromCardFlow(FlowCase):
    def card(self, rows, caption="gate pass, Wood 5 logs"):
        """A photo of a card: the fake OCR reads `rows` from it (a mulkiya has no plate on a truck photo)."""
        self.ensure_mode(OWNER)
        self._photo += 1
        mid = f"C{self._photo}"
        path = self.tmp / "src" / f"card{self._photo}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        truck_photo(path, (1100 - 40 * self._photo, 800 - 30 * self._photo), sharp=True, seed=self._photo)
        self.gp.ocr.register(path, rows)
        self.mstub.add(mid, OWNER, path.read_bytes(), "image/jpeg", "image", f"image_{self._photo}.jpg")
        from tests.zevbot.helpers import event
        self.p.intake(event(chat=OWNER, mid=mid, media="image", content=caption, ts=self.clock.t - 1))
        self.clock.t += 1
        self.settle()

    def caption(self, n=4):
        return [m for f, m in self.transcript() if f == f"TEST-{n}.pdf"][0]

    def sidecar(self, n=4):
        return json.loads((self.gp.out_dir / self.model.sender_key(OWNER) / f"TEST-{n}.json").read_text(encoding="utf-8"))

    def test_card_plate_fills_the_plate_with_one_chat_line_no_question(self):
        self.card(mulkiya())
        self.assertEqual(self.texts(), [PREPARING])               # no plate question, nothing extra
        cap = self.caption()
        self.assertIn("🚚 Plate: *DUBAI-Z-90001*", cap)
        self.assertIn("🚚 Plate taken from the vehicle card: DUBAI Z 90001", cap)      # the note is in the chat caption
        self.assertEqual(len([t for t in self.texts()]), 1)
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_the_pass_pdf_only_gets_the_plate_not_the_note(self):
        self.card(mulkiya())
        pdf = self.gp.out_dir / self.model.sender_key(OWNER) / "TEST-4.pdf"
        with pymupdf.open(pdf) as d:
            text = " ".join(pg.get_text() for pg in d)
        self.assertNotIn("vehicle card", text.lower())
        self.assertNotIn("taken from", text.lower())
        self.assertEqual(self.sidecar()["plate"], "DUBAI-Z-90001")

    def test_an_expired_card_is_not_used_ask_for_the_plate(self):
        self.card(mulkiya(expiry="01/01/2026"))
        self.assertEqual([head(t) for t in self.texts()], ["Plate not readable"])
        self.assertIsNone(self.rec(4))

    def test_a_low_confidence_read_never_fills_the_plate(self):
        self.card(mulkiya(conf=0.7))
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)
        self.assertIsNone(self.rec(4))

    def test_a_card_plate_that_is_only_an_older_plate_is_not_used(self):
        self.card(mulkiya(plate="90009"))                  # KILO's previous plate: the registry says 90010 now
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)
        self.assertIsNone(self.rec(4))

    def test_a_plate_not_in_the_registry_is_a_new_vehicle_the_driver_is_asked(self):
        """19 Nov: the register is a hint. A confident card with a valid registration names the plate; nobody is on
        record for it, so the one question is the driver, and the card says it is a new vehicle."""
        self.card(mulkiya(plate="77777"))
        last = self.texts()[-1]
        self.assertEqual(head(last), HEAD_DRIVER)
        self.assertIn("*Plate:* DUBAI 77777", last)
        self.assertNotIn("not in the register", last)

    def test_a_plate_shared_by_two_drivers_is_not_used(self):
        """Two drivers hold DUBAI 90003 itself: the resolver says shared, so the card cannot pick one."""
        from zevbot.gatepass import service as S
        shared = {"status": "found", "driver_key": "a", "plate": "DUBAI-90003", "warnings": [], "evidence": [], "shared": True}
        svc = self.svc
        orig = S.resolve
        S.resolve = lambda *a, **k: shared
        try:
            got = svc._plate_from_vehicle_card([L(mulkiya(plate="90003"))], {})
        finally:
            S.resolve = orig
        self.assertIsNone(got)

    def test_no_emirate_and_two_registry_plates_with_that_number_is_not_used(self):
        self.card(mulkiya(plate="90003", emirate="UAE", extra=[("Dubai Police", .95), ("Sharjah", .95)]))
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)

    def test_a_truck_photo_plate_wins_over_the_card(self):
        self.card(mulkiya(plate="90002", emirate="Sharjah"), caption="")
        self.photo(plate_text="90001", caption="Wood 5 logs")
        cap = self.caption()
        self.assertIn("DUBAI-Z-90001", cap)
        self.assertNotIn("vehicle card", cap)

    def test_a_named_driver_and_a_card_plate_of_another_driver_is_a_question_never_the_register_plate(self):
        """Review 3 (H2): the named driver's register plate is no longer put on the pass silently when the photos clearly
        show ANOTHER driver's registered plate: one 'Plates do not match' question."""
        self.card(mulkiya(), caption="gate pass, Wood 5 logs, driver Bravo Sample")
        self.assertEqual(head(self.texts()[-1]), "Plates do not match")
        self.assertIn("*Register:* SHARJAH 7 90002", self.texts()[-1])
        self.assertIsNone(self.rec(4))

    def test_the_plate_note_survives_three_other_warnings(self):
        """engine._notes cuts at 3: the auto-filled plate's note must never be the one dropped."""
        from zevbot.approvals.engine import Engine
        rec = {"id": 4, "meta": {"notes": ["Cards are low resolution", "Licence flag one", "Licence flag two",
                                          "Plate taken from the vehicle card: DUBAI Z 90001"]}}
        eng = Engine.__new__(Engine)
        eng._licence_held = lambda r: False
        out = Engine._notes(eng, rec, "en")
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0], "🚚 Plate taken from the vehicle card: DUBAI Z 90001")

    def test_a_card_sent_after_the_plate_question_is_read_once_in_one_reply(self):
        self.card(mulkiya(conf=0.6))                                   # a blurry card: asked for the plate
        self.assertEqual(head(self.texts()[-1]), HEAD_PLATE_UNREAD)
        before = len(self.texts())
        self.card(mulkiya(plate="90001"), caption="")                  # the right card, no words
        self.assertEqual(len(self.texts()), before, "no second 'Preparing', no new question")
        self.assertIn("🚚 Plate taken from the vehicle card: DUBAI Z 90001", self.caption())
        self.assertEqual(self.rec(4)["state"], "AWAIT_PROCEED")

    def test_a_photo_that_is_not_a_card_after_the_plate_question_stays_silent(self):
        self.card(mulkiya(conf=0.6))
        before = list(self.transcript())
        self.card([("Delivery", .9)], caption="")
        self.assertEqual(list(self.transcript()), before)
        self.assertIsNone(self.rec(4))

    def test_the_requester_can_still_edit_the_plate(self):
        self.card(mulkiya())
        self.say("EDIT")
        self.say("SHARJAH 7 90002")
        self.assertEqual(self.sidecar(4)["plate"], "SHARJAH-7-90002")      # the same pass, revised (no new number)


if __name__ == "__main__":
    unittest.main()
