"""Column-role validation against the uploaded file (C12, C4).

A role is confirmed only when its column passes the role's rule, checked on every row:

* date: the weekly date column ``read_panel`` found;
* region and category: no empty cells, and (date, region, category) unique;
* outcome: numbers in every row;
* discount rate: numbers in [0, 1] in every row;
* discount spend: numbers >= 0 in every row;
* population: numbers > 0 in every row;
* control: numbers (empty cells allowed; the profile reports them);
* a ground-truth column may only be ignored (C4).

``check_mapping`` returns one result per column, with a plain reason when it fails, and the
mapping-level issues (a required role nobody holds). The confirm route refuses unless both are
clean. ``propose_roles`` is the first proposal shown after an upload; it is a proposal, never a
confirmation (D2).
"""

from __future__ import annotations

from dataclasses import dataclass

from truelift.causal.mapping import ColumnMapping, MappedColumn
from truelift.intake.panel import Panel
from truelift.intake.profile import OUTCOME_NAME, POPULATION_NAME, Profile, bounded_0_1, guess_treatment

NUMERIC_TYPES = frozenset({"money", "volume", "rate", "index", "flag", "count"})
# Semantic types each role may carry; the first is the default when the inferred type does not fit.
ROLE_TYPES: dict[str, tuple[str, ...]] = {
    "date": ("date",),
    "region": ("key",),
    "category": ("key",),
    "outcome": ("money", "volume", "count"),
    "treatment_rate": ("rate",),
    "treatment_spend": ("money",),
    "population": ("count",),
    "control": ("index", "money", "volume", "rate", "flag", "count"),
}
LABELS = {
    "date": "the week",
    "region": "the region",
    "category": "the category",
    "outcome": "sales",
    "treatment_rate": "the discount rate",
    "treatment_spend": "the discount spend",
    "population": "the population",
}
SINGLE_ROLES = ("date", "region", "category", "outcome", "treatment_rate", "treatment_spend", "population")


@dataclass(frozen=True)
class Assignment:
    column: str
    role: str
    semantic_type: str | None = None  # the user's choice; None keeps the profiled type


@dataclass(frozen=True)
class RoleResult:
    column: str
    role: str
    semantic_type: str
    ok: bool
    reason: str | None = None


@dataclass(frozen=True)
class MappingCheck:
    roles: tuple[RoleResult, ...]
    issues: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.issues and all(r.ok for r in self.roles)

    def column_mapping(self, panel: Panel) -> ColumnMapping:
        """The confirmed form identification and the compiler read. Only for a clean check."""
        if not self.ok:
            raise ValueError("the mapping has failing roles")
        columns = [
            MappedColumn(
                name=r.column,
                role=r.role,  # type: ignore[arg-type]
                type=r.semantic_type,  # type: ignore[arg-type]
                bounded_0_1=r.semantic_type == "rate" and bounded_0_1(panel, r.column),
            )
            for r in self.roles
            if r.role != "ignore"
        ]
        return ColumnMapping(columns=columns)


def _first(mask) -> int:
    return int(mask.idxmax()) + 1


def _value_reason(panel: Panel, column: str, role: str) -> str | None:
    if role in ("ignore",):
        return None
    if role == "date":
        if column != panel.date_column:
            return "This column does not hold the weekly dates. truelift found them in another column."
        return None
    cells = panel.frame[column]
    empty = cells.isna()
    if role in ("region", "category"):
        return (
            f"{int(empty.sum())} rows have no value here, first in data row {_first(empty)}."
            if empty.any()
            else None
        )
    numbers = panel.numbers(column)
    if numbers is None:
        if role == "outcome":
            return "Sales must be numbers in every row."
        if role == "control":
            return "A control must hold numbers. Ignore this column, or fix its values."
        return f"{LABELS[role].capitalize()} must be numbers in every row."
    if role == "control":
        return None
    if empty.any():
        return f"{int(empty.sum())} rows have no value here, first in data row {_first(empty)}."
    if role == "treatment_rate":
        bad = ~numbers.between(0, 1)
        if bad.any():
            return (
                f"A discount rate must be between 0 and 1 in every row (data row {_first(bad)} is not). "
                "If the column holds percent, divide it by 100 first."
            )
    if role == "treatment_spend" and (bad := numbers < 0).any():
        return f"Discount spend must be zero or more in every row (data row {_first(bad)} is not)."
    if role == "population" and (bad := numbers <= 0).any():
        return f"Population must be above zero in every row (data row {_first(bad)} is not)."
    return None


def _type(profiled: str, chosen: str | None, role: str) -> tuple[str, str | None]:
    """(semantic type to record, reason when the user's choice does not fit the role)."""
    allowed = ROLE_TYPES.get(role)
    if allowed is None:  # ignore
        return chosen or profiled, None
    if chosen is not None:
        if chosen not in allowed:
            return chosen, f"A column used as {LABELS.get(role, 'a control')} cannot have the type {chosen}."
        return chosen, None
    return (profiled if profiled in allowed else allowed[0]), None


def check_mapping(panel: Panel, profile: Profile, assignments: list[Assignment]) -> MappingCheck:
    columns = panel.columns
    listed: dict[str, Assignment] = {}
    results: list[RoleResult] = []
    for a in assignments:
        if a.column not in columns:
            results.append(
                RoleResult(
                    a.column,
                    a.role,
                    a.semantic_type or "text",
                    False,
                    "This column is not in the uploaded file.",
                )
            )
            continue
        if a.column in listed:
            results.append(
                RoleResult(a.column, a.role, a.semantic_type or "text", False, "This column is listed twice.")
            )
            continue
        listed[a.column] = a
    seen_roles: dict[str, str] = {}
    by_column: dict[str, RoleResult] = {}
    for name in columns:
        a = listed.get(name, Assignment(name, "ignore"))
        info = profile.column(name)
        profiled = info.semantic_type if info else "text"
        kind, reason = _type(profiled, a.semantic_type, a.role)
        if panel.deny.is_forbidden(name) and a.role != "ignore":
            reason = "This is a ground-truth column and is always excluded."
        if reason is None and a.role in SINGLE_ROLES:
            if a.role in seen_roles:
                reason = f"Only one column can be {LABELS[a.role]}; {seen_roles[a.role]} already is."
            else:
                seen_roles[a.role] = name
        if reason is None:
            reason = _value_reason(panel, name, a.role)
        by_column[name] = RoleResult(name, a.role, kind, reason is None, reason)

    issues: list[str] = []
    region, category = seen_roles.get("region"), seen_roles.get("category")
    if region and by_column[region].ok and (not category or by_column[category].ok):
        keys = [k for k in (region, category) if k]
        dup = panel.frame[keys].assign(_week=panel.dates).duplicated(keep="first")
        if dup.any():
            what = "week, region and category" if category else "week and region"
            hint = "" if category else " If your file has a category or product column, mark it too."
            reason = (
                f"Some {what} combinations appear more than once (first in data row {_first(dup)}).{hint}"
            )
            by_column[region] = RoleResult(region, "region", "key", False, reason)
    for role in ("date", "region", "outcome"):
        if role not in seen_roles:
            issues.append(f"Choose the column that holds {LABELS[role]}.")
    if "treatment_rate" not in seen_roles and "treatment_spend" not in seen_roles:
        issues.append("Choose the column that holds your discount: its rate or its spend.")
    ordered = [by_column[n] for n in columns]
    return MappingCheck(roles=tuple(results + ordered), issues=tuple(issues))


def propose_roles(panel: Panel, profile: Profile) -> list[Assignment]:
    """A first proposal from the column names and profiled types."""
    infos = {c.name: c for c in profile.columns}
    rate, spend = guess_treatment(panel, infos)
    taken = {panel.date_column, *panel.keys[:2], rate, spend}
    outcome = next(
        (
            c.name
            for c in profile.columns
            if c.name not in taken
            and not c.ground_truth
            and c.semantic_type in ROLE_TYPES["outcome"]
            and OUTCOME_NAME.search(c.name)
        ),
        None,
    )
    population = next(
        (
            c.name
            for c in profile.columns
            if c.name not in taken
            and not c.ground_truth
            and c.semantic_type == "count"
            and POPULATION_NAME.search(c.name)
        ),
        None,
    )
    fixed = {
        panel.date_column: "date",
        **({panel.region: "region"} if panel.region else {}),
        **({panel.category: "category"} if panel.category else {}),
        **({rate: "treatment_rate"} if rate else {}),
        **({spend: "treatment_spend"} if spend else {}),
        **({outcome: "outcome"} if outcome else {}),
        **({population: "population"} if population else {}),
    }
    out = []
    for c in profile.columns:
        if c.name in fixed:
            role = fixed[c.name]
        elif c.ground_truth or c.semantic_type in ("text", "key", "date"):
            role = "ignore"
        else:
            role = "control"
        out.append(Assignment(c.name, role))
    return out
