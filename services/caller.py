import requests
import os
from dotenv import load_dotenv
from urllib.parse import quote

load_dotenv(override=True)

TWILIO_SID = os.getenv("TWILIO_SID")
TWILIO_TOKEN = os.getenv("TWILIO_TOKEN")
TWILIO_FROM = os.getenv("TWILIO_FROM")

BASE_URL = os.getenv("BASE_URL")

# Twilio must reach this server through a public URL (e.g. an ngrok tunnel)
if not BASE_URL:
    raise RuntimeError(
        "BASE_URL is not set. Add BASE_URL=https://<your-public-host> to .env "
        "(see .env.example) before starting the server."
    )


def trigger_call(to, roll, subject, section):

    if not str(to).startswith('+'):
        to = '+' + str(to)

    if not str(TWILIO_FROM).startswith('+'):
        from_number = '+' + str(TWILIO_FROM)
    else:
        from_number = TWILIO_FROM

    # ✅ ENCODE VALUES
    subject_encoded = quote(subject)
    section_encoded = quote(section)
    department_encoded = quote("CSE")

    url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Calls.json"

    data = {
        "To": to,
        "From": from_number,
        "Url": f"{BASE_URL}/twiml?roll={roll}&subject={subject_encoded}&section={section_encoded}&department={department_encoded}"
    }

    response = requests.post(
        url,
        data=data,
        auth=(TWILIO_SID, TWILIO_TOKEN)
    )

    print("TWILIO RESPONSE:", response.text)

    return response.json()


def trigger_transcription_test_call(to):

    if not str(to).startswith('+'):
        to = '+' + str(to)

    if not str(TWILIO_FROM).startswith('+'):
        from_number = '+' + str(TWILIO_FROM)
    else:
        from_number = TWILIO_FROM

    url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Calls.json"

    data = {
        "To": to,
        "From": from_number,
        "Url": f"{BASE_URL}/twiml-transcription-test"
    }

    response = requests.post(
        url,
        data=data,
        auth=(TWILIO_SID, TWILIO_TOKEN)
    )

    print("TWILIO TEST CALL RESPONSE:", response.text)

    return response.json()


def trigger_realtime_call(to, roll, subject, section, department="CSE", variant="A"):

    if not str(to).startswith('+'):
        to = '+' + str(to)

    if not str(TWILIO_FROM).startswith('+'):
        from_number = '+' + str(TWILIO_FROM)
    else:
        from_number = TWILIO_FROM

    # ✅ ENCODE VALUES
    subject_encoded = quote(str(subject))
    section_encoded = quote(str(section))
    department_encoded = quote(str(department))

    url = f"https://api.twilio.com/2010-04-01/Accounts/{TWILIO_SID}/Calls.json"

    data = {
        "To": to,
        "From": from_number,
        "Url": f"{BASE_URL}/twiml-gather?roll={roll}&subject={subject_encoded}&section={section_encoded}&department={department_encoded}&variant={variant}"
    }

    response = requests.post(
        url,
        data=data,
        auth=(TWILIO_SID, TWILIO_TOKEN)
    )

    print(f"TWILIO REALTIME CALL RESPONSE (Variant {variant}):", response.text)

    return response.json()