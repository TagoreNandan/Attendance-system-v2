"""Final decision rule (pipeline.decide_reason) and the tuned prompt.

The mocked model outputs are the real results from
data/experiments/reprocess-2026-12-22_CSE_physics_A.csv (test rolls only).
All Sarvam calls are mocked.
"""

import json
import re
import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.nlp import pipeline, understand
from app.nlp.pipeline import decide_reason, process_reply
from app.services import experiment_log, sheets

client = TestClient(app)
COLUMN = {name: i for i, name in enumerate(sheets.WORKSHEET_HEADERS)}

# Rows from the comparison CSV: transcript, language, literal translation, model output
REAL = {
    "fever": {
        "text": "He has fever today.",
        "lang": "en",
        "literal": "He has fever today.",
        "model": {
            "english_meaning": "The child has a fever today, so he was absent.",
            "reason": "SICK",
            "key_phrase": "He has fever today",
            "likely_misheard": [],
            "confidence": 0.95,
        },
    },
    "wedding": {
        "text": "घर में शादी है जी!",
        "lang": "hi",
        "literal": "It's a wedding at home!",
        "model": {
            "english_meaning": "There is a wedding at home, so my child is absent today.",
            "reason": "FUNCTION",
            "key_phrase": "घर में शादी है",
            "likely_misheard": [],
            "confidence": 0.95,
        },
    },
    "hai_na": {
        "text": "hai na",
        "lang": "en",
        "literal": "hai na",
        "model": {
            "english_meaning": "I am not sure what you are asking; I did not understand the reason for the call.",
            "reason": "OTHER",
            "key_phrase": "hai na",
            "likely_misheard": [{"heard": "hai na", "probably": "Hi, no?"}],
            "confidence": 0.4,
        },
    },
    "seeing": {
        "text": "మా వాడికి చూడడం వచ్చింది అందుకే రాలేదు",
        "lang": "te",
        "literal": "My son could see it, that's why he didn't come",
        "model": {
            "english_meaning": "My son had an eye problem, that is why he did not come today.",
            "reason": "SICK",
            "key_phrase": "మా వాడికి చూడడం వచ్చింది అందుకే రాలేదు",
            "likely_misheard": [{"heard": "చూడడం", "probably": "కన్ను చూడడం"}],
            "confidence": 0.85,
        },
    },
    "values": {
        "text": "ఏమో అని నాకు విలువలు ఎందుకు రాలేదు",
        "lang": "te",
        "literal": "I don't know why I didn't get any values",
        "model": {
            "english_meaning": "I don't know why I didn't receive any attendance updates.",
            "reason": "PARENT_UNAWARE",
            "key_phrase": "ఏమో అని నాకు విలువలు ఎందుకు రాలేదు",
            "likely_misheard": [{"heard": "విలువలు", "probably": "అటెండెన్స్"}],
            "confidence": 0.75,
        },
    },
    "wandering": {
        "text": (
            "ఏమో అండి క్వాలిటీస్ కి రాకుండా ఎక్కడ తిరుగుతున్నానో నాకేం తెలీదు అండి ఒకసారి గట్టిగా "
            "కూర్చొని చెప్పండి ఇట్లా బంక కొట్టొద్దు క్లాస్ లో పాలిష్ షేరుగ్యులర్ గా రావాలని కంటే "
            "అటెండెన్స్మెంట్ చేస్తాడు. మా మాట థాంక్యూ"
        ),
        "lang": "te",
        "literal": (
            "I don't know, sir, I don't know where I am wandering without coming to the qualities. "
            "Please sit down and tell me firmly, don't mess up like this. Instead of coming to class "
            "polished and regular, he will do attendance. Thank you for your words"
        ),
        "model": {
            "english_meaning": (
                "I do not know where my child is wandering instead of coming to class. "
                "I asked him to attend class regularly and stop bunking, but he only "
                "cares about marking attendance."
            ),
            "reason": "OTHER",
            "key_phrase": "ఎక్కడ తిరుగుతున్నానో నాకేం తెలీదు",
            "likely_misheard": [{"heard": "క్వాలిటీస్", "probably": "క్లాస్"}],
            "confidence": 0.75,
        },
    },
}


def run(case, **model_changes):
    """process_reply on a real transcript with the real (or adjusted) model output."""
    example = REAL[case]
    model = dict(example["model"], **model_changes)
    with (
        patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "true"}),
        patch("app.services.sarvam.translate_to_english", return_value=example["literal"]),
        patch("app.nlp.understand.understand", return_value=dict(model, cost_inr=0.01)),
    ):
        return process_reply(text=example["text"], language=example["lang"], source="twilio")


class TestDecisionBranchesOnRealExamples(unittest.TestCase):

    def test_agree(self):
        for case, reason in (("fever", "SICK"), ("wedding", "FUNCTION")):
            result = run(case)
            self.assertEqual(
                (result["keyword_reason"], result["llm_reason"]), (reason, reason), case
            )
            self.assertEqual(result["reason"], reason)
            self.assertEqual(result["decision_rule"], pipeline.RULE_AGREE)
            self.assertEqual(result["reason_source"], "both")
            self.assertFalse(result["needs_review"])
            self.assertFalse(result["check_answer"])

    def test_low_confidence_model_is_ignored(self):
        # Real row "hai na": keywords OTHER, model BUSY at 0.5 -> keep OTHER, check it
        result = run("hai_na", reason="BUSY", confidence=0.5)
        self.assertEqual((result["keyword_reason"], result["llm_reason"]), ("OTHER", "BUSY"))
        self.assertEqual(result["reason"], "OTHER")
        self.assertEqual(result["decision_rule"], "low_confidence_llm_ignored")
        self.assertEqual(result["reason_source"], "keywords")
        self.assertTrue(result["needs_review"])
        self.assertTrue(result["check_answer"])

    def test_low_confidence_agreement_is_still_checked(self):
        result = run("hai_na")  # the real output: OTHER at 0.4, keywords OTHER
        self.assertEqual(result["reason"], "OTHER")
        self.assertEqual(result["decision_rule"], pipeline.RULE_LOW_CONFIDENCE)
        self.assertTrue(result["check_answer"])

    def test_confidence_exactly_0_6_is_not_ignored(self):
        # Real row: keywords OTHER, model SICK at 0.6 -> not below 0.6, but below
        # the 0.7 needed to fill the gap, so it is a disagreement: SICK, checked
        result = run("seeing", confidence=0.6)
        self.assertEqual((result["keyword_reason"], result["llm_reason"]), ("OTHER", "SICK"))
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["decision_rule"], pipeline.RULE_DISAGREE)
        self.assertTrue(result["needs_review"])
        self.assertTrue(result["check_answer"])

    def test_both_parent_unaware(self):
        result = run("values")
        self.assertEqual(
            (result["keyword_reason"], result["llm_reason"]), ("PARENT_UNAWARE", "PARENT_UNAWARE")
        )
        self.assertEqual(result["reason"], "PARENT_UNAWARE")
        self.assertTrue(result["needs_review"])

    def test_keywords_say_parent_unaware_model_says_other(self):
        # The live call: "I don't know where he is wandering ... tell him firmly not to bunk"
        result = run("wandering")
        self.assertEqual(
            (result["keyword_reason"], result["llm_reason"]), ("PARENT_UNAWARE", "OTHER")
        )
        self.assertEqual(result["reason"], "PARENT_UNAWARE")
        self.assertEqual(result["decision_rule"], pipeline.RULE_PARENT_UNAWARE)
        self.assertEqual(result["reason_source"], "keywords")
        self.assertTrue(result["needs_review"])
        self.assertFalse(result["check_answer"])

    def test_model_says_parent_unaware_keywords_other(self):
        result = run("seeing", reason="PARENT_UNAWARE")
        self.assertEqual(result["keyword_reason"], "OTHER")
        self.assertEqual(result["reason"], "PARENT_UNAWARE")
        self.assertEqual(result["decision_rule"], pipeline.RULE_PARENT_UNAWARE)
        self.assertEqual(result["reason_source"], "llm")

    def test_keywords_found_nothing_model_sure(self):
        result = run("seeing")  # model SICK at 0.85, keywords OTHER
        self.assertEqual((result["keyword_reason"], result["llm_reason"]), ("OTHER", "SICK"))
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["decision_rule"], pipeline.RULE_MODEL_FILLS_GAP)
        self.assertEqual(result["reason_source"], "llm")
        self.assertFalse(result["needs_review"])
        self.assertFalse(result["check_answer"])

    def test_keywords_found_nothing_model_unsure(self):
        result = run("seeing", confidence=0.65)
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["decision_rule"], pipeline.RULE_DISAGREE)
        self.assertTrue(result["needs_review"])
        self.assertTrue(result["check_answer"])

    def test_real_disagreement(self):
        # Keywords SICK ("fever"), model says TRAVEL: the model wins, a person checks
        result = run("fever", reason="TRAVEL", confidence=0.9)
        self.assertEqual(result["reason"], "TRAVEL")
        self.assertEqual(result["decision_rule"], pipeline.RULE_DISAGREE)
        self.assertTrue(result["needs_review"])
        self.assertTrue(result["check_answer"])

    def test_model_says_other_but_keywords_found_reason(self):
        result = run("fever", reason="OTHER", confidence=0.8)
        self.assertEqual(result["reason"], "OTHER")
        self.assertEqual(result["decision_rule"], pipeline.RULE_DISAGREE)
        self.assertTrue(result["check_answer"])

    def test_no_model_answer(self):
        example = REAL["fever"]
        with (
            patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "true"}),
            patch(
                "app.nlp.understand.understand", side_effect=understand.UnderstandError("timeout")
            ),
        ):
            result = process_reply(text=example["text"], language="en", source="twilio")
        self.assertEqual(result["reason"], "SICK")
        self.assertEqual(result["decision_rule"], pipeline.RULE_KEYWORDS_ONLY)
        self.assertEqual(result["reason_source"], "keywords")


class TestDecideReasonFunction(unittest.TestCase):

    def test_table(self):
        cases = [
            # keyword, keyword_review, llm, conf -> final, review, rule, check
            (("SICK", False, None, None), ("SICK", False, pipeline.RULE_KEYWORDS_ONLY, False)),
            (("OTHER", True, None, None), ("OTHER", True, pipeline.RULE_KEYWORDS_ONLY, False)),
            (("SICK", False, "SICK", 0.9), ("SICK", False, pipeline.RULE_AGREE, False)),
            (("SICK", False, "SICK", 0.5), ("SICK", True, pipeline.RULE_LOW_CONFIDENCE, True)),
            (("OTHER", True, "BUSY", 0.5), ("OTHER", True, pipeline.RULE_LOW_CONFIDENCE, True)),
            (
                ("PARENT_UNAWARE", True, "SICK", 0.3),
                ("PARENT_UNAWARE", True, pipeline.RULE_LOW_CONFIDENCE, True),
            ),
            (
                ("OTHER", True, "PARENT_UNAWARE", 0.59),
                ("OTHER", True, pipeline.RULE_LOW_CONFIDENCE, True),
            ),
            (("OTHER", True, "SICK", 0.6), ("SICK", True, pipeline.RULE_DISAGREE, True)),
            (
                ("PARENT_UNAWARE", True, "SICK", 0.9),
                ("PARENT_UNAWARE", True, pipeline.RULE_PARENT_UNAWARE, False),
            ),
            (
                ("SICK", False, "PARENT_UNAWARE", 0.9),
                ("PARENT_UNAWARE", True, pipeline.RULE_PARENT_UNAWARE, False),
            ),
            (
                ("OTHER", True, "TRAVEL", 0.7),
                ("TRAVEL", False, pipeline.RULE_MODEL_FILLS_GAP, False),
            ),
            (("OTHER", True, "TRAVEL", 0.69), ("TRAVEL", True, pipeline.RULE_DISAGREE, True)),
            (("FUNCTION", False, "TRAVEL", 0.95), ("TRAVEL", True, pipeline.RULE_DISAGREE, True)),
        ]
        for args, expected in cases:
            self.assertEqual(decide_reason(*args), expected, args)

    def test_override_threshold_from_config(self):
        with patch.dict("os.environ", {"UNDERSTANDING_OVERRIDE_CONFIDENCE": "0.9"}):
            self.assertEqual(decide_reason("OTHER", True, "SICK", 0.85)[2], pipeline.RULE_DISAGREE)


class TestStorage(unittest.TestCase):

    def post(self, call_sid, case, **model_changes):
        example = REAL[case]
        model = dict(example["model"], **model_changes)
        sheets._worksheet_cache.clear()
        sheet = MagicMock()
        with (
            patch.dict("os.environ", {"UNDERSTANDING_ENABLED": "true"}),
            patch("app.services.sheets.create_daily_sheet", return_value=sheet),
            patch("app.services.sarvam.translate_to_english", return_value=example["literal"]),
            patch("app.nlp.understand.understand", return_value=dict(model, cost_inr=0.01)),
        ):
            client.post(
                f"/gather-action?roll=TEST02&subject=physics&section=A&department=CSE&lang={example['lang']}",
                data={"CallSid": call_sid, "SpeechResult": example["text"], "Confidence": "0.9"},
            )
        return sheet.append_row.call_args[0][0]

    def test_disagreement_is_check_answer_with_both_reasons_stored(self):
        row = self.post("CA_DEC_1", "fever", reason="TRAVEL", confidence=0.9)
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")
        self.assertEqual(row[COLUMN["reason"]], "TRAVEL")
        self.assertEqual(row[COLUMN["keyword_reason"]], "SICK")
        self.assertEqual(row[COLUMN["llm_reason"]], "TRAVEL")
        self.assertEqual(row[COLUMN["decision_rule"]], pipeline.RULE_DISAGREE)

    def test_parent_unaware_row_and_log(self):
        row = self.post("CA_DEC_2", "wandering")
        self.assertEqual(row[COLUMN["reason"]], "PARENT_UNAWARE")
        self.assertEqual(row[COLUMN["decision_rule"]], pipeline.RULE_PARENT_UNAWARE)
        self.assertEqual(row[COLUMN["call_status"]], "completed")

        lines = experiment_log.results_file().read_text(encoding="utf-8").splitlines()
        record = next(json.loads(line) for line in lines if json.loads(line)["id"] == "CA_DEC_2")
        self.assertEqual(record["final_reason"], "PARENT_UNAWARE")
        self.assertEqual(record["keyword_reason"], "PARENT_UNAWARE")
        self.assertEqual(record["llm_reason"], "OTHER")
        self.assertEqual(record["decision_rule"], pipeline.RULE_PARENT_UNAWARE)

    def test_new_columns_are_appended_at_the_end(self):
        self.assertEqual(sheets.WORKSHEET_HEADERS[:6], sheets.OLD_HEADERS)
        self.assertEqual(
            sheets.WORKSHEET_HEADERS[-3:], ["keyword_reason", "llm_reason", "decision_rule"]
        )

    def test_low_confidence_row(self):
        row = self.post("CA_DEC_LOW", "hai_na", reason="BUSY", confidence=0.5)
        self.assertEqual(row[COLUMN["reason"]], "OTHER")
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")
        self.assertEqual(row[COLUMN["needs_review"]], "TRUE")
        self.assertEqual(row[COLUMN["llm_reason"]], "BUSY")
        self.assertEqual(row[COLUMN["decision_rule"]], "low_confidence_llm_ignored")

    def test_seeing_row_at_0_6(self):
        row = self.post("CA_DEC_SEE", "seeing", confidence=0.6)
        self.assertEqual(row[COLUMN["reason"]], "SICK")
        self.assertEqual(row[COLUMN["call_status"]], "CHECK_ANSWER")


class TestPrompt(unittest.TestCase):

    def test_rules_definitions_and_examples(self):
        prompt = understand.SYSTEM_PROMPT
        self.assertIn("Do not invent details", prompt)
        self.assertIn('"had a health problem"', prompt)
        self.assertIn("clearly does not make sense", prompt)
        self.assertIn(
            'Never "correct" numbers, units (Celsius, Fahrenheit, degrees), dates,\n  names', prompt
        )
        self.assertIn("At most 3 items", prompt)
        self.assertIn("If unsure, return an empty list []", prompt)
        for reason in (
            "SICK:",
            "TRAVEL:",
            "FUNCTION:",
            "BUSY:",
            "CALLBACK:",
            "NOT_INTERESTED:",
            "PARENT_UNAWARE:",
            "OTHER:",
        ):
            self.assertIn(reason, prompt)
        # Examples in all three languages, including the PARENT_UNAWARE cases
        self.assertEqual(prompt.count("Transcript (English)"), 1)
        self.assertEqual(prompt.count("Transcript (Telugu)"), 2)
        self.assertEqual(prompt.count("Transcript (Hindi)"), 2)
        self.assertIn("ఎక్కడ తిరుగుతున్నాడో మాకు తెలీదండి", prompt)  # doesn't know where
        self.assertIn("బంక కొట్టొద్దని", prompt)  # strict about bunking
        self.assertIn("had a health problem yesterday", prompt)  # vague health -> SICK

    def test_roles(self):
        prompt = understand.SYSTEM_PROMPT
        self.assertIn("the parent is\n  speaking to the college about their child", prompt)
        self.assertIn('"I asked him"', prompt)
        blocks = re.findall(r'\{"english_meaning": "The parent says.*?\}', prompt, re.S)
        examples = [json.loads(block) for block in blocks]
        self.assertEqual(len(examples), 5)
        for example in examples:
            self.assertTrue(example["english_meaning"].startswith("The parent says"))
            self.assertNotRegex(example["english_meaning"], r"\b(I|you)\b")
            understand.validate(example)  # each example is itself a valid answer


if __name__ == "__main__":
    unittest.main()
