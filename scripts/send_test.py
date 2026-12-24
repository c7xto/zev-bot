"""Send exactly ONE fixed test text to the owner through the outbox.

  python scripts/send_test.py              print the gate verdicts only (reads /api/health and the
                                           bridge's whatsapp.db read-only); sends nothing
  python scripts/send_test.py --i-confirm  send, only if every gate passes; refuses otherwise

The text is fixed. The recipient is owner_jid from config.local.json and is printed masked only.
One test send per day (idempotency key send_test:<date>); a second run the same day is refused.
Stop the pilot loop (python -m zevbot.pilot) before running this.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from zevbot.bridge import BridgeClient, NonLoopbackHost  # noqa: E402
from zevbot.config import load_config, mask_id  # noqa: E402
from zevbot.outbox import Outbox  # noqa: E402
from zevbot.state import StateStore  # noqa: E402

TEST_TEXT = "Zev Bot pilot test message. No reply needed."


def main(argv=None, cfg=None, bridge=None, state=None, linked_reader=None, stop_file=None, out=print,
         clock=time.time, exposure_check=None) -> int:
    ap = argparse.ArgumentParser(description="one fixed test send to the owner")
    ap.add_argument("--i-confirm", action="store_true", help="really send (all gates must pass)")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    cfg = cfg if cfg is not None else load_config(a.config)
    try:
        bridge = bridge or BridgeClient(cfg["bridge"]["host"], cfg["bridge"]["port"])
    except NonLoopbackHost as e:
        out(f"REFUSED: {e}")
        return 2
    state = state or StateStore(recover=False)     # the running bot's rows are not ours
    outbox = Outbox(cfg, state, bridge=bridge, linked_reader=linked_reader, clock=clock, stop_file=stop_file,
                    log=out, exposure_check=exposure_check)
    owner = cfg.get("owner_jid")
    now = clock()
    out(f"recipient: {mask_id(owner)}  mode: {'LIVE' if outbox.live else 'DRY-RUN'}")
    report = outbox.gate_report(owner, now, full=True)
    report.append(("bind_loopback_only", *outbox.bind_loopback_only()))  # always shown, even if health failed
    for name, ok, why in report:
        out(f"  gate {name:<18} {'PASS' if ok else 'FAIL'}  {why}")
    failed = [n for n, ok, _ in report if not ok]
    if failed:
        out(f"REFUSED: gate(s) failed: {', '.join(failed)}. Nothing was sent.")
        return 1
    if not a.i_confirm:
        out("All gates pass. Re-run with --i-confirm to send the one test message.")
        return 0
    item = outbox.enqueue(owner, TEST_TEXT, f"send_test:{date.fromtimestamp(now).isoformat()}", now)
    if item["status"] != "queued":
        out(f"REFUSED: {item['reason']}. Nothing was sent.")
        return 1
    res = outbox.flush()[0]
    out(f"result: {res['status']} ({res['reason']})")
    if res["status"] == "unknown":
        out("Delivery UNKNOWN: check the owner's phone. Do not resend automatically.")
    return 0 if res["status"] == "sent" else 1


if __name__ == "__main__":
    sys.exit(main())
