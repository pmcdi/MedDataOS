"""Skills read from SKILL.md files, and the tools the harness serves itself."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from meddataos.harness.agents import Agent
from meddataos.harness.mcp import McpHub
from meddataos.harness.references import Site
from meddataos.harness.sandbox import SandboxSettings
from meddataos.harness.skills import catalog, load_skills, parse_skill
from meddataos.harness.tools import HarnessTools

SKILL_TEXT = """---
name: tabular
description: Lab tables and scores
requires: describe, fetch
---
# Tables

Never do arithmetic.
"""


class StubReferences:
    """The reference library's interface, without a network."""

    sites = [Site(name="radiologyassistant", base_url="https://radiologyassistant.nl/")]

    def search(self, query, site=None, limit=5):
        if site == "elsewhere":
            return {"error": "Unknown site 'elsewhere'"}
        return {"query": query, "results": [{"url": "https://radiologyassistant.nl/x"}]}

    def read(self, url, section=None, max_chars=8000):
        raise RuntimeError("network is down")


def tools_with(tmp_path, text=SKILL_TEXT) -> HarnessTools:
    (tmp_path / "tabular").mkdir()
    (tmp_path / "tabular" / "SKILL.md").write_text(text)
    return HarnessTools(skills_dir=tmp_path, references=StubReferences())


def test_front_matter_and_body_are_read():
    skill = parse_skill(SKILL_TEXT, "folder-name")

    assert (skill.name, skill.description, skill.requires) == (
        "tabular",
        "Lab tables and scores",
        ["describe", "fetch"],
    )
    assert skill.body == "# Tables\n\nNever do arithmetic."


def test_a_file_without_front_matter_is_all_body_named_by_its_folder():
    skill = parse_skill("Just instructions.", "notes")

    assert (skill.name, skill.description, skill.body) == (
        "notes",
        "",
        "Just instructions.",
    )


def test_a_wrapped_requires_line_keeps_every_tool():
    skill = parse_skill(
        """---
name: dicom
description: Scans
requires: describe, fetch,
  exec, view_image
---
Read the series.
""",
        "dicom",
    )

    assert skill.requires == ["describe", "fetch", "exec", "view_image"]


def test_a_wrapped_uses_line_keeps_every_tool():
    skill = parse_skill(
        """---
name: dicom
description: Scans
requires: describe, fetch
uses: mcp__totalseg__*,
  mcp__mira-neck__*
---
Read the series.
""",
        "dicom",
    )

    assert skill.uses == ["mcp__totalseg__*", "mcp__mira-neck__*"]


def test_a_tools_line_in_a_skill_warns_and_grants_nothing(tmp_path):
    folder = tmp_path / "skills" / "dicom"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        """---
name: dicom
description: Scans
tools: exec, fetch
requires: describe, fetch
---
Read the series.
"""
    )
    warnings: list[str] = []
    skills = load_skills(folder.parent, on_warning=warnings.append)

    assert skills["dicom"].requires == ["describe", "fetch"]
    assert warnings == [
        "skills/dicom/SKILL.md has tools:, which grants nothing; "
        "grants belong in agents/<name>.md and the skill's needs in requires:"
    ]


def skill_file(folder: Path, text: str, name: str = "tabular") -> Path:
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(text)
    return folder


@pytest.mark.parametrize(
    ("before", "after", "problem"),
    [
        ("requires:", "require:", "unknown key require (did you mean requires?)"),
        ("name: tabular", "name: lab-tables", "the folder is 'tabular'"),
        ("description: Lab tables and scores\n", "", "no description"),
        ("# Tables\n\nNever do arithmetic.\n", "", "no body"),
        ("describe, fetch", "describe, fetchh", "requires unknown tool fetchh"),
        ("describe, fetch", "describe, fetch, fetch", "lists fetch twice"),
        (
            "requires: describe, fetch",
            "requires: fetch\nuses: describ",
            "uses unknown tool describ",
        ),
        (
            "requires: describe, fetch",
            "requires: describe\nrequires: fetch",
            "requires appears twice",
        ),
    ],
)
def test_a_skill_that_could_not_work_stops_startup(tmp_path, before, after, problem):
    folder = skill_file(tmp_path, SKILL_TEXT.replace(before, after))

    with pytest.raises(SystemExit) as caught:
        load_skills(folder)

    assert problem in str(caught.value)
    assert "tabular/SKILL.md" in str(caught.value)


def test_a_skill_name_follows_the_portable_format(tmp_path):
    text = SKILL_TEXT.replace("name: tabular", "name: Lab_Tables")

    with pytest.raises(SystemExit, match="lowercase words joined by hyphens"):
        load_skills(skill_file(tmp_path, text, "Lab_Tables"))


def test_keys_of_the_portable_format_are_allowed(tmp_path):
    text = SKILL_TEXT.replace(
        "requires:",
        "license: MIT\nmetadata:\n  reviewed-by: a clinician\nrequires:",
    )

    assert load_skills(skill_file(tmp_path, text))["tabular"].requires == [
        "describe",
        "fetch",
    ]


def test_a_skill_says_which_tools_it_is_missing():
    skill = parse_skill(
        SKILL_TEXT.replace("describe, fetch", "fetch, exec, mcp__seg__*"), "tabular"
    )

    assert skill.gaps(["fetch"]) == ["exec", "mcp__seg__*"]
    # Any one tool of the server serves the pattern.
    assert skill.gaps(["fetch", "exec", "mcp__seg__run"]) == []


def test_the_router_is_offered_only_the_skills_it_can_follow(tmp_path):
    skill_file(tmp_path, SKILL_TEXT)
    skill_file(
        tmp_path,
        """---
name: segmentation
description: Segment anatomy
requires: fetch, mcp__seg__*
---
Segment it.
""",
        "segmentation",
    )
    tools = HarnessTools(
        skills_dir=tmp_path,
        references=StubReferences(),
        mcp=McpHub([], trust_store=tmp_path / "trust.json"),
    )
    load_skill = tools.own_definitions()[-1]["function"]

    assert list(tools.skills) == ["segmentation", "tabular"]
    assert list(tools.router_skills()) == ["tabular"]
    assert load_skill["parameters"]["properties"]["name"]["enum"] == ["tabular"]
    assert "segmentation" not in tools.prompt()


def test_what_is_offered_and_why_the_rest_is_not(tmp_path):
    tools = _dicom_tools(tmp_path, SKILL_TEXT.replace("tabular", "dicom"))
    tools.mcp.tools["mcp__seg__run"] = SimpleNamespace(
        name="mcp__seg__run", server=SimpleNamespace(router=False)
    )
    available = tools.availability()

    assert available.has("fetch") and available.has("reference_read")
    assert available.has("mcp__seg__run") and available.has("mcp__seg__*")
    assert not available.has("exec")
    assert available.reason("exec") == "the sandbox is off"
    assert available.reason("ledger_query") == "there is no notes ledger"
    assert available.reason("mcp__totalseg__*") == "totalseg is not connected"


def test_the_catalog_lists_names_and_when_to_load_them(tmp_path):
    skills = tools_with(tmp_path).skills
    text = catalog(skills)

    assert text.startswith("Skills: tabular: Lab tables and scores.")
    assert "your own tools" in text
    assert "follow what it says" not in text
    assert catalog({}) == ""


def test_load_skill_returns_the_instructions(tmp_path):
    tools = tools_with(tmp_path)
    loaded = tools.run("load_skill", {"name": "tabular"})
    unknown = tools.run("load_skill", {"name": "pathology"})

    assert loaded == {
        "status": "ok",
        "name": "load_skill",
        "result": {
            "name": "tabular",
            "requires": ["describe", "fetch"],
            "instructions": "# Tables\n\nNever do arithmetic.",
        },
    }
    assert "note" not in loaded["result"]
    assert unknown["status"] == "error" and "Skills: tabular" in unknown["message"]


def _dicom_tools(tmp_path, text: str) -> HarnessTools:
    folder = tmp_path / "dicom"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text)
    return HarnessTools(
        skills_dir=tmp_path,
        references=StubReferences(),
        sandbox=SandboxSettings("off", "runsc", "image", tmp_path, "4g", "2", 30),
        mcp=McpHub([], trust_store=tmp_path / "trust.json"),
    )


def test_load_skill_names_the_agent_for_optional_tools_it_can_use(tmp_path):
    tools = _dicom_tools(
        tmp_path,
        """---
name: dicom
description: Scans
requires: describe, fetch
uses: mcp__totalseg__*, mcp__mira-neck__*
---
Read the series.
""",
    )
    tools.agents = {
        "dicom": Agent(
            "dicom",
            "Scans",
            "",
            ("dicom",),
            ("describe", "fetch", "exec", "mcp__totalseg__*", "mcp__mira-neck__*"),
        )
    }
    down = tools.run("load_skill", {"name": "dicom"})["result"]
    tools.mcp.tools["mcp__totalseg__segment"] = SimpleNamespace(
        name="mcp__totalseg__segment",
        server=SimpleNamespace(router=False),
        definition={
            "type": "function",
            "function": {"name": "mcp__totalseg__segment"},
        },
    )
    connected = tools.run("load_skill", {"name": "dicom"})["result"]

    assert down["note"] == (
        "This skill uses mcp__totalseg__* and mcp__mira-neck__*, which you do "
        "not have; no agent can use them because totalseg is not connected and "
        "mira-neck is not connected."
    )
    assert "exec" not in down["note"]
    assert connected["note"] == (
        "This skill uses mcp__totalseg__*, which you do not have; "
        "spawn_subagent with agent dicom can use it. "
        "This skill uses mcp__mira-neck__*, which you do not have; "
        "no agent can use it because mira-neck is not connected."
    )
    assert connected["note"] in connected["instructions"]


def test_load_skill_does_not_offer_exec_while_the_sandbox_is_off(tmp_path):
    tools = _dicom_tools(
        tmp_path,
        """---
name: dicom
description: Scans
requires: describe, fetch, exec
---
Read the series.
""",
    )
    tools.agents = {
        "dicom": Agent("dicom", "Scans", "", ("dicom",), ("describe", "fetch", "exec"))
    }
    note = tools.run("load_skill", {"name": "dicom"})["result"]["note"]
    uncovered = _dicom_tools(
        tmp_path / "other",
        """---
name: dicom
description: Scans
requires: describe, fetch, exec
---
Read the series.
""",
    ).run("load_skill", {"name": "dicom"})["result"]["note"]

    assert note == (
        "This skill needs exec, which you do not have; "
        "no agent can use it because the sandbox is off."
    )
    assert "spawn_subagent" not in note
    assert uncovered == (
        "This skill needs exec, which you do not have; "
        "no agent can use it because no agent grants it."
    )


def test_reference_refusals_and_failures_come_back_as_errors(tmp_path):
    tools = tools_with(tmp_path)

    assert tools.run("reference_search", {"query": "li-rads"})["status"] == "ok"
    assert tools.run("reference_search", {"query": "x", "site": "elsewhere"}) == {
        "status": "error",
        "name": "reference_search",
        "message": "Unknown site 'elsewhere'",
    }
    assert (
        tools.run("reference_read", {"url": "https://radiologyassistant.nl/x"})[
            "message"
        ]
        == "network is down"
    )
    assert tools.run("exec", {})["status"] == "error"


def test_load_skill_is_offered_only_when_there_are_skills(tmp_path):
    with_skills = tools_with(tmp_path)
    without = HarnessTools(skills_dir=tmp_path / "none", references=StubReferences())

    assert with_skills.names == {"reference_search", "reference_read", "load_skill"}
    assert without.names == {"reference_search", "reference_read"}
    assert (
        "radiologyassistant" in with_skills.definitions()[0]["function"]["description"]
    )
