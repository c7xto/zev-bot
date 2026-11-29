"""The bot's "brain" page: counts-only snapshots of what the bot knows, can do and has learned, kept outside Git.

    python -m zevbot.brain.snapshot      writes <state>/brain/brain.json, appends to history.jsonl, renders brain.html
    python scripts/brain_page.py        renders brain.html again from the files already there

Everything is counts and labels. Never a subject, a name, a phone number, an address or message text (docs/BRAIN.md).
"""
