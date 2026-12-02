"""Whether a citation's quotes support the sentence that cites them.

The contract says each quote is a passage of the note its read returned. It cannot
say that the passage says what the sentence claims: "Treatment completed" is a real
passage, and it does not support "A recurrence was found". A model judges that,
in one batched call per reply, with the words around each quote for context.

A sentence judged unsupported is a problem with its citation, like any other.
One judged partial (the core is backed, a detail is not) passes, and its verdict
is kept on the citation. When the judge cannot be asked, or answers with no
usable verdict, nothing is refused on its account: the deterministic checks
still hold.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from meddataos.core.model import ModelClient
from meddataos.core.verifier.contract import Contract

VERDICTS = ("supported", "partial", "unsupported")
# Characters of the note on each side of a quote that the judge is shown.
CONTEXT_CHARS = 240

_MARKER = re.compile(r"\s*\[cite:[^\]]+\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

PROMPT = "\n".join(
    [
        "You check sentences written about a patient against the passages of the "
        "patient's notes that each sentence cites.",
        "Each item gives a SENTENCE and its EVIDENCE: the source note (file, date), "
        "the QUOTE the sentence cites, and the CONTEXT around that quote in the "
        "same note.",
        "The note's date and file count as evidence.",
        "Judge each item:",
        '- "supported": every clinical fact in the sentence (values, units, sites, '
        "dates, negation, certainty) is backed by the evidence. Paraphrase is fine.",
        '- "partial": the core clinical facts are backed, but the sentence adds a '
        "minor detail or framing that is not.",
        '- "unsupported": a key clinical fact is missing from the evidence or '
        "contradicted by it.",
        "",
        "{items}",
        "",
        'Return only JSON: {{"results": [{{"id": <int>, "verdict": "supported" | '
        '"partial" | "unsupported", "reason": "<short>"}}]}}',
    ]
)


@dataclass
class Support:
    """What the judge said, by citation marker."""

    # Whether the judge was asked and answered in a form that could be read.
    ran: bool = False
    verdicts: dict[str, str] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    sentences: dict[str, str] = field(default_factory=dict)

    @property
    def problems(self) -> dict[str, str]:
        """Why each unsupported citation cannot back its sentence, by marker."""
        return {
            marker: (
                f"citation {marker}: its quotes do not support "
                f'"{self.sentences.get(marker, "")}" '
                f"({self.reasons.get(marker) or 'not in the evidence'}). Cite the "
                "passage that says it, or drop the claim"
            )
            for marker, verdict in self.verdicts.items()
            if verdict == "unsupported"
        }


@dataclass
class _Item:
    marker: str
    sentence: str
    evidence: list[str]


def check(
    response: str,
    citations: list,
    calls: dict[str, dict],
    client: ModelClient,
) -> Support:
    """Ask the judge about every quoted citation of a reply, in one call.

    A citation is judged when its quotes are all in the text its read returned
    (anything else is refused by the contract), the response has a sentence that
    cites it, and it is not a finding (judged when its agent answered).
    """
    items = _items(response, citations, calls)
    result = Support(sentences={item.marker: item.sentence for item in items})

    if not items:
        return result

    blocks = "\n".join(
        f"[{number}] SENTENCE: {item.sentence}\n    EVIDENCE:\n"
        + "\n".join(item.evidence)
        for number, item in enumerate(items)
    )

    try:
        message = client.complete(
            [{"role": "user", "content": PROMPT.format(items=blocks)}], []
        )
    except Exception:  # noqa: BLE001 - a judge that fails leaves the contract
        return result

    rows = _results(message.get("content"))

    if rows is None:
        return result

    result.ran = True

    for row in rows:
        try:
            item = items[int(row["id"])]
        except (KeyError, IndexError, TypeError, ValueError):
            continue

        verdict = str(row.get("verdict") or "").lower()

        if verdict in VERDICTS:
            result.verdicts[item.marker] = verdict
            result.reasons[item.marker] = str(row.get("reason") or "")

    return result


def stamp(citations: list, result: Support) -> None:
    """Keep each judged citation's verdict on it, for the page and the audit."""
    for citation in citations:
        if not isinstance(citation, dict):
            continue

        marker = str(citation.get("cite") or citation.get("id") or "")

        if marker in result.verdicts:
            citation["support"] = {
                "verdict": result.verdicts[marker],
                "reason": result.reasons.get(marker, ""),
            }


def _items(response: str, citations: list, calls: dict[str, dict]) -> list[_Item]:
    items: list[_Item] = []
    sentences = _SENTENCE_END.split(response)

    for citation in citations:
        if not isinstance(citation, dict) or citation.get("finding"):
            continue

        handle = citation.get("cite")
        call = calls.get(handle) if isinstance(handle, str) else None
        quoted = [
            item
            for item in citation.get("evidence") or []
            if isinstance(item, dict) and isinstance(item.get("quote"), str)
        ]

        if not quoted or call is None or not Contract._quotes_found(citation, call):
            continue

        marker = str(handle)
        cited = [part for part in sentences if f"[cite:{marker}]" in part]

        if not cited:
            continue

        sentence = " ".join(_MARKER.sub("", part).strip() for part in cited)
        items.append(_Item(marker, sentence, _evidence(quoted, call)))

    return items


def _evidence(quoted: list[dict], call: dict) -> list[str]:
    span = call.get("span") or {}
    text = str(span.get("text") or "")
    header = (
        f"{call.get('file') or 'note'} | date: {span.get('note_date') or 'undated'}"
    )
    lines: list[str] = []

    for item in quoted:
        found = Contract._find_quote(
            text, item["quote"], Contract._quote_hint(item, call)
        )
        line = f'      - [{header}] QUOTE: "{item["quote"]}"'

        if found:
            start, end = found
            around = text[max(0, start - CONTEXT_CHARS) : end + CONTEXT_CHARS]
            line += f'\n        CONTEXT: "...{" ".join(around.split())}..."'

        lines.append(line)

    return lines


def _results(content: object) -> list[dict] | None:
    """The judge's rows, or None when its reply holds no readable JSON."""
    if not isinstance(content, str):
        return None

    start, end = content.find("{"), content.rfind("}")

    if start == -1 or end <= start:
        return None

    try:
        parsed = json.loads(content[start : end + 1])
    except json.JSONDecodeError:
        return None

    rows = parsed.get("results") if isinstance(parsed, dict) else None
    return (
        [row for row in rows if isinstance(row, dict)]
        if isinstance(rows, list)
        else None
    )
