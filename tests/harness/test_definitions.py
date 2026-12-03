"""The shipped skills and agents, checked against the tools and against each other.

A definition is prose, and prose drifts: the first DICOM skill sent the model to
headers for a slice thickness that no read returns. Here every name a skill puts in
code style has to be one the tools really use, taken from the tools themselves. A
promise made in plain words is not seen, so skills name fields, views and tools in
code style.

What the harness refuses to load is in ``test_agents`` and
``test_skills_and_tools``. What is here would load and work badly.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
import textwrap
from pathlib import Path

import pytest
import SimpleITK as sitk
from meddataos.core import registry
from meddataos.core.datactrl import Case
from meddataos.core.datactrl.adapters.dicom import DicomAdapter
from meddataos.core.datactrl.adapters.notes import NotesAdapter
from meddataos.core.datactrl.adapters.structured import StructuredAdapter
from meddataos.core.datactrl.tools import TOOL_DEFINITIONS
from meddataos.core.datactrl.utils.dicom_meta import (
    _PUBLIC_META_KEYS,
    classify_series_kind,
)
from meddataos.core.datactrl.utils.dicom_volume import volume_payload
from meddataos.core.datactrl.utils.notes_index import resolve_note_date
from meddataos.core.datactrl.utils.scores import SCORES
from meddataos.core.verifier import schema
from meddataos.harness.agents import AGENTS_DIR, load_agents
from meddataos.harness.grants import covers, mcp_server
from meddataos.harness.ledger import fact_row
from meddataos.harness.ledger import tool_definitions as ledger_tools
from meddataos.harness.notes.conflicts import _date_conflicts
from meddataos.harness.notes.schema import (
    _ATTRIBUTE_ALIASES,
    SOURCE_RELIABILITY,
    Fact,
)
from meddataos.harness.notes.timeline import build_timeline
from meddataos.harness.skills import load_skills
from meddataos.harness.tools import HarnessTools
from pydantic import BaseModel
from test_skills_and_tools import StubReferences

REPO = Path(__file__).resolve().parents[2]
SYNTHETIC_CASE = REPO / "evals" / "cases" / "SYN-EVAL-01"
TOTALSEG_SERVER = REPO / "servers" / "totalseg" / "server.py"

SKILLS = load_skills()
AGENTS = load_agents(AGENTS_DIR, SKILLS, ["totalseg", "mira-neck"], {})

# mira-neck is an image built in another repository, so its names cannot be read
# from here.
MIRA_NECK = {
    "segment_neck_levels",
    "levels_of_structure",
    "image_path",
    "mask_path",
    "label_map",
    "label_map_path",
}
# Code style that is not a name of anything: a program, folders of the workspace, a
# marker, a suffix on a note id, and the two spellings of a unit.
LITERALS = {
    "python",
    "scripts/",
    "out/",
    "[cite:]",
    "#ocr",
    "10^3/uL",
    "× 10³",
}
MODALITY_CODES = {"CT", "MR", "PT", "SEG", "RTSTRUCT", "RTPLAN", "RTDOSE"}
VIEWS = {
    spec.name
    for adapter in (NotesAdapter(), StructuredAdapter(), DicomAdapter())
    for spec in adapter.views()
}

SKILL_HEADINGS = ["## Steps", "## Cite", "## Limits"]
AGENT_HEADINGS = ["## Order of work", "## A finished answer holds"]
# Long enough for a procedure, short enough that a clinician reviews it in one sitting
# and that an agent can carry several.
MAX_BODY_WORDS = 450
MAX_DESCRIPTION_WORDS = 45


# ---------------------------------------------------------------------------
# What the tools call things
# ---------------------------------------------------------------------------


def keys_of(node) -> set[str]:
    """Every key anywhere in a result."""
    if isinstance(node, dict):
        found = {str(key) for key in node}
        return found.union(*(keys_of(value) for value in node.values()))

    if isinstance(node, list):
        return set().union(*(keys_of(item) for item in node))

    return set()


def words_in(source: str) -> set[str]:
    """Words of every string in some code, and the names of its arguments."""
    found: set[str] = set()

    for node in ast.walk(ast.parse(textwrap.dedent(source))):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(re.findall(r"\w+", node.value))
        elif isinstance(node, ast.arg):
            found.add(node.arg)

    return found


def read_everything(case: Case) -> set[str]:
    """The keys every kind of note and table read returns."""
    found: set[str] = set()

    for note in case.report.notes:
        reads = [
            case.describe(note.id),
            case.fetch(note.id, view="text"),
            case.fetch(note.id, view="sections"),
            case.fetch(note.id, view="span", start=0, end=20),
        ]
        found.update(*(keys_of(read) for read in reads))

    for table in case.report.structured:
        described = case.describe(table.id)
        summary = described["summary"]
        reads = [described, case.fetch(table.id, view="rows", limit=2)]

        # Every test: one of them was corrected, and only its read says superseded.
        for item in summary.get("items") or []:
            reads.append(case.fetch(table.id, view="series", item=item["item"]))

        for column in (summary.get("series_columns") or [])[:1]:
            reads.append(case.fetch(table.id, view="series", column=column))

        # One that is complete and one that lacks an input.
        reads.append(
            case.fetch(
                table.id,
                view="score",
                name="interval",
                inputs={"from_date": "2020-01-15", "to_date": "2020-10-19"},
            )
        )
        reads.append(case.fetch(table.id, view="score", name="child_pugh"))
        found.update(*(keys_of(read) for read in reads))

    return found | keys_of(case.notes_search("ascites"))


def example_fact() -> Fact:
    return Fact(
        fact_id="F1",
        category="lab",
        attribute="lab.afp",
        value="6.0",
        unit="ng/mL",
        normalized_value=6.0,
        event_date=None,
        date_kind="note_date",
        relative_time=None,
        assertion="present",
        source_type="physician",
        note_id="note:1",
        note_label="clinic",
        note_date="2011-03-14",
        section=None,
        char_start=0,
        char_end=8,
        quote="AFP 6.0",
    )


def answer_fields() -> set[str]:
    """The fields of every citation, from the answer schema."""
    models = [
        item
        for _name, item in inspect.getmembers(schema, inspect.isclass)
        if issubclass(item, BaseModel) and item is not BaseModel
    ]
    return {field for model in models for field in model.model_fields}


@pytest.fixture(scope="module")
def vocabulary(tmp_path_factory) -> set[str]:
    """Every name a skill may put in code style, from the tools themselves."""
    harness = HarnessTools(
        skills_dir=tmp_path_factory.mktemp("skills"), references=StubReferences()
    )
    definitions = [
        *TOOL_DEFINITIONS,
        *harness.own_definitions(),
        *ledger_tools(),
    ]
    parameters = {
        name
        for tool in definitions
        for name in tool["function"]["parameters"]["properties"]
    }
    scores = set(SCORES) | {
        need.name for score in SCORES.values() for need in score.needs
    }
    volume = volume_payload(
        sitk.Image(2, 2, 2, sitk.sitkInt16), tmp_path_factory.mktemp("volumes")
    )
    note = {"note_id": "note:1", "label": "clinic", "note_date": "2011-03-14"}
    ledger = keys_of(fact_row(example_fact())) | keys_of(
        build_timeline([example_fact()], [note])
    )

    return (
        set(registry.registered())
        | parameters
        | scores
        | set(_PUBLIC_META_KEYS)
        | keys_of(volume)
        # What the harness puts in place of a saved payload.
        | {"workspace_path"}
        | words_in(inspect.getsource(DicomAdapter._voxelized_mask))
        | words_in(inspect.getsource(classify_series_kind))
        | words_in(inspect.getsource(build_timeline))
        | words_in(inspect.getsource(resolve_note_date))
        | read_everything(Case.open(SYNTHETIC_CASE))
        # Only for what the synthetic case has none of: a PDF note, a table too long
        # to type in full, and results in an odd unit or in words.
        | {"page_quality", "rows_read", "other_units", "text_values"}
        | ledger
        | answer_fields()
        | words_in(TOTALSEG_SERVER.read_text())
        | MIRA_NECK
    )


def is_attribute(token: str) -> bool:
    """Whether a token is a ledger attribute, or the prefix of some (``tumor.``)."""
    attributes = set(_ATTRIBUTE_ALIASES.values())
    # The ledger names this one itself, when a note's own date is in doubt.
    attributes |= {"note.date"} & set(
        re.findall(r"\w+\.\w+", inspect.getsource(_date_conflicts))
    )
    prefix, dot, rest = token.partition(".")

    if dot and not rest:
        return prefix in {name.split(".")[0] for name in attributes}

    return token in attributes


def unknown_name(token: str, vocabulary: set[str]) -> bool:
    """Whether a token in code style is the name of nothing the tools have."""
    if token in LITERALS or token in vocabulary:
        return False

    if token.startswith("mcp__"):
        tool = token.split("__", 2)[2]
        return mcp_server(token) is None or tool not in vocabulary

    # view=rows, name=interval, roi=<name>, at=YYYY-MM-DD
    if "=" in token:
        parameter, value = token.split("=", 1)

        if parameter == "view":
            return value not in VIEWS

        if parameter == "name":
            return value not in SCORES

        return parameter not in vocabulary

    if set(token.split(",")) <= MODALITY_CODES:
        return False

    if is_attribute(token):
        return False

    # result.value
    if "." in token:
        return not set(token.split(".")) <= vocabulary

    return True


def code_tokens(text: str) -> list[str]:
    return re.findall(r"`([^`]+)`", text)


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", SKILLS)
def test_a_skill_names_only_what_the_tools_have(name, vocabulary):
    unknown = [
        token
        for token in code_tokens(SKILLS[name].body)
        if unknown_name(token, vocabulary)
    ]

    assert unknown == []


@pytest.mark.parametrize(
    "token",
    [
        "SliceThickness",
        "PixelSpacing",
        "view=thumbnail",
        "name=apache",
        "tumor.sise_cm",
        "mcp__totalseg__find_tumours",
        "suv_max",
    ],
)
def test_the_check_catches_a_name_no_tool_has(token, vocabulary):
    assert unknown_name(token, vocabulary)


def test_the_answer_schema_names_only_header_keys_a_read_returns():
    # The schema's examples are most of every agent's prompt, so they drift the same
    # way a skill does: an imaging example once taught SliceThickness.
    field_info = schema.ImagingCitation.model_fields["fields"]
    model_examples = schema.ImagingCitation.model_config["json_schema_extra"][
        "examples"
    ]
    named = {key for example in field_info.examples for key in example}
    named |= {key for example in model_examples for key in example.get("fields", [])}

    assert named <= set(_PUBLIC_META_KEYS)


def test_the_answer_schemas_measurement_is_on_the_scans_own_grid():
    # image-measurement says never to resample and to cite the exec call; the
    # example the agent copies has to say the same.
    example = schema.DerivedCitation.model_config["json_schema_extra"]["examples"][0]
    cited = {item["cite"] for item in example["inputs"]}
    text = json.dumps(example).lower()

    assert example["cite"] in cited and len(cited) > 1
    assert "spacing" not in text and "resampled label map" not in text


@pytest.mark.parametrize("name", SKILLS)
def test_a_skill_lists_every_tool_it_names_and_names_every_tool_it_lists(name):
    skill = SKILLS[name]
    tokens = code_tokens(skill.body)
    named = {
        token
        for token in tokens
        if token in registry.registered() or token.startswith("mcp__")
    }
    listed = set(skill.requires) | set(skill.uses)
    patterns = {entry for entry in listed if entry.endswith("__*")}
    servers = {mcp_server(token) for token in named if mcp_server(token)}

    assert {mcp_server(pattern) for pattern in patterns} == servers
    assert {token for token in named if mcp_server(token) is None} == (
        listed - patterns
    )


@pytest.mark.parametrize("name", SKILLS)
def test_a_skill_is_a_procedure_with_its_citations_and_its_limits(name):
    body = SKILLS[name].body
    headings = [line for line in body.splitlines() if line.startswith("## ")]
    opening = body.split("## Steps")[0].strip().splitlines()

    assert headings == SKILL_HEADINGS
    # A title, then one sentence on what the procedure produces.
    assert opening[0].startswith("# ") and opening[-1].endswith(".")
    assert len(body.split()) <= MAX_BODY_WORDS


def test_descriptions_tell_skills_and_agents_apart():
    described = [*SKILLS.values(), *AGENTS.values()]
    descriptions = [item.description for item in described]
    names = [item.name for item in described]

    # A shared name or line would leave the router choosing between load_skill and
    # spawn_subagent by the order they are listed in.
    assert len(set(names)) == len(names)
    assert len(set(descriptions)) == len(descriptions)

    for item in described:
        assert len(item.description.split()) <= MAX_DESCRIPTION_WORDS, item.name


def test_every_skill_is_carried_by_an_agent():
    carried = {name for agent in AGENTS.values() for name in agent.skills}

    assert carried == set(SKILLS)


def test_the_ranking_of_sources_is_the_one_the_ledger_uses():
    # The skill's words for each kind of source, in the order the skill gives them.
    phrases = {
        "pathology;": "pathology",
        "a final radiology report": "radiology_final",
        "a lab table": "lab_table",
        "an operative note": "operative",
        "a measurement on the images": "imaging_measurement",
        "a physician note": "physician",
        "a preliminary read": "radiology_prelim",
        "a chart table": "chart_table",
        "an image header": "image_header",
        "a nursing phone note": "nursing_phone",
        "a research form": "research_form",
        "a registry row": "registry",
    }
    text = " ".join(SKILLS["source-conflicts"].body.split())
    ranking = text.split("Rank the sources:")[1].split("OCR text")[0]
    tiers = [tier for tier in ranking.split("; then")]
    ranks = []

    for tier in tiers:
        found = {
            SOURCE_RELIABILITY[source]
            for phrase, source in phrases.items()
            if phrase.rstrip(";") in tier
        }
        # Sources in one tier are equals.
        assert len(found) == 1, tier
        ranks.append(found.pop())

    assert ranks == sorted(set(ranks))
    assert set(phrases.values()) | {"unknown"} == set(SOURCE_RELIABILITY)


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", AGENTS)
def test_an_agent_says_its_order_of_work_and_what_it_returns(name):
    body = AGENTS[name].body
    headings = [line for line in body.splitlines() if line.startswith("## ")]

    assert body.startswith("# ")
    assert headings == AGENT_HEADINGS
    assert "Under abstentions" in body and "Under needs" in body


@pytest.mark.parametrize("name", AGENTS)
def test_an_agent_says_when_to_use_each_skill_it_carries(name):
    agent = AGENTS[name]
    mentioned = {skill for skill in SKILLS if re.search(rf"\b{skill}\b", agent.body)}

    assert mentioned == set(agent.skills)


@pytest.mark.parametrize("name", AGENTS)
def test_an_agent_says_what_the_others_are_for(name):
    agent = AGENTS[name]
    named = {other for other in AGENTS if re.search(rf"\b{other}\b", agent.not_for)}
    one_kind = {other for other in AGENTS if len(AGENTS[other].reads) == 1}

    assert agent.not_for
    assert agent.name not in named
    # The agents that read one kind of file split the case between them, so each
    # says where the rest is.
    assert one_kind - {name} <= named


@pytest.mark.parametrize("name", AGENTS)
def test_an_agent_is_granted_no_tool_its_skills_do_not_use(name):
    agent = AGENTS[name]
    used = {
        tool
        for skill in agent.skills
        for tool in (*SKILLS[skill].requires, *SKILLS[skill].uses)
    }

    assert set(agent.tools) <= used


@pytest.mark.parametrize("name", AGENTS)
def test_an_agent_is_granted_every_tool_its_skills_use(name):
    # A skill that sends an agent to a tool it lacks turns that step into a need
    # every time: the notes agent could date events but never count the days
    # between them.
    agent = AGENTS[name]
    lacking = [
        (skill, tool)
        for skill in agent.skills
        for tool in (*SKILLS[skill].requires, *SKILLS[skill].uses)
        if not covers(agent.tools, tool)
    ]

    assert lacking == []


def test_no_agent_can_change_the_case():
    # assert_link records a link for the rest of the session.
    for agent in AGENTS.values():
        assert "assert_link" not in agent.tools, agent.name


def test_each_kind_of_file_has_one_agent_of_its_own():
    owners = {
        next(iter(agent.reads)): agent.name
        for agent in AGENTS.values()
        if len(agent.reads) == 1
    }

    assert owners == {"dicom": "dicom", "note": "notes", "structured": "tabular"}
