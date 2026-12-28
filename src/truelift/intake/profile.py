"""Deterministic data profile of an upload (design D20; C3, C4, C8, C11).

``profile_panel`` measures, without any model: the panel keys and size, the gaps, the share of
missing cells per column, a semantic type per column, and treatment variation by region and by
month. The observations are plain sentences; the upload route turns each into a pending
``data.md`` proposal (C11), and the interview can ask about them ("Discounts were zero in 17% of
region-weeks, most often in January and February: is that a policy?").

``panel_summary`` gives identification the figures its thresholds in ``rules/identification.yaml``
compare against (C3 c, d), for the columns the user mapped.

Ground-truth columns (C4) are flagged ``ground_truth`` and carry no statistics, no observation
mentions them, and ``gateway_sample`` leaves them out of what the model gateway may send (C8).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

import pandas as pd

from truelift.causal.mapping import ColumnMapping, PanelSummary
from truelift.intake.panel import NameHint, Panel, full_weeks, gaps

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
SAMPLE_ROWS = 20
# How far above the overall zero-discount share a month or region must be to be named.
CONCENTRATION = 0.15

_MONEY = NameHint(
    "revenue",
    "sales",
    "turnover",
    "umsatz",
    "spend",
    "cost",
    "amount",
    "budget",
    "margin",
    "profit",
    "eur",
    "usd",
    "gbp",
)
_VOLUME = NameHint("units", "volume", "qty", "quantity", "litre", "liter", "kg", "tonnes", "packs")
_COUNT = NameHint(
    "population",
    "count",
    "number",
    "stores",
    "outlets",
    "customers",
    "visits",
    "traffic",
    "households",
    "listings",
    "footfall",
)
_INDEX = NameHint("grp", "index", "idx", "price", "temperature", "temp", "score", "sentiment", "rating")
_RATE = NameHint("rate", "share", "pct", "percent", "ratio", "distribution", "depth")
_TREATMENT = NameHint("discount", "promo", "rebate", "rabatt", "markdown", "coupon")
_RIVAL = NameHint("competitor", "rival", "wettbewerb")
_SPEND = NameHint("spend", "cost", "amount", "budget", "money", "value", "eur", "usd")
OUTCOME_NAME = NameHint("revenue", "sales", "turnover", "umsatz")
POPULATION_NAME = NameHint("population", "inhabitants", "residents", "households")
_SUPPORT_NAME = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    semantic_type: str
    minimum: float | None
    maximum: float | None
    mean: float | None
    missing_share: float
    ground_truth: bool
    bounded_0_1: bool


@dataclass(frozen=True)
class Observation:
    key: str
    text: str
    supports: tuple[str, ...]


@dataclass(frozen=True)
class Profile:
    rows: int
    weeks: int
    regions: int
    categories: int
    missing_rows: int
    expected_rows: int
    columns: tuple[ColumnInfo, ...]
    observations: tuple[Observation, ...]

    def column(self, name: str) -> ColumnInfo | None:
        return next((c for c in self.columns if c.name == name), None)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["observations"] = [{**o, "supports": list(o["supports"])} for o in data["observations"]]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Profile:
        return cls(
            rows=int(data["rows"]),
            weeks=int(data["weeks"]),
            regions=int(data["regions"]),
            categories=int(data["categories"]),
            missing_rows=int(data["missing_rows"]),
            expected_rows=int(data["expected_rows"]),
            columns=tuple(ColumnInfo(**c) for c in data["columns"]),
            observations=tuple(
                Observation(key=o["key"], text=o["text"], supports=tuple(o["supports"]))
                for o in data["observations"]
            ),
        )


def pct(share: float) -> str:
    if 0 < share < 0.005:
        return "less than 1%"
    if 0.995 < share < 1:
        return "more than 99%"
    return f"{round(share * 100)}%"


def _round(value: float | None) -> float | None:
    return None if value is None or pd.isna(value) else float(round(value, 6))


def semantic_type(panel: Panel, column: str) -> str:
    """The intake vocabulary (``SemanticType``): from the values first, then the column name."""
    if column == panel.date_column:
        return "date"
    if column in panel.keys:
        return "key"
    numbers = panel.numbers(column)
    if numbers is None:
        return "text"
    values = numbers.dropna()
    if values.empty:
        return "index"
    if set(values.unique()) <= {0.0, 1.0}:
        return "flag"
    in_unit = bool(values.between(0, 1).all())
    if in_unit and _RATE.search(column):
        return "rate"
    for pattern, kind in ((_MONEY, "money"), (_VOLUME, "volume"), (_COUNT, "count"), (_INDEX, "index")):
        if pattern.search(column):
            return kind
    if in_unit or _RATE.search(column):
        return "rate"
    return "count" if (values % 1 == 0).all() and (values >= 0).all() else "index"


def bounded_0_1(panel: Panel, column: str) -> bool:
    numbers = panel.numbers(column)
    return numbers is not None and bool(numbers.dropna().between(0, 1).all())


def _column(panel: Panel, name: str) -> ColumnInfo:
    missing = float(panel.frame[name].isna().mean())
    if panel.deny.is_forbidden(name):
        return ColumnInfo(name, "text", None, None, None, round(missing, 4), True, False)
    kind = semantic_type(panel, name)
    numbers = panel.numbers(name) if kind not in ("date", "key", "text") else None
    filled = numbers.dropna() if numbers is not None else None
    if filled is not None and not filled.empty:
        lo, hi, mean = _round(filled.min()), _round(filled.max()), _round(filled.mean())
    else:
        lo = hi = mean = None
    bounded = kind == "rate" and bounded_0_1(panel, name)
    return ColumnInfo(name, kind, lo, hi, mean, round(missing, 4), False, bounded)


def guess_treatment(panel: Panel, columns: dict[str, ColumnInfo]) -> tuple[str | None, str | None]:
    """(discount rate column, discount spend column) by name and type; None when not found."""
    rate = spend = None
    for name, info in columns.items():
        if info.ground_truth or not _TREATMENT.search(name) or _RIVAL.search(name):
            continue
        if rate is None and info.semantic_type == "rate":
            rate = name
        elif spend is None and info.semantic_type == "money" and _SPEND.search(name):
            spend = name
    return rate, spend


def _support(column: str) -> tuple[str, ...]:
    return (f"column({column})",) if _SUPPORT_NAME.match(column) else ()


def _treatment_observations(panel: Panel, column: str, unit: str) -> list[Observation]:
    values = panel.numbers(column)
    if values is None:
        return []
    zero = (values == 0).astype(float).where(values.notna())
    share = float(zero.mean())
    support = _support(column)
    if share == 0:
        return [
            Observation(
                "zero_discount",
                f"Discounts were above zero in every {unit}, so there are no weeks without a discount to "
                "compare with.",
                support,
            )
        ]
    if share == 1:
        return [Observation("zero_discount", f"Discounts were zero in every {unit}.", support)]
    text = f"Discounts were zero in {pct(share)} of {unit}s"
    by_month = zero.groupby(panel.dates.dt.month).mean()
    months = [int(m) for m, s in by_month.sort_values(ascending=False).items() if s >= share + CONCENTRATION][
        :3
    ]
    if months:
        names = [MONTHS[m - 1] for m in sorted(months)]
        text += ", most often in " + (
            names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        )
    found = [Observation("zero_discount", text + ".", support)]
    if panel.region and panel.frame[panel.region].nunique() > 1:
        by_region = zero.groupby(panel.frame[panel.region]).mean().sort_values(ascending=False)
        high = [(str(r), s) for r, s in by_region.items() if s >= share + CONCENTRATION][:3]
        if high:
            listed = ", ".join(f"{r} ({pct(s)})" for r, s in high)
            found.append(
                Observation(
                    "zero_discount_by_region",
                    f"Weeks without a discount were most common in {listed}, against {pct(share)} overall.",
                    support,
                )
            )
    return found


def _missing_observation(columns: tuple[ColumnInfo, ...]) -> Observation | None:
    missing = sorted(
        (c for c in columns if c.missing_share > 0 and not c.ground_truth),
        key=lambda c: -c.missing_share,
    )
    if not missing:
        return None
    parts = [f"{c.name} ({pct(c.missing_share)} of rows)" for c in missing[:5]]
    more = f", and {len(missing) - 5} more columns" if len(missing) > 5 else ""
    supports = tuple(s for c in missing[:5] for s in _support(c.name))
    return Observation("missing_values", "Values are missing in " + ", ".join(parts) + more + ".", supports)


def profile_panel(panel: Panel) -> Profile:
    columns = tuple(_column(panel, c) for c in panel.columns)
    by_name = {c.name: c for c in columns}
    missing_rows, expected_rows = gaps(panel, panel.keys)
    observations: list[Observation] = []
    unit = "region-week" if panel.region else "week"
    rate, spend = guess_treatment(panel, by_name)
    if rate or spend:
        observations += _treatment_observations(panel, rate or spend or "", unit)
    if missing_rows:
        every = "every week for every region" + (" and category" if panel.category else "")
        observations.append(
            Observation(
                "panel_gaps",
                f"{missing_rows} of the {expected_rows} expected rows ({every}) are missing "
                f"({pct(missing_rows / expected_rows)}).",
                (),
            )
        )
    if (gap := _missing_observation(columns)) is not None:
        observations.append(gap)
    return Profile(
        rows=len(panel.frame),
        weeks=full_weeks(panel.dates),
        regions=int(panel.frame[panel.region].nunique()) if panel.region else 1,
        categories=int(panel.frame[panel.category].nunique()) if panel.category else 1,
        missing_rows=missing_rows,
        expected_rows=expected_rows,
        columns=columns,
        observations=tuple(observations),
    )


def panel_summary(panel: Panel, mapping: ColumnMapping) -> PanelSummary:
    """The figures identification compares with its thresholds, for the mapped columns."""
    keys = [c.name for role in ("region", "category") for c in mapping.by_role(role)]
    treatment = mapping.one("treatment_rate") or mapping.one("treatment_spend")
    if treatment is None:
        raise ValueError("panel_summary needs a treatment column")
    values = panel.numbers(treatment.name)
    if values is None:
        raise ValueError("panel_summary needs a numeric treatment column")
    filled = values.dropna()
    positive = filled[filled > 0]
    decimals = 3 if treatment.role == "treatment_rate" else 0
    missing, expected = gaps(panel, keys)
    region = mapping.one("region")
    return PanelSummary(
        weeks=max(full_weeks(panel.dates), 1),
        regions=int(panel.frame[region.name].nunique()) if region else 1,
        rows=len(panel.frame),
        treated_share=round(float((filled > 0).mean()), 4),
        untreated_share=round(float((filled == 0).mean()), 4),
        treatment_levels=int(positive.round(decimals).nunique()),
        gap_share=round(missing / expected, 4) if expected else 0.0,
        levels={k: sorted(str(v) for v in panel.frame[k].unique()) for k in keys},
    )


def gateway_sample(panel: Panel, profile: Profile, rows: int = SAMPLE_ROWS) -> dict[str, Any]:
    """Column names and types, summary statistics and at most ``rows`` sample rows, with every
    ground-truth column removed: the profile categories the model gateway may send (C4, C8).
    Pass the result to ``truelift.agents.payload.build_payload``."""
    kept = [c for c in profile.columns if not c.ground_truth and not panel.deny.is_forbidden(c.name)]
    names = [c.name for c in kept]
    sample = panel.frame[names].head(min(rows, SAMPLE_ROWS))
    return {
        "columns": [{"name": c.name, "type": c.semantic_type} for c in kept],
        "summary": {
            c.name: {"min": c.minimum, "max": c.maximum, "mean": c.mean, "missing_share": c.missing_share}
            for c in kept
        },
        "sample_rows": [
            {k: (None if pd.isna(v) else v) for k, v in row.items()}
            for row in sample.to_dict(orient="records")
        ],
    }
