"""Ведущая программа общих сценариев (`conformance/scenarios.json`) для библиотеки Python.

Читает описание сценария (файл из аргумента), выполняет вызовы библиотеки и печатает одну строку JSON: результаты
операций, ход выполнения и ошибки в виде, общем для всех пяти языков. Запускается скриптом
`conformance/run_conformance.py`.
"""

from __future__ import annotations

import gc
import hashlib
import json
import sys
import tracemalloc
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator

#: Разобранный JSON.
Json = Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import vub_video  # noqa: E402 - путь к библиотеке добавлен строкой выше
from vub_video import Client, VubError  # noqa: E402

SPEC: dict[str, Any] = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
WORK = Path(SPEC["workdir"])
EVENTS: list[list[Any]] = []
CLIENTS: dict[str, Client] = {}


def client_of(name: str) -> Client:
    if name not in CLIENTS:
        conf = SPEC["clients"][name]
        options: dict[str, Any] = {"min_poll_interval": 0.0, **SPEC["options"], "base_url": SPEC["base_url"]}
        CLIENTS[name] = Client(conf.get("key"), conf["project"], **options)
    return CLIENTS[name]


def on_progress(event: vub_video.Progress) -> None:
    EVENTS.append([event.percent, event.state, event.queue_position, event.text])


def plain(value: Json) -> Json:
    return asdict(value) if is_dataclass(value) and not isinstance(value, type) else value


def error_of(failure: VubError) -> dict[str, Any]:
    keys = (
        "kind",
        "code",
        "status",
        "message",
        "field",
        "retry_after",
        "task",
        "state",
        "price",
        "balance",
        "remaining",
        "reserve",
        "lifted_by_top_up",
        "request_id",
    )
    found: dict[str, Any] = {key: getattr(failure, key, None) for key in keys}
    found["items_done"] = len(getattr(failure, "items", []))
    return found


def many(op: dict[str, Any], client: Client) -> dict[str, Any]:
    count = int(op["count"])
    quarter = {"value": 0}
    stats = {"done": 0, "errors": 0}
    probe = bool(op.get("memory_probe"))
    if probe:
        tracemalloc.start()

    def source() -> Iterator[str]:
        for _ in range(count):
            yield str(WORK / op["file"])

    for number, outcome in enumerate(client.create_many(source(), concurrency=int(op.get("concurrency", 100))), 1):
        stats["done" if outcome.task else "errors"] += 1
        if probe and number == count // 4:
            gc.collect()
            quarter["value"] = tracemalloc.get_traced_memory()[0]
    value: dict[str, Any] = {"count": count, **stats}
    if probe:
        gc.collect()
        value.update(heap_quarter=quarter["value"], heap_end=tracemalloc.get_traced_memory()[0])
    return value


def run(op: dict[str, Any]) -> Json:  # noqa: C901 - по одной ветке на операцию
    client = client_of(op.get("client", "main"))
    kind = op["op"]
    table: dict[str, str] = op.get("files") or {}
    files = {name: str(WORK / path) for name, path in table.items()}
    if kind == "create_and_wait":
        return plain(
            client.create_and_wait(WORK / op["file"], files, on_progress=on_progress, timeout=op.get("timeout"))
        )
    if kind == "upload":
        return plain(client.upload(WORK / op["file"], files))
    if kind == "quote":
        return plain(client.quote(op["task"]))
    if kind == "confirm":
        return plain(client.confirm(op["task"]))
    if kind == "status":
        return plain(client.status(op["task"]))
    if kind == "wait":
        return plain(client.wait(op["task"], on_progress=on_progress, timeout=op.get("timeout")))
    if kind == "download":
        path = client.download(op["task"], WORK / op["path"])
        data = path.read_bytes()
        return {"path": op["path"], "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    if kind == "cancel":
        return plain(client.cancel(op["task"]))
    if kind == "cancel_many":
        items, balance = client.cancel_many(op["tasks"])
        return {"items": [plain(item) for item in items], "balance": balance}
    if kind == "projects":
        return {"projects": [plain(item) for item in client.projects()]}
    if kind == "balance":
        return plain(client.balance())
    if kind == "create_many":
        return many(op, client)
    msg = f"unknown op {kind}"
    raise ValueError(msg)


def peak_kib() -> int:
    """Пик памяти процесса: строка `VmHWM` из `/proc/self/status`."""
    for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1])
    return 0


def outcome(op: dict[str, Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "value": run(op)}
    except VubError as failure:
        return {"ok": False, "error": error_of(failure)}


def main() -> None:
    results = [outcome(op) for op in SPEC["ops"]]
    sys.stdout.write(json.dumps({"results": results, "events": EVENTS, "peak_kib": peak_kib()}) + "\n")


main()
