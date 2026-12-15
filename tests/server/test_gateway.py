"""The patient list: starting empty, adding patients, opening them, and the login.

A small FastAPI app stands in for a case server, served on a local port, so
these tests start no real case and call no model.
"""

from __future__ import annotations

import base64
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient
from meddataos.server import gateway, store
from meddataos.server.gateway import Backend, BasicAuth, Launcher, build_app
from meddataos.server.project import Project
from meddataos.server.uploads import Uploads

LOGIN = ("tester", "secret")


def free_port() -> int:
    """A port nothing listens on yet."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def fake_case_server() -> FastAPI:
    """Answers like a case server: health, one patient, an echo, and a socket."""
    app = FastAPI()

    @app.get("/api/health")
    async def health():
        return {"status": "healthy"}

    @app.get("/api/patients")
    async def patients():
        return [{"id": "P1", "name": "Patient One"}]

    @app.post("/api/echo")
    async def echo(request: Request):
        return {
            "body": (await request.body()).decode(),
            "query": dict(request.query_params),
            "authorization": request.headers.get("authorization"),
        }

    @app.websocket("/ws")
    async def socket_echo(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json({"type": "system"})
        text = await websocket.receive_text()
        await websocket.send_text(f"echo {text}")

    return app


@pytest.fixture
def case_server():
    """The fake case server, on a free local port for this test."""
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            fake_case_server(), host="127.0.0.1", port=port, log_level="error"
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 10

    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)

    yield port
    server.should_exit = True
    thread.join(timeout=5)


@pytest.fixture
def make_client(case_server, tmp_path):
    """Builds a gateway on the project in tmp_path/study, with the fake as every case."""
    processes = []

    def launch(backend: Backend) -> None:
        # A process that stays up stands in for the case server's process.
        backend.port = case_server
        backend.process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        processes.append(backend.process)

    def make(local: bool, launch=launch) -> TestClient:
        project = Project(tmp_path / "study")
        uploads = Uploads(project, max_bytes=100)
        app = build_app(project, {}, uploads, launch, local=local)
        return TestClient(
            app if local else BasicAuth(app, *LOGIN), base_url="http://127.0.0.1"
        )

    yield make

    for process in processes:
        process.kill()


@pytest.fixture
def local_client(make_client):
    """A gateway only this machine can reach: no login, patients added by path."""
    with make_client(local=True) as client:
        yield client


@pytest.fixture
def shared_client(make_client):
    """A gateway with a login, for other people."""
    with make_client(local=False) as client:
        yield client


@pytest.fixture
def patient(tmp_path) -> Path:
    """A patient's folder outside the project."""
    folder = tmp_path / "share" / "CASE-A"
    folder.mkdir(parents=True)
    (folder / "note.txt").write_text("seen in clinic")
    return folder


def names(client, **options) -> list[str]:
    """The patients on the list."""
    rows = client.get("/patients.json", **options).json()["patients"]
    return [row["name"] for row in rows]


def add(client, folder: Path, **params):
    """Add a patient by path."""
    return client.put("/patients", params={"path": str(folder), **params})


def open_patient(client, name: str, **options) -> None:
    """Load a patient's page until their server has answered."""
    deadline = time.monotonic() + 10

    while client.get(f"/p/{name}/", **options).status_code == 503:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_starts_without_patients(local_client):
    assert 'id="add-patient-btn"' in local_client.get("/").text
    assert local_client.get("/static/patients.js").status_code == 200
    assert local_client.get("/patients.json").json() == {"local": True, "patients": []}


def test_patient_added_by_path_stays_where_it_is(local_client, patient, tmp_path):
    response = local_client.put("/patients", params={"path": str(patient)})

    assert response.json() == {"added": {"id": "CASE-A", "name": "CASE-A"}}
    assert Project(tmp_path / "study").patients["CASE-A"].folder == patient
    assert [f.name for f in patient.iterdir()] == ["note.txt"]


def test_refuses_folders_that_are_not_a_patient(local_client, patient, tmp_path):
    def status(path) -> int:
        return local_client.put("/patients", params={"path": str(path)}).status_code

    assert status(tmp_path / "missing") == 404
    assert status("relative/path") == 400
    # The project's saved chats are inside these.
    assert status(tmp_path / "study") == 400
    assert status(tmp_path) == 400
    assert names(local_client) == []


@pytest.fixture
def namesake(tmp_path) -> Path:
    """Another patient's folder, also called CASE-A."""
    folder = tmp_path / "other-study" / "CASE-A"
    folder.mkdir(parents=True)
    return folder


def test_same_folder_name_asks_for_another_name(local_client, patient, namesake):
    add(local_client, patient, name="CASE-A")
    refused = add(local_client, namesake, name="case-a")

    assert refused.status_code == 409
    assert refused.json()["suggestion"] == "case-a (other-study)"

    added = add(local_client, namesake, name="Second A").json()["added"]
    assert added == {"id": "CASE-A-2", "name": "Second A"}
    assert add(local_client, patient, name="Again").status_code == 409


def test_rename_keeps_the_address(local_client, patient, namesake, tmp_path):
    add(local_client, patient)
    add(local_client, namesake, name="Other")

    assert local_client.patch(
        "/patients/CASE-A", params={"name": " Dr  X "}
    ).json() == {"name": "Dr X"}
    assert names(local_client) == ["Dr X", "Other"]
    assert Project(tmp_path / "study").patients["CASE-A"].name == "Dr X"

    for name, status in [("other", 409), ("  ", 400), ("x" * 101, 400), ("dr x", 200)]:
        response = local_client.patch("/patients/CASE-A", params={"name": name})
        assert response.status_code == status


def test_removed_patient_can_come_back_or_start_fresh(local_client, patient, tmp_path):
    add(local_client, patient, name="Anna")
    open_patient(local_client, "CASE-A")
    chats = tmp_path / "study" / ".meddataos" / "patients" / "CASE-A" / "store"
    chats.mkdir(parents=True)

    assert local_client.delete("/patients/CASE-A").status_code == 200
    assert names(local_client) == []
    assert local_client.get("/p/CASE-A/").status_code == 404
    assert chats.exists() and (patient / "note.txt").exists()

    # Asked, not decided for the user.
    asked = add(local_client, patient, name="CASE-A")
    assert (asked.status_code, asked.json()["earlier"]) == (409, "Anna")

    back = add(local_client, patient, name="Anna", restore=True).json()["added"]
    assert back == {"id": "CASE-A", "name": "Anna"}

    local_client.delete("/patients/CASE-A")
    fresh = add(local_client, patient, name="Anna", restore=False).json()["added"]
    assert fresh == {"id": "CASE-A-2", "name": "Anna"}


def test_another_patient_never_gets_a_removed_ones_chats(
    local_client, patient, namesake
):
    add(local_client, patient)
    local_client.delete("/patients/CASE-A")

    added = add(local_client, namesake).json()["added"]
    assert added == {"id": "CASE-A-2", "name": "CASE-A"}


def test_nothing_starts_until_a_patient_is_opened(local_client, patient):
    local_client.put("/patients", params={"path": str(patient)})

    def row() -> dict:
        return local_client.get("/patients.json").json()["patients"][0]

    assert row()["status"] == ""
    assert local_client.get("/p/CASE-A/api/health").status_code == 503
    assert row()["status"] == ""

    open_patient(local_client, "CASE-A")
    assert row()["status"] == "open"
    assert local_client.get("/p/CASE-A/api/health").json() == {"status": "healthy"}


def test_a_server_that_fails_is_reported_not_restarted_forever(make_client, patient):
    started = []

    def launch(backend: Backend) -> None:
        started.append(backend.id)
        backend.process = subprocess.Popen([sys.executable, "-c", "exit(1)"])
        backend.process.wait()

    with make_client(local=True, launch=launch) as client:
        client.put("/patients", params={"path": str(patient)})

        assert client.get("/p/CASE-A/").status_code == 503
        assert client.get("/p/CASE-A/").status_code == 500
        assert started == ["CASE-A"]


def test_another_sites_name_for_this_machine_is_refused(local_client):
    response = local_client.get("/patients.json", headers={"host": "evil.example"})

    assert response.status_code == 400


def test_list_is_not_changed_when_others_are_let_in(shared_client, patient):
    for method in ("PATCH", "DELETE"):
        response = shared_client.request(method, "/patients/X?name=Y", auth=LOGIN)
        assert response.status_code == 403

    response = shared_client.put("/patients", params={"path": str(patient)}, auth=LOGIN)

    assert response.status_code == 403
    assert names(shared_client, auth=LOGIN) == []


def test_login_is_required(shared_client):
    assert shared_client.get("/").status_code == 401
    assert shared_client.get("/", auth=("tester", "wrong")).status_code == 401
    assert shared_client.put("/uploads?name=CASE-B").status_code == 401


def put(client, url: str, content: bytes = b"", **params):
    """Send one upload request."""
    return client.put(url, params=params, content=content)


def upload_case_b(client) -> None:
    """Send a patient of one file."""
    upload = put(client, "/uploads", name="CASE-B").json()["upload"]
    put(client, f"/uploads/{upload}/file", b"hello", path="notes/a.txt")
    assert names(client) == []
    assert put(client, f"/uploads/{upload}/finish", files=1).status_code == 200


def test_uploaded_folder_becomes_a_patient(local_client, tmp_path):
    upload_case_b(local_client)

    saved = tmp_path / "study" / ".meddataos" / "uploads" / "CASE-B"
    assert (saved / "notes" / "a.txt").read_bytes() == b"hello"
    assert names(local_client) == ["CASE-B"]


@pytest.mark.parametrize(
    "path", ["../escape.txt", "/etc/x", "a/../../x", "a//b", "a\\b", ""]
)
def test_upload_cannot_write_outside_its_folder(local_client, tmp_path, path):
    upload = put(local_client, "/uploads", name="CASE-B").json()["upload"]
    before = sorted(tmp_path.rglob("*"))

    response = put(local_client, f"/uploads/{upload}/file", b"x", path=path)

    assert response.status_code == 400
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.parametrize(
    ("name", "status"),
    [("..", 400), (".incoming", 400), ("a/b", 400), ("", 400)],
)
def test_upload_refuses_an_unusable_name(local_client, name, status):
    assert put(local_client, "/uploads", name=name).status_code == status


def test_upload_refuses_missing_files_and_too_much_data(local_client, tmp_path):
    upload = put(local_client, "/uploads", name="CASE-B").json()["upload"]
    big = put(local_client, f"/uploads/{upload}/file", b"x" * 101, path="big.dcm")

    assert big.status_code == 413
    assert put(local_client, f"/uploads/{upload}/finish", files=1).status_code == 400

    local_client.delete(f"/uploads/{upload}")
    staging = tmp_path / "study" / ".meddataos" / "uploads" / ".incoming"
    assert not list(staging.iterdir())


def test_upload_with_a_taken_name_gets_its_own(local_client, patient):
    add(local_client, patient)
    upload = put(local_client, "/uploads", name="CASE-A").json()["upload"]
    put(local_client, f"/uploads/{upload}/file", b"hello", path="a.txt")
    finished = put(local_client, f"/uploads/{upload}/finish", files=1)

    assert finished.json()["added"] == {"id": "CASE-A-2", "name": "CASE-A (2)"}


def test_upload_is_shown_under_the_name_given(local_client, patient):
    add(local_client, patient)
    taken = put(local_client, "/uploads", name="CASE-B", shown="case-a")
    upload = put(local_client, "/uploads", name="CASE-B", shown="Anna").json()["upload"]
    put(local_client, f"/uploads/{upload}/file", b"hello", path="a.txt")
    finished = put(local_client, f"/uploads/{upload}/finish", files=1)

    # Refused before any file is sent.
    assert taken.status_code == 409
    assert taken.json()["suggestion"] == "case-a (2)"
    assert finished.json()["added"] == {"id": "CASE-B", "name": "Anna"}


def test_each_patient_keeps_its_own_data(tmp_path, patient, monkeypatch):
    monkeypatch.delenv("HARNESS_CACHE", raising=False)
    monkeypatch.setenv("MEDDATAOS_STORE", str(tmp_path / "earlier"))
    earlier = store.case_dir(patient)
    earlier.mkdir(parents=True)
    (earlier / "store.db").write_text("chats")
    monkeypatch.setattr(store, "case_dir", lambda _root: earlier)
    monkeypatch.delenv("MEDDATAOS_STORE")

    project = Project(tmp_path / "study")
    launcher = Launcher(project, first_port=9100, gateway_port=8080, agent_url=None)
    env = launcher._environment(Backend(id="CASE-A", folder=patient, port=1))

    data = project.data / "patients" / "CASE-A"
    assert env["HARNESS_CACHE"] == str(data / "cache")
    assert env["HOST"] == "127.0.0.1"
    # Chats from opening the folder on its own came along.
    copied = data / "store" / earlier.name / "store.db"
    assert copied.read_text() == "chats"


def test_unknown_patient_is_not_found(local_client):
    assert local_client.get("/p/NOPE/").status_code == 404


def test_path_without_slash_redirects(local_client):
    response = local_client.get("/p/CASE-A", follow_redirects=False)

    assert response.headers["location"] == "/p/CASE-A/"


@pytest.fixture
def opened(shared_client):
    """The gateway with a login and CASE-B open behind it."""
    shared_client.auth = LOGIN
    upload_case_b(shared_client)
    open_patient(shared_client, "CASE-B")
    shared_client.auth = None
    return shared_client


def test_requests_reach_the_case_without_the_login(opened):
    response = opened.post("/p/CASE-B/api/echo?x=1", content="hello", auth=LOGIN)

    assert response.json() == {
        "body": "hello",
        "query": {"x": "1"},
        "authorization": None,
    }


def test_socket_is_relayed_both_ways(opened):
    token = base64.b64encode(":".join(LOGIN).encode()).decode()
    headers = {"authorization": f"Basic {token}"}

    with opened.websocket_connect("/p/CASE-B/ws", headers=headers) as socket_:
        assert socket_.receive_json() == {"type": "system"}
        socket_.send_text("hi")
        assert socket_.receive_text() == "echo hi"


def test_socket_without_login_is_refused(opened):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with opened.websocket_connect("/p/CASE-B/ws") as socket_:
            socket_.receive_json()


def test_refuses_other_machines_without_a_password(monkeypatch, tmp_path):
    monkeypatch.setenv("HOST", "0.0.0.0")
    monkeypatch.setenv("GATEWAY_PASSWORD", "")

    with pytest.raises(SystemExit, match="GATEWAY_PASSWORD"):
        gateway.run(tmp_path, None)


def test_sigterm_stops_the_patients_servers(tmp_path, patient):
    port, first_port = free_port(), free_port()
    Project(tmp_path / "study").add(patient)
    process = subprocess.Popen(
        [sys.executable, "-m", "meddataos.server", "--project", tmp_path / "study"],
        env={
            **os.environ,
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "GATEWAY_PASSWORD": "",
            "GATEWAY_FIRST_PORT": str(first_port),
            "HARNESS_LEDGER": "off",
            "HARNESS_SANDBOX": "off",
            # Set but unreachable, so no model is called whatever .env holds.
            "AZURE_OPENAI_ENDPOINT": "",
            "AZURE_OPENAI_API_KEY": "",
            "OPENAI_BASE_URL": "http://127.0.0.1:9/v1",
            "HARNESS_MODEL_RETRIES": "0",
        },
    )

    def status(url: str) -> int | None:
        try:
            return httpx.get(url, timeout=5).status_code
        except httpx.HTTPError:
            return None

    page = f"http://127.0.0.1:{port}/p/CASE-A/"
    case_server = f"http://127.0.0.1:{first_port}/api/health"

    try:
        deadline = time.monotonic() + 60

        while status(page) != 200:
            assert time.monotonic() < deadline
            time.sleep(0.2)

        assert status(case_server) == 200
    finally:
        process.terminate()
        process.wait(timeout=30)

    assert status(case_server) is None
