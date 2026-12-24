"""Local-only gate pass registry check against the REAL configured files (read-only). COUNTS ONLY.

    python scripts/gatepass_check.py              # uses config.local.json
    python scripts/gatepass_check.py --config x   # another config file

Reads gatepass.registry_dir and gatepass.cards_dir through zevbot/config.py, validates drivers.json and
history_passes.json, and prints counts: drivers, plates, shared plates, card faces on disk, expiry warnings
by card type, registry flags by kind, and whether pass numbering is configured. It never prints a name, a
plate, a phone number, an id number, a path or any other value from the files or the config. Nothing is
written, nothing is sent, nothing calls Claude or the network.
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from zevbot.config import load_config  # noqa: E402
from zevbot.gatepass import rules  # noqa: E402
from zevbot.gatepass.ledger import LedgerError, number_range  # noqa: E402
from zevbot.gatepass.registry import FACES, RegistryError, load_from_settings  # noqa: E402
from zevbot.gatepass.resolve import parse_plate  # noqa: E402
from zevbot.gatepass.service import dubai_today  # noqa: E402
from zevbot.gatepass.settings import ConfigError, settings  # noqa: E402

FLAG_KINDS = ("CARDS", "PLATE_SHARED_WITH", "MULTIPLE_PLATES_SEEN")


def report(cfg: dict, today=None) -> list[str]:
    today = today or dubai_today()
    try:
        s = settings(cfg)
        reg = load_from_settings(s)
    except (ConfigError, RegistryError) as e:      # messages name keys and positions, never values
        return [f"Registry: not readable ({e})"]
    out = []
    plates = Counter()
    for key in reg.drivers:
        p = parse_plate((reg.get(key) or {}).get("plate"))
        if p:
            plates[(p.emirate or "", p.code_folded or "", p.number)] += 1
    out.append(f"Registry: {len(reg)} drivers, {len(plates)} distinct plates, "
               f"{sum(1 for n in plates.values() if n > 1)} plates held by more than one driver, "
               f"{len(reg.history)} past passes")
    full = partial = none = lowres = 0
    for key in reg.drivers:
        n = len(reg.card_paths(key))
        full += n == len(FACES)
        partial += 0 < n < len(FACES)
        none += n == 0
        lowres += bool((reg.get(key) or {}).get("cards_lowres"))
    out.append(f"Cards on disk: {full} drivers with all 6 faces, {partial} partial, {none} none; "
               f"{lowres} marked low resolution")
    exp = Counter()
    for key in reg.drivers:
        for f in rules.expiry_findings((reg.get(key) or {}).get("expiry") or {}, today):
            exp[(f["doc"], f["kind"])] += 1
    docs = list(rules.DOC_LABELS) + sorted({d for d, _ in exp} - set(rules.DOC_LABELS))
    parts = [f"{rules.DOC_LABELS.get(d, 'other card')}: {exp[(d, 'expired')]} expired, {exp[(d, 'soon')]} within 30 days, "
             f"{exp[(d, 'unreadable')]} unreadable" for d in docs]
    out.append("Expiry warnings: " + "; ".join(parts))
    flags = Counter()
    for key in reg.drivers:
        for fl in (reg.get(key) or {}).get("flags") or []:
            flags[next((k for k in FLAG_KINDS if str(fl).upper().startswith(k)), "other")] += 1
    out.append("Flags: " + ", ".join(f"{k} {flags[k]}" for k in FLAG_KINDS + ("other",)))
    try:
        number_range(s)
        out.append("Pass numbering: configured")
    except LedgerError:
        out.append("Pass numbering: NOT configured (gatepass.number_start or gatepass.legacy_counter_last)")
    out.append(f"Expired policy: {s['expired_policy']}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--config", default=None, help="config file (default config.local.json)")
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    try:
        cfg = load_config(a.config)
    except (FileNotFoundError, ValueError) as e:
        print(f"Config: {e}")
        return 1
    for line in report(cfg):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
