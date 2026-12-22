"""Keyword lists used by classifier.py.

Each category holds GROUPS of words that mean the same thing. A group counts
once, so "travel" and "travelling" in one reply add 1, not 2, to TRAVEL.
Edit these lists to tune the classifier; tests/test_classifier.py shows the
expected behaviour.
"""

# Reasons that explain the absence
ABSENCE_REASONS = ("SICK", "TRAVEL", "FUNCTION")

# Replies about the call itself, in priority order (first wins)
CONTACT_REASONS = ("NOT_INTERESTED", "CALLBACK", "BUSY")

# The parent did not know about the absence (or where the child is). This is
# the most important case for the college, so it wins over every other reason
# and always needs review.
UNAWARE_REASON = "PARENT_UNAWARE"

# Every reason the system can give (the understanding step uses the same list)
ALL_REASONS = ABSENCE_REASONS + CONTACT_REASONS + (UNAWARE_REASON, "OTHER")

# Phrases that clearly say the parent did not know: these always win.
UNAWARE_SPECIFIC = [
    # English
    "don't know where", "do not know where", "dont know where", "no idea where",
    "thought he went to college", "thought she went to college",
    "thought he was in college", "thought she was in college",
    "didn't know he was absent", "didn't know she was absent", "did not know he was absent",
    "did not know she was absent", "didn't know about the absence",
    # Telugu (native script is matched as the start of a word, so endings are allowed)
    "ఎక్కడ తిరుగుతున్నాడో", "ఎక్కడ తిరుగుతుందో", "ఎక్కడ ఉన్నాడో", "ఎక్కడ ఉందో",
    "కాలేజీకి వెళ్ళాడు అనుకున్న", "కాలేజీకి వెళ్ళింది అనుకున్న", "కాలేజ్ కి వెళ్ళాడు అనుకున్న",
    "ekkada tirugutunnado", "ekkada unnado",
    # Hindi
    "कहाँ गया पता नहीं", "कहां गया पता नहीं", "कहाँ है पता नहीं", "कहां है पता नहीं",
    "कॉलेज गया था", "कॉलेज गई थी",
    "kahan gaya pata nahi", "kahan hai pata nahi", "college gaya tha", "college gayi thi",
]

# General "I don't know" phrases: PARENT_UNAWARE only when no absence reason
# (SICK / TRAVEL / FUNCTION) is mentioned, because "He has fever, I don't know
# when he'll be back" is a SICK reply.
UNAWARE_GENERIC = [
    # English
    "i don't know", "i do not know", "i dont know", "no idea",
    "didn't know", "did not know", "not aware", "wasn't aware", "was not aware",
    "went to college", "left for college", "gone to college", "goes to college",
    # Telugu
    "తెలీదు", "తెలియదు", "తెలియలేదు", "కాలేజీకి వెళ్ళాడు", "కాలేజీకి వెళ్ళింది",
    "teliyadu", "teledu", "teliyaledu",
    # Hindi
    "पता नहीं", "मालूम नहीं", "कॉलेज गया", "कॉलेज गई",
    "pata nahi", "pata nahin", "maloom nahi", "malum nahi", "college gaya", "college gayi",
]

ENGLISH_KEYWORDS = {
    "SICK": [
        # "degree" alone is not used ("degree college"); only with a fever number
        ["fever", "feverish", "temperature", "thermometer", "degree fever", "degrees fever"]
        + [f"{n} {unit}" for n in range(99, 106) for unit in ("degree", "degrees")],
        ["sick", "sickness"],
        ["ill", "illness", "unwell", "not well", "not feeling well"],
        ["hospital", "hospitalised", "hospitalized", "admitted"],
        ["doctor", "clinic"],
        ["medicine", "medicines", "tablets"],
        ["vomit", "vomiting", "vomitings"],
        ["cough", "coughing"],
        ["cold"],
        ["headache", "stomach ache", "stomach pain", "body pains", "body pain"],
        ["dengue", "typhoid", "malaria", "jaundice", "viral"],
    ],
    "TRAVEL": [
        ["travel", "travelling", "traveling", "travelled", "traveled"],
        ["journey"],
        ["trip"],
        ["out of station", "out of town"],
        ["bus"],
        ["train"],
        ["flight"],
        ["village", "hometown", "home town", "native place", "native"],
        ["tour"],
        ["vacation"],
    ],
    "FUNCTION": [
        ["marriage"],
        ["wedding"],
        ["function"],
        ["ceremony"],
        ["festival"],
        ["pooja", "puja"],
        ["engagement"],
    ],
    "BUSY": [
        ["busy"],
        ["not free"],
        ["in a meeting"],
    ],
    "NOT_INTERESTED": [
        ["not interested"],
        ["don't call", "do not call", "dont call"],
        ["stop calling"],
        ["wrong number"],
        ["not needed"],
    ],
    "CALLBACK": [
        ["call later", "call me later"],
        ["call back", "callback"],
        ["call tomorrow"],
        ["call in evening", "call in the evening"],
        ["call after"],
        ["later today"],
    ],
}

# Phrases from network announcements and voicemail greetings (Indian
# operators announce in English, Hindi and the regional language). A
# transcript containing one of these is saved as VOICEMAIL, not as a reply.
# Avoid phrases a parent could say, e.g. "call after some time".
VOICEMAIL_PHRASES = [
    # English
    "the number you have dialled", "the number you have dialed", "the number you are calling",
    "the person you are calling", "the subscriber you are calling",
    "not available", "not reachable", "not responding", "not answering",
    "switched off", "switch off", "busy on another call",
    "out of coverage", "out of network", "does not exist", "temporarily out of service",
    "record your message", "leave a message", "leave your message",
    "at the tone", "after the tone", "after the beep",
    "please try again later", "try again later", "try after some time",
    "voicemail", "voice mail",
    # Hindi, native script
    "जिस नंबर", "जिस व्यक्ति", "उत्तर नहीं दे रहे", "उत्तर नहीं दे रही", "जवाब नहीं दे रहे",
    "कृपया थोड़ी देर बाद", "थोड़ी देर बाद प्रयास", "स्विच ऑफ", "स्विच्ड ऑफ", "पहुंच से बाहर",
    "पहुँच से बाहर", "नेटवर्क क्षेत्र से बाहर", "कवरेज क्षेत्र से बाहर", "उपलब्ध नहीं",
    "दूसरी कॉल पर व्यस्त", "किसी अन्य कॉल पर व्यस्त", "नंबर मौजूद नहीं",
    # Hindi, romanised
    "jis number", "jis vyakti", "uttar nahi de rahe", "uttar nahin de rahe", "jawab nahi de rahe",
    "kripya thodi der baad", "thodi der baad prayas", "pahunch se bahar",
    "network kshetra se bahar", "dusri call par vyast", "uplabdh nahi",
    # Telugu, native script
    "మీరు కాల్ చేస్తున్న", "మీరు డయల్ చేసిన", "స్విచ్ ఆఫ్", "అందుబాటులో లేరు",
    "అందుబాటులో లేదు", "స్పందించడం లేదు", "కొద్దిసేపటి తర్వాత", "కాసేపటి తర్వాత",
    "కవరేజ్ ప్రాంతానికి వెలుపల", "వేరే కాల్",
    # Telugu, romanised
    "meeru call chestunna", "meeru dial chesina", "andubatulo leru", "andubatulo ledu",
    "spandinchadam ledu", "koddisepati tarvata", "kasepati tarvata",
]

# Secondary signal: Telugu and Hindi words, in native script and in the
# romanised spelling a speech engine may produce. Used only when the English
# text gives no match (for example if translation was skipped).
INDIC_KEYWORDS = {
    "SICK": [
        ["జ్వర", "jwaram", "jvaram"],                     # te: fever
        ["ఆరోగ్యం బాగాలేదు", "ఒంట్లో బాగాలేదు"],              # te: not well
        ["ఆసుపత్రి", "హాస్పిటల్", "aspatri"],               # te: hospital
        ["దగ్గు", "daggu"],                                # te: cough
        ["జలుబు", "jalubu"],                               # te: cold
        ["తలనొప్పి"],                                      # te: headache
        ["వాంతు"],                                         # te: vomiting
        ["बुखार", "bukhar", "bukhaar"],                     # hi: fever
        ["बीमार", "bimar", "beemar"],                       # hi: sick
        ["तबीयत", "tabiyat", "tabiyet"],                    # hi: health (not good)
        ["अस्पताल", "aspatal"],                 # hi: hospital
        ["खांसी", "khansi"],                                # hi: cough
        ["जुकाम", "सर्दी", "zukam", "jukam"],                # hi: cold
        ["सिरदर्द", "sirdard"],                             # hi: headache
        ["उल्टी", "ulti"],                                  # hi: vomiting
    ],
    "TRAVEL": [
        ["ఊరు", "ఊరి", "ooru", "ooriki"],                  # te: home town
        ["గ్రామ"],                                         # te: village
        ["ప్రయాణ", "prayanam"],                            # te: journey
        ["బస్సు", "రైలు", "ట్రైన్"],                          # te: bus / train
        ["ట్రిప్", "టూర్"],                                  # te: trip / tour
        ["गांव", "गाँव", "gaon", "gaanv"],           # hi: village
        ["यात्रा", "yatra"],                                # hi: journey
        ["सफर", "सफ़र", "safar"],                           # hi: travel
        ["ट्रेन", "ट्रिप"],                                   # hi: train / trip
    ],
    "FUNCTION": [
        ["పెళ్లి", "పెళ్ళి", "pelli"],                       # te: wedding
        ["పండుగ", "panduga"],                              # te: festival
        ["ఫంక్షన్", "వేడుక"],                                # te: function / ceremony
        ["పూజ"],                                          # te: pooja
        ["शादी", "विवाह", "shaadi", "shadi", "vivah"],      # hi: wedding
        ["त्योहार", "tyohar", "tyohaar"],                    # hi: festival
        ["पूजा"],                                         # hi: pooja
        ["समारोह", "फंक्शन"],                               # hi: ceremony / function
    ],
    "BUSY": [
        ["బిజీ"],                                          # te: busy
        ["व्यस्त", "बिज़ी", "बिजी", "vyast"],                 # hi: busy
    ],
    "NOT_INTERESTED": [
        ["కాల్ చేయకండి", "ఫోన్ చేయకండి", "call cheyakandi"],  # te: don't call
        ["कॉल मत", "फोन मत", "call mat karo", "phone mat karo"],  # hi: don't call
    ],
    "CALLBACK": [
        ["తర్వాత కాల్", "తర్వాత ఫోన్", "tarvata call", "taruvatha call"],  # te: call later
        ["बाद में कॉल", "बाद में फोन", "baad mein call", "baad me call"],  # hi: call later
    ],
}
