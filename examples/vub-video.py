#ru Video Unique Booster: готовое видео из одного ролика по настройкам проекта.
#en Video Unique Booster: a ready video from one clip with the settings of a project.
#
#ru ЧТО ИЗМЕНИТЬ. Остальной код менять не нужно:
#en WHAT TO CHANGE. The rest of the code stays as it is:
#ru PROJECT - число: номер проекта. Замените 0 своим номером.
#en PROJECT - a number: the project number. Replace 0 with your number.
#ru FROM_REQUEST - список названий: настройки, файл которых идёт вместе с запросом. Пустой список - таких настроек нет.
#en FROM_REQUEST - a list of names: the settings whose file goes with the request. An empty list means there are none.
#ru Ключ - строка вида vub_...: пример берёт её из переменной окружения VUB_KEY. В код ключ не вписывается.
#en The key - a string like vub_...: the example reads it from the VUB_KEY environment variable.
#en Do not type the key in the code.
PROJECT = 0
#ru Список настроек с файлом из запроса: пустой список - файлов из запроса нет.
#en The settings with a file from the request: an empty list means no files from the request.
FROM_REQUEST: list[str] = []
#
#ru Как задать ключ в окне, где запускается пример (ключ действует, пока окно открыто):
#en How to set the key in the window where the example runs (the key lasts while the window is open):
#ru   Windows PowerShell:         $env:VUB_KEY = "vub_..."
#en   Windows PowerShell:           $env:VUB_KEY = "vub_..."
#ru   Windows, командная строка:  set VUB_KEY=vub_...
#en   Windows, command prompt:      set VUB_KEY=vub_...
#ru   macOS и Linux (bash, zsh):  export VUB_KEY=vub_...
#en   macOS and Linux (bash, zsh):  export VUB_KEY=vub_...
#
#ru Нужно: Python 3.9 или новее, ключ в переменной окружения VUB_KEY.
#en Needs: Python 3.9 or newer, the key in the VUB_KEY environment variable.
#ru Ключ хранится только на сервере, не в коде страницы и не у посетителей.
#en The key stays on the server only: not in page code, not with visitors.
#ru Создание занимает минуты: make_video вызывается из фоновой задачи.
#en Creation takes minutes: call make_video from a background job.
#ru Номер задания хранится рядом с номером заказа (файл vub-orders.json; на сайте - ваша база данных).
#en The task number is kept next to the order number (the file vub-orders.json; on a site - your database).
#ru Повтор с тем же номером заказа не передаёт файл и не списывает кредиты второй раз.
#en A repeat with the same order number does not send the file and does not charge a second time.
#
#ru Проверка из командной строки (сохранить как vub_video.py):
#en Command line check (save as vub_video.py):
#   python vub_video.py clip.mp4 order-1001
#ru Вместо clip.mp4 - путь к файлу видео, вместо order-1001 - номер заказа. В Linux и macOS команда называется python3.
#en Instead of clip.mp4 - the path of the video file, instead of order-1001 - the order number.
#en On Linux and macOS the command is python3.
#ru Если Windows пишет, что Python не найден, установите Python 3.9+ и отметьте «Add python.exe to PATH».
#en If Windows says that Python is not found, install Python 3.9+ and tick “Add python.exe to PATH”.
#ru В своём коде: url = make_video("clip.mp4", "order-1001", files)
#en In your code: url = make_video("clip.mp4", "order-1001", files)

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

API = os.environ.get("VUB_API_URL", "https://cloud.videouniquebooster.com") + "/api/v1/video"
#ru Файл с номерами заданий по номерам заказов. На сайте это таблица вашей базы данных.
#en The file with task numbers by order numbers. On a site this is a table of your database.
ORDERS = Path(os.environ.get("VUB_ORDERS", "vub-orders.json"))
#ru Проверка до первого запроса: расширения, которые принимает сервис. Сервер расширение не получает.
#en A check before the first request: the extensions the service takes. The server does not receive the extension.
EXTENSIONS = {
    "mp4", "m4v", "mov", "webm", "mkv", "avi", "wmv", "flv", "mpg", "mpeg", "ts", "m2ts", "3gp",
    "png", "jpg", "jpeg", "webp", "gif", "mp3", "wav", "aac", "m4a", "ogg", "opus", "flac", "wma",
}  # fmt: skip
#ru Отказы, после которых тот же запрос повторяется через срок сервера.
#en Refusals after which the same request is sent again after the server term.
WAIT = ("busy", "confirm_in_progress", "rate_limited", "too_many_uploads", "storage_unavailable")
AGAIN = "run again with the same order number: no second charge"


#ru Обрыв связи: запрос повторяется около двух минут. Повтор безопасен: подтверждение по номеру задания
#ru не списывает второй раз.
#en Connection loss: the request is sent again for about two minutes. A repeat is safe: confirming a task number
#en never charges twice.
def api(method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    request = urllib.request.Request(
        API + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + os.environ["VUB_KEY"], "Content-Type": "application/json"},
        method=method,
    )
    attempt = 0
    while True:
        attempt += 1
        try:
            try:
                with urllib.request.urlopen(request, timeout=90) as response:
                    return json.load(response)
            except urllib.error.HTTPError as refusal:
                status, pause = refusal.code, refusal.headers.get("Retry-After")
                reply: dict[str, Any] = json.load(refusal)
        except (OSError, ValueError, http.client.HTTPException) as failure:
            if attempt >= 10:
                raise RuntimeError(f"connection_lost: {failure} - {AGAIN}") from failure
            time.sleep(attempt * 3)
            continue
        error: dict[str, Any] = reply.get("error") or {}
        code, pause = str(error.get("code", f"http_{status}")), int(pause or 15)
        if code not in WAIT or pause > 60 or attempt >= 30:
            raise RuntimeError(f"{code}: {error.get('message', '')}")
        time.sleep(pause)


#ru Файл уходит потоком, без чтения в память. Оборванная передача повторяется по тому же адресу.
#en The file goes as a stream, not read into memory. A broken transfer is repeated to the same address.
def put(slot: dict[str, Any], path: str) -> None:
    size = Path(path).stat().st_size
    attempt = 0
    while True:
        attempt += 1
        with Path(path).open("rb") as stream:
            headers: dict[str, str] = {**(slot.get("headers") or {}), "Content-Length": str(size)}
            request = urllib.request.Request(slot["url"], data=stream, headers=headers, method="PUT")
            try:
                urllib.request.urlopen(request, timeout=120).close()
            except urllib.error.HTTPError as refusal:
                raise RuntimeError(f"upload_failed: HTTP {refusal.code}") from refusal
            except (OSError, http.client.HTTPException) as failure:
                if attempt >= 5:
                    raise RuntimeError(f"connection_lost: {failure} - {AGAIN}") from failure
            else:
                return
        time.sleep(attempt * 3)


def orders(change: Optional[tuple[str, Optional[dict[str, Any]]]] = None) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(ORDERS.read_text(encoding="utf-8")) if ORDERS.exists() else {}
    if change:
        order, entry = change
        if entry is None:
            found.pop(order, None)
        else:
            found[order] = entry
        ORDERS.write_text(json.dumps(found), encoding="utf-8")
    return found


def wait_for(order_id: str, task: str) -> str:
    while True:
        status = api("GET", f"/tasks/{task}")
        if status["state"] == "done" and status["url"]:
            return str(status["url"])
        if status["state"] in ("failed", "cancelled", "expired"):
            orders((order_id, None))
            reason = status.get("reason") or {"code": status["state"], "text": "no video"}
            raise RuntimeError(f"{reason['code']}: {reason['text']}")
        time.sleep(status.get("retry_after") or 15)


def send_files(order_id: str, sources: dict[str, Optional[str]]) -> str:
    #ru 1. Получить адреса и передать ролик и файлы настроек
    #en 1. Get the addresses and send the clip and the setting files
    body: dict[str, Any] = {"project": PROJECT}
    if FROM_REQUEST:
        body["files"] = FROM_REQUEST
    place = api("POST", "/uploads", body)
    task = str(place["task"])
    orders((order_id, {"task": task, "uploaded": False}))
    put(place["upload"]["video"], sources["video"] or "")
    for setting in FROM_REQUEST:
        put(place["upload"]["files"][setting], sources[setting] or "")
    orders((order_id, {"task": task, "uploaded": True}))
    return task


def make_video(video_path: str, order_id: str, files: Optional[dict[str, str]] = None) -> str:
    if not os.environ.get("VUB_KEY"):
        raise RuntimeError("no_key: VUB_KEY is not set")
    if not order_id:
        raise RuntimeError("no_order: the order number is empty")
    sources = {"video": video_path, **{setting: (files or {}).get(setting) for setting in FROM_REQUEST}}
    for role, path in sources.items():
        if not path or not Path(path).is_file():
            raise RuntimeError(f"file_missing: {role}")
        if Path(path).suffix[1:].lower() not in EXTENSIONS:
            raise RuntimeError(f"unsupported_file: {path}")

    #ru Повтор того же заказа: номер задания уже записан, файл второй раз не передаётся.
    #en A repeat of the same order: the task number is already saved, the file is not sent again.
    saved: dict[str, Any] = orders().get(order_id) or {}
    task = str(saved.get("task", ""))
    state = api("GET", f"/tasks/{task}")["state"] if task else ""
    if state in ("done", "queued", "waiting", "processing"):
        return wait_for(order_id, task)
    if not (state == "awaiting_upload" and saved.get("uploaded")):
        task = send_files(order_id, sources)

    #ru 2. Подтвердить: сервер проверяет файл, считает цену, списывает кредиты и запускает или ставит в очередь.
    #ru Ответ 200 (запущено) и 202 (в очереди) - оба успех. Повтор подтверждения не списывает второй раз.
    #en 2. Confirm: the server checks the file, counts the price, charges and starts or queues the video.
    #en The answers 200 (started) and 202 (queued) are both a success. A repeated confirm does not charge again.
    try:
        api("POST", f"/tasks/{task}/confirm")
    except RuntimeError as refusal:
        if not str(refusal).startswith("connection_lost"):
            orders((order_id, None))
        raise
    #ru 3. Проверять, пока видео не готово
    #en 3. Check until the video is ready
    return wait_for(order_id, task)


if __name__ == "__main__":
    clip, order, *rest = [*sys.argv[1:], "", ""]
    try:
        files = dict(zip(FROM_REQUEST, rest))  # noqa: B905 - zip has no strict in Python 3.9
        sys.stdout.write(make_video(clip, order, files) + "\n")
    except RuntimeError as failure:
        sys.exit(str(failure))
