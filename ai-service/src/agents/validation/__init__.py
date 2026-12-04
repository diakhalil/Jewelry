"""Validation Agent exports, loaded lazily to keep shared-state imports acyclic."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "decide_validation": (".decision", "decide_validation"),
    "CheckName": (".schemas", "CheckName"),
    "CheckResult": (".schemas", "CheckResult"),
    "CheckStatus": (".schemas", "CheckStatus"),
    "ClarificationRequest": (".schemas", "ClarificationRequest"),
    "DecisionRoute": (".schemas", "DecisionRoute"),
    "EvidenceRecord": (".schemas", "EvidenceRecord"),
    "ExpectedAssemblyComponent": (".schemas", "ExpectedAssemblyComponent"),
    "RevisionFeedback": (".schemas", "RevisionFeedback"),
    "ValidationCase": (".schemas", "ValidationCase"),
    "ValidationDecision": (".schemas", "ValidationDecision"),
    "ValidationMode": (".schemas", "ValidationMode"),
    "ValidationRequest": (".schemas", "ValidationRequest"),
    "TrustedValidationInputs": (".schemas", "TrustedValidationInputs"),
    "ValidationAgent": (".agent", "ValidationAgent"),
    "ValidationAgentOutput": (".agent", "ValidationAgentOutput"),
    "run_validation_agent": (".agent", "run_validation_agent"),
    "ValidationOrchestrator": (".orchestrator", "ValidationOrchestrator"),
    "orchestrate_validation": (".orchestrator", "orchestrate_validation"),
    "BackendPricingEvidenceProvider": (".pricing_provider", "BackendPricingEvidenceProvider"),
    "DatabaseAgentEvidenceProvider": (".database_provider", "DatabaseAgentEvidenceProvider"),
    "ThreeDAgentEvidenceProvider": (".three_d_provider", "ThreeDAgentEvidenceProvider"),
}

__all__ = list(_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_name, symbol_name = _EXPORTS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = getattr(import_module(module_name, __name__), symbol_name)
    globals()[name] = value
    return value
