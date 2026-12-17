"""Agents: who answers a task, on which files, with which tools and skills.

An agent is a file, ``agents/<name>.md``. How to do one kind of work is a skill
(``skills/<name>/SKILL.md``), what every agent must do is the subagent rules in
the server, and what is connected right now is added to each run. The file holds
the rest: the role, its scope, its grant and its budget.

    ---
    name: dicom
    description: Imaging analyst. Finds, reads and measures scans and structures
    not_for: what a report concluded (notes); lab values (tabular)
    reads: dicom
    skills: dicom-series, image-measurement
    tools: dicom_tree, dicom_groups, describe, fetch, exec, mcp__totalseg__*
    max_steps: 24
    ---
    # Imaging analyst
    ...

``description`` and ``not_for`` are how the router tells agents apart; an agent
is told its own ``not_for`` too. ``reads`` is the kinds of case file it may open
with ``describe`` and ``fetch``: those two tools read every kind, so a tool grant
alone cannot say it. Left out, it opens none. ``skills`` are in its prompt, in
order, when the tools they require are offered. ``tools`` is the only grant: a
plain name, an exact ``mcp__<server>__<tool>``, or ``mcp__<server>__*``.

A grant is a permission, not a dependency: a server that is not registered here
is warned about once and expands to nothing, the same as a registered server that
has not connected. A granted tool that is not available is simply not offered.

``configs/harness.toml`` may override the model or the step budget for one
deployment; it does not define the agent.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from meddataos.core import config, registry
from meddataos.core.datactrl.types import Modality
from meddataos.core.model import (
    MODEL_APIS,
    ModelClient,
    ModelSettings,
    client_from_settings,
    settings_from_env,
)
from meddataos.core.verifier.answer import AGENT_NAME
from meddataos.core.workspace import REPO
from meddataos.harness.frontmatter import (
    comma_list,
    front_matter,
    repeated,
    unknown_keys,
)
from meddataos.harness.grants import (
    Availability,
    covers,
    expand_grants,
    mcp_server,
    missing,
)
from meddataos.harness.skills import Skill

AGENTS_DIR = REPO / "agents"

DEFAULT_MAX_STEPS = 16
# What an agent may change about the model it talks to.
MODEL_KEYS = {
    "model_api": "api",
    "model": "model",
    "reasoning_effort": "reasoning_effort",
}

AGENT_KEYS = frozenset(
    {
        "name",
        "description",
        "not_for",
        "reads",
        "skills",
        "tools",
        "max_steps",
        *MODEL_KEYS,
    }
)
OVERRIDE_KEYS = frozenset({"enabled", "max_steps", *MODEL_KEYS})

# The server files the main model's own reads under this name, so an agent using
# it would have its reads counted as the main model's.
RESERVED_NAMES = frozenset({"router"})

MODALITIES = frozenset(modality.value for modality in Modality)
# Tools that open whatever resource id they are given.
READ_TOOLS = ("describe", "fetch")
# Tools that read one kind of file whatever they are asked.
TOOL_MODALITY = {
    "notes_search": "note",
    "ledger_query": "note",
    "notes_timeline": "note",
    "notes_conflicts": "note",
    "dicom_tree": "dicom",
    "dicom_groups": "dicom",
}
# Grants that could only mislead, and what to do instead.
REFUSED_GRANTS = {
    "spawn_subagent": "a subagent cannot spawn, so it would do nothing",
    "load_skill": "an agent's skills are already in its prompt; list them in skills:",
}


@dataclass(frozen=True)
class Agent:
    """One subagent: its role, its scope, the skills it carries, and its grant."""

    name: str
    description: str
    body: str
    skills: tuple[str, ...]
    tools: tuple[str, ...]
    not_for: str = ""
    # The kinds of case file it may open.
    reads: frozenset[str] = field(default_factory=frozenset)
    max_steps: int = DEFAULT_MAX_STEPS
    model_overrides: tuple[tuple[str, str], ...] = ()

    def client(self) -> ModelClient:
        """The model this agent talks to: the harness model with its overrides."""
        base = settings_from_env()
        overrides = dict(self.model_overrides)
        settings: ModelSettings = replace(
            base,
            api=overrides.get("api", base.api),
            model=overrides.get("model", base.model),
            reasoning_effort=overrides.get("reasoning_effort", base.reasoning_effort),
        )
        return client_from_settings(settings)

    def held(self, availability: Availability) -> set[str]:
        """The tools it is granted that there are to call right now."""
        return expand_grants(self.tools, availability.offered) & availability.offered

    def skills_now(
        self, skills: dict[str, Skill], availability: Availability
    ) -> tuple[list[Skill], list[tuple[str, str]]]:
        """The skills it can use right now, and the others with the reason why not."""
        held = self.held(availability)
        usable: list[Skill] = []
        unusable: list[tuple[str, str]] = []

        for name in self.skills:
            gaps = skills[name].gaps(held)

            if not gaps:
                usable.append(skills[name])
                continue

            reasons = dict.fromkeys(availability.reason(gap) for gap in gaps)
            unusable.append((name, " and ".join(reasons)))

        return usable, unusable

    def system_prompt(
        self, rules: str, skills: Iterable[Skill], run_notes: str = ""
    ) -> str:
        """The rules for every agent, who this one is, its skills, and this run."""
        parts = [rules, self.body]
        # The body and the run notes call a skill by name, so its text says which
        # one it is.
        parts.extend(f"Skill: {skill.name}\n\n{skill.body}" for skill in skills)

        if run_notes:
            parts.append(run_notes)

        return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def load_config(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """The ``[agent.<name>]`` tables, after refusing a leftover ``[subagent.*]``."""
    refuse_subagent_tables(path)
    return config.tables("agent", path)


def refuse_subagent_tables(path: Path | None = None) -> None:
    """Stop when ``[subagent.*]`` is still in the harness config.

    Those tables moved to ``[agent.<name>]`` and to files in ``agents/``.
    """
    tables = config.tables("subagent", path)

    if not tables:
        return

    where = path or config.config_path()
    listed = ", ".join(f"[subagent.{name}]" for name in sorted(tables))
    raise SystemExit(
        f"{where}: {listed} moved to [agent.<name>] and agents/. "
        "A subagent is an agent file now; the config only overrides it."
    )


def load_agents(
    agents_dir: Path,
    skills: dict[str, Skill],
    registered_mcp_servers: Iterable[str],
    config_tables: dict[str, dict[str, Any]] | None = None,
    config_path: Path | None = None,
    on_warning: Callable[[str], None] | None = None,
) -> dict[str, Agent]:
    """Agents from ``agents_dir``, with local overrides applied.

    ``registered_mcp_servers`` is the names in the MCP registration, not the
    servers that have connected: they connect later. A grant naming one that
    is not registered is kept, and reported through ``on_warning``: its tools
    are not offered.

    Raises ``SystemExit``, naming the file, when an agent could not work as
    written: a key nobody reads, a name its finding ids could not carry, no
    description or body, an unknown skill or plain tool, a tool it cannot use,
    reads that its tools contradict, or a skill's ``requires`` left uncovered. A
    ``[agent.<name>]`` table with no agent file, and a leftover ``[subagent.*]``
    table, stop startup the same way.
    """
    if config_tables is None:
        tables = load_config(config_path)
    else:
        # An explicit table is a test. Still refuse a leftover file when given one.
        if config_path is not None:
            refuse_subagent_tables(config_path)

        tables = config_tables

    files = _agent_files(agents_dir)
    without_file = sorted(set(tables) - set(files))

    if without_file:
        where = config_path or config.config_path()
        listed = ", ".join(f"[agent.{name}]" for name in without_file)
        files_needed = ", ".join(f"agents/{name}.md" for name in without_file)
        raise SystemExit(f"{where}: {listed} has no agent file; add {files_needed}")

    registered = set(registered_mcp_servers)
    agents: dict[str, Agent] = {}
    warnings: list[str] = []

    for name, path in files.items():
        agent, found = _load_one(path, skills, registered, tables.get(name, {}))
        warnings.extend(found)

        if agent is not None:
            agents[agent.name] = agent

    if on_warning is not None:
        for warning in warnings:
            on_warning(warning)

    return agents


def _agent_files(folder: Path) -> dict[str, Path]:
    """``agents/<name>.md`` in this folder, by the file's stem."""
    if not folder.is_dir():
        return {}

    return {path.stem: path for path in sorted(folder.glob("*.md"))}


def _load_one(
    path: Path,
    skills: dict[str, Skill],
    registered: set[str],
    table: dict[str, Any],
) -> tuple[Agent | None, list[str]]:
    """One agent file plus its config override, or None when disabled.

    The second value is the startup warnings: a grant whose MCP server is not
    registered here. The grant is kept.
    """
    try:
        fields, body = front_matter(path.read_text())
    except ValueError as exc:
        raise SystemExit(f"{path}: {exc}") from None

    _check_keys(path, fields, table)
    name = _name(path, fields)

    if not fields.get("description"):
        raise SystemExit(
            f"{path}: no description; it is how the router knows when to call it"
        )

    if not body:
        raise SystemExit(
            f"{path}: no body; say who the agent is, its order of work, and what "
            "a finished answer holds"
        )

    skill_names = _skill_names(path, fields, skills)
    tool_names, warnings = _tool_names(path, fields, registered)
    reads = _reads(path, fields, tool_names)
    _check_requirements(path, skill_names, tool_names, skills)

    # Disabled after the file is checked, so a typo still stops startup.
    if table.get("enabled", True) is False:
        return None, warnings

    return (
        Agent(
            name=name,
            description=fields["description"],
            body=body,
            skills=tuple(skill_names),
            tools=tuple(tool_names),
            not_for=fields.get("not_for", ""),
            reads=reads,
            max_steps=_max_steps(path, fields, table),
            model_overrides=_overrides(path, fields, table),
        ),
        warnings,
    )


def _check_keys(path: Path, fields: dict[str, str], table: dict[str, Any]) -> None:
    """Every key is one that is read, in the file and in its config table."""
    strangers = unknown_keys(fields, AGENT_KEYS)

    if strangers:
        raise SystemExit(f"{path}: unknown key {', '.join(strangers)}")

    strangers = unknown_keys(table, OVERRIDE_KEYS)

    if strangers:
        raise SystemExit(f"[agent.{path.stem}]: unknown key {', '.join(strangers)}")


def _name(path: Path, fields: dict[str, str]) -> str:
    """The agent's name: its file's, and one that its finding ids can carry."""
    name = fields.get("name") or path.stem

    if name != path.stem:
        raise SystemExit(f"{path}: name is {name!r}; the file is agents/{path.stem}.md")

    if not re.fullmatch(AGENT_NAME, name):
        raise SystemExit(
            f"{path}: name must be lowercase letters, digits and underscores, "
            "starting with a letter: findings are cited by it, such as dicom.1"
        )

    if name in RESERVED_NAMES:
        raise SystemExit(f"{path}: the name {name} is the main model's")

    return name


def _skill_names(
    path: Path, fields: dict[str, str], skills: dict[str, Skill]
) -> list[str]:
    names = comma_list(fields.get("skills", ""))
    unknown = [name for name in names if name not in skills]

    if unknown:
        raise SystemExit(f"{path}: names unknown skill {', '.join(unknown)}")

    twice = repeated(names)

    if twice:
        raise SystemExit(f"{path}: lists skill {', '.join(twice)} twice")

    return names


def _tool_names(
    path: Path, fields: dict[str, str], registered: set[str]
) -> tuple[list[str], list[str]]:
    """The grant, checked, and a warning per MCP server not registered here."""
    names = comma_list(fields.get("tools", ""))
    warnings: list[str] = []

    if not names:
        raise SystemExit(f"{path}: grants no tools, so it could do nothing")

    for name in names:
        warning = _check_grant(path, name, registered)

        if warning is not None and warning not in warnings:
            warnings.append(warning)

    twice = repeated(names)

    if twice:
        raise SystemExit(f"{path}: grants {', '.join(twice)} twice")

    return names, warnings


def _check_grant(path: Path, grant: str, registered: set[str]) -> str | None:
    """A plain tool must exist. An unregistered MCP server is a warning.

    The warning is returned, not raised: the grant stays, and expands to
    nothing until that server is registered and connected.
    """
    server = mcp_server(grant)

    if server is not None:
        if server in registered:
            return None

        where = f"{path.parent.name}/{path.name}"
        return (
            f"{where} grants {server}, which is not registered here; "
            "its tools are not offered"
        )

    if grant in REFUSED_GRANTS:
        raise SystemExit(f"{path}: grants {grant}, but {REFUSED_GRANTS[grant]}")

    if grant not in _grantable():
        raise SystemExit(f"{path}: grants unknown tool {grant!r}")

    return None


def _grantable() -> set[str]:
    """Case and harness tool names, from the registry, excluding MCP tools.

    A new harness tool is grantable without editing this module.
    """
    return {
        name
        for name in registry.registered()
        if registry.source_of(name) in ("datactrl", "harness")
    }


def _reads(
    path: Path, fields: dict[str, str], tool_names: Iterable[str]
) -> frozenset[str]:
    """The kinds of file it may open, which its tools must not contradict."""
    reads = frozenset(comma_list(fields.get("reads", "")))
    unknown = sorted(reads - MODALITIES)

    if unknown:
        raise SystemExit(
            f"{path}: reads unknown kind {', '.join(unknown)}; "
            f"kinds: {', '.join(sorted(MODALITIES))}"
        )

    for tool_name in tool_names:
        if tool_name in READ_TOOLS and not reads:
            raise SystemExit(
                f"{path}: grants {tool_name} but reads nothing; add reads: with any "
                f"of {', '.join(sorted(MODALITIES))}"
            )

        needed = TOOL_MODALITY.get(tool_name)

        if needed is not None and needed not in reads:
            raise SystemExit(
                f"{path}: grants {tool_name}, which reads {needed} files, "
                f"but reads does not list {needed}"
            )

    return reads


def _check_requirements(
    path: Path,
    skill_names: Iterable[str],
    tool_names: list[str],
    skills: dict[str, Skill],
) -> None:
    """The grant covers every carried skill, or that skill could never be used."""
    for skill_name in skill_names:
        uncovered = [
            required
            for required in skills[skill_name].requires
            if not covers(tool_names, required)
        ]

        if uncovered:
            raise SystemExit(
                f"{path}: grants do not cover what skill {skill_name} requires: "
                f"{', '.join(uncovered)}"
            )


def _max_steps(path: Path, fields: dict[str, str], table: dict[str, Any]) -> int:
    """The file's budget, then the config's, which wins.

    Zero is an error in either place. A missing key keeps the default.
    """
    steps = DEFAULT_MAX_STEPS

    if fields.get("max_steps"):
        steps = _integer(path, fields["max_steps"], "max_steps")

    if "max_steps" in table:
        steps = _integer(path, str(table["max_steps"]), "max_steps")

    return steps


def _integer(path: Path, raw: str, key: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise SystemExit(f"{path}: {key} must be an integer") from None

    if value < 1:
        raise SystemExit(f"{path}: {key} must be at least 1")

    return value


def _overrides(
    path: Path, fields: dict[str, str], table: dict[str, Any]
) -> tuple[tuple[str, str], ...]:
    """Model settings from the file, with the config table winning on each key."""
    chosen: dict[str, str] = {}

    for key, setting in MODEL_KEYS.items():
        if fields.get(key):
            chosen[setting] = str(fields[key])

        if table.get(key):
            chosen[setting] = str(table[key])

    # Otherwise only found when the agent is first spawned.
    if chosen.get("api", MODEL_APIS[0]) not in MODEL_APIS:
        raise SystemExit(f"{path}: model_api must be {' or '.join(MODEL_APIS)}")

    return tuple(chosen.items())


# ---------------------------------------------------------------------------
# What the router and the other agents are told
# ---------------------------------------------------------------------------


def granted(tools: Iterable[dict], names: Iterable[str]) -> list[dict]:
    """The tool definitions with these names."""
    allowed = set(names)
    return [tool for tool in tools if tool["function"]["name"] in allowed]


def spawn_tool(
    agents: dict[str, Agent],
    skills: dict[str, Skill],
    availability: Availability,
) -> dict:
    """The ``spawn_subagent`` tool: one agent name, one task.

    Each agent's line is its role, what it is not for, and the skills it can and
    cannot use right now, with why not. The role is written once and says what the
    agent does when everything is connected, so the line has to say what is not.
    """
    roster = "\n".join(
        f"- {_roster_line(agent, skills, availability)}" for agent in agents.values()
    )
    return {
        "type": "function",
        "function": {
            "name": "spawn_subagent",
            "description": (
                "Run an agent in its own context, with the tools and skills that "
                "agent has. It reads the files and returns findings to cite.\n"
                f"{roster}"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "agent": {"type": "string", "enum": list(agents)},
                    "task": {
                        "type": "string",
                        "description": (
                            "One question that stands alone: name the finding, test, "
                            "structure and dates in full, and say what to return. "
                            "The agent sees nothing of this chat. Say what to "
                            "find, not how: its skills choose the method."
                        ),
                    },
                    "context": {
                        "type": "string",
                        "description": (
                            "What other agents found that this one needs, if any."
                        ),
                    },
                    "resource_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Case resource ids it should use.",
                    },
                },
                "required": ["agent", "task"],
            },
        },
    }


def _roster_line(
    agent: Agent, skills: dict[str, Skill], availability: Availability
) -> str:
    """``name: role. Not for ... Skills now: ... Not now: ...``."""
    parts = [f"{agent.name}: {_sentence(agent.description)}"]

    if agent.not_for:
        parts.append(f"Not for {_sentence(agent.not_for)}")

    usable, unusable = agent.skills_now(skills, availability)

    if usable:
        parts.append(f"Skills now: {', '.join(skill.name for skill in usable)}.")

    if unusable:
        listed = "; ".join(f"{name} ({reason})" for name, reason in unusable)
        parts.append(f"Not now: {listed}.")

    return " ".join(parts)


def colleagues(agents: dict[str, Agent], name: str) -> str:
    """The other agents, for one that has to say who holds what it lacks."""
    return " ".join(
        f"{agent.name}: {_sentence(agent.description)}"
        for agent in agents.values()
        if agent.name != name
    )


def _sentence(text: str) -> str:
    return f"{text.rstrip('. ')}."


# ---------------------------------------------------------------------------
# What load_skill tells the router it lacks
# ---------------------------------------------------------------------------


def load_skill_note(
    skill: Skill,
    held: Iterable[str],
    agents: dict[str, Agent],
    availability: Availability,
) -> str | None:
    """When the caller lacks tools a skill needs or uses, who can use them now.

    None when the caller already has every name in ``requires`` and ``uses``.
    An agent is named only for tools it can use now: a grant is not enough, so
    ``exec`` is omitted while the sandbox is off and an MCP server is omitted
    until it has connected. When no agent can use a missing tool, the note
    says why.
    """
    caller = set(held)
    carriers = [agent for agent in agents.values() if skill.name in agent.skills]
    optional = [name for name in skill.uses if name not in skill.requires]
    sentences = _gap_sentences("needs", skill.gaps(caller), carriers, availability)
    sentences += _gap_sentences(
        "uses", missing(optional, caller), carriers, availability
    )

    if not sentences:
        return None

    return " ".join(sentences)


def _gap_sentences(
    label: str,
    names: list[str],
    carriers: list[Agent],
    availability: Availability,
) -> list[str]:
    """One sentence per outcome for the tools in ``names`` the caller lacks."""
    if not names:
        return []

    usable: list[str] = []
    blocked: dict[str, list[str]] = {}

    for name in names:
        if any(_agent_can_use(agent, name, availability) for agent in carriers):
            usable.append(name)
            continue

        blocked.setdefault(_unusable_reason(name, carriers, availability), []).append(
            name
        )

    sentences: list[str] = []

    if usable:
        sentences.append(_usable_sentence(label, usable, carriers, availability))

    disconnected = [
        (reason, group)
        for reason, group in blocked.items()
        if reason.endswith(" is not connected")
    ]
    other = [
        (reason, group)
        for reason, group in blocked.items()
        if not reason.endswith(" is not connected")
    ]

    if disconnected:
        group = [name for _reason, names in disconnected for name in names]
        why = _and([reason for reason, _names in disconnected])
        sentences.append(_cannot(label, group, why))

    sentences.extend(
        _cannot(label, group, _because(reason, group)) for reason, group in other
    )
    return sentences


def _cannot(label: str, names: list[str], why: str) -> str:
    return (
        f"This skill {label} {_and(names)}, which you do not have; "
        f"no agent can use {_it(names)} because {why}."
    )


def _usable_sentence(
    label: str,
    names: list[str],
    carriers: list[Agent],
    availability: Availability,
) -> str:
    """Name the agent that can use these tools now."""
    full = [
        agent.name
        for agent in carriers
        if all(_agent_can_use(agent, name, availability) for name in names)
    ]
    opening = f"This skill {label} {_and(names)}, which you do not have; "

    if full:
        who = full[0] if len(full) == 1 else " or ".join(full)
        return opening + f"spawn_subagent with agent {who} can use {_it(names)}."

    parts: list[str] = []

    for agent in carriers:
        theirs = [name for name in names if _agent_can_use(agent, name, availability)]

        if theirs:
            parts.append(
                f"spawn_subagent with agent {agent.name} can use {_and(theirs)}"
            )

    return opening + ", and ".join(parts) + "."


def _because(reason: str, names: list[str]) -> str:
    """A reason whose pronoun matches the number of tools it covers."""
    if reason == "no agent grants it" and len(names) > 1:
        return "no agent grants them"

    if reason == "it is not offered" and len(names) > 1:
        return "they are not offered"

    return reason


def _agent_can_use(agent: Agent, name: str, availability: Availability) -> bool:
    """Whether this agent is granted the tool and it is offered right now."""
    return covers(agent.tools, name) and availability.has(name)


def _unusable_reason(
    name: str, carriers: list[Agent], availability: Availability
) -> str:
    """Why no agent can use this tool: not granted, or not there to be used."""
    if not any(covers(agent.tools, name) for agent in carriers):
        return "no agent grants it"

    return availability.reason(name)


def _it(names: list[str]) -> str:
    return "it" if len(names) == 1 else "them"


def _and(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]

    if len(items) == 2:
        return f"{items[0]} and {items[1]}"

    return ", ".join(items[:-1]) + f", and {items[-1]}"
