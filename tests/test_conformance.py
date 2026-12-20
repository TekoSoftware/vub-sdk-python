"""Сценарии библиотеки Python против тестового сервера. Запуск: `python3 -I -B -m pytest -p no:cacheprovider tests`."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

sys.dont_write_bytecode = True
CONF = Path(__file__).resolve().parents[1] / "conformance"
sys.path.insert(0, str(CONF))
_spec = importlib.util.spec_from_file_location("run_conformance", CONF / "run_conformance.py")
assert _spec is not None
assert _spec.loader is not None
runner: Any = importlib.util.module_from_spec(_spec)
sys.modules["run_conformance"] = runner
_spec.loader.exec_module(runner)

DOC: dict[str, Any] = runner.load()
NAMES = sorted(item["name"] for item in DOC["scenarios"])


@pytest.fixture(scope="module")
def command(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[str], dict[str, str]]:
    home = tmp_path_factory.mktemp("home")
    env = runner.clean_env(home)
    return runner.build("python", home, env), env


@pytest.mark.parametrize("name", NAMES)
def test_scenario(name: str, command: tuple[list[str], dict[str, str]]) -> None:
    scenario = next(item for item in DOC["scenarios"] if item["name"] == name)
    problems = runner.run_scenario(DOC, scenario, *command)
    assert not problems, "\n".join(problems)


def test_error_kinds_in_scenarios_are_the_public_kinds() -> None:
    kinds = {
        e["error"]["kind"]
        for item in DOC["scenarios"]
        for e in item["expect"]["results"]
        if not e["ok"] and "kind" in e.get("error", {})
    }
    assert kinds <= {
        "invalid_key", "access_denied", "insufficient_credits", "key_daily_limit", "credit_timeout",
        "too_many_cancels", "cancel_timeout", "busy", "rate_limited", "file_rejected", "request_failed",
        "task_failed", "connection_lost", "wait_timeout",
    }  # fmt: skip
    assert len(kinds) >= 10


def test_a_file_of_256_mib_is_streamed(command: tuple[list[str], dict[str, str]]) -> None:
    assert not runner.extended_stream(DOC, *command)


def test_a_long_run_of_files_keeps_memory_flat(command: tuple[list[str], dict[str, str]]) -> None:
    assert not runner.extended_long_run(DOC, *command)
