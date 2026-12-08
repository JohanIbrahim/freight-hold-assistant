"""Development regressions. Final evaluation labels live separately."""

import unittest

from src.freight_hold_assistant.harness import shipment_candidates


class DraftRegressionTests(unittest.TestCase):
    def test_partial_answer_requires_handover_for_combined_request(self):
        assessment = {"causes": {"state": "supported", "primary": "permit",
                                 "current": [{"cause": "permit", "sources": ["e1"]}]},
                      "timeline": [{"state": "planned", "source": "e2", "code": "departure",
                                    "date": "2026-11-24"}]}
        self.assertEqual(shipment_candidates(assessment, ("hold", "status"), {"e1", "e2"}), [])
        self.assertEqual(len(shipment_candidates(assessment, ("hold",), {"e1"})), 1)

    def test_model_cannot_omit_one_supported_customer_fact(self):
        from src.freight_hold_assistant.harness import customer_selection_complete

        self.assertFalse(customer_selection_complete(["C1"], {"C1": None, "C2": None}))
        self.assertTrue(customer_selection_complete(["C2", "C1"], {"C1": None, "C2": None}))
