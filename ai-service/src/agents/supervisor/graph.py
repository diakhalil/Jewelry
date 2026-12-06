"""Build the supervisor workflow that routes to SheCraft specialist agents."""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from ..shared.logging import demo, log_node


def _routed(edge: str, destination: str, reason: str) -> str:
    demo("ROUTE", "conditional edge %s -> %s (%s)", edge, destination, reason)
    return destination


def route_after_supervisor(state) -> str:
    """Route to a specialist, focused validation, or the guarded response."""
    last = state.trace[-1] if state.trace else {}
    reason = {
        "supervisor.route": f"LLM supervisor chose route={last.get('route')}",
        "supervisor.return": "after a specialist: continue or finish",
        "supervisor.requirements_handoff": "3D agent needs a customer choice -> Requirements",
    }.get(last.get("stage"), "supervisor decision")
    return _routed("supervisor", state.next_node, reason)


def route_after_validation(state) -> str:
    """A missing customer choice found during preflight goes back through the supervisor."""
    result = state.result
    if getattr(result, "handoff", None) == "requirements" and not any(
        event.get("stage") == "requirements.agent" for event in state.trace
    ):
        return _routed("validation", "supervisor", "customer choice missing -> Requirements")
    return _routed("validation", "output_guard", "validation finished")


def route_after_input_guard(state) -> str:
    """Keep unsafe requests away from the supervisor and every specialist."""
    if state.input_safe:
        return _routed("input_guard", "supervisor", "input is safe")
    return _routed("input_guard", "output_guard", "input blocked")


def build_assistant_graph(
    state_schema, *, input_guard, output_guard, supervisor, jewelry_specialist,
    rag_specialist, database_specialist, requirements_specialist, validation,
):
    builder = StateGraph(state_schema)
    for name, node in (
        ("input_guard", input_guard),
        ("output_guard", output_guard),
        ("supervisor", supervisor),
        ("jewelry_3d_agent", jewelry_specialist),
        ("rag_agent", rag_specialist),
        ("database_agent", database_specialist),
        ("requirements_agent", requirements_specialist),
        ("validation", validation),
    ):
        builder.add_node(name, log_node(name, node))

    builder.add_edge(START, "input_guard")
    builder.add_conditional_edges(
        "input_guard",
        route_after_input_guard,
        {"supervisor": "supervisor", "output_guard": "output_guard"},
    )
    builder.add_conditional_edges(
        "supervisor",
        route_after_supervisor,
        {
            "jewelry_3d_agent": "jewelry_3d_agent",
            "rag_agent": "rag_agent",
            "database_agent": "database_agent",
            "requirements_agent": "requirements_agent",
            "validation": "validation",
            "end": "output_guard",
        },
    )
    # Specialists return control to the supervisor. It decides whether this turn
    # needs Validation or can go directly to the output guard.
    builder.add_edge("jewelry_3d_agent", "supervisor")
    builder.add_edge("rag_agent", "supervisor")
    builder.add_edge("database_agent", "supervisor")
    builder.add_edge("requirements_agent", "supervisor")
    builder.add_conditional_edges(
        "validation", route_after_validation,
        {"supervisor": "supervisor", "output_guard": "output_guard"},
    )
    builder.add_edge("output_guard", END)

    return builder.compile(checkpointer=InMemorySaver())
