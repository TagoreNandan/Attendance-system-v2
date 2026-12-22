"""Everything the caller hears. Edit the wording here.

Voices are Twilio <Say> voices ("Google.<voice name>"); the list is at
https://www.twilio.com/docs/voice/twiml/say/text-speech
"""

COLLEGE_NAME = "HITAM college"

VOICE_ENGLISH = "Google.en-IN-Neural2-A"
VOICE_TELUGU = "Google.te-IN-Standard-C"
VOICE_HINDI = "Google.hi-IN-Neural2-A"

# Read the roll number letter by letter with SSML <say-as interpret-as="characters">.
# Twilio's docs do not confirm this tag for every Google voice, so it is off:
# the roll number is then read as spaced characters ("2 2 A 9 1 ..."), which
# works with every voice. Switch on only after hearing it on a test call.
SPELL_ROLL_WITH_SSML = False

# Fallback if the Telugu voice itself fails on a call: speak the English
# wording of the Telugu lines with the English voice, while Twilio still
# listens for a Telugu answer (language="te-IN").
SPEAK_TELUGU_LINES_IN_ENGLISH = False

INTRO = "Hello. This is an automated call from " + COLLEGE_NAME + " regarding roll number {roll}."

# Per language: <Say> voice and language code, and each line of the call
PROMPTS = {
    "en": {
        "voice": VOICE_ENGLISH,
        "say_language": "en-IN",
        "question": "Your child was absent today. Please tell us the reason after this message.",
        "retry": "Sorry, we could not hear you. Please tell us the reason for the absence.",
        "closing": "Thank you, your response has been recorded. Goodbye.",
        "no_response": "We did not receive a response. Goodbye.",
    },
    "te": {
        "voice": VOICE_TELUGU,
        "say_language": "te-IN",
        "question": "మీ పిల్లలు ఈ రోజు కళాశాలకు రాలేదు. దయచేసి కారణం చెప్పండి.",
        "retry": "క్షమించండి, మాకు వినిపించలేదు. దయచేసి కారణం చెప్పండి.",
        "closing": "ధన్యవాదాలు, మీ సమాధానం నమోదు చేయబడింది.",
        "no_response": "మాకు సమాధానం రాలేదు. ధన్యవాదాలు.",
    },
    "hi": {
        "voice": VOICE_HINDI,
        "say_language": "hi-IN",
        "question": "आपका बच्चा आज कॉलेज नहीं आया। कृपया इसका कारण बताइए।",
        "retry": "माफ़ कीजिए, हमें सुनाई नहीं दिया। कृपया इसका कारण बताइए।",
        "closing": "धन्यवाद, आपका जवाब दर्ज कर लिया गया है।",
        "no_response": "हमें कोई जवाब नहीं मिला। धन्यवाद।",
    },
}


def spaced_characters(roll):
    """"22A91A0501" -> "2 2 A 9 1 A 0 5 0 1" so it is read one character at a time."""
    return " ".join(str(roll))


def add_intro(response, roll):
    """Append the English introduction (with the roll number) to a VoiceResponse."""
    english = PROMPTS["en"]
    before, after = INTRO.split("{roll}")
    if SPELL_ROLL_WITH_SSML:
        say = response.say(before, voice=english["voice"], language=english["say_language"])
        say.say_as(str(roll), interpret_as="characters")
        say.append(after)
    else:
        response.say(before + spaced_characters(roll) + after,
                     voice=english["voice"], language=english["say_language"])


def say_line(target, language, line):
    """Speak one line ("question", "closing", ...) in the given language."""
    if language == "te" and SPEAK_TELUGU_LINES_IN_ENGLISH:
        language = "en"
    prompt = PROMPTS[language]
    target.say(prompt[line], voice=prompt["voice"], language=prompt["say_language"])
