"""Offline integration tests for supervisor-to-Validation-Agent delegation."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from agents.api import create_router
from agents.brief import Brief, Preference, RequirementsUpdate
from agents.graph import DelegateValidation, build_graph
from src.validation.agent import ValidationAgentRequest, ValidationAgentState
from src.validation.api import router as validation_router


def tool_call(name, args, call_id=None):
    return {
        "name": name,
        "args": args,
        "id": call_id or str(uuid4()),
        "type": "tool_call",
    }


def validation_reply(request, *, catalog=None, route="clarification_required", approved=False,
                     evidence=None, clarifications=None, response="Catalog check needs customer confirmation.",
                     tool_observations=None):
    return ValidationAgentState(
        session_id=request.session_id,
        final_response=response,
        deterministic_response=response,
        agent_response=response,
        routing_decision={"route": route, "approved": approved},
        validation_results={"valid": False, "status": "clarification_required", "checks": {
            "catalog": {"status": "clarification_required", "result": catalog or {}}
        }},
        validation_evidence=evidence,
        tool_observations=tool_observations or [],
        clarification_requests=clarifications or [],
        handoff={"feedback": [{
            "recipient": "customer", "failed_check": "catalog", "affected_fields": ["stone"],
            "explanation": "Confirm a matching catalog candidate.", "suggested_actions": [],
            "customer_confirmation_required": True,
        }]},
    )


def graph_fixture(supervisor_result, validation_runner=None, *, focused_catalog_runner=None,
                  requirements_update=None, knowledge=None):
    supervisor = Mock()
    supervisor.invoke.return_value = supervisor_result
    specialist = Mock()
    specialist.invoke.return_value = AIMessage(content="Requirements were updated.")
    structure = Mock()
    if requirements_update is None:
        requirements_update = RequirementsUpdate(
            informational=False, new_design=False, replacements=[], clear_fields=[],
            conflicts=[], reply="",
        )
    structure.invoke.return_value = requirements_update
    model = Mock()
    model.bind_tools.side_effect = [supervisor, specialist]
    model.with_structured_output.return_value = structure
    graph = build_graph(knowledge or (lambda _: {"answer": "Guide answer.", "sources": []}), model,
                        validation_agent_runner=validation_runner,
                        focused_catalog_validation_runner=focused_catalog_runner)
    return graph, model, supervisor, specialist, structure


def run(graph, message, conversation_id=None, brief=None):
    conversation_id = conversation_id or str(uuid4())
    payload = {"message": message, "conversation_id": conversation_id}
    if brief is not None:
        payload["brief"] = brief.model_dump(mode="json") if isinstance(brief, Brief) else brief
    result = graph.invoke(payload, {"configurable": {"thread_id": conversation_id}})
    return result, conversation_id


class SupervisorValidationIntegrationTests(unittest.TestCase):
    def test_supervisor_registers_validation_as_a_model_selected_tool(self):
        call_id = "catalog-call-1"
        graph, model, supervisor, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check whether 14K Gold is listed."}, call_id)
        ]), lambda request: validation_reply(request))

        result, _ = run(graph, "Check the catalog.", brief=Brief(preferences=[
            Preference(field="metal", value="14K Gold", intent="required")
        ]))

        registered = model.bind_tools.call_args_list[0].args[0]
        self.assertEqual([tool.__name__ for tool in registered], [
            "DelegateRequirements", "ConsultGuides", "DelegateValidation"
        ])
        self.assertEqual(DelegateValidation.model_fields.keys(), {"request", "scope"})
        self.assertEqual(supervisor.invoke.call_count, 1)
        observation = next(m for m in result["supervisor_work"]
                           if isinstance(m, ToolMessage) and m.name == "DelegateValidation")
        self.assertEqual(observation.tool_call_id, call_id)

    def test_session_id_and_exact_supported_brief_mapping_reach_validation_agent(self):
        received = []

        def runner(request):
            received.append(request)
            return validation_reply(request, catalog={"status": "matched", "matches": {}})

        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check this catalog choice."})
        ]), runner)
        brief = Brief(preferences=[
            Preference(field="jewelry_type", value="ring", intent="required"),
            Preference(field="metal", value="14K Gold", intent="required"),
            Preference(field="stone", value="Diamond", intent="required"),
            Preference(field="stone_color", value="Pink", intent="preferred"),
        ])
        result, session_id = run(graph, "Is this in the catalog?", brief=brief)

        self.assertEqual(len(received), 1)
        request = received[0]
        self.assertIsInstance(request, ValidationAgentRequest)
        self.assertEqual(request.session_id, session_id)
        self.assertEqual(request.catalog_preferences, {
            "material": "14K Gold", "stones": [{"gem": "Diamond", "color": "Pink"}]
        })
        self.assertEqual(request.customer_preferences["requirements_brief"]["preferences"],
                         brief.model_dump(mode="json")["preferences"])
        self.assertEqual(request.customer_preferences["preference_provenance"][3]["intent"], "preferred")
        self.assertEqual(request.inventory_request, {})
        self.assertIsNone(request.price_request)
        self.assertIsNone(request.budget)
        self.assertIsNone(request.proposed_design)
        self.assertIsNone(request.three_d_configuration)
        self.assertTrue({"inventory_request", "price_request", "proposed_design", "budget",
                         "three_d_configuration", "three_d_confirmed_components"}.issubset(request.model_fields_set))
        self.assertEqual(result["validation_results"][0]["scope"], "focused_catalog_only")

    def test_focused_catalog_result_preserves_unavailable_and_ambiguous_candidates(self):
        scenarios = [
            ("not_found", {"status": "not_found", "candidates": [],
                            "alternatives": [{"id": "S019", "metadata": {"gem": "Sapphire", "color": "Pink"}}]}),
            ("ambiguous", {"status": "ambiguous", "candidates": [
                {"id": "S01", "metadata": {"gem": "Ruby"}},
                {"id": "S02", "metadata": {"gem": "Ruby"}},
            ], "alternatives": []}),
        ]
        for status, catalog_result in scenarios:
            with self.subTest(status=status):
                runner = lambda request, data=catalog_result: validation_reply(
                    request, catalog=data,
                    clarifications=[{"code": status, "message": f"Catalog status: {status}", "fields": ["stone"]}],
                )
                graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
                    tool_call("DelegateValidation", {"request": "Check this gemstone."})
                ]), runner)
                result, _ = run(graph, "Is this gemstone listed?", brief=Brief(preferences=[
                    Preference(field="stone", value="Pink Diamond", intent="required")
                ]))

                outcome = result["validation_results"][0]
                self.assertEqual(outcome["scope"], "focused_catalog_only")
                self.assertEqual(outcome["approval_claim_allowed"], False)
                self.assertEqual(outcome["agent_state"]["validation_results"]["checks"]["catalog"]["result"], catalog_result)
                self.assertIn(f"Catalog status: {status}", [c["message"] for c in outcome["clarifications"]])

    def test_empty_brief_direct_catalog_uses_fresh_current_turn_request_and_blocks_approval(self):
        received = []

        def focused_runner(request):
            received.append(request)
            return validation_reply(
                request,
                catalog={"status": "not_found", "matches": {"stones": [{
                    "status": "not_found", "requested_attributes": {"gem": "Diamond", "color": "Pink"},
                    "candidates": [], "alternatives": [{"id": "S-PINK", "metadata": {
                        "gem": "Sapphire", "color": "Pink"}}],
                }]}},
                route="approved", approved=True,
                evidence={"complete_validation": True, "valid": True},
                response="The design is approved.",
                tool_observations=[{"tool": "resolve_catalog", "arguments": {}, "result": {
                    "status": "not_found", "matches": {"stones": [{
                        "status": "not_found", "requested_attributes": {"gem": "Diamond", "color": "Pink"},
                        "candidates": [], "alternatives": [{"id": "S-PINK", "metadata": {
                            "gem": "Sapphire", "color": "Pink"}}],
                    }]},
                }}],
            )

        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[tool_call(
            "DelegateValidation", {"request": "Check whether pink diamonds are listed.",
                                   "scope": "focused_catalog"}, "direct-catalog-id"
        )]), validation_runner=Mock(), focused_catalog_runner=focused_runner)
        result, conversation_id = run(graph, "Do you have pink diamonds?", brief=Brief())

        self.assertEqual(len(received), 1)
        request = received[0]
        self.assertIsInstance(request, ValidationAgentRequest)
        self.assertEqual(request.session_id, conversation_id)
        self.assertIn("Do you have pink diamonds?", request.message)
        self.assertIn("Check whether pink diamonds are listed.", request.message)
        self.assertIsNone(request.catalog_preferences)
        self.assertEqual(request.inventory_request, {})
        self.assertIsNone(request.price_request)
        self.assertIsNone(request.proposed_design)
        self.assertIsNone(request.budget)
        self.assertIsNone(request.three_d_configuration)
        outcome = result["validation_results"][0]
        self.assertTrue(outcome["direct_current_turn"])
        self.assertFalse(outcome["approval_claim_allowed"])
        self.assertEqual(outcome["catalog_result"]["matches"]["stones"][0]["alternatives"][0]["id"], "S-PINK")
        self.assertNotIn("design is approved", outcome["response"].casefold())
        self.assertIn("complete design validation", outcome["response"].casefold())
        observation = next(m for m in result["supervisor_work"]
                           if isinstance(m, ToolMessage) and m.name == "DelegateValidation")
        self.assertEqual(observation.tool_call_id, "direct-catalog-id")

    def test_focused_catalog_scope_is_explicit_and_complete_request_cannot_use_it(self):
        focused = Mock(return_value=validation_reply(
            ValidationAgentRequest(session_id="unused"), catalog={"status": "matched"}
        ))
        full = Mock()
        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[tool_call(
            "DelegateValidation", {"request": "Fully validate and approve this design.",
                                   "scope": "focused_catalog"}
        )]), validation_runner=full, focused_catalog_runner=focused)
        result, _ = run(graph, "Please fully validate and approve this design.", brief=Brief())

        focused.assert_not_called()
        full.assert_not_called()
        outcome = result["validation_results"][0]
        self.assertEqual(outcome["status"], "clarification_required")
        self.assertFalse(outcome["approval_claim_allowed"])
        self.assertIsNone(outcome["agent_state"])

    def test_unscoped_empty_brief_keeps_legacy_behavior(self):
        focused = Mock()
        full = Mock()
        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[tool_call(
            "DelegateValidation", {"request": "Is this material in the catalog?"}
        )]), validation_runner=full, focused_catalog_runner=focused)
        result, _ = run(graph, "Is this material in the catalog?", brief=Brief())

        focused.assert_not_called()
        full.assert_not_called()
        self.assertEqual(result["validation_results"][0]["status"], "clarification_required")
        self.assertFalse(result["validation_results"][0]["direct_current_turn"])

    def test_direct_catalog_followups_and_other_sessions_do_not_reuse_brief_inputs(self):
        selected = AIMessage(content="", tool_calls=[tool_call(
            "DelegateValidation", {"request": "Check current catalog wording.", "scope": "focused_catalog"}
        )])
        supervisor = Mock()
        supervisor.invoke.return_value = selected
        model = Mock()
        model.bind_tools.side_effect = [supervisor, Mock()]
        model.with_structured_output.return_value = Mock()
        received = []

        def focused_runner(request):
            received.append(request)
            return validation_reply(request, catalog={"status": "ambiguous", "matches": {}})

        graph = build_graph(Mock(return_value={"answer": "", "sources": []}), model,
                            validation_agent_runner=Mock(),
                            focused_catalog_validation_runner=focused_runner)
        stale_brief = Brief(preferences=[Preference(field="stone", value="Pink Diamond", intent="required")])
        _, session_one = run(graph, "Actually, check blue sapphire.", brief=stale_brief)
        _, _ = run(graph, "Now check green emerald.", session_one, brief=stale_brief)
        _, session_two = run(graph, "Check red ruby.", brief=stale_brief)

        self.assertEqual([item.session_id for item in received], [session_one, session_one, session_two])
        for item, phrase in zip(received, ["Actually, check blue sapphire.",
                                           "Now check green emerald.", "Check red ruby."]):
            self.assertIn(phrase, item.message)
            self.assertIsNone(item.catalog_preferences)
            self.assertEqual(item.inventory_request, {})
            self.assertIsNone(item.price_request)
            self.assertIsNone(item.proposed_design)
            self.assertIsNone(item.budget)
            self.assertIsNone(item.three_d_configuration)

    def test_missing_or_unsupported_mappings_return_clarifications_without_running_agent(self):
        runner = Mock()
        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Validate my design."})
        ]), runner)

        result, _ = run(graph, "Validate my design.", brief=Brief(preferences=[
            Preference(field="jewelry_type", value="ring", intent="required"),
            Preference(field="style", value="Celeste Solitaire", intent="required"),
            Preference(field="measurement", value="US size 7", intent="required"),
            Preference(field="budget_max", value="USD 100", intent="required", amount=100, unit="USD"),
        ], missing=["metal", "stone_count"]))

        runner.assert_not_called()
        outcome = result["validation_results"][0]
        self.assertEqual(outcome["status"], "clarification_required")
        codes = {item["code"] for item in outcome["clarifications"]}
        self.assertTrue({"brief_field_missing", "jewelry_style_mapping_unavailable",
                         "measurement_mapping_unavailable", "budget_currency_compatibility_unestablished",
                         "no_supported_catalog_query"}.issubset(codes))
        self.assertFalse(outcome["approval_claim_allowed"])

    def test_malformed_validation_tool_arguments_are_clarification_not_technical_errors(self):
        runner = Mock()
        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {}, "missing-request-id")
        ]), runner)

        result, _ = run(graph, "Validate this.", brief=Brief(preferences=[
            Preference(field="metal", value="Gold", intent="required")
        ]))

        runner.assert_not_called()
        outcome = result["validation_results"][0]
        self.assertEqual(outcome["status"], "clarification_required")
        self.assertEqual(outcome["clarifications"][0]["code"], "validation_request_missing")

    def test_technical_failure_is_reported_without_raw_exception_details(self):
        def runner(_request):
            raise RuntimeError("backend failure with secret-like private detail")

        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check material."})
        ]), runner)
        result, _ = run(graph, "Is this material available?", brief=Brief(preferences=[
            Preference(field="metal", value="Gold", intent="required")
        ]))

        outcome = result["validation_results"][0]
        self.assertEqual(outcome["status"], "technical_error")
        self.assertEqual(outcome["error_type"], "RuntimeError")
        self.assertNotIn("secret-like", json.dumps(outcome))
        self.assertFalse(outcome["approval_claim_allowed"])

    def test_validation_agents_technical_route_is_not_mislabeled_as_a_design_result(self):
        def runner(request):
            return ValidationAgentState(
                session_id=request.session_id,
                routing_decision={"route": "technical_error", "approved": False},
                deterministic_response="Validation could not be completed because a service failed.",
                final_response="Validation could not be completed because a service failed.",
                validation_results={"status": "error", "complete_validation": False,
                                    "technical_errors": [{"check": "catalog", "message": "backend unavailable"}]},
            )

        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check the material."})
        ]), runner)
        result, _ = run(graph, "Is gold listed?", brief=Brief(preferences=[
            Preference(field="metal", value="Gold", intent="required")
        ]))

        outcome = result["validation_results"][0]
        self.assertEqual(outcome["status"], "technical_error")
        self.assertEqual(outcome["agent_route"], "technical_error")
        self.assertIn("service failed", outcome["response"])
        self.assertNotIn("design needs a revision", result["answer"].casefold())

    def test_stale_or_fabricated_approval_is_suppressed_by_adapter_readiness(self):
        def runner(request):
            return validation_reply(
                request, route="approved", approved=True,
                evidence={"complete_validation": True, "valid": True},
                response="The design is approved.",
            )

        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Validate this design."})
        ]), runner)
        result, _ = run(graph, "Please validate this design.", brief=Brief(preferences=[
            Preference(field="metal", value="Gold", intent="required")
        ]))

        outcome = result["validation_results"][0]
        self.assertFalse(outcome["approval_claim_allowed"])
        self.assertNotIn("design is approved", outcome["response"].casefold())
        self.assertIn("does not establish complete design validation", outcome["response"])
        self.assertIn("does not establish complete design validation", result["answer"])

    def test_requirements_is_processed_before_validation_for_fresh_brief(self):
        call_validation = tool_call("DelegateValidation", {"request": "Check the updated metal."}, "val-id")
        call_requirements = tool_call("DelegateRequirements", {"request": "Change the metal."}, "req-id")
        selected = AIMessage(content="", tool_calls=[call_validation, call_requirements])
        update = RequirementsUpdate(
            informational=False, new_design=False,
            replacements=[Preference(field="metal", value="14K Gold", intent="required")],
            clear_fields=[], conflicts=[], reply="Saved 14K Gold.",
        )
        received = []

        def runner(request):
            received.append(request)
            return validation_reply(request)

        graph, _, _, specialist, _ = graph_fixture(selected, runner, requirements_update=update)
        result, _ = run(graph, "Change it to 14K Gold and check the catalog.", brief=Brief())

        self.assertEqual(received[0].catalog_preferences, {"material": "14K Gold"})
        self.assertEqual(result["brief"]["preferences"][0]["value"], "14K Gold")
        messages = [m for m in result["supervisor_work"] if isinstance(m, ToolMessage)]
        self.assertEqual([m.tool_call_id for m in messages], ["req-id", "val-id"])
        self.assertEqual([m.name for m in messages], ["DelegateRequirements", "DelegateValidation"])
        specialist.invoke.assert_called_once()

    def test_multiple_validation_calls_are_bounded_and_keep_each_tool_call_id(self):
        calls = [
            tool_call("DelegateValidation", {"request": "Check the metal."}, "val-one"),
            tool_call("DelegateValidation", {"request": "Check the stone."}, "val-two"),
        ]
        runner = Mock(side_effect=lambda request: validation_reply(request))
        graph, _, _, _, _ = graph_fixture(AIMessage(content="", tool_calls=calls), runner)
        result, _ = run(graph, "Check the design.", brief=Brief(preferences=[
            Preference(field="metal", value="Silver", intent="required")
        ]))

        runner.assert_called_once()
        messages = [m for m in result["supervisor_work"] if isinstance(m, ToolMessage)]
        self.assertEqual([m.tool_call_id for m in messages], ["val-one", "val-two"])
        self.assertEqual(result["validation_results"][1]["clarifications"][0]["code"], "multiple_validation_delegations")

    def test_session_isolation_and_current_turn_results_clear_stale_state(self):
        selected = AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check the current material."})
        ])
        supervisor = Mock()
        supervisor.invoke.return_value = selected
        specialist = Mock()
        structure = Mock()
        model = Mock()
        model.bind_tools.side_effect = [supervisor, specialist]
        model.with_structured_output.return_value = structure
        calls = []

        def runner(request):
            calls.append(request)
            return validation_reply(
                request,
                evidence={"complete_validation": True, "valid": True} if len(calls) == 1 else None,
            )

        graph = build_graph(Mock(return_value={"answer": "", "sources": []}), model,
                            validation_agent_runner=runner)
        brief = Brief(preferences=[Preference(field="metal", value="Silver", intent="required")])
        first, session_a = run(graph, "Check current material.", brief=brief)
        second, _ = run(graph, "Check current material again.", session_a, brief=brief)
        third, session_b = run(graph, "Check another conversation.", brief=brief)

        self.assertEqual([item.session_id for item in calls], [session_a, session_a, session_b])
        self.assertEqual(len(second["validation_results"]), 1)
        self.assertIsNone(second["validation_results"][0]["agent_state"]["validation_evidence"])
        self.assertEqual(first["validation_results"][0]["session_id"], session_a)
        self.assertEqual(third["validation_results"][0]["session_id"], session_b)
        for request in calls:
            self.assertEqual(request.inventory_request, {})
            self.assertIsNone(request.price_request)
            self.assertIsNone(request.three_d_configuration)

    def test_requirements_guide_and_validation_routers_remain_available(self):
        graph, _, _, _, _ = graph_fixture(AIMessage(content="Direct response."))
        app = FastAPI()
        app.include_router(create_router(lambda _: {"answer": "Guide.", "sources": []}, lambda _: graph))
        app.include_router(validation_router)

        with TestClient(app) as client:
            paths = set(app.openapi()["paths"])
            self.assertIn("/api/assistant/chat", paths)
            self.assertIn("/validation/agent", paths)
            self.assertIn("/validation/run", paths)
            supervisor_response = client.post("/api/assistant/chat", json={
                "conversation_id": str(uuid4()), "message": "Hello"
            })
            self.assertEqual(supervisor_response.status_code, 200)
            events = [json.loads(line) for line in supervisor_response.text.splitlines()]
            self.assertEqual(events[-1]["type"], "result")
            self.assertEqual(events[-1]["validation_results"], [])
            decision = client.post("/validation/decision", json={
                "unified_validation_result": {"valid": False, "status": "clarification_required"}
            })
            self.assertEqual(decision.status_code, 200)

    def test_validation_and_guide_delegations_preserve_both_real_observations(self):
        selected = AIMessage(content="", tool_calls=[
            tool_call("DelegateValidation", {"request": "Check the material."}, "validation-id"),
            tool_call("ConsultGuides", {"question": "How should jewelry be cleaned?"}, "guide-id"),
        ])
        runner = lambda request: validation_reply(
            request,
            catalog={"status": "not_found", "alternatives": [{"id": "M2", "metadata": {"metal": "Silver"}}]},
            clarifications=[{"code": "not_found", "message": "Confirm an available material.", "fields": ["metal"]}],
        )
        graph, _, _, _, _ = graph_fixture(selected, runner, knowledge=lambda _: {
            "answer": "Use a soft cloth. [T1]", "sources": [
                {"label": "T1", "kind": "text", "file_name": "Care.pdf"}
            ]
        })
        result, _ = run(graph, "Is silver available and how do I clean it?", brief=Brief(preferences=[
            Preference(field="metal", value="Silver", intent="required")
        ]))

        self.assertIn("Use a soft cloth. [T1]", result["answer"])
        self.assertIn("Validation Agent:", result["answer"])
        self.assertTrue(result["validation_results"][0]["clarifications"])
        observations = [message for message in result["supervisor_work"] if isinstance(message, ToolMessage)]
        self.assertEqual({message.name for message in observations}, {"ConsultGuides", "DelegateValidation"})
        self.assertEqual({message.tool_call_id for message in observations}, {"guide-id", "validation-id"})


if __name__ == "__main__":
    unittest.main()
