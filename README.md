# Attendance Call System

Automated phone calls that tell parents their child was absent and record the reason, in English, Telugu or Hindi.

Colleges often learn why a student was absent late, if at all, and following up by hand is slow. With this system a faculty member enters the absent roll numbers on a web dashboard. The server phones each parent through Twilio, asks for the reason in the parent's language, understands the spoken reply and saves a structured result to Google Sheets. Cases that need a person, such as a parent who did not know the child was absent, are flagged for review.

## Features

- **Multilingual calls.** Each student's roster entry sets the call language: English, Telugu or Hindi. The question is spoken in that language and Twilio transcribes the reply in it.
- **Follow-up turn.** After the first answer the call asks "Anything else you would like to add?", so a long answer with pauses is not cut off. Both parts are joined into one result.
- **Reason classification.** Every reply is classified into `SICK`, `TRAVEL`, `FUNCTION`, `BUSY`, `CALLBACK`, `NOT_INTERESTED`, `PARENT_UNAWARE` or `OTHER` by two methods:
  - a keyword classifier with English, Telugu and Hindi word lists
  - an LLM understanding step (Sarvam chat model), which returns the meaning in English, the reason and a confidence score

  A fixed decision rule combines the two results, and falls back to the keywords when the model is unavailable or unsure.
- **CHECK_ANSWER review.** Very short or low-confidence transcripts, and replies where the two classifiers disagree, are saved with `call_status=CHECK_ANSWER` and highlighted on the dashboard.
- **Call outcomes.** Every call ends with exactly one row: a reply, `NO_SPEECH`, no-answer, busy, failed, `VOICEMAIL` (Twilio answering-machine detection plus network-announcement phrases) or `NO_STATUS` for calls that never report back.
- **Secure webhooks.** Webhooks are accepted only with a secret URL path, a valid `X-Twilio-Signature`, or both. The secret is compared in constant time and masked in logs. Faculty log in with bcrypt-hashed passwords and signed session cookies.
- **Reliable storage.** Google Sheets writes are retried. Rows that still fail are queued locally and written later. Call state is kept in SQLite so a restart loses nothing.

## Architecture

```mermaid
flowchart LR
    F[Faculty dashboard] -- "POST /start-calls" --> API[FastAPI server]
    API -- "read roster" --> MS[(Roster sheet)]
    API -- "place call (REST)" --> TW[Twilio Voice]
    TW <-- "phone call" --> P((Parent))
    TW -- "webhooks: /twiml-gather, /gather-action, /call-status" --> API
    API --> PL[Reply pipeline]
    PL -- "translate te/hi to en" --> SV[Sarvam translate]
    PL -- "understanding step" --> LLM[Sarvam chat model]
    PL --> KW[Keyword classifier]
    PL --> DR{Decision rule}
    DR --> AS[(Attendance sheet)]
    DR --> DB[(SQLite call status)]
    F -- "poll /results" --> API
```

### Call flow

1. `/start-calls` checks each roll number against the roster and asks Twilio to call the parent. Every webhook URL carries the call details and, if enabled, the webhook secret.
2. `/twiml-gather`: when the parent answers, the call plays a short intro and the question inside a speech `<Gather>`, so the parent can answer straight away. If a voicemail picks up, the server hangs up and records `VOICEMAIL`.
3. `/gather-action` receives the transcript. If nothing was heard, the question is asked once more. After the first answer comes the follow-up question, and the second part is joined to the first.
4. The server replies to Twilio at once. Translation, classification and the sheet write run as a background task.
5. `/call-status` records calls that were not answered or where the parent hung up. A background job closes calls that never send a status.

## Tech stack

| Area | Technology |
|---|---|
| Backend | Python 3.11, FastAPI, Uvicorn |
| Telephony | Twilio Programmable Voice (TwiML `<Gather>` speech recognition) |
| Language AI | Sarvam AI: translation (`mayura:v1`), chat model (`sarvam-105b`), speech-to-text (`saaras:v4`, recording mode only) |
| Storage | Google Sheets (gspread), SQLite |
| Frontend | HTML, CSS, vanilla JavaScript |
| Quality | pytest, ruff, black, GitHub Actions |

## Setup

### 1. Install

Requires Python 3.11 or newer.

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt          # add requirements-dev.txt for tests and linting
```

The benchmark script in `scripts/` also needs `ffmpeg` (`brew install ffmpeg` on macOS).

### 2. Configure `.env`

Copy `.env.example` to `.env` and fill it in. `.env.example` documents the defaults.

| Variable | Purpose |
|---|---|
| `TWILIO_SID`, `TWILIO_TOKEN`, `TWILIO_FROM` | Twilio account SID, auth token and calling number |
| `TWILIO_TRIAL_MODE` | `true` for a trial account (basic call parameters only) |
| `BASE_URL` | Public https URL of the server (the ngrok address), no trailing `/` |
| `GOOGLE_CREDENTIALS_FILE` | Google service-account key file |
| `MASTER_SHEET_ID` | Spreadsheet ID of the student roster |
| `ATTENDANCE_SHEET_ID` | Spreadsheet ID that receives the daily result worksheets |
| `ATTENDANCE_SHEET_TITLE` | Optional; warns if the ID opens a different spreadsheet |
| `SARVAM_API_KEY` | Sarvam AI API key |
| `UNDERSTANDING_ENABLED` | Turns the LLM understanding step on or off |
| `SARVAM_CHAT_MODEL` | Chat model used by the understanding step |
| `UNDERSTANDING_MIN_CONFIDENCE` | Model answers below this confidence are ignored |
| `UNDERSTANDING_OVERRIDE_CONFIDENCE` | Confidence at which the model may fill in when keywords find nothing |
| `SARVAM_TRANSLATE_MODE` | Translation style for Telugu and Hindi replies |
| `SECRET_KEY` | Signs the login session cookie |
| `VALIDATE_TWILIO_SIGNATURE` | `false` turns every webhook check off (development only) |
| `WEBHOOK_PROTECTION` | `both`, `secret_url`, `signature` or `off` |
| `WEBHOOK_SECRET` | Random string used in webhook URLs (`/hooks/<secret>/...`) |
| `SESSION_HTTPS_ONLY` | Send the session cookie over https only |
| `ENABLE_API_DOCS` | Expose `/docs` and `/redoc` |
| `RECORDING_ENABLED` | Allow the `auto` language (records the reply; paid Twilio accounts only) |
| `FOLLOW_UP_ENABLED` | Ask the follow-up question after the first answer |
| `SPEECH_TIMEOUT_SECONDS` | Seconds of silence that end an answer |
| `EN_GATHER_LANGUAGE`, `EN_SPEECH_MODEL` | English speech-recognition settings |
| `CHECK_ANSWER_MIN_WORDS`, `CHECK_ANSWER_MIN_CONFIDENCE` | Thresholds for `CHECK_ANSWER` |
| `DATA_DIR` | Folder for the local database, queued rows and experiment logs |

Generate `SECRET_KEY` and `WEBHOOK_SECRET` with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

### 3. Google Sheets

Create a Google Cloud service account and save its key as `credentials.json` in the project root. Then share both spreadsheets with the service account's e-mail address.

The first worksheet of the roster spreadsheet needs this header row. `student_name` and `language` are optional.

| roll | student_name | phone | department | section | year | language |
|---|---|---|---|---|---|---|
| 00E00A0501 | Student One | 910000000001 | CSE | A | 3 | en |
| 00E00A0502 | Student Two | 910000000002 | CSE | A | 3 | te |
| 00E00A0503 | Student Three | 910000000003 | CSE | A | 3 | hi |

- `phone`: international format without `+`
- `language`: `en`, `te`, `hi` (or `English`, `Telugu`, `Hindi`); blank means English

Results go to worksheets named `YYYY-MM-DD_DEPT_SUBJECT_SECTION` in the attendance spreadsheet, which are created automatically.

### 4. Faculty accounts

```bash
python scripts/add_faculty.py
```

The script asks for an e-mail, name, subject and password, and stores only a bcrypt hash in `faculty_accounts.json`, which is gitignored. See `faculty_accounts.example.json` for the format. Calls are saved under the logged-in faculty member's subject.

### 5. Run with ngrok

```bash
uvicorn app.main:app --port 8001
```

In a second terminal:

```bash
ngrok http 8001
```

Put the `https://` forwarding address into `BASE_URL` in `.env` and restart uvicorn. The server logs a startup line with the active settings:

```
Attendance server ready | build: ... | languages: en, te, hi | recording: off | signature check: on | twilio: trial mode | webhooks: both
```

Open `http://localhost:8001`, log in, choose the class, enter roll numbers and start the calls. A status table updates while the calls run.

Docker alternative:

```bash
docker build -t attendance-calls .
docker run --env-file .env -p 8001:8001 \
  -v "$PWD/credentials.json:/app/credentials.json:ro" \
  -v "$PWD/faculty_accounts.json:/app/faculty_accounts.json:ro" \
  -v "$PWD/data:/app/data" \
  attendance-calls
```

## Running tests

```bash
pip install -r requirements-dev.txt
pytest
ruff check .
black --check .
```

The tests never contact Twilio, Google or Sarvam: every network call is mocked, and no secrets are needed. GitHub Actions runs the same checks on every push and pull request.

## Project structure

```
.
├── app/
│   ├── main.py              # FastAPI app, startup, background jobs
│   ├── config.py            # settings from .env
│   ├── security.py          # faculty session check, Twilio webhook verification
│   ├── routes/
│   │   ├── auth.py          # login, logout, current user
│   │   ├── calls.py         # Twilio webhooks (question, answer, recording, status)
│   │   └── dashboard.py     # start calls, results, worksheet API
│   ├── services/
│   │   ├── caller.py        # place calls through the Twilio REST API
│   │   ├── recognition.py   # speech-recognition settings per language
│   │   ├── replies.py       # save results, CHECK_ANSWER, stale-call handling
│   │   ├── sarvam.py        # Sarvam translation and speech-to-text
│   │   ├── sheets.py        # roster and daily worksheets
│   │   ├── sheet_writer.py  # retried writes and the pending-row queue
│   │   ├── store.py         # SQLite call status
│   │   ├── recordings.py    # Twilio recording download (paid accounts)
│   │   ├── experiment_log.py
│   │   └── audio.py         # ffmpeg helpers for the benchmark
│   └── nlp/
│       ├── classifier.py    # keyword classifier
│       ├── keywords.py      # English, Telugu and Hindi keyword lists
│       ├── pipeline.py      # reply pipeline and decision rule
│       ├── understand.py    # LLM understanding step and its prompt
│       └── prompts.py       # call wording and voices
├── frontend/                # dashboard (HTML, CSS, JS)
├── scripts/                 # faculty accounts, benchmark, evaluation tools
├── tests/                   # pytest suite
├── docs/EXPERIMENT_GUIDE.md # data collection and evaluation guide
├── Dockerfile
├── pyproject.toml           # ruff, black and pytest configuration
├── requirements.txt
└── requirements-dev.txt
```

## Screenshots

<!-- Replace the placeholders with real screenshots, e.g. docs/images/login.png -->

| Login | Dashboard |
|---|---|
| ![Login](docs/images/login.png) | ![Dashboard](docs/images/dashboard.png) |

| Live call status | Results worksheet |
|---|---|
| ![Call status](docs/images/call-status.png) | ![Results](docs/images/results.png) |

## Limitations

- **Twilio trial accounts** can only call verified numbers, play a trial message at the start of every call, and refuse some call parameters. In trial mode the server sends only the basic parameters, so answering-machine detection and the ring timeout are off. Recording, needed for the `auto` language, requires a paid account.
- A public https URL (for example ngrok) is required for Twilio to reach the server. The free ngrok address changes on every restart, so `BASE_URL` must be updated each time.
- Speech recognition on phone audio is imperfect, especially for code-mixed Telugu and Hindi. Uncertain results are therefore flagged for review instead of trusted blindly.
- Each call costs Twilio minutes plus a small amount of Sarvam credit for translation and the understanding step.

## Research

A paper on the pilot study of this system, covering multilingual call handling and the comparison of keyword and LLM classification, is in preparation. The evaluation tools are described in [docs/EXPERIMENT_GUIDE.md](docs/EXPERIMENT_GUIDE.md).

## Team

- Atmakuri Tagore Nandan
- Gunta Charan
- Mohit Galoth
- Banoth Vijay
- Abdul Rahman

**Guide:** C. M. Preethi, Department of Computer Science and Engineering, Hyderabad Institute of Technology and Management (HITAM)
