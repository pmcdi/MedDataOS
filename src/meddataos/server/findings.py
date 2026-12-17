"""What specialists found for the open question, kept by the server.

A specialist's reply is checked once, when it arrives. Each usable citation in it
becomes a finding with an id such as ``notes.2``. The router cites a finding by
that id, and the server puts the checked citation into the delivered answer. The
router never copies quotes, slices, or cells, so what the page shows for a finding
is what the specialist sent and the server checked.

A reply may also say what the specialist's files do not hold (``abstentions``),
what it lacks to answer (``needs``), and the keyed values behind its findings
(``facts``). Those are passed to the router beside the findings.

"""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field

from meddataos.core.verifier import Answer, Contract, discrepancies, schema, support
from meddataos.core.verifier.paths import path_key
from meddataos.server import facts
from meddataos.server.case import case
from meddataos.server.state import log, short_session, state

MARKER = re.compile(r"\[cite:([^\]]+)\]")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")

MAX_ITEMS = 24
MAX_TEXT = 600
MAX_SUMMARY = 300

# What the router is shown in place of prose that no read backs.
NOTHING_CITED = "Nothing was cited. See abstentions and needs."

_FACT_FIELDS = (
    "key",
    "value",
    "unit",
    "date",
    "source_type",
    "assertion",
    "label",
    "normalized",
)


@dataclass
class Reply:
    """A specialist reply: the part the citation check judges, and the rest."""

    body: str
    abstentions: list[str] = field(default_factory=list)
    needs: list[dict] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)

    @property
    def only_gaps(self) -> bool:
        """Whether it cites nothing and says what is missing instead."""
        return _cited(self.body) is None and bool(self.abstentions or self.needs)


@dataclass
class Finding:
    """One checked citation of a specialist, and the words it supports."""

    id: str
    specialist: str
    text: str
    citation: dict
    facts: list[dict] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Reading a specialist reply
# ---------------------------------------------------------------------------


def parse_reply(text: str) -> Reply:
    """Split a reply into what is checked and what is passed along.

    A JSON reply that cites nothing is judged as its ``response`` text, so a
    specialist can abstain or state a need without inventing a citation.
    """
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return Reply(text)

    if not isinstance(parsed, dict) or not isinstance(parsed.get("response"), str):
        return Reply(text)

    reply = Reply(
        text,
        abstentions=_strings(parsed.get("abstentions")),
        needs=_needs(parsed.get("needs")),
        facts=_facts(parsed.get("facts")),
    )
    citations = parsed.get("citations")

    if isinstance(citations, list) and citations:
        reply.body = json.dumps(
            {"response": parsed["response"], "citations": citations},
            ensure_ascii=False,
        )
    elif parsed["response"].strip():
        reply.body = parsed["response"].strip()
    elif reply.abstentions or reply.needs:
        # Nothing to say beyond the gaps. Judged as those: the raw JSON would be
        # refused as an answer that is not in plain text.
        gaps = [*reply.abstentions, *(need["what"] for need in reply.needs)]
        reply.body = " ".join(f"{gap.rstrip('.')}." for gap in gaps)

    return reply


def _strings(value: object) -> list[str]:
    items = value if isinstance(value, list) else []
    return [
        item.strip()[:MAX_TEXT]
        for item in items
        if isinstance(item, str) and item.strip()
    ][:MAX_ITEMS]


def _needs(value: object) -> list[dict]:
    """What a specialist lacks: ``{what, why, from, options}``, only ``what`` sure.

    ``from`` is the agent it says can supply it.
    """
    found: list[dict] = []

    for item in value if isinstance(value, list) else []:
        if isinstance(item, str) and item.strip():
            found.append({"what": item.strip()[:MAX_TEXT]})
            continue

        if not isinstance(item, dict) or not isinstance(item.get("what"), str):
            continue

        need: dict = {"what": item["what"].strip()[:MAX_TEXT]}

        for name in ("why", "from"):
            if isinstance(item.get(name), str) and item[name].strip():
                need[name] = item[name].strip()[:MAX_TEXT]

        options = _strings(item.get("options"))

        if options:
            need["options"] = options

        if need["what"]:
            found.append(need)

    return found[:MAX_ITEMS]


def _facts(value: object) -> list[dict]:
    """Keyed values behind the findings, each naming the marker it belongs to."""
    found: list[dict] = []

    for item in value if isinstance(value, list) else []:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("key"), str)
            or not item["key"].strip()
            or item.get("value") is None
            or not isinstance(item.get("cite"), (str, int))
        ):
            continue

        fact = {name: item[name] for name in _FACT_FIELDS if item.get(name) is not None}
        fact["key"] = item["key"].strip().lower()
        fact["cite"] = str(item["cite"])
        found.append(fact)

    return found[: MAX_ITEMS * 4]


# ---------------------------------------------------------------------------
# Accepting a checked reply
# ---------------------------------------------------------------------------


def known(session_id: str) -> frozenset[str]:
    """Ids of the findings held for this question."""
    return frozenset(state.findings.get(session_id) or {})


def said(session_id: str) -> dict[str, str]:
    """What each finding's agent wrote for it, by finding id."""
    store = state.findings.get(session_id) or {}
    return {finding_id: finding.text for finding_id, finding in store.items()}


def cites(text: str) -> bool:
    """Whether a reply is the citation JSON."""
    return _cited(text) is not None


def cited(text: str) -> dict | None:
    """The reply as the citation JSON, or None when it is not."""
    return _cited(text)


def accept(
    session_id: str,
    specialist: str,
    reply: Reply,
    text: str,
    verdict: Answer,
    *,
    background: bool = False,
    supported: support.Support | None = None,
    facts_under: facts.FactsUnder | None = None,
) -> dict:
    """Keep each usable citation as a finding and return what the router is told.

    ``text`` passed the citation check as ``verdict``. The returned ``result`` is
    that reply with its markers renamed to finding ids. ``background`` says the
    reply is about reference material, which has no citation to keep.
    ``supported`` is what the judge said of its quotes; a kept finding carries
    its verdict. ``facts_under`` finds the ledger facts behind a quote: with it,
    the router is told what the new findings disagree with (``disagreements``).
    """
    result: dict = {"status": "ok", "name": f"consult_{specialist}", "result": text}
    parsed = _cited(text)

    if parsed is not None and session_id in state.pending:
        _keep(session_id, specialist, reply, parsed, verdict, result, supported)
        kept = [item["id"] for item in result.get("findings") or []]
        said = disagreements(session_id, facts_under, kept) if kept else []

        if said:
            result["disagreements"] = said
    elif parsed is None and background:
        result["background"] = True
    elif parsed is None:
        # What it lists as missing is passed on. Prose about the patient is not,
        # since the router could only repeat it without a citation.
        result["result"] = NOTHING_CITED

    if reply.abstentions:
        result["abstentions"] = reply.abstentions

    if reply.needs:
        result["needs"] = reply.needs

    return result


def _cited(text: str) -> dict | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None

    if (
        isinstance(parsed, dict)
        and isinstance(parsed.get("response"), str)
        and isinstance(parsed.get("citations"), list)
    ):
        return parsed

    return None


def _keep(
    session_id: str,
    specialist: str,
    reply: Reply,
    parsed: dict,
    verdict: Answer,
    result: dict,
    supported: support.Support | None = None,
) -> None:
    store = state.findings.setdefault(session_id, {})
    taken = sum(1 for item in store.values() if item.specialist == specialist)
    files = {path_key(item["web_path"]): item for item in case.files()}
    renamed: dict[str, str] = {}
    kept: list[dict] = []

    for citation in parsed["citations"]:
        problem = verdict.problem_of(citation, parsed["response"])

        if problem:
            log(
                "agent",
                f"session={short_session(session_id)} {specialist} citation "
                f"dropped: {problem}",
            )
            continue

        marker = str(citation.get("cite") or citation.get("id"))

        if marker in renamed:
            continue

        taken += 1
        renamed[marker] = f"{specialist}.{taken}"
        checked = _checked(citation, renamed[marker], specialist, verdict.calls, files)

        if supported is not None:
            # Judged under the reply's own marker, which the copy keeps as cite.
            support.stamp([checked], supported)

        kept.append(checked)

    response = MARKER.sub(
        lambda match: f"[cite:{renamed.get(match.group(1), match.group(1))}]",
        parsed["response"],
    )
    facts = [
        {
            **{k: v for k, v in fact.items() if k != "cite"},
            "finding": renamed[fact["cite"]],
        }
        for fact in reply.facts
        if fact["cite"] in renamed
    ]

    for citation in kept:
        store[citation["id"]] = Finding(
            id=citation["id"],
            specialist=specialist,
            text=_sentences(response, citation["id"]),
            citation=citation,
            facts=[fact for fact in facts if fact["finding"] == citation["id"]],
        )

    result["result"] = json.dumps(
        {"response": response, "citations": [_slim(item) for item in kept]},
        ensure_ascii=False,
    )
    result["findings"] = [
        {
            "id": item["id"],
            "text": store[item["id"]].text,
            "kind": item.get("kind"),
            "file": item.get("file"),
            "agent": item.get("agent"),
        }
        for item in kept
    ]

    if facts:
        result["facts"] = facts


def _checked(
    citation: dict,
    finding_id: str,
    specialist: str,
    calls: dict[str, dict],
    files: dict[str, dict],
) -> dict:
    """The citation as the page will get it: filled in, named, and stamped."""
    checked = copy.deepcopy(citation)
    handle = checked.get("cite")
    call = calls.get(handle) if isinstance(handle, str) else None
    modality = ""

    if isinstance(call, dict):
        Contract.apply(checked, call, calls)
        modality = str(call.get("modality") or "")
    else:
        ref = files.get(path_key(checked.get("web_path")))

        if ref:
            checked["web_path"] = ref["web_path"]
            modality = str(ref.get("modality") or "")

        preview = checked.pop("preview", None)

        if not checked.get("dicom") and isinstance(preview, dict):
            record = _dicom_record(str(checked.get("web_path") or ""), preview)

            if record:
                checked["dicom"] = record

    checked["id"] = finding_id
    checked["finding"] = finding_id

    if not checked.get("kind"):
        checked["kind"] = schema.kind_for(call) or "file"

    if not checked.get("agent") and not checked.get("dicom"):
        agent = case._AGENT_BY_MODALITY.get(modality)

        if agent:
            checked["agent"] = agent

    checked["basis"] = Contract.basis(checked, call, specialist)
    return checked


def _dicom_record(web_path: str, preview: dict) -> dict | None:
    """The DICOM slice record a fetched preview gets, built from a specialist's."""
    if not web_path:
        return None

    entry: dict = {"web_path": web_path}

    for name in ("slice_index", "n_slices", "window", "roi"):
        if preview.get(name) is not None:
            entry[name] = preview[name]

    if preview.get("overlay"):
        entry["overlay"] = True

    return {"previews": [entry]}


def _sentences(response: str, finding_id: str) -> str:
    """The sentences of a reply that carry this finding's marker."""
    marker = f"[cite:{finding_id}]"
    found = [part for part in _SENTENCE_END.split(response) if marker in part]
    return " ".join(found).strip()[:MAX_TEXT]


def _slim(citation: dict) -> dict:
    """What the router needs to know about a finding. The rest stays here."""
    slim = {
        name: citation[name]
        for name in ("id", "kind", "file", "web_path", "agent")
        if citation.get(name)
    }
    slim["summary"] = str(citation.get("summary") or "")[:MAX_SUMMARY]
    return slim


# ---------------------------------------------------------------------------
# The router's reply
# ---------------------------------------------------------------------------


def splice(session_id: str, text: str) -> str:
    """Put the checked citation behind every finding the reply cites.

    The reply may be the citation JSON or plain text with markers. A citation the
    router sent for a finding is dropped: only the server's copy is shown. A
    reply that cites no finding comes back as it was, apart from fields only the
    server may set.
    """
    store = state.findings.get(session_id) or {}
    parsed = _response_object(text)
    response = parsed["response"] if parsed is not None else text
    sent = parsed.get("citations") if parsed is not None else None
    citations = sent if isinstance(sent, list) else []
    forged = False

    for item in citations:
        if isinstance(item, dict) and ("finding" in item or "basis" in item):
            item.pop("finding", None)
            item.pop("basis", None)
            forged = True

    # A finding named only in a disagreement needs its citation too.
    named = [*MARKER.findall(response), *_disputed(parsed)]
    used = [name for name in dict.fromkeys(named) if name in store]

    if not used:
        return json.dumps(parsed, ensure_ascii=False) if forged else text

    own = [
        item
        for item in citations
        if not (
            isinstance(item, dict)
            and (item.get("id") in store or item.get("cite") in store)
        )
    ]
    merged = dict(parsed) if parsed is not None else {}
    merged["response"] = response
    merged["citations"] = own + [copy.deepcopy(store[name].citation) for name in used]
    return json.dumps(merged, ensure_ascii=False)


STITCHED_INTRO = (
    "The agent could not write an answer whose citations all held up, so these "
    "are the checked findings, as the agents gave them:"
)


def stitched(session_id: str) -> str | None:
    """An answer made of the question's checked findings, or None if it has none.

    Used when the router's own answer was refused every time. Each finding's
    sentences were checked when its agent answered, so they are shown as they
    were, each once, with a marker only for a finding that is held.
    """
    store = state.findings.get(session_id) or {}
    sentences: list[str] = []

    for finding in store.values():
        for sentence in _SENTENCE_END.split(finding.text):
            kept = _keep_held_markers(sentence, store).strip()

            if kept and MARKER.search(kept) and kept not in sentences:
                sentences.append(kept)

    if not sentences:
        return None

    response = STITCHED_INTRO + "\n\n" + "\n".join(f"- {item}" for item in sentences)
    return splice(session_id, json.dumps({"response": response, "citations": []}))


def _keep_held_markers(text: str, store: dict[str, Finding]) -> str:
    """The text without markers that name no held finding, such as a dropped read."""
    return re.sub(
        r"\s*\[cite:([^\]]+)\]",
        lambda match: match.group(0) if match.group(1) in store else "",
        text,
    )


def _disputed(parsed: dict | None) -> list[str]:
    """The citations a reply's disagreements name, before anything is checked."""
    items = parsed.get("discrepancies") if parsed is not None else None
    found: list[str] = []

    for item in items if isinstance(items, list) else []:
        values = item.get("values") if isinstance(item, dict) else None

        for value in values if isinstance(values, list) else []:
            if isinstance(value, dict) and isinstance(value.get("cite"), str):
                found.append(value["cite"])

    return found


def _response_object(text: str) -> dict | None:
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return None

    if isinstance(parsed, dict) and isinstance(parsed.get("response"), str):
        return parsed

    return None


# ---------------------------------------------------------------------------
# What the sources disagree on, found by the server
# ---------------------------------------------------------------------------


def _held_citations(session_id: str) -> list[dict]:
    store = state.findings.get(session_id) or {}
    return [finding.citation for finding in store.values()]


def _own_citations(session_id: str, citations: list) -> list[dict]:
    """The router's own citations, filled in from their reads as the page gets them.

    A finding's copy is left out: the store holds the one that was checked.
    """
    store = state.findings.get(session_id) or {}
    calls = state.calls.get(session_id) or {}
    found: list[dict] = []

    for item in citations:
        if not isinstance(item, dict) or "finding" in item:
            continue

        token = item.get("cite")

        if token in store or not isinstance(token, str):
            continue

        call = calls.get(token)

        if isinstance(call, dict):
            filled = copy.deepcopy(item)
            Contract.apply(filled, call, calls)
            found.append(filled)

    return found


def disagreements(
    session_id: str, facts_under: facts.FactsUnder | None, ids: list[str]
) -> list[dict]:
    """What the held findings disagree on that involves one of ``ids``.

    The router is told this with an agent's findings, so it can say in its answer
    which value it prefers and why.
    """
    wanted = set(ids)
    found = facts.from_citations(_held_citations(session_id), facts_under)
    return [
        {
            "attribute": item["attribute"],
            "values": [
                {"value": value["value"], "cite": value["cite"]}
                for value in item["values"]
            ],
            "preferred": item["preferred"],
            "rationale": item["rationale"],
        }
        for item in found.discrepancies()
        if wanted & {value["cite"] for value in item["values"]}
    ]


def with_disagreements(
    session_id: str, text: str, facts_under: facts.FactsUnder | None
) -> str:
    """The answer with what its sources disagree on, as the server found it.

    Compared are the facts behind every checked citation of the question: the
    agents' findings, cited or not, and the router's own reads. A disagreement on
    an attribute the router already gave is left as the router gave it. One
    naming a finding the answer does not cite brings that finding's citation,
    so the page can open each side.
    """
    parsed = _response_object(text)

    if parsed is None or not isinstance(parsed.get("citations"), list):
        return text

    sent = parsed.get("discrepancies")
    own = (
        [item for item in sent if isinstance(item, dict)]
        if isinstance(sent, list)
        else []
    )

    # Only the server's own carry it: the page keeps their sides as they are.
    for item in own:
        item.pop("by", None)

    given = {facts.canonical_key(str(item.get("attribute") or "")) for item in own}
    compared = _held_citations(session_id) + _own_citations(
        session_id, parsed["citations"]
    )
    added = [
        {**item, "by": "server"}
        for item in facts.from_citations(compared, facts_under).discrepancies()
        if item["attribute"] not in given
    ]

    if not added:
        return json.dumps(parsed, ensure_ascii=False) if own else text

    parsed["discrepancies"] = own + added
    return splice(session_id, json.dumps(parsed, ensure_ascii=False))


def finish_discrepancies(text: str) -> str:
    """The delivered answer with its disagreements as the page draws them.

    They were checked with the answer (``core.verifier.discrepancies``). The server
    adds the file each value is from and the sides the values fall into.
    """
    parsed = _response_object(text)

    if parsed is None or "discrepancies" not in parsed:
        return text

    citations = parsed.get("citations")
    shown = discrepancies.finished(
        parsed.pop("discrepancies"), citations if isinstance(citations, list) else []
    )

    if shown:
        parsed["discrepancies"] = shown

    return json.dumps(parsed, ensure_ascii=False)
