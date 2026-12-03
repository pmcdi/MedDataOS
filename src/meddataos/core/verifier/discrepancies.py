"""Sources that disagree about one thing, checked against the citations they name.

The page draws each disagreement beside its sources, so a value in one is held to
what a value in a sentence is: its numbers and dates have to be in what the
citation it names holds. Words are not checked, as they are not in the answer.
"""

from __future__ import annotations

from typing import Any

from pydantic import TypeAdapter, ValidationError

from meddataos.core.datactrl.utils import provenance
from meddataos.core.datactrl.utils.table import parse_number
from meddataos.core.verifier.contract import Contract
from meddataos.core.verifier.schema import Discrepancy, DiscrepancyValue

_DISCREPANCIES: TypeAdapter = TypeAdapter(list[Discrepancy])
_LEAVE_OUT = "Correct it, or leave it out"


def record_of(citation: dict, call: dict | None = None) -> list[Any]:
    """What a usable citation holds that a value can be checked against.

    ``call`` is the read behind one of the router's own citations. A finding
    carries its record itself, filled in when the server accepted it. What nobody
    checked (a model's reading of a slice, a path without a read) holds nothing.
    """
    source = call if call is not None else citation
    basis = citation.get("basis") or {}
    server_checked = basis.get("checked") == "server"
    returned = Contract.returned_by(source)

    if citation.get("kind") == "derived":
        # Only a value that something returned was compared with what it returned.
        compared = server_checked if call is None else returned is not None
        return [citation.get("result")] if compared else []

    held: list[Any] = [returned] if returned else []
    located = server_checked if call is None else isinstance(call.get("span"), dict)

    if located:
        for item in citation.get("evidence") or []:
            if isinstance(item, dict):
                held += [item.get("quote"), item.get("note_date")]

        held.append((source.get("span") or {}).get("note_date"))

    metadata = (source.get("dicom") or {}).get("metadata") or {}
    fields = citation.get("fields") or []
    held.append(
        {
            name: value
            for name, value in metadata.items()
            # The digits of an identifier are no measurement.
            if not name.endswith(("UID", "ID")) and (not fields or name in fields)
        }
    )
    return held


def problem(sent: object, records: dict[str, list[Any]]) -> str | None:
    """Why these disagreements cannot be shown, or None.

    ``records`` is what each citation that can be named holds, by its marker.
    """
    if not sent:
        return None

    try:
        items = _DISCREPANCIES.validate_python(sent)
    except ValidationError as exc:
        error = exc.errors()[0]
        where = ".".join(str(part) for part in error["loc"])
        return f"discrepancies.{where}: {error['msg']}. {_LEAVE_OUT}."

    for item in items:
        found = _item_problem(item, records)

        if found:
            return f"The discrepancy on {item.attribute}: {found}. {_LEAVE_OUT}."

    return None


def _item_problem(item: Discrepancy, records: dict[str, list[Any]]) -> str | None:
    named = {value.cite for value in item.values}
    unknown = sorted(named - set(records))

    if unknown:
        return f"{', '.join(unknown)} is not a citation of this answer"

    if item.preferred is not None and item.preferred not in named:
        return f"preferred is {item.preferred}, which gives none of its values"

    if len(named) < 2:
        return "its values come from one citation; name at least two"

    if len(set(sides_of(item.values))) < 2:
        return "its values are the same, so the sources agree"

    for value in item.values:
        held = records[value.cite]
        missing = _unsupported(f"{value.value} {value.unit or ''}", held)
        missing += _unsupported(value.date or "", held)

        if missing:
            return f"{', '.join(missing)} is not in what {value.cite} holds"

    everything = [records[name] for name in sorted(named)]
    missing = _unsupported(item.rationale or "", everything)

    if missing:
        return f"its rationale gives {', '.join(missing)}, which no side of it holds"

    return None


def holding(held: list[Any]) -> list[Any]:
    """These records, with each date they write in words also given as ISO.

    A quote writes its date in words, and a value may give the same one as ISO.
    """
    strings: list[str] = []
    provenance.collect_values(held, [], strings)
    in_words = [
        iso_part
        for string in strings
        for _written, iso_part, _span in provenance.written_dates(string)
    ]
    return [held, {"dates": in_words}]


def _unsupported(text: str, held: list[Any]) -> list[str]:
    """Numbers and dates in some text that these records do not hold."""
    return provenance.unsupported(text, holding(held))


def sides_of(values: list[DiscrepancyValue]) -> list[int]:
    """Which side each value is on, from 1: values that are the same share one."""
    found: list[DiscrepancyValue] = []
    sides: list[int] = []

    for value in values:
        match = next(
            (side for side, other in enumerate(found, 1) if _same(value, other)), None
        )

        if match is None:
            found.append(value)
            match = len(found)

        sides.append(match)

    return sides


def _same(one: DiscrepancyValue, other: DiscrepancyValue) -> bool:
    """Whether two values are one: 3.20 and 3.2 cm are, 3.2 mm and 3.2 cm are not."""
    if one.unit and other.unit and _plain(one.unit) != _plain(other.unit):
        return False

    first, second = parse_number(one.value), parse_number(other.value)

    if first is not None and second is not None:
        return abs(first - second) < 1e-9

    return _plain(one.value) == _plain(other.value)


def _plain(value: object) -> str:
    return " ".join(str(value).split()).lower()


def finished(sent: object, citations: list) -> list[dict]:
    """The checked disagreements as the page gets them.

    The server, not the model, says which file a value is from and which values
    are on one side. The ones the server found itself come after the model's.
    """
    by_marker = {
        str(item["id"]): item
        for item in citations
        if isinstance(item, dict) and item.get("id")
    }
    items = sent if isinstance(sent, list) else []
    found = [
        item for item in items if isinstance(item, dict) and item.get("by") == "server"
    ]
    shown: list[dict] = []

    for item in _DISCREPANCIES.validate_python([i for i in items if i not in found]):
        values: list[dict] = []

        for value, side in zip(item.values, sides_of(item.values), strict=True):
            citation = by_marker.get(value.cite)

            if citation is not None:
                values.append(
                    _source_of(
                        {**value.model_dump(exclude_none=True), "side": side}, citation
                    )
                )

        if len({value["side"] for value in values}) < 2:
            continue

        entry = item.model_dump(exclude_none=True, exclude={"values"})
        shown.append({**entry, "values": values})

    return shown + _finished_found(found, by_marker)


def _source_of(value: dict, citation: dict) -> dict:
    return {
        **value,
        "file": citation.get("file"),
        "agent": citation.get("agent"),
        "by": (citation.get("basis") or {}).get("by"),
    }


def _finished_found(found: list[dict], by_marker: dict[str, dict]) -> list[dict]:
    """Disagreements the server found, with the sides its comparison gave.

    Values within measurement tolerance share a side there (3.87 and 3.9 cm),
    which equality alone would split. Only the server marks an item as its own:
    the marker is taken off whatever the model sent before this.
    """
    shown: list[dict] = []

    for item in found:
        values = [
            _source_of(
                {
                    name: value[name]
                    for name in ("value", "unit", "date", "cite", "side")
                    if value.get(name) is not None
                },
                by_marker[value["cite"]],
            )
            for value in item.get("values") or []
            if isinstance(value, dict) and value.get("cite") in by_marker
        ]

        if len({value.get("side") for value in values}) < 2:
            continue

        entry = {
            name: item[name]
            for name in ("attribute", "severity", "rationale", "preferred")
            if item.get(name) is not None
        }
        shown.append({**entry, "values": values})

    return shown
