"""Patient folders sent from a browser, kept aside until every file has arrived.

A browser sends a folder one file at a time. The files go to a hidden staging
folder beside the finished ones and are renamed into place at the end, so a case
server never opens half a patient.
"""

from __future__ import annotations

import re
import shutil
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from meddataos.server.project import Patient, PatientError, Project

# Beside the finished uploads, so the final rename stays on one disk and happens
# in one step.
STAGING = ".incoming"

# An upload whose browser went away is dropped after this long without a file.
IDLE_SECONDS = 3600

# The name becomes a folder, a URL and a log file name.
PATIENT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}")


@dataclass
class Upload:
    """One patient folder on its way in."""

    name: str
    folder: Path
    # What the page calls the patient; the folder's name when the user gave none.
    shown: str
    files: set[str] = field(default_factory=set)
    size: int = 0
    touched: float = field(default_factory=time.monotonic)


def safe_parts(path: str) -> list[str]:
    """Split a path inside the patient folder, refusing one that could leave it."""
    parts = path.split("/")

    if any(part in ("", ".", "..") for part in parts) or re.search(r"[\\\x00]", path):
        raise PatientError(400, f"Not a usable file path: {path!r}")

    return parts


class Uploads:
    """The uploads in progress for one project."""

    def __init__(self, project: Project, max_bytes: int) -> None:
        """Clear what an earlier run left unfinished; its browsers are gone."""
        self.project = project
        self.folder = project.data / "uploads"
        self.max_bytes = max_bytes
        self.staging = self.folder / STAGING
        self.open: dict[str, Upload] = {}
        shutil.rmtree(self.staging, ignore_errors=True)

    def begin(self, name: str, shown: str | None = None) -> str:
        """Start the upload of the folder ``name`` and return the upload's id.

        ``shown`` is the user's name for the patient. It is checked now, so a taken
        one is refused before the files are sent and not after.
        """
        self._drop_idle()

        if not PATIENT_NAME.fullmatch(name) or name != name.strip(" ."):
            raise PatientError(
                400,
                f"Rename the folder {name!r}: use letters, digits, spaces, "
                "dots, dashes and underscores",
            )

        if shown is not None:
            shown = self.project.check_name(shown, self.folder / name)

        upload_id = uuid4().hex
        folder = self.staging / upload_id
        folder.mkdir(parents=True)
        self.open[upload_id] = Upload(name=name, folder=folder, shown=shown or name)
        return upload_id

    async def add_file(
        self, upload_id: str, path: str, chunks: AsyncIterator[bytes]
    ) -> None:
        """Write one file as it arrives, so a large volume is never held in memory."""
        upload = self._get(upload_id)
        target = upload.folder.joinpath(*safe_parts(path))

        try:
            target.parent.mkdir(parents=True, exist_ok=True)

            with target.open("wb") as out:
                async for chunk in chunks:
                    upload.size += len(chunk)
                    upload.touched = time.monotonic()

                    if upload.size > self.max_bytes:
                        limit = self.max_bytes / 1024**3
                        raise PatientError(413, f"Larger than the {limit:g} GB limit")

                    out.write(chunk)
        except OSError as exc:
            raise PatientError(507, f"Could not save {path}: {exc.strerror}") from exc

        # Counted only once whole, so finish notices a file that was cut off.
        upload.files.add(path)

    def finish(self, upload_id: str, expected: int) -> Patient:
        """Add a complete upload to the project."""
        upload = self._get(upload_id)

        if not expected or len(upload.files) != expected:
            raise PatientError(
                400, f"{len(upload.files)} of {expected} files arrived; upload again"
            )

        # The folder's name becomes the patient's id, so it must be a free one.
        folder = self.folder / self.project.free_id(upload.name)

        if folder.exists():
            raise PatientError(409, f"There is already a folder {folder}")

        upload.folder.rename(folder)
        del self.open[upload_id]
        # Someone may have taken the name while the files were on their way.
        return self.project.add(
            folder, name=self.project.free_name(upload.shown, folder)
        )

    def cancel(self, upload_id: str) -> None:
        """Drop an upload and the files it sent."""
        upload = self.open.pop(upload_id, None)

        if upload:
            shutil.rmtree(upload.folder, ignore_errors=True)

    def _get(self, upload_id: str) -> Upload:
        if upload_id not in self.open:
            raise PatientError(404, "This upload is no longer open; start again")

        return self.open[upload_id]

    def _drop_idle(self) -> None:
        cutoff = time.monotonic() - IDLE_SECONDS

        for upload_id in [i for i, u in self.open.items() if u.touched < cutoff]:
            self.cancel(upload_id)
