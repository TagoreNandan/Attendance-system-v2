from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from services.sheets import get_parent_number, create_daily_sheet, list_all_sheets, get_sheet_data
from services.caller import trigger_call, trigger_transcription_test_call, trigger_realtime_call
from services.sheets import get_student_details

import requests
import json
import asyncio
import time
import os
from dotenv import load_dotenv
load_dotenv()

import bcrypt
import gspread
from oauth2client.service_account import ServiceAccountCredentials
from faster_whisper import WhisperModel
from difflib import get_close_matches
from datetime import datetime
from twilio.twiml.voice_response import VoiceResponse
from urllib.parse import quote, parse_qs

# -------------------- INIT --------------------
call_results = {}
app = FastAPI()

app.mount("/static", StaticFiles(directory="frontend"), name="static")

@app.get("/")
def serve_ui():
    return FileResponse("frontend/index.html")

@app.get("/results")
def get_results():
    return call_results

# -------------------- LOGIN --------------------

FACULTY_ACCOUNTS_FILE = "faculty_accounts.json"

@app.post("/api/login")
def api_login(data: dict):
    email = str(data.get("email") or "").strip().lower()
    password = str(data.get("password") or "").encode()

    try:
        with open(FACULTY_ACCOUNTS_FILE) as f:
            accounts = json.load(f)
    except FileNotFoundError:
        print(f"❌ {FACULTY_ACCOUNTS_FILE} not found. Create it with scripts/add_faculty.py")
        raise HTTPException(status_code=503, detail="Login is not configured on the server.")

    account = accounts.get(email)

    # bcrypt only accepts up to 72 bytes; unknown e-mails are rejected like wrong passwords
    if (
        not account or
        len(password) > 72 or
        not bcrypt.checkpw(password, account["password_hash"].encode())
    ):
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    return {"name": account["name"], "subject": account["subject"]}

# -------------------- SHEETS API --------------------

@app.get("/api/worksheets")
def api_list_worksheets():
    return list_all_sheets()

@app.get("/api/worksheets/{title}")
def api_get_worksheet(title: str):
    return get_sheet_data(title)

# -------------------- GOOGLE SHEETS --------------------

scope = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive"
]

creds = ServiceAccountCredentials.from_json_keyfile_name(
    "credentials.json", scope
)

client = gspread.authorize(creds)

# -------------------- MODEL --------------------

model = WhisperModel("base", compute_type="int8")

# -------------------- INTENT DETECTION --------------------

def detect_reason(text):
    text = text.lower()

    sick_keywords = [
        "fever", "sick", "ill", "hospital", "doctor",
        "medicine", "vomit", "cough", "cold", "headache"
    ]

    travel_keywords = [
        "travel", "travelling", "journey", "trip",
        "out of station", "bus", "train",
        "flight", "village", "native", "tour", "vacation"
    ]

    function_keywords = [
        "marriage", "wedding", "function",
        "ceremony", "festival", "pooja"
    ]

    busy_keywords = [
        "busy", "call later", "not free", "later",
        "in a meeting", "right now busy"
    ]

    not_interested_keywords = [
        "not interested", "don't call", "stop calling",
        "wrong number", "not needed"
    ]

    callback_keywords = [
        "call back", "call tomorrow", "call in evening",
        "call after", "later today"
    ]

    scores = {
        "SICK": 0,
        "TRAVEL": 0,
        "FUNCTION": 0,
        "BUSY": 0,
        "NOT_INTERESTED": 0,
        "CALLBACK": 0
    }

    def count_matches(keywords, label):
        for word in keywords:
            if word in text:
                scores[label] += 1

    count_matches(sick_keywords, "SICK")
    count_matches(travel_keywords, "TRAVEL")
    count_matches(function_keywords, "FUNCTION")
    count_matches(busy_keywords, "BUSY")
    count_matches(not_interested_keywords, "NOT_INTERESTED")
    count_matches(callback_keywords, "CALLBACK")

    # 🔥 Priority override (important)
    if scores["NOT_INTERESTED"] > 0:
        return "NOT_INTERESTED"

    if scores["CALLBACK"] > 0:
        return "CALLBACK"

    if scores["BUSY"] > 0:
        return "BUSY"

    # Otherwise pick best match
    best_reason = max(scores, key=scores.get)

    if scores[best_reason] == 0:
        return "OTHER"

    return best_reason

# -------------------- START CALLS --------------------

@app.post("/start-calls")
def start_calls(data: dict):

    subject = data.get("subject") or "UNKNOWN"
    department = (data.get("department") or "UNKNOWN").strip()

    # 🔥 Normalize section (e.g., "Section A" → "A")
    section_raw = data.get("section") or "UNKNOWN"
    section = section_raw.replace("Section", "").strip()

    # 🔥 Normalize year (e.g., "B.Tech 3rd Year" → "3")
    year_raw = str(data.get("year") or "").strip().lower()
    # ✅ Robust year extraction
    if "1" in year_raw:
        year = "1"
    elif "2" in year_raw:
        year = "2"
    elif "3" in year_raw:
        year = "3"
    elif "4" in year_raw:
        year = "4"
    else:
        year = ""
    
    print("YEAR RAW:", year_raw)
    print("NORMALIZED YEAR:", year)
    print("FULL DATA RECEIVED:", data)

    rolls = data.get("rolls") or []

    results = []

    for roll in rolls:

        student = get_student_details(roll)

        # ❌ Invalid roll
        if not student:
            results.append({"roll": roll, "status": "Invalid Roll"})
            continue

        # ❌ Missing phone
        if not student.get("phone"):
            results.append({"roll": roll, "status": "No Number"})
            continue

        # 🔍 Normalize sheet values too (safety)
        student_dept = str(student.get("department", "")).strip()
        student_section = str(student.get("section", "")).strip()
        student_year = str(student.get("year", "")).strip()

        # ❌ Validation mismatch
        if (
            student_dept != department or
            student_section != section or
            student_year != year
        ):
            print("❌ MISMATCH DEBUG:")
            print("UI:", department, section, year, "| RAW:", year_raw)
            print("SHEET:", student_dept, student_section, student_year)

            results.append({
                "roll": roll,
                "status": "Mismatch (Dept/Section/Year)"
            })
            continue

        # ✅ VALID → trigger call
        phone = student["phone"]

        twilio_res = trigger_realtime_call(phone, roll, subject, section, department)

        if isinstance(twilio_res, dict) and twilio_res.get("code"):
            err_msg = twilio_res.get("message", "Twilio Call Failed")
            print(f"❌ Twilio call failed for {roll}: {err_msg}")
            results.append({"roll": roll, "status": f"Twilio Error: {err_msg}"})
            continue

        call_results[roll] = {
            "status": "Calling",
            "reason": "Pending",
            "transcript": "",
            "retry_count": 0
        }

        results.append({"roll": roll, "status": "Calling"})

    return {"results": results}

# -------------------- AUDIO --------------------

@app.get("/question-audio")
def question_audio():
    return FileResponse("question.mp3", media_type="audio/mpeg")

# -------------------- RECORDING --------------------

@app.post("/recording")
async def recording(request: Request):

    print("🔥 RECORDING HIT")

    body = await request.body()
    parsed = parse_qs(body.decode())

    recording_url = parsed.get("RecordingUrl", [None])[0]

    if not recording_url:
        print("❌ Recording URL NOT FOUND")
        return Response(content="<Response></Response>", media_type="application/xml")

    print("🎙 Recording URL:", recording_url)

    roll = request.query_params.get("roll")
    subject = request.query_params.get("subject") or "UNKNOWN"
    section = request.query_params.get("section") or "UNKNOWN"
    department = request.query_params.get("department") or "UNKNOWN"

    date = datetime.now().strftime("%Y-%m-%d")
    sheet_name = f"{date}_{department}_{subject}_{section}"

    print("📊 WRITING TO SHEET:", sheet_name)

    # Download audio
    audio = requests.get(
        recording_url + ".wav",
        auth=(os.getenv("TWILIO_SID"), os.getenv("TWILIO_TOKEN"))
    )

    with open("temp.wav", "wb") as f:
        f.write(audio.content)

    # Transcribe
    segments, _ = model.transcribe("temp.wav")
    text = "".join([seg.text for seg in segments]).strip()

    print("🔥 TRANSCRIPT:", text)

    reason = detect_reason(text)

    # ✅ UPDATE UI DATA
    call_results[roll] = {
        "status": "Completed",
        "reason": reason,
        "transcript": text
    }

    # Save to sheet
    sheet = create_daily_sheet(sheet_name)
    print("APPENDING:", [roll, subject, section, department, reason])
    sheet.append_row([
    roll,
    subject,
    section,
    department,
    reason,
    text
])

    return Response(content="<Response></Response>", media_type="application/xml")

# -------------------- TWIML --------------------

@app.api_route("/twiml", methods=["GET", "POST"])
async def twiml(request: Request):

    roll = request.query_params.get("roll")
    subject = request.query_params.get("subject")
    section = request.query_params.get("section")
    department = request.query_params.get("department")

    BASE_URL = os.getenv("BASE_URL")

    # Encode params
    subject_encoded = quote(subject)
    section_encoded = quote(section)
    department_encoded = quote(department)

    action_url = f"{BASE_URL}/recording?roll={roll}&subject={subject_encoded}&section={section_encoded}&department={department_encoded}"

    response = VoiceResponse()

    response.say("Please tell the reason for absence after the beep.")

    response.record(
        action=action_url,
        method="POST",
        max_length=30,
        timeout=5,
        play_beep=True
    )

    response.pause(length=2)

    print("🔥 TWIML SENT")

    return Response(content=str(response), media_type="application/xml")


# -------------------- REAL-TIME TRANSCRIPTION & STATE --------------------

transcription_state = {}

def finalize_transcription(call_sid: str):
    state = transcription_state.get(call_sid)
    if not state or state.get("finalized"):
        return

    state["finalized"] = True

    # Cancel background timer if running
    timer_task = state.get("timer_task")
    if timer_task and not timer_task.done():
        timer_task.cancel()

    roll = state.get("roll") or "UNKNOWN"
    subject = state.get("subject") or "UNKNOWN"
    section = state.get("section") or "UNKNOWN"
    department = state.get("department") or "UNKNOWN"
    text = (state.get("transcript") or "").strip()

    print(f"\n⚡ [FINALIZING TRANSCRIPTION] CallSid: {call_sid} | Roll: {roll}")
    print(f"   Final Transcript: \"{text}\"")

    if not text:
        text = "No speech detected"

    reason = detect_reason(text)
    print(f"   Detected Reason: {reason}")

    # ✅ Update UI Data
    call_results[roll] = {
        "status": "Completed",
        "reason": reason,
        "transcript": text
    }

    # ✅ Save to Sheet (exactly once)
    date = datetime.now().strftime("%Y-%m-%d")
    sheet_name = f"{date}_{department}_{subject}_{section}"
    print(f"   Writing to Sheet ({sheet_name}): {[roll, subject, section, department, reason, text]}")
    try:
        sheet = create_daily_sheet(sheet_name)
        sheet.append_row([
            roll,
            subject,
            section,
            department,
            reason,
            text
        ])
    except Exception as e:
        print(f"❌ Sheet update error: {e}")


async def _delayed_finalize(call_sid: str, delay: float = 5.0):
    await asyncio.sleep(delay)
    state = transcription_state.get(call_sid)
    if not state or state.get("finalized"):
        return

    time_since_last_update = time.time() - state.get("last_updated", 0)
    if time_since_last_update < delay - 0.5:
        remaining = delay - time_since_last_update
        state["timer_task"] = asyncio.create_task(_delayed_finalize(call_sid, delay=remaining))
        return

    finalize_transcription(call_sid)


# -------------------- GATHER & REAL-TIME TRANSCRIPTION --------------------

processed_gather_calls = set()


@app.api_route("/twiml-gather", methods=["GET", "POST"])
async def twiml_gather(request: Request):
    roll = request.query_params.get("roll") or "UNKNOWN"
    subject = request.query_params.get("subject") or "UNKNOWN"
    section = request.query_params.get("section") or "UNKNOWN"
    department = request.query_params.get("department") or "UNKNOWN"
    variant = (request.query_params.get("variant") or "A").upper()

    BASE_URL = os.getenv("BASE_URL")

    subject_encoded = quote(subject)
    section_encoded = quote(section)
    department_encoded = quote(department)

    action_url = f"{BASE_URL}/gather-action?roll={roll}&subject={subject_encoded}&section={section_encoded}&department={department_encoded}"

    response = VoiceResponse()

    if variant == "B":
        gather = response.gather(
            action=action_url,
            method="POST",
            input="speech",
            speech_timeout="15",
            speech_model="experimental_conversations",
            language="en-IN"
        )
    else:
        # Configuration A (Default / Working Baseline)
        gather = response.gather(
            action=action_url,
            method="POST",
            input="speech",
            speech_timeout="15"
        )

    gather.say("Please tell the reason for your child's absence after the beep.")

    # Fallback if no speech is detected during gather
    response.say("No response was detected. Goodbye.")
    response.hangup()

    print(f"🔥 GATHER TWIML SENT (Variant {variant}) for Roll {roll}")
    return Response(content=str(response), media_type="application/xml")


@app.post("/gather-action")
async def gather_action(request: Request):
    roll = request.query_params.get("roll") or "UNKNOWN"
    subject = request.query_params.get("subject") or "UNKNOWN"
    section = request.query_params.get("section") or "UNKNOWN"
    department = request.query_params.get("department") or "UNKNOWN"

    content_type = request.headers.get("content-type", "")
    payload = {}
    if "application/json" in content_type:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
    else:
        try:
            form_data = await request.form()
            payload = dict(form_data)
        except Exception:
            body = await request.body()
            raw_parsed = parse_qs(body.decode("utf-8", errors="ignore"))
            payload = {k: v[0] if isinstance(v, list) and len(v) > 0 else v for k, v in raw_parsed.items()}

    call_sid = payload.get("CallSid") or request.query_params.get("call_sid") or f"GATHER_CALL_{roll}"
    speech_result = payload.get("SpeechResult") or payload.get("transcript") or ""

    print(f"\n🎙 [GATHER ACTION HIT] CallSid: {call_sid} | Roll: {roll}")
    print(f"   SpeechResult: \"{speech_result}\"")

    # Safe handling: if empty speech result, return Hangup TwiML without writing sheet row prematurely
    if not speech_result or not speech_result.strip():
        print("   Empty speech result received in gather action.")
        response = VoiceResponse()
        response.say("No response was detected. Goodbye.")
        response.hangup()
        return Response(content=str(response), media_type="application/xml")

    clean_text = speech_result.strip()

    # Prevent duplicate processing for same CallSid / invocation
    if call_sid in processed_gather_calls:
        print(f"⚠️ Duplicate gather callback ignored for CallSid {call_sid}")
        response = VoiceResponse()
        response.hangup()
        return Response(content=str(response), media_type="application/xml")

    processed_gather_calls.add(call_sid)

    # Detect reason using existing detect_reason()
    reason = detect_reason(clean_text)
    print(f"   Detected Reason: {reason}")

    # Update call_results dictionary for UI
    call_results[roll] = {
        "status": "Completed",
        "reason": reason,
        "transcript": clean_text
    }

    # Save to sheet (exactly once)
    date = datetime.now().strftime("%Y-%m-%d")
    sheet_name = f"{date}_{department}_{subject}_{section}"
    print(f"   Writing to Sheet ({sheet_name}): {[roll, subject, section, department, reason, clean_text]}")
    try:
        sheet = create_daily_sheet(sheet_name)
        sheet.append_row([
            roll,
            subject,
            section,
            department,
            reason,
            clean_text
        ])
    except Exception as e:
        print(f"❌ Sheet update error: {e}")

    # Return TwiML with Hangup
    response = VoiceResponse()
    response.say("Thank you. Your response has been recorded. Goodbye.")
    response.hangup()

    return Response(content=str(response), media_type="application/xml")


@app.api_route("/twiml-realtime", methods=["GET", "POST"])
async def twiml_realtime(request: Request):
    roll = request.query_params.get("roll") or "UNKNOWN"
    subject = request.query_params.get("subject") or "UNKNOWN"
    section = request.query_params.get("section") or "UNKNOWN"
    department = request.query_params.get("department") or "UNKNOWN"

    BASE_URL = os.getenv("BASE_URL")

    subject_encoded = quote(subject)
    section_encoded = quote(section)
    department_encoded = quote(department)

    callback_url = f"{BASE_URL}/transcription-callback?roll={roll}&subject={subject_encoded}&section={section_encoded}&department={department_encoded}"

    response = VoiceResponse()
    start = response.start()
    start.transcription(
        status_callback_url=callback_url,
        track="inbound_track",
        partial_results=True
    )

    response.say("Please tell the reason for your child's absence after the beep.")
    response.pause(length=45)

    print(f"🔥 REALTIME TWIML SENT for Roll {roll}")
    return Response(content=str(response), media_type="application/xml")


@app.api_route("/twiml-transcription-test", methods=["GET", "POST"])
async def twiml_transcription_test(request: Request):
    BASE_URL = os.getenv("BASE_URL")
    callback_url = f"{BASE_URL}/transcription-callback"

    response = VoiceResponse()
    start = response.start()
    start.transcription(
        status_callback_url=callback_url,
        track="inbound_track",
        partial_results=True
    )
    response.say("Please speak your reason for absence now for the real time transcription test.")
    response.pause(length=15)

    print("🔥 TWIML TRANSCRIPTION TEST SENT")
    return Response(content=str(response), media_type="application/xml")


@app.post("/transcription-callback")
async def transcription_callback(request: Request):
    content_type = request.headers.get("content-type", "")

    payload = {}
    if "application/json" in content_type:
        try:
            payload = await request.json()
        except Exception:
            payload = {}
    else:
        try:
            form_data = await request.form()
            payload = dict(form_data)
        except Exception:
            body = await request.body()
            raw_parsed = parse_qs(body.decode("utf-8", errors="ignore"))
            payload = {k: v[0] if isinstance(v, list) and len(v) > 0 else v for k, v in raw_parsed.items()}

    call_sid = payload.get("CallSid") or request.query_params.get("call_sid") or "DEFAULT_CALL"
    roll = request.query_params.get("roll") or payload.get("roll") or "UNKNOWN"
    subject = request.query_params.get("subject") or payload.get("subject") or "UNKNOWN"
    section = request.query_params.get("section") or payload.get("section") or "UNKNOWN"
    department = request.query_params.get("department") or payload.get("department") or "UNKNOWN"

    event = payload.get("TranscriptionEvent") or ""

    safe_keys = [k for k in payload.keys() if "token" not in k.lower() and "auth" not in k.lower() and "secret" not in k.lower()]
    print(f"\n🎙 [TRANSCRIPTION CALLBACK RECEIVED] Event: '{event}' | Keys: {safe_keys}")

    # Initialize state for CallSid if needed
    if call_sid not in transcription_state:
        transcription_state[call_sid] = {
            "call_sid": call_sid,
            "roll": roll,
            "subject": subject,
            "section": section,
            "department": department,
            "transcript": "",
            "sequence_id": -1,
            "stopped": False,
            "finalized": False,
            "last_updated": time.time(),
            "timer_task": None
        }

    state = transcription_state[call_sid]

    if event == "transcription-stopped":
        state["stopped"] = True

    # Update metadata if UNKNOWN originally but now available
    if roll != "UNKNOWN" and state["roll"] == "UNKNOWN":
        state["roll"] = roll
    if subject != "UNKNOWN" and state["subject"] == "UNKNOWN":
        state["subject"] = subject
    if section != "UNKNOWN" and state["section"] == "UNKNOWN":
        state["section"] = section
    if department != "UNKNOWN" and state["department"] == "UNKNOWN":
        state["department"] = department

    # Parse transcript text from payload
    transcript_text = None
    transcription_data_raw = payload.get("TranscriptionData")
    if transcription_data_raw:
        try:
            tdata = json.loads(transcription_data_raw) if isinstance(transcription_data_raw, str) else transcription_data_raw
            if isinstance(tdata, dict):
                transcript_text = tdata.get("transcript") or tdata.get("text")
        except Exception:
            pass

    if not transcript_text:
        transcript_text = payload.get("TranscriptionText") or payload.get("transcript")

    seq_id = -1
    try:
        if payload.get("SequenceId") is not None:
            seq_id = int(payload.get("SequenceId"))
    except ValueError:
        pass

    # If transcript text received and not finalized, update state
    if transcript_text and not state.get("finalized"):
        clean_text = transcript_text.strip()
        # Retain the longest / highest sequence ID transcript
        if len(clean_text) >= len(state["transcript"]) or seq_id > state["sequence_id"]:
            state["transcript"] = clean_text
            state["sequence_id"] = seq_id
            state["last_updated"] = time.time()
            print(f"🗣 [PARTIAL TRANSCRIPT] CallSid {call_sid} | Seq {seq_id}: \"{clean_text}\"")

    # Schedule / reset debounced finalization timer (5.0s inactivity after last callback)
    if not state.get("finalized"):
        if state.get("timer_task") and not state["timer_task"].done():
            state["timer_task"].cancel()
        state["timer_task"] = asyncio.create_task(_delayed_finalize(call_sid, delay=5.0))

    return Response(content="<Response></Response>", media_type="application/xml")


@app.post("/start-transcription-test-call")
def start_transcription_test_call(data: dict):
    phone = data.get("phone")
    if not phone:
        return {"error": "Missing phone number"}
    res = trigger_transcription_test_call(phone)
    return {"status": "Test call triggered", "twilio_response": res}
