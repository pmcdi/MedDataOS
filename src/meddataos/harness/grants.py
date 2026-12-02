"""Tool names as agents and skills write them, and which of those tools exist now.

A name is a plain tool (``fetch``), one MCP tool (``mcp__<server>__<tool>``), or
every tool of an MCP server (``mcp__<server>__*``). An agent's ``tools`` line and
a skill's ``requires`` and ``uses`` lines hold such names.

A grant says what an agent may call. ``Availability`` says what there is to call
right now: the sandbox may be off, a server may not have connected. The two are
kept apart, so a definition never has to change because a server went down.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# The server name matches a registration; what follows is one tool, or * for all.
MCP_NAME = re.compile(r"^mcp__([a-z0-9][a-z0-9_-]{0,31})__(.+)$")


def mcp_server(name: str) -> str | None:
    """The server an MCP name belongs to, or None for a plain tool name."""
    match = MCP_NAME.fullmatch(name)
    return match.group(1) if match else None


def expand_grants(grants: Iterable[str], mcp_tool_names: Iterable[str]) -> set[str]:
    """Plain names unchanged; ``mcp__<server>__*`` becomes that server's tools.

    A specific ``mcp__<server>__<tool>`` stays as written. Tools of any other
    server are left out. A pattern whose server has not connected expands to
    nothing: the grant is real, the tool is not available yet.
    """
    available = set(mcp_tool_names)
    expanded: set[str] = set()

    for grant in grants:
        match = MCP_NAME.fullmatch(grant)

        if match and match.group(2) == "*":
            prefix = f"mcp__{match.group(1)}__"
            expanded.update(name for name in available if name.startswith(prefix))
            continue

        expanded.add(grant)

    return expanded


def covers(grants: Iterable[str], required: str) -> bool:
    """Whether these grants allow one required name, patterns included.

    A required pattern asks for any one tool of its server, as ``satisfied``
    reads it, so an exact grant of one of that server's tools covers it.
    """
    allowed = set(grants)

    if required in allowed:
        return True

    server = mcp_server(required)

    if server is None:
        return False

    if f"mcp__{server}__*" in allowed:
        return True

    return required.endswith("__*") and any(
        mcp_server(grant) == server for grant in allowed
    )


def satisfied(required: str, names: Iterable[str]) -> bool:
    """Whether the named tools can serve one required name.

    A plain name or one MCP tool has to be among them. A pattern is served by
    any one tool of its server.
    """
    held = set(names)

    if required in held:
        return True

    match = MCP_NAME.fullmatch(required)

    if match is None or match.group(2) != "*":
        return False

    prefix = f"mcp__{match.group(1)}__"
    return any(name.startswith(prefix) for name in held)


def missing(required: Iterable[str], names: Iterable[str]) -> list[str]:
    """The required names that the named tools cannot serve."""
    held = set(names)
    return [name for name in required if not satisfied(name, held)]


@dataclass(frozen=True)
class Availability:
    """The tools there are to call right now, and why the others are missing."""

    offered: frozenset[str]
    # Why a plain tool is not offered, by its name.
    reasons: Mapping[str, str] = field(default_factory=dict)

    def has(self, name: str) -> bool:
        """Whether a tool is offered; for a pattern, whether its server has any."""
        return satisfied(name, self.offered)

    def reason(self, name: str) -> str:
        """Why a tool is not offered, in words a model can repeat to the user."""
        server = mcp_server(name)

        if server is not None:
            return f"{server} is not connected"

        return self.reasons.get(name, "it is not offered")
