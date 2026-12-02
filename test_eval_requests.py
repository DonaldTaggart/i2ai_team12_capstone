"""The sentence-to-constraint rows. No solver run and no model call."""
import os
import unittest

from eval_requests import load_quinn, translation_rows


class RequestTranslationTests(unittest.TestCase):
    def setUp(self):
        self._previous = os.environ.get("PLANNER_DATASET")

    def tearDown(self):
        if self._previous is None:
            os.environ.pop("PLANNER_DATASET", None)
        else:
            os.environ["PLANNER_DATASET"] = self._previous

    def test_each_sentence_matches_its_constraint(self):
        transcript, _major, _catalog, _offerings, start = load_quinn()
        rows = translation_rows(transcript, start)
        self.assertGreaterEqual(len(rows), 10)
        missed = [row for row in rows if not row["ok"]]
        self.assertEqual(missed, [])


if __name__ == "__main__":
    unittest.main()
