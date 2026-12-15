"""A project: the patients added to MedDataOS from one folder, and what it keeps.

Everything lives in ``.meddataos/`` inside the project folder::

    patients.json      each patient's name and where their folder is
    patients/<id>/     chats, pins, audit runs, notes ledger, workspaces
    uploads/           patient folders sent from a browser
    logs/              one log per patient's server

A patient added by path stays where it is and is only read. Nothing is written in
a patient's folder: the model reads that folder, and would take a saved answer
for evidence.

A patient has an id and a name. The id comes from the folder, is their address on
the page and the folder of their chats, and never changes. The name is what the
page shows. It is the user's to change, and may be a real one, so it is kept out
of the case server and never reaches the model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DATA_FOLDER = ".meddataos"


MAX_NAME = 100


class PatientError(Exception):
    """A request about a patient that is refused, with the HTTP status for it."""

    def __init__(self, status: int, message: str, **details: str) -> None:
        """``details`` go to the page beside the message, such as a free name."""
        super().__init__(message)
        self.status = status
        self.details = details


@dataclass
class Patient:
    """One patient of the project."""

    id: str
    name: str
    folder: Path
    # Off the list, with the chats kept. The entry stays so that no later patient
    # is given this id and, with it, these chats.
    removed: bool = False


class Project:
    """The patients of one project folder."""

    def __init__(self, root: Path) -> None:
        """Open the project in ``root``, creating an empty one the first time."""
        self.root = root.expanduser().resolve()
        self.data = self.root / DATA_FOLDER
        # It holds patient data: closed to other users of the machine, and to git.
        self.data.mkdir(mode=0o700, parents=True, exist_ok=True)
        ignore = self.data / ".gitignore"

        if not ignore.exists():
            ignore.write_text("*\n")

        self._list = self.data / "patients.json"
        self._all: dict[str, Patient] = {}

        if self._list.exists():
            for row in json.loads(self._list.read_text()):
                patient = Patient(**{**row, "folder": Path(row["folder"])})
                self._all[patient.id] = patient

    @property
    def patients(self) -> dict[str, Patient]:
        """The patients on the list, by id."""
        return {id_: p for id_, p in self._all.items() if not p.removed}

    def add(
        self, folder: Path, name: str | None = None, restore: bool | None = None
    ) -> Patient:
        """Add the patient in ``folder``, where it is.

        Without a ``name`` a free one is made from the folder's. ``restore`` says
        what to do about a patient removed earlier with the same folder: bring
        them and their chats back, or start anew. Left out, the choice is refused
        back to the user.
        """
        folder = folder.resolve()

        if not folder.is_dir():
            raise PatientError(404, f"Not a folder: {folder}")

        if not folder.name or folder.name.startswith("."):
            raise PatientError(400, f"Not a patient's folder: {folder}")

        # The model would read the project's saved chats as part of the case.
        if self.data.is_relative_to(folder):
            raise PatientError(
                400, f"{folder} holds this project's own data; choose a folder in it"
            )

        same = [p for p in self._all.values() if p.folder == folder]
        listed = next((p for p in same if not p.removed), None)

        if listed:
            raise PatientError(409, f"This folder is already here, as {listed.name}")

        # The latest, when the folder was added and removed more than once.
        earlier = same[-1] if same else None

        if earlier and restore is None:
            raise PatientError(
                409,
                f"You removed this patient earlier, as {earlier.name}. "
                "Their chats were kept.",
                earlier=earlier.name,
            )

        name = self.check_name(name, folder) if name is not None else None

        if earlier and restore:
            patient = earlier
            patient.name = name or self.free_name(earlier.name, folder)
            patient.removed = False
        else:
            patient = Patient(
                id=self.free_id(folder.name),
                name=name or self.free_name(folder.name, folder),
                folder=folder,
            )

            # An empty store keeps the launcher from copying the earlier chats in.
            if earlier:
                (self.patient_data(patient.id) / "store").mkdir(parents=True)

        self._all[patient.id] = patient
        self._save()
        return patient

    def rename(self, id_: str, name: str) -> Patient:
        """Change the name shown for one patient."""
        patient = self._get(id_)
        patient.name = self.check_name(name, patient.folder, patient)
        self._save()
        return patient

    def remove(self, id_: str) -> Patient:
        """Take a patient off the list. Their folder and chats are left alone."""
        patient = self._get(id_)
        patient.removed = True
        self._save()
        return patient

    def free_id(self, wanted: str) -> str:
        """``wanted``, or the first of wanted-2, wanted-3... that was never used."""
        number, id_ = 1, wanted

        # A folder left by a patient no longer in the file still holds their chats.
        while id_ in self._all or self.patient_data(id_).exists():
            number += 1
            id_ = f"{wanted}-{number}"

        return id_

    def free_name(self, wanted: str, folder: Path) -> str:
        """``wanted`` when no one has it, else with the parent folder or a number."""
        if not self._taken(wanted):
            return wanted

        # Every uploaded patient has the same parent, which tells nobody apart.
        if folder.parent != self.data / "uploads":
            with_parent = f"{wanted} ({folder.parent.name})"

            if folder.parent.name and not self._taken(with_parent):
                return with_parent

        number = 2

        while self._taken(f"{wanted} ({number})"):
            number += 1

        return f"{wanted} ({number})"

    def _taken(self, name: str, by_other_than: Patient | None = None) -> bool:
        return any(
            patient.name.casefold() == name.casefold()
            for patient in self.patients.values()
            if patient is not by_other_than
        )

    def check_name(
        self, name: str, folder: Path, patient: Patient | None = None
    ) -> str:
        """Tidy a name the user typed, refusing one that is unusable or taken."""
        name = " ".join(name.split())

        if not name or len(name) > MAX_NAME or not name.isprintable():
            raise PatientError(400, f"Give a name of 1 to {MAX_NAME} characters")

        if self._taken(name, patient):
            free = self.free_name(name, folder)
            raise PatientError(
                409, f"There is already a patient called {name}", suggestion=free
            )

        return name

    def _get(self, id_: str) -> Patient:
        if id_ not in self.patients:
            raise PatientError(404, "No such patient")

        return self.patients[id_]

    def patient_data(self, id_: str) -> Path:
        """Where the chats, ledger and workspaces of one patient are kept."""
        return self.data / "patients" / id_

    def _save(self) -> None:
        saved = [
            {"id": p.id, "name": p.name, "folder": str(p.folder), "removed": p.removed}
            for p in self._all.values()
        ]
        # Renamed into place, so a crash never leaves half a list.
        partial = self._list.with_suffix(".part")
        partial.write_text(json.dumps(saved, indent=2, ensure_ascii=False) + "\n")
        partial.replace(self._list)
