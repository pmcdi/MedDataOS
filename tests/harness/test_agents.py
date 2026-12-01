"""Agents: files, startup checks, what a run can use, and what the router is told."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from meddataos.core.model import ResponsesClient
from meddataos.core.registry import Evidence, register
from meddataos.harness.agents import (
    AGENTS_DIR,
    Agent,
    colleagues,
    granted,
    load_agents,
    spawn_tool,
)
from meddataos.harness.grants import Availability, expand_grants
from meddataos.harness.mcp import McpHub
from meddataos.harness.mcp_config import ServerConfig
from meddataos.harness.skills import Skill, load_skills
from meddataos.harness.tools import HarnessTools
from test_skills_and_tools import StubReferences

SKILLS = {
    "dicom": Skill("dicom", "Scans", "Read the series.", ["dicom_tree", "fetch"]),
    "notes": Skill("notes", "Notes", "Quote the notes.", ["notes_search", "fetch"]),
}

NOTES_FILE = """---
name: notes
description: Notes
reads: note
skills: notes
tools: notes_search, fetch
---
You read the notes.
"""


def write_agent(folder: Path, name: str, text: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.md").write_text(text)


def dicom_file(
    tools: str = "dicom_tree, fetch", extra: str = "", body: str = "You read scans."
) -> str:
    return f"""---
name: dicom
description: Scans
reads: dicom
skills: dicom
tools: {tools}
{extra}---
{body}
"""


def load_one(folder: Path, text: str, name: str = "dicom", **arguments) -> Agent:
    write_agent(folder, name, text)
    agents = load_agents(
        folder,
        arguments.get("skills", SKILLS),
        arguments.get("servers", []),
        arguments.get("tables", {}),
    )
    return agents[name]


def refused(folder: Path, text: str, name: str = "dicom", **arguments) -> str:
    """Why this file stops startup."""
    with pytest.raises(SystemExit) as caught:
        load_one(folder, text, name, **arguments)

    return str(caught.value)


def offered(*names: str, **reasons: str) -> Availability:
    return Availability(frozenset(names), reasons)


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def test_an_agent_file_is_its_role_its_scope_and_its_grant(tmp_path):
    folder = tmp_path / "agents"
    write_agent(
        folder, "dicom", dicom_file(extra="max_steps: 24\nnot_for: reports (notes)\n")
    )
    write_agent(folder, "notes", NOTES_FILE)
    agents = load_agents(folder, SKILLS, [], {})

    assert list(agents) == ["dicom", "notes"]
    assert agents["dicom"].tools == ("dicom_tree", "fetch")
    assert agents["dicom"].reads == {"dicom"}
    assert agents["dicom"].not_for == "reports (notes)"
    assert agents["dicom"].max_steps == 24
    assert agents["notes"].max_steps == 16


def test_the_prompt_is_the_rules_the_role_the_skills_and_the_run(tmp_path):
    agent = load_one(
        tmp_path / "agents",
        """---
name: both
description: Both
reads: dicom, note
skills: notes, dicom
tools: dicom_tree, fetch, notes_search
---
Look here first.
""",
        "both",
    )
    skills = [SKILLS[name] for name in agent.skills]

    assert agent.system_prompt("RULES", skills, "THIS RUN") == (
        "RULES\n\n"
        "Look here first.\n\n"
        "Skill: notes\n\nQuote the notes.\n\n"
        "Skill: dicom\n\nRead the series.\n\n"
        "THIS RUN"
    )
    assert agent.system_prompt("RULES", []) == "RULES\n\nLook here first."


def test_a_wrapped_tools_line_is_one_grant(tmp_path):
    agent = load_one(
        tmp_path / "agents",
        dicom_file("dicom_tree, fetch,\n  mcp__totalseg__*"),
        servers=["totalseg"],
    )

    assert agent.tools == ("dicom_tree", "fetch", "mcp__totalseg__*")


def test_a_config_table_overrides_the_file_and_can_disable_one(tmp_path, monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "")
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("OPENAI_MODEL", "base-model")
    monkeypatch.setenv("HARNESS_MODEL_API", "chat")
    folder = tmp_path / "agents"
    write_agent(folder, "dicom", dicom_file(extra="max_steps: 8\nmodel: file-model\n"))
    write_agent(folder, "notes", NOTES_FILE)
    agents = load_agents(
        folder,
        SKILLS,
        [],
        {
            "dicom": {"model_api": "responses", "model": "big-model", "max_steps": 24},
            "notes": {"enabled": False},
        },
    )

    dicom = agents["dicom"].client()

    assert list(agents) == ["dicom"]
    assert isinstance(dicom, ResponsesClient) and dicom.settings.model == "big-model"
    assert agents["dicom"].max_steps == 24


# ---------------------------------------------------------------------------
# What stops startup
# ---------------------------------------------------------------------------


def test_an_unknown_skill_stops_startup(tmp_path):
    text = dicom_file().replace("skills: dicom", "skills: pathology")

    assert "dicom.md: names unknown skill pathology" in refused(tmp_path, text)


def test_an_unknown_tool_stops_startup(tmp_path):
    problem = refused(tmp_path, dicom_file("dicom_tree, fetch, nope"))

    assert "dicom.md: grants unknown tool 'nope'" in problem


def test_a_key_nobody_reads_stops_startup(tmp_path):
    typo = dicom_file().replace("tools:", "tool:")
    in_config = refused(tmp_path, dicom_file(), tables={"dicom": {"max_step": 4}})

    assert "dicom.md: unknown key tool (did you mean tools?)" in refused(tmp_path, typo)
    assert "[agent.dicom]: unknown key max_step (did you mean max_steps?)" in in_config


def test_a_key_given_twice_stops_startup(tmp_path):
    # The second line would replace the first, and half the grant would be gone.
    twice = dicom_file(extra="tools: exec\n")

    assert "dicom.md: tools appears twice" in refused(tmp_path, twice)


@pytest.mark.parametrize("name", ["neck-levels", "Dicom", "2d"])
def test_a_name_its_finding_ids_cannot_carry_stops_startup(tmp_path, name):
    text = dicom_file().replace("name: dicom", f"name: {name}")

    assert "findings are cited by it, such as dicom.1" in refused(tmp_path, text, name)


def test_the_main_models_name_is_refused(tmp_path):
    # Reads by "router" are the main model's own: they would count as files it opened.
    text = dicom_file().replace("name: dicom", "name: router")

    assert "the name router is the main model's" in refused(tmp_path, text, "router")


def test_the_name_is_the_files(tmp_path):
    text = dicom_file().replace("name: dicom", "name: imaging")

    assert "name is 'imaging'; the file is agents/dicom.md" in refused(tmp_path, text)


def test_an_agent_has_a_description_a_body_and_a_grant(tmp_path):
    no_description = dicom_file().replace("description: Scans\n", "")
    no_grant = dicom_file().replace("tools: dicom_tree, fetch\n", "")

    assert "dicom.md: no description" in refused(tmp_path, no_description)
    assert "dicom.md: no body" in refused(tmp_path, dicom_file(body=""))
    assert "dicom.md: grants no tools" in refused(tmp_path, no_grant)


def test_a_grant_that_could_only_mislead_is_refused(tmp_path):
    spawns = refused(tmp_path, dicom_file("dicom_tree, fetch, spawn_subagent"))
    loads = refused(tmp_path, dicom_file("dicom_tree, fetch, load_skill"))

    assert "a subagent cannot spawn, so it would do nothing" in spawns
    assert "an agent's skills are already in its prompt" in loads


def test_a_skill_or_a_tool_listed_twice_stops_startup(tmp_path):
    skill = dicom_file().replace("skills: dicom", "skills: dicom, dicom")

    assert "lists skill dicom twice" in refused(tmp_path, skill)
    assert "grants fetch twice" in refused(
        tmp_path, dicom_file("dicom_tree, fetch, fetch")
    )


def test_reads_and_tools_cannot_contradict_each_other(tmp_path):
    nothing = dicom_file().replace("reads: dicom\n", "")
    unknown = dicom_file().replace("reads: dicom", "reads: pathology")
    notes = dicom_file("dicom_tree, fetch, notes_search")

    assert "grants fetch but reads nothing" in refused(
        tmp_path, nothing.replace("dicom_tree, fetch", "fetch")
    )
    assert "reads unknown kind pathology; kinds: dicom, note, structured" in refused(
        tmp_path, unknown
    )
    assert (
        "grants notes_search, which reads note files, but reads does not list note"
        in refused(tmp_path, notes)
    )


def test_an_agent_that_opens_no_case_file_needs_no_reads(tmp_path):
    agent = load_one(
        tmp_path / "agents",
        """---
name: background
description: Background
tools: reference_search, reference_read
---
You look things up.
""",
        "background",
    )

    assert agent.reads == frozenset()


def test_a_bad_model_api_is_found_at_startup(tmp_path):
    in_file = refused(tmp_path, dicom_file(extra="model_api: respones\n"))
    in_config = refused(tmp_path, dicom_file(), tables={"dicom": {"model_api": "soap"}})

    assert "model_api must be chat or responses" in in_file
    assert "model_api must be chat or responses" in in_config


def test_max_steps_zero_is_rejected_in_the_file_and_the_config(tmp_path):
    in_file = refused(tmp_path, dicom_file(extra="max_steps: 0\n"))
    in_config = refused(tmp_path, dicom_file(), tables={"dicom": {"max_steps": 0}})

    assert "dicom.md: max_steps must be at least 1" in in_file
    assert "dicom.md: max_steps must be at least 1" in in_config


def test_a_grant_must_cover_what_the_skill_requires(tmp_path):
    problem = refused(tmp_path, dicom_file("dicom_tree"))

    assert "do not cover what skill dicom requires: fetch" in problem


def test_a_pattern_covers_a_skill_requirement(tmp_path):
    skills = {
        "dicom": Skill(
            "dicom", "Scans", "Read the series.", ["fetch", "mcp__seg__segment"]
        )
    }
    agent = load_one(
        tmp_path / "agents",
        dicom_file("fetch, mcp__seg__*"),
        skills=skills,
        servers=["seg"],
    )

    assert "mcp__seg__*" in agent.tools


def test_one_tool_of_a_server_covers_a_skill_that_requires_any_of_its_tools(
    tmp_path,
):
    skills = {
        "dicom": Skill("dicom", "Scans", "Read the series.", ["fetch", "mcp__seg__*"])
    }
    agent = load_one(
        tmp_path / "agents",
        dicom_file("fetch, mcp__seg__segment"),
        skills=skills,
        servers=["seg"],
    )

    assert "mcp__seg__segment" in agent.tools


def test_a_tool_of_another_server_does_not_cover_a_required_pattern(tmp_path):
    skills = {
        "dicom": Skill("dicom", "Scans", "Read the series.", ["fetch", "mcp__seg__*"])
    }
    problem = refused(
        tmp_path,
        dicom_file("fetch, mcp__other__segment"),
        skills=skills,
        servers=["seg", "other"],
    )

    assert "do not cover what skill dicom requires: mcp__seg__*" in problem


def test_a_newly_registered_tool_is_grantable(tmp_path):
    register("fresh_probe", Evidence.NAVIGATION, "harness")

    try:
        agent = load_one(
            tmp_path / "agents", dicom_file("dicom_tree, fetch, fresh_probe")
        )
    finally:
        from meddataos.core import registry

        registry._REGISTRY.pop("fresh_probe", None)

    assert "fresh_probe" in agent.tools


def test_a_config_table_with_no_agent_file_stops_startup(tmp_path):
    config = tmp_path / "harness.toml"
    config.write_text("[agent.pathology]\nmax_steps = 4\n")
    (tmp_path / "agents").mkdir()

    with pytest.raises(
        SystemExit, match=r"\[agent.pathology\] has no agent file"
    ) as caught:
        load_agents(tmp_path / "agents", SKILLS, [], config_path=config)

    assert "agents/pathology.md" in str(caught.value)


def test_a_leftover_subagent_table_points_at_agents(tmp_path):
    config = tmp_path / "harness.toml"
    config.write_text("[subagent.dicom]\nmax_steps = 4\n")

    with pytest.raises(
        SystemExit, match=r"\[subagent.dicom\] moved to \[agent"
    ) as caught:
        load_agents(tmp_path / "agents", SKILLS, [], config_path=config)

    assert "agents/" in str(caught.value)


# ---------------------------------------------------------------------------
# Grants, and what there is to call
# ---------------------------------------------------------------------------


def test_a_wildcard_expands_to_that_server_and_nothing_else():
    expanded = expand_grants(
        ["fetch", "mcp__seg__*"],
        ["mcp__seg__segment", "mcp__seg__measure", "mcp__other__segment"],
    )

    assert expanded == {"fetch", "mcp__seg__segment", "mcp__seg__measure"}


def test_an_agent_holds_only_what_it_is_granted_and_what_is_offered():
    definitions = [
        {"type": "function", "function": {"name": name}}
        for name in ("fetch", "mcp__seg__segment", "mcp__other__segment")
    ]
    available = offered("fetch", "mcp__seg__segment", "mcp__other__segment")
    with_server = Agent("a", "A", "", (), ("fetch", "exec", "mcp__seg__*"))
    without = Agent("b", "B", "", (), ("fetch",))

    def names(agent: Agent) -> list[str]:
        held = granted(definitions, agent.held(available))
        return [tool["function"]["name"] for tool in held]

    assert names(with_server) == ["fetch", "mcp__seg__segment"]
    assert names(without) == ["fetch"]


def test_router_tools_include_a_server_only_when_it_is_marked(monkeypatch, tmp_path):
    from meddataos.server import dispatch
    from meddataos.server.state import state

    hub = McpHub([], trust_store=tmp_path / "trust.json")
    hub._register(
        ServerConfig(name="alpha"),
        [SimpleNamespace(name="segment", description="Segment.", input_schema={})],
    )
    hub._register(
        ServerConfig(name="beta", router=True),
        [SimpleNamespace(name="segment", description="Segment.", input_schema={})],
    )
    tools = HarnessTools(
        skills_dir=tmp_path / "skills", references=StubReferences(), mcp=hub
    )
    monkeypatch.setattr(dispatch, "harness_tools", lambda: tools)
    monkeypatch.setattr(dispatch, "offered_agents", lambda: {})
    monkeypatch.setattr(state, "harness", True)
    names = {tool["function"]["name"] for tool in dispatch.router_tools()}

    assert "mcp__beta__segment" in names
    assert "mcp__alpha__segment" not in names


def test_an_unregistered_mcp_server_warns_and_offers_nothing(tmp_path):
    folder = tmp_path / "agents"
    write_agent(folder, "dicom", dicom_file("dicom_tree, fetch, mcp__mira-neck__*"))
    warnings: list[str] = []
    agents = load_agents(folder, SKILLS, ["totalseg"], {}, on_warning=warnings.append)

    assert "mcp__mira-neck__*" in agents["dicom"].tools
    assert agents["dicom"].held(offered("dicom_tree", "fetch")) == {
        "dicom_tree",
        "fetch",
    }
    assert warnings == [
        "agents/dicom.md grants mira-neck, which is not registered here; "
        "its tools are not offered"
    ]


def test_an_unregistered_grant_is_logged_once(monkeypatch, tmp_path):
    from meddataos.server import dispatch

    config = tmp_path / "harness.toml"
    config.write_text("")
    monkeypatch.setenv("HARNESS_CONFIG", str(config))
    skills = load_skills()
    harness = SimpleNamespace(skills=skills, mcp=SimpleNamespace(servers={}), agents={})
    notes: list[str] = []
    previous = dispatch._agents
    monkeypatch.setattr(dispatch, "harness_tools", lambda: harness)
    monkeypatch.setattr(dispatch, "log", lambda who, message: notes.append(message))
    dispatch._agents = None

    try:
        first = dispatch.loaded_agents()
        again = dispatch.loaded_agents()
    finally:
        dispatch._agents = previous

    assert first is again
    assert (
        "agents/dicom.md grants mira-neck, which is not registered here; "
        "its tools are not offered"
    ) in notes
    assert (
        "agents/dicom.md grants totalseg, which is not registered here; "
        "its tools are not offered"
    ) in notes
    assert len(notes) == 2


# ---------------------------------------------------------------------------
# Skills a run can use
# ---------------------------------------------------------------------------

MEASURING = {
    "series": Skill("series", "Series", "Read.", ["fetch"]),
    "measure": Skill("measure", "Measure", "Compute.", ["fetch", "exec"]),
    "segment": Skill("segment", "Segment", "Segment.", ["mcp__seg__*"]),
}
IMAGING = Agent(
    "dicom",
    "Reads scans",
    "Role.",
    ("series", "measure", "segment"),
    ("fetch", "exec", "mcp__seg__*"),
    not_for="reports (notes)",
)


def test_a_skill_is_used_only_when_every_tool_it_requires_is_offered():
    usable, unusable = IMAGING.skills_now(
        MEASURING, offered("fetch", exec="the sandbox is off")
    )
    all_usable, none_missing = IMAGING.skills_now(
        MEASURING, offered("fetch", "exec", "mcp__seg__run")
    )

    assert [skill.name for skill in usable] == ["series"]
    assert unusable == [
        ("measure", "the sandbox is off"),
        ("segment", "seg is not connected"),
    ]
    assert [skill.name for skill in all_usable] == ["series", "measure", "segment"]
    assert none_missing == []


def test_the_spawn_tool_names_each_agent_and_the_skills_it_has_now():
    agents = {"dicom": IMAGING, "notes": Agent("notes", "Reads notes", "", (), ())}
    tool = spawn_tool(
        agents,
        MEASURING,
        offered("fetch", "mcp__seg__run", exec="the sandbox is off"),
    )["function"]
    connected = spawn_tool(
        agents, MEASURING, offered("fetch", "exec", "mcp__seg__run")
    )["function"]["description"]

    assert tool["name"] == "spawn_subagent"
    assert tool["parameters"]["properties"]["agent"]["enum"] == ["dicom", "notes"]
    assert "skill" not in tool["parameters"]["properties"]
    # What it cannot do now is said with the reason: its role does not change.
    assert (
        "- dicom: Reads scans. Not for reports (notes). Skills now: series, segment. "
        "Not now: measure (the sandbox is off)."
    ) in tool["description"]
    assert tool["description"].endswith("- notes: Reads notes.")
    assert "Skills now: series, measure, segment." in connected
    assert "Not now" not in connected


def test_an_agent_is_told_who_the_others_are_and_not_itself():
    agents = {"dicom": IMAGING, "notes": Agent("notes", "Reads notes.", "", (), ())}

    assert colleagues(agents, "dicom") == "notes: Reads notes."
    assert colleagues(agents, "notes") == "dicom: Reads scans."


def test_an_agent_is_offered_only_on_a_case_that_holds_what_it_reads(monkeypatch):
    from meddataos.server import dispatch

    agents = {
        "dicom": Agent("dicom", "D", "", (), ("fetch",), reads=frozenset({"dicom"})),
        "both": Agent(
            "both", "Both", "", (), ("fetch",), reads=frozenset({"dicom", "note"})
        ),
        "background": Agent("background", "B", "", (), ("reference_read",)),
    }
    monkeypatch.setattr(dispatch, "loaded_agents", lambda: agents)
    monkeypatch.setattr(dispatch.case, "files", lambda: [{"modality": "note"}])

    assert list(dispatch.offered_agents()) == ["both", "background"]


def test_the_shipped_agents_load_and_every_skill_they_carry_can_be_used():
    skills = load_skills()
    agents = load_agents(AGENTS_DIR, skills, ["totalseg", "mira-neck"], {})
    everything = {name for agent in agents.values() for name in agent.tools}
    everything -= {"mcp__totalseg__*", "mcp__mira-neck__*"}
    everything |= {"mcp__totalseg__segment", "mcp__mira-neck__segment_neck_levels"}

    assert set(agents) == {"dicom", "notes", "tabular"}

    for agent in agents.values():
        usable, unusable = agent.skills_now(skills, offered(*everything))

        assert unusable == [], agent.name
        assert [skill.name for skill in usable] == list(agent.skills)


def test_without_the_sandbox_or_servers_the_dicom_agent_keeps_the_rest():
    skills = load_skills()
    agent = load_agents(AGENTS_DIR, skills, [], {})["dicom"]
    plain = {name for name in agent.tools if not name.startswith("mcp__")}
    usable, unusable = agent.skills_now(
        skills,
        offered(*(plain - {"exec", "view_image"}), exec="the sandbox is off"),
    )

    assert [skill.name for skill in usable] == ["dicom-series", "radiology-reference"]
    assert unusable == [
        ("image-measurement", "the sandbox is off"),
        ("anatomy-segmentation", "totalseg is not connected"),
        ("neck-nodal-levels", "mira-neck is not connected"),
    ]
