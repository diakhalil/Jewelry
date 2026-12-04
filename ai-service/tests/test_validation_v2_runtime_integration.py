"""Offline checks for server-owned Validation provider composition."""
from __future__ import annotations

import sys
import types
from pathlib import Path
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agents.jewelry_3d.agent import ConfigurationAgent
from agents.db_agent.agent import ValidationDatabaseEvidenceInterface


def test_configuration_agent_wires_typed_providers_without_model_calls(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("THREE_D_LOCAL_ONLY", raising=False)
    monkeypatch.setenv("OLLAMA_MODEL", "mock-local-model")
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:11434")
    monkeypatch.delenv("SHECRAFT_PRICING_PREVIEW_URL", raising=False)
    monkeypatch.delenv("SHECRAFT_PRICE_CURRENCY", raising=False)

    mock_model = Mock()
    ollama = types.ModuleType("langchain_ollama")
    ollama.ChatOllama = Mock(return_value=mock_model)
    monkeypatch.setitem(sys.modules, "langchain_ollama", ollama)

    configured = ConfigurationAgent()

    assert configured.model is mock_model
    assert isinstance(configured.database_evidence_provider._catalog_callable.__self__, ValidationDatabaseEvidenceInterface)
    assert isinstance(configured.database_evidence_provider._inventory_callable.__self__, ValidationDatabaseEvidenceInterface)
    assert configured.three_d_evidence_provider._validate_configuration_callable.__name__ == "validate_configuration_evidence"
    assert configured.pricing_evidence_provider is None
    assert configured.provider_status["validation_providers"] == {
        "database": True, "pricing": False, "three_d": True,
    }


