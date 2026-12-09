"""Credential-free pure tests for cancellation, completion, and cleanup races."""
import unittest

from supervisor_outcome import assess_outcome


def assess(**overrides):
    values = dict(cancel_sequence=None, completion_sequence=None, provider_status=None,
                  container_terminal=False, stop_requested=False)
    values.update(overrides)
    return assess_outcome(**values)


class SupervisorOutcomeTests(unittest.TestCase):
    def test_generic_error_after_requested_cancel_is_host_cancel_not_provider_ack(self):
        actual = assess(cancel_sequence=1, completion_sequence=2, provider_status="ERROR",
                        container_terminal=True, stop_requested=True)
        self.assertEqual(actual, {
            "outcome": "cancelled_by_supervisor", "cleanup_verified": True,
            "provider_cancel_acknowledged": False, "release_profile": True})

    def test_requested_stop_without_terminal_proof_retains_profile(self):
        actual = assess(cancel_sequence=1, completion_sequence=2, provider_status="ERROR",
                        stop_requested=True)
        self.assertEqual(actual["outcome"], "cancelling")
        self.assertFalse(actual["cleanup_verified"])
        self.assertFalse(actual["release_profile"])

    def test_success_strictly_before_cancel_wins_only_after_cleanup(self):
        values = dict(completion_sequence=1, cancel_sequence=2, provider_status="SUCCESS",
                      stop_requested=True)
        pending = assess(**values)
        self.assertEqual(pending["outcome"], "cleanup_pending")
        self.assertFalse(pending["release_profile"])
        terminal = assess(**values, container_terminal=True)
        self.assertEqual(terminal["outcome"], "completed")
        self.assertTrue(terminal["release_profile"])

    def test_cancel_before_late_success_cannot_become_completed(self):
        actual = assess(cancel_sequence=1, completion_sequence=2, provider_status="SUCCESS",
                        container_terminal=True, stop_requested=True)
        self.assertEqual(actual["outcome"], "cancelled_by_supervisor")
        self.assertFalse(actual["provider_cancel_acknowledged"])

    def test_equal_event_sequences_are_inconclusive_and_retain_profile(self):
        for status in ("SUCCESS", "ERROR", "INTERRUPTED"):
            with self.subTest(status=status):
                actual = assess(cancel_sequence=2, completion_sequence=2,
                                provider_status=status, container_terminal=True,
                                stop_requested=True)
                self.assertEqual(actual["outcome"], "inconclusive")
                self.assertFalse(actual["release_profile"])

    def test_missing_host_stop_cannot_claim_supervisor_cancel(self):
        for status in ("SUCCESS", "ERROR", None):
            with self.subTest(status=status):
                actual = assess(cancel_sequence=1,
                                completion_sequence=2 if status else None,
                                provider_status=status, container_terminal=True)
                self.assertEqual(actual["outcome"], "inconclusive")
                self.assertFalse(actual["release_profile"])
                self.assertFalse(actual["provider_cancel_acknowledged"])

    def test_native_interruption_after_cancel_is_acknowledged_but_needs_cleanup(self):
        values = dict(cancel_sequence=1, completion_sequence=2, provider_status="INTERRUPTED")
        pending = assess(**values)
        self.assertEqual(pending["outcome"], "cancelling")
        self.assertTrue(pending["provider_cancel_acknowledged"])
        self.assertFalse(pending["release_profile"])
        terminal = assess(**values, container_terminal=True)
        self.assertEqual(terminal["outcome"], "cancelled_by_provider")
        self.assertTrue(terminal["release_profile"])

    def test_native_interruption_before_or_without_cancel_is_inconclusive(self):
        for cancel in (None, 3):
            with self.subTest(cancel=cancel):
                actual = assess(cancel_sequence=cancel, completion_sequence=2,
                                provider_status="INTERRUPTED", container_terminal=True)
                self.assertEqual(actual["outcome"], "inconclusive")
                self.assertTrue(actual["provider_cancel_acknowledged"])
                self.assertFalse(actual["release_profile"])

    def test_stop_without_cancel_intent_does_not_turn_error_into_cancel(self):
        actual = assess(completion_sequence=1, provider_status="ERROR",
                        container_terminal=True, stop_requested=True)
        self.assertEqual(actual["outcome"], "failed")
        self.assertFalse(actual["provider_cancel_acknowledged"])

    def test_container_stop_can_confirm_supervisor_cancel_without_native_result(self):
        actual = assess(cancel_sequence=1, stop_requested=True, container_terminal=True)
        self.assertEqual(actual["outcome"], "cancelled_by_supervisor")
        self.assertTrue(actual["release_profile"])
        self.assertFalse(actual["provider_cancel_acknowledged"])

    def test_normal_success_error_and_unknown(self):
        self.assertEqual(assess(completion_sequence=1, provider_status="SUCCESS",
                                container_terminal=True)["outcome"], "completed")
        self.assertEqual(assess(completion_sequence=1, provider_status="ERROR",
                                container_terminal=True)["outcome"], "failed")
        unknown = assess(container_terminal=True)
        self.assertEqual(unknown["outcome"], "inconclusive")
        self.assertFalse(unknown["release_profile"])

    def test_without_terminal_cleanup_no_combination_releases_profile(self):
        for cancel in (None, 1, 2, 3):
            for status in (None, "SUCCESS", "ERROR", "INTERRUPTED"):
                for completion in ((None,) if status is None else (1, 2, 3)):
                    for stop in (False, True):
                        with self.subTest(cancel=cancel, status=status,
                                          completion=completion, stop=stop):
                            actual = assess(cancel_sequence=cancel, completion_sequence=completion,
                                            provider_status=status, stop_requested=stop)
                            self.assertIn(actual["outcome"], ("cleanup_pending", "cancelling"))
                            self.assertFalse(actual["release_profile"])
                            self.assertFalse(actual["cleanup_verified"])
                            self.assertEqual(actual["provider_cancel_acknowledged"],
                                             status == "INTERRUPTED")

    def test_invalid_sequences_and_incomplete_metadata_raise(self):
        for field in ("cancel_sequence", "completion_sequence"):
            for value in (True, False, 0, -1, 1.0, "1", [], {}):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    assess(**{field: value})
        with self.assertRaises(ValueError):
            assess(provider_status="SUCCESS")
        with self.assertRaises(ValueError):
            assess(completion_sequence=1)

    def test_invalid_statuses_and_flags_raise(self):
        for status in ("success", "CANCELLED", "", True, 1, [], {}):
            with self.subTest(status=status), self.assertRaises(ValueError):
                assess(provider_status=status, completion_sequence=1)
        for field in ("container_terminal", "stop_requested"):
            for value in (None, 0, 1, "true"):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    assess(**{field: value})


if __name__ == "__main__":
    unittest.main()
