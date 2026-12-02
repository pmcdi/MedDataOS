"""Skills: the know-how for one capability, as a file.

Each skill is ``skills/<name>/SKILL.md``: a front matter block, then the
procedure in Markdown. The layout follows the Agent Skills format that Claude
Code and LangChain's Deep Agents read, so skills stay portable.

    ---
    name: image-measurement
    description: Measure on the images with code - volume, diameter, HU statistics.
    requires: fetch, exec
    uses: view_image
    ---
    # Image measurement
    ...

A skill says how to do one kind of work, and nothing about who does it. An agent
that lists a skill has its text in its prompt; the router loads it with
``load_skill``.

``requires`` is the skill's precondition. It is checked twice: at startup an
agent that lists the skill has to grant every name, and in each run the skill is
used only if every name is offered. An agent is told which of its skills it
cannot use and why, so the text never has to hedge about a tool that may be
missing. ``uses`` lists tools the skill is better with and can do without.
Neither grants anything: an agent's ``tools`` line is the grant. A leftover
``tools:`` line is ignored and warned about at startup.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from meddataos.core import registry
from meddataos.core.workspace import REPO
from meddataos.harness.frontmatter import (
    comma_list,
    front_matter,
    repeated,
    unknown_keys,
)
from meddataos.harness.grants import mcp_server, missing

SKILLS_DIR = REPO / "skills"

# The Agent Skills format's rules for a name and a description.
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 1024

KEYS = frozenset({"name", "description", "requires", "uses"})
# Other keys of that format. The harness has no use for them, and a skill written
# for another harness may carry them.
PORTABLE_KEYS = frozenset({"license", "compatibility", "metadata"})
# How other harnesses, and this one before agents had files, grant tools.
GRANT_KEYS = frozenset({"tools", "allowed-tools"})


@dataclass
class Skill:
    """One skill: what it is for, the tools its know-how needs, and its text.

    ``requires`` is what has to be offered before the skill can be followed.
    ``uses`` is optional: tools the know-how can call when they are offered.
    Neither list grants anything.
    """

    name: str
    description: str
    body: str
    requires: list[str] = field(default_factory=list)
    uses: list[str] = field(default_factory=list)

    def gaps(self, names: Iterable[str]) -> list[str]:
        """The required tools that are not among these names."""
        return missing(self.requires, names)


def parse_skill(text: str, fallback_name: str) -> Skill:
    """A SKILL.md file's front matter and body.

    ``requires`` and ``uses`` are comma-separated lists. A value may continue
    on indented lines, so a wrapped list is not cut at the first line.
    """
    fields, body = front_matter(text)
    return Skill(
        name=fields.get("name") or fallback_name,
        description=fields.get("description", ""),
        body=body,
        requires=comma_list(fields.get("requires", "")),
        uses=comma_list(fields.get("uses", "")),
    )


def load_skills(
    folder: Path = SKILLS_DIR,
    on_warning: Callable[[str], None] | None = None,
) -> dict[str, Skill]:
    """Every skill under ``folder``, by name.

    A ``tools:`` line grants nothing. When ``on_warning`` is given, it is told
    once per such file, so startup can log it. Raises ``SystemExit``, naming the
    file, when a skill could not work as written: a key nobody reads, a name that
    is not its folder's, no description or body, or a tool that does not exist.
    """
    skills: dict[str, Skill] = {}

    if not folder.is_dir():
        return skills

    for path in sorted(folder.glob("*/SKILL.md")):
        text = path.read_text()

        try:
            fields, _body = front_matter(text)
        except ValueError as exc:
            raise SystemExit(f"{path}: {exc}") from None

        for key in sorted(GRANT_KEYS & set(fields)):
            if on_warning is not None:
                on_warning(
                    f"skills/{path.parent.name}/SKILL.md has {key}:, which grants "
                    "nothing; grants belong in agents/<name>.md and the skill's "
                    "needs in requires:"
                )

        skill = parse_skill(text, path.parent.name)
        _check(path, skill, fields)
        skills[skill.name] = skill

    return skills


def catalog(skills: dict[str, Skill]) -> str:
    """The system prompt's list of skills, or an empty string when there are none.

    When to load one, as against launching an agent, is the router's delegation
    rule. This line only names the skills and that ``load_skill`` is for
    guidance the router's own tools can follow.
    """
    if not skills:
        return ""

    entries = "; ".join(
        f"{skill.name}: {skill.description}" for skill in skills.values()
    )
    return (
        f"Skills: {entries}. Call load_skill when you will follow it with "
        "your own tools."
    )


def _check(path: Path, skill: Skill, fields: dict[str, str]) -> None:
    """Stop when a skill could not work as written, naming the file."""
    strangers = unknown_keys(fields, KEYS | PORTABLE_KEYS | GRANT_KEYS)

    if strangers:
        raise SystemExit(f"{path}: unknown key {', '.join(strangers)}")

    # Two folders with one name would load as one skill, and which one is luck.
    if skill.name != path.parent.name:
        raise SystemExit(
            f"{path}: name is {skill.name!r}; the folder is {path.parent.name!r}"
        )

    if not NAME.fullmatch(skill.name) or len(skill.name) > MAX_NAME_CHARS:
        raise SystemExit(
            f"{path}: name must be lowercase words joined by hyphens, "
            f"at most {MAX_NAME_CHARS} characters"
        )

    if not skill.description:
        raise SystemExit(
            f"{path}: no description; it is how a model knows when to use the skill"
        )

    if len(skill.description) > MAX_DESCRIPTION_CHARS:
        raise SystemExit(
            f"{path}: description is over {MAX_DESCRIPTION_CHARS} characters"
        )

    if not skill.body:
        raise SystemExit(f"{path}: no body; it is the know-how itself")

    _check_tools(path, skill)


def _check_tools(path: Path, skill: Skill) -> None:
    """Every named tool exists, once.

    An MCP name is not checked: its server may be registered on another machine.
    """
    known = registry.registered()

    for label, names in (("requires", skill.requires), ("uses", skill.uses)):
        unknown = [
            name for name in names if mcp_server(name) is None and name not in known
        ]

        if unknown:
            raise SystemExit(f"{path}: {label} unknown tool {', '.join(unknown)}")

    twice = repeated([*skill.requires, *skill.uses])

    if twice:
        raise SystemExit(f"{path}: lists {', '.join(twice)} twice")
