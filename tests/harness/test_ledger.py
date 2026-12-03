"""The notes ledger as harness tools. A fixed ledger stands in for the model-built one."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from meddataos.harness.ledger import LedgerService
from meddataos.harness.notes.ledger import Ledger
from meddataos.harness.notes.schema import Fact
from meddataos.harness.tools import HarnessTools


def fact(
    fact_id: str, attribute: str, value: str, date: str, quote: str, start: int
) -> Fact:
    return Fact(
        fact_id=fact_id,
        category=attribute.split(".", 1)[0],
        attribute=attribute,
        value=value,
        unit="cm" if attribute.endswith("_cm") else None,
        normalized_value=None,
        event_date=date,
        date_kind="explicit",
        relative_time=None,
        assertion="present",
        source_type="radiology_final",
        note_id="note:rad",
        note_label="radiology",
        note_date=date,
        section=None,
        char_start=start,
        char_end=start + len(quote),
        quote=quote,
    )


LEDGER = Ledger(
    patient_id="P1",
    model="fixture",
    built_at="2026-11-18",
    facts=[
        fact("F1", "tumor.size_cm", "3.9", "2004-02-24", "mass measuring 3.9 cm", 10),
        fact(
            "F2",
            "social_history.smoking",
            "former smoker",
            "2005-12-15",
            "former smoker",
            40,
        ),
    ],
    timeline=[
        {"date": "2004-02-24", "label": "MRI liver", "date_kind": "explicit"},
        {"date": "2012-05-01", "label": "Recurrence", "date_kind": "inferred"},
    ],
    conflicts=[
        {"conflict_id": "C1", "attribute": "tumor.size_cm", "kind": "discordant"}
    ],
)
CASE = SimpleNamespace(report=SimpleNamespace(notes=["note:rad"]))


class StubReferences:
    sites: list = []


def built_service() -> LedgerService:
    service = LedgerService(build=lambda patient_id, case: LEDGER)
    service.start(CASE, "P1").join()
    return service


def test_facts_come_back_with_where_to_read_them():
    rows = built_service().query({"attribute": "tumor."})["facts"]

    assert rows == [
        {
            "fact_id": "F1",
            "attribute": "tumor.size_cm",
            "value": "3.9",
            "unit": "cm",
            "date": "2004-02-24",
            "date_kind": "explicit",
            "assertion": "present",
            "source_type": "radiology_final",
            "note_id": "note:rad",
            "note_label": "radiology",
            "quote": "mass measuring 3.9 cm",
            "start": 10,
            "end": 31,
        }
    ]


def test_the_timeline_filters_by_year_or_day():
    service = built_service()

    assert [
        event["label"] for event in service.timeline({"from_date": "2012"})["events"]
    ] == ["Recurrence"]
    assert [
        event["label"]
        for event in service.timeline({"to_date": "2004-02-24"})["events"]
    ] == ["MRI liver"]
    assert service.conflicts({})["conflicts"][0]["attribute"] == "tumor.size_cm"


def test_queries_wait_for_the_build_and_report_a_failure(tmp_path):
    release = threading.Event()

    def slow_build(patient_id, case):
        release.wait(5)
        return LEDGER

    service = LedgerService(build=slow_build)
    worker = service.start(CASE, "P1")
    tools = HarnessTools(
        skills_dir=tmp_path, references=StubReferences(), ledger=service
    )

    building = tools.run("ledger_query", {"text": "smoking"})
    release.set()
    worker.join()

    assert (
        building["status"] == "error"
        and "still being built (1 notes)" in building["message"]
    )
    assert (
        tools.run("ledger_query", {"text": "smoking"})["result"]["facts"][0]["fact_id"]
        == "F2"
    )

    def broken(patient_id, case):
        raise RuntimeError("model unreachable")

    failed = LedgerService(build=broken)
    failed.start(CASE, "P1").join()

    assert failed.status == "failed: model unreachable"


def test_the_ledger_tools_are_offered_only_for_a_case_with_notes(tmp_path):
    with_notes = HarnessTools(
        skills_dir=tmp_path, references=StubReferences(), ledger=built_service()
    )
    no_notes = LedgerService(build=lambda patient_id, case: LEDGER)
    no_notes.start(SimpleNamespace(report=SimpleNamespace(notes=[])), "P1")
    without = HarnessTools(
        skills_dir=tmp_path, references=StubReferences(), ledger=no_notes
    )

    assert {"ledger_query", "notes_timeline", "notes_conflicts"} <= with_notes.names
    assert not {"ledger_query", "notes_timeline", "notes_conflicts"} & without.names
    assert no_notes.status == "no notes"


def test_the_end_of_a_build_is_reported():
    reported = []
    service = LedgerService(
        build=lambda patient_id, case: LEDGER, on_done=reported.append
    )
    service.start(CASE, "P1").join()

    def broken(patient_id, case):
        raise RuntimeError("model unreachable")

    failing = LedgerService(build=broken, on_done=reported.append)
    failing.start(CASE, "P1").join()

    assert reported == ["ready (2 facts)", "failed: model unreachable"]


# ---------------------------------------------------------------------------
# A documented death, so no answer can imply the patient is alive.
# ---------------------------------------------------------------------------


def _death_fact(fact_id: str, attribute: str, value: str, quote: str, **changes) -> Fact:
    item = fact(fact_id, attribute, value, "2007-06-20", quote, 0)
    for name, change in changes.items():
        setattr(item, name, change)
    return item


def _service(*facts: Fact) -> LedgerService:
    service = LedgerService()
    service._ledger = Ledger(patient_id="P1", model="m", built_at="", facts=list(facts))
    service.status = "ready"
    return service


def test_a_documented_death_is_found():
    died = _death_fact("D1", "outcome.vital_status", "deceased", "The patient died")

    assert [item.fact_id for item in _service(died).deaths()] == ["D1"]


def test_a_date_of_death_counts_whatever_its_value():
    dated = _death_fact("D1", "outcome.date_of_death", "2007-06-20", "died 2007-06-20")

    assert [item.fact_id for item in _service(dated).deaths()] == ["D1"]


def test_being_alive_is_not_a_death_though_its_quote_says_death():
    alive = _death_fact(
        "A1", "outcome.vital_status", "alive", "alive, no evidence of death"
    )

    assert _service(alive).deaths() == []


def test_a_negated_or_possible_death_is_not_documented():
    negated = _death_fact(
        "N1", "outcome.death", "died", "did not die", assertion="negated"
    )
    possible = _death_fact(
        "P1", "outcome.death", "died", "may have died", assertion="possible"
    )

    assert _service(negated, possible).deaths() == []


def test_a_death_on_a_scanned_page_cannot_be_read_back():
    # fetch cannot read an OCR page, so the server could not cite it.
    scanned = _death_fact(
        "S1", "outcome.vital_status", "deceased", "died", note_id="note:1#ocr2"
    )

    assert _service(scanned).deaths() == []


def test_the_most_reliable_source_comes_first():
    phone = _death_fact(
        "D1", "outcome.vital_status", "died", "died", source_type="nursing_phone"
    )
    doctor = _death_fact(
        "D2", "outcome.vital_status", "died", "died", source_type="physician"
    )

    assert [item.fact_id for item in _service(phone, doctor).deaths()] == ["D2", "D1"]


def test_a_ledger_that_is_not_built_documents_nothing():
    service = LedgerService()
    service.status = "building"

    assert service.deaths() == []


# ---------------------------------------------------------------------------
# The facts inside a quote, so the server can compare them with other sources.
# ---------------------------------------------------------------------------


def test_the_facts_inside_a_passage_are_the_ones_whose_quote_overlaps_it():
    size = fact("T1", "tumor.size_cm", "3.87", "2011-03-18", "3.87 cm", 100)
    site = fact("T2", "tumor.location", "segment 4a", "2011-03-18", "segment 4a", 140)
    service = _service(size, site)

    assert [item.fact_id for item in service.facts_within("note:rad", 95, 104)] == ["T1"]
    assert [item.fact_id for item in service.facts_within("note:rad", 90, 160)] == [
        "T1",
        "T2",
    ]
    # Touching is not overlapping: the passage ends where the quote starts.
    assert service.facts_within("note:rad", 80, 100) == []


def test_a_passage_of_another_note_or_its_scan_holds_none_of_its_facts():
    size = fact("T1", "tumor.size_cm", "3.87", "2011-03-18", "3.87 cm", 100)
    scanned = _death_fact("S1", "tumor.size_cm", "3.9", "3.9 cm", note_id="note:rad#ocr1")
    service = _service(size, scanned)

    assert service.facts_within("note:other", 90, 120) == []
    assert [item.fact_id for item in service.facts_within("note:rad", 0, 200)] == ["T1"]


def test_a_ledger_that_is_not_built_has_no_facts_in_any_passage():
    service = LedgerService()
    service.status = "building"

    assert service.facts_within("note:rad", 0, 1000) == []
