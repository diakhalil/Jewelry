"""Offline regression checks for bounded model retries."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.shared.provider import invoke_provider, provider_request_budget, provider_status


class ProviderError(Exception):
    def __init__(self, code):
        self.code = code


class ProviderRetryTests(unittest.TestCase):
    def test_outage_stops_after_three_calls_with_exponential_delays(self):
        model = Mock()
        model.invoke.side_effect = ProviderError(503)
        with patch("agents.shared.provider.time.sleep") as sleep, provider_request_budget():
            with self.assertRaises(ProviderError):
                invoke_provider(model, [])
        self.assertEqual(model.invoke.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 2])

    def test_quota_authentication_and_configuration_errors_are_not_retried(self):
        for code in (429, 400, 401, 403, 404):
            with self.subTest(code=code):
                model = Mock()
                model.invoke.side_effect = ProviderError(code)
                with patch("agents.shared.provider.time.sleep") as sleep:
                    with self.assertRaises(ProviderError):
                        invoke_provider(model, [])
                self.assertEqual(model.invoke.call_count, 1)
                sleep.assert_not_called()

    def test_transient_error_can_recover_without_replaying_workflow(self):
        model = Mock()
        model.invoke.side_effect = [ProviderError(503), "recovered"]
        with patch("agents.shared.provider.time.sleep"):
            self.assertEqual(invoke_provider(model, []), "recovered")
        self.assertEqual(model.invoke.call_count, 2)

    def test_status_is_extracted_from_langchain_wrapper(self):
        self.assertEqual(provider_status(ValueError("Error calling model (UNAVAILABLE): 503 UNAVAILABLE")), 503)

    def test_retry_is_skipped_when_request_budget_cannot_fit_another_call(self):
        model = Mock()
        model.invoke.side_effect = ProviderError(503)
        with patch("agents.shared.provider.time.monotonic", side_effect=[0, 90, 90]), patch("agents.shared.provider.time.sleep") as sleep:
            with provider_request_budget(), self.assertRaises(ProviderError):
                invoke_provider(model, [])
        self.assertEqual(model.invoke.call_count, 1)
        sleep.assert_not_called()

    def test_parser_error_with_customer_budget_is_not_an_http_error(self):
        from langchain_core.exceptions import OutputParserException
        self.assertIsNone(provider_status(OutputParserException('Invalid output containing budget 1500 and size 500')))
