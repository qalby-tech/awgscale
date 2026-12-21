"""The shop's plans as the setting writes them: id:days:price[:stars], comma separated.

    1m:30:3:250,3m:90:8:650,12m:365:25:2000
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

# one plan:   3m:90:8:650   — its id, the days it gives, its price in USDT, in Telegram Stars (may be left out)
PLAN_RE = re.compile(
    r"""
    ^(?P<id>[a-z0-9]{1,8}):              # 3m
    (?P<days>[1-9][0-9]{0,3}):           # 90
    (?P<price>[0-9]+(?:\.[0-9]{1,2})?)   # 8
    (?::(?P<stars>[1-9][0-9]{0,5}))?\Z   # :650
    """,
    re.VERBOSE,
)
DEFAULT_PLANS = "1m:30:3:250,3m:90:8:650,12m:365:25:2000"


@dataclass(frozen=True, slots=True)
class WrittenPlan:
    id: str
    days: int
    price: Decimal
    stars: int | None


def parse_plans(text: str) -> list[WrittenPlan]:
    """Raises ValueError for a plan that is not id:days:price[:stars]."""
    plans: list[WrittenPlan] = []
    for written in (text or DEFAULT_PLANS).split(","):
        match = PLAN_RE.match(written.strip())
        if match is None:
            raise ValueError(f"a plan is id:days:price[:stars], not {written.strip()!r}")
        stars = int(match["stars"]) if match["stars"] else None
        plans.append(WrittenPlan(id=match["id"], days=int(match["days"]), price=Decimal(match["price"]), stars=stars))
    return plans
