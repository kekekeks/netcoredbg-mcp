"""Output and build diagnostics tools."""

import logging
import re
from collections.abc import Iterable

from mcp.server.fastmcp import FastMCP

from ..response import build_error_response, build_response
from ..session import SessionManager
from ..session.state import OutputEntry

logger = logging.getLogger(__name__)


def register_output_tools(
    mcp: FastMCP,
    session: SessionManager,
) -> None:
    """Register output and build diagnostics tools on the MCP server."""
    from mcp.types import ToolAnnotations

    @mcp.tool(annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False))
    async def get_output(clear: bool = False, category: str | None = None) -> dict:
        """
        Get stdout/stderr from debugged program.

        User cannot see — read and summarize. Never say "check the console".
        Call periodically to catch logs/errors.

        Args:
            clear: Clear buffer after read (default False).
            category: "stdout", "stderr", "console" (default all).
        """
        try:
            entries: Iterable[OutputEntry] = session.state.output_buffer
            if category:
                entries = [e for e in entries if e.category == category]
            output = "".join(e.text for e in entries)
            if clear and not category:
                session.state.output_buffer.clear()
            return build_response(
                data={"output": output},
                state=session.state.state,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
    )
    async def search_output(
        pattern: str,
        context_lines: int = 2,
        category: str | None = None,
    ) -> dict:
        """
        Search program output (regex).

        Use instead of get_output for specific messages in large output.
        Returns matching lines with context.

        Args:
            pattern: Regex (case-insensitive).
            context_lines: Lines around match (default 2).
            category: "stdout", "stderr", "console" (default all).

        Returns:
            Matches with line numbers and context.
        """
        try:
            entries: Iterable[OutputEntry] = session.state.output_buffer
            if category:
                entries = [e for e in entries if e.category == category]
            output = "".join(e.text for e in entries)
            lines = output.splitlines()
            matches = []

            try:
                regex = re.compile(pattern, re.IGNORECASE)
            except re.error as e:
                return {"success": False, "error": f"Invalid regex: {e}"}

            for i, line in enumerate(lines):
                if regex.search(line):
                    start = max(0, i - context_lines)
                    end = min(len(lines), i + context_lines + 1)
                    context = lines[start:end]
                    matches.append(
                        {
                            "line_number": i + 1,
                            "match": line,
                            "context": context,
                        }
                    )

            return build_response(
                data={
                    "pattern": pattern,
                    "match_count": len(matches),
                    "matches": matches[:50],
                },
                state=session.state.state,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

    @mcp.tool(
        annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
    )
    async def get_output_tail(lines: int = 50, category: str | None = None) -> dict:
        """
        Last N lines of program output.

        User cannot see — summarize.

        Args:
            lines: Lines to return (default 50).
            category: "stdout", "stderr", "console" (default all).
        """
        try:
            entries: Iterable[OutputEntry] = session.state.output_buffer
            if category:
                entries = [e for e in entries if e.category == category]
            output = "".join(e.text for e in entries)
            all_lines = output.splitlines()
            tail = all_lines[-lines:]
            return build_response(
                data={
                    "total_lines": len(all_lines),
                    "returned_lines": len(tail),
                    "output": "\n".join(tail),
                },
                state=session.state.state,
            )
        except Exception as e:
            return build_error_response(str(e), state=session.state.state)

