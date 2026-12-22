# Attendance Notification System

When a student is absent, the faculty member pastes the roll numbers into a
dashboard. The server phones each parent through Twilio, asks for the reason,
and saves the spoken reply, what it means in English and a detected reason
(SICK, TRAVEL, FUNCTION, BUSY, CALLBACK, NOT_INTERESTED, PARENT_UNAWARE, OTHER)
to Google Sheets. Replies are understood with Sarvam AI (translation and a
chat model), with a keyword classifier as fallback. Calls
answered by voicemail are detected and saved as `VOICEMAIL`.

## How it fits together

```
dashboard (frontend/) ──► POST /start-calls ──► Twilio calls the parent
                                                     │
   Twilio ──► /twiml-gather     voicemail? hang up. Otherwise short English intro +
                                question in en / te / hi
   Twilio ──► /gather-action    parent's words, transcribed by Twilio in that language
                                silence: ask once more, then save NO_SPEECH
                                answer: "Anything else?" and listen once more (stage 2)
   Twilio ──► /gather-action    second part (may be empty) joined to the first
                                ──► reply "Thank you" + hang up at once
                                                     │
                          background task: pipeline.process_reply
                          (Sarvam translate te/hi → English, classify) → Google Sheet + data/app.db
   Twilio ──► /call-status      no-answer / busy / failed / canceled / hung up → NO_RESPONSE row
```

### Languages on a call

The roster's `language` column decides the flow:

| Value | What the parent hears |
|---|---|
| `en` / `english` (or blank) | "Hello, this is HITAM college. Roll number 23 E 51 A 05 17 was absent today. Please tell us the reason."; Twilio recognises English with its default settings (see below) |
| `te` / `telugu` | "Hello, this is HITAM college, about roll number 23 E 51 A 05 17." then the Telugu question; Twilio recognises `te-IN` |
| `hi` / `hindi` | The same English intro, then the Hindi question; Twilio recognises `hi-IN` |
| `auto` | Only with `RECORDING_ENABLED=true` (paid Twilio): the reply is recorded and Sarvam detects the language. Otherwise English. |

Upper/lower case does not matter; any other value means English.

Twilio does the speech-to-text in the chosen language, so Telugu and Hindi
replies arrive as text in their own script. Sarvam translates only that text
to English, which costs very little. If translation fails, the reply is
classified with the Telugu/Hindi keyword lists and marked `needs_review`.

The intro and question are spoken inside the `<Gather>`, so the parent can
start answering while they play. The roll number is read in short groups
(digits in pairs, letters on their own: `23 E 51 A 05 17`, see
`roll_for_speech()` in `prompts.py`).

**English recognition** is configurable for side-by-side tests, because
English sounded worse with `language="en-IN"` than with Twilio's default:
`EN_GATHER_LANGUAGE=default` (no `language` attribute, as in the first working
version; the default) or `en-IN`, and `EN_SPEECH_MODEL` (empty = no
`speechModel`, or a Twilio model name). The settings used on each call are
saved in the experiment log (`gather_language`, `speech_model`), so results
can be compared with `scripts/summarize_live.py`.

An answer ends after 4 seconds of silence (`SPEECH_TIMEOUT_SECONDS`, so short
thinking pauses are allowed); Twilio itself stops listening after 60 seconds
of speech. If nothing is heard within 6 seconds the question is asked once more.

**Follow-up question.** Parents often pause in the middle of a longer answer.
So after the first answer the call asks "Anything else you would like to
add?" (ఇంకా ఏమైనా చెప్పాలా? / क्या आप कुछ और बताना चाहेंगे?) and listens once
more with the same settings. The two parts are joined, translated and
classified once, and **one** row is written. If the parent says nothing more,
the first part is saved; if they hang up during the follow-up, the first part
is saved when the call ends. The first part is kept in `data/app.db`, so it
survives a server restart. Set `FOLLOW_UP_ENABLED=false` to close the call
straight after the first answer.

The wording and voices are in `prompts.py`; the speech-recognition model for
each language is in `recognition.py`. Telugu uses
Twilio's default model (`googlev2_long` made the Telugu call fail). If the
Telugu voice ever fails, set `SPEAK_TELUGU_LINES_IN_ENGLISH = True` in
`prompts.py`: the questions are then spoken in English while Twilio still
listens for Telugu.

### Understanding the answer

Twilio's transcript of a natural reply can contain misheard English words
(in a Telugu reply "classes" became "క్వాలిటీస్", "attendance" became
"అపెండెన్స్మెంట్") and slang ("బంక కొట్టొద్దు" = "don't bunk class"), and a
word-for-word translation of it can be poor. So every reply goes through:

1. **Literal translation** (Telugu/Hindi only): Sarvam translate, in
   `modern-colloquial` mode (`SARVAM_TRANSLATE_MODE`), saved as `english_literal`.
2. **Keyword classifier** (`classifier.py`): always run, as the fallback and
   for comparison.
3. **Understanding step** (`services/understand.py`): Sarvam's chat model
   (`SARVAM_CHAT_MODEL`, default `sarvam-105b`, temperature 0, JSON output)
   reads the original transcript and returns `english_meaning` (1–2 sentences
   with correct pronouns), the `reason`, the `key_phrase` that carries it, and
   `likely_misheard` words. English replies go through it too (it handles
   rambling answers). The prompt (in `understand.py`) defines each reason,
   gives five short examples in English, Telugu and Hindi, tells the model not
   to invent details (an unclear health word stays "a health problem"), to
   list only misheard words it is fairly sure of, and to write the meaning in
   the third person ("The parent says their son…"), since the parent is
   speaking to the college about their child. If the reply is not valid JSON,
   has an unknown reason, or the call fails or times out (20 s), the keyword
   result is used.
4. **Final decision** (`decide_reason()` in `pipeline.py`):

   | Situation | Final reason | Review |
   |---|---|---|
   | No model answer | keyword reason | as the keywords say |
   | Model confidence below 0.6 (`UNDERSTANDING_MIN_CONFIDENCE`) | keyword reason (OTHER if none); the model is ignored | yes, `call_status=CHECK_ANSWER` |
   | Keywords and model agree | that reason | only if OTHER / PARENT_UNAWARE |
   | Either says PARENT_UNAWARE | PARENT_UNAWARE | yes |
   | Keywords found nothing, model confidence ≥ 0.7 (`UNDERSTANDING_OVERRIDE_CONFIDENCE`) | model reason | no |
   | Any other disagreement | model reason | yes, `call_status=CHECK_ANSWER` |

   The sheet stores the final reason in `reason`, plus `keyword_reason`,
   `llm_reason`, `decision_rule` and `reason_source` (`both`, `llm` or
   `keywords`).

**PARENT_UNAWARE**: the parent did not know about the absence or does not
know where the child is. It is always `needs_review=TRUE` and has its own
orange colour on the dashboard. In the keyword fallback, specific phrases
("don't know where he is", "thought he went to college", "ఎక్కడ
తిరుగుతున్నాడో", "कहाँ गया पता नहीं") win over every other reason; general
ones ("I don't know", "తెలీదు", "पता नहीं") count only when no SICK, TRAVEL or
FUNCTION keyword is present, so "He has fever, I don't know when he'll be
back" stays SICK (lists: `UNAWARE_SPECIFIC` / `UNAWARE_GENERIC` in `keywords.py`).
Model answers with confidence below `UNDERSTANDING_MIN_CONFIDENCE` (0.6) are
also marked for review.

On the dashboard the **English** column shows `english_meaning`; hover over
it, or open "literal", to see the word-for-word translation and any words
that were probably misheard (at most 3; numbers, units such as Celsius,
dates and names are never "corrected"). Set
`UNDERSTANDING_ENABLED=false` to use only translation + keywords.

**Cost** (Sarvam price list, December 2026): the chat model costs ₹10 per
1M input tokens and ₹25 per 1M output tokens. One reply uses roughly
1,200–1,600 input tokens (the prompt with its examples is most of it) and
150 output tokens, i.e. about **₹0.015–0.02 per call**. The
literal translation costs ₹2 per 1,000 characters, about ₹0.40–0.80 for a
long Telugu reply, so translation is the larger cost. English replies are not
translated.

### Answers that need checking

A network announcement can be transcribed as a couple of words (for example
"hai na"). An answer with fewer than `CHECK_ANSWER_MIN_WORDS` words (default 3)
or a Twilio confidence below `CHECK_ANSWER_MIN_CONFIDENCE` (default 0.5) is
saved with `call_status=CHECK_ANSWER` and `needs_review=TRUE`; the detected
reason is kept. These rows are highlighted in red on the dashboard (rows that
only need review are yellow).

### Twilio trial accounts

Trial accounts refuse some call parameters ("trial accounts have limited
parameter access"). With `TWILIO_TRIAL_MODE=true` (the default) calls are
created with only `To`, `From`, `Url` and `StatusCallback`. If Twilio still
refuses, the call is retried once with only `To`, `From` and `Url`, and that
smaller set is used until the server restarts. The server log says once which
set worked ("Twilio accepted calls with parameters: ...").

On a paid account set `TWILIO_TRIAL_MODE=false` to also send a 30-second ring
timeout and answering machine detection (below).

A call that is still "Calling" after 3 minutes, with no reply and no status
callback (for example because the trial set had to drop `StatusCallback`),
is closed as `call_status=NO_STATUS`, `reason=NO_RESPONSE`, and shows as
"No response" in the status table.

### Voicemail

With `TWILIO_TRIAL_MODE=false`, calls use Twilio's answering machine detection
(`MachineDetection=Enable`). If Twilio reports a machine or fax, the server
hangs up at once and saves a row with `call_status=VOICEMAIL`,
`reason=NO_RESPONSE` and no transcript. Detection can take a few seconds
after the phone is picked up (at most 10, `MACHINE_DETECTION_TIMEOUT_SECONDS`
in `services/caller.py`); if Twilio is unsure, the call continues normally.

In trial mode (and as a second safety net on paid accounts), a transcript
containing a typical network announcement or voicemail phrase is also saved
as `VOICEMAIL` with `needs_review=TRUE`, keeping the text so it can be
checked. `VOICEMAIL_PHRASES` in `keywords.py` lists them in English
("switched off", "not reachable", "busy on another call", ...), Hindi
("जिस नंबर", "उत्तर नहीं दे रहे", "jis number", ...) and Telugu
("స్విచ్ ఆఫ్", "అందుబాటులో లేరు", "andubatulo leru", ...); add any
announcement you hear on test calls.

| File | What it does |
|---|---|
| `main.py` | App setup, login, `/start-calls`, `/results`, worksheet API |
| `call_routes.py` | Twilio webhooks: question, language menu, reply, recording, call status |
| `prompts.py` | Everything the caller hears (wording per language and voices) |
| `legacy_routes.py` | Older record + Whisper / real-time flows (off by default) |
| `pipeline.py` | `process_reply()`: speech-to-text → translation → classification |
| `classifier.py`, `keywords.py` | Keyword-based reason detection (English + Telugu/Hindi) |
| `security.py` | Login check and Twilio signature check |
| `services/sheets.py` | Roster and daily worksheets |
| `services/sheet_writer.py` | Retries sheet writes; queues rows in `data/pending_rows.jsonl` |
| `services/store.py` | SQLite call status (`data/app.db`) |
| `services/sarvam.py` | Sarvam speech-to-text and translation |
| `services/understand.py` | Understanding step: Sarvam chat model returns meaning + reason as JSON |
| `services/caller.py` | `place_call()` through the Twilio REST API |
| `services/recordings.py` | Downloads Twilio recordings (only with `RECORDING_ENABLED`) |
| `services/audio.py` | ffmpeg conversion and phone-line simulation |
| `services/experiment_log.py` | `data/experiments/results.jsonl` for the research paper |
| `scripts/` | Faculty accounts, Sarvam check, benchmark, live summary |

## Setup

1. Python 3.9+ and a virtual environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements-dev.txt      # or requirements.txt without test tools
   ```
2. ffmpeg (needed for the benchmark script):
   ```bash
   brew install ffmpeg
   ```
3. Copy `.env.example` to `.env` and fill it in (see the table below).
4. Put the Google service-account key file in the project folder (default
   name `credentials.json`) and **share both spreadsheets with the service
   account's e-mail address**.
5. Add at least one faculty login (next section).

### .env variables

| Name | Meaning |
|---|---|
| `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM` | Twilio account SID, auth token and your Twilio phone number |
| `TWILIO_TRIAL_MODE` | `true` (default) for a trial account: only basic call parameters; `false` on a paid account |
| `BASE_URL` | Public https address of this server (the ngrok URL), no trailing `/` |
| `GOOGLE_CREDENTIALS_FILE` | Service-account key file, default `credentials.json` |
| `MASTER_SHEET_ID` | ID of the roster spreadsheet (from its URL) |
| `ATTENDANCE_SHEET_ID` | ID of the spreadsheet that receives the daily worksheets |
| `ATTENDANCE_SHEET_TITLE` | Optional; only used to warn if the ID opens a different spreadsheet |
| `SARVAM_API_KEY` | Sarvam AI key (Telugu/Hindi speech-to-text and translation) |
| `SECRET_KEY` | Random string that signs the login cookie |
| `VALIDATE_TWILIO_SIGNATURE` | `false` turns all webhook checks off (default `true`) |
| `WEBHOOK_PROTECTION` | `both` (default), `secret_url`, `signature` or `off`, see "Protecting the webhooks" |
| `WEBHOOK_SECRET` | Long random string used in webhook URLs (`/hooks/<secret>/...`) |
| `SESSION_HTTPS_ONLY` | `true` to send the login cookie over https only |
| `ENABLE_API_DOCS` | `true` to show `/docs` and `/redoc` (default off) |
| `FOLLOW_UP_ENABLED` | `true` (default): ask "Anything else?" after the first answer |
| `SPEECH_TIMEOUT_SECONDS` | Seconds of silence that end an answer (default 4) |
| `EN_GATHER_LANGUAGE` | English `<Gather>` language: `default` (no attribute, Twilio's en-US; the first working set-up) or e.g. `en-IN` |
| `EN_SPEECH_MODEL` | English `speechModel`: empty (none) or a Twilio model name |
| `UNDERSTANDING_ENABLED` | `true` (default): run the understanding step (Sarvam chat model) |
| `SARVAM_CHAT_MODEL` | Chat model for the understanding step (default `sarvam-105b`) |
| `UNDERSTANDING_MIN_CONFIDENCE` | Model answers less sure than this are ignored: keyword reason + `CHECK_ANSWER` (default 0.6) |
| `UNDERSTANDING_OVERRIDE_CONFIDENCE` | When keywords find nothing, the model's reason is used from this confidence (default 0.7) |
| `SARVAM_TRANSLATE_MODE` | Literal translation mode (default `modern-colloquial`) |
| `CHECK_ANSWER_MIN_WORDS`, `CHECK_ANSWER_MIN_CONFIDENCE` | Shorter or less certain answers are marked `CHECK_ANSWER` (defaults 3 and 0.5) |
| `RECORDING_ENABLED` | `true`: language `auto` records the reply (paid Twilio only; default off) |
| `ENABLE_LEGACY_ROUTES` | `true` to enable `/twiml`, `/recording`, `/twiml-realtime`, ... |
| `DATA_DIR` | Where local data is kept, default `data/` (gitignored) |

Make a `SECRET_KEY` with:
```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### Roster sheet

The first worksheet of the roster spreadsheet needs these headers in row 1:

`roll, student_name, phone, department, section, year, language`

- `phone`: with country code, e.g. `919876543210`
- `year`: `1`–`4`; `section`: `A`–`D`; `department`: e.g. `CSE`
- `language`: `en`, `te` or `hi` (or `English`, `Telugu`, `Hindi`); blank or
  anything else means `en`. `auto` only with `RECORDING_ENABLED=true`.
- `student_name` and `language` are optional

Each day's replies go to a worksheet named `YYYY-MM-DD_DEPT_SUBJECT_SECTION`
with the columns `roll, subject, section, department, reason, transcript, time,
call_sid, call_status, language, original_transcript, english_text,
needs_review, source, confidence`. Worksheets created before this version get
the extra column names added automatically.

## Adding faculty

```bash
python scripts/add_faculty.py
```
It asks for e-mail, name, subject and password, and stores only a bcrypt hash
in `faculty_accounts.json` (gitignored). The subject decides which subject the
faculty member's calls are saved under.

## Running on port 8001 with ngrok

1. Start the server:
   ```bash
   source .venv/bin/activate
   uvicorn main:app --port 8001
   ```
2. In a second terminal, start the tunnel:
   ```bash
   ngrok http 8001
   ```
3. Copy the `https://....ngrok-free.dev` address from the `Forwarding` line
   into `BASE_URL` in `.env` (no trailing `/`), then stop uvicorn (Ctrl+C)
   and start it again.
4. Check the line uvicorn prints when it starts:
   ```
   Attendance server ready | build: 2026-12-22 21:05 | languages: en, te, hi | recording: off | signature check: on | twilio: trial mode | webhooks: both
   ```
   `build` is when the newest `.py` file was saved. If you do not see this
   line, or the time is older than your last change, an old server is still
   running: stop every uvicorn (Ctrl+C, or `lsof -i :8001` and kill that
   process) and start it again. Also reload the dashboard page.
5. Open `http://localhost:4040` (ngrok's inspector) in a browser: every
   request Twilio sends shows up there, which helps when something goes wrong.

The free ngrok address changes each time ngrok restarts, so update `BASE_URL`
each time. If it does not match, Twilio's requests are rejected (403, because
the signature is computed for the URL Twilio called) and the parent hears
Twilio's "application error" message.

### Protecting the webhooks

Anyone who knows the ngrok address could post fake replies, so every Twilio
webhook is checked (`WEBHOOK_PROTECTION`, default `both`):

| Mode | A webhook is accepted when |
|---|---|
| `both` | the URL contains the secret **and** Twilio's `X-Twilio-Signature` is valid (on a trial account, `TWILIO_TRIAL_MODE=true`, a missing signature header is allowed) |
| `secret_url` | the URL contains the secret (a signature, if Twilio sends one, must be valid) |
| `signature` | the signature is valid (plain URLs, no secret) |
| `off` | always (also when `VALIDATE_TWILIO_SIGNATURE=false`) |

With `both` and `secret_url`, every URL given to Twilio looks like
`https://<ngrok>/hooks/<WEBHOOK_SECRET>/twiml-gather?...`, and the plain paths
(`/twiml-gather`, ...) are refused. The secret is compared in constant time
and never written to the log (`/hooks/***/...`). Make a secret with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

and put it in `.env` as `WEBHOOK_SECRET=...`. The startup line shows the mode
(`| webhooks: both`), or `(WEBHOOK_SECRET missing!)` if it is not set; calls
are not placed until it is.

If a webhook is rejected, the server log shows a line like
`Rejected webhook POST /hooks/***/twiml-gather: signature does not match (query string: yes; ...)`,
or `no X-Twilio-Signature header (headers received: ...)`, `TWILIO_TOKEN not set`,
`wrong webhook secret`.
The most common cause is a `BASE_URL` that differs from the current ngrok
address (also `http` vs `https`, or a trailing `/`). The part after `;` says
whether a different spelling of spaces (`+` or `%20`) in the URL would have
matched, which would point at something rewriting the URL on the way.

Calls are only placed from the dashboard; nothing needs to be configured on
the Twilio phone number itself, because each call tells Twilio which URLs to
use.

Open the dashboard at `http://localhost:8001` (or the ngrok URL), log in, pick
the date, class, department and section, paste roll numbers and press
**Initiate Calls**. While the calls run, a status table under the form
updates every 3 seconds; it disappears when all calls have finished (or after
10 minutes) and a summary is shown. The subject always comes from the logged-in
account. Rows that need a manual check are highlighted in the transcripts view.

If Google Sheets was unreachable, rows are kept in `data/pending_rows.jsonl`;
they are retried on the next start. While rows are waiting, a
**Retry unsaved rows** button appears above the worksheet list.

## Manual test checklist (live calls)

On a Twilio **trial** account, calls only go to numbers verified under
*Phone Numbers → Verified Caller IDs*, and every call starts with Twilio's
trial message ("press any key"); press a key to continue.

Set up once:

1. Add test students to the roster, all with your verified phone number,
   one per case: `language` = `en`, `te`, `hi`, and three more `en` rows for
   the unanswered, voicemail and silent tests. Use the same department,
   section and year for all of them.
2. Start uvicorn and ngrok, update `BASE_URL`, and check the
   "Attendance server ready" line shows the current build time.
3. Log in to the dashboard, choose that department, section and year.

Then place **one call at a time** (paste one roll number, press
**Initiate Calls**) and check the live status table and the worksheet
`YYYY-MM-DD_DEPT_SUBJECT_SECTION` after each:

| # | Roll with language | What to do on the phone | Expected result |
|---|---|---|---|
| 1 | `en` | Say "He has fever since yesterday", then at "Anything else?" stay silent | Short intro with the roll number in groups; row: reason SICK, language en, call_status completed |
| 2 | `te` | Say "మా అబ్బాయికి", pause 2 s, "జ్వరం వచ్చింది"; at the follow-up add "రేపు వస్తాడు" | Not cut off during the pause; one row whose original text has all three parts, English text filled in, reason SICK |
| 3 | `hi` | Say "घर में शादी है" | Hindi question and closing; row: original in Devanagari, reason FUNCTION |
| 4 | `en` | Decline the call | Status "Busy" or "No answer"; row with that call_status, reason NO_RESPONSE |
| 5 | `en` | Switch the phone off (or let it go to voicemail) | Status "Voicemail": in trial mode from the greeting's words (row keeps the greeting text, needs_review TRUE); on a paid account from Twilio's detection (no transcript). If neither applies: "No answer", or "No response" after 3 minutes |
| 6 | `en` | Answer but stay silent | Asked a second time, then "We did not receive a response"; row with call_status NO_SPEECH, reason NO_RESPONSE |

For each call also check that the worksheet name contains your subject (not
`UNKNOWN`), that the follow-up question comes about 4 seconds after you stop
speaking, the closing message after the second answer and the call hangs up cleanly (no "application error"), and that
each call produces exactly one row. If Telugu or Hindi replies come back empty or
wrong, try another model in `FIXED` in `recognition.py`
(for example `googlev2_short`, or `None` to use Twilio's default model).

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```
The tests never contact Twilio, Google or Sarvam; all network calls are mocked.

To check your Sarvam key by hand (uses about 1 second of credits):
```bash
python scripts/sarvam_smoke_test.py
```

## Research experiments

See [docs/EXPERIMENT_GUIDE.md](docs/EXPERIMENT_GUIDE.md) for recording
consent, the `labels.csv` format, `scripts/benchmark.py`,
`scripts/summarize_live.py` and `scripts/reprocess_rows.py` (re-runs the
understanding step on an existing worksheet and writes a CSV; dry run by
default, asks before spending credits).
