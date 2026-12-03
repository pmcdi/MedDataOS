"""The TotalSegmentator server's private home survives its worker processes.

TotalSegmentator starts worker processes that import the server module again,
so its setup runs once per worker. Rewriting the shared config.json there let one
worker read the file while another had just emptied it, and the segmentation
failed with "Some background workers are no longer alive".

The server imports torch, which the test environment does not have, so only its
setup functions are loaded here, from the file's source.
"""

from __future__ import annotations

import ast
import json
import multiprocessing
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / "servers" / "totalseg" / "server.py"
SETUP = {"_private_home", "_write_config"}


def _setup() -> dict:
    """The server's setup functions, without running the module."""
    tree = ast.parse(SERVER.read_text())
    wanted = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in SETUP
    ]
    module = ast.Module(body=wanted, type_ignores=[])
    namespace: dict = {}
    exec(  # noqa: S102 - the repository's own source
        "import json, multiprocessing, os, tempfile\nfrom pathlib import Path\n",
        namespace,
    )
    exec(compile(module, str(SERVER), "exec"), namespace)  # noqa: S102
    return namespace


def _hammer(home: str, rounds: int, errors) -> None:
    import os

    os.environ["TOTALSEG_HOME_DIR"] = home
    setup = _setup()
    write = setup.get("_write_config") or (lambda path: setup["_private_home"]())

    for _ in range(rounds):
        try:
            write(Path(home) / "config.json")
            json.loads((Path(home) / "config.json").read_text())
        except Exception as exc:  # noqa: BLE001 - every failure is reported
            errors.put(repr(exc))
            return


def test_the_config_is_never_seen_half_written(tmp_path):
    context = multiprocessing.get_context("spawn")
    errors = context.Queue()
    workers = [
        context.Process(target=_hammer, args=(str(tmp_path), 300, errors))
        for _ in range(6)
    ]

    for worker in workers:
        worker.start()

    for worker in workers:
        worker.join(60)

    found = []

    while not errors.empty():
        found.append(errors.get())

    assert found == []
    config = json.loads((tmp_path / "config.json").read_text())
    assert config["send_usage_stats"] is False


def test_a_worker_process_leaves_the_config_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("TOTALSEG_HOME_DIR", str(tmp_path))
    setup = _setup()
    setup["multiprocessing"] = type(
        "Child", (), {"parent_process": staticmethod(lambda: object())}
    )

    setup["_private_home"]()

    assert not (tmp_path / "config.json").exists()


def test_the_parent_turns_usage_statistics_off(tmp_path, monkeypatch):
    monkeypatch.setenv("TOTALSEG_HOME_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"send_usage_stats": True}))

    _setup()["_private_home"]()

    config = json.loads((tmp_path / "config.json").read_text())
    assert config["send_usage_stats"] is False
    assert config["statistics_disclaimer_shown"] is True


def test_a_broken_config_is_replaced_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv("TOTALSEG_HOME_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text("")

    _setup()["_private_home"]()

    assert json.loads((tmp_path / "config.json").read_text())["send_usage_stats"] is False
