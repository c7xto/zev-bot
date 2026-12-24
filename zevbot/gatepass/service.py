"""Gate pass engine: structured request -> UNSIGNED draft PDF + a short WhatsApp display. Never sends.

prepare() : Material Exit Pass (or a Gate Access Pass when the words say so and nothing is leaving)
access_prepare() : Gate Access Pass
status() : the requester's recent drafts

The requester is a keyed hash (32 hex) set by trusted code, never taken from message text. Photo ids
come from the job's own attachment list and resolve only inside <work_dir>/<requester key>/. Drafts go to
<out_dir>/<requester key>/<draft id>.pdf (+ .json metadata), written atomically; file names carry no
personal data beyond the pass number. No signature image is ever loaded.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import re
import time
from pathlib import Path

from zevbot.dc.cutoff import DUBAI
from zevbot.gatepass import builder, docread, drivername, listread, ocr, plateread, rules, smartread
from zevbot.gatepass.ledger import Ledger, LedgerError, atomic_write_bytes
from zevbot.gatepass.registry import FACES, Registry, RegistryError, load_from_settings
from zevbot.gatepass.resolve import Plate, closest_plates, compare, name_match, norm_name, parse_plate, resolve
from zevbot.gatepass.settings import ConfigError, path, settings

KEY_RE = re.compile(r"[0-9a-f]{32}")
PHOTO_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
PHOTO_EXTS = (".jpg", ".jpeg", ".png", ".webp")
MAX_PHOTOS, MAX_ITEMS, MAX_TEXT = 16, 30, 200
DRAFT_RE = re.compile(r"[A-Za-z]{0,6}-?\d{1,9}")
FACE_LABELS = {"dl": "driving licence", "eid": "Emirates ID", "vl": "vehicle licence"}
FLAG_WARNINGS = (            # registry flags are mapped to fixed text: raw flags can hold other people's data
    ("CARDS", "Stored cards need checking before this pass is used"),
    ("PLATE_SHARED_WITH", "This plate is shared with another driver: confirm today's driver"),
    ("MULTIPLE_PLATES_SEEN", "This driver has used several plates: confirm today's plate"),
)
UNSIGNED_LINE = "Unsigned draft. Nothing has been sent."          # approvals off: really nothing is sent
# Approvals on: the pilot hands a Material Exit draft to the approvals engine right after this reply, which
# sends the PDF to the requester followed by "Check it. Reply YES <n> ... NO <n>". So the draft line only says
# it has not gone to the approvers; the YES/NO instruction comes once, from that message.
APPROVAL_LINE = "Unsigned draft. Not sent to the CM/RE yet: the PDF and how to send it for approval follow."
LOW_NOTE = "Please check: plate read with low confidence"
ONE_PHOTO_NOTE = "Please check: plate read from one photo"
ONE_PHOTO_CONFIRMED_NOTE = "Please check: plate read from one photo, confirmed by sender"
LICENCE_NOTE = "Vehicle licence needed: send the mulkiya of this truck"
# A new vehicle / driver / missing card face is normal: log-only notes in the draft's sidecar, never on the requester's
# chat card (the approvals engine shows only the "Please check:" / action prefixes) and never on the approvers' message.
NEW_VEHICLE_NOTE = "New vehicle (not in the register yet)"
LOG_ONLY_WARNINGS = frozenset({"Stored cards are low resolution", NEW_VEHICLE_NOTE})   # kept in `warnings`, never displayed
LOG_ONLY_PREFIXES = ("New driver (not in the register)", "Card faces not on file", "Review:")
NOTE = ("Relay `display` as it is. On needs_input / ambiguous / not_found ask only the one line it holds. "
        "The draft is unsigned; approvals and sending are handled elsewhere.")


class InputError(ValueError):
    """Bad tool arguments or a photo id that does not resolve inside the requester's folder."""


def dubai_today() -> _dt.date:
    return _dt.datetime.now(DUBAI).date()


class GatepassService:
    def __init__(self, cfg: dict | None = None, *, registry: Registry | None = None, ocr_engine=None,
                 today=None, clock=time.time):
        self.s = settings(cfg)
        apv = (cfg or {}).get("approvals") if isinstance(cfg, dict) else None
        self.approvals_on = isinstance(apv, dict) and apv.get("enabled") is True
        self._registry = registry
        self._ocr_engine = ocr_engine
        self._today = today or dubai_today
        self._clock = clock
        self.doc_reader = None          # docread.DocReader: every photo read and understood before the draft (pilot sets it)
        self.revisable = None           # (number, requester_key) -> bool: the engine still waits for that draft's YES
        self.smart_reader = None        # smartread.SmartReader: ONE read of every photo + the text (None = the old flow)

    # ------------------------------------------------------------ plumbing
    def registry(self) -> Registry:
        if self._registry is None:
            self._registry = load_from_settings(self.s)
        return self._registry

    def _engine(self):
        return self._ocr_engine or ocr.get_engine()

    def _requester_dir(self, key: str, which: str) -> Path:
        if not KEY_RE.fullmatch(str(key or "")):
            raise InputError("requester")
        return path(self.s, which) / key

    def resolve_photo(self, requester_key: str, photo_id, attachments=None) -> Path:
        """A photo id -> a file inside <work_dir>/<requester key>/. Paths, traversal, links that leave
        the folder and ids not in the job's attachment list are refused."""
        pid = str(photo_id or "")
        if not PHOTO_ID_RE.fullmatch(pid) or ".." in pid or not pid.lower().endswith(PHOTO_EXTS):
            raise InputError("photo id")
        if attachments is not None and pid not in set(attachments):
            raise InputError("photo id")
        base = self._requester_dir(requester_key, "work_dir").resolve()
        p = (base / pid).resolve()
        try:
            p.relative_to(base)
        except ValueError:
            raise InputError("photo id") from None
        if not p.is_file() or p.stat().st_size > float(self.s["max_photo_mb"]) * 1024 * 1024:
            raise InputError("photo id")
        return p

    # ------------------------------------------------------------ tool entry points
    def prepare(self, args: dict, requester_key: str, attachments=None, draft: dict | None = None) -> dict:
        """draft: a smartread Draft (smart read on): the pass is built from it and the registry is only a hint, nothing
        is ever asked first (see _material_smart). Without one this is the old flow, unchanged."""
        try:
            if draft is not None:
                return self._prepare_smart(args, requester_key, attachments, draft)
            return self._prepare(args, requester_key, attachments)
        except (RegistryError, ConfigError):
            return _blocked(rules.MATERIAL_EXIT, "I can't read the driver registry right now. Please tell the admin.")

    def access_prepare(self, args: dict, requester_key: str, attachments=None) -> dict:
        try:
            return self._access_prepare(args, requester_key, attachments)
        except (RegistryError, ConfigError):
            return _blocked(rules.GATE_ACCESS, "I can't read the driver registry right now. Please tell the admin.")

    def _prepare(self, args: dict, requester_key: str, attachments=None) -> dict:
        try:
            a = _parse_args(args)
            self._requester_dir(requester_key, "out_dir")
            ptype = a["pass_type"] or rules.detect_pass_type(a["pass_type_text"], items_leaving=bool(a["items"]))
            if ptype == rules.GATE_ACCESS:
                return self._access_prepare(args, requester_key, attachments)
            photos = [(pid, self.resolve_photo(requester_key, pid, attachments)) for pid in a["photo_ids"]]
        except InputError as e:
            return _blocked(rules.MATERIAL_EXIT, "I can only use the photos sent in this chat." if str(e) == "photo id"
                            else "I can't prepare a pass from this request.")
        return self._material(a, requester_key, photos)

    def _prepare_smart(self, args: dict, requester_key: str, attachments, draft: dict) -> dict:
        try:
            a = _parse_args(args)
            self._requester_dir(requester_key, "out_dir")
            photos = [(pid, self.resolve_photo(requester_key, pid, attachments)) for pid in a["photo_ids"]]
        except InputError as e:
            return _blocked(rules.MATERIAL_EXIT, "I can only use the photos sent in this chat." if str(e) == "photo id"
                            else "I can't prepare a pass from this request.")
        return self._material_smart(a, requester_key, photos, draft)

    @staticmethod
    def blank_draft() -> dict:
        """What no reader could read: every field empty, flagged offline. The pass is still built (blank fields, one
        question on the card), never refused."""
        return {"photos": [], "plate": {"emirate": "", "code": "", "number": "", "display": "", "source": "none",
                                        "emirate_basis": "unknown"},
                "vehicle": {"type": "", "make": "", "model": "", "is_plant": False, "on_lowbed": False},
                "driver": {"name": "", "source": "none"}, "material": [], "material_basis": "none",
                "uncertain": ["read_offline"], "expiry": {"mulkiya": "", "licence": "", "eid": ""}, "engine": "",
                "offline": True}

    def read_draft(self, requester_key: str, photo_ids, text: str = "", attachments=None) -> dict | None:
        """The smart read of this request's photos and text: ONE Draft, or None when no engine could read it. Never
        raises; photos that do not resolve inside the requester's folder are left out."""
        reader = self.smart_reader
        if reader is None:
            return None
        paths = []
        for pid in list(photo_ids or [])[:MAX_PHOTOS]:
            try:
                paths.append(self.resolve_photo(requester_key, pid, attachments))
            except InputError:
                continue
        if not paths:
            return None
        try:
            return reader.read(paths, text)
        except Exception:
            return None

    def _access_prepare(self, args: dict, requester_key: str, attachments=None) -> dict:
        try:
            a = _parse_args(args)
            self._requester_dir(requester_key, "out_dir")
        except InputError:
            return _blocked(rules.GATE_ACCESS, "I can't prepare a pass from this request.")
        res = resolve(self.registry(), a["plate"], a["driver_name"])
        if res["status"] != "found":
            return _unresolved(rules.GATE_ACCESS, res, [])
        key, rec = res["driver_key"], self.registry().get(res["driver_key"]) or {}
        verdict, who = _stored_driver(self.registry(), key, a["driver_name"], a)
        if (verdict, who) != ("use", key):
            return _ask_driver(rules.GATE_ACCESS, self.registry(), who if verdict == "ask" else key, res["warnings"])
        cards = self.registry().card_paths(key)
        if a["plate"]:
            cards = _this_trucks_cards(cards, rec, a["plate"])[0]
        missing = [f"{FACE_LABELS[k]} card" for k in ("dl", "eid", "vl")
                   if not (cards.get(f"{k}_front") and cards.get(f"{k}_back"))]
        warnings = list(res["warnings"]) + _flag_warnings(rec)
        exp_w, blocked = self._expiry(rec)
        warnings += exp_w
        if blocked:
            return _expiry_blocked(rules.GATE_ACCESS, warnings)
        if missing:                                  # legacy: each person needs all 3 cards; a missing card -> ask
            return _result("needs_input", rules.GATE_ACCESS, missing=missing, warnings=warnings,
                           display=rules.missing_line(missing))
        plate = parse_plate(res["plate"] or rec.get("plate"))
        person = {"name": rec.get("name", ""), "designation": "DRIVER", "contact": a["contact"] or rec.get("contact", ""),
                  "emirate": (plate.emirate or "") if plate else "", "plate_code": (plate.code or "") if plate else "",
                  "plate_number": plate.number if plate else "", "vehicle_type": a["vehicle_type"] or rec.get("vehicle_type", ""),
                  "applied_for": a["applied_for"], "cards": cards}
        return self._issue(rules.GATE_ACCESS, requester_key, warnings, res, lambda no, date: builder.gate_access_pdf(
            {"pass_no": no, "date": date, "people": [person]}, self.s), summary={
            "driver": person["name"], "plate": res["plate"] or rec.get("plate", ""),
            "vehicle_type": person["vehicle_type"], "cards": f"{len(cards)} of 6"}, pages=2)

    def status(self, requester_key: str) -> dict:
        try:
            d = self._requester_dir(requester_key, "out_dir")
        except InputError:
            return {"tool": "gatepass_status", "status": "blocked", "drafts": [],
                    "display": "I can't list passes for this chat."}
        rows = []
        for m in sorted(d.glob("*.json"), key=lambda p: (p.stat().st_mtime, _draft_no(p.stem)), reverse=True)[: int(self.s["status_limit"])]:
            try:
                meta = json.loads(m.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            rows.append({k: meta.get(k) for k in ("draft_id", "pass_type", "date", "driver", "plate", "warnings",
                                                  "signed", "created")})
        if not rows:
            return {"tool": "gatepass_status", "status": "empty", "drafts": [], "display": "No pass drafts yet."}
        lines = [f"*Your recent pass drafts ({len(rows)})*"]
        for r in rows:
            lines.append(f"{r['draft_id']}: {rules.PASS_NAMES.get(r['pass_type'], 'Pass')}, {r.get('driver') or ''}, "
                         f"{r.get('plate') or ''}, {r.get('date') or ''}, unsigned")
        return {"tool": "gatepass_status", "status": "ok", "drafts": rows, "display": "\n".join(lines)}

    # ------------------------------------------------------------ Material Exit Pass
    def _material(self, a: dict, requester_key: str, photos: list) -> dict:
        reg = self.registry()
        entries, ocr_plates, ocr_failed = [], [], False
        card_snaps: list[tuple[frozenset, Path]] = []    # (card faces shown, path) of the user's own card photos
        card_frames: dict[str, tuple] = {}               # card photo path -> frame round the card (empty table cut away)
        vl_reads: list[list[dict]] = []                  # OCR lines of each vehicle registration card photo
        truck_rd: list[dict] = []                        # every plate-like read on the truck photos (plateread)
        card_rd: list[dict] = []                         # the plate line of each registration card photo
        id_reads: list[tuple[str, int]] = []             # every reading of a name on a driver ID / licence photo
        seen = {"photos": 0, "mulkiya": 0, "id": 0}
        ocr_conf: list[float] = []                       # the confidence of every plate-like read on the truck photos
        id_conf = float(self.s["id_name_confidence"])
        list_ids = set(a["list_photos"])
        reads = {}
        if self.doc_reader is not None and a["items"]:  # vision read (cached, capped) once the material is known: a
            try:                                        # request that is still asked for its material is not read yet
                reads = self.doc_reader.read_all([(pid, p) for pid, p in photos if pid not in list_ids])
            except Exception:
                reads = {}
        for pid, p in photos:
            if pid in list_ids:                      # a material list photo: read for items, never a truck photo or a plate source
                entries.append({"id": pid, "sha256": rules.sha256_file(p), "card": True, "plate_closeup": False,
                                "score": 0, "path": p})
                continue
            lines, card, faces_ocr = [], False, set()
            if not ocr_failed:
                try:
                    lines = ocr.read_lines(p, self._engine())
                    faces_ocr = ocr.card_faces(lines)                # computed once per photo
                    card = ocr.looks_like_card(lines, faces_ocr)
                    if not card and ocr.card_keywords(lines) >= 1:   # a card snapped sideways reads badly: turn it
                        for angle in (90, 270):
                            turned = ocr.read_lines_rotated(p, self._engine(), angle)
                            turned_faces = ocr.card_faces(turned)
                            if ocr.looks_like_card(turned, turned_faces):
                                card, lines, faces_ocr = True, turned, turned_faces
                                break
                except ocr.OCRUnavailable:
                    ocr_failed = True
            seen_doc = reads.get(pid)
            if seen_doc and seen_doc["kind"] != "material_list":
                vision_card = bool(seen_doc["faces"]) or seen_doc["kind"] in docread.CARD_KINDS
                # the reader may PROMOTE a photo to a card; it demotes an OCR card only when OCR is weak too (no keyword)
                if vision_card:
                    card = True
                elif card and ocr.card_keywords(lines) == 0:
                    card = False
            faces_ocr = faces_ocr if card else set()
            plates = [] if card else ocr.plates_from_lines(lines, float(self.s["ocr_min_confidence"]))
            seen["photos"] += 1
            ocr_conf += [float(pl["confidence"]) for pl in plates]
            if not card:
                try:
                    width = ocr.image_size(p)[0]
                except OSError:
                    width = 0
                truck_rd += plateread.truck_reads(pid, lines, float(self.s["ocr_min_confidence"]), width)
            elif _is_vehicle_card(lines, faces_ocr):
                seen["mulkiya"] += 1
                card_rd.append(plateread.card_read(lines, self._today()))
            else:
                seen["id"] += 1
                id_reads += drivername.readings(plateread.id_name(lines, id_conf), seen_doc, faces_ocr, pid)
            hint = _emirate_hint(lines)
            for pl in plates:
                t = pl["text"]
                parsed = parse_plate(t)
                ocr_plates.append(t if (parsed and parsed.emirate) or not hint else f"{hint} {t}")
            closeup = False
            if plates:
                try:
                    closeup = ocr.is_plate_closeup(plates, ocr.image_size(p)[0])
                except OSError:
                    closeup = False
            if card:
                card_snaps.append((frozenset((seen_doc or {}).get("faces") or faces_ocr), p))
                try:
                    frame = ocr.card_frame(lines, ocr.image_size(p), p)
                except OSError:
                    frame = None
                if frame:
                    card_frames[str(p)] = frame
                if _is_vehicle_card(lines, faces_ocr):
                    vl_reads.append(lines)
            entries.append({"id": pid, "sha256": rules.sha256_file(p), "card": card, "plate_closeup": closeup,
                            "score": rules.photo_score(p, plate_readable=bool(plates)), "path": p})
        plan = rules.plan_photos(entries, preferred=a["best_photo_id"])
        warnings = []
        ocr_plates = list(dict.fromkeys(ocr_plates))
        rejected = set(a["rejected_drivers"])
        if a["driver_name"]:                        # a partial / similar name never brings a stored ID without a yes
            unsure = name_match(reg, a["driver_name"])[1]
            if unsure and unsure not in rejected:
                return _ask_driver(rules.MATERIAL_EXIT, reg, unsure, warnings)
        if a["plate"]:
            res = resolve(reg, a["plate"], a["driver_name"], plate_source="text")
        elif a["driver_name"]:                       # name as written, checked against the plates on the photos
            res = resolve(reg, None, a["driver_name"])
            for t in ocr_plates:
                r = resolve(reg, t, a["driver_name"], plate_source="ocr")
                if r["status"] == "found" and not any("not on record" in w for w in r["warnings"]):
                    res = {**r, "evidence": ["plate read from the photo"] + r["evidence"]}
                    break
                note = "Please check: a plate on the photos belongs to another driver, confirm the truck"
                if r["status"] == "ambiguous" and res["status"] == "found" and note not in warnings:
                    warnings.append(note)
        elif ocr_plates:
            res = self._resolve_ocr(ocr_plates)
        else:
            res = resolve(reg, None, None)
            card_res = self._plate_from_vehicle_card(vl_reads, reg)
            if card_res:                             # I4: no plate on any truck photo, a mulkiya card shows it
                res = card_res
            elif photos and ocr_failed:
                warnings.append("Could not read the plate from the photos")
        # the driver's cards name ONE person (readings grouped: MRZ order, variants, same-photo OCR slips) or several;
        # the licence decides who the driver is (owner, 21 Nov); the ID only when no licence name was read
        id_driver, id_choices, id_src = drivername.pick(id_reads)
        # after a NO, a name resembling a registered one is finished only by an ID photo showing that very name
        unsure = name_match(reg, a["driver_name"])[1] if a["driver_name"] else ""
        id_shows = bool(id_driver) and _same_name(id_driver) == _same_name(a["driver_name"])
        if unsure in rejected and not id_shows:
            return _need_driver_id()
        lines = rules.format_items(a["items"])
        cards_ok = [c for c in card_rd if c.get("number") and c["conf"] >= float(self.s["card_new_plate_confidence"])
                    and c["expired"] is not True]
        pr = plateread.decide(truck_rd, cards_ok, float(self.s["plate_clear_confidence"]), relaxed=a["reread"],
                              card_only_conf=float(self.s["card_plate_min_confidence"]), reject=a["reject_plates"],
                              confirmed=a["confirmed_plates"])
        info = {"state": pr["state"], "plate": "", "source": pr["source"], "new_vehicle": False, "read": pr["read"],
                "checked": dict(seen), "confirm": bool(pr.get("confirm"))}
        fallback_note = ""
        if not a["plate"] and res["status"] == "found" and res.get("driver_key"):
            # a faint read that the register settled, or the register's own plate where the photos showed none clearly:
            # the requester is told to check it on the card
            by_photo = "plate read from the photo" in " ".join(res.get("evidence") or [])
            if by_photo and ocr_conf and max(ocr_conf) < float(self.s["plate_clear_confidence"]):
                fallback_note = LOW_NOTE
            elif a["driver_name"] and not by_photo and pr["state"] in ("unclear", "conflict", "none") and (
                    truck_rd or a["reject_plates"]):
                fallback_note = "Please check: plate from the register, the photos did not show it clearly"
        new_driver, driver_flag, low_used, one_photo_note = "", "", False, ""
        new_driver_vtype = ""
        if not a["driver_name"] and id_driver and res.get("plate") and _one_full_plate(res):
            got = self._card_driver(reg, res, id_driver, id_src)
            if got:
                res, new_driver, new_driver_vtype, note, warn = got
                driver_flag = note
                if warn:
                    warnings.append(warn)
        if (not a["plate"] and a["driver_name"] and res["status"] == "found" and pr["state"] == "clear"
                and any("not on record for this driver" in w for w in
                        resolve(reg, pr["plate"], a["driver_name"], plate_source="text")["warnings"])):
            # a named driver and a plate read clearly that the register does not hold for him: the truck in the photos
            # is what leaves, never the registry plate put on the pass silently
            res = {**res, "status": "not_found", "plate": pr["plate"], "candidates": [], "missing": ["driver name"]}
        if (not a["plate"] and a["driver_name"] and res["status"] == "found" and res.get("driver_key")
                and (pr["state"] == "clear" or (pr["state"] == "unclear" and pr.get("confirm")))):
            # a named registered driver and a STRONG plate-shaped read of ANOTHER driver's registered plate: the register
            # plate of the named driver is never put on the pass silently: "Plates do not match" (the register's plate and the
            # plate read), which resolve() has already seen as two different drivers
            shown = pr["plate"] if pr["state"] == "clear" else pr["read"]
            rd = parse_plate(shown)
            mine = {q.number for q, _ in ((parse_plate(x), w) for x, w in reg.plates(res["driver_key"])) if q}
            if rd and rd.number not in mine:
                r = resolve(reg, shown, a["driver_name"], plate_source="ocr")
                if r["status"] == "ambiguous" or (r["status"] == "found" and r.get("driver_key") != res["driver_key"]):
                    own = (reg.get(res["driver_key"]) or {}).get("plate") or ""
                    info["conflict"] = [own, shown]
                    return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate check"], warnings=warnings,
                                      evidence=[f"register:{own}", f"found:{shown}"],
                                      display=rules.missing_line(["plate check"])), "plate_info": info}
        if (not a["plate"] and a["driver_name"] and res["status"] == "found" and res.get("driver_key")
                and pr["state"] == "unclear" and pr.get("confirm")):
            # a named registered driver and ONE clear photo of a plate that is not one of his: the register plate is not
            # put on the pass; the sender confirms the plate (the driver stays)
            mine = {q.number for q, _ in ((parse_plate(x), w) for x, w in reg.plates(res["driver_key"])) if q}
            read = parse_plate(pr["read"])
            if read and read.number not in mine and reg_plate_missing(reg, pr["read"]):   # not on record for anyone
                return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate number"], warnings=warnings,
                                  evidence=res["evidence"], display=rules.missing_line(["plate number"])),
                        "plate_info": info}
        if (not a["plate"] and a["driver_name"] and res["status"] == "found" and res.get("driver_key")
                and pr["state"] == "conflict"):
            # the photos contradict each other (or the mulkiya): the named driver's registry plate settles it only when
            # one of the photos shows that plate; otherwise it is the sender's question
            mine = {q.number for q, _ in ((parse_plate(x), w) for x, w in reg.plates(res["driver_key"])) if q}
            shown = {r["number"] for r in truck_rd} | {c["number"] for c in cards_ok}
            if not (mine & shown):
                res = {**res, "status": "not_found", "plate": "", "candidates": [], "missing": ["driver name"]}
        if res["status"] in ("not_found", "needs_input"):
            # the registry is a hint, never a gate: a plate read clearly from the photos (or typed) is valid for a
            # vehicle the register does not hold yet. Never a different plate, emirate or code than the sources agree on.
            typed = parse_plate(a["plate"]) if a["plate"] else None
            new_plate = typed.display() if typed else (pr["plate"] if pr["state"] == "clear" else "")
            info["source"] = "typed" if typed else pr["source"]
            if not new_plate and pr["state"] == "conflict":
                kind, (x, y) = pr["kind"], pr["conflict"]
                info["conflict"] = [x, y]
                return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate check"], warnings=warnings,
                                  evidence=[f"{kind}:{x}", f"found:{y}"], display=rules.missing_line(["plate check"])),
                        "plate_info": info}
            if new_plate and not typed:
                known = resolve(reg, new_plate, None, plate_source="ocr")   # a plate the register does know: its own path
                if known["status"] == "ambiguous":
                    new_plate = ""                                 # the number fits several registered plates: ask
                elif known["status"] == "found":
                    if pr["source"] == "card" and (known.get("shared") or any(
                            "older plate" in w or "not on record" in w for w in known["warnings"])):
                        new_plate = ""                             # a card alone never overrides the register's record
                    else:
                        res = {**known, "evidence": ["plate read from the photos"] + known["evidence"]}
                        new_plate = ""
                else:
                    clash = _register_clash(reg, new_plate)        # same number, other emirate / code on record: ask
                    if clash:
                        info["conflict"] = [clash, new_plate]
                        return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate check"], warnings=warnings,
                                          evidence=[f"register:{clash}", f"found:{new_plate}"],
                                          display=rules.missing_line(["plate check"])), "plate_info": info}
            if new_plate and not parse_plate(new_plate).emirate:   # a new vehicle needs its emirate: one question
                info["emirate_missing"], info["read"] = True, new_plate
                return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate number"], warnings=warnings,
                                  evidence=res["evidence"], display=rules.missing_line(["plate number"])),
                        "plate_info": info}
            if new_plate:
                info["plate"] = new_plate
                low_used = bool(pr["low"] and not typed)
                one_photo_note = ""
                if not typed and pr["confirmed"]:
                    one_photo_note = ONE_PHOTO_CONFIRMED_NOTE
                elif not typed and pr["single"]:
                    one_photo_note = ONE_PHOTO_NOTE
                name, from_id = a["driver_name"], False
                if not name:
                    name, from_id = id_driver, bool(id_driver)
                if not name and id_choices:
                    # the cards name two different people: the sender picks one of them (never a guess)
                    return {**_unresolved(rules.MATERIAL_EXIT, _driver_choice(new_plate, id_choices), [], warnings),
                            "plate_info": info, "driver_choices": id_choices}
                if not name:
                    return {**_unresolved(rules.MATERIAL_EXIT, _no_driver(res, new_plate), [], warnings),
                            "plate_info": info}
                nres = resolve(reg, None, name)
                unsure = name_match(reg, name)[1]
                if unsure and unsure not in rejected:
                    return {**_ask_driver(rules.MATERIAL_EXIT, reg, unsure, warnings), "plate_info": info}
                if unsure:
                    nres = {**nres, "status": "not_found"}
                if nres["status"] == "found":
                    res = {**resolve(reg, new_plate, name, plate_source="text"), "plate": new_plate}
                    if res["status"] != "found":
                        res = {**nres, "plate": new_plate}
                    res = {**res, "evidence": ["plate read from the photos"] + res["evidence"]}
                    if from_id:
                        driver_flag = drivername.NOTE[id_src]
                elif nres["status"] in ("not_found", "needs_input") and _full_name(name):   # needs_input: Arabic letters
                    new_driver = name.upper()
                    warnings.append("New driver (not in the register)"
                                    + (f", name read from {drivername.FROM[id_src]}" if from_id else ""))
                    if from_id:
                        driver_flag = drivername.NOTE[id_src]
                    res = {"status": "found", "driver_key": None, "candidates": [], "plate": new_plate,
                           "evidence": ["plate read from the photos", "driver not in the registry"],
                           "warnings": [], "missing": [], "question": None, "shared": False}
                else:
                    if nres["status"] == "ambiguous":
                        return {**_unresolved(rules.MATERIAL_EXIT, nres, [], warnings), "plate_info": info}
                    return {**_unresolved(rules.MATERIAL_EXIT, _no_driver(res, new_plate), [], warnings),
                            "plate_info": info}
        if res["status"] == "ambiguous" and a["plate"] and name_match(reg, a["driver_name"])[0]:
            byp = resolve(reg, res["plate"] or a["plate"], None)      # one driver's plate, another's full name: the
            if byp["status"] == "found":                              # one "Confirm the driver" rule, never a loop
                res = byp
        if res["status"] != "found":
            extra = [] if lines else ["material items"]
            sug = closest_plates(reg, pr["read"] or res["plate"]) if (res["status"] == "not_found"
                                                                      and pr["state"] == "unclear"
                                                                      and not pr.get("confirm")) else None
            return {**_unresolved(rules.MATERIAL_EXIT, res, extra, warnings, suggestions=sug), "plate_info": info}
        key = res["driver_key"]
        if key:
            typed = a["driver_name"] or (id_driver if a["need_id"] or key in rejected else "")
            verdict, who = _stored_driver(reg, key, typed, a)
            if verdict == "ask":
                return {**_ask_driver(rules.MATERIAL_EXIT, reg, who, warnings, typed), "plate_info": info}
            if verdict == "use":
                key = who
            else:                                    # the sender said it is not this driver
                typed = typed or id_driver
                if not _full_name(typed) or (name_match(reg, typed)[1] == key and not id_shows):
                    return {**_need_driver_id(), "plate_info": info}
                key, new_driver = None, typed.upper()
        rec = (reg.get(key) or {}) if key else {"name": new_driver, "vehicle_type": new_driver_vtype}
        plate = res["plate"] or rec.get("plate", "")
        info["plate"] = info["plate"] or plate
        if a["list_plate"] and not a["plate"] and not listread.plates_agree(a["list_plate"], plate):
            # a plate written on the material list is only a hint, but it disagrees with the plate found: ask
            return {**_result("needs_input", rules.MATERIAL_EXIT, missing=["plate check"], warnings=warnings,
                              evidence=[f"list:{a['list_plate']}", f"found:{plate}"],
                              display=rules.missing_line(["plate check"])), "plate_info": info}
        card_type = next((c.get("vehicle_type") for c in cards_ok if c.get("vehicle_type")), "")
        vtype = a["vehicle_type"] or new_driver_vtype or rec.get("vehicle_type", "") or (card_type if not key else "")
        missing = ([] if lines else ["material items"]) + ([] if plate else ["plate number"]) + ([] if vtype else ["vehicle type"])
        if missing:
            return {**_result("needs_input", rules.MATERIAL_EXIT, missing=missing, warnings=res["warnings"] + warnings,
                              evidence=res["evidence"], display=rules.missing_line(missing)), "plate_info": info}
        if reg_plate_missing(reg, plate):                 # a plate the register does not hold: said on the card
            warnings.append(NEW_VEHICLE_NOTE)
            info["new_vehicle"] = True
        if driver_flag:
            warnings.append(driver_flag)
        if one_photo_note:
            warnings.append(one_photo_note)
        if low_used or fallback_note == LOW_NOTE:
            warnings.append(LOW_NOTE)
        elif fallback_note:
            warnings.append(fallback_note)
        warnings += list(res["warnings"]) + _flag_warnings(rec)
        if a["check"]:                               # unclear lines read from a material list photo
            warnings.append(a["check"])
        if res.get("plate_from_card"):               # a chat line in the draft caption; never printed on the pass PDF
            warnings.append(f"Plate taken from the vehicle card: {plate.replace('-', ' ')}")
        if rec.get("cards_lowres"):
            warnings.append("Stored cards are low resolution")
        cards = reg.card_paths(key) if key else {}
        if driver_flag == drivername.OTHER_THAN_REGISTER:
            cards = {f: v for f, v in cards.items() if not f.startswith("vl")}   # his registered vehicle is not this truck
        cards, other_truck = _this_trucks_cards(cards, rec, plate)
        cards, used_snaps = _fill_missing_faces(cards, card_snaps)
        if other_truck and "vl_front" not in cards:
            warnings.append(LICENCE_NOTE)
        if used_snaps:
            warnings.append(f"{used_snaps} card photo(s) from the chat used for missing card faces")
        miss_faces = [f for f in FACES if f not in cards]
        if miss_faces:
            warnings.append("Card faces not on file: " + ", ".join(f.replace("_", " ") for f in miss_faces))
        if reads:                                    # the documents checked against each other and the pass
            cc = docread.crosscheck(reads, self._today(), plate)
            warnings += cc["review"]
            if cc["ask"]:
                warnings.append(cc["ask"])
        exp_w, blocked = self._expiry(rec)
        warnings = exp_w + warnings
        if blocked:
            return _expiry_blocked(rules.MATERIAL_EXIT, warnings)
        if not plan["page1"]:
            warnings.append("No truck photo on page 1")
        if plan["duplicates"]:
            warnings.append(f"{len(plan['duplicates'])} repeated photo(s) used once")
        if plan["cards"]:
            warnings.append(f"{len(plan['cards'])} card photo(s) not used as truck photos")
        if plan.get("plate_closeups"):
            warnings.append(f"{len(plan['plate_closeups'])} plate close-up(s) used to read the plate only")
        if plan["unused"]:   # the best ones are on the pass; log only, the requester is not told
            warnings.append(f"{len(plan['unused'])} photo(s) did not fit on the pass (1 on page 1, 3 on page 2)")
        by_id = {e["id"]: e["path"] for e in entries}
        reason = rules.clean_text(a["reason"]) or self.s["default_reason"]
        data = {"plate": plate, "vehicle_type": vtype, "driver_name": rec.get("name", ""), "contact": a["contact"] or rec.get("contact", ""),
                "lines": lines, "reason": reason, "cards": cards,
                "card_crops": {str(p): card_frames[str(p)] for p in cards.values() if str(p) in card_frames},
                "page1_photo": by_id.get(plan["page1"]), "page2_photos": [by_id[i] for i in plan["page2"]]}
        summary = {"driver": data["driver_name"], "plate": plate, "vehicle_type": vtype, "items": lines,
                   "reason": reason, "cards": f"{len(cards)} of 6",
                   "photos": {"page1": plan["page1"], "page2": plan["page2"], "cards": plan["cards"],
                              "plate_closeups": plan.get("plate_closeups", []), "unused": plan["unused"]}}
        return self._issue(rules.MATERIAL_EXIT, requester_key, warnings, res,
                           lambda no, date: builder.material_exit_pdf({**data, "pass_no": no, "date": date}, self.s),
                           summary=summary, pages=2, revise_no=a.get("revise_no") or "")

    # ------------------------------------------------------------ Material Exit Pass, smart read (draft first)
    def _material_smart(self, a: dict, requester_key: str, photos: list, draft: dict) -> dict:
        """The pass from ONE Draft (smartread): the registry is a hint, never a gate; nothing is vetoed and nothing is
        asked first. What is truly unknown (no plate number anywhere, no vehicle and no material) stays blank on the pass
        and is named in `smart["missing"]` for the draft card's one question. The person's own words (typed plate,
        driver, vehicle type, edited material) always win over the read."""
        reg = self.registry()
        today = self._today()
        warnings: list[str] = []
        entries, snaps, frames, unread = self._smart_entries(photos, draft)
        plan = rules.plan_photos(entries, preferred=a["best_photo_id"])
        # ---- the plate: typed, else the read; the typed plate borrows what it lacks from a read of the same number
        dp = draft["plate"]
        typed = parse_plate(a["plate"]) if a["plate"] else None
        emirate_assumed = False
        if typed:
            same = bool(dp["number"]) and dp["number"].lstrip("0") == typed.number.lstrip("0")
            emirate_assumed = not typed.emirate and not same and bool(dp["emirate"])   # a new number, no emirate typed
            plate = Plate(typed.emirate or dp["emirate"] or None,
                          typed.code or (dp["code"] if same else None) or None, typed.number).display()
        else:
            plate = dp["display"]
        # ---- the driver: typed, else the read (licence, ID or text); the registry fills in, it never decides
        name = a["driver_name"] or draft["driver"]["name"]
        key, rec, review, new_driver, evidence = None, {}, [], "", []
        plate_res = resolve(reg, plate, None, plate_source="ocr") if plate else None
        hint = plate_res.get("driver_key") if not name and plate_res and plate_res["status"] == "found" else None
        verdict, who = _stored_driver(reg, hint, name, a)
        if (verdict == "use" and a["unread_driver"] and not a["driver_name"] and not a["need_id"]
                and draft["driver"]["source"] != "text"):
            verdict = "ask"        # a name on a card photo does not stand in for the typed one we could not read
        if verdict == "ask":
            return _ask_driver(rules.MATERIAL_EXIT, reg, who, warnings)
        key = who or None
        if name and not key:
            new_driver = " ".join(str(name).split()).upper()[:60]
            warnings.append("New driver (not in the register)")
        elif key and not name:
            evidence.append("driver taken from the register")  # nobody named: the plate's driver is the hint
        if key:
            rec = reg.get(key) or {}
            mine = {q.number for q in (parse_plate(x) for x, _ in reg.plates(key)) if q}
            shown = parse_plate(plate)
            if plate_res and plate_res["status"] == "found" and plate_res.get("driver_key") not in (None, key):
                review.append("Review: this plate is on record for another driver")      # approvers only
            elif shown and mine and shown.number not in mine:
                review.append("Review: the register holds another plate for this driver")
        driver_name = rec.get("name", "") if key else new_driver
        on_record = bool(key and plate_res and plate_res["status"] == "found" and plate_res.get("driver_key") == key)
        # ---- vehicle type and the material (the vehicle itself when nothing else is leaving: decided in the Draft)
        veh = draft["vehicle"]
        veh_item = smartread.vehicle_item(veh)
        veh_type = veh_item["item"].split(" (")[0] if veh_item else ""
        vtype = (a["vehicle_type"] or ("Low-bed truck" if veh.get("on_lowbed") else veh_type)
                 or (rec.get("vehicle_type", "") if on_record else ""))
        vehicle_shown = a["vehicle_type"] or (veh_item["item"] if veh_item else "") or vtype
        if a["items"]:                                   # the person's material wins over every read
            built = [dict(it) for it in a["items"] if isinstance(it, dict)]
            material_basis = "text"
        else:
            built = [{"name": i["item"], "quantity": " ".join(x for x in (i.get("qty") or "", i.get("unit") or "") if x) or None}
                     for i in draft["material"]]
            material_basis = draft.get("material_basis", "none")
        lines = rules.format_items(built)
        item_rows = [r for r in (rules.format_items([b])[0] if rules.format_items([b]) else "" for b in built) if r]
        missing = ([] if lines else ["material"]) + ([] if re.search(r"\d", plate) else ["plate"])
        # ---- cards, expiry, notes for the approvers
        cards = reg.card_paths(key) if key else {}
        cards, other_truck = _this_trucks_cards(cards, rec, plate)
        renewed = self._renewed_vehicle_card(rec, draft, snaps, plate)
        if renewed:                                     # the new card is printed and its date counts, not the old one's
            rec = {**rec, "expiry": {k: v for k, v in (rec.get("expiry") or {}).items()
                                     if rules.doc_type(k) != "vehicle_registration"}}
            cards = {**{k: v for k, v in cards.items() if not k.startswith("vl")}, "vl_front": renewed}
            snaps = [(f, p) for f, p in snaps if "vl_front" not in f or p == renewed]
        cards, used_snaps = _fill_missing_faces(cards, snaps)
        need_licence = other_truck and "vl_front" not in cards
        if need_licence:
            warnings.append(LICENCE_NOTE)
        miss_faces = [f for f in FACES if f not in cards]
        if used_snaps:
            warnings.append(f"{used_snaps} card photo(s) from the chat used for missing card faces")
        if miss_faces:
            warnings.append("Card faces not on file: " + ", ".join(f.replace("_", " ") for f in miss_faces))
        exp_w, blocked = self._expiry(rec) if rec else ([], False)
        if blocked:
            return _expiry_blocked(rules.MATERIAL_EXIT, exp_w + warnings)
        for k, label in (("licence", "the driving licence"), ("mulkiya", "the vehicle licence (mulkiya)"),
                         ("eid", "the Emirates ID")):
            d = rules.parse_date((draft.get("expiry") or {}).get(k))
            if d and d < today and not (renewed and k == "mulkiya"):    # that date was read off the old card
                review.append(f"Review: {label} expired on {d.strftime('%d/%m/%Y')}")
        if any("_ocr_" in c for c in draft["uncertain"]):
            review.append("Review: the plate read from the photos is not the plate on the pass, check it")
        if plate and parse_plate(plate) and not plate_res_known(plate_res):
            warnings.append(NEW_VEHICLE_NOTE)
        warnings = exp_w + warnings + review + _flag_warnings(rec)
        if rec.get("cards_lowres"):
            warnings.append("Stored cards are low resolution")
        if not plan["page1"]:
            warnings.append("No truck photo on page 1")
        if plan["duplicates"]:
            warnings.append(f"{len(plan['duplicates'])} repeated photo(s) used once")
        if plan.get("plate_closeups"):
            warnings.append(f"{len(plan['plate_closeups'])} plate close-up(s) used to read the plate only")
        if plan["unused"]:
            warnings.append(f"{len(plan['unused'])} photo(s) did not fit on the pass (1 on page 1, 3 on page 2)")
        if unread:
            warnings.append(f"{len(unread)} photo(s) past the reading limit were not read and are left out")
        by_id = {e["id"]: e["path"] for e in entries}
        reason = rules.clean_text(a["reason"]) or self.s["default_reason"]
        data = {"plate": plate, "vehicle_type": vtype, "driver_name": driver_name, "contact": a["contact"] or rec.get("contact", ""),
                "lines": lines, "reason": reason, "cards": cards,
                "card_crops": {str(p): frames[str(p)] for p in cards.values() if str(p) in frames},
                "page1_photo": by_id.get(plan["page1"]), "page2_photos": [by_id[i] for i in plan["page2"]]}
        summary = {"driver": driver_name, "plate": plate, "vehicle_type": vtype, "items": lines, "reason": reason,
                   "cards": f"{len(cards)} of 6",
                   "photos": {"page1": plan["page1"], "page2": plan["page2"], "cards": plan["cards"],
                              "plate_closeups": plan.get("plate_closeups", []), "unused": plan["unused"]}}
        res = {"evidence": evidence + ["smart read"], "warnings": [], "status": "found"}
        out = self._issue(rules.MATERIAL_EXIT, requester_key, warnings, res,
                          lambda no, date: builder.material_exit_pdf({**data, "pass_no": no, "date": date}, self.s),
                          summary=summary, pages=2, revise_no=a.get("revise_no") or "")
        shown = parse_plate(plate)
        no_emirate = bool(shown and not shown.emirate)         # whatever the source, a plate with no emirate is checked
        if out.get("status") == "draft_ready":
            typed_set = {f for f, v in (("plate", a["plate"]), ("driver", a["driver_name"]),
                                        ("vehicle", a["vehicle_type"]), ("material", a["items"])) if v}
            out["smart"] = {"plate": plate, "vehicle": vehicle_shown, "items": item_rows, "driver": driver_name,
                            "need_licence": need_licence, "unread": unread, "missing": missing, "offline": bool(draft.get("offline")), "material_basis": material_basis,
                            "checks": check_keys(draft["uncertain"], typed_set, missing, bool(driver_name),
                                                 emirate_assumed or no_emirate)}
        return out

    def _renewed_vehicle_card(self, rec: dict, draft: dict, snaps: list, plate: str):
        """The sender's photo of a vehicle licence that is still valid and names THIS pass's plate, when the licence on
        file or the read one has expired; else None. The local OCR must read the plate and the date off that very photo:
        a card of another truck, or one it cannot read, clears nothing."""
        today, mine = self._today(), parse_plate(plate)
        read = rules.parse_date((draft.get("expiry") or {}).get("mulkiya"))
        on_file = rules.expiry_findings(rec.get("expiry") or {}, today, 0)
        if not mine or not ((read and read < today) or
                            any(f["kind"] == "expired" and f["doc"] == "vehicle_registration" for f in on_file)):
            return None
        for faces, p in reversed(snaps):                   # the newest photo first
            if "vl_front" not in faces:
                continue
            try:
                got = plateread.card_read(ocr.read_lines(p, self._engine()), today)
            except Exception:
                continue
            if not got or got["expired"] is not False or got["conf"] < float(self.s["ocr_min_confidence"]):
                continue
            theirs = parse_plate(f"{got['emirate']} {got['number']}")
            if (got["number"].lstrip("0") == mine.number.lstrip("0")
                    and (mine.code or "").upper() == (got["code"] or "").upper()      # the same code too, never a guess
                    and not (theirs and theirs.emirate and mine.emirate and theirs.emirate != mine.emirate)):
                return p
        return None

    def _smart_entries(self, photos: list, draft: dict):
        """(entries for the photo plan, [(card faces, path)] of the sender's own card photos, {path: card frame}). The
        Draft's `photos` say what each photo is (by its place in the set the reader got); an offline Draft has none, then
        the local OCR classifies each photo. A photo nothing is known about is a truck photo. A photo past the reading
        limit was never seen, so it is left out; its place in the order sent (from 1) is in the last return value."""
        keep, shas = smartread.select_photos([p for _, p in photos])
        by_sha = {}
        for i, sha in enumerate(shas, 1):
            info = next((x for x in draft["photos"] if x.get("index") == i), None)
            if info:
                by_sha[sha] = info
        offline = not draft["photos"]
        number = bool(draft["plate"]["number"])
        entries, snaps, frames, unread = [], [], {}, []
        for place, (pid, p) in enumerate(photos, 1):
            sha = rules.sha256_file(p)
            if not offline and sha not in shas:
                unread.append(place)
                continue
            info, lines = by_sha.get(sha), None
            if info is None and offline:
                info, lines = self._local_kind(p)
            kind = (info or {}).get("kind", "truck")
            faces = list((info or {}).get("faces") or [])
            card = kind in ("mulkiya", "emirates_id", "driving_licence", "id_and_licence", "material_list", "other")
            if card and kind != "material_list":
                if faces:
                    snaps.append((frozenset(faces), p))
                try:
                    lines = lines if lines is not None else ocr.read_lines(p, self._engine())
                    frame = ocr.card_frame(lines, ocr.image_size(p), p) if lines else None
                except Exception:
                    frame = None
                if frame:
                    frames[str(p)] = frame
            entries.append({"id": pid, "sha256": sha, "card": card, "plate_closeup": kind == "plate_closeup", "path": p,
                            "score": 0 if card else rules.photo_score(p, plate_readable=number and kind in ("truck", "load"))})
        return entries, snaps, frames, unread

    def _local_kind(self, p) -> tuple[dict | None, list | None]:
        """Offline: what the local OCR makes of one photo ({kind, faces}, its lines), or (None, None)."""
        try:
            lines = ocr.read_lines(p, self._engine())
            faces = ocr.card_faces(lines)
            if ocr.looks_like_card(lines, faces):
                kind = "mulkiya" if _is_vehicle_card(lines, faces) else ("id_and_licence" if faces else "other")
                return {"kind": kind, "faces": sorted(faces & set(docread.FACES))}, lines
            plates = ocr.plates_from_lines(lines, float(self.s["ocr_min_confidence"]))
            if plates and ocr.is_plate_closeup(plates, ocr.image_size(p)[0]):
                return {"kind": "plate_closeup", "faces": []}, lines
            return {"kind": "truck", "faces": []}, lines
        except Exception:
            return None, None

    def photo_shows_vehicle(self, path) -> bool:
        """The local OCR finds a plate, a vehicle registration card or another card of the pass in the photo (a photo sent
        after the draft that has none of them is not taken for a photo of the pass). False when the OCR cannot say."""
        kind, lines = self._local_kind(path)
        if kind is None:
            return False
        if kind["kind"] in ("mulkiya", "id_and_licence", "plate_closeup"):
            return True
        return bool(ocr.plates_from_lines(lines, float(self.s["ocr_min_confidence"])))

    def _plate_from_vehicle_card(self, reads: list[list[dict]], reg) -> dict | None:
        """The registry match for the plate on a vehicle registration card, or None (then the plate is asked for as
        before). Accepted only when: every read line used is confident, the card's expiry is readable and not past
        (an old card may carry a previous plate), the plate is in the registry as the driver's CURRENT plate (a card
        plate that is only an older plate of a vehicle disagrees with the registry), it is not shared by several
        drivers, and all the cards agree on one driver."""
        found = {}
        for lines in reads:
            got = ocr.plate_from_card(lines, self._today(), float(self.s["card_plate_min_confidence"]))
            if not got.get("plate"):
                continue
            r = resolve(reg, got["plate"], None, plate_source="ocr")
            if (r["status"] != "found" or r.get("shared")
                    or any("older plate" in w or "not on record" in w for w in r["warnings"])):
                return None
            found.setdefault(r["driver_key"], r)
        if len(found) != 1:
            return None
        r = next(iter(found.values()))
        return {**r, "evidence": ["plate read from the vehicle card"] + r["evidence"], "plate_from_card": True}

    @staticmethod
    def _card_driver(reg, res: dict, name: str, src: str):
        """The driver named by the driver's cards on a REGISTERED plate (res: found, or ambiguous = shared with equal
        dates; res["plate"] is that one plate, never a guess among several trucks). -> (res, new_driver, vehicle type,
        note, warning) or None (the register's answer stands). The name must CHOOSE the driver: a register driver on
        this plate (any card), or, only for a LICENCE (owner: "the one whose name is in the licence is the driver"), a
        registered driver of another plate ("the licence shows a different driver") or a new driver on this plate."""
        key, unsure = drivername.registered_key(reg, name)
        plate_keys = [c.get("key") for c in res.get("candidates") or [] if c.get("key")]
        current = res.get("driver_key") if res["status"] == "found" else None
        shared = res["status"] == "ambiguous" or bool(res.get("shared"))
        if key and key == current and not shared:
            return None                                       # the cards agree with the register
        if key and key in plate_keys:                         # one of this plate's drivers: the card says which
            cand = next(c for c in res["candidates"] if c.get("key") == key)
            r = {**res, "status": "found", "driver_key": key, "shared": False, "question": None, "missing": [],
                 "plate": cand.get("plate") or res["plate"], "candidates": [cand]}
            r = {**r, "evidence": [f"driver taken from {drivername.FROM[src]}"] + list(r.get("evidence") or [])}
            return r, "", "", drivername.NOTE[src], ""
        if src != drivername.LICENCE or unsure:
            return None                                       # an ID card alone never overrides the register
        vtype = next(((reg.get(k) or {}).get("vehicle_type", "") for k in ([current] if current else plate_keys) if k), "")
        base = {**res, "status": "found", "shared": False, "question": None, "missing": [], "plate": res["plate"]}
        if key:                                               # registered, but for another plate
            rec = reg.get(key) or {}
            r = {**base, "driver_key": key, "candidates": [{"key": key, "name": rec.get("name", ""), "plate": res["plate"],
                                                             "score": 9, "why": "licence"}],
                 "evidence": ["driver taken from the licence"] + list(res.get("evidence") or [])}
            return r, "", vtype, drivername.OTHER_THAN_REGISTER, ""   # the truck's type, not his other vehicle's
        r = {**base, "driver_key": None, "candidates": [],
             "evidence": ["driver taken from the licence", "driver not in the registry"] + list(res.get("evidence") or [])}
        return (r, name.upper(), vtype, drivername.NOTE[drivername.LICENCE],
                "New driver (not in the register), name read from the licence")

    def _resolve_ocr(self, texts: list[str]) -> dict:
        reg, found, others = self.registry(), {}, []
        for t in texts:
            r = resolve(reg, t, None, plate_source="ocr")
            if r["status"] == "found":
                found.setdefault(r["driver_key"], r)
            else:
                others.append(r)
        if len(found) == 1:
            r = next(iter(found.values()))
            return {**r, "evidence": ["plate read from the photo"] + r["evidence"]}
        if len(found) > 1:
            cands = [c for r in found.values() for c in r["candidates"][:1]]
            return {"status": "ambiguous", "driver_key": None, "candidates": cands, "plate": "",
                    "evidence": ["the photos show more than one registered plate"], "warnings": [], "missing": [],
                    "question": "The photos show more than one plate. Which plate is the truck leaving today?",
                    "shared": False}
        amb = [r for r in others if r["status"] == "ambiguous"]
        if amb:
            return amb[0]
        cands = list({c["key"]: c for r in others for c in r["candidates"]}.values())[:3]
        return {"status": "not_found", "driver_key": None, "candidates": cands,
                "plate": next((r["plate"] for r in others if r["plate"]), ""),
                "evidence": ["the plate read from the photo is not in the registry"], "warnings": [],
                "missing": ["driver name"], "question": None, "shared": False}

    # ------------------------------------------------------------ shared
    def _expiry(self, rec: dict) -> tuple[list[str], bool]:
        findings = rules.expiry_findings(rec.get("expiry") or {}, self._today(), int(self.s["expiry_soon_days"]))
        return rules.expiry_decision(findings, self.s["expired_policy"])

    def _issue(self, ptype: str, requester_key: str, warnings: list, res: dict, render, summary: dict, pages: int,
               revise_no: str = "") -> dict:
        revising = False
        try:
            ledger = Ledger.from_settings(self.s)
            if revise_no and ptype == rules.MATERIAL_EXIT:
                # an EDIT: the same number, only for a draft this requester was issued AND the approvals engine still has
                # waiting for their YES (a YES / NO that came first ends the edit: never overwrite a pass in progress)
                live = self.revisable(int(revise_no), requester_key) if callable(self.revisable) else True
                if not (ledger.owns(int(revise_no), requester_key) and live):
                    return {**_result("edit_gone", ptype, display="The pass is no longer waiting for your YES."),
                            "draft_id": f"{self.s['number_prefix']}{int(revise_no)}"}
                number, revising = int(revise_no), True
            else:
                number = ledger.reserve(requester_key, ptype, now=self._clock())
        except (LedgerError, ConfigError):
            return _blocked(ptype, "Pass numbering is not set up. Please tell the admin.")
        draft_id = f"{self.s['number_prefix']}{number}"
        if not DRAFT_RE.fullmatch(draft_id):
            return _blocked(ptype, "Pass numbering is not set up. Please tell the admin.")
        date = self._today().strftime("%d/%m/%Y")
        pdf = render(draft_id, date)
        n_pages = builder.page_count(pdf)
        if n_pages != pages or _pdf_has_banned(pdf):
            return _blocked(ptype, "The draft failed its page check, so it was not saved.")
        out = self._requester_dir(requester_key, "out_dir")
        new_sha = hashlib.sha256(pdf).hexdigest()
        if revising and _same_sha(out / f"{draft_id}.json", new_sha):
            # the rebuilt pass is byte for byte the one the engine already holds: nothing is written or re-registered, so
            # the engine's record and the PDF the CM will get can never disagree
            summary = {"pass_no": draft_id, "pass_type": rules.PASS_NAMES[ptype], "date": date, **summary,
                       "signed": False, "warnings": warnings}
            return {**_result("draft_ready", ptype, draft_id=draft_id, warnings=warnings, evidence=res.get("evidence", []),
                              summary=summary, display=_draft_display(ptype, summary, warnings, self._handed_off(ptype))),
                    "unchanged": True}
        stem = f"{draft_id}.rev" if revising else draft_id   # a revision is swapped in only once the engine accepts it
        builder.write_pdf(out / f"{stem}.pdf", pdf)
        meta = {"draft_id": draft_id, "pass_type": ptype, "date": date, "driver": summary.get("driver", ""),
                "plate": summary.get("plate", ""), "items": list(summary.get("items") or [])[:30],
                "warnings": warnings, "pages": n_pages, "signed": False, "photos": summary.get("photos") or {},
                "sha256": new_sha,
                "created": _dt.datetime.fromtimestamp(self._clock(), DUBAI).isoformat(timespec="seconds")}
        atomic_write_bytes(out / f"{stem}.json", json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"))
        summary = {"pass_no": draft_id, "pass_type": rules.PASS_NAMES[ptype], "date": date, **summary,
                   "signed": False, "warnings": warnings}
        return _result("draft_ready", ptype, draft_id=draft_id, warnings=warnings, evidence=res.get("evidence", []),
                       summary=summary, display=_draft_display(ptype, summary, warnings, self._handed_off(ptype)))

    def _handed_off(self, ptype: str) -> bool:
        """True when the pilot will hand this draft to the approvals engine (Material Exit Pass only)."""
        return self.approvals_on and ptype == rules.MATERIAL_EXIT


# ---- the draft card's "Please check" lines: a Draft's `uncertain` codes -> a short fixed vocabulary (flow.py holds the words)
_CHECK_ORDER = ("item_photo", "item_vehicle", "plate_number", "plate_emirate", "plate_code", "driver_missing", "driver",
                "vehicle", "material", "expiry", "photo", "unclear", "truncated")
_CHECK_OF = (("material_guessed_from_photo", "item_photo"), ("material_from_vehicle", "item_vehicle"),
             ("plate_number", "plate_number"), ("plate_conflict_offline", "plate_number"),
             ("plate_unclear_offline", "plate_number"), ("plate_emirate", "plate_emirate"), ("plate_code", "plate_code"),
             ("lowbed_driver_unknown", "driver_missing"), ("lowbed_driver", "driver"), ("driver", "driver"),
             ("vehicle", "vehicle"), ("material", "material"), ("expiry", "expiry"), ("photo_unclear", "photo"),
             ("read_uncertain", "unclear"), ("photos_truncated", "truncated"))
_TYPED_DROPS = {"plate": ("plate_number", "plate_emirate", "plate_code"), "driver": ("driver", "driver_missing"),
                "vehicle": ("vehicle",), "material": ("item_photo", "item_vehicle", "material")}
_MISSING_DROPS = {"plate": ("plate_number", "plate_emirate", "plate_code"), "material": ("item_photo", "item_vehicle", "material")}


def _same_sha(meta_path: Path, sha: str) -> bool:
    """True when the draft's sidecar already records this PDF sha256 (the rebuild changed nothing)."""
    try:
        return json.loads(meta_path.read_text(encoding="utf-8")).get("sha256") == sha
    except (OSError, ValueError, AttributeError):
        return False


def check_keys(uncertain, typed: set, missing: list, has_driver: bool = True, emirate_assumed: bool = False) -> list[str]:
    """The check keys (fixed vocabulary, best first) for a Draft's `uncertain` codes. What the person typed settles its
    own checks; a field that is missing is asked in the card's question, never as a check as well."""
    found = set()
    for code in uncertain or []:
        for prefix, key in _CHECK_OF:
            if code == prefix or code.startswith(prefix + "_"):
                found.add(key)
                break
    for field in typed:
        found -= set(_TYPED_DROPS.get(field, ()))
    for field in missing:
        found -= set(_MISSING_DROPS.get(field, ()))
    if emirate_assumed:                               # a typed number with no emirate took the read emirate: say so
        found.add("plate_emirate")
    if not has_driver:                                # nobody on the pass: say so, whatever the read thought of the name
        found = (found - {"driver"}) | {"driver_missing"}
    return [k for k in _CHECK_ORDER if k in found]


def plate_res_known(res) -> bool:
    """The register holds this plate (found or shared): not a new vehicle."""
    return bool(res and res.get("status") in ("found", "ambiguous"))


# ---------------------------------------------------------------- helpers
def _parse_args(args) -> dict:
    if not isinstance(args, dict):
        raise InputError("args")

    def text(k):
        v = args.get(k)
        if v is None:
            return ""
        if not isinstance(v, (str, int)):
            raise InputError(k)
        return str(v).strip()[:MAX_TEXT]

    ids = args.get("photo_ids") or []
    items = args.get("items") or []
    if not isinstance(ids, list) or len(ids) > MAX_PHOTOS or not all(isinstance(i, str) for i in ids):
        raise InputError("photo id")
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise InputError("items")
    clean = []
    for it in items:
        if isinstance(it, str):
            it = {"name": it}
        if not isinstance(it, dict) or not isinstance(it.get("name", ""), str):
            raise InputError("items")
        q = it.get("quantity")
        row = {"name": str(it.get("name") or "")[:MAX_TEXT], "quantity": None if q is None else str(q)[:40]}
        if it.get("verbatim") is True:                # a delivery-note table row: shown as read, never reparsed
            row["verbatim"] = True
        clean.append(row)
    pt = text("pass_type")
    known = {"material_exit": rules.MATERIAL_EXIT, "gate_access": rules.GATE_ACCESS}
    return {"plate": text("plate"), "driver_name": text("driver_name"), "photo_ids": list(dict.fromkeys(ids)),
            "items": clean, "reason": text("reason"), "pass_type": known.get(pt.lower()), "pass_type_text": pt,
            "best_photo_id": text("best_photo_id") or None, "vehicle_type": text("vehicle_type"),
            "list_plate": text("list_plate") if listread.PLATE_HINT_RX.fullmatch(text("list_plate")) else "",
            "check": text("check") if listread.CHECK_RX.fullmatch(text("check")) else "",
            "list_photos": [i for i in (args.get("list_photos") or []) if isinstance(i, str)][:16]
            if isinstance(args.get("list_photos"), list) else [],
            "applied_for": text("applied_for"), "reread": args.get("reread") is True,
            "revise_no": re.sub(r"\D", "", str(args.get("revise_no") or ""))[:9],
            "confirmed_plates": [re.sub(r"\D", "", str(x))[:6] for x in (args.get("confirmed_plates") or [])
                                 if isinstance(x, (str, int))][:4] if isinstance(args.get("confirmed_plates"), list) else [],
            "reject_plates": [re.sub(r"\D", "", str(x))[:6] for x in (args.get("reject_plates") or [])
                              if isinstance(x, (str, int))][:8] if isinstance(args.get("reject_plates"), list) else [],
            "need_id": bool(args.get("need_id")), "contact": text("contact"),
            "unread_driver": bool(args.get("unread_driver")),
            "rejected_drivers": [str(x)[:MAX_TEXT] for x in args.get("rejected_drivers") or []
                                 if isinstance(x, str)][:8] if isinstance(args.get("rejected_drivers"), list) else []}


def _is_vehicle_card(lines: list[dict], faces=None) -> bool:
    """A vehicle licence (mulkiya) photo: it shows a vehicle licence face. The back of a driving licence says
    'Permitted Vehicles' and is not one."""
    faces = ocr.card_faces(lines) if faces is None else faces
    return bool(faces & {"vl_front", "vl_back"}) or (not faces and ocr.card_kind(lines) == "vl")


def _fill_missing_faces(cards: dict, snaps: list[tuple]) -> tuple[dict, int]:
    """A card face missing from the registry is filled with the requester's own photo of THAT face (a driving licence is
    never an Emirates ID, a back never a front). A photo that shows one face wins over a photo of two cards, which is
    used only for a face nothing else shows. Stored cards are never replaced. snaps: [(faces shown, path)].
    -> (faces, how many faces were filled)."""
    out, used = dict(cards), 0
    for face in FACES:
        if face in out:
            continue
        best = None
        for faces, path in snaps:
            if face in faces and (best is None or len(faces) < len(best[0])):
                best = (faces, path)
        if best:
            out[face] = best[1]
            used += 1
    return out, used


def _one_full_plate(res: dict) -> bool:
    """The register settled ONE plate with its emirate: found, or ambiguous only because that one plate is shared by
    drivers with equal dates. A number that matches different plates (DUBAI 90003 / SHARJAH 90003) is not: the plate
    question stays, whatever the cards say."""
    if res["status"] == "found":
        p = parse_plate(res.get("plate") or "")
        return bool(p and p.emirate)
    if res["status"] != "ambiguous" or not res.get("candidates"):
        return False
    plates = {(parse_plate(c.get("plate") or "") or None) and parse_plate(c["plate"]).display()
              for c in res["candidates"]}
    one = next(iter(plates)) if len(plates) == 1 else None
    p = parse_plate(one or "")
    return bool(p and p.emirate)


def _driver_choice(plate: str, names: list[str]) -> dict:
    """The driver's cards name different people: 'Which driver?' with the names as numbered choices."""
    return {"status": "ambiguous", "driver_key": None, "plate": plate, "evidence": ["the driver cards name different people"],
            "candidates": [{"name": n, "plate": plate, "why": "driver card"} for n in names], "warnings": [],
            "missing": [], "question": "Which driver is it? " + "; ".join(f"{i}. {n}" for i, n in enumerate(names, 1)),
            "shared": False}


def _this_trucks_cards(cards: dict, rec: dict, plate: str) -> tuple[dict, bool]:
    """The stored cards without the vehicle licence when it may be another truck's: the pass's plate differs from the
    register's plate for this driver (the one the stored licence belongs to), or either is unknown."""
    mine, shown = parse_plate(rec.get("plate") or ""), parse_plate(plate or "")
    if not any(f.startswith("vl") for f in cards) or (mine and shown and compare(shown, mine)[0] == "exact"):
        return cards, False
    return {f: v for f, v in cards.items() if not f.startswith("vl")}, True


def _same_name(s) -> str:
    """norm_name keeps only A-Z (an Arabic name would be ''): a name with other letters is compared as written."""
    s = str(s or "")
    if re.search(r"[^\W\d_A-Za-z]", s):
        return " ".join(s.split()).casefold()
    return norm_name(s)


def _stored_driver(reg, key, typed: str, a: dict) -> tuple[str, str]:
    """The ONE rule for every path: whose stored ID may go on this pass? key: the driver the plate points to (None:
    none); typed: the name typed or read ('': none). -> ('use', key) | ('ask', key) | ('none', '').
    The plate's driver is used unasked only when the request names NO driver: a name we could not read asks."""
    full, unsure = name_match(reg, typed) if typed else ("", "")
    if unsure and unsure not in a["rejected_drivers"]:
        return "ask", unsure
    if typed and key and key not in a["rejected_drivers"] and _same_name(typed) in (
            _same_name(key), _same_name((reg.get(key) or {}).get("name"))):
        return "use", key                    # the plate's driver typed in full, even when a second record has the name
    blocked = a["need_id"] or key in a["rejected_drivers"]       # after a NO the plate alone names nobody
    if full and (key in (None, full) or blocked):
        return "use", full
    if not key or blocked:
        return "none", ""
    return ("ask" if typed or a["unread_driver"] else "use"), key                      # a name that is not the plate's driver: ask


def _ask_driver(ptype: str, reg, key: str, warnings: list, typed: str = "") -> dict:
    """Ask before this stored driver's ID is used. typed: another person's full name, kept after a NO."""
    name = (reg.get(key) or {}).get("name", "")
    keep = typed if _full_name(typed) and name_match(reg, typed)[1] != key else ""
    return {**_result("needs_input", ptype, missing=["driver confirm"], warnings=list(warnings),
                      display=f"*Confirm the driver*\nIs the driver {name}? Send the full name to confirm."),
            "ask_driver": {"key": key, "name": name, "keep": keep}}


def _need_driver_id() -> dict:
    return _result("needs_input", rules.MATERIAL_EXIT, missing=["driver id"],
                   display="*Driver ID needed*\nSend a photo of the driver's ID card.")


def _no_driver(res: dict, plate: str) -> dict:
    """The plate is settled (typed, or read clearly) but nobody is known for it: the one question is the driver."""
    if res["status"] == "not_found":
        return {**res, "plate": res.get("plate") or plate}
    return {**res, "status": "not_found", "plate": plate, "missing": ["driver name"], "candidates": []}


def _register_clash(reg, plate: str) -> str:
    """A register plate with the same number as `plate` but another emirate or code: the plate as the register has it."""
    q = parse_plate(plate)
    for key in reg.drivers:
        for plate_s, _ in reg.plates(key):
            p = parse_plate(plate_s)
            if p and q and p.number == q.number and (
                    (p.emirate and q.emirate and p.emirate != q.emirate)
                    or (p.code and q.code and p.code_folded != q.code_folded)):
                return p.display()
    return ""


def _full_name(name: str) -> bool:
    """Two or more words of letters, no digits: a driver's name (a phone number or one word is not)."""
    words = str(name or "").split()
    return len(words) >= 2 and all(len(w) >= 2 and re.fullmatch(r"[^\W\d_]+(?:[.'\-][^\W\d_]+)*\.?", w) for w in words)


def reg_plate_missing(reg, plate: str) -> bool:
    """True when the register holds no plate that looks like this one."""
    return resolve(reg, plate, None)["status"] == "not_found"


def _draft_no(stem: str) -> int:
    m = re.search(r"(\d+)$", stem)
    return int(m.group(1)) if m else -1


def _emirate_hint(lines: list[dict]) -> str:
    found = {p.emirate for ln in lines for p in [parse_plate(ln["text"] + " 000")] if p and p.emirate}
    return next(iter(found)) if len(found) == 1 else ""


def _flag_warnings(rec: dict) -> list[str]:
    out = []
    for flag in rec.get("flags") or []:
        for prefix, text in FLAG_WARNINGS:
            if str(flag).upper().startswith(prefix) and text not in out:
                out.append(text)
    return out


def _pdf_has_banned(pdf: bytes) -> bool:
    import pymupdf
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        return any(rules.contains_banned(pg.get_text()) for pg in doc)
    finally:
        doc.close()


def _result(status, ptype, draft_id=None, missing=None, warnings=None, evidence=None, candidates=None,
            question=None, summary=None, display="", suggestions=None) -> dict:
    tool = "access_pass_prepare" if ptype == rules.GATE_ACCESS else "gatepass_prepare"
    display = rules.clean_text(display) if rules.contains_banned(display) else display
    return {"tool": tool, "status": status, "pass_type": ptype, "draft_id": draft_id, "missing": missing or [],
            "warnings": warnings or [], "evidence": evidence or [], "candidates": candidates or [],
            "question": question, "summary": summary or {}, "display": display, "note": NOTE,
            "suggestions": list(suggestions or [])}


def _blocked(ptype, text) -> dict:
    return _result("blocked", ptype, display=f"*Pass not prepared*\n{text}")


def _expiry_blocked(ptype, warnings) -> dict:
    expired = [w for w in warnings if w.startswith("WARNING:")]
    return _result("blocked", ptype, warnings=warnings,
                   display="\n".join(["*Pass not prepared*"] + expired + ["Need: a valid card on file."]))


def _unresolved(ptype, res: dict, extra_missing: list, warnings=None, suggestions=None) -> dict:
    cands = [{"name": c.get("name", ""), "plate": c.get("plate", ""), "why": c.get("why", "")} for c in res["candidates"][:3]]
    status = res["status"]
    if status == "ambiguous":
        display = res["question"] or "Which driver is it?"
        missing = []
    elif status == "not_found":
        missing = (res["missing"] or ["driver name"]) + extra_missing
        head = f"*No driver found for plate {res['plate']}*" if res.get("plate") else "*Driver not found*"
        lines = [head]
        if cands:
            lines.append("Closest: " + "; ".join(f"{c['name']} ({c['plate']})" for c in cands))
        lines.append(rules.missing_line(missing))
        display = "\n".join(lines)
    else:
        missing = (res["missing"] or ["plate or driver name"]) + extra_missing
        display = rules.missing_line(missing)
    return _result(status, ptype, missing=missing[:rules.MAX_ASK_ITEMS], warnings=list(res.get("warnings", [])) + (warnings or []),
                   evidence=res.get("evidence", []), candidates=cands, question=res.get("question"), display=display,
                   suggestions=suggestions)


def _draft_display(ptype: str, s: dict, warnings: list, handed_off: bool = False) -> str:
    lines = [f"*{rules.PASS_NAMES[ptype]} draft ready*", f"Pass no: {s['pass_no']}", f"Driver: {s.get('driver', '')}",
             f"Plate: {s.get('plate', '')}"]
    if s.get("items"):
        lines.append(f"Items: {len(s['items'])}")
    if "photos" in s:
        lines.append("Truck photo on page 1: " + ("yes" if s["photos"].get("page1") else "none"))
    lines.append(f"Driver cards: {s.get('cards', '')}")
    lines += [w for w in warnings if w not in LOG_ONLY_WARNINGS and not w.startswith(LOG_ONLY_PREFIXES)]
    lines.append(APPROVAL_LINE if handed_off else UNSIGNED_LINE)
    return "\n".join(lines)
