"""MCP tool annotations: title, readOnlyHint, destructiveHint, idempotentHint, openWorldHint.

Surfaced in ``tools/list`` so clients such as Claude Code can apply their own
permission policies. Annotations are hints, not a security boundary — the
policy middleware and ``--read-only`` are the enforcement layer.

Anthropic's directory review (docs/directory-compliance.md) asks every tool for a
``title`` and for ``readOnlyHint: true`` on read-only tools or
``destructiveHint: true`` on tools that modify or delete data. Every write tool
here changes instance data or the user's preferences, so every write tool is
marked destructive, creates included: Claude can then ask before each write.
FastMCP copies the annotation ``title`` to the tool's top-level ``title``.

Each helper returns a fresh dict: ``@mcp.tool(annotations=annotations.read("List records"))``.
"""

from typing import Any, Dict

_READ: Dict[str, Any] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

# Creates a record: a second call creates a second record.
_CREATE: Dict[str, Any] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}

# Overwrites fields or removes a record: repeating the call changes nothing more.
_UPDATE: Dict[str, Any] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": True,
    "openWorldHint": False,
}

# Changes the user's preferences (the current update set), not table data.
_SET_PREF: Dict[str, Any] = dict(_UPDATE)


def _titled(hints: Dict[str, Any], title: str) -> Dict[str, Any]:
    if not title or title != title.strip():
        raise ValueError(f"tool title must be non-empty and trimmed: {title!r}")
    return {"title": title, **hints}


def read(title: str) -> Dict[str, Any]:
    """A tool that only reads."""
    return _titled(_READ, title)


def create(title: str) -> Dict[str, Any]:
    """A tool that creates a record."""
    return _titled(_CREATE, title)


def update(title: str) -> Dict[str, Any]:
    """A tool that changes fields of an existing record."""
    return _titled(_UPDATE, title)


def delete(title: str) -> Dict[str, Any]:
    """A tool that deletes a record."""
    return _titled(_UPDATE, title)


def set_pref(title: str) -> Dict[str, Any]:
    """A tool that changes the user's preferences on the instance."""
    return _titled(_SET_PREF, title)
