"""Передача по сети: запросы API с повторами, потоковая загрузка файла по адресу хранилища, потоковое скачивание.

Повторы безопасны: подтверждение идемпотентно по номеру задания, запрос адреса без подтверждения ничего не
списывает, файл по одному адресу передаётся заново целиком. Файл читается кусками по 1 МиБ, в память целиком не
попадает.
"""

from __future__ import annotations

import http.client
import json
import threading
import time
import urllib.parse
from typing import TYPE_CHECKING, Any, cast

from vub_video import errors

if TYPE_CHECKING:
    from pathlib import Path
    from typing import BinaryIO

#: Разобранный JSON ответа сервера.
Json = Any

API = "/api/v1"
CHUNK = 1024 * 1024
#: Сколько раз подряд повторяется «подтверждение ещё идёт» (409), прежде чем сдаться.
CONFIRM_REPEATS = 60
#: Самая долгая пауза между повторами по слову сервера («занят»), секунд.
MAX_SERVER_PAUSE = 60.0


def unreadable(source: Path, failure: OSError, field: str | None = None) -> errors.FileRejectedError:
    """Ошибка чтения своего файла - не обрыв связи: повтор её не исправит."""
    msg = f"the file cannot be read: {source}: {failure.strerror or failure}"
    return errors.FileRejectedError(msg, code="file_unreadable", field=field)


def check_source(name: str, source: Path) -> None:
    """Файл есть и читается."""
    try:
        if not source.is_file():
            msg = f"file not found: {source}"
            raise errors.FileRejectedError(msg, code="file_missing", field=name)
        with source.open("rb") as stream:
            stream.read(1)
    except OSError as failure:
        raise unreadable(source, failure, name) from failure


def _chunk(stream: BinaryIO, source: Path) -> bytes:
    try:
        return stream.read(CHUNK)
    except OSError as failure:
        raise unreadable(source, failure) from failure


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
        #: Соединение с сервером API одно на поток: опрос повторно использует его, а не открывает новое.
        self._local = threading.local()

    def backoff(self, attempt: int) -> float:
        """Пауза после n-го обрыва: 1, 2, 4... секунд, не больше 32 (умноженных на `retry_delay`)."""
        return float(min(self.retry_delay * 2 ** (attempt - 1), self.retry_delay * 32))

    @staticmethod
    def connection(url: urllib.parse.SplitResult, timeout: float) -> http.client.HTTPConnection:
        if url.scheme == "https":
            return http.client.HTTPSConnection(url.netloc, timeout=timeout)
        return http.client.HTTPConnection(url.netloc, timeout=timeout)

    def _reused(self) -> http.client.HTTPConnection | None:
        """Соединение этого потока с сервером API или `None`, если его ещё нет."""
        conn: http.client.HTTPConnection | None = getattr(self._local, "conn", None)
        return conn

    def _drop(self) -> None:
        conn = self._reused()
        self._local.conn = None
        if conn is not None:
            conn.close()

    def close(self) -> None:
        """Закрывает соединение этого потока; следующий запрос откроет новое."""
        self._drop()

    def _send(
        self, method: str, path: str, payload: bytes | None, headers: dict[str, str]
    ) -> tuple[http.client.HTTPResponse, bytes]:
        """Один обмен по соединению потока. Соединение, которое сервер закрыл между запросами, открывается заново один
        раз сразу, без паузы обрыва; обрыв нового соединения - ошибка, как раньше."""
        for fresh in (self._reused() is None, True):
            conn = self._reused()
            if conn is None:
                conn = self.connection(self.root, 90)
                self._local.conn = conn
            try:
                conn.request(method, API + path, body=payload, headers=headers)
                reply = conn.getresponse()
                raw = reply.read()
            except (OSError, http.client.HTTPException) as failure:
                self._drop()
                if fresh or isinstance(failure, TimeoutError):
                    raise
                continue
            if reply.will_close:
                self._drop()
            return reply, raw
        raise AssertionError  # pragma: no cover - цикл выше заканчивается ответом или ошибкой

    def once(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, float | None, Any]:
        """Один запрос без повторов: статус, `Retry-After`, разобранное тело (или `None`)."""
        payload = None if body is None else json.dumps(body).encode()
        headers = {"Authorization": f"Bearer {self.key}", "User-Agent": "vub-video-python/0.1"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        reply, raw = self._send(method, path, payload, headers)
        pause = reply.getheader("Retry-After")
        ident = reply.getheader("X-Request-Id")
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
        как и ответ 500 на `GET`; «сервер занят» - `busy_attempts` раз по сроку сервера, «подтверждение ещё идёт» - по
        сроку сервера."""
        limit = self.max_attempts if attempts is None else attempts
        lost = 0
        broken = 0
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
            if status == 500 and method == "GET" and broken + 1 < limit:
                broken += 1
                # Пауза с двух `retry_delay`: задание сервер отвечает не чаще раза в 2 секунды.
                time.sleep(self.backoff(broken + 1))
                continue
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
        try:
            size = source.stat().st_size
            stream = source.open("rb")
        except OSError as failure:
            raise unreadable(source, failure) from failure
        with stream:
            conn = self.connection(url, 120)
            try:
                conn.putrequest("PUT", target)
                for name, value in headers.items():
                    conn.putheader(name, value)
                conn.putheader("Content-Length", str(size))
                conn.endheaders()
                for chunk in iter(lambda: _chunk(stream, source), b""):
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
            if reply.status >= 500:
                return ConnectionError(f"HTTP {reply.status}")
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
