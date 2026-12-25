"""Клиент публичного API Video Unique Booster. Стандартная библиотека, Python 3.9+."""

from vub_video.client import Client
from vub_video.errors import (
    AccessDeniedError,
    BusyError,
    CancelTimeoutError,
    ConnectionLostError,
    CreditTimeoutError,
    DailyLimitError,
    FileRejectedError,
    InsufficientCreditsError,
    InvalidKeyError,
    RateLimitedError,
    TaskFailedError,
    TooManyCancelsError,
    VubError,
    WaitTimeoutError,
)
from vub_video.models import (
    Balance,
    CancelItem,
    Cancelled,
    Confirmation,
    Outcome,
    Progress,
    Project,
    Quote,
    Task,
    Upload,
)

__version__ = "0.1.0"
__all__ = [
    "AccessDeniedError", "Balance", "BusyError", "CancelItem", "CancelTimeoutError", "Cancelled", "Client",
    "Confirmation", "ConnectionLostError", "CreditTimeoutError", "DailyLimitError", "FileRejectedError",
    "InsufficientCreditsError", "InvalidKeyError", "Outcome", "Progress", "Project", "Quote", "RateLimitedError",
    "Task", "TaskFailedError", "TooManyCancelsError", "Upload", "VubError", "WaitTimeoutError",
]  # fmt: skip
