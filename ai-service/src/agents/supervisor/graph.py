"""Build the supervisor workflow that routes to SheCraft specialist agents."""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from ..shared.logging import log_node


def route_after_supervisor(state) -> str:
    """Route to the selected specialist, then validate its result on return."""
    return state.next_node


def route_after_input_guard(state) -> str:
    """Keep unsafe requests away from the supervisor and every specialist."""
    return "supervisor" if state.input_safe else "output_guard"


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
    # The specialist returns control to the supervisor, which sends the completed
    # result through validation. This keeps specialist selection in one place.
    builder.add_edge("jewelry_3d_agent", "supervisor")
    builder.add_edge("rag_agent", "supervisor")
    builder.add_edge("database_agent", "supervisor")
    builder.add_edge("requirements_agent", "supervisor")
    builder.add_edge("validation", "output_guard")
    builder.add_edge("output_guard", END)

    return builder.compile(checkpointer=InMemorySaver())
