"""Клиент публичного API «Видео»: порядок «адрес - передача файла - подтверждение - ход - ссылка».

Библиотека не считает и не присылает хэш, размер, тип, расширение и имя файла, ключа повтора нет: она передаёт файл
потоком и называет серверу только номер проекта, названия настроек и номера заданий.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, cast

from vub_video import errors
from vub_video.models import (
    Balance,
    CancelItem,
    Cancelled,
    Confirmation,
    Outcome,
    Progress,
    Quote,
    Task,
    Upload,
)
from vub_video.transport import Json, Transport

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    PathLike = str | os.PathLike[str]
    OnProgress = Callable[[Progress], None]

DEFAULT_URL = "https://cloud.videouniquebooster.com"
RECONNECTING = "Переподключаюсь"
BATCH = 100
FINAL = ("failed", "cancelled", "expired")
#: Сервер отвечает на опрос одного задания не чаще раза в 2 секунды: пауза между запросами хода не меньше.
MIN_POLL_SECONDS = 2.0


class Client:
    """Клиент одного ключа и одного проекта. Клиентов с разными ключами в одном скрипте может быть сколько угодно.

    - `key`: ключ `vub_...`. Не указан - берётся переменная окружения `VUB_KEY`; нет и её - `InvalidKeyError`.
    - `project`: номер проекта (в веб-приложении: меню проекта, «Копировать номер проекта»).
    - `base_url`: адрес API; по умолчанию боевой (или переменная `VUB_API_URL`).
    - `poll_interval`: пауза между запросами хода в секундах; по умолчанию - срок, который называет сервер. Пауза не
      короче 2 секунд: сервер отвечает на более частый опрос одного задания ошибкой `rate_limited`.
    - `min_poll_interval`: нижняя граница паузы, 2 секунды; значение меньше нужно только проверкам самой библиотеки.
    - `retry_delay`, `max_attempts`: повтор при обрыве связи (по умолчанию 10 попыток, паузы 1, 2, 4... до 32 секунд).
    - `busy_attempts`: сколько раз запрос уходит при ответе «сервер занят» (по умолчанию 4).
    - `wait_credit_timeout`: `True` - после отказа `credit_timeout` библиотека сама ждёт указанный сервером срок и
      повторяет запрос адреса; по умолчанию `False`: ошибка со сроком и причиной уходит человеку.
    """

    def __init__(
        self,
        key: str | None = None,
        project: int = 0,
        *,
        base_url: str | None = None,
        poll_interval: float | None = None,
        min_poll_interval: float = MIN_POLL_SECONDS,
        retry_delay: float = 1.0,
        max_attempts: int = 10,
        busy_attempts: int = 4,
        wait_credit_timeout: bool = False,
    ) -> None:
        resolved = key or os.environ.get("VUB_KEY", "")
        if not resolved:
            msg = "no key: pass key=... or set VUB_KEY"
            raise errors.InvalidKeyError(msg, code="no_key")
        self.project = project
        self.poll_interval = poll_interval
        self.min_poll_interval = min_poll_interval
        self.wait_credit_timeout = wait_credit_timeout
        root = (base_url or os.environ.get("VUB_API_URL") or DEFAULT_URL).rstrip("/")
        self._net = Transport(resolved, root, retry_delay, max_attempts, busy_attempts)

    def __repr__(self) -> str:
        return f"Client(project={self.project}, base_url={self._net.root.geturl()!r})"

    # --- шаги ---------------------------------------------------------------------------------------------------

    def balance(self) -> Balance:
        """Свободные кредиты и остаток суточного предела ключа (`remaining`; `None` - предела нет)."""
        _, data = self._net.call("GET", "/balance")
        return Balance(balance=data["balance"], remaining=data.get("remaining"))

    def upload(
        self,
        file: PathLike,
        files: Mapping[str, PathLike] | None = None,
        *,
        project: int | None = None,
        on_progress: OnProgress | None = None,
    ) -> Upload:
        """Запрашивает адреса и передаёт файлы потоком. Задание не запущено, кредиты не списаны: дальше `confirm`.

        `files` - файлы настроек «из запроса»: `{"watermark": "wm.png"}`. `on_progress` получает состояние
        `credit_timeout`, пока включён `wait_credit_timeout` и библиотека ждёт срок сервера.
        """
        extra = files or {}
        sources = {"video": Path(file), **{name: Path(extra[name]) for name in sorted(extra)}}
        for name, source in sources.items():
            if not source.is_file():
                msg = f"file not found: {source}"
                raise errors.FileRejectedError(msg, code="file_missing", field=name)
        body: dict[str, Any] = {"project": self.project if project is None else project}
        if extra:
            body["files"] = sorted(extra)
        data = self._issue(body, on_progress)
        slots = {"video": data["upload"]["video"], **data["upload"]["files"]}
        for name, source in sources.items():
            self._net.put(slots[name], source)
        return Upload(task=data["task"], state=data["state"], expires_at=data.get("expires_at"))

    def _issue(self, body: dict[str, Any], on_progress: OnProgress | None) -> Json:
        """Запрос адресов. Тайм-аут по кредитам - ошибкой, а с `wait_credit_timeout` - ожиданием срока сервера."""
        while True:
            data, refusal = self._try_issue(body)
            if refusal is None:
                return data
            if not self.wait_credit_timeout:
                raise refusal
            if on_progress is not None:
                on_progress(Progress(0, "credit_timeout", refusal.message, None, ""))
            time.sleep(max(refusal.retry_after or 1, 0))

    def _try_issue(self, body: dict[str, Any]) -> tuple[Json, errors.CreditTimeoutError | None]:
        try:
            return self._net.call("POST", "/uploads", body)[1], None
        except errors.CreditTimeoutError as refusal:
            return None, refusal

    def quote(self, task: str) -> Quote:
        """Цена задания после загрузки, без списания."""
        _, data = self._net.call("POST", "/quote", {"task": task})
        return Quote(
            price=data["price"], reserve=data["reserve"], balance=data["balance"], remaining=data.get("remaining"),
            enough=data["enough"], warnings=data.get("warnings") or [],
        )  # fmt: skip

    def confirm(self, task: str) -> Confirmation:
        """«Файл на месте»: сервер проверяет файл, считает цену, списывает кредиты и запускает задание.

        Ответ 202 - задание ждёт свободного потока в очереди (`waiting`): повторять подтверждение не нужно. Повтор
        после обрыва безопасен: тот же номер даёт прежний ответ без второго списания.
        """
        _, data = self._net.call("POST", f"/tasks/{task}/confirm")
        return Confirmation(
            task=data["task"], state=data["state"], price=data["price"], balance=data["balance"],
            queue_position=data.get("queue_position"), warnings=data.get("warnings") or [],
        )  # fmt: skip

    def create(
        self,
        file: PathLike,
        files: Mapping[str, PathLike] | None = None,
        *,
        project: int | None = None,
        on_progress: OnProgress | None = None,
    ) -> Confirmation:
        """Адрес, передача и подтверждение: задание запущено или ждёт в очереди."""
        return self.confirm(self.upload(file, files, project=project, on_progress=on_progress).task)

    def status(self, task: str) -> Task:
        _, data = self._net.call("GET", f"/tasks/{task}")
        return Task.of(data)

    def wait(self, task: str, *, on_progress: OnProgress | None = None, timeout: float | None = None) -> Task:
        """Ждёт готовности. По умолчанию без предела по времени, в том числе в очереди (`waiting`).

        `timeout` - свой срок в секундах: по его выходу `WaitTimeoutError`, задание продолжается. Обрыв связи не
        ошибка: запросы хода повторяются, функция обратной связи получает состояние `reconnecting`.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        watch = _Watch(task, on_progress)
        lost = 0
        while True:
            try:
                _, data = self._net.call("GET", f"/tasks/{task}", attempts=1)
            except errors.ConnectionLostError:
                lost += 1
                watch.emit(watch.percent, "reconnecting", RECONNECTING, None)
                self._sleep(self._net.backoff(min(lost, 6)), deadline, task)
                continue
            except errors.RateLimitedError as refused:
                # Опрос чаще раза в 2 секунды: выполнять пожелание сервера (`retry_after`), а не падать.
                self._sleep(max(refused.retry_after or 0.0, self.min_poll_interval), deadline, task)
                continue
            lost = 0
            current = Task.of(data)
            watch.of_status(current)
            if current.state == "done":
                return current
            if current.state in FINAL:
                raise _failed(current, task)
            hint = 15.0 if current.retry_after is None else float(current.retry_after)
            pause = self.poll_interval if self.poll_interval is not None else hint
            self._sleep(max(pause, self.min_poll_interval, 0.0), deadline, task)

    @staticmethod
    def _sleep(pause: float, deadline: float | None, task: str) -> None:
        if deadline is not None and time.monotonic() + pause >= deadline:
            msg = f"the wait limit is over, the task goes on: {task}"
            raise errors.WaitTimeoutError(msg, code="wait_timeout", task=task)
        time.sleep(pause)

    def create_and_wait(
        self,
        file: PathLike,
        files: Mapping[str, PathLike] | None = None,
        *,
        project: int | None = None,
        on_progress: OnProgress | None = None,
        timeout: float | None = None,
    ) -> Task:
        """Главный вызов: создать видео и дождаться. `Task.url` - ссылка на созданное видео (живёт 24 часа)."""
        confirmation = self.create(file, files, project=project, on_progress=on_progress)
        return self.wait(confirmation.task, on_progress=on_progress, timeout=timeout)

    def download(self, task_or_url: str, path: PathLike) -> Path:
        """Скачивает созданное видео в `path` потоком. Принимает номер готового задания или ссылку из `Task.url`."""
        link = task_or_url
        if not task_or_url.startswith(("http://", "https://")):
            current = self.status(task_or_url)
            if current.state != "done" or not current.url:
                msg = f"the video is not ready: {current.state}"
                raise errors.VubError(msg, code="not_ready", task=task_or_url)
            link = current.url
        return self._net.download(link, Path(path))

    def cancel(self, task: str) -> Cancelled:
        """Отмена одного задания; повтор даёт те же значения. `refunded` - возвращённые кредиты."""
        _, data = self._net.call("POST", f"/tasks/{task}/cancel")
        return Cancelled(task=data["task"], state=data["state"], refunded=data["refunded"], balance=data["balance"])

    def cancel_many(self, tasks: Iterable[str]) -> tuple[list[CancelItem], float]:
        """Отмена пачкой: до 100 номеров за запрос, длинный список библиотека делит сама.

        Возвращает результаты по номерам и баланс после последней пачки. Отказ по номеру (`not_found`) - в
        `CancelItem.error`, а не исключение.
        """
        items: list[CancelItem] = []
        balance = 0.0
        batch: list[str] = []
        for task in tasks:
            batch.append(task)
            if len(batch) == BATCH:
                balance = self._cancel_batch(batch, items)
                batch = []
        if batch:
            balance = self._cancel_batch(batch, items)
        return items, balance

    def _cancel_batch(self, batch: list[str], items: list[CancelItem]) -> float:
        _, data = self._net.call("POST", "/tasks/cancel", {"tasks": batch})
        for row in cast("list[dict[str, Json]]", data["results"]):
            failure = row.get("error")
            error = cast("dict[str, Json]", failure).get("code") if isinstance(failure, dict) else None
            items.append(
                CancelItem(
                    task=row["task"], state=row.get("state"), refunded=float(row.get("refunded") or 0), error=error
                )
            )
        return float(data.get("balance") or 0)

    # --- много файлов -------------------------------------------------------------------------------------------

    def create_many(
        self,
        files: Iterable[PathLike | tuple[PathLike, Mapping[str, PathLike]]],
        *,
        concurrency: int = 100,
        timeout: float | None = None,
        on_progress: OnProgress | None = None,
    ) -> Iterator[Outcome]:
        """Создаёт видео из череды файлов (список или генератор любой длины).

        Одновременно идёт не больше `concurrency` заданий (по умолчанию 100 - пул потоков аккаунта). Файлы берутся по
        одному, память от числа файлов не растёт: в памяти только идущие задания. Итоги отдаются по мере готовности.
        Ошибка файла - в `Outcome.error`. Чтобы остановиться, достаточно выйти из цикла: идущие задания дождутся
        конца, новые не берутся.
        """

        def one(item: PathLike | tuple[PathLike, Mapping[str, PathLike]]) -> Outcome:
            path, extra = item if isinstance(item, tuple) else (item, None)
            try:
                return Outcome(
                    str(path), task=self.create_and_wait(path, extra, on_progress=on_progress, timeout=timeout)
                )
            except errors.VubError as failure:
                return Outcome(str(path), error=failure)

        source = iter(files)
        limit = max(1, concurrency)
        with ThreadPoolExecutor(max_workers=limit) as pool:
            pending: set[Future[Outcome]] = set()
            while True:
                while len(pending) < limit:
                    item = next(source, _END)
                    if item is _END:
                        break
                    pending.add(pool.submit(one, item))
                if not pending:
                    return
                finished, pending = wait(pending, return_when=FIRST_COMPLETED)
                for future in finished:
                    yield future.result()


_END: Json = object()


class _Watch:
    """Вызов функции обратной связи при каждом изменении процента, состояния, текста или места в очереди."""

    def __init__(self, task: str, callback: OnProgress | None) -> None:
        self.task = task
        self.callback = callback
        self.last: Progress | None = None
        self.lock = threading.Lock()

    @property
    def percent(self) -> int:
        return self.last.percent if self.last else 0

    def of_status(self, current: Task) -> None:
        percent = 100 if current.state == "done" else current.progress
        position = current.queue_position if current.state == "waiting" else None
        self.emit(percent, current.state, current.status_text, position)

    def emit(self, percent: int, state: str, text: str | None, position: int | None) -> None:
        event = Progress(percent, state, text, position, self.task)
        previous, self.last = self.last, event
        if self.callback is not None and (previous is None or event != previous):
            self.callback(event)


def _failed(current: Task, task: str) -> errors.TaskFailedError:
    reason = current.reason or {}
    text = str(reason.get("text") or f"the task is {current.state}")
    return errors.TaskFailedError(text, state=current.state, code=str(reason.get("code") or current.state), task=task)
