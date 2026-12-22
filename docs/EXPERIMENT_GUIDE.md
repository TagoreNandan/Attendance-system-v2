# Experiment guide

This guide covers collecting audio for the paper, running the offline
benchmark, and summarising live calls.

## 1. Consent and privacy

- Record only people who have agreed in writing. Tell them what is recorded,
  why (a student research project on multilingual speech recognition), who
  can hear it, how long it is kept, and that they can withdraw at any time.
- Use **made-up roll numbers and scripted reasons** for benchmark recordings.
  Do not record real student names, phone numbers or health details.
- For live calls, tell parents that the call is automated and recorded for
  attendance purposes, as your college's policy requires.
- Keep audio only in `data/` (gitignored). Never commit it or upload it to a
  public repository. Refer to speakers by IDs such as `S01`, not names.
- Delete the audio when the project is finished, or when a participant
  withdraws.

## 2. Recording tips

- 3–15 seconds per reply, one reply per file. Sarvam's synchronous API is meant
  for clips under 30 seconds.
- Any common format works (`.wav`, `.m4a`, `.mp3`, `.ogg`, `.webm`). The
  benchmark converts everything to 16 kHz mono WAV with ffmpeg.
- Record a mix: quiet room and some background noise; different speakers
  (age, gender, region); each language (English, Telugu, Hindi) and some
  code-mixed replies ("bachche ko fever hai").
- Cover every reason (SICK, TRAVEL, FUNCTION, BUSY, CALLBACK, NOT_INTERESTED,
  PARENT_UNAWARE, OTHER), roughly balanced, so macro-F1 is meaningful.
- Include natural, code-mixed replies with English words inside Telugu or
  Hindi ("classes", "attendance") and slang: these are where the keyword
  classifier and the understanding step differ most.
- Name files predictably, e.g. `te_S01_03.m4a` (language, speaker, take).

## 3. labels.csv format

Put `labels.csv` in the same folder as the audio:

```csv
file,language,reference_transcript,expected_reason,speaker_id
te_S01_01.m4a,te,మా అబ్బాయికి జ్వరం వచ్చింది,SICK,S01
hi_S02_01.m4a,hi,घर में शादी है,FUNCTION,S02
en_S03_01.m4a,en,We went to our village for a festival,TRAVEL,S03
```

| Column | Meaning |
|---|---|
| `file` | Audio file name inside the folder |
| `language` | `en`, `te` or `hi`: the language actually spoken |
| `reference_transcript` | Exactly what was said, in the original script (Telugu/Devanagari for te/hi) |
| `expected_reason` | One of SICK, TRAVEL, FUNCTION, BUSY, CALLBACK, NOT_INTERESTED, PARENT_UNAWARE, OTHER |
| `speaker_id` | Anonymous speaker ID |

Save the file as UTF-8 (in Excel: *CSV UTF-8*). Punctuation in the reference
does not matter: it is removed before scoring, including `।` and `॥`.

## 4. Benchmark: `scripts/benchmark.py`

```bash
pip install -r requirements-dev.txt          # installs jiwer

# Check the setup offline with fake engines (no credits, no ffmpeg needed)
python scripts/benchmark.py path/to/folder --dry-run

# Real run (asks before using Sarvam credits)
python scripts/benchmark.py path/to/folder

# Also test every file as phone-quality audio (8 kHz mu-law, 300-3400 Hz)
python scripts/benchmark.py path/to/folder --phone-sim

# Let engines detect the language themselves
python scripts/benchmark.py path/to/folder --auto-language

# Only some engines
python scripts/benchmark.py path/to/folder --engines sarvam,faster_whisper
```

Engines:

- `sarvam`: Sarvam speech-to-text (`saaras:v4`) + translation (`mayura:v1`).
  Needs `SARVAM_API_KEY`.
- `faster_whisper`: offline Whisper `base` model. Telugu/Hindi transcripts
  are still translated with Sarvam so the reasons can be classified.
- `indicconformer`: AI4Bharat IndicConformer, used only if `torch`,
  `torchaudio` and `transformers` are installed; otherwise it is skipped and
  listed under "Engines not run". It needs the language (no auto-detect), and
  the model is downloaded from Hugging Face on first use. This adapter has not
  been run in this project yet, so check its output on a few files first.

Output (default `data/experiments/benchmark-<date-time>/`):

- `results.csv`: one row per file × audio condition × engine, with the
  transcript, English text, predicted reason, WER, CER and latencies.
- `summary.md`: tables per engine / condition / language with WER, CER,
  reason accuracy, macro-F1 and average latency.

WER and CER are corpus-level: errors are summed over all files in a group
before dividing.

## 5. Live calls: `scripts/summarize_live.py`

Every processed reply from a live call is appended to
`data/experiments/results.jsonl` with timestamp, id (CallSid), source, roll,
expected and detected language, engine, original text, literal translation,
English meaning, predicted reason and `reason_source`, **both** the keyword
result (`keyword_reason`) and the model result (`llm_reason`,
`llm_confidence`, `llm_error`, `llm_cost_inr`), key phrase, likely misheard
words, needs_review, latencies (including `understand`), confidence and audio
file. Comparing `keyword_reason` and `llm_reason` against your
`expected_reason` gives the keyword-vs-model accuracy for the paper.

```bash
# 1. Make a sheet to fill in: one line per live reply
python scripts/summarize_live.py --make-template
#    -> data/experiments/expected_reasons.csv

# 2. Open it, fill in expected_reason (and reference_transcript if you
#    transcribed the call yourself). Running --make-template again keeps
#    what you filled in and adds new calls.

# 3. Summarise
python scripts/summarize_live.py
#    -> data/experiments/live_summary.md
```

Only rows with an `expected_reason` count towards accuracy and macro-F1. WER
and CER are computed only where `reference_transcript` is filled in.

## 6. Re-running the understanding step: `scripts/reprocess_rows.py`

To compare the keyword classifier and the understanding step on calls that
were already made (for example after changing the prompt):

```bash
# Dry run (default): re-runs only the keyword classifier, prints the
# estimated Sarvam cost, writes the CSV. No Sarvam calls.
python scripts/reprocess_rows.py 2026-12-22_CSE_Math_A

# Real run: asks for confirmation, then calls the chat model for each row
python scripts/reprocess_rows.py 2026-12-22_CSE_Math_A --run
```

The CSV (`data/experiments/reprocess-<worksheet>.csv`) has the original
transcript, literal translation, the reason saved in the sheet, the keyword
reason, the model reason, English meaning, key phrase, likely misheard words
and the model's confidence. Rows without a parent's words (no answer,
voicemail, silence) are skipped. The worksheet itself is never changed.
