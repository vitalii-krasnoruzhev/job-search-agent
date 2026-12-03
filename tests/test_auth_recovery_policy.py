import unittest

from apply.auth_recovery_policy import assess_global_revalidation_result


class TestAuthRecoveryPolicy(unittest.TestCase):
    def test_profile_valid_keeps_trust(self):
        decision = assess_global_revalidation_result("profile_valid", {"failure_reason": ""})
        self.assertEqual(decision["global_revalidation_classification"], "global_auth_still_valid")
        self.assertTrue(decision["global_auth_trust_retained"])
        self.assertFalse(decision["bootstrap_allowed"])
        self.assertFalse(decision["bootstrap_blocked_due_to_weak_evidence"])

    def test_apply_trigger_missing_is_weak_and_blocks_bootstrap(self):
        decision = assess_global_revalidation_result(
            "profile_present_but_not_authenticated",
            {"failure_reason": "apply_trigger_missing"},
        )
        self.assertEqual(
            decision["global_revalidation_classification"],
            "inconclusive_global_revalidation",
        )
        self.assertEqual(decision["revalidation_failure_strength"], "weak")
        self.assertTrue(decision["global_auth_trust_retained"])
        self.assertFalse(decision["bootstrap_allowed"])
        self.assertTrue(decision["bootstrap_blocked_due_to_weak_evidence"])

    def test_strong_auth_signal_allows_bootstrap(self):
        decision = assess_global_revalidation_result(
            "profile_present_but_not_authenticated",
            {"failure_reason": "login_button_visible_in_apply_context"},
        )
        self.assertEqual(
            decision["global_revalidation_classification"],
            "strong_global_auth_loss",
        )
        self.assertEqual(decision["revalidation_failure_strength"], "strong")
        self.assertFalse(decision["global_auth_trust_retained"])
        self.assertTrue(decision["bootstrap_allowed"])
        self.assertFalse(decision["bootstrap_blocked_due_to_weak_evidence"])


if __name__ == "__main__":
    unittest.main()
