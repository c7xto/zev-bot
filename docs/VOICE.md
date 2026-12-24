# Voice notes

A WhatsApp voice note (English, Arabic or mixed) from an allowed sender is transcribed on this PC and then handled
exactly as if the sender had typed it: same router, same role permissions, same file / DC / gate pass / closeout
paths. Nothing is sent to any outside service and no paid API is used. Off by default.

Code: `zevbot/voice.py` (model, cards, proposals), hooked into `zevbot/pilot.py` (`_voice_events`).
Tests: `tests/zevbot/test_voice.py` (synthetic Ogg/Opus bytes and a fake model; no GPU, no model download).
Benchmark: `python -m scripts.voice_bench` (synthetic text-to-speech clips, in the temp folder, never in Git).

## How a note travels

1. The bridge (Go whatsmeow, 127.0.0.1, port `bridge.port`, default 8080) stores an incoming voice note in `bridge_data/store/messages.db`
   (`messages`: `media_type = 'audio'`, `filename` = `<hash>.ogg`, `url`, `media_key`, `file_sha256`,
   `file_enc_sha256`, `file_length`; no duration). The SSE event carries `media_type: "audio"`.
2. `zevbot/ingest.py` applies the same filters as for text (allowed sender, role that may chat with the model, age).
   A note from anyone else is dropped silently, with no download.
3. The job worker fetches the bytes with the bridge's existing media API, `POST /api/download_bytes`
   (`zevbot.media.MediaStore.fetch`: the bridge downloads and decrypts; no WhatsApp crypto in Python). The file is
   checked (extension, MIME, `OggS` magic, size) and saved under `paths.work_dir` (outside the repo).
4. The duration is read from the Ogg/Opus header (no decoding). Over `voice.max_seconds`, or a header that cannot be
   read: refused with a card, never transcribed. The header is not trusted: the decoder itself stops at
   `max_seconds` of audio (`too_long`), so a forged header cannot cost a full decode.
5. faster-whisper transcribes it (one at a time). The time budget is real: the model runs in a daemon thread that is
   waited for until the budget ends (ctranslate2 cannot be interrupted); on a timeout the thread is abandoned, the
   transcriber forgets that model and gets a new lock, so one hang never blocks later notes. The deadline is checked
   again after the lock is taken, and on the CPU the budget grows by 0.5 s per second of audio. The audio file is
   deleted straight afterwards, whatever the outcome.
   A hung transcription cannot be killed, so abandoned threads are tracked: while one is still running, new notes are
   refused with the "not read" card (never a second run next to it); finished ones are forgotten; when one is still
   running after 5 time budgets, voice is disabled until the bot restarts (logged). A waiter on a lock that was replaced retries on the current one.
   A swipe-reply keeps its quote: the pinned bridge stores `reply_to_message_id` for text, image, video and document
   messages but NOT for audio, so `zevbot/quotes.py` reads the quoted message id of a voice note from the raw protobuf the
   bridge keeps (`messages.raw_proto`: audioMessage.contextInfo.stanzaID). The transcript event keeps the note's own
   message id, so every quote lookup (cover sheet refs, topic / option / file picks, mail lists) works as for typed
   text. One wrapper level (view-once, ephemeral) around the audio message is unwrapped when finding the quote, never
   two; a quote that cannot be read simply means no quote. For a low-confidence note the quote is stored with the proposal and restored when the yes runs (the yes
   itself quotes the "I heard" card).
6. The audio event of the job is replaced by a text event holding the transcript (cut at `max_inbound_chars` like typed
   text), before routing. A voice note and photos sent together are one job (a spoken material plus an album is one
   gate pass request).
7. The transcript then meets the same deterministic desks as a typed message at intake: EDIT, an owner's DC
   correction, the SOR / NCR closeout desk and a bare "cancel" of an open gate pass request. If none takes it, it goes
   on to the router, the file / DC / gate pass paths and the model.

**Voice never approves.** The approvals interceptor (CM / RE / requester approval words) is not run on a transcript.
A transcript that is an approval word (ok / yes, a numbered no, override, status) is not acted on: one card says
approvals must be typed. Approver roles never reach this path at all.
Exception (owner, 23 Nov: "voice orders can sign directly too"): an owner / admin's gate pass SIGN order ("put RE sign",
"approve RE", "sign as CM", Arabic too; the strict parser in `zevbot/approvals/adminsign.py`, so a status, a question or a
negation never signs) is always repeated back ("Sign as ...?") and signs only after a typed or a clear spoken yes. A
low-confidence transcript gets the usual "I heard ..." card instead, and its typed yes signs.

The desks that WRITE state (EDIT, an owner's DC correction, an add / close of a SOR or NCR, a cancel of an open gate pass
request) need `voice.desk_min_confidence` (default 0.45); between that and `voice.min_confidence` (0.25) such a note gets
the "I heard" card first (the "type it" card when a pass or request is waiting). Routing to the model, file sends and
gate pass drafts keep 0.25.

Two exceptions to "same as typed", both about the "I heard" card (below):
- A short yes that answers a stored "I heard" card is never shown to the approvals interceptor (where a yes approves a
  waiting pass): the pilot checks, at intake and without using it up, whether the quote or the bot's last message is a
  stored card, and if so skips the interceptor, exactly as a plate pick does. The yes then runs the transcript.
- A doubtful note from a sender who has a pass waiting (an approvals draft or an open gate pass request) never gets
  that card, because the next typed yes would approve the pass: it gets the "type it" card instead.

## What the sender sees

No echo by default: a clear note is simply answered like text (one message). Otherwise exactly one card, in the house
style (`zevbot/housestyle.py`, English or Arabic by the transcript):

```
🎙️ *Voice note*
💬 *I heard:* send me the latest R F I log
_Reply yes to continue, or type it._
```

- Low confidence (`exp(avg log-prob) < voice.min_confidence`, default 0.25: the ONLY trigger, the detected language does
  not matter): the card above. Nothing runs. Above the threshold a note always runs directly, including one that leads to a
  file send or a gate pass action. The
  transcript is kept for 15 minutes in `voice_proposals.json` in the state folder (outside Git). A short *yes* (English
  or Arabic) that replies to the card, or follows it as the bot's last message within five minutes, runs the transcript
  once. Anything else the sender types is just a normal message. The note itself is never acted on at low confidence,
  including a spoken "yes".
- Unclear / empty / no speech, a failed read, or the model busy: one card ("Voice note unclear / not read", note, "Please
  type your message"). A doubtful transcript that is longer than the card shows (300 characters) also gets the "type it"
  card ("Voice note not used"), never a confirmable one.
- A spoken "status" gets its own card ("Pass status has to be typed"). A spoken bare no / cancel gets the approval card
  while the approvals engine has a pass waiting for that sender (their go-ahead, or their CM / RE approval); with only an
  open gate pass request it still cancels that request, as typed.
- At most ONE voice card per job, however many notes it holds. Notes after the first card are still used when they work;
  after a busy / failed / timed-out model the rest of the job's notes are not transcribed.
- Over the limit: "Voice note too long" with the limit. Audio that did not download: "Voice note not received".

## Config (`config.example.json`, block `voice`)

| key | default | meaning |
|---|---|---|
| `enabled` | `false` | only the boolean `true` turns it on; needs `media.enabled` and `paths.work_dir` |
| `model` | `"small"` | faster-whisper model name (`small`, `medium`, `large-v3-turbo`, ...); must be in the local cache |
| `device` | `"auto"` | `auto`: CUDA when it works, else CPU int8; `cuda`; `cpu`. CUDA failing at load or first run falls back to CPU |
| `compute_type` | `"auto"` | auto: `float16` on CUDA, `int8` on CPU |
| `max_seconds` | `180` | longest note (5 to 600) |
| `max_bytes` | 5 MiB | largest file (also capped by `media.max_bytes.audio`) |
| `time_budget_s` | `45` | waiting for the model plus transcribing (on the CPU plus 0.5 s per second of audio); over it: `busy` / `timeout` card |
| `idle_unload_s` | `300` | the model is unloaded after this long without a note (0 = after every note) |
| `desk_min_confidence` | `0.45` | the higher bar for the desks that WRITE state (EDIT, an owner's DC correction, an add / close SOR or NCR, a cancel of an open gate pass request): below it the "I heard" card is sent first. Routing to the model, file sends and gate pass drafts keep `min_confidence` |
| `min_confidence` | `0.25` | below it the "I heard" card is sent instead of acting (real notes with correct text scored 0.47 and 0.49) |
| `language` | `null` | force `"en"` or `"ar"`; null detects per note |
| `allow_download` | `false` | true lets the bot fetch a missing model from Hugging Face once; false = local cache only |
| `cuda_dll_dirs` | `[]` | extra folders holding `cublas64_12.dll` |

Privacy: the transcript is never written to a log (the log line has duration, time, language, confidence, character
count and device only). Audio files live in the work folder only while a note is transcribed.

## Model and device (measured 18 Nov 2026, RTX 4050 Laptop 6 GB, 15 GB RAM, Windows 11, faster-whisper 1.2.1, ctranslate2 4.8.2)

Six synthetic English clips (1 to 13 s, Windows SAPI voices, Opus 24 kbps like WhatsApp), model `small` (multilingual,
about 480 MB, `Systran/faster-whisper-small`), beam 1, VAD on:

| device / type | cold first note | warm per clip (isolated run) | warm total, 6 clips (loaded PC) |
|---|---|---|---|
| CUDA float16 | 2.4 s load + first run | 0.28 to 0.56 s | 2.0 s (6.5 s while other work used the GPU) |
| CUDA int8_float16 | 1.9 s load | 0.27 to 0.56 s | 2.5 s (7.3 s loaded) |
| CPU int8 | 1.9 s load | 3.4 to 4.8 s | 23 s |

Accuracy was the same on all three except tiny differences ("SDLA 0043" vs "SDLA N0043") and the confidence of the
shortest clip. Chosen: **`small`, CUDA, float16** (CPU int8 as the fallback, about 4 s per note, still inside the
budget). VRAM is held only while the model is loaded. `medium` and `large-v3-turbo` were not downloaded (over the
approved size); set `voice.model` and `voice.allow_download` to try one.

CUDA needs `cublas64_12.dll`. The bot looks in a fixed order at `voice.cuda_dll_dirs` (absolute folders only), the pip
`nvidia-cublas-cu12` package in the interpreter's site-packages, then the Ollama install
(`%LOCALAPPDATA%\Programs\Ollama\lib\ollama\cuda_v12`), takes the first folder that holds the DLL, registers it with
`os.add_dll_directory` AND puts it on PATH (ctranslate2 loads cuBLAS late with a plain LoadLibrary that only reads PATH;
`add_dll_directory` alone was tested and is not enough here), and logs which folder it chose. If none has it, the first
note falls back to the CPU (and stays there until restart, except that a turbo engine is tried once more after an idle unload); the GPU copy of the model is released before the CPU retry. Installing `nvidia-cublas-cu12` from PyPI is the clean fix if Ollama
is ever removed.

## The whisper-turbo engine (`voice.engine`, bench of 23 Nov 2026)

`"engine": "faster-whisper"` (the default) is everything above. `"engine": "whisper-turbo"` loads large-v3-turbo
(CTranslate2, `deepdml/faster-whisper-large-v3-turbo-ct2`) from the LOCAL folder `turbo_model` (default
`zevbot-state/bench/voice/models/deepdml__faster-whisper-large-v3-turbo-ct2`; never downloaded at run time) on the GPU
in int8_float16 (about +1.3 GB), and runs this chain: ffmpeg `dynaudnorm` loudness normalisation (raw audio when the filter
fails), language restricted to the better of English / Arabic by the model's own detection (`language` still forces one),
beam 5 (`turbo_beam`), VAD on, and the vocabulary hint (`hint`, English project terms only) ONLY when the language is English.

Fallback, automatic and logged without content: a load failure (folder missing, out of memory), a CUDA or run error, no
CUDA, or less than `min_free_vram_mb` (1700) of free GPU memory at load time means the `model` (small) on the CPU int8, so
the local LLM is never pushed out of the GPU. A load or run failure stays on the fallback until the bot restarts; low free
memory is only for that note and is looked at again after the idle unload. All existing rules (limits, one at a time, time
budget, stuck-thread disable, idle unload, confidence cards, desk gates, audio deleted, transcripts never logged) are unchanged.

Language policy: a language is forced only when English or Arabic is plausible (p(en)+p(ar) >= 0.2, or one of them in the top
two); otherwise the old open detection runs, so an Urdu, Hindi or Malayalam note is not translated into English.

Confidence bars: turbo's score is higher than small's, so it has its own `turbo_min_confidence` (0.45) and
`turbo_desk_min_confidence` (0.60), used only for transcripts the turbo engine made (the fallback keeps 0.25 / 0.45). Measured on
312 bench clips (WRONG = WER over 30 % or a changed intent): small at 0.25 / 0.45 caught 11 % / 39 % of wrong transcripts, turbo at
0.45 / 0.60 catches 12 % / 43 % (false alarms 0 % / 3.5 %). `python -m bench.voice_bench conf ...` then `confreport` reproduces it.
After an idle unload the turbo engine is tried once more if it had fallen back.

Bench (61 clips x 6 Opus conditions, `bench/voice_bench.py`): versus small, English clean WER 6.1 to 1.1 %, Arabic MSA 32 to
14 %, Gulf 62 to 54 %, hard conditions (0 dB noise, very low volume, far-field) English 21 to 10 % and MSA 82 to 38 %, voice
command intent agreement 81 to 88 %. Mixed English+Arabic stays weak for every model.

## Install (PyPI only)

`pip install faster-whisper` (brings ctranslate2 and PyAV; no ffmpeg needed). Download the model once, on purpose:

```
python -c "from huggingface_hub import snapshot_download as d; d('Systran/faster-whisper-small')"
```

## Not proven yet

- Real WhatsApp voice notes (noisy, far from the microphone) and real Arabic or mixed Arabic / English speech: this PC
  has no Arabic text-to-speech voice, so only English synthetic speech was measured. Expect `small` to be weaker in
  Arabic than `medium`; check with real notes and raise `voice.model` if needed.
- `min_confidence` 0.25: the owner's first real notes scored 0.47 and 0.49 with correct text; the default was lowered from 0.55
  so that normal notes never ask for a yes. Tune further on more real notes.
- The download through a live bridge (`/api/download_bytes` for audio) is tested against the stub only.
