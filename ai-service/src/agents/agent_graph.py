"""Build the LangGraph workflow for SheCraft 3D configuration."""

from langgraph.graph import END, START, StateGraph


def _after_supervisor(state):
    return state.next_node


def build_3d_graph(state_schema, *, supervisor, react, local, validation):
    graph = StateGraph(state_schema)
    graph.add_node("supervisor", supervisor)
    graph.add_node("3d_react", react)
    graph.add_node("3d_local", local)
    graph.add_node("validation", validation)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges(
        "supervisor", _after_supervisor,
        {"3d_react": "3d_react", "3d_local": "3d_local", "end": END},
    )
    graph.add_edge("3d_react", "validation")
    graph.add_edge("3d_local", "validation")
    graph.add_edge("validation", END)
    # Express sends the conversation and current design with each turn.
    return graph.compile()
