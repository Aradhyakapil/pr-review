"""LangGraph node functions for the PR review agent pipeline.

Each node is an async function that receives the current ``ReviewState``
and returns a dict of state updates.  LangGraph merges these updates into
the shared state using the reducers defined in ``state.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import HumanMessage, SystemMessage

from .prompts import SECURITY_PROMPT, BUGS_PROMPT, STYLE_PROMPT, SUMMARY_PROMPT
from .state import ReviewState
from services.github_service import fetch_pr_data
from services.diff_parser import parse_diff

logger = logging.getLogger(__name__)


# ── Helpers ──────────────────────────────────────────────────────────────────

def _build_llm(api_key: str) -> ChatGoogleGenerativeAI:
    """Create a Gemini LLM instance."""
    return ChatGoogleGenerativeAI(
        model="gemini-2.0-flash",
        google_api_key=api_key,
        temperature=0.1,
        max_output_tokens=4096,
    )


async def _call_agent(
    llm: ChatGoogleGenerativeAI,
    system_prompt: str,
    user_content: str,
    agent_name: str,
) -> list[dict[str, Any]]:
    """Invoke Gemini with a system prompt and parse JSON findings."""
    messages = [
        SystemMessage(content=system_prompt),
        HumanMessage(content=user_content),
    ]
    try:
        response = await llm.ainvoke(messages)
        text = response.content.strip()
        # Strip markdown fences if present
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
            if text.endswith("```"):
                text = text[:-3]
            text = text.strip()
            if text.startswith("json"):
                text = text[4:].strip()

        data = json.loads(text)
        findings = data.get("findings", [])
        # Tag each finding with the agent name
        for f in findings:
            f["agent"] = agent_name
        return findings
    except json.JSONDecodeError:
        logger.warning("Agent %s returned invalid JSON: %s", agent_name, text[:200])
        return []
    except Exception as exc:
        logger.error("Agent %s failed: %s", agent_name, exc)
        raise


def _truncate_diff(diff: str, max_chars: int = 60_000) -> str:
    """Truncate very large diffs to stay within Gemini context limits."""
    if len(diff) <= max_chars:
        return diff
    return diff[:max_chars] + f"\n\n... [truncated — {len(diff) - max_chars:,} chars omitted]"


# ── Graph Nodes ──────────────────────────────────────────────────────────────

async def fetch_pr_node(state: ReviewState) -> dict[str, Any]:
    """Fetch PR metadata and diff from GitHub (or use provided diff text)."""
    pr_url = state.get("pr_url", "")
    diff_text = state.get("diff_text", "")

    if diff_text:
        # User pasted diff directly — skip GitHub fetch
        return {
            "diff_content": diff_text,
            "pr_metadata": {
                "title": "Manual Diff Review",
                "author": "—",
                "base_branch": "—",
                "head_branch": "—",
                "additions": diff_text.count("\n+"),
                "deletions": diff_text.count("\n-"),
                "changed_files": 0,
                "html_url": "",
            },
            "agent_logs": [{"agent": "system", "status": "done", "message": "Diff loaded", "finding_count": 0}],
        }

    if not pr_url:
        return {"error": "No PR URL or diff text provided."}

    try:
        token = state.get("github_token") or None
        metadata, diff = await fetch_pr_data(pr_url, token)
        return {
            "diff_content": diff,
            "pr_metadata": metadata,
            "agent_logs": [
                {"agent": "system", "status": "done", "message": f"Fetched PR #{pr_url.split('/')[-1]}", "finding_count": 0}
            ],
        }
    except Exception as exc:
        return {"error": str(exc)}


async def parse_diff_node(state: ReviewState) -> dict[str, Any]:
    """Parse the raw diff into structured file objects."""
    if state.get("error"):
        return {}

    diff_content = state.get("diff_content", "")
    parsed = parse_diff(diff_content)
    return {
        "parsed_files": parsed,
        "agent_logs": [
            {"agent": "system", "status": "done", "message": f"Parsed {len(parsed)} file(s)", "finding_count": 0}
        ],
    }


async def review_agents_node(state: ReviewState) -> dict[str, Any]:
    """Run Security, Bug, and Style agents in parallel against the diff."""
    if state.get("error"):
        return {}

    api_key = state.get("gemini_api_key", "")
    if not api_key:
        return {"error": "Gemini API key is required."}

    diff = _truncate_diff(state.get("diff_content", ""))
    user_content = f"Review the following code diff:\n\n{diff}"

    llm = _build_llm(api_key)

    # ── Launch all three agents concurrently ─────────────────────────
    async def _run(system_prompt: str, name: str) -> tuple[str, list[dict]]:
        findings = await _call_agent(llm, system_prompt, user_content, name)
        return name, findings

    tasks = [
        _run(SECURITY_PROMPT, "security"),
        _run(BUGS_PROMPT, "bugs"),
        _run(STYLE_PROMPT, "style"),
    ]

    results = await asyncio.gather(*tasks, return_exceptions=True)

    all_findings: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []

    for result in results:
        if isinstance(result, Exception):
            agent_name = "unknown"
            logs.append({"agent": agent_name, "status": "error", "message": str(result), "finding_count": 0})
        else:
            name, findings = result
            all_findings.extend(findings)
            logs.append({"agent": name, "status": "done", "message": "Analysis complete", "finding_count": len(findings)})

    return {"findings": all_findings, "agent_logs": logs}


async def summarize_node(state: ReviewState) -> dict[str, Any]:
    """Synthesise all agent findings into a final summary, score, and risk level."""
    if state.get("error"):
        return {}

    api_key = state.get("gemini_api_key", "")
    llm = _build_llm(api_key)

    # Build context for the summary agent
    findings = state.get("findings", [])
    diff_snippet = _truncate_diff(state.get("diff_content", ""), max_chars=10_000)

    findings_text = json.dumps(findings, indent=2) if findings else "No findings."
    user_content = (
        f"## PR Diff (excerpt)\n{diff_snippet}\n\n"
        f"## Agent Findings\n{findings_text}\n\n"
        f"## PR Metadata\n{json.dumps(state.get('pr_metadata', {}), indent=2)}"
    )

    messages = [
        SystemMessage(content=SUMMARY_PROMPT),
        HumanMessage(content=user_content),
    ]

    try:
        response = await llm.ainvoke(messages)
        text = response.content.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1] if "\n" in text else text[3:]
            if text.endswith("```"):
                text = text[:-3]
            text = text.strip()
            if text.startswith("json"):
                text = text[4:].strip()

        data = json.loads(text)
        return {
            "summary": data.get("summary", ""),
            "overall_score": max(0, min(100, int(data.get("overall_score", 75)))),
            "risk_level": data.get("risk_level", "medium"),
            "change_type": data.get("change_type", "chore"),
            "agent_logs": [
                {"agent": "summary", "status": "done", "message": "Summary generated", "finding_count": 0}
            ],
        }
    except Exception as exc:
        logger.error("Summary agent failed: %s", exc)
        # Provide a fallback summary
        score = max(0, 100 - sum(
            {"critical": 15, "high": 10, "medium": 5, "low": 2, "info": 1}.get(f.get("severity", "info"), 1)
            for f in findings
        ))
        return {
            "summary": "Automated summary generation failed. Please review findings manually.",
            "overall_score": score,
            "risk_level": "high" if score < 50 else "medium" if score < 75 else "low",
            "change_type": "chore",
            "agent_logs": [
                {"agent": "summary", "status": "error", "message": str(exc), "finding_count": 0}
            ],
        }
