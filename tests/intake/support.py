"""Panels for the intake tests: small, deterministic and written in the shape users upload."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta

import numpy as np
import pandas as pd

REGIONS = ("Bayern", "Berlin", "Hamburg", "Hessen")
# A cell value that appears nowhere in truelift's own text: no response may ever echo it (SB11).
MARKER = "zq-marker-7f3a"
DEPTHS = (0.0, 0.0, 0.05, 0.1, 0.15, 0.2)


def frame(
    *,
    weeks: int = 60,
    regions: tuple[str, ...] = REGIONS,
    categories: tuple[str, ...] = (),
    start: date = date(2025, 1, 6),
    seed: int = 0,
    rate: Callable[[date, str, np.random.Generator], float] | None = None,
    truth: bool = True,
) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for w in range(weeks):
        week = start + timedelta(weeks=w)
        for region in regions:
            for category in categories or (None,):
                r = rate(week, region, rng) if rate else float(rng.choice(DEPTHS))
                revenue = round(10_000 + 40_000 * r + rng.normal(0, 500), 2)
                row = {"week": week.isoformat(), "region": region}
                if category:
                    row["product"] = category
                row |= {
                    "revenue": revenue,
                    "discount_rate": r,
                    "discount_spend": round(r * revenue, 2),
                    "population": 1.5 + REGIONS.index(region) * 0.25 if region in REGIONS else 1.0,
                    "holiday": int(week.month == 12),
                    "media_grps": round(float(rng.uniform(5, 150)), 1),
                    "notes": MARKER,
                }
                if truth:
                    row["truth_roi"] = 2.5
                rows.append(row)
    return pd.DataFrame(rows)


def csv(df: pd.DataFrame, **kwargs) -> bytes:
    return df.to_csv(index=False, **kwargs).encode()


def panel(**kwargs) -> bytes:
    return csv(frame(**kwargs))
