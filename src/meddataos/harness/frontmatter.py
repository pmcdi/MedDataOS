"""The front matter shared by skills and agents.

Both are ``key: value`` lines between ``---`` fences, then a Markdown body. A
value may continue on indented lines, so a long ``requires`` or ``tools`` list
is not cut off at the first line. ``#`` lines are comments. Without a closing
fence the whole file is the body.

A key nobody reads is not ignored: a typo such as ``tool:`` would otherwise leave
an agent with no tools and say nothing (``unknown_keys``).
"""

from __future__ import annotations

from collections.abc import Iterable
from difflib import get_close_matches


def front_matter(text: str) -> tuple[dict[str, str], str]:
    """``key: value`` lines between ``---`` fences, and the body after them.

    Raises:
        ValueError: When a key appears twice. The second line would silently
            replace the first, such as half of a tool list.
    """
    if not text.startswith("---\n"):
        return {}, text.strip()

    header, separator, rest = text[4:].partition("\n---")

    if not separator:
        return {}, text.strip()

    fields: dict[str, str] = {}
    current: str | None = None

    for line in header.splitlines():
        stripped = line.strip()

        if not stripped or stripped.startswith("#"):
            continue

        if current and (line[:1].isspace() or ":" not in line):
            fields[current] = f"{fields[current]} {stripped}"
            continue

        key, colon, value = line.partition(":")

        if colon and key.strip() and " " not in key.strip():
            current = key.strip().lower()

            if current in fields:
                raise ValueError(f"{current} appears twice")

            fields[current] = value.strip()
            continue

        if current:
            fields[current] = f"{fields[current]} {stripped}"

    body = rest.lstrip("-").lstrip("\n").strip()
    return fields, body


def unknown_keys(found: Iterable[str], known: Iterable[str]) -> list[str]:
    """Each key nobody reads, with the key it was probably meant to be."""
    accepted = sorted(known)
    problems: list[str] = []

    for key in found:
        if key in accepted:
            continue

        close = get_close_matches(key, accepted, n=1)
        hint = f" (did you mean {close[0]}?)" if close else ""
        problems.append(f"{key}{hint}")

    return problems


def comma_list(value: str) -> list[str]:
    """A comma-separated value as its names, without blanks."""
    return [part.strip() for part in value.split(",") if part.strip()]


def repeated(names: Iterable[str]) -> list[str]:
    """Names that appear more than once, in the order they first repeat."""
    seen: set[str] = set()
    twice: list[str] = []

    for name in names:
        if name in seen and name not in twice:
            twice.append(name)

        seen.add(name)

    return twice
