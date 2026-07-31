"""LangGraph graph definition for the PR review pipeline.

The graph orchestrates a four-stage pipeline:

    START → fetch_pr → parse_diff → review_agents → summarize → END

``review_agents`` internally fans out to three specialised agents
(Security, Bugs, Style) in parallel, each calling Gemini with its own
system prompt.
"""

from __future__ import annotations

from langgraph.graph import StateGraph, START, END

from .state import ReviewState
from .nodes import (
    fetch_pr_node,
    parse_diff_node,
    review_agents_node,
    summarize_node,
)


def build_review_graph() -> StateGraph:
    """Construct and compile the PR review state graph."""

    builder = StateGraph(ReviewState)

    # ── Register nodes ──────────────────────────────────────────────
    builder.add_node("fetch_pr", fetch_pr_node)
    builder.add_node("parse_diff", parse_diff_node)
    builder.add_node("review_agents", review_agents_node)
    builder.add_node("summarize", summarize_node)

    # ── Define edges ────────────────────────────────────────────────
    builder.add_edge(START, "fetch_pr")
    builder.add_edge("fetch_pr", "parse_diff")
    builder.add_edge("parse_diff", "review_agents")
    builder.add_edge("review_agents", "summarize")
    builder.add_edge("summarize", END)

    return builder.compile()


# Module-level singleton so the graph is compiled once at import time.
review_graph = build_review_graph()
