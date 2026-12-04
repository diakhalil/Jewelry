"""Focused offline tests for 3D-to-validation adaptation."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.validation.adaptation import adapt_three_d_inputs, evaluate_adaptation  # noqa: E402
from agents.validation.orchestrator import ValidationOrchestrator  # noqa: E402
from agents.validation.schemas import (  # noqa: E402
    ApprovedAdaptationMapping,
    CheckName,
    CheckStatus,
    ValidationCase,
    ValidationMode,
    ValidationRequest,
)


def _mapping(**overrides):
    values = dict(
        mapping_id="approved-metal-map-1",
        source_path="metal",
        component_type="material",
        catalog_field="finish",
        source_value="finish-a",
        catalog_value="catalog-finish-a",
    )
    values.update(overrides)
    return ApprovedAdaptationMapping(**values)


def _case(**overrides):
    values = dict(
        mode=ValidationMode.COMPLETE,
        three_d_configuration={"metal": "finish-a"},
        three_d_field_provenance={"metal": "explicit"},
        approved_adaptation_mappings=[_mapping()],
    )
    values.update(overrides)
    return ValidationCase(**values)


def test_exact_approved_mapping_creates_typed_catalog_request():
    result = adapt_three_d_inputs(
        {"metal": "finish-a"}, {"metal": "explicit"}, [_mapping()], [],
    )
    assert result.status == "adapted"
    assert result.catalog_requests == [{
        "component_type": "material",
        "requested_attributes": {"finish": "catalog-finish-a"},
    }]


def test_conversation_default_requires_customer_confirmation():
    result = adapt_three_d_inputs(
        {"metal": "finish-a"}, {"metal": "conversation_default"}, [_mapping()], [],
    )
    assert result.status == "clarification_required"
    assert result.unresolved_fields == ["metal"]


def test_missing_mapping_is_incomplete_and_never_infers_catalog_value():
    result = adapt_three_d_inputs({"metal": "finish-a"}, {"metal": "explicit"}, [], [])
    assert result.status == "incomplete"
    assert result.catalog_requests == []


def test_mapping_source_mismatch_is_conflict():
    result = adapt_three_d_inputs(
        {"metal": "finish-b"}, {"metal": "explicit"}, [_mapping()], [],
    )
    assert result.status == "conflict"
    assert result.conflicts == ["mapping_source_mismatch:metal"]


def test_existing_customer_catalog_choice_is_preserved_and_conflict_detected():
    existing = [{"component_type": "material", "requested_attributes": {"finish": "customer-choice"}}]
    result = adapt_three_d_inputs(
        {"metal": "finish-a"}, {"metal": "explicit"}, [_mapping()], existing,
    )
    assert result.status == "conflict"
    assert result.catalog_requests[0]["requested_attributes"]["finish"] == "customer-choice"


def test_duplicate_mapping_is_conflict():
    result = adapt_three_d_inputs(
        {"metal": "finish-a"}, {"metal": "explicit"}, [_mapping(), _mapping()], [],
    )
    assert result.status == "conflict"


def test_evaluator_seals_only_resolved_adaptation():
    case = _case()
    request = ValidationRequest(
        request_fingerprint=case.request_fingerprint,
        mode=case.mode,
        required_checks=[CheckName.ADAPTATION],
    )
    result = evaluate_adaptation(case, request)
    assert result.status == CheckStatus.PASSED
    assert result._is_validated()
    assert result.adaptation_result.status == "adapted"


def test_adaptation_is_mandatory_in_complete_workflow_even_without_mapping():
    case = _case(approved_adaptation_mappings=[])
    class EmptyEvidenceProviders:
        def catalog_candidates(self, request):
            return None

        def inventory_snapshot(self, request):
            return None

        def preview_price(self, request):
            return None

        def validate_configuration(self, request):
            return None

    providers = EmptyEvidenceProviders()
    orchestrator = ValidationOrchestrator(
        case,
        database_provider=providers,
        pricing_provider=providers,
        three_d_provider=providers,
    )
    assert CheckName.ADAPTATION in orchestrator.required_checks
    result = orchestrator.check(CheckName.ADAPTATION)
    assert result.status == CheckStatus.SKIPPED
    decision = orchestrator.run_all()
    assert decision.approved is False
    assert decision.route.value == "incomplete_validation"


def test_focused_3d_validation_also_requires_adaptation():
    case = _case(mode=ValidationMode.FOCUSED)
    orchestrator = ValidationOrchestrator(case)
    assert CheckName.ADAPTATION in orchestrator.required_checks

