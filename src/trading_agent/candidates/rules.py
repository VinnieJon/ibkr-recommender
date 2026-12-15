"""The user's portfolio rules as the `Rules` tab gives them (candidates PRD AC-19, sad §8).

Two cells the user keeps, each beside its label: the most per company and the most per industry,
each a percent of the account's holdings at market value. They are checked as `Mine`'s
percent is (Iter 6 AC-05, AC-06):
- a number from 1 to 100 is in force at once;
- below 1 is refused with the same hint, since a cell formatted as a percentage reads 10% as 0.1;
- anything else is refused, and the rule in force stays;
- a cleared cell unsets its rule;
- a cell not read — the tab missing, its label gone, Google — leaves the rule last read in force.

Nothing here reads the spreadsheet or the store: the cycle hands in what was read and the newest
event of each rule, and records the decisions that come back.

**A refusal is recorded once while it stays** in its cell, judged by the rule's newest event: the
same value refused for the same reason is not recorded again. The edge t02 named is accepted, not
mended: a value refused, then one accepted that changes nothing — the percent already in force,
or a cleared cell with no rule in force, neither of which records an event — then the first value
again, is not recorded the second time. The rule in force is right throughout; only the Log tab's
second line is missing, and its first still names the value. Mending it would take a table of the
refusals kept, as ``mine_refusals`` is for `Mine` — `state.db` version 7 — for one line of the Log.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final, Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from trading_agent.state.store import (
    MAX_RULE_PCT,
    MIN_RULE_PCT,
    Rule,
    RuleEventRecord,
)
from trading_agent.trailing import PERCENT_FORMAT_HINT, parse_percent
from trading_agent.trailing.percent import CellValue

RULES: Final[tuple[Rule, ...]] = get_args(Rule)
# Each rule's label on `Rules`, found in column A; its value is the cell beside it (contract).
RULE_LABELS: Final[dict[Rule, str]] = {
    "MAX_PER_COMPANY": "Max per company %",
    "MAX_PER_INDUSTRY": "Max per industry %",
}
NOT_A_NUMBER: Final = "not a number"
BELOW_MINIMUM: Final = f"below {MIN_RULE_PCT:g} — {PERCENT_FORMAT_HINT}"
ABOVE_MAXIMUM: Final = f"above {MAX_RULE_PCT:g}"


class RuleCell(BaseModel):
    """One rule's cell as the cycle read it — its value as typed — or why it was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: Rule
    value: CellValue = None
    unread: str | None = None

    @model_validator(mode="after")
    def _a_value_only_when_read(self) -> Self:
        if self.unread is not None and self.value is not None:
            raise ValueError("a cell not read has no value")
        return self


class RulesRead(BaseModel):
    """`Rules` as one cycle read it: each of the two rules once, read or not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cells: tuple[RuleCell, ...]

    @model_validator(mode="after")
    def _each_rule_once(self) -> Self:
        if sorted(c.rule for c in self.cells) != sorted(RULES):
            raise ValueError(f"Rules is read for each of {RULES} once")
        return self

    @classmethod
    def not_read(cls, reason: str) -> Self:
        """The whole tab not read, for ``reason``: every rule last read stays in force."""
        return cls(cells=tuple(RuleCell(rule=rule, unread=reason) for rule in RULES))

    @property
    def read(self) -> bool:
        """Whether any of its cells was read."""
        return any(c.unread is None for c in self.cells)


class RuleDecision(BaseModel):
    """What one cycle does with one rule: put a percent in force or clear it (``SET``, with None),
    refuse the cell's value, or leave the rule as it was because its cell was not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule: Rule
    kind: Literal["SET", "REFUSED", "UNREAD"]
    pct: float | None = None
    value: str | None = None  # REFUSED: the cell as typed
    reason: str | None = None  # REFUSED, UNREAD: why

    @model_validator(mode="after")
    def _says_what_its_kind_needs(self) -> Self:
        if (self.kind == "SET") != (self.reason is None):
            raise ValueError("a refusal or an unread cell says why, and a rule set does not")
        if (self.kind == "REFUSED") != (self.value is not None):
            raise ValueError("a refusal names its value, and only a refusal does")
        if self.kind != "SET" and self.pct is not None:
            raise ValueError("only a rule set has a percent")
        return self


def check_value(value: CellValue) -> float | None | str:
    """A rule's percent from its cell: the number, None for a cleared cell, or why it is refused."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    number = parse_percent(value)
    if number is None:
        return NOT_A_NUMBER
    if number < MIN_RULE_PCT:
        return BELOW_MINIMUM
    if number > MAX_RULE_PCT:
        return ABOVE_MAXIMUM
    return number


def decide(read: RulesRead) -> list[RuleDecision]:
    """Each rule's decision for this cycle, in the order of :data:`RULES`."""
    decisions = []
    for cell in sorted(read.cells, key=lambda c: RULES.index(c.rule)):
        if cell.unread is not None:
            decisions.append(RuleDecision(rule=cell.rule, kind="UNREAD", reason=cell.unread))
            continue
        checked = check_value(cell.value)
        if isinstance(checked, str):
            decisions.append(
                RuleDecision(rule=cell.rule, kind="REFUSED", value=str(cell.value), reason=checked)
            )
        else:
            decisions.append(RuleDecision(rule=cell.rule, kind="SET", pct=checked))
    return decisions


def still_refused(decision: RuleDecision, latest: RuleEventRecord | None) -> bool:
    """Whether a refusal is the one already recorded for its rule, still in its cell: the rule's
    newest event refused the same value for the same reason (see the module's note)."""
    return (
        decision.kind == "REFUSED"
        and latest is not None
        and latest.kind == "REFUSED"
        and (latest.value, latest.reason) == (decision.value, decision.reason)
    )


def to_record(
    decisions: Sequence[RuleDecision], latest: Mapping[Rule, RuleEventRecord]
) -> list[RuleDecision]:
    """The decisions the store is to be given: every rule set — the store itself writes nothing for
    the percent already in force — every cell not read, and each refusal that is new."""
    return [d for d in decisions if not still_refused(d, latest.get(d.rule))]
