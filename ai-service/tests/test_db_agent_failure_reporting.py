from src.agents.jewelry_3d import agent as jewelry_agent


def test_database_specialist_does_not_misreport_agent_failure_as_mysql_outage(monkeypatch):
    def fail_before_database_query(_question, _model):
        raise RuntimeError("mocked provider request failure")

    monkeypatch.setattr(jewelry_agent, "answer_database_question", fail_before_database_query)
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()

    result = instance._run_database_specialist({"question": "Are pink diamonds available?", "trace": []})

    assert "couldn't complete the live catalog check" in result["result"].answer
    assert "MySQL" not in result["result"].answer
    assert "BackEnd/.env" not in result["result"].answer
    assert result["trace"][-1]["status"] == "unavailable"


def test_requirements_provider_fallback_does_not_claim_model_is_unconfigured():
    from src.agents.requirements_agent.brief import Brief

    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = object()
    saved = Brief().model_dump()

    result = instance._run_requirements_specialist({
        "question": "I want a 14K gold solitaire diamond ring under $10.",
        "requirements_brief": saved,
        "conversation_history": [],
        "trace": [],
        "use_local": True,
    })

    assert "temporarily unavailable" in result["result"].answer
    assert "needs a configured" not in result["result"].answer
    assert result["requirements_brief"] == saved
    assert result["trace"][-1]["status"] == "unavailable"


def test_requirements_without_configured_model_keeps_configuration_guidance():
    instance = object.__new__(jewelry_agent.ConfigurationAgent)
    instance.model = None

    result = instance._run_requirements_specialist({
        "question": "I want a 14K gold solitaire diamond ring under $10.",
        "requirements_brief": None,
        "conversation_history": [],
        "trace": [],
        "use_local": True,
    })

    assert "needs a configured Gemini or Ollama model" in result["result"].answer



def test_database_agent_uses_provider_minimum_safe_gemini_timeout(monkeypatch):
    import langchain_google_genai

    options = {}

    class StubChatModel:
        def __init__(self, **kwargs):
            options.update(kwargs)

    monkeypatch.setattr(langchain_google_genai, "ChatGoogleGenerativeAI", StubChatModel)
    monkeypatch.setattr(jewelry_agent, "build_assistant_graph", lambda *args, **kwargs: object())
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")
    monkeypatch.delenv("THREE_D_LOCAL_ONLY", raising=False)

    jewelry_agent.ConfigurationAgent(
        database_evidence_provider=object(),
        pricing_evidence_provider=object(),
        three_d_evidence_provider=object(),
    )

    assert options["timeout"] == 30
    assert options["max_retries"] == 0
    assert options["model"] == "gemini-test-model"



def test_unsupported_sql_function_reports_name_without_exposing_query():
    import pytest
    from src.agents.db_agent.agent import DATABASE_SCHEMA, UnsafeDatabaseQuery, validate_read_query

    sql = "SELECT stoneID FROM stone WHERE REGEXP_LIKE(gem, 'diamond')"
    with pytest.raises(UnsafeDatabaseQuery) as error:
        validate_read_query(sql, DATABASE_SCHEMA)

    assert "REGEXP_LIKE" in str(error.value)
    assert "direct comparisons" in str(error.value)
    assert sql not in str(error.value)


def test_truncated_catalog_query_returns_no_rows_as_complete_evidence(monkeypatch):
    from src.agents.db_agent import agent as database_agent

    monkeypatch.setattr(database_agent, "_settings", lambda: {"max_rows": "2"})
    monkeypatch.setattr(
        database_agent,
        "execute_read_query",
        lambda _sql: [
            {"stoneID": "S1", "gem": "diamond", "color": "pink", "qty": 1},
            {"stoneID": "S2", "gem": "diamond", "color": "pink", "qty": 2},
            {"stoneID": "S3", "gem": "diamond", "color": "pink", "qty": 3},
        ],
    )

    result = database_agent.run_read_only_database_query(
        "SELECT stoneID, gem, color, qty FROM stone"
    )

    assert result["ok"] is False
    assert result["truncated"] is True
    assert result["rows"] == []
    assert "WHERE filters" in result["error"]


def test_read_only_evidence_default_row_limit_is_persistently_500(tmp_path, monkeypatch):
    from src.agents.db_agent import agent as database_agent

    ai_env = tmp_path / "ai-service.env"
    backend_env = tmp_path / "backend.env"
    ai_env.write_text("", encoding="utf-8")
    backend_env.write_text("", encoding="utf-8")
    monkeypatch.setattr(database_agent, "AI_SERVICE_ENV", ai_env)
    monkeypatch.setattr(database_agent, "BACKEND_ENV", backend_env)
    for key in ("DB_AGENT_MAX_ROWS", "DB_MAX_ROWS"):
        monkeypatch.delenv(key, raising=False)
    assert database_agent._settings()["max_rows"] == "500"

    # The durable service setting is read from ai-service/.env; credentials
    # are deliberately absent from this configuration test.
    ai_env.write_text("DB_AGENT_MAX_ROWS=500\n", encoding="utf-8")
    assert database_agent._settings()["max_rows"] == "500"


def test_typed_catalog_and_inventory_evidence_use_narrow_guarded_queries(monkeypatch):
    from src.agents.db_agent import agent as database_agent

    seen_queries = []

    def execute(sql):
        seen_queries.append(sql)
        if "FROM stone" in sql:
            if "gem = 'ruby'" in sql and "cut = 'round'" in sql:
                return [{"stoneID": "synthetic-stone", "gem": "ruby", "cut": "round"}]
            if "stoneID IN ('synthetic-stone')" in sql:
                return [{"stoneID": "synthetic-stone", "qty": 7}]
        return []

    monkeypatch.setattr(database_agent, "execute_read_query", execute)
    monkeypatch.setattr(
        database_agent, "run_react_agent",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("typed evidence must not request another LLM turn")),
    )
    interface = database_agent.ValidationDatabaseEvidenceInterface(model=object())
    from src.agents.validation.contracts import (
        CatalogLookupRequest, DatabaseCatalogRequest, DatabaseInventoryRequest,
    )
    from src.agents.validation.schemas import RequestedComponent

    catalog = interface.catalog_candidates(DatabaseCatalogRequest(
        request_fingerprint="catalog-filter-test",
        items=[CatalogLookupRequest(
            component_type="stone", requested_attributes={"gem": "ruby", "cut": "round"},
        )],
    ))
    assert [str(candidate.component_id) for candidate in catalog.catalog_candidates] == ["synthetic-stone"]
    inventory = interface.inventory_snapshot(DatabaseInventoryRequest(
        request_fingerprint="inventory-filter-test",
        components=[RequestedComponent(
            component_type="stone", component_id="synthetic-stone", quantity=1,
        )],
    ))
    assert inventory.components[0].available_quantity == 7
    assert len(seen_queries) == 2
    assert all(" WHERE " in sql for sql in seen_queries)
    assert "gem = 'ruby'" in seen_queries[0]
    assert "cut = 'round'" in seen_queries[0]
    assert "stoneID IN ('synthetic-stone')" in seen_queries[1]


def test_database_answer_rejects_last_truncated_tool_evidence(monkeypatch):
    import json
    import pytest
    from langchain_core.messages import ToolMessage
    from src.agents.db_agent import agent as database_agent

    monkeypatch.setattr(
        database_agent,
        "run_react_agent",
        lambda **_kwargs: {
            "messages": [ToolMessage(
                name="run_read_only_database_query",
                tool_call_id="query-1",
                content=json.dumps({"ok": False, "truncated": True, "rows": []}),
            )],
            "structured_response": database_agent.DatabaseAnswer(
                answer="There are no pink diamonds.", tables=["stone"], row_count=50
            ),
        },
    )

    with pytest.raises(RuntimeError, match="complete query evidence"):
        database_agent.answer_database_question("catalog check", model=object())


def test_database_prompt_requires_narrow_filters_and_allowlisted_functions():
    from src.agents.db_agent.agent import DATABASE_SYSTEM_PROMPT

    assert "WHERE filters" in DATABASE_SYSTEM_PROMPT
    assert "Never scan an entire catalog table" in DATABASE_SYSTEM_PROMPT
    assert "Never use REGEXP/REGEXP_LIKE" in DATABASE_SYSTEM_PROMPT
    assert "LOWER" in DATABASE_SYSTEM_PROMPT



def test_answer_database_question_parses_final_react_json_without_extra_structured_call(monkeypatch):
    import json
    from langchain_core.messages import AIMessage, ToolMessage
    from src.agents.db_agent import agent as database_agent

    observed = {}
    result = {
        "messages": [
            AIMessage(content="", tool_calls=[{
                "name": "run_read_only_database_query",
                "args": {"sql": "SELECT stoneID, gem, color, qty FROM stone WHERE gem = 'diamond' AND color = 'pink'"},
                "id": "query-1",
                "type": "tool_call",
            }]),
            ToolMessage(
                name="run_read_only_database_query",
                tool_call_id="query-1",
                content=json.dumps({"ok": True, "tables": ["stone"], "row_count": 0, "truncated": False}),
            ),
            AIMessage(content=json.dumps({
                "answer": "No matching pink diamond records were found.",
                "tables": ["stone"],
                "row_count": 0,
            })),
        ]
    }

    def fake_runner(**kwargs):
        observed.update(kwargs)
        return result

    monkeypatch.setattr(database_agent, "run_react_agent", fake_runner)
    answer = database_agent.answer_database_question("catalog check", model=object())

    assert answer["row_count"] == 0
    assert answer["tables"] == ["stone"]
    assert "response_format" not in observed
    assert "natural-language" in observed["system_prompt"]


def test_answer_database_question_rejects_invalid_final_json(monkeypatch):
    import json
    import pytest
    from langchain_core.messages import AIMessage, ToolMessage
    from src.agents.db_agent import agent as database_agent

    monkeypatch.setattr(
        database_agent,
        "run_react_agent",
        lambda **_kwargs: {"messages": [
            ToolMessage(
                name="run_read_only_database_query",
                tool_call_id="query-1",
                content=json.dumps({"ok": True, "tables": ["stone"], "row_count": 1, "truncated": False}),
            ),
            AIMessage(content="  "),
        ]},
    )

    with pytest.raises(RuntimeError, match="empty final answer"):
        database_agent.answer_database_question("catalog check", model=object())



def test_compound_and_or_conditions_are_valid_sql_predicates():
    from src.agents.db_agent.agent import DATABASE_SCHEMA, validate_read_query

    sql = (
        "SELECT stoneID, gem, color FROM stone "
        "WHERE gem = 'diamond' AND (color = 'pink' OR color = 'red')"
    )
    validated, tables = validate_read_query(sql, DATABASE_SCHEMA)

    assert tables == ["stone"]
    assert " AND " in validated
    assert " OR " in validated
    assert "LIMIT" in validated


def test_database_answer_uses_natural_language_and_authoritative_tool_metadata(monkeypatch):
    import json
    from langchain_core.messages import AIMessage, ToolMessage
    from src.agents.db_agent import agent as database_agent

    observed = {}
    def fake_runner(**kwargs):
        observed.update(kwargs)
        return {"messages": [
            ToolMessage(
                name="run_read_only_database_query",
                tool_call_id="query-1",
                content=json.dumps({"ok": True, "tables": ["stone"], "row_count": 4, "truncated": False}),
            ),
            AIMessage(content="The catalog query found four matching stone records."),
        ]}

    monkeypatch.setattr(database_agent, "run_react_agent", fake_runner)
    answer = database_agent.answer_database_question("catalog check", model=object())

    assert answer == {
        "answer": "The catalog query found four matching stone records.",
        "tables": ["stone"],
        "row_count": 4,
        "options": [],
    }
    assert "response_format" not in observed
