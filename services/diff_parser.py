"""Unified-diff parser.

Converts a raw unified diff string into a structured list of file objects,
each containing hunks with per-line metadata.
"""

from __future__ import annotations

import re
from typing import Any


_DIFF_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")


def parse_diff(diff_text: str) -> list[dict[str, Any]]:
    """Parse a unified diff into structured file / hunk objects.

    Returns a list of dicts, each with::

        {
            "filename": "src/app.py",
            "old_filename": "src/app.py",
            "status": "modified" | "added" | "deleted" | "renamed",
            "additions": 12,
            "deletions": 4,
            "hunks": [
                {
                    "old_start": 10,
                    "old_count": 7,
                    "new_start": 10,
                    "new_count": 9,
                    "header": "def some_function():",
                    "lines": [
                        {
                            "type": "context" | "addition" | "deletion",
                            "content": "    x = 1",
                            "old_line": 10 | None,
                            "new_line": 10 | None,
                        },
                        ...
                    ]
                }
            ]
        }
    """
    files: list[dict[str, Any]] = []
    current_file: dict[str, Any] | None = None
    current_hunk: dict[str, Any] | None = None
    old_line = 0
    new_line = 0

    for raw_line in diff_text.splitlines():
        # ── New file header ─────────────────────────────────────────
        m = _DIFF_HEADER_RE.match(raw_line)
        if m:
            current_file = {
                "filename": m.group(2),
                "old_filename": m.group(1),
                "status": "modified",
                "additions": 0,
                "deletions": 0,
                "hunks": [],
            }
            files.append(current_file)
            current_hunk = None
            continue

        if current_file is None:
            continue

        # Detect new / deleted files
        if raw_line.startswith("new file mode"):
            current_file["status"] = "added"
            continue
        if raw_line.startswith("deleted file mode"):
            current_file["status"] = "deleted"
            continue
        if raw_line.startswith("similarity index") or raw_line.startswith("rename"):
            current_file["status"] = "renamed"
            continue

        # Skip index / --- / +++ meta-lines
        if raw_line.startswith("index ") or raw_line.startswith("---") or raw_line.startswith("+++"):
            continue

        # Binary file marker
        if raw_line.startswith("Binary files"):
            current_file["status"] = "binary"
            continue

        # ── Hunk header ─────────────────────────────────────────────
        hm = _HUNK_RE.match(raw_line)
        if hm:
            old_line = int(hm.group(1))
            new_line = int(hm.group(3))
            current_hunk = {
                "old_start": old_line,
                "old_count": int(hm.group(2) or 1),
                "new_start": new_line,
                "new_count": int(hm.group(4) or 1),
                "header": hm.group(5).strip(),
                "lines": [],
            }
            current_file["hunks"].append(current_hunk)
            continue

        if current_hunk is None:
            continue

        # ── Diff lines ──────────────────────────────────────────────
        if raw_line.startswith("+"):
            current_hunk["lines"].append(
                {"type": "addition", "content": raw_line[1:], "old_line": None, "new_line": new_line}
            )
            current_file["additions"] += 1
            new_line += 1
        elif raw_line.startswith("-"):
            current_hunk["lines"].append(
                {"type": "deletion", "content": raw_line[1:], "old_line": old_line, "new_line": None}
            )
            current_file["deletions"] += 1
            old_line += 1
        elif raw_line.startswith("\\"):
            # "\ No newline at end of file" — skip
            continue
        else:
            # Context line (starts with space or is empty)
            content = raw_line[1:] if raw_line.startswith(" ") else raw_line
            current_hunk["lines"].append(
                {"type": "context", "content": content, "old_line": old_line, "new_line": new_line}
            )
            old_line += 1
            new_line += 1

    return files
