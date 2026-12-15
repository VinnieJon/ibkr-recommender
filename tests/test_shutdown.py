"""A stop by systemd becomes SystemExit, and every command systemd runs installs it (Iter 4 t22;
the monthly selection, candidates t11)."""

from __future__ import annotations

import ast
import os
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest

from trading_agent import shutdown

SRC = Path(__file__).resolve().parents[1] / "src" / "trading_agent"


@pytest.fixture
def restored() -> Iterator[None]:
    before = signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGTERM, before)


def test_a_real_sigterm_becomes_an_exit_with_the_signal_code(restored: None) -> None:
    shutdown.stop_on_sigterm()
    with pytest.raises(SystemExit) as stopped:
        os.kill(os.getpid(), signal.SIGTERM)
    assert stopped.value.code == 128 + signal.SIGTERM == 143


@pytest.mark.parametrize("module", ["main.py", "collect.py", "selection.py"])
def test_each_command_systemd_runs_installs_it_before_it_runs(module: str) -> None:
    # Without it, `systemctl stop` or a unit's time limit leaves the run or collection RUNNING.
    tree = ast.parse((SRC / module).read_text())
    [block] = [
        node for node in tree.body
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)
    ]
    calls = [ast.unparse(n.func) for n in ast.walk(block) if isinstance(n, ast.Call)]
    assert "stop_on_sigterm" in calls
    assert calls.index("stop_on_sigterm") < calls.index("main")
