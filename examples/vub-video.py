#ru Video Unique Booster: готовое видео из одного ролика по настройкам проекта.
#en Video Unique Booster: a ready video from one clip with the settings of a project.
#
#ru ЧТО ИЗМЕНИТЬ. Остальной код менять не нужно:
#en WHAT TO CHANGE. The rest of the code stays as it is:
#ru PROJECT - число: номер проекта. Замените 0 своим номером.
#en PROJECT - a number: the project number. Replace 0 with your number.
#ru FROM_REQUEST - список названий: настройки, файл которых идёт вместе с запросом. Пустой список - таких настроек нет.
#en FROM_REQUEST - a list of names: the settings whose file goes with the request. An empty list means there are none.
#ru API_KEY - строка: ваш API-ключ вида vub_.... Замените vub_... своим API-ключом.
#en API_KEY - a string: your API key like vub_.... Replace vub_... with your API key.
#ru API_URL - адрес сервера API.
#en API_URL - the address of the API server.
PROJECT = 0
API_KEY = "vub_..."
API_URL = "https://cloud.videouniquebooster.com"
#ru Список настроек с файлом из запроса: пустой список - файлов из запроса нет.
#en The settings with a file from the request: an empty list means no files from the request.
FROM_REQUEST: list[str] = []
#
#ru Нужно: Python 3.9 или новее.
#en Needs: Python 3.9 or newer.
#ru API-ключ хранится только на сервере, не в коде страницы и не у посетителей.
#en The API key stays on the server only: not in page code, not with visitors.
#ru Создание занимает минуты: make_video вызывается из фоновой задачи.
#en Creation takes minutes: call make_video from a background job.
#ru Номер задания хранится рядом с номером заказа (папка vub-orders, файл на каждый заказ; на сайте - ваша база данных).
#en The task number is kept by the order number (the folder vub-orders, a file per order; on a site - your database).
#ru Разные заказы можно запускать одновременно. Один номер заказа не запускайте в двух процессах сразу:
#ru оба передадут файл, и кредиты спишутся дважды.
#en Different orders can run at the same time. Do not run one order number in two processes at once:
#en both would send the file and the credits would be charged twice.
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

import hashlib
import http.client
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

API = API_URL + "/api/v1"
#ru Папка с номерами заданий: по файлу на заказ. На сайте это таблица вашей базы данных.
#en The folder with task numbers: a file per order. On a site this is a table of your database.
ORDERS = Path("vub-orders")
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
#ru Отказы, после которых номер задания остаётся записанным: файл уже у сервиса, повтор заказа не спишет дважды.
#en Refusals after which the task number stays saved: the service already has the file, a repeat never charges twice.
KEEP = ("connection_lost", "internal_error", "http_5", *WAIT)


#ru Обрыв связи: запрос повторяется около двух минут. Повтор безопасен: подтверждение по номеру задания
#ru не списывает второй раз.
#en Connection loss: the request is sent again for about two minutes. A repeat is safe: confirming a task number
#en never charges twice.
def api(method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    request = urllib.request.Request(
        API + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + API_KEY, "Content-Type": "application/json"},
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
        #ru Чтение состояния повторяется и при сбое сервера (500-504): оно ничего не меняет.
        #en Reading the state is repeated on a server failure (500-504) too: it changes nothing.
        again = code in WAIT or (method == "GET" and status >= 500)
        if not again or pause > 60 or attempt >= 30:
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


#ru Один файл на заказ: процессы с разными заказами не переписывают записи друг друга.
#en A file per order: processes with different orders never rewrite each other's records.
def order_path(order: str) -> Path:
    return ORDERS / (hashlib.sha256(order.encode()).hexdigest() + ".json")


def saved_order(order: str) -> dict[str, Any]:
    path = order_path(order)
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


#ru Запись через временный файл и переименование: оборванный запуск не оставляет половину файла. None - удалить.
#en Writing through a temporary file and a rename: a broken run leaves no half of a file. None removes the order.
def orders(change: tuple[str, Optional[dict[str, Any]]]) -> None:
    order, entry = change
    path = order_path(order)
    if entry is None:
        path.unlink(missing_ok=True)
        return
    ORDERS.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(f".{os.getpid()}-{threading.get_ident()}.tmp")
    part.write_text(json.dumps(entry), encoding="utf-8")
    part.replace(path)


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


#ru Проверка до первого запроса: файл есть, читается и имеет расширение из принимаемых.
#en A check before the first request: the file exists, can be read and has an accepted extension.
def check(role: str, path: Optional[str]) -> None:
    if not path or not Path(path).is_file():
        raise RuntimeError(f"file_missing: {role}")
    if not os.access(path, os.R_OK):
        raise RuntimeError(f"file_unreadable: {role}")
    if Path(path).suffix[1:].lower() not in EXTENSIONS:
        raise RuntimeError(f"unsupported_file: {path}")


def make_video(video_path: str, order_id: str, files: Optional[dict[str, str]] = None) -> str:
    if API_KEY in ("", "vub_..."):
        raise RuntimeError("no_key: set API_KEY at the top of the file")
    if not order_id:
        raise RuntimeError("no_order: the order number is empty")
    sources = {"video": video_path, **{setting: (files or {}).get(setting) for setting in FROM_REQUEST}}
    for role, path in sources.items():
        check(role, path)

    #ru Повтор того же заказа: номер задания уже записан, файл второй раз не передаётся.
    #en A repeat of the same order: the task number is already saved, the file is not sent again.
    saved = saved_order(order_id)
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
        if not str(refusal).startswith(KEEP):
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
