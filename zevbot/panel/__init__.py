"""Local control panel for Zev Bot: a stdlib HTTP server bound to 127.0.0.1 only.

Pieces: auth.py (password, lockout, sessions), configsvc.py (the ONE validated write layer for
config.local.json, backups, masked audit log), status.py (dashboard, STOP_BOT, approvals and rules
adapters), server.py (HTTP, CSRF, Host check, CSP). See docs/PANEL.md.
"""
