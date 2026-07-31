"""FastAPI application — serves the PR Review Agent API and static frontend."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agents.graph import review_graph

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s")
logger = logging.getLogger(__name__)

# ── FastAPI app ──────────────────────────────────────────────────────────────

app = FastAPI(title="PR Review Agent", version="1.0.0")

STATIC_DIR = Path(__file__).parent / "static"


# ── Request / Response schemas ───────────────────────────────────────────────

class ReviewRequest(BaseModel):
    """Payload for the /api/review endpoint."""
    pr_url: str | None = None
    diff_text: str | None = None
    github_token: str | None = None
    gemini_api_key: str


# ── Helper ───────────────────────────────────────────────────────────────────

def _sse(data: dict[str, Any]) -> str:
    """Format a dict as a Server-Sent Events data line."""
    return f"data: {json.dumps(data, default=str)}\n\n"


def _serialise_state(state: dict) -> dict:
    """Prepare the final state dict for JSON serialisation."""
    # Remove the API key before sending to the client
    safe = {k: v for k, v in state.items() if k not in ("gemini_api_key", "github_token")}
    return safe


# ── Routes ───────────────────────────────────────────────────────────────────

@app.post("/api/review")
async def review_pr(req: ReviewRequest):
    """Run the full LangGraph review pipeline and stream progress via SSE.

    The response is ``text/event-stream``.  Each event is a JSON object
    with a ``type`` field:

    * ``{"type": "progress", "node": "...", ...}``
    * ``{"type": "complete", "result": {...}}``
    * ``{"type": "error",    "message": "..."}``
    """

    async def event_stream():
        try:
            # ── Build initial state ──────────────────────────────────
            initial_state: dict[str, Any] = {
                "pr_url": req.pr_url or "",
                "diff_text": req.diff_text or "",
                "github_token": req.github_token or "",
                "gemini_api_key": req.gemini_api_key,
                "diff_content": "",
                "pr_metadata": {},
                "parsed_files": [],
                "findings": [],
                "agent_logs": [],
                "summary": "",
                "overall_score": 0,
                "risk_level": "",
                "change_type": "",
                "error": "",
            }

            yield _sse({"type": "progress", "node": "fetch_pr", "status": "running"})

            # ── Stream graph execution ───────────────────────────────
            accumulated: dict[str, Any] = {**initial_state}

            async for chunk in review_graph.astream(initial_state, stream_mode="updates"):
                for node_name, update in chunk.items():
                    # Merge into accumulated state
                    for key, value in update.items():
                        if key in ("findings", "agent_logs") and isinstance(value, list):
                            accumulated.setdefault(key, [])
                            accumulated[key] = accumulated[key] + value
                        else:
                            accumulated[key] = value

                    # Check for errors
                    if accumulated.get("error"):
                        yield _sse({"type": "error", "message": accumulated["error"]})
                        return

                    # Send progress event
                    progress: dict[str, Any] = {
                        "type": "progress",
                        "node": node_name,
                        "status": "done",
                    }
                    if "agent_logs" in update:
                        progress["agent_logs"] = update["agent_logs"]

                    yield _sse(progress)

                    # Announce next step
                    next_nodes = {
                        "fetch_pr": "parse_diff",
                        "parse_diff": "review_agents",
                        "review_agents": "summarize",
                    }
                    if node_name in next_nodes:
                        yield _sse({"type": "progress", "node": next_nodes[node_name], "status": "running"})

            # ── Send final result ────────────────────────────────────
            yield _sse({"type": "complete", "result": _serialise_state(accumulated)})

        except Exception as exc:
            logger.exception("Review pipeline failed")
            yield _sse({"type": "error", "message": str(exc)})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/", response_class=HTMLResponse)
async def index():
    """Serve the main frontend page."""
    return (STATIC_DIR / "index.html").read_text(encoding="utf-8")


# Mount static files AFTER explicit routes so "/" doesn't get shadowed.
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ── Entrypoint ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
