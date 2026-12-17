"""The case timeline the page draws above the chat."""

from __future__ import annotations

from types import SimpleNamespace

from meddataos.server import timeline


def test_an_imaging_event_lists_every_series_of_its_study():
    def series(path: str, modality: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=f"dicom:{path}",
            path=path,
            meta={"StudyDate": "20060108", "Modality": modality},
        )

    events = timeline._imaging_events(
        [
            series("study/2-axial", "CT"),
            series("study/3-coronal", "CT"),
            series("study/1-rtstruct", "RTSTRUCT"),
        ]
    )
    ct = next(event for event in events if event["label"].startswith("CT"))

    assert ct["date"] == "2006-01-08"
    assert ct["label"] == "CT · 2 series"
    # A citation of the second series has to find this event too.
    assert len(ct["paths"]) == 2
    assert ct["web_path"] == ct["paths"][0]
