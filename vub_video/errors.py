"""Ошибки библиотеки: у каждой есть текст, код сервера и `kind` - одно и то же имя во всех пяти языках.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vub_video.models import CancelItem

#: Разобранный JSON ответа сервера.
Json = Any


class VubError(Exception):
    """Основа всех ошибок. `kind` - вид ошибки; `code` - код сервера; `message` - текст сервера."""

    kind = "request_failed"

    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        status: int | None = None,
        field: str | None = None,
        retry_after: float | None = None,
        task: str | None = None,
        request_id: str | None = None,
    ) -> None:
        text = f"{code}: {message}" if code else message
        super().__init__(f"{text} (request_id: {request_id})" if request_id else text)
        self.message = message
        self.code = code
        self.status = status
        self.field = field
        self.retry_after = retry_after
        self.task = task
        #: Отмена пачкой, оборванная ошибкой: результаты уже сделанных отмен.
        self.items: list[CancelItem] = []
        #: Идентификатор запроса от сервера: его называют поддержке вместе с номером задания.
        self.request_id = request_id


class InvalidKeyError(VubError):
    """API-ключ не указан или сервер его не принял. Действие: проверить API-ключ в кабинете."""

    kind = "invalid_key"


class AccessDeniedError(VubError):
    """У API-ключа нет права на метод или доступ к API закрыт."""

    kind = "access_denied"


class InsufficientCreditsError(VubError):
    """Не хватает кредитов. Файл удалён сервером; после пополнения баланса задание создаётся заново.

    `price` - цена задания по расчёту сервера (резерв равен цене), `reserve` - всегда пусто (резерва по размеру файла
    нет), `balance` - свободные кредиты, `retry_after` - срок до новой попытки в секундах,
    `lifted_by_top_up` - снимается ли ожидание пополнением баланса.
    """

    kind = "insufficient_credits"

    def __init__(
        self,
        message: str,
        *,
        price: float | None = None,
        balance: float | None = None,
        remaining: float | None = None,
        lifted_by_top_up: bool = True,
        reserve: float | None = None,
        **rest: Json,
    ) -> None:
        super().__init__(message, **rest)
        self.reserve = reserve
        self.price = price
        self.balance = balance
        self.remaining = remaining
        self.lifted_by_top_up = lifted_by_top_up


class DailyLimitError(InsufficientCreditsError):
    """Суточный предел API-ключа исчерпан (`remaining` - остаток). Пополнение не помогает: нужен другой API-ключ."""

    kind = "key_daily_limit"


class CreditTimeoutError(VubError):
    """Выдача адресов остановлена после отказа по кредитам; `retry_after` - срок, пополнение баланса снимает его."""

    kind = "credit_timeout"

    def __init__(self, message: str, *, lifted_by_top_up: bool = True, **rest: Json) -> None:
        super().__init__(message, **rest)
        self.lifted_by_top_up = lifted_by_top_up


class TooManyCancelsError(VubError):
    kind = "too_many_cancels"


class CancelTimeoutError(VubError):
    """Серия быстрых отмен: новые подтверждения ждут `retry_after`; сама отмена остаётся доступной."""

    kind = "cancel_timeout"


class BusyError(VubError):
    """Сервер занят и после повторов. Действие: повторить через `retry_after`."""

    kind = "busy"


class RateLimitedError(VubError):
    kind = "rate_limited"


class FileRejectedError(VubError):
    """Файл не принят (слишком большой, не видео, не загружен). `code` и `field` называют причину."""

    kind = "file_rejected"


class TaskFailedError(VubError):
    """Задание закончилось без видео: `state` - `failed`, `cancelled` или `expired`; `code` и `message` - причина."""

    kind = "task_failed"

    def __init__(self, message: str, *, state: str, **rest: Json) -> None:
        super().__init__(message, **rest)
        self.state = state


class ConnectionLostError(VubError):
    """Нет связи с сервером или хранилищем после всех повторов. Повтор безопасен: второго списания не будет."""

    kind = "connection_lost"


class WaitTimeoutError(VubError):
    """Срок ожидания, заданный человеком, вышел. Задание продолжается: `client.wait(task)` дождётся его дальше."""

    kind = "wait_timeout"


_FILE = {"too_large", "upload_missing", "file_missing", "unexpected_file", "invalid_field"}
_ACCESS = {"insufficient_rights", "access_closed", "api_disabled"}


def from_response(status: int, error: dict[str, Any], retry_after: float | None) -> VubError:
    """Ошибка по ответу сервера: `{"error": {"code", "message", "field", ...}}`."""
    code = str(error.get("code") or f"http_{status}")
    text = str(error.get("message") or code)
    after = error.get("retry_after")
    common: dict[str, Any] = {
        "code": code, "status": status, "field": error.get("field"),
        "retry_after": after if isinstance(after, (int, float)) else retry_after,
        "request_id": error.get("request_id"),
    }  # fmt: skip
    if code == "invalid_key":
        return InvalidKeyError(text, **common)
    if code in _ACCESS:
        return AccessDeniedError(text, **common)
    if code in {"insufficient_credits", "key_daily_limit"}:
        facts = {"price": error.get("price"), "balance": error.get("balance"), "remaining": error.get("remaining"),
                 "reserve": error.get("reserve"),
                 "lifted_by_top_up": bool(error.get("lifted_by_top_up", code == "insufficient_credits"))}  # fmt: skip
        return (DailyLimitError if code == "key_daily_limit" else InsufficientCreditsError)(text, **facts, **common)
    if code == "credit_timeout":
        return CreditTimeoutError(text, lifted_by_top_up=bool(error.get("lifted_by_top_up", True)), **common)
    if code == "too_many_cancels":
        return TooManyCancelsError(text, **common)
    if code == "cancel_timeout":
        return CancelTimeoutError(text, **common)
    if code in {"busy", "storage_unavailable"}:
        return BusyError(text, **common)
    if code in {"rate_limited", "too_many_uploads"}:
        return RateLimitedError(text, **common)
    if code in _FILE:
        return FileRejectedError(text, **common)
    return VubError(text, **common)
