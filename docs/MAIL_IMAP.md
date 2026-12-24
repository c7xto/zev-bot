# Mail over IMAP

Connect any mailbox (Gmail with an app password, Outlook / Microsoft 365, or any IMAP host) as the mail source. The
connector (`zevbot/connectors/mail_imap.py`) fills the **same local mail index** the Gmail path fills
(`paths.gmail_index`), so mail answers, attachment requests, timelines and the Sync card work unchanged. Standard
library only: no paid service, no new pip dependency.

It is **off unless `mail.connector` is `"imap"`**. A config with no `mail` key (or `"gmail"`) behaves exactly as before.

## Set up

1. Create an app password (Gmail: Google Account, Security, 2-Step Verification, App passwords) or use the mailbox
   password your host allows for IMAP. Gmail and Microsoft 365 may need IMAP enabled in the mailbox settings.
2. Add to `config.local.json` (never the password):

   ```json
   "mail": {
     "connector": "imap",
     "imap": {
       "host": "imap.gmail.com",
       "port": 993,
       "ssl": true,
       "username": "you@example.com",
       "folders": ["INBOX"],
       "since_days": 90
     }
   }
   ```

   Common hosts: `imap.gmail.com`, `outlook.office365.com`, `imap.mail.yahoo.com`; port 993 with `ssl` true.
3. Give the password to the process that runs the sync, outside the config:
   * environment variable `ZEVBOT_IMAP_PASSWORD` (or the name in `mail.imap.password_env`). Windows: `setx ZEVBOT_IMAP_PASSWORD "app-password"` once for the user, then start a
     new terminal / re-run the install script so scheduled tasks see it.
   * or the OS keyring, when the optional `keyring` package is installed: `python -m keyring set zevbot-imap you@example.com`
     (service `zevbot-imap`, user = `mail.imap.username`). The environment variable wins when both exist.
   The password is never read from `config.json`, never written to a file by the bot and never logged.
4. Check the login (counts folders, imports nothing):
   `python -m zevbot.connectors.mail_imap check --config config.local.json`
5. Set `paths.gmail_index` (the local index file) as for any mail source and, for the document-control views, the
   `gmail.consultant_domains` / `gmail.company_domains` lists (they decide which mail is a submission or a return; the
   key keeps its old name).

## What a round does

The existing sync round (`python -m zevbot.dc.autosync`, task ZevBot-DCSync) runs
`python -m zevbot.connectors.mail_imap sync` instead of the Gmail fetch script. The schedule is the sync schedule:
`dc_sync.mail_every_hours` (default 4, minimum 1), the `dc_sync.window`, the wake-up rule and an admin's on-demand sync.
No model call and no subscription usage: IMAP is read directly.

Per folder:

* The folder is opened **read-only** (EXAMINE) and every fetch is `BODY.PEEK`. The connector never deletes, moves, flags,
  stores or marks mail read. The only commands it sends are LOGIN, EXAMINE, UID SEARCH, UID FETCH and LOGOUT.
* **First sync:** everything since `since_days` (default 90). **Next syncs:** only UIDs above the last one stored for
  that folder (`imap_state.sqlite`, next to the index, outside Git).
* **UIDVALIDITY** is stored with the last UID. If the server changes it (folder rebuilt or migrated), the since window is
  read again. Index ids come from the `Message-ID` header, not the UID, so a re-read updates the same rows: no
  duplicates. Copies of one message in two folders are one index row.
* The state moves only after the import succeeded, so a failed round loses nothing and repeats.
* Pacing: `gap_s` (0.3 s) between fetches and `max_per_run` (300) messages per round. A capped round (or a fetch the
  server refused) imports what it read, holds the index cursor (exit 10, "partly fetched, continues next round") and the
  next round carries on from the last UID. A message the server refuses for 3 rounds is skipped and counted
  (`given_up`, shown in the sync log and on the Sync card), but only while another message of the folder still reads,
  so a server fault never loses mail.

What is stored per message is what the Gmail path stores: id, thread id (from `References` / `In-Reply-To`), date, subject
(300 characters), sender display name and domains, references found in the subject, direction, and a 160-character snippet
taken from the start of the body. Drafts and messages flagged deleted are skipped. No full bodies, no addresses.

## Attachments

Asking for a mail attachment (`mail_files.enabled`, see `docs/MAIL_FILES.md`) works as with Gmail: the local index finds the
message; the connector then opens its folder read-only, lists the attachments from the message structure and downloads
only the allowed ones (`pdf xlsx xlsm xls docx doc dwg jpg jpeg png zip`, within the size limit, bytes that look like their
extension), with the same cache, pacing and caps. With the IMAP connector this fetch needs no `transmittals.gmail_fetch`;
set `mail_files.gmail_fetch` to `false` to turn it off. If the folder was rebuilt (UIDVALIDITY changed) the message is found
again by its `Message-ID`.

## When something is wrong

The round never crashes the sync: it prints a code, the Sync card shows one line, and the next round retries.

| Code (printed / logged)          | Exit | Meaning and fix                                                          |
|----------------------------------|------|--------------------------------------------------------------------------|
| `imap_password_missing`          | 12   | No env var / keyring entry. Set `ZEVBOT_IMAP_PASSWORD` (see Set up 3).   |
| `imap_host_missing`, `imap_username_missing` | 12 | `mail.imap.host` / `username` empty.                        |
| `imap_no_index_path`             | 12   | `paths.gmail_index` is not set.                                          |
| `imap_login_failed`              | 4    | Wrong user / password, or IMAP / app passwords not enabled for the mailbox. |
| `imap_connect_failed`            | 4    | Host, port or `ssl` wrong, or no network.                                 |
| (exit 10)                        | 10   | Partial round; nothing to fix, it continues next round.                   |

A folder name the server does not know is counted (`folders_failed`) and skipped; use the names `check` shows (plain ASCII
names; folders with accents need the server's own encoding and are not supported yet). Logs and printed output hold counts and
these codes only: never a subject, a sender, an address or the password; the user name appears only masked (`j***@example.com`).

## Limits

* Plain `ssl: false` (no TLS) is allowed for a local test server only; the password then travels in clear text.
* Threads are approximated from `References` / `In-Reply-To`; there are no labels (the folder name is the label).
* Gmail-only extras are not part of IMAP: the attachment backfill (`scripts/dc_gmail_backfill.py`) and the transmittal
  cover-mail scan (`transmittals.gmail_fetch`) keep using the Gmail connector and stay off for an IMAP install.
* OAuth sign-in (Microsoft accounts that disallow passwords entirely) is not supported; use an app password.
