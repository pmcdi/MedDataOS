"""A documented death is in every answer about the patient's state.

An answer about current status, the outcome or the whole course can be right and
still leave out that the patient has died. When the question is of that kind, the
notes ledger documents a death, and a cited answer does not mention one, the
server reads the passage itself and adds a sentence citing it. The read is
recorded like any other, so the page shows the quote and the server checks it.

A question about one lab value, a dose or a series is answered as asked: the
death is not what it is about.
"""

from __future__ import annotations

import json
import re
from typing import Any

from meddataos.core.verifier import Contract
from meddataos.harness.ledger import DECEASED
from meddataos.server import findings
from meddataos.server.case import case
from meddataos.server.state import state

SENTENCE = "The notes document that the patient has died"

# Questions whose answer would mislead without a documented death: the patient's
# state now or at the end, how things turned out, or the case as a whole.
STATUS_QUESTION = re.compile(
    r"\b("
    r"status|alive|living|surviv\w*|die|died|dead|death|deceased|passed away"
    r"|outcomes?|prognos\w*|current\w*|now|today|latest"
    r"|last (?:follow[- ]?up|visit|contact|note|seen)|follow[- ]?up"
    r"|how is (?:the patient|he|she|they) doing"
    r"|summar\w*|overview|synopsis|hand-?off|tumou?r board|course|timeline"
    r"|everything"
    r")\b",
    re.I,
)


def asks_about_status(question: str) -> bool:
    """Whether a question is about the patient's state, outcome or whole course."""
    return bool(STATUS_QUESTION.search(question))


def with_death(text: str, session_id: str, deaths: list[Any], question: str) -> str:
    """The answer with the documented death added, when it leaves it out.

    ``deaths`` are the ledger's facts of a death, most reliable first. Only an
    answer to a question about the patient's state gets it (``asks_about_status``).
    A plain answer (a greeting, background) is left alone: it says nothing about
    the patient. So is one that already mentions a death.
    """
    if not deaths or not asks_about_status(question):
        return text

    parsed = findings.cited(text)

    if parsed is None or DECEASED.search(parsed["response"]):
        return text

    for fact in deaths:
        cited = _cite(fact, session_id)

        if cited is not None:
            break
    else:
        return text

    token, citation = cited
    response = parsed["response"].rstrip()
    # After a list, as the fallback answer is, the sentence gets its own line.
    joiner = "\n\n" if "\n" in response else " "
    parsed["response"] = f"{response}{joiner}{SENTENCE} [cite:{token}]."
    parsed["citations"].append(citation)
    return json.dumps(parsed, ensure_ascii=False)


def _cite(fact: Any, session_id: str) -> tuple[str, dict] | None:
    """Read the fact's passage and cite it, or None when it cannot be read back."""
    result = case.run(
        "fetch",
        {
            "resource_id": fact.note_id,
            "view": "span",
            "start": fact.char_start,
            "end": fact.char_end,
        },
        session_id,
        by="server",
    )
    token = result.get("cite")
    call = state.calls.get(session_id, {}).get(token) if token else None

    if result.get("status") != "ok" or not isinstance(call, dict):
        return None

    citation = {
        "kind": "note",
        "cite": token,
        "summary": "The notes document the patient's death.",
        "evidence": [{"claim": "The patient has died.", "quote": fact.quote}],
    }

    # The ledger's offsets may be stale: cite only a quote the read returned.
    if not Contract._quotes_found(citation, call):
        return None

    return str(token), citation
