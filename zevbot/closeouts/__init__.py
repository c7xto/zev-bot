"""HSE closeout tracker (legacy parity): SOR / NCR items with due dates, WhatsApp commands and an optional reminder run.

    add SOR <ref> <short text>     close <ref>     list open     (and Arabic equivalents)

State is a local JSON file outside Git (the pilot's state folder). Due rules, Dubai time, Sundays do not count:
SOR = 3 working days and it becomes an NCR when not closed by then; NCR = 48 working hours.
Reminders: every 3 days at 09:00, one compact list per recipient, through the normal Outbox, behind
`closeouts.reminders_enabled` (default false) and only to `closeouts.reminder_jids` (default empty). docs/CLOSEOUTS.md.
"""
