"""The patient list, and a server for each patient someone opens.

    pixi run serve

MedDataOS starts with no patient. They are added from the page at ``/``: by path,
read where they are, when only this machine can reach the page, or sent from the
browser. The project (see ``project``) remembers them.

A case server holds one case for its whole life (see ``state``), so each patient
gets its own process on a local port, started when the patient is first opened.
The gateway passes ``/p/<id>/...``, page and socket alike, to that process. The
page builds every server path from the folder it was served from (web/base.js), so
it needs no setting to work there.

The case servers have no login. The gateway asks for one when GATEWAY_PASSWORD is
set, and refuses to listen beyond this machine without it.
"""

from __future__ import annotations

import asyncio
import base64
import html
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import httpx
import websockets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.websockets import WebSocketState

from meddataos.harness.mcp_config import TRUST_STORE
from meddataos.server import store
from meddataos.server.project import Patient, PatientError, Project
from meddataos.server.state import APP_ROOT
from meddataos.server.uploads import Uploads

LOCALHOST = "127.0.0.1"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")
WEB = APP_ROOT / "web"

# Headers that describe one connection, not the message, so they are not passed on.
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
    "host",
    # The gateway's login is for the gateway; the case server has none.
    "authorization",
}


@dataclass
class Backend:
    """One patient, and the server process that holds the case once opened."""

    id: str
    folder: Path
    port: int = 0
    process: subprocess.Popen | None = None
    answered: bool = False

    @property
    def url(self) -> str:
        """The server's local address."""
        return f"http://{LOCALHOST}:{self.port}"

    @property
    def running(self) -> bool:
        """Whether the process is alive."""
        return self.process is not None and self.process.poll() is None

    @property
    def ready(self) -> bool:
        """Whether the server has answered, and is still there."""
        return self.running and self.answered

    @property
    def failed(self) -> bool:
        """Whether the process ended before it ever answered."""
        return self.process is not None and not self.running and not self.answered

    def status(self) -> str:
        """What the patient list says about this patient."""
        if not self.folder.is_dir():
            return "folder not found"

        if self.failed:
            return "could not open"

        if self.running:
            return "open" if self.answered else "opening"

        return ""


class Launcher:
    """Starts case servers, each on the next free local port."""

    def __init__(
        self,
        project: Project,
        first_port: int,
        gateway_port: int,
        agent_url: str | None,
    ) -> None:
        """``gateway_port`` is skipped, in case nothing listens there yet."""
        self.project = project
        self.next_port = first_port
        self.gateway_port = gateway_port
        self.agent_url = agent_url

    def log_path(self, id_: str) -> Path:
        """Where one patient's server writes its output.

        Several servers writing to one terminal interleave line by line.
        """
        return self.project.data / "logs" / f"{id_}.log"

    def __call__(self, backend: Backend) -> None:
        """Start the server for one patient."""
        backend.port = self._free_port()
        backend.answered = False
        command = [sys.executable, "-m", "meddataos.server", str(backend.folder)]

        if self.agent_url:
            command += ["--agent-url", self.agent_url]

        log_path = self.log_path(backend.id)
        log_path.parent.mkdir(exist_ok=True)

        with log_path.open("ab") as log_file:
            backend.process = subprocess.Popen(
                command,
                cwd=APP_ROOT,
                env=self._environment(backend),
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )

        print(f"{backend.id}: opening, log {log_path}", flush=True)

    def _environment(self, backend: Backend) -> dict[str, str]:
        """The settings of one case server: local only, its data in the project."""
        data = self.project.patient_data(backend.id)
        env = {**os.environ, "HOST": LOCALHOST, "PORT": str(backend.port)}
        env.setdefault("HARNESS_CACHE", str(data / "cache"))
        # Approving an MCP server is the user's decision, not one patient's.
        env.setdefault("HARNESS_MCP_TRUST", str(TRUST_STORE))

        if "MEDDATAOS_STORE" not in env:
            env["MEDDATAOS_STORE"] = str(data / "store")
            copy_earlier_chats(backend.folder, data / "store")

        return env

    def _free_port(self) -> int:
        while True:
            port = self.next_port
            self.next_port += 1

            if port == self.gateway_port:
                continue

            with socket.socket() as probe:
                # As uvicorn does, so a port just closed by a restart counts as free.
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

                try:
                    probe.bind((LOCALHOST, port))
                except OSError:
                    continue

            return port


def copy_earlier_chats(folder: Path, target: Path) -> None:
    """Bring along chats saved when this folder was opened with ``serve <folder>``."""
    earlier = store.case_dir(folder)

    if earlier.is_dir() and not target.exists():
        shutil.copytree(earlier, target / earlier.name)


def stop_backends(backends: list[Backend]) -> None:
    """Stop every case server, waiting briefly before killing one that hangs."""
    running = [backend for backend in backends if backend.running]

    for backend in running:
        assert backend.process is not None
        backend.process.terminate()

    deadline = time.monotonic() + 10

    for backend in running:
        assert backend.process is not None

        try:
            backend.process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            backend.process.kill()


async def watch_ready(backend: Backend, client: httpx.AsyncClient) -> None:
    """Mark a patient open once their server answers."""
    while backend.running:
        try:
            await client.get(f"{backend.url}/api/health", timeout=2)
            backend.answered = True
            print(f"{backend.id}: open", flush=True)
            return
        except httpx.HTTPError:
            await asyncio.sleep(0.5)

    print(f"{backend.id}: could not open, see the log", flush=True)


class BasicAuth:
    """Ask for one shared user name and password before any page, request or socket.

    Written against ASGI rather than as FastAPI middleware, which sees only HTTP
    requests: the page's socket would otherwise get through without a login.
    Browsers send the login they were asked for on the socket handshake too.
    """

    def __init__(self, app, user: str, password: str) -> None:
        """Wrap ``app``; the expected header is computed once."""
        self.app = app
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.expected = f"Basic {token}".encode()

    async def __call__(self, scope, receive, send) -> None:
        """Pass a request on when its login matches; otherwise refuse it."""
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        given = headers.get(b"authorization", b"")

        if secrets.compare_digest(given, self.expected):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return

        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"www-authenticate", b'Basic realm="MedDataOS", charset="UTF-8"'),
                    (b"content-type", b"text/plain"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": b"Login required"})


def notice_page(title: str, text: str, reload: bool = False) -> str:
    """A short page shown in place of a patient's while it cannot be."""
    refresh = '<meta http-equiv="refresh" content="1">' if reload else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8">{refresh}<title>MedDataOS</title></head>
<body style="font-family: Lora, Georgia, serif; max-width: 42rem; margin: 4rem auto;
             padding: 0 1rem; background: #f4f0e6; color: #1a1612">
<h1 style="font-size: 1.5rem">{html.escape(title)}</h1>
<p>{html.escape(text)}</p>
<p><a href="/">All patients</a></p>
</body>
</html>"""


def build_app(
    project: Project,
    backends: dict[str, Backend],
    uploads: Uploads,
    launch: Callable[[Backend], None],
    local: bool,
) -> FastAPI:
    """The gateway: the patient list, adding patients, and a pass-through to each.

    ``backends`` starts empty and is the caller's, who stops every server at the
    end. ``local`` allows changing the list: adding by path, renaming, removing.
    Whoever can add by path can read any folder this process can.
    """

    def listed(patient: Patient) -> dict:
        """Give a patient on the list a server to open, and say who was added."""
        backends[patient.id] = Backend(id=patient.id, folder=patient.folder)
        return {"id": patient.id, "name": patient.name}

    for patient in project.patients.values():
        listed(patient)

    # Set in lifespan; one client keeps connections to the case servers open.
    holder: dict[str, httpx.AsyncClient] = {}
    watchers: list[asyncio.Task] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # A question is answered in the background and pushed on the socket, so no
        # request waits on the model; the long read timeout covers volume fetches.
        client = httpx.AsyncClient(timeout=httpx.Timeout(30, read=300))
        holder["client"] = client
        yield
        for watcher in watchers:
            watcher.cancel()
        await client.aclose()

    app = FastAPI(
        title="MedDataOS gateway", lifespan=lifespan, docs_url=None, redoc_url=None
    )

    if local:
        # Another site can point its own name at 127.0.0.1 and have the browser
        # talk to this server; the Host header still carries that site's name.
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOOPBACK_HOSTS))

    def start(backend: Backend) -> None:
        launch(backend)
        watchers.append(asyncio.create_task(watch_ready(backend, holder["client"])))

    # The page a case server sends too. Here it finds no case, and shows the
    # patients in its sidebar (web/patients.js).
    @app.get("/")
    async def page_without_a_patient():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/patients.json")
    async def patient_list():
        rows = []

        for patient in sorted(
            project.patients.values(), key=lambda p: p.name.casefold()
        ):
            row = {
                "id": patient.id,
                "name": patient.name,
                "status": backends[patient.id].status(),
            }

            # Where folders are on this machine is not for others to see.
            if local:
                row["folder"] = str(patient.folder)

            rows.append(row)

        return JSONResponse(
            {"local": local, "patients": rows}, headers={"Cache-Control": "no-store"}
        )

    @app.exception_handler(PatientError)
    async def refuse(_request: Request, exc: PatientError):
        return JSONResponse({"error": str(exc), **exc.details}, status_code=exc.status)

    # PUT, PATCH and DELETE only, never POST: a browser sends the login along with
    # a form another site posts here, but asks first before the others.
    @app.put("/patients")
    async def add_by_path(
        path: str,
        name: str | None = None,
        restore: bool | None = None,
    ):
        if not local:
            raise PatientError(403, "Send the folder from your browser instead")

        folder = Path(path.strip()).expanduser()

        if not folder.is_absolute():
            raise PatientError(400, "Give the full path, starting with / or ~")

        return {"added": listed(project.add(folder, name, restore))}

    @app.patch("/patients/{id_}")
    async def rename_patient(id_: str, name: str):
        if not local:
            raise PatientError(403, "Patients cannot be renamed here")

        return {"name": project.rename(id_, name).name}

    @app.delete("/patients/{id_}")
    async def remove_patient(id_: str):
        if not local:
            raise PatientError(403, "Patients cannot be removed here")

        patient = project.remove(id_)
        # Waits for the server to stop, so off the event loop.
        await asyncio.to_thread(stop_backends, [backends.pop(id_)])
        return {"name": patient.name}

    @app.put("/uploads")
    async def begin_upload(name: str, shown: str | None = None):
        return {"upload": uploads.begin(name, shown)}

    @app.put("/uploads/{upload_id}/file")
    async def upload_file(request: Request, upload_id: str, path: str):
        await uploads.add_file(upload_id, path, request.stream())
        return {"status": "saved"}

    @app.put("/uploads/{upload_id}/finish")
    async def finish_upload(upload_id: str, files: int):
        return {"added": listed(uploads.finish(upload_id, files))}

    @app.delete("/uploads/{upload_id}")
    async def cancel_upload(upload_id: str):
        uploads.cancel(upload_id)
        return {"status": "cancelled"}

    @app.get("/p/{id_}")
    async def add_slash(id_: str):
        # The page finds its server from its own folder, so the folder needs its slash.
        return RedirectResponse(f"/p/{quote(id_, safe='')}/")

    @app.websocket("/p/{id_}/{path:path}")
    async def pass_socket(websocket: WebSocket, id_: str, path: str):
        backend = backends.get(id_)

        if backend is None or not backend.ready:
            await websocket.close(code=1013)
            return

        await websocket.accept()

        try:
            async with websockets.connect(
                f"ws://{LOCALHOST}:{backend.port}/{path}"
            ) as upstream:
                await relay(websocket, upstream)
        except (OSError, websockets.WebSocketException):
            # The case server went away; the page reconnects on its own.
            pass
        finally:
            # Already closed when the page left first; nothing more to say to it.
            if websocket.client_state == WebSocketState.CONNECTED:
                try:
                    await websocket.close()
                except (RuntimeError, WebSocketDisconnect):
                    pass

    def open_page(backend: Backend) -> HTMLResponse:
        name = project.patients[backend.id].name

        if not backend.folder.is_dir():
            text = f"{backend.folder} is not there. Is its drive connected?"
            return HTMLResponse(
                notice_page(f"Cannot find {name}", text), status_code=404
            )

        # Said once, then forgotten, so loading the page again tries again.
        if backend.failed:
            backend.process = None
            text = "Its server stopped while starting. Reload to try again, or see "
            text += f"{backend.id}.log in the project's .meddataos/logs folder."
            return HTMLResponse(
                notice_page(f"Could not open {name}", text), status_code=500
            )

        if not backend.running:
            start(backend)

        return HTMLResponse(
            notice_page(f"Opening {name}…", "Reading the folder.", reload=True),
            status_code=503,
        )

    @app.api_route(
        "/p/{id_}/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def pass_request(request: Request, id_: str, path: str):
        backend = backends.get(id_)

        if backend is None:
            return Response("No such patient", status_code=404)

        # Opening the page is what starts a patient's server, so launching
        # MedDataOS reads no patient and calls no model.
        if not backend.ready and request.method == "GET" and not path:
            return open_page(backend)

        if not backend.ready:
            return Response("This patient is not open", status_code=503)

        client = holder["client"]
        headers = [
            (k, v) for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP
        ]
        upstream_request = client.build_request(
            request.method,
            f"{backend.url}/{path}",
            params=request.query_params,
            headers=headers,
            # Bodies are small (questions, pins, a table upload), so read whole.
            content=await request.body(),
        )

        try:
            upstream = await client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            return Response(f"Case server unreachable: {exc}", status_code=502)

        response_headers = {
            k: v for k, v in upstream.headers.items() if k.lower() not in HOP_BY_HOP
        }

        # A redirect from the case server names its own root; keep it under this case.
        location = response_headers.get("location")

        if location and location.startswith("/"):
            response_headers["location"] = f"/p/{quote(id_, safe='')}{location}"

        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            headers=response_headers,
            background=_closer(upstream),
        )

    return app


def _closer(upstream: httpx.Response):
    """A background task that closes the case server's response once it is sent."""
    return BackgroundTask(upstream.aclose)


async def relay(page: WebSocket, upstream) -> None:
    """Copy messages both ways until either side closes."""

    async def page_to_case() -> None:
        while True:
            message = await page.receive()

            if message["type"] == "websocket.disconnect":
                return

            data = (
                message.get("text")
                if message.get("text") is not None
                else message.get("bytes")
            )

            if data is not None:
                await upstream.send(data)

    async def case_to_page() -> None:
        async for data in upstream:
            if isinstance(data, bytes):
                await page.send_bytes(data)
            else:
                await page.send_text(data)

    tasks = [asyncio.create_task(page_to_case()), asyncio.create_task(case_to_page())]

    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    except WebSocketDisconnect:
        pass
    finally:
        for task in tasks:
            task.cancel()


def run(root: Path, agent_url: str | None) -> None:
    """Serve the project in ``root`` until stopped."""
    host = os.getenv("HOST", LOCALHOST)
    port = int(os.getenv("PORT", "8080"))
    user = os.getenv("GATEWAY_USER", "tester")
    password = os.getenv("GATEWAY_PASSWORD", "")

    # The case servers have no login, so the gateway is the only lock on the data.
    if host not in LOOPBACK_HOSTS and not password:
        raise SystemExit(
            f"HOST={host} lets other machines in, and GATEWAY_PASSWORD is not set. "
            "Set GATEWAY_PASSWORD (and GATEWAY_USER, default tester) in .env."
        )

    project = Project(root)
    max_gb = float(os.getenv("GATEWAY_MAX_UPLOAD_GB", "10"))
    uploads = Uploads(project, int(max_gb * 1024**3))
    first_port = int(os.getenv("GATEWAY_FIRST_PORT", "9100"))
    launch = Launcher(project, first_port, port, agent_url)
    backends: dict[str, Backend] = {}

    # A password means others are let in, perhaps through a proxy on this machine.
    app = build_app(project, backends, uploads, launch, local=not password)
    served = BasicAuth(app, user, password) if password else app
    shown = LOCALHOST if host in ("0.0.0.0", "::") else host
    print(f"Project: {project.data} ({len(backends)} patients)", flush=True)
    print(f"Web UI: http://{shown}:{port}/", flush=True)

    if password:
        print(f"Login required: user {user}", flush=True)

    import uvicorn

    # A service manager stops this with SIGTERM. Uvicorn shuts down, then raises the
    # signal again, whose default ends Python before the case servers are stopped.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    try:
        uvicorn.run(served, host=host, port=port, log_level="info", access_log=False)
    finally:
        stop_backends(list(backends.values()))
