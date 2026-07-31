"""GitHub API service — fetches PR metadata and diffs."""

from __future__ import annotations

import re
from typing import Any

import httpx


_PR_URL_RE = re.compile(
    r"https?://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)"
)


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """Extract (owner, repo, pr_number) from a GitHub PR URL.

    Raises ``ValueError`` for malformed URLs.
    """
    m = _PR_URL_RE.match(url.strip())
    if not m:
        raise ValueError(
            f"Invalid GitHub PR URL: {url!r}. "
            "Expected format: https://github.com/owner/repo/pull/123"
        )
    return m["owner"], m["repo"], int(m["number"])


async def fetch_pr_data(
    pr_url: str,
    token: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Fetch PR metadata and unified diff from the GitHub REST API.

    Parameters
    ----------
    pr_url:
        Full GitHub pull-request URL.
    token:
        Optional GitHub Personal Access Token for private repos or to
        avoid rate limits.

    Returns
    -------
    (metadata_dict, diff_text)
    """
    owner, repo, number = parse_pr_url(pr_url)
    base = f"https://api.github.com/repos/{owner}/{repo}/pulls/{number}"

    headers: dict[str, str] = {
        "Accept": "application/vnd.github.v3+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    async with httpx.AsyncClient(timeout=30.0) as client:
        # ── Metadata ────────────────────────────────────────────────
        meta_resp = await client.get(base, headers=headers)
        if meta_resp.status_code == 404:
            raise ValueError(
                "PR not found — check the URL and ensure the repo is public "
                "(or supply a GitHub token)."
            )
        if meta_resp.status_code == 403:
            raise ValueError(
                "GitHub API rate limit exceeded. "
                "Please provide a GitHub token or wait a few minutes."
            )
        meta_resp.raise_for_status()
        metadata = meta_resp.json()

        # ── Diff ────────────────────────────────────────────────────
        diff_headers = {**headers, "Accept": "application/vnd.github.v3.diff"}
        diff_resp = await client.get(base, headers=diff_headers)
        diff_resp.raise_for_status()
        diff_text = diff_resp.text

    # Trim metadata to what we actually need
    pr_meta: dict[str, Any] = {
        "title": metadata.get("title", ""),
        "body": (metadata.get("body") or "")[:2000],
        "author": metadata.get("user", {}).get("login", ""),
        "author_avatar": metadata.get("user", {}).get("avatar_url", ""),
        "state": metadata.get("state", ""),
        "base_branch": metadata.get("base", {}).get("ref", ""),
        "head_branch": metadata.get("head", {}).get("ref", ""),
        "additions": metadata.get("additions", 0),
        "deletions": metadata.get("deletions", 0),
        "changed_files": metadata.get("changed_files", 0),
        "html_url": metadata.get("html_url", pr_url),
        "created_at": metadata.get("created_at", ""),
    }
    return pr_meta, diff_text
