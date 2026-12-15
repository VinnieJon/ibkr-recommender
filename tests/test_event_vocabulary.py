"""The log event catalogue, enforced in both directions (contracts/log-events.md, Iter 3 t10).

The dashboard's Log sheet shows these names to the user, so a name, its level and the module that
emits it are a public contract. The test reads every structlog call in ``src/`` from the syntax
tree — not with a regex, which would miss a call split over lines — and compares it with the
catalogue's tables.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "trading_agent"
CATALOGUE = ROOT / "docs" / "contracts" / "log-events.md"
LEVELS = {"debug", "info", "warning", "error", "critical"}
# Ways a structlog logger can emit, or hand on, an event without one of the methods above. Each would
# slip past the checks below, so each is refused outright: there is one way to emit, and it is seen.
OTHER_EMITTERS = {"exception", "warn", "msg", "fatal", "log", "bind", "new", "try_unbind", "unbind"}
# A catalogue row: | `event` | level | `module`, `module` | meaning |
_ROW = re.compile(r"^\| `([a-z_]+)` \| (\w+) \| ([^|]+) \|", re.M)


def _module_of(path: Path, src: Path) -> str:
    """The catalogue's name for where a file lives: ``main``, ``repair``, ``state``, ``ibkr``."""
    rel = path.relative_to(src)
    return rel.parts[0] if len(rel.parts) > 1 else rel.stem


def _is_get_logger(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get_logger"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "structlog"
    )


def emitted(src: Path = SRC) -> dict[str, set[tuple[str, str]]]:
    """Every event name emitted under ``src``, with the (level, module) pairs it is emitted at.

    Only ``log.<level>("literal")`` is counted, so anything else that could emit is refused: a
    structlog logger bound to any name but a module-level ``log``, and any other method on ``log``.
    """
    found: dict[str, set[tuple[str, str]]] = {}
    for path in sorted(src.rglob("*.py")):
        tree = ast.parse(path.read_text("utf-8"), filename=str(path))
        allowed = {
            id(stmt.value)
            for stmt in tree.body
            if isinstance(stmt, ast.Assign)
            and [t.id for t in stmt.targets if isinstance(t, ast.Name)] == ["log"]
            and _is_get_logger(stmt.value)
        }
        for node in ast.walk(tree):
            if _is_get_logger(node) and id(node) not in allowed:
                pytest.fail(f"{path.name}:{node.lineno}: bind structlog.get_logger to `log`")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in OTHER_EMITTERS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "log"
            ):
                pytest.fail(f"{path.name}:{node.lineno}: log.{node.func.attr}() is not checked")
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LEVELS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "log"
            ):
                continue
            first = node.args[0] if node.args else None
            if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
                pytest.fail(f"{path.name}:{node.lineno}: an event name must be a literal string")
            found.setdefault(first.value, set()).add((node.func.attr, _module_of(path, src)))
    return found


def catalogued() -> dict[str, tuple[str, set[str]]]:
    """Every event in the catalogue's tables: its level and the modules allowed to emit it."""
    rows = _ROW.findall(CATALOGUE.read_text("utf-8"))
    names = [name for name, _, _ in rows]
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        # A second row would silently win, leaving the first as a dead, contradicting entry.
        pytest.fail(f"log-events.md lists these twice: {twice}")
    return {
        name: (level, set(re.findall(r"`(\w+)`", emitters)))
        for name, level, emitters in rows
    }


def test_the_catalogue_is_found() -> None:
    # Without this, a moved file or a changed table would make the two checks below pass vacuously.
    assert len(catalogued()) >= 10
    assert len(emitted()) >= 10


def test_every_emitted_event_is_in_the_catalogue() -> None:
    missing = sorted(set(emitted()) - set(catalogued()))
    assert not missing, f"emitted but not in log-events.md — add them there first: {missing}"


def test_every_catalogued_event_is_emitted() -> None:
    # A row naming no module is a name the Log tab shows from the records, never a log line.
    emitters = {name for name, (_, modules) in catalogued().items() if modules}
    dead = sorted(emitters - set(emitted()))
    assert not dead, f"in log-events.md but nothing emits them — retire them there: {dead}"


def test_the_rows_naming_no_module_are_exactly_the_log_tabs_own_names() -> None:
    # Held both ways, as the emitted ones are: a misspelt or retired row, or a module that lost its
    # backticks, would otherwise pass as one of the Log tab's names.
    from trading_agent.dashboard.log import LOG_EVENTS

    shown_only = {name for name, (_, modules) in catalogued().items() if not modules}
    assert shown_only == LOG_EVENTS - set(emitted())


def test_each_event_is_emitted_at_its_catalogued_level_and_from_its_module() -> None:
    catalogue = catalogued()
    wrong = [
        f"{name}: emitted as {level} from {module}, catalogued as {catalogue[name][0]} "
        f"from {sorted(catalogue[name][1])}"
        for name, uses in sorted(emitted().items())
        if name in catalogue
        for level, module in sorted(uses)
        if level != catalogue[name][0] or module not in catalogue[name][1]
    ]
    assert not wrong, "\n".join(wrong)


def test_the_checker_sees_a_call_split_over_lines(tmp_path: Path) -> None:
    # The reason for reading the syntax tree: this shape is common in src/ and a regex misses it.
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "store.py").write_text(
        'log.warning(\n    "split_event",\n    symbol="X",\n)\nother.info("not_ours")\n'
    )
    assert emitted(tmp_path) == {"split_event": {("warning", "state")}}


def test_the_checker_refuses_a_name_it_cannot_read(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text('name = "x"\nlog.info(name)\n')
    with pytest.raises(pytest.fail.Exception):
        emitted(tmp_path)


@pytest.mark.parametrize(
    "source",
    [
        'import structlog\nlogger = structlog.get_logger(__name__)\nlogger.warning("x")\n',
        'import structlog\nstructlog.get_logger().info("x")\n',
        'log.exception("x")\n',
        'log.bind(a=1).info("x")\n',
    ],
)
def test_the_checker_refuses_ways_of_emitting_it_cannot_see(tmp_path: Path, source: str) -> None:
    (tmp_path / "main.py").write_text(source)
    with pytest.raises(pytest.fail.Exception):
        emitted(tmp_path)


def test_the_checker_accepts_the_one_way_it_can_see(tmp_path: Path) -> None:
    (tmp_path / "main.py").write_text(
        'import structlog\nlog = structlog.get_logger(__name__)\nlog.info("x")\n'
    )
    assert emitted(tmp_path) == {"x": {("info", "main")}}


def test_a_name_catalogued_twice_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    doc = tmp_path / "log-events.md"
    doc.write_text("| `a` | info | `main` | one |\n| `a` | warning | `main` | two |\n")
    monkeypatch.setattr(sys.modules[__name__], "CATALOGUE", doc)
    with pytest.raises(pytest.fail.Exception):
        catalogued()
