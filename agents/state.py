"""LangGraph state definition for the PR Review Agent system."""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict


class Finding(TypedDict, total=False):
    """A single review finding from an agent."""

    severity: str       # "critical" | "high" | "medium" | "low" | "info"
    title: str
    description: str
    file: str
    line: int | None
    suggestion: str
    agent: str          # "security" | "bugs" | "style"


class AgentLog(TypedDict, total=False):
    """Execution log entry from an agent."""

    agent: str
    status: str         # "running" | "done" | "error"
    message: str
    finding_count: int


class ReviewState(TypedDict, total=False):
    """Shared state that flows through the LangGraph review pipeline.

    Fields annotated with ``operator.add`` act as accumulators so that
    multiple parallel agent nodes can append their results independently
    and LangGraph merges them on fan-in.
    """

    # ── Inputs ──────────────────────────────────────────────────────────
    pr_url: str
    diff_text: str
    github_token: str
    gemini_api_key: str

    # ── Fetched / parsed data ───────────────────────────────────────────
    diff_content: str
    pr_metadata: dict[str, Any]
    parsed_files: list[dict[str, Any]]

    # ── Agent outputs (reducers for parallel fan-in) ────────────────────
    findings: Annotated[list[Finding], operator.add]
    agent_logs: Annotated[list[AgentLog], operator.add]

    # ── Synthesis ───────────────────────────────────────────────────────
    summary: str
    overall_score: int
    risk_level: str
    change_type: str

    # ── Error handling ──────────────────────────────────────────────────
    error: str
