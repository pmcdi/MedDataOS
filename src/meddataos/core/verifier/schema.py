"""The answer an agent sends after describe or fetch, as Pydantic models.

The JSON schema of ``CitedAnswer``, with its descriptions and examples, is what the
agent is shown. A strict copy goes out as ``response_format`` so a model that supports
structured outputs replies in this shape. The server still checks what a schema cannot:
that each cite token is a call from this question, that a quote is in the note, and
where the markers sit.

"""

from __future__ import annotations

import json
from functools import cache
from typing import Annotated, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

# ---------------------------------------------------------------------------
# Note evidence
# ---------------------------------------------------------------------------


class Evidence(BaseModel):
    """One claim from a note, and the passage in that note that supports it."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "n": 1,
                    "claim": "Treatment finished on February 13",
                    "quote": "Treatment completed February 13",
                },
            ]
        },
    )

    n: int | str | None = Field(
        default=None,
        description=(
            "Claim number, starting at 1. A specialist may use a short label "
            "such as d1 "
            "for a discrepancy card."
        ),
    )
    claim: str = Field(description="The words in response that this quote supports.")
    quote: str | None = Field(
        default=None,
        description=(
            "Required for a note read with fetch view=text. "
            "A short contiguous passage copied exactly from the text that fetch"
            "returned: "
            "the words that support the claim, not the whole note. "
            "Do not send start or end; the server finds the passage."
        ),
        examples=["Treatment completed February 13", "51 Gy in 20 fractions"],
    )


class ConflictValue(BaseModel):
    """What one note says about the disputed attribute, and where in that note."""

    model_config = ConfigDict(extra="ignore")

    value: str = Field(examples=["February 13"])
    note_label: str | None = Field(default=None, examples=["rt-completion"])
    note_id: str | None = Field(
        default=None,
        description=(
            "Resource id of that note, when it is not the note this citation fetched."
        ),
        examples=["note:followup"],
    )
    start: int | None = Field(
        default=None, description="Character offset in that note."
    )
    end: int | None = Field(
        default=None, description="Character offset in that note, after start."
    )


class Conflict(BaseModel):
    """Two or more notes that disagree about one attribute."""

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "attribute": "rt.end_date",
                    "severity": "high",
                    "rationale": (
                        "The completion note and the follow-up note give "
                        "different end dates."
                    ),
                    "values": [
                        {
                            "value": "February 13",
                            "note_label": "rt-completion",
                            "start": 120,
                            "end": 151,
                        },
                        {
                            "value": "February 20",
                            "note_label": "follow-up",
                            "note_id": "note:followup",
                            "start": 40,
                            "end": 51,
                        },
                    ],
                },
            ]
        },
    )

    attribute: str = Field(examples=["rt.end_date"])
    severity: str | None = Field(default=None, examples=["high", "info"])
    rationale: str | None = None
    values: list[ConflictValue] = Field(min_length=1)


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------

CITE_DESCRIPTION = "The cite token on the describe or fetch result this citation uses."
SUMMARY_DESCRIPTION = (
    "Two or three sentences of what that call shows: the finding, the date, and the "
    "measurement, so a reviewer can check the card without opening the file."
)


class ImagingCitation(BaseModel):
    """A DICOM describe or fetch: a preview slice, or series metadata.

    Describe what that slice or that metadata shows. An imaging citation has no
    agent, evidence, or conflicts. A finding from a note is its own note citation,
    with the token from that note's fetch.

    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "kind": "imaging",
                    "cite": "c1",
                    "summary": (
                        "Axial planning CT of the neck, slice 77 with the contours"
                        "overlaid. "
                        "The GTVp outline sits at the glottic larynx."
                    ),
                },
                {
                    "kind": "imaging",
                    "cite": "c2",
                    "summary": (
                        "RTSTRUCT for that planning CT. "
                        "It names GTVp, Larynx, SpinalCord, and Esophagus."
                    ),
                    "fields": ["roi_names"],
                },
            ]
        },
    )

    kind: Literal["imaging"]
    cite: str = Field(description=CITE_DESCRIPTION, examples=["c1"])
    summary: str = Field(description=SUMMARY_DESCRIPTION)
    fields: list[str] | None = Field(
        default=None,
        description="Metadata keys that support the claim. Do not copy their values.",
        examples=[["roi_names"], ["StudyDate", "SeriesDescription"]],
    )


class NoteCitation(BaseModel):
    """A clinical note read with describe or fetch.

    After fetch view=text, every claim from that note is one evidence item with its own
    quote from that text, and the same [cite:token] goes after each of those claims.

    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "kind": "note",
                    "cite": "c3",
                    "agent": "clinical_notes",
                    "summary": (
                        "Radiation oncology completion note dated 13 February. "
                        "Treatment finished that day, 51 Gy in 20 fractions."
                    ),
                    "evidence": [
                        {
                            "n": 1,
                            "claim": "Treatment finished on February 13",
                            "quote": "Treatment completed February 13",
                        },
                        {
                            "n": 2,
                            "claim": "The dose was 51 Gy in 20 fractions",
                            "quote": "51 Gy in 20 fractions",
                        },
                    ],
                },
            ]
        },
    )

    kind: Literal["note"]
    cite: str = Field(description=CITE_DESCRIPTION, examples=["c3"])
    summary: str = Field(description=SUMMARY_DESCRIPTION)
    evidence: list[Evidence] | None = Field(
        default=None,
        description=(
            "Required after fetch view=text: one item per claim taken from this note."
        ),
    )
    conflicts: list[Conflict] | None = Field(
        default=None,
        description="Send when notes disagree about an attribute.",
    )
    agent: Literal["clinical_notes"] | None = None


class Cell(BaseModel):
    """One table cell a claim rests on."""

    model_config = ConfigDict(extra="forbid")

    row: int = Field(
        description=(
            "The row's position in the file: an entry of row_numbers on a rows "
            "fetch, or row on a series point."
        ),
        examples=[12],
    )
    column: str | None = Field(
        default=None,
        description="The column. May be left out on a series fetch.",
        examples=["value"],
    )
    value: str | float | int | None = Field(
        default=None,
        description=(
            "The value read from that cell. The server refuses a value the "
            "call did not return, and fills it in when it is left out."
        ),
        examples=["13.1"],
    )


class TableCitation(BaseModel):
    """A table read with describe or fetch.

    Name the cells the claim rests on. A lowest, highest, first or last value is a
    cell: name the row the series fetch gave. A number that is not in a cell, such
    as a change, a number of days or a score, comes from a series or score fetch
    and is cited as kind derived.

    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "kind": "table",
                    "cite": "c4",
                    "summary": (
                        "Lab table. Hemoglobin was 13.1 and WBC 6.2 on the listed draw."
                    ),
                    "fields": ["test", "value"],
                    "cells": [
                        {"row": 0, "column": "value", "value": "13.1"},
                        {"row": 1, "column": "value", "value": "6.2"},
                    ],
                },
            ]
        },
    )

    kind: Literal["table"]
    cite: str = Field(description=CITE_DESCRIPTION, examples=["c4"])
    summary: str = Field(description=SUMMARY_DESCRIPTION)
    fields: list[str] | None = Field(
        default=None,
        description="Columns that support the claim.",
        examples=[["test", "value"]],
    )
    cells: list[Cell] | None = Field(
        default=None,
        description="The cells that support the claim. The server checks each one.",
    )


class FileCitation(BaseModel):
    """A case file cited by path, only by an agent that did not call describe or fetch.

    web_path must be a file in the case resource list. The marker is [cite:] plus id.

    """

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "kind": "file",
                    "id": "1",
                    "file": "2006-02-13-rt-completion.txt",
                    "web_path": "/case/2006-02-13-rt-completion.txt",
                    "summary": "Completion note. Treatment finished on 13 February.",
                },
            ]
        },
    )

    kind: Literal["file"]
    id: str = Field(examples=["1"])
    file: str = Field(examples=["2006-02-13-rt-completion.txt"])
    web_path: str = Field(examples=["/case/2006-02-13-rt-completion.txt"])
    summary: str = Field(description=SUMMARY_DESCRIPTION)
    agent: str | None = None
    evidence: list[Evidence] | None = None
    conflicts: list[Conflict] | None = None
    span_url: str | None = None


class DerivedResult(BaseModel):
    """A numeric or short value the agent computed or predicted from a cited call."""

    model_config = ConfigDict(extra="forbid")

    value: float | int | str = Field(
        description="The computed or predicted value.",
        examples=[2.592, "GTVp"],
    )
    unit: str | None = Field(
        default=None,
        description="Unit for value when it is a measurement.",
        examples=["cm³", "Gy", "voxels"],
    )


class DerivedInput(BaseModel):
    """One call, and the piece of it, that a derived value used."""

    model_config = ConfigDict(extra="forbid")

    cite: str = Field(
        description="Cite token of a describe, fetch or exec call from this question.",
        examples=["c5"],
    )
    label: str = Field(
        description="What was taken from that call: an ROI, series, column, or file.",
        examples=["GTVp mask"],
    )
    detail: str | None = Field(
        default=None,
        description=(
            "Optional setting or measurement, such as an ROI, a column name or a "
            "script."
        ),
        examples=["roi=GTVp, not resampled"],
    )


class DerivedCitation(BaseModel):
    """A calculation or prediction derived from a describe, fetch or exec call.

    Use when the claim is not what the file shows directly, but a number or label
    produced from it (for example voxel volume from a volume fetch, computed with
    exec, or a model score). Cite the call the marker points at; for a value
    exec printed, that is the exec call. inputs names every call the value used,
    including that one. method is plain prose a reviewer can read on the card.
    The value has to be one the cited call returned: a series or score fetch, or
    what exec printed. The server refuses a number worked out by hand.

    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "kind": "derived",
                    "cite": "c6",
                    "method": (
                        "Voxel count of the GTVp mask from the RTSTRUCT volume fetch "
                        "on the CT's own grid, multiplied by voxel volume in a script "
                        "and converted to cm³."
                    ),
                    "summary": "GTVp volume is 2.592 cm³ on the CT's own grid.",
                    "result": {"value": 2.592, "unit": "cm³"},
                    "inputs": [
                        {
                            "cite": "c5",
                            "label": "GTVp mask",
                            "detail": "roi=GTVp, not resampled",
                        },
                        {
                            "cite": "c6",
                            "label": "volume script",
                            "detail": "scripts/gtvp_volume.py",
                        },
                    ],
                },
            ]
        },
    )

    kind: Literal["derived"]
    cite: str = Field(description=CITE_DESCRIPTION, examples=["c6"])
    method: str = Field(
        description=(
            "Plain-language description of how the value was obtained: the input call, "
            "ROI or series, resampling or model, and the arithmetic or "
            "prediction step. "
            "Write one or two sentences a reviewer can read without opening code."
        ),
        examples=[
            (
                "Voxel count of the GTVp mask from the RTSTRUCT volume fetch "
                "(roi=GTVp, not resampled), multiplied by voxel volume in a script "
                "and converted to cm³."
            ),
        ],
    )
    summary: str = Field(description=SUMMARY_DESCRIPTION)
    result: DerivedResult | None = Field(
        default=None,
        description="Optional structured value and unit for the badge and card.",
    )
    detail: str | None = Field(
        default=None,
        description="Optional extra steps, assumptions, or intermediate numbers.",
    )
    inputs: list[DerivedInput] = Field(
        min_length=1,
        description=(
            "Every describe or fetch this value used. Each item names that call's "
            "cite token and what was taken from it."
        ),
    )
    cells: list[Cell] | None = Field(
        default=None,
        description=(
            "On a table: the cells of the cited call the value was worked out "
            "from. The server checks each one."
        ),
    )


Citation = Annotated[
    ImagingCitation | NoteCitation | TableCitation | FileCitation | DerivedCitation,
    Field(discriminator="kind"),
]

# ---------------------------------------------------------------------------
# Sources that disagree
# ---------------------------------------------------------------------------


class DiscrepancyValue(BaseModel):
    """What one source gives for the thing in dispute."""

    model_config = ConfigDict(extra="ignore")

    value: str | float | int = Field(
        description=(
            "As the source gives it. Its numbers and dates must be in what the "
            "citation holds."
        ),
        examples=["3.2"],
    )
    unit: str | None = Field(default=None, examples=["cm"])
    date: str | None = Field(
        default=None,
        description="When the source gives one, as YYYY-MM-DD.",
        examples=["2011-03-14"],
    )
    cite: str = Field(
        description="The citation it rests on: a cite token, or a finding's id.",
        examples=["notes.1", "c4"],
    )


class Discrepancy(BaseModel):
    """Citations that give different values for one thing."""

    model_config = ConfigDict(extra="ignore")

    attribute: str = Field(
        min_length=1,
        description="What is in dispute, by the notes ledger's attribute name.",
        examples=["tumor.size_cm"],
    )
    severity: Literal["high", "medium", "low"] | None = None
    rationale: str | None = Field(
        default=None,
        description="Why they may differ, and why one is preferred.",
        examples=["The pathology report outranks the preliminary read."],
    )
    preferred: str | None = Field(
        default=None,
        description="The cite of the preferred value, when there is one.",
        examples=["notes.1"],
    )
    values: list[DiscrepancyValue] = Field(
        min_length=2, description="One per source, from at least two citations."
    )


# ---------------------------------------------------------------------------
# Whole answer
# ---------------------------------------------------------------------------


def _example(model: type[BaseModel], index: int = 0) -> dict:
    """One example stored on the model, for the schema shown to the agent."""
    extra = model.model_config.get("json_schema_extra")
    examples = extra.get("examples") if isinstance(extra, dict) else None

    if not isinstance(examples, list):
        raise RuntimeError(f"{model.__name__} has no examples")

    example = examples[index]

    if not isinstance(example, dict):
        raise RuntimeError(f"{model.__name__} example {index} is not an object")

    return example


class CitedAnswer(BaseModel):
    """The whole reply after describe or fetch.

    One JSON object, nothing before or after it.
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "response": (
                        "The planning CT shows the tumour at the glottic larynx "
                        "[cite:c1]. "
                        "The structure set names it GTVp beside the larynx and spinal "
                        "cord [cite:c2]. "
                        "Treatment finished on February 13 [cite:c3]. "
                        "The dose was 51 Gy in 20 fractions [cite:c3]."
                    ),
                    "citations": [
                        _example(ImagingCitation, 0),
                        _example(ImagingCitation, 1),
                        _example(NoteCitation),
                    ],
                },
                {
                    "response": "GTVp volume is 2.592 cm³ [cite:c6].",
                    "citations": [_example(DerivedCitation)],
                },
                {
                    "response": "Treatment finished on 13 February [cite:1].",
                    "citations": [_example(FileCitation)],
                },
            ]
        },
    )

    response: str = Field(
        description=(
            "The answer for the user. Put [cite:token] right after the words that "
            "call supports. "
            "Markers may not sit side by side, be grouped at the end, or be a sentence"
            "on their own. "
            "A specialist's finding is cited by its id, such as [cite:notes.1]."
        ),
    )
    citations: list[Citation] = Field(
        description=(
            "One citation per describe or fetch you cite. A specialist's finding "
            "needs no entry here: the server attaches its checked citation. The "
            "list is empty when every marker names a finding."
        ),
    )
    discrepancies: list[Discrepancy] | None = Field(
        default=None,
        description=(
            "Where citations of this answer give different values for one thing, "
            "beside saying so in response. Leave out what a note citation's "
            "conflicts already show. Null when the sources agree."
        ),
    )


EXAMPLE: dict = _example(CitedAnswer)

# ---------------------------------------------------------------------------
# A subagent's reply
# ---------------------------------------------------------------------------

# No FileCitation: a subagent reads with tools, and a path it did not open is not
# evidence.
ReadCitation = Annotated[
    ImagingCitation | NoteCitation | TableCitation | DerivedCitation,
    Field(discriminator="kind"),
]


class Need(BaseModel):
    """Something a subagent lacks to answer its task."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    what: str = Field(
        description="What is missing, so that another agent can be asked for it.",
        examples=["ascites and encephalopathy on 2020-10-19"],
    )
    why: str | None = Field(
        default=None,
        description="What it is needed for.",
        examples=["Child-Pugh inputs the tables do not hold"],
    )
    # "from" is a Python keyword.
    supplier: str | None = Field(
        default=None,
        alias="from",
        description="The agent whose files hold it, when one does.",
        examples=["notes"],
    )


class KeyedFact(BaseModel):
    """The value behind a citation, under the name every agent has for it."""

    model_config = ConfigDict(extra="ignore")

    key: str = Field(
        description=(
            "The notes ledger's attribute name, so that values from different "
            "sources can be compared."
        ),
        examples=[
            "lab.afp",
            "vital.weight",
            "tumor.size_cm",
            "tumor.location",
            "rt.dose_gy",
            "performance.ecog",
            "social_history.smoking",
        ],
    )
    value: str | float | int
    unit: str | None = None
    date: str | None = Field(default=None, description="YYYY-MM-DD, when known.")
    cite: str = Field(description="The marker the value belongs to.")


class SubagentReply(BaseModel):
    """The whole reply of a subagent that has read the case.

    One JSON object, nothing before or after it. The router is shown the findings,
    which are the citations that hold, with abstentions, needs and facts. Prose that
    cites nothing is not passed on.
    """

    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "examples": [
                {
                    "response": (
                        "Treatment finished on February 13 [cite:c3]. "
                        "The dose was 51 Gy in 20 fractions [cite:c3]."
                    ),
                    "citations": [_example(NoteCitation)],
                    "abstentions": ["The reason for the two-day gap."],
                    "needs": [],
                    "facts": [
                        {"key": "rt.dose_gy", "value": 51, "unit": "Gy", "cite": "c3"}
                    ],
                },
                {
                    "response": "GTVp volume is 2.592 cm³ [cite:c6].",
                    "citations": [_example(DerivedCitation)],
                    "abstentions": [],
                    "needs": [],
                    "facts": [],
                },
                {
                    "response": "",
                    "citations": [],
                    "abstentions": [],
                    "needs": [
                        {
                            "what": "ascites and encephalopathy on 2020-10-19",
                            "why": "Child-Pugh inputs the tables do not hold",
                            "from": "notes",
                        }
                    ],
                    "facts": [],
                },
            ]
        },
    )

    response: str = Field(
        description=(
            "The answer to the task. Put [cite:token] right after the words that "
            "call supports. Empty when there is nothing to cite."
        ),
    )
    citations: list[ReadCitation] = Field(
        description="One citation per describe, fetch or computed run you cite.",
    )
    abstentions: list[str] = Field(
        default_factory=list,
        description="What the task asked for that your files do not say.",
    )
    needs: list[Need] = Field(
        default_factory=list, description="What you lack to answer the task."
    )
    facts: list[KeyedFact] = Field(
        default_factory=list, description="The keyed values behind your citations."
    )


# ---------------------------------------------------------------------------
# What the agent is shown and sent
# ---------------------------------------------------------------------------


@cache
def prompt_schema() -> str:
    """The schema with descriptions and examples, for the system message."""
    return json.dumps(_clean(CitedAnswer.model_json_schema(), {"title"}))


@cache
def subagent_schema() -> str:
    """The schema of a subagent's reply, for its system message."""
    return json.dumps(_clean(SubagentReply.model_json_schema(), {"title"}))


@cache
def response_format() -> dict:
    """The strict structured-output request for an OpenAI-compatible endpoint."""
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "cited_answer",
            "strict": True,
            "schema": strict_schema(CitedAnswer),
        },
    }


_NOT_STRICT = {
    "title",
    "examples",
    "default",
    "discriminator",
    "minItems",
    "maxItems",
    "minLength",
    "maxLength",
}


def strict_schema(model: type[BaseModel]) -> dict:
    """The model's schema in the subset strict structured outputs accept.

    Every object lists all its properties as required and allows no others. Optional
    fields stay nullable. ``oneOf`` becomes ``anyOf``, ``const`` becomes a one-value
    ``enum``, and keywords strict mode rejects are dropped.

    """
    schema = _clean(model.model_json_schema(), _NOT_STRICT, strict=True)

    if not isinstance(schema, dict):
        raise TypeError(f"{model.__name__} schema is not an object")

    return schema


def _clean(node: object, drop: set[str], strict: bool = False) -> object:
    if isinstance(node, list):
        return [_clean(item, drop, strict) for item in node]

    if not isinstance(node, dict):
        return node

    out: dict = {}

    for key, value in node.items():
        if key in drop:
            continue

        if key in ("properties", "$defs"):
            out[key] = {name: _clean(sub, drop, strict) for name, sub in value.items()}
        elif strict and key == "oneOf":
            out["anyOf"] = _clean(value, drop, strict)
        elif strict and key == "const":
            out["enum"] = [value]
        else:
            out[key] = _clean(value, drop, strict)

    if strict and out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        out["required"] = list(out["properties"])

    return out


# ---------------------------------------------------------------------------
# Checking one citation against its kind
# ---------------------------------------------------------------------------

# Citation is an Annotated union. TypeAdapter accepts it at runtime, but the
# stub asks for a plain type.
_CITATION: TypeAdapter = TypeAdapter(cast(Any, Citation))
# A sandbox run (exec) is recorded with modality "derived": it can only be cited
# as a derived value.
_KIND_BY_MODALITY = {
    "dicom": "imaging",
    "note": "note",
    "structured": "table",
    "derived": "derived",
}
_SERVER_FILLED = ("id", "file", "web_path", "command", "dicom")
# What the server adds to each input of a derived citation (Contract.apply).
_SERVER_FILLED_INPUT = ("file", "web_path", "kind")
_NOTE_FIELDS = {"agent", "evidence", "conflicts"}


def kind_for(call: dict | None) -> str | None:
    """Citation kind for this call, or None when the call is unknown."""
    if not isinstance(call, dict):
        return None

    modality = call.get("modality")
    named = modality if isinstance(modality, str) else ""

    if named == "dicom" or isinstance(call.get("dicom"), dict):
        return "imaging"

    return _KIND_BY_MODALITY.get(named)


def shape_problem(citation: dict, call: dict | None) -> str | None:
    """Why this citation does not fit the schema for its kind, or None.

    A citation without kind gets the kind of the call its token came from, or file
    when it has no token. ``derived`` is allowed on any cite token: the claim is a
    calculation or prediction from that call, not the call's native kind. Fields the
    server fills in on a cited call are ignored.

    """
    handle = citation.get("cite")
    marker = handle or citation.get("id")
    expected = kind_for(call) if handle else "file"
    given = citation.get("kind")
    kind: str | None

    if given == "derived":
        if not handle:
            return (
                f"citation {marker} has kind 'derived', but derived citations "
                "need a cite token from the call that supplied the inputs"
            )
        kind = "derived"
    elif given is not None and expected is not None and given != expected:
        return (
            f"citation {marker} has kind {given!r}, but {handle or marker} "
            f"came from a call whose kind is {expected!r}"
        )
    else:
        kind = given if isinstance(given, str) else expected

    if kind is None:
        return None

    data = {
        key: value
        for key, value in citation.items()
        if not (handle and key in _SERVER_FILLED)
    }
    data["kind"] = kind

    # The server names each input of a derived citation by its call's file.
    if handle and isinstance(data.get("inputs"), list):
        data["inputs"] = [
            {
                key: value
                for key, value in item.items()
                if key not in _SERVER_FILLED_INPUT
            }
            if isinstance(item, dict)
            else item
            for item in data["inputs"]
        ]

    try:
        _CITATION.validate_python(data)
    except ValidationError as exc:
        return (
            f"citation {marker} is not a valid {kind} citation: "
            f"{_brief(exc, kind, data)}"
        )

    return None


def _brief(exc: ValidationError, kind: str, data: dict) -> str:
    parts = []

    for error in exc.errors():
        loc = [str(part) for part in error["loc"]]

        if loc and loc[0] == kind:
            loc = loc[1:]

        where = ".".join(loc) or "citation"

        if error["type"] == "extra_forbidden":
            parts.append(f"{where} is not allowed when kind is {kind!r}")
        else:
            parts.append(f"{where}: {error['msg']}")

    text = "; ".join(parts[:4])

    if kind == "imaging" and _NOTE_FIELDS & set(data):
        text += (
            ". An imaging citation describes the slice or metadata it fetched; "
            "cite a note with the token from that note's own fetch"
        )

    return text
