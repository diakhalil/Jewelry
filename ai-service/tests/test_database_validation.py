"""Validation regressions for SQLGlot function and predicate classification."""

from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from decimal import Decimal
import json
from langchain_core.messages import ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.db_agent.agent import DatabaseAnswer, UnsafeDatabaseQuery, answer_database_question, run_read_only_database_query, validate_read_query


class DatabaseValidationTests(unittest.TestCase):
    def test_decimal_results_are_json_safe_and_keep_exact_values(self):
        with patch("agents.db_agent.agent.execute_read_query", return_value=[{"total": Decimal("1234.50")} ]):
            result = run_read_only_database_query("SELECT SUM(qty) AS total FROM stone")
        self.assertEqual(json.loads(json.dumps(result))["rows"][0]["total"], "1234.50")

    def test_unterminated_string_is_rejected_not_raised(self):
        execute = Mock(side_effect=AssertionError("malformed SQL must not execute"))
        with patch("agents.db_agent.agent.execute_read_query", execute):
            result = run_read_only_database_query(
                "SELECT design_catalog_rule.rule_key FROM design_catalog_rule "
                "WHERE design_catalog_rule.definition LIKE '%stone_count"
            )
        self.assertFalse(result["ok"])
        self.assertIn("not valid MySQL", result["error"])
        execute.assert_not_called()

    def test_all_rejected_queries_cannot_be_reported_as_catalog_success(self):
        observation = ToolMessage(content='{"ok":false,"rows":[]}', name="run_read_only_database_query", tool_call_id="rejected")
        with patch("agents.db_agent.agent.run_react_agent", return_value={"messages": [observation], "structured_response": DatabaseAnswer(answer="Unknown")}), self.assertRaises(UnsafeDatabaseQuery):
            answer_database_question("Available materials?", Mock())

    def test_buttons_require_values_from_a_successful_query(self):
        observation = ToolMessage(content='{"ok":true,"tables":["material"],"row_count":1,"truncated":false,"rows":[{"metal":"Silver"}]}', name="run_read_only_database_query", tool_call_id="approved")
        answer = DatabaseAnswer(answer="Silver is listed.", options=["Silver", "Invented material"])
        with patch("agents.db_agent.agent.run_react_agent", return_value={"messages": [observation], "structured_response": answer}):
            result = answer_database_question("Available materials?", Mock())
        self.assertEqual(result["options"], ["Silver"])

    def test_approved_function_names_do_not_use_argument_names(self):
        for sql in ("SELECT LOWER(metal) FROM material", "SELECT SUM(qty) FROM stone", "SELECT COUNT(*) FROM stone"):
            with self.subTest(sql=sql):
                validate_read_query(sql)

    def test_boolean_predicates_are_not_rejected_as_functions(self):
        validate_read_query("SELECT metal FROM material WHERE LOWER(metal) LIKE '%titanium%' OR LOWER(metal) LIKE '%platinum%'")

    def test_predicates_do_not_allow_unsafe_nested_functions(self):
        for sql in ("SELECT SLEEP(1) FROM material", "DELETE FROM material", "SELECT * FROM customer"):
            with self.subTest(sql=sql), self.assertRaises(UnsafeDatabaseQuery):
                validate_read_query(sql)
