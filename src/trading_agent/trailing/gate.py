"""What the peak's gate does with an offered price (Iter 3 PRD AC-03; ADR 0007): the reasons it
takes one and the reasons it refuses one.

The gate itself is the store's (`state.store.StateStore.apply_reading`); its vocabulary lives here,
beside the calculator it guards, so the words for a refusal — on the Log tab and in a message — are
keyed by the same list without loading the store (iter7-notifications t08).
"""

from __future__ import annotations

from typing import Final, Literal, TypeGuard, get_args

Accepted = Literal["first_price", "within_band", "confirmed"]
Refused = Literal["not_positive", "implausible_move", "position_closed"]
_REFUSED: Final[frozenset[str]] = frozenset(get_args(Refused))


def is_refused(reason: Accepted | Refused) -> TypeGuard[Refused]:
    """Whether the gate's ``reason`` refused the price."""
    return reason in _REFUSED
