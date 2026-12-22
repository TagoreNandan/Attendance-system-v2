"""Everything the caller hears. Edit the wording here.

Voices are Twilio <Say> voices ("Google.<voice name>"); the list is at
https://www.twilio.com/docs/voice/twiml/say/text-speech
"""

import re

COLLEGE_NAME = "HITAM college"

VOICE_ENGLISH = "Google.en-IN-Neural2-A"
VOICE_TELUGU = "Google.te-IN-Standard-C"
VOICE_HINDI = "Google.hi-IN-Neural2-A"

# Read the roll number letter by letter with SSML <say-as interpret-as="characters">.
# Twilio's docs do not confirm this tag for every Google voice, so it is off:
# the roll number is then read in short groups ("00 E 00 A 05 17"), which
# works with every voice. Switch on only after hearing it on a test call.
SPELL_ROLL_WITH_SSML = False

# Fallback if the Telugu voice itself fails on a call: speak the English
# wording of the Telugu lines with the English voice, while Twilio still
# listens for a Telugu answer (language="te-IN").
SPEAK_TELUGU_LINES_IN_ENGLISH = False

# Opening lines, kept short so the parent can answer within about 5 seconds.
# English: one sentence that also asks the question. Telugu/Hindi: a short
# English intro, then the question in the parent's language.
OPENING_ENGLISH = (
    "Hello, this is "
    + COLLEGE_NAME
    + ". Roll number {roll} was absent today. Please tell us the reason."
)
INTRO_SHORT = "Hello, this is " + COLLEGE_NAME + ", about roll number {roll}."

# Per language: <Say> voice and language code, and each line of the call
PROMPTS = {
    "en": {
        "voice": VOICE_ENGLISH,
        "say_language": "en-IN",
        "question": "Your child was absent today. Please tell us the reason after this message.",
        "follow_up": "Anything else you would like to add?",
        "retry": "Sorry, we could not hear you. Please tell us the reason for the absence.",
        "closing": "Thank you, your response has been recorded. Goodbye.",
        "no_response": "We did not receive a response. Goodbye.",
    },
    "te": {
        "voice": VOICE_TELUGU,
        "say_language": "te-IN",
        "question": "మీ పిల్లలు ఈ రోజు కళాశాలకు రాలేదు. దయచేసి కారణం చెప్పండి.",
        "follow_up": "ఇంకా ఏమైనా చెప్పాలా?",
        "retry": "క్షమించండి, మాకు వినిపించలేదు. దయచేసి కారణం చెప్పండి.",
        "closing": "ధన్యవాదాలు, మీ సమాధానం నమోదు చేయబడింది.",
        "no_response": "మాకు సమాధానం రాలేదు. ధన్యవాదాలు.",
    },
    "hi": {
        "voice": VOICE_HINDI,
        "say_language": "hi-IN",
        "question": "आपका बच्चा आज कॉलेज नहीं आया। कृपया इसका कारण बताइए।",
        "follow_up": "क्या आप कुछ और बताना चाहेंगे?",
        "retry": "माफ़ कीजिए, हमें सुनाई नहीं दिया। कृपया इसका कारण बताइए।",
        "closing": "धन्यवाद, आपका जवाब दर्ज कर लिया गया है।",
        "no_response": "हमें कोई जवाब नहीं मिला। धन्यवाद।",
    },
}


def roll_for_speech(roll):
    """ "00E00A0517" -> "00 E 00 A 05 17": digits in pairs, letters on their own.

    Short groups are read quickly but still clearly, without a pause after
    every single digit.
    """
    groups = []
    for run in re.findall(r"\d+|[A-Za-z]+", str(roll)):
        if run.isdigit():
            groups.extend(run[i : i + 2] for i in range(0, len(run), 2))
        else:
            groups.extend(run.upper())
    return " ".join(groups)


def _say_with_roll(target, template, roll):
    """Speak an English line that contains {roll}."""
    english = PROMPTS["en"]
    before, after = template.split("{roll}")
    if SPELL_ROLL_WITH_SSML:
        say = target.say(before, voice=english["voice"], language=english["say_language"])
        say.say_as(str(roll), interpret_as="characters")
        say.append(after)
    else:
        target.say(
            before + roll_for_speech(roll) + after,
            voice=english["voice"],
            language=english["say_language"],
        )


def add_opening(target, language, roll):
    """Intro and question, spoken inside the first <Gather> so the parent can
    start answering straight away."""
    if language in ("te", "hi"):
        _say_with_roll(target, INTRO_SHORT, roll)
        say_line(target, language, "question")
    else:
        _say_with_roll(target, OPENING_ENGLISH, roll)


def say_line(target, language, line):
    """Speak one line ("question", "closing", ...) in the given language."""
    if language == "te" and SPEAK_TELUGU_LINES_IN_ENGLISH:
        language = "en"
    prompt = PROMPTS[language]
    target.say(prompt[line], voice=prompt["voice"], language=prompt["say_language"])
