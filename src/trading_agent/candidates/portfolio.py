"""The portfolio column (candidates PRD AC-08, AC-12): each candidate against the user's own rules.

Pure. From the cycle's holdings at market value — each quantity × its last accepted price, as the
Positions tab shows it — their industries, and the rules in force, it says for each rule the user
has set how the candidate stands:
- the industry rule: "industry [name] X% of Y%, room ~$Z", the industry's share of the holdings now
  against its limit, and the dollars left under it;
- the company rule: "held, X% of Y%, room ~$Z" when the account holds the candidate, or
  "not held, room ~$Z";
- "over" in place of the room when a limit is already passed;
- "no rules set" when the user has set none.

The room is the limit's share of today's holdings less what is in it now — "~", since a purchase
paid from cash would also grow the holdings. **It is the room under the user's own limit, never
an amount to buy** (ADR 0001; PRD §3): nothing here knows the cash, and nothing proposes a size.

A holding's industry is its company's SIC major group, looked up by ticker among the latest
selection's companies (data-model.md, `companies`). A holding not found there — a fund, which has
no SIC, or a company outside the selection's universe — counts in the holdings and in no industry;
so does a company whose SIC the SEC does not give. A holding with no accepted price yet is left out
of the sums, and the tab says how many were (dashboard/candidates.py).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.candidates.rules import RULE_LABELS
from trading_agent.candidates.sic import Industry, industry_of
from trading_agent.state.candidate_store import CompanyIndustry
from trading_agent.state.store import Rule
from trading_agent.trailing import normalize_symbol

NO_RULES: Final = "no rules set"
INDUSTRY_UNKNOWN: Final = "industry unknown"
NO_HOLDINGS: Final = "no holdings at market value to measure the rules against"


class Held(BaseModel):
    """One holding of this cycle: its symbol at the broker, and its market value — quantity × the
    last accepted price — or None while it has no accepted price."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str
    value: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class Portfolio(BaseModel):
    """The holdings at market value, summed by stock and by industry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total: float
    by_symbol: dict[str, float]  # by the normalized symbol (trailing.normalize_symbol)
    by_industry: dict[int, float]  # by SIC major group
    in_no_industry: int  # holdings counted in no industry: funds, and companies not found
    unpriced: int  # holdings without an accepted price, left out


def portfolio(holdings: Sequence[Held], companies: Sequence[CompanyIndustry]) -> Portfolio:
    """The holdings summed, each in its company's industry when the selection's companies hold
    it."""
    sic_by_ticker: dict[str, int | None] = {}
    for company in companies:
        sic_by_ticker.setdefault(normalize_symbol(company.ticker), company.sic)
    by_symbol: dict[str, float] = {}
    by_industry: dict[int, float] = {}
    in_no_industry = unpriced = 0
    for held in holdings:
        if held.value is None:
            unpriced += 1
            continue
        key = normalize_symbol(held.symbol)
        by_symbol[key] = by_symbol.get(key, 0.0) + held.value
        industry = industry_of(sic_by_ticker.get(key))
        if industry is None:
            in_no_industry += 1
        else:
            by_industry[industry.group] = by_industry.get(industry.group, 0.0) + held.value
    return Portfolio(
        total=sum(by_symbol.values()),
        by_symbol=by_symbol,
        by_industry=by_industry,
        in_no_industry=in_no_industry,
        unpriced=unpriced,
    )


def _pct(fraction: float) -> str:
    """A share as a percent to one decimal at most: 0.08 is "8%", 0.0763 "7.6%"."""
    return f"{round(fraction * 100, 1):g}%"


def _limit(pct: float) -> str:
    return f"{pct:g}%"


def _against(held: float, total: float, pct: float) -> str:
    """"X% of Y%, room ~$Z", or "X% of Y%, over"."""
    limit = pct / 100 * total
    share = f"{_pct(held / total)} of {_limit(pct)}"
    if held > limit:
        return f"{share}, over"
    return f"{share}, room ~${limit - held:,.0f}"


def column(
    ticker: str, sic: int | None, holdings: Portfolio, rules: Mapping[Rule, float]
) -> str:
    """One candidate's portfolio column, a rule at a time — the industry, then the company — for
    the rules set (AC-08)."""
    if not rules:
        return NO_RULES
    if holdings.total <= 0:
        return NO_HOLDINGS
    parts = []
    industry_pct = rules.get("MAX_PER_INDUSTRY")
    if industry_pct is not None:
        industry: Industry | None = industry_of(sic)
        if industry is None:
            parts.append(INDUSTRY_UNKNOWN)
        else:
            in_industry = holdings.by_industry.get(industry.group, 0.0)
            parts.append(
                f"industry {industry.label} {_against(in_industry, holdings.total, industry_pct)}"
            )
    company_pct = rules.get("MAX_PER_COMPANY")
    if company_pct is not None:
        held = holdings.by_symbol.get(normalize_symbol(ticker))
        if held is None:
            parts.append(f"not held, room ~${company_pct / 100 * holdings.total:,.0f}")
        else:
            parts.append(f"held, {_against(held, holdings.total, company_pct)}")
    return " · ".join(parts)


def rules_line(holdings: Portfolio, rules: Mapping[Rule, float]) -> str:
    """What the column is measured from, above the table: the holdings, the rules in force, and the
    holdings in no industry or not counted."""
    if not rules:
        return f"Portfolio column: {NO_RULES} — type them on the Rules tab"
    set_rules = " · ".join(
        f"{RULE_LABELS[rule].removesuffix(' %').lower()} {_limit(pct)}"
        for rule, pct in sorted(rules.items())
    )
    line = (
        f"Portfolio column: holdings ${holdings.total:,.0f} at their last accepted prices · "
        f"{set_rules}"
    )
    if holdings.in_no_industry:
        line += (
            f" · {holdings.in_no_industry} in no industry: funds, or companies outside the "
            "selection"
        )
    if holdings.unpriced:
        line += f" · {holdings.unpriced} without a price yet, not counted"
    return line
