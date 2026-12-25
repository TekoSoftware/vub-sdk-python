"""Ответы API видом, удобным для кода. Поля - как в контракте публичного API."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vub_video.errors import VubError

#: Разобранный JSON ответа сервера: вид зависит от метода.
Json = Any


@dataclass(frozen=True)
class Progress:
    """Ход задания для функции обратной связи: процент 0-100, состояние, текст шага, место в очереди (у `waiting`)."""

    percent: int
    state: str
    text: str | None = None
    queue_position: int | None = None
    task: str = ""


@dataclass(frozen=True)
class Upload:
    task: str
    state: str
    expires_at: str | None = None


@dataclass(frozen=True)
class Quote:
    price: float
    reserve: float
    balance: float
    remaining: float | None
    enough: bool
    warnings: list[Any] = field(default_factory=list[Any])


@dataclass(frozen=True)
class Confirmation:
    """Ответ на «файл на месте»: `queued` или `waiting` (ждёт свободного потока в очереди, повторять не нужно)."""

    task: str
    state: str
    price: float
    balance: float
    queue_position: int | None = None
    warnings: list[Any] = field(default_factory=list[Any])


@dataclass(frozen=True)
class Task:
    task: str
    state: str
    progress: int = 0
    status_text: str | None = None
    queue_position: int | None = None
    queue_ahead: int = 0
    price: float | None = None
    spent: float | None = None
    file_name: str | None = None
    url: str | None = None
    url_expires_at: str | None = None
    expires_at: str | None = None
    reason: dict[str, Any] | None = None
    retry_after: float | None = None

    @staticmethod
    def of(data: dict[str, Any]) -> Task:
        return Task(
            task=data["task"], state=data["state"], progress=int(data.get("progress") or 0),
            status_text=data.get("status_text"), queue_position=data.get("queue_position"),
            queue_ahead=int(data.get("queue_ahead") or 0), price=data.get("price"), spent=data.get("spent"),
            file_name=data.get("file_name"), url=data.get("url"), url_expires_at=data.get("url_expires_at"),
            expires_at=data.get("expires_at"), reason=data.get("reason"), retry_after=data.get("retry_after"),
        )  # fmt: skip


@dataclass(frozen=True)
class Project:
    """Проект аккаунта: `number` передаётся в параметре `project`, `name` - название проекта."""

    number: int
    name: str


@dataclass(frozen=True)
class Balance:
    balance: float
    remaining: float | None


@dataclass(frozen=True)
class Cancelled:
    task: str
    state: str
    refunded: float
    balance: float


@dataclass(frozen=True)
class CancelItem:
    """Результат отмены одного задания пачкой: `error` - код отказа (например `not_found`) или `None`."""

    task: str
    state: str | None = None
    refunded: float = 0.0
    error: str | None = None


@dataclass(frozen=True)
class Outcome:
    """Итог одного файла из `create_many`: готовое задание `task` или ошибка `error`."""

    file: str
    task: Task | None = None
    error: VubError | None = None
