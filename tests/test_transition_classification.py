import unittest

from apply.transition_classification import (
    classify_target_page,
    classify_transition_failure,
)


class TestTransitionClassification(unittest.TestCase):
    def test_click_pipeline_failure_classified_narrowly(self):
        result = classify_transition_failure(
            click_path_used="failed",
            click_note="apply_button_click_failed",
        )
        self.assertEqual(result["apply_transition_classification"], "click_failed_no_transition")
        self.assertEqual(result["transition_failure_stage"], "click_pipeline_failed")

    def test_target_detected_without_apply_context_is_not_click_failure(self):
        result = classify_transition_failure(
            click_path_used="direct_target",
            target_url="https://www.stepstone.de/application/dynamic-apply?workflow=ApplyExpress",
        )
        self.assertEqual(result["apply_transition_classification"], "transition_without_apply_context")
        self.assertEqual(
            result["transition_failure_stage"], "target_detected_without_apply_context"
        )

    def test_non_application_target_is_classified_explicitly(self):
        result = classify_target_page(
            url="https://www.stepstone.de/ueber-uns",
            flow_type="unknown",
            clear_apply_context=False,
            authenticated_apply_page_detected=False,
        )
        self.assertEqual(result["target_page_classification"], "stepstone_non_application_target")
        self.assertTrue(result["non_application_target_detected"])
        self.assertEqual(result["apply_transition_classification"], "transitioned_to_non_application_target")

    def test_applyexpress_is_classified_as_stepstone_variant(self):
        result = classify_target_page(
            url="https://www.stepstone.de/application/dynamic-apply?workflow=ApplyExpress",
            flow_type="stepstone_apply_express",
        )
        self.assertEqual(result["target_page_classification"], "stepstone_apply_variant_unsupported")
        self.assertEqual(result["stepstone_apply_variant_detected"], "stepstone_apply_express")

    def test_confirmation_page_classification(self):
        result = classify_target_page(
            url="https://www.stepstone.de/application/confirmation/success",
            flow_type="stepstone_confirmation_success",
        )
        self.assertEqual(result["target_page_classification"], "stepstone_confirmation_like_state")
        self.assertTrue(result["confirmation_like_page_detected"])

    def test_external_target_classification(self):
        result = classify_target_page(
            url="https://jobs.example.com/apply/123",
            flow_type="external_employer_site",
        )
        self.assertEqual(result["target_page_classification"], "external_employer_site")
        self.assertEqual(result["apply_transition_classification"], "transitioned_to_external_employer_site")


if __name__ == "__main__":
    unittest.main()
