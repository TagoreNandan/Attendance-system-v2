import unittest

from classifier import classify, detect_reason


class TestClassifier(unittest.TestCase):

    def check(self, text, reason, needs_review=None, original=None):
        got_reason, matched, got_review = classify(text, original)
        self.assertEqual(got_reason, reason, f"{text!r} matched {matched}")
        if needs_review is not None:
            self.assertEqual(got_review, needs_review, f"{text!r} matched {matched}")
        return matched

    # Cases required by the spec
    def test_no_keyword_is_other(self):
        self.check("I will send him tomorrow", "OTHER", needs_review=True)

    def test_village_is_travel(self):
        self.check("we went to my village", "TRAVEL", needs_review=False)

    def test_business_trip_matches_trip_not_bus(self):
        matched = self.check("he is in business trip", "TRAVEL")
        self.assertIn("trip", matched)
        self.assertNotIn("bus", matched)

    def test_sick_and_travel_needs_review(self):
        _, _, needs_review = classify("fever but we are travelling by train")
        self.assertTrue(needs_review)

    def test_absence_reason_beats_busy(self):
        self.check("I am busy, he has fever", "SICK", needs_review=False)

    def test_call_later_is_callback(self):
        self.check("please call later", "CALLBACK", needs_review=False)

    # Normal cases
    def test_sick(self):
        self.check("My child is sick with a high fever", "SICK", needs_review=False)
        self.check("She was admitted in hospital", "SICK")

    def test_function(self):
        self.check("There is a wedding in our family", "FUNCTION", needs_review=False)

    def test_not_interested(self):
        self.check("Stop calling this number", "NOT_INTERESTED", needs_review=False)
        self.check("wrong number", "NOT_INTERESTED")

    def test_callback(self):
        self.check("Can you call back in the evening", "CALLBACK")

    def test_busy(self):
        self.check("I am in a meeting right now", "BUSY", needs_review=False)

    # Rules
    def test_keyword_group_counts_once(self):
        # travel + travelling are one group, fever is one group -> tie -> OTHER
        self.check("fever, travel, travelling", "OTHER", needs_review=True)

    def test_no_substring_matches(self):
        self.check("he is ill", "SICK")
        self.check("he will come", "OTHER")          # "ill" inside "will"
        self.check("the coldplay concert", "OTHER")  # "cold" inside "coldplay"

    def test_empty_text(self):
        self.assertEqual(classify(""), ("OTHER", [], True))
        self.assertEqual(classify(None), ("OTHER", [], True))

    def test_curly_apostrophe(self):
        self.check("Please don’t call again", "NOT_INTERESTED")

    # Telugu / Hindi secondary signal
    def test_telugu_native_with_suffix(self):
        self.check("", "SICK", original="మా అబ్బాయికి జ్వరంతో ఉన్నాడు")

    def test_hindi_native(self):
        self.check("", "FUNCTION", original="घर में शादी है")
        self.check("", "SICK", original="उसे बुखार है")

    def test_romanised_hindi_in_english_transcript(self):
        self.check("bachche ko bukhar hai", "SICK")

    def test_english_wins_over_indic(self):
        # The English translation is the main signal
        self.check("He has fever", "SICK", original="ఊరికి వెళ్ళాము")

    def test_detect_reason_wrapper(self):
        self.assertEqual(detect_reason("he has cough"), "SICK")


if __name__ == "__main__":
    unittest.main()
