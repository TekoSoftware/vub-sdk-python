"""Передача по сети: запросы API с повторами, потоковая загрузка файла по адресу хранилища, потоковое скачивание.

Повторы безопасны: подтверждение идемпотентно по номеру задания, запрос адреса без подтверждения ничего не
списывает, файл по одному адресу передаётся заново целиком. Файл читается кусками по 1 МиБ, в память целиком не
попадает.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.parse
from typing import TYPE_CHECKING, Any, cast

from vub_video import errors

if TYPE_CHECKING:
    from pathlib import Path

#: Разобранный JSON ответа сервера.
Json = Any

API = "/api/v1/video"
CHUNK = 1024 * 1024
#: Сколько раз подряд повторяется «подтверждение ещё идёт» (409), прежде чем сдаться.
CONFIRM_REPEATS = 60
#: Самая долгая пауза между повторами по слову сервера («занят»), секунд.
MAX_SERVER_PAUSE = 60.0


def _stamp(data: Json, ident: str | None) -> None:
    """Кладёт идентификатор запроса из заголовка в тело ошибки, если в теле его нет."""
    if not ident or not isinstance(data, dict):
        return
    error = cast("dict[str, Json]", data).get("error")
    if isinstance(error, dict):
        cast("dict[str, Json]", error).setdefault("request_id", ident)


class Transport:
    def __init__(self, key: str, root: str, retry_delay: float, max_attempts: int, busy_attempts: int) -> None:
        self.key = key
        self.root = urllib.parse.urlsplit(root)
        self.retry_delay = retry_delay
        self.max_attempts = max_attempts
        self.busy_attempts = busy_attempts

    def backoff(self, attempt: int) -> float:
        """Пауза после n-го обрыва: 1, 2, 4... секунд, не больше 32 (умноженных на `retry_delay`)."""
        return float(min(self.retry_delay * 2 ** (attempt - 1), self.retry_delay * 32))

    @staticmethod
    def connection(url: urllib.parse.SplitResult, timeout: float) -> http.client.HTTPConnection:
        if url.scheme == "https":
            return http.client.HTTPSConnection(url.netloc, timeout=timeout)
        return http.client.HTTPConnection(url.netloc, timeout=timeout)

    def once(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, float | None, Any]:
        """Один запрос без повторов: статус, `Retry-After`, разобранное тело (или `None`)."""
        payload = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.key}", "User-Agent": "vub-video-python/0.1"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn = self.connection(self.root, 90)
        try:
            conn.request(method, API + path, body=payload, headers=headers)
            reply = conn.getresponse()
            raw = reply.read()
            pause = reply.getheader("Retry-After")
            ident = reply.getheader("X-Request-Id")
        finally:
            conn.close()
        try:
            data: Json = json.loads(raw) if raw else None
        except ValueError:
            data = None
        _stamp(data, ident)
        return reply.status, _seconds(pause), data

    @staticmethod
    def refusal(status: int, pause: float | None, data: Json) -> errors.VubError:
        if isinstance(data, dict):
            error = cast("dict[str, Json]", data).get("error")
            body: dict[str, Json] = cast("dict[str, Json]", error) if isinstance(error, dict) else {}
            return errors.from_response(status, body, pause)
        return errors.VubError(f"HTTP {status}", code=f"http_{status}", status=status)

    def call(
        self, method: str, path: str, body: dict[str, Any] | None = None, *, attempts: int | None = None
    ) -> tuple[int, Any]:
        """Запрос API с повторами: обрыв связи и 502/504 повторяются `attempts` раз (по умолчанию `max_attempts`),
        «сервер занят» - `busy_attempts` раз по сроку сервера, «подтверждение ещё идёт» - по сроку сервера."""
        limit = self.max_attempts if attempts is None else attempts
        lost = 0
        waited = 0
        while True:
            try:
                status, pause, data = self.once(method, path, body)
                if status in (502, 504) or (status == 503 and not isinstance(data, dict)):
                    raise ConnectionError(f"HTTP {status}")
            except (OSError, http.client.HTTPException) as failure:
                lost += 1
                if lost >= limit:
                    raise errors.ConnectionLostError(
                        f"no connection to the server: {failure}", code="network"
                    ) from failure
                time.sleep(self.backoff(lost))
                continue
            if status < 400:
                return status, cast("Json", data)
            error = self.refusal(status, pause, data)
            delay = self.server_pause(error, waited)
            if delay is None:
                raise error
            waited += 1
            time.sleep(delay)

    def server_pause(self, error: errors.VubError, waited: int) -> float | None:
        """Паузу до повтора по слову сервера или `None`, если отказ окончательный."""
        if error.code == "confirm_in_progress" and waited < CONFIRM_REPEATS:
            return min(error.retry_after or 1, 5)
        if isinstance(error, errors.BusyError) and waited + 1 < self.busy_attempts:
            return min(
                error.retry_after if error.retry_after is not None else self.backoff(waited + 1), MAX_SERVER_PAUSE
            )
        return None

    def put(self, slot: dict[str, Any], source: Path) -> None:
        """Файл запросом `PUT` по адресу из ответа сервера. Оборванная передача повторяется по тому же адресу."""
        url: urllib.parse.SplitResult = urllib.parse.urlsplit(str(slot["url"]))
        path: str = url.path
        query: str = url.query
        target = path + (f"?{query}" if query else "")
        headers = dict(slot.get("headers") or {})
        attempt = 0
        while True:
            attempt += 1
            failure = self.put_once(url, target, headers, source)
            if failure is None:
                return
            if attempt >= self.max_attempts:
                raise errors.ConnectionLostError(f"the file was not delivered: {failure}", code="network") from failure
            time.sleep(self.backoff(attempt))

    def put_once(
        self, url: urllib.parse.SplitResult, target: str, headers: dict[str, str], source: Path
    ) -> Exception | None:
        """Одна попытка передачи; возвращает причину обрыва (повторить) или `None`; окончательный отказ - ошибкой."""
        conn = self.connection(url, 120)
        try:
            conn.putrequest("PUT", target)
            for name, value in headers.items():
                conn.putheader(name, value)
            conn.putheader("Content-Length", str(source.stat().st_size))
            conn.endheaders()
            with source.open("rb") as stream:
                for chunk in iter(lambda: stream.read(CHUNK), b""):
                    conn.send(chunk)
            reply = conn.getresponse()
            reply.read()
        except (OSError, http.client.HTTPException) as failure:
            return failure
        finally:
            conn.close()
        if reply.status < 300:
            return None
        if reply.status < 500 and reply.status not in (408, 429):
            raise errors.VubError(
                f"the storage refused the file: HTTP {reply.status}",
                code=f"storage_{reply.status}",
                status=reply.status,
            )
        return ConnectionError(f"HTTP {reply.status}")

    def download(self, link: str, target: Path) -> Path:
        """Скачивание созданного видео потоком во временный файл и переименование."""
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        url = urllib.parse.urlsplit(link)
        attempt = 0
        while True:
            attempt += 1
            failure = self.download_once(url, part)
            if failure is None:
                part.replace(target)
                return target
            if attempt >= self.max_attempts:
                raise errors.ConnectionLostError(
                    f"the download was interrupted: {failure}", code="network"
                ) from failure
            time.sleep(self.backoff(attempt))

    def download_once(self, url: urllib.parse.SplitResult, part: Path) -> Exception | None:
        conn = self.connection(url, 120)
        try:
            conn.request("GET", url.path + (f"?{url.query}" if url.query else ""))
            reply = conn.getresponse()
            if reply.status >= 400:
                raise errors.VubError(
                    f"download refused: HTTP {reply.status}", code=f"download_{reply.status}", status=reply.status
                )
            with part.open("wb") as out:
                for chunk in iter(lambda: reply.read(CHUNK), b""):
                    out.write(chunk)
        except (OSError, http.client.HTTPException) as failure:
            return failure
        finally:
            conn.close()
        return None


def _seconds(value: str | None) -> float | None:
    try:
        return None if value is None else float(value)
    except ValueError:
        return None
