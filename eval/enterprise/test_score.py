import json
from pathlib import Path
import unittest

from score import evaluate


class SyntheticScoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_incorrect_retrieval_and_citation_fail_independently(self):
        data = json.loads(Path(__file__).with_name("cases.json").read_text(encoding="utf-8"))
        case = data["cases"][0]
        output = await evaluate(case, {
            "question": case["question"], "status": "completed",
            "result": {"answer": "D2D-CANARY-7", "citations": [{"id": 7, "n": 1}]},
            "retrieved": [{"id": 7, "text": "Other synthetic document"}],
        })
        self.assertEqual(set(output["failed_metrics"]), {
            "context_precision", "context_recall", "citation_correctness", "task_success_rate",
        })
        self.assertIsNone(output["scores"]["faithfulness"])
        self.assertIsNone(output["scores"]["answer_relevancy"])

    async def test_unrelated_observation_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Input evidence mismatch"):
            await evaluate({"id": "fixture", "question": "first"}, {"question": "second"})
