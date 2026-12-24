"""Zev Bot pilot path: WhatsApp bridge (pinned upstream) -> ingest -> isolated claude -p -> gated outbox.

See docs/PILOT.md. Nothing in this package sends unless SEND_ENABLED is exactly true AND DRY_RUN is
exactly false AND every outbox gate passes.
"""
