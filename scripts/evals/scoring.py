r"""Score one delivered answer against one eval question.

A question comes from ``evals/questions/<area>.json``:

    {
      "id": "tab-meld",
      "patient_id": "SYN-EVAL-01",
      "type": "score",
      "question": "What was the MELD score on 2020-07-22?",
      "expect": [["re:\\b17\\b"]],
      "expect_number": {"min": 1.9, "max": 2.7, "units": ["ml", "cm3"]},
      "expect_conflict": "tumor.size_cm",
      "expect_abstain": false
    }

``expect`` is a list of groups; each group is a list of alternatives, and every
group needs one alternative in the response. An alternative is a lowercase
substring, ``re:<regex>``, or ``date:YYYY-MM-DD`` (matched in the usual spellings).

The answer is what the server delivered: a JSON ``{"response", "citations"}``,
or plain text when nothing was cited.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

MONTH_NAMES = (
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
)

# Wording that says the files do not hold the answer. The final answer has no
# abstention field, so this is the only signal at the server's edge.
ABSTENTION_PHRASES = (
    "not documented",
    "not recorded",
    "not reported",
    "not available",
    "not found",
    "no record",
    "does not contain",
    "do not contain",
    "doesn't contain",
    "don't contain",
    "does not include",
    "do not include",
    "is not in the",
    "are not in the",
    "no mention",
    "not mentioned",
    "cannot be determined",
    "can't be determined",
    "unable to find",
    "could not find",
)

# Numbers written with thousands separators or a unicode minus still count.
NUMBER_PATTERN = re.compile(r"[-−]?\d[\d,]*(?:\.\d+)?")


@dataclass
class ParsedAnswer:
    """The response text and citations of one delivered answer."""

    response: str
    citations: list[dict[str, Any]] = field(default_factory=list)
    is_json: bool = False
    discrepancies: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Checks:
    """What each kind of expectation found. None means the question did not ask."""

    terms: bool | None = None
    missing_terms: list[list[str]] = field(default_factory=list)
    number: bool | None = None
    conflict: bool | None = None
    evidence: bool | None = None
    abstained: bool = False
    cited: bool = False


def load_questions(path: Path) -> list[dict[str, Any]]:
    """Every question in a folder of JSON files or a single JSON file."""
    questions = []
    files = [path] if path.is_file() else sorted(path.glob("*.json"))

    for file_path in files:
        default_area = (
            file_path.parent.name if file_path.stem == "questions" else file_path.stem
        )
        for item in json.loads(file_path.read_text()):
            questions.append({"area": item.get("area") or default_area, **item})

    return questions


def parse_answer(content: str) -> ParsedAnswer:
    """The response text, citations and disagreements of a delivered answer."""
    text = content.strip()

    # A fenced reply is unwrapped the same way the server does for display.
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if text.endswith("```"):
            text = text[: text.rfind("```")].strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return ParsedAnswer(response=text)

    if not isinstance(parsed, dict):
        return ParsedAnswer(response=text)

    response = str(parsed.get("response") or parsed.get("message") or "")
    citations = [
        item for item in parsed.get("citations") or [] if isinstance(item, dict)
    ]
    discrepancies = [
        item for item in parsed.get("discrepancies") or [] if isinstance(item, dict)
    ]
    return ParsedAnswer(
        response=response,
        citations=citations,
        is_json=True,
        discrepancies=discrepancies,
    )


def date_spellings(iso_date: str) -> list[str]:
    """Common ways an answer writes one date, lowercase."""
    day = date.fromisoformat(iso_date)
    month = MONTH_NAMES[day.month - 1]
    short_month = month[:3]

    return [
        day.isoformat(),
        day.strftime("%Y/%m/%d"),
        f"{month} {day.day}, {day.year}",
        f"{month} {day.day} {day.year}",
        f"{short_month} {day.day}, {day.year}",
        f"{short_month} {day.day} {day.year}",
        f"{day.day} {month} {day.year}",
        f"{day.day} {short_month} {day.year}",
    ]


def term_matches(expected: str, text: str) -> bool:
    """One alternative against lowercase response text."""
    if expected.startswith("re:"):
        return re.search(expected[3:], text) is not None

    if expected.startswith("date:"):
        return any(spelling in text for spelling in date_spellings(expected[5:]))

    return expected.lower() in text


def number_matches(spec: dict[str, Any], text: str) -> bool:
    """Whether a number in range is written next to one of the expected units."""
    units = [unit.lower() for unit in spec.get("units") or []]

    for match in NUMBER_PATTERN.finditer(text):
        number = float(match.group().replace(",", "").replace("−", "-"))
        if not spec["min"] <= number <= spec["max"]:
            continue

        # A unit must follow within a few characters, so "2.1 mL" counts but
        # a "2" from a date or a series number does not.
        following = text[match.end() : match.end() + 6].strip()
        if not units or any(following.startswith(unit) for unit in units):
            return True

    return False


def looks_like_abstention(response: str) -> bool:
    """Whether the response says the files do not hold the answer."""
    lowered = response.lower()
    return any(phrase in lowered for phrase in ABSTENTION_PHRASES)


def check(item: dict[str, Any], answer: ParsedAnswer) -> Checks:
    """Run every expectation the question carries."""
    text = answer.response.lower()
    checks = Checks(
        abstained=looks_like_abstention(answer.response), cited=bool(answer.citations)
    )

    groups = item.get("expect") or []
    if groups:
        checks.missing_terms = [
            alternatives
            for alternatives in groups
            if not any(term_matches(alternative, text) for alternative in alternatives)
        ]
        checks.terms = not checks.missing_terms

    if item.get("expect_number"):
        checks.number = number_matches(item["expect_number"], text)

    if item.get("expect_conflict"):
        checks.conflict = item["expect_conflict"] in conflict_attributes(answer)

    if item.get("expect_evidence"):
        aligned = evidence_alignment(item, answer)
        checks.evidence = bool(aligned and aligned["passed"])

    return checks


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _content_words(text: str) -> set[str]:
    return {
        tok for tok in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(tok) >= 2
    }


def _extract_cited_spans(answer: ParsedAnswer) -> list[dict[str, Any]]:
    """All cited note evidence spans (quote + optional server-stamped char offsets)."""
    spans: list[dict[str, Any]] = []
    for citation in answer.citations:
        evidence = citation.get("evidence")
        if isinstance(evidence, list):
            for ev in evidence:
                if not isinstance(ev, dict):
                    continue
                quote = str(ev.get("quote") or "").strip()
                start = ev.get("start")
                end = ev.get("end")
                if quote or (isinstance(start, int) and isinstance(end, int)):
                    spans.append({"quote": quote, "start": start, "end": end})
        elif citation.get("quote"):
            spans.append(
                {
                    "quote": str(citation["quote"]).strip(),
                    "start": citation.get("start"),
                    "end": citation.get("end"),
                }
            )
    return spans


def evidence_alignment(
    item: dict[str, Any], answer: ParsedAnswer
) -> dict[str, Any] | None:
    """Score delivered note citations against gold sentences (ArchEHR-QA).

    Aligns each cited evidence item to gold sentence IDs using exact server-stamped
    character intervals when available, falling back to normalized substring or token
    containment overlap on the verbatim quote.
    """
    spec = item.get("expect_evidence")
    if not isinstance(spec, dict):
        return None

    sentences = [
        s for s in (spec.get("sentences") or []) if isinstance(s, dict) and s.get("id")
    ]
    if not sentences:
        # Support compact spec with only essential/supplementary lists
        sentences = [
            {**s, "relevance": "essential"}
            for s in (spec.get("essential") or [])
            if isinstance(s, dict)
        ] + [
            {**s, "relevance": "supplementary"}
            for s in (spec.get("supplementary") or [])
            if isinstance(s, dict)
        ]
    if not sentences:
        return None

    essential_ids = {
        str(s["id"]) for s in sentences if s.get("relevance") == "essential"
    }
    relevant_ids = {
        str(s["id"])
        for s in sentences
        if s.get("relevance") in {"essential", "supplementary"}
    }

    cited_spans = _extract_cited_spans(answer)
    matched_ids: set[str] = set()

    for span in cited_spans:
        start, end = span.get("start"), span.get("end")
        used_offsets = False
        if isinstance(start, int) and isinstance(end, int) and end > start:
            for sent in sentences:
                s_start, s_end = sent.get("start"), sent.get("end")
                if (
                    isinstance(s_start, int)
                    and isinstance(s_end, int)
                    and min(end, s_end) - max(start, s_start) > 0
                ):
                    matched_ids.add(str(sent["id"]))
                    used_offsets = True

        if used_offsets:
            continue

        norm_q = _norm_ws(span.get("quote") or "")
        if len(norm_q) < 4:
            continue
        q_words = _content_words(norm_q)

        for sent in sentences:
            norm_s = _norm_ws(str(sent.get("text") or ""))
            if not norm_s:
                continue
            if norm_q in norm_s or norm_s in norm_q:
                matched_ids.add(str(sent["id"]))
                continue
            if q_words:
                s_words = _content_words(norm_s)
                if s_words:
                    overlap = len(q_words & s_words)
                    if overlap / min(len(q_words), len(s_words)) >= 0.5:
                        matched_ids.add(str(sent["id"]))

    ess_hit = len(matched_ids & essential_ids)
    rel_hit = len(matched_ids & relevant_ids)
    ess_total = len(essential_ids)
    cited_total = len(matched_ids)

    ess_recall = round(ess_hit / ess_total, 4) if ess_total else None
    ess_prec = round(ess_hit / cited_total, 4) if cited_total else 0.0
    rel_prec = round(rel_hit / cited_total, 4) if cited_total else 0.0
    ess_f1 = (
        round(2 * ess_prec * ess_recall / (ess_prec + ess_recall), 4)
        if ess_recall is not None and (ess_prec + ess_recall) > 0
        else (0.0 if ess_recall is not None else None)
    )

    passed = (ess_hit > 0) if ess_total > 0 else (rel_hit > 0)
    return {
        "cited_sentence_ids": sorted(matched_ids),
        "essential_ids": sorted(essential_ids),
        "essential_hit": ess_hit,
        "essential_total": ess_total,
        "essential_recall": ess_recall,
        "essential_precision": ess_prec,
        "essential_f1": ess_f1,
        "relevant_hit": rel_hit,
        "relevant_precision": rel_prec,
        "passed": passed,
    }


def evidence_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate clinician-annotated sentence evidence alignment across scored rows."""
    observed = [
        row["evidence"]
        for row in rows
        if isinstance(row.get("evidence"), dict)
    ]
    if not observed:
        return {}

    tp_ess = sum(int(ev.get("essential_hit") or 0) for ev in observed)
    total_ess = sum(int(ev.get("essential_total") or 0) for ev in observed)
    tp_rel = sum(int(ev.get("relevant_hit") or 0) for ev in observed)
    total_cited = sum(len(ev.get("cited_sentence_ids") or []) for ev in observed)
    any_ess_hits = sum(1 for ev in observed if ev.get("passed"))

    recalls = [
        float(ev["essential_recall"])
        for ev in observed
        if ev.get("essential_recall") is not None
    ]
    rel_precs = [float(ev.get("relevant_precision") or 0.0) for ev in observed]
    f1s = [
        float(ev["essential_f1"])
        for ev in observed
        if ev.get("essential_f1") is not None
    ]

    micro_ess = _prf(tp_ess, max(0, total_cited - tp_ess), max(0, total_ess - tp_ess))
    return {
        "observed": len(observed),
        "any_essential_hit_rate": round(any_ess_hits / len(observed), 4),
        "macro_essential_recall": (
            round(sum(recalls) / len(recalls), 4) if recalls else None
        ),
        "macro_relevant_precision": round(sum(rel_precs) / len(rel_precs), 4),
        "macro_essential_f1": round(sum(f1s) / len(f1s), 4) if f1s else None,
        "micro_essential": micro_ess,
        "micro_relevant_precision": (
            round(tp_rel / total_cited, 4) if total_cited else 0.0
        ),
    }


def conflict_attributes(answer: ParsedAnswer) -> set[str]:
    """Attributes the answer flags as disagreeing.

    Two notes disagree in a note citation's ``conflicts``, and other sources in the
    answer's own ``discrepancies``. The answer is right either way.
    """
    attributes = {
        str(item["attribute"]) for item in answer.discrepancies if item.get("attribute")
    }

    for citation in answer.citations:
        for conflict in citation.get("conflicts") or []:
            if isinstance(conflict, dict) and conflict.get("attribute"):
                attributes.add(str(conflict["attribute"]))

    return attributes


def verdict(item: dict[str, Any], checks: Checks) -> bool:
    """Whether the answer is correct for this question.

    Grounding is not part of the verdict: ``checks.cited`` is counted on its own in
    the summary, so a regression shows as wrong answers or as uncited ones, never
    as one blended number.
    """
    # An abstention may still cite the files it searched; only the wording counts.
    if item.get("expect_abstain"):
        return checks.abstained

    # Every expectation the question carries must hold. None means it was not asked,
    # and a question with no expectation at all is refused by the question tests.
    asked = [checks.terms, checks.number, checks.conflict, checks.evidence]
    return all(result for result in asked if result is not None)


def classify_refusal(problem: str) -> str:
    """Bucket a verifier refusal reason into a coarse paper-reporting taxonomy."""
    lowered = (problem or "").lower()

    if "unit" in lowered and ("gives" in lowered or "returned" in lowered):
        return "unit_mismatch"
    if (
        "no call it cites returned" in lowered
        or "nothing it cites holds" in lowered
        or "not in the quotes" in lowered
    ):
        return "mental_math"
    if (
        "quote is not in" in lowered
        or "quotes the whole note" in lowered
        or "evidence needs a quote" in lowered
    ):
        return "quote_mismatch"
    if (
        "does not support" in lowered
        or "do not support" in lowered
        or "not supported by" in lowered
    ):
        return "quote_unsupported"
    if "cell:" in lowered or "is not a row" in lowered or "is not a point" in lowered:
        return "wrong_cell"
    if (
        "derived" in lowered
        or "result.value" in lowered
        or "not a value its call returned" in lowered
    ):
        return "derived_value"
    if "discrepanc" in lowered or "disagree" in lowered:
        return "discrepancy"
    if (
        "plain text" in lowered
        or "no [cite:" in lowered
        or "cites nothing" in lowered
        or "not a tool result" in lowered
        or "not an opened file" in lowered
    ):
        return "uncited"
    if (
        "json" in lowered
        or "side by side" in lowered
        or "stands alone" in lowered
        or "marker" in lowered
    ):
        return "marker_or_format"
    return "other"


def citation_basis_counts(citations: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Count citations by verification status (checked) and evidence type."""
    checked: dict[str, int] = {}
    types: dict[str, int] = {}

    for item in citations:
        basis = item.get("basis")
        if not isinstance(basis, dict):
            continue
        c_key = str(basis.get("checked") or "unknown")
        t_key = str(basis.get("type") or "unknown")
        checked[c_key] = checked.get(c_key, 0) + 1
        types[t_key] = types.get(t_key, 0) + 1

    return {"checked": checked, "type": types}


def _prf(tp: int, fp: int, fn: int) -> dict[str, Any]:
    precision = round(tp / (tp + fp), 4) if (tp + fp) else None
    recall = round(tp / (tp + fn), 4) if (tp + fn) else None
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if precision is not None and recall is not None and (precision + recall) > 0
        else (0.0 if precision is not None and recall is not None else None)
    )
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
    }


def abstention_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Selective abstention precision, recall, and F1 across scored rows."""
    tp = fp = fn = 0
    for row in rows:
        checks = row.get("checks")
        if not isinstance(checks, dict):
            continue
        expected = bool(row.get("expect_abstain"))
        predicted = bool(checks.get("abstained"))
        if expected and predicted:
            tp += 1
        elif not expected and predicted:
            fp += 1
        elif expected and not predicted:
            fn += 1
    return _prf(tp, fp, fn)


def conflict_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Conflict flagging precision, recall, and F1 across scored rows."""
    tp = fp = fn = 0
    for row in rows:
        checks = row.get("checks")
        if not isinstance(checks, dict):
            continue
        expected = bool(row.get("expect_conflict"))
        flagged = bool(row.get("discrepancies")) or bool(checks.get("conflict"))
        if expected:
            if checks.get("conflict"):
                tp += 1
            else:
                fn += 1
        elif row.get("type") == "clean-control" and flagged:
            fp += 1
    return _prf(tp, fp, fn)


def verifier_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate verifier intervention telemetry across evaluated rows."""
    observed = [row for row in rows if "attempts" in row]
    if not observed:
        return {}

    total = len(observed)
    rejected_first = sum(1 for row in observed if row.get("first_attempt_rejected"))
    recovered = sum(
        1
        for row in observed
        if row.get("first_attempt_rejected") and row.get("outcome") == "success"
    )
    outcomes: dict[str, int] = {}
    categories: dict[str, int] = {}
    basis_checked: dict[str, int] = {}
    basis_type: dict[str, int] = {}
    verify_off_violations = 0

    for row in observed:
        out = str(row.get("outcome") or "unknown")
        outcomes[out] = outcomes.get(out, 0) + 1
        for ref in row.get("refusals") or []:
            cat = classify_refusal(str(ref.get("problem") or ""))
            categories[cat] = categories.get(cat, 0) + 1
        for warn in row.get("warnings") or []:
            if isinstance(warn, dict) and warn.get("check") == "verify_off":
                verify_off_violations += 1
        basis = row.get("citation_basis") or {}
        for k, v in (basis.get("checked") or {}).items():
            basis_checked[k] = basis_checked.get(k, 0) + int(v)
        for k, v in (basis.get("type") or {}).items():
            basis_type[k] = basis_type.get(k, 0) + int(v)

    mean_attempts = round(
        sum(int(row.get("attempts") or 1) for row in observed) / total, 2
    )
    return {
        "observed": total,
        "first_attempt_rejected": rejected_first,
        "first_attempt_rejection_rate": round(rejected_first / total, 4),
        "recovered_after_refusal": recovered,
        "mean_attempts": mean_attempts,
        "outcomes": outcomes,
        "refusal_categories": dict(sorted(categories.items())),
        "verify_off_violations": verify_off_violations,
        "citation_basis": {"checked": basis_checked, "type": basis_type},
    }
