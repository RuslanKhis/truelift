"""Read an uploaded CSV and detect its weekly panel shape (C12, SB11; design D20).

``read_panel`` checks the bytes, not the declared type: a binary file, a web page or text that
is not UTF-8 is refused, and so is a file pandas cannot split into the header's columns. It then
finds the date column (one value per week), the key columns that tell rows of the same week
apart (region, then category) and refuses duplicate keys. Missing weeks are not refused here:
they are measured (``gap_share``) and identification blocks a panel with too many (C3 d).

Every refusal is an ``IntakeError`` with a stable code (``IntakeErrorCode`` in the API) and a
plain sentence. Messages name rows and counts, never a cell value or a column name from the
file, because error bodies never echo submitted input (G02 error contract).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from truelift.causal.forbidden import DenyList

MAX_COLUMNS = 500
MAX_NAME = 200


def words_of(name: str) -> str:
    """``DiscountRate`` and ``discount rate`` both become ``discount_rate``."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return re.sub(r"[^a-z0-9]+", "_", spaced.lower())


class NameHint:
    """Words matched at the start of a word in a column name, so 'discount' holds no 'count'."""

    def __init__(self, *words: str):
        self._pattern = re.compile(r"(?:^|_)(?:" + "|".join(re.escape(w) for w in words) + ")")

    def search(self, column: str) -> bool:
        return bool(self._pattern.search(words_of(column)))


# Date formats tried in order. Day-first and month-first are both tried; the weekly test decides.
DATE_FORMATS = (
    "%Y-%m-%d",
    "%d.%m.%Y",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%Y/%m/%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
)
_DATE_HINT = NameHint("date", "week", "period", "datum", "woche")
_REGION_HINT = NameHint(
    "region",
    "geo",
    "state",
    "market",
    "area",
    "dma",
    "city",
    "country",
    "store",
    "territory",
    "land",
    "zone",
    "district",
)
_CATEGORY_HINT = NameHint("category", "product", "item", "sku", "brand", "segment", "range", "line")
_DECIMAL_COMMA = re.compile(r"^[+-]?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?$")
_PARSER_LINE = re.compile(r"Expected (\d+) fields in line (\d+), saw (\d+)")


class IntakeError(Exception):
    """The upload is refused. ``code`` is an ``IntakeErrorCode`` value; ``message`` is plain."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Panel:
    """A parsed upload. ``frame`` holds the cells as text (missing values as NaN)."""

    frame: pd.DataFrame
    date_column: str
    date_format: str
    dates: pd.Series
    keys: tuple[str, ...]
    decimal_comma: bool
    deny: DenyList = field(default_factory=DenyList)
    _numbers: dict[str, pd.Series | None] = field(default_factory=dict, repr=False)

    @property
    def columns(self) -> list[str]:
        return [str(c) for c in self.frame.columns]

    @property
    def region(self) -> str | None:
        return self.keys[0] if self.keys else None

    @property
    def category(self) -> str | None:
        return self.keys[1] if len(self.keys) > 1 else None

    def numbers(self, column: str) -> pd.Series | None:
        """The column as floats (NaN where empty), or None when a filled cell is not a number."""
        if column not in self._numbers:
            self._numbers[column] = to_numbers(self.frame[column], decimal_comma=self.decimal_comma)
        return self._numbers[column]


def _row(index: int) -> str:
    return f"data row {index + 1}"


def _decode(data: bytes) -> str:
    if not data.strip():
        raise IntakeError("empty_file", "The file is empty.")
    if b"\x00" in data[:65536]:
        raise IntakeError("not_csv", "This is not a text file. Save your data as CSV and upload it again.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise IntakeError(
            "malformed_rows",
            "The file is not UTF-8 text. In Excel, save it as 'CSV UTF-8' and upload it again.",
        ) from None
    head = text.lstrip()[:512].lower()
    if head.startswith("<") or "<html" in head or "<script" in head:
        raise IntakeError("not_csv", "This file looks like a web page, not a CSV table.")
    return text


def _delimiter(header: str) -> str:
    counts = {d: header.count(d) for d in (",", ";", "\t")}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] else ","


def _check_header(names: list[str]) -> None:
    if len(names) > MAX_COLUMNS:
        raise IntakeError(
            "malformed_rows", f"The file has {len(names)} columns. truelift reads at most {MAX_COLUMNS}."
        )
    seen: dict[str, int] = {}
    for i, raw in enumerate(names, start=1):
        name = raw.strip()
        if not name:
            raise IntakeError("malformed_rows", f"Column {i} has no name in the header row.")
        if len(name) > MAX_NAME:
            raise IntakeError(
                "malformed_rows", f"The name of column {i} is longer than {MAX_NAME} characters."
            )
        if name.lower() in seen:
            raise IntakeError(
                "malformed_rows",
                f"Columns {seen[name.lower()]} and {i} have the same name. Rename one of them.",
            )
        seen[name.lower()] = i


def _read(text: str) -> tuple[pd.DataFrame, str]:
    first_line = text.split("\n", 1)[0]
    sep = _delimiter(first_line)
    names = next(csv.reader([first_line], delimiter=sep))
    _check_header(names)
    try:
        frame = pd.read_csv(
            io.StringIO(text),
            sep=sep,
            dtype=str,
            skip_blank_lines=True,
            skipinitialspace=True,
            low_memory=False,
        )
    except pd.errors.ParserError as exc:
        m = _PARSER_LINE.search(str(exc))
        if m:
            expected, line, saw = (int(g) for g in m.groups())
            raise IntakeError(
                "malformed_rows",
                f"Line {line} has {saw} values, but the header has {expected} columns. Fix that row and "
                "upload the file again.",
            ) from None
        raise IntakeError("malformed_rows", "Some rows could not be read.") from None
    except (pd.errors.EmptyDataError, ValueError):
        raise IntakeError("malformed_rows", "Some rows could not be read.") from None
    frame.columns = [str(c).strip() for c in frame.columns]
    if frame.empty:
        raise IntakeError("empty_file", "The file has a header row but no data rows.")
    for column in frame.columns:
        frame[column] = frame[column].str.strip()
    return frame, sep


def to_numbers(values: pd.Series, *, decimal_comma: bool) -> pd.Series | None:
    """Floats for a column of text cells, or None when any filled cell is not a finite number."""
    filled = values.dropna()
    numbers = pd.to_numeric(filled, errors="coerce")
    bad = numbers.isna()
    if bad.any() and decimal_comma:
        retry = filled[bad]
        if retry.str.match(_DECIMAL_COMMA).all():
            fixed = retry.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
            numbers = numbers.copy()
            numbers[bad] = pd.to_numeric(fixed, errors="coerce")
            bad = numbers.isna()
    if bad.any() or not np.isfinite(numbers.to_numpy(dtype=float)).all():
        return None
    out = pd.Series(np.nan, index=values.index, dtype=float)
    out[numbers.index] = numbers.astype(float)
    return out


def parse_dates(values: pd.Series) -> list[tuple[str, pd.Series]]:
    """Every format in ``DATE_FORMATS`` that parses all filled cells, with the parsed values."""
    filled = values.dropna()
    if filled.empty:
        return []
    unique = pd.Series(filled.unique())
    found = []
    for fmt in DATE_FORMATS:
        parsed = pd.to_datetime(unique, format=fmt, errors="coerce")
        if parsed.notna().all():
            lookup = dict(zip(unique, parsed, strict=True))
            found.append((fmt, values.map(lookup)))
    return found


def is_weekly(dates: pd.Series) -> bool:
    unique = np.sort(dates.dropna().unique())
    if len(unique) < 2:
        return True
    steps = np.diff(unique).astype("timedelta64[s]").astype(np.int64)
    week = 7 * 24 * 3600
    return bool((steps > 0).all() and (steps % week == 0).all())


def _spacing(dates: pd.Series) -> str:
    unique = np.sort(dates.dropna().unique())
    days = np.diff(unique).astype("timedelta64[D]").astype(np.int64)
    common = int(pd.Series(days).mode().iloc[0])
    return f"{common} day{'s' if common != 1 else ''}"


def _refuse_partial_dates(values: pd.Series) -> None:
    """A date-named column where most cells parse in one format: name the first bad row."""
    filled = values.dropna()
    if filled.empty:
        return
    best: pd.Series | None = None
    for fmt in DATE_FORMATS:
        parsed = pd.to_datetime(filled, format=fmt, errors="coerce")
        if best is None or parsed.notna().sum() > best.notna().sum():
            best = parsed
    if best is not None and best.notna().mean() >= 0.8:
        bad = int(best.isna().idxmax())
        raise IntakeError(
            "malformed_rows",
            f"The date column has {int(best.isna().sum())} values that are not dates, first in {_row(bad)}.",
        )


def _find_dates(frame: pd.DataFrame, decimal_comma: bool) -> tuple[str, str, pd.Series]:
    hinted = [c for c in frame.columns if _DATE_HINT.search(c)]
    others = [c for c in frame.columns if c not in hinted]
    not_weekly: pd.Series | None = None
    for column in [*hinted, *others]:
        values = frame[column]
        if column not in hinted and to_numbers(values, decimal_comma=decimal_comma) is not None:
            continue  # plain numbers are not dates
        candidates = parse_dates(values)
        if not candidates:
            if column in hinted:
                _refuse_partial_dates(values)
            continue
        for fmt, dates in candidates:
            if is_weekly(dates):
                missing = dates.isna()
                if missing.any():
                    raise IntakeError(
                        "malformed_rows",
                        f"{int(missing.sum())} rows have no date, first in {_row(int(missing.idxmax()))}.",
                    )
                return column, fmt, dates
        if not_weekly is None:
            not_weekly = candidates[0][1]
    if not_weekly is not None:
        raise IntakeError(
            "not_weekly",
            f"The dates are mostly {_spacing(not_weekly)} apart, not one week. truelift needs one row "
            "per week and region; add up daily or monthly data to weeks first.",
        )
    raise IntakeError("missing_date", "No column holds dates. truelift needs one row per week and region.")


def _find_keys(
    frame: pd.DataFrame, dates: pd.Series, date_column: str, deny: DenyList, decimal_comma: bool
) -> list[str]:
    """Columns that tell apart rows of the same week: no empty cells, several values within a
    week, and text (or whole numbers under a region or category name). Region-like names come
    first; a column that only relabels a key already taken (population per region) is left out."""
    candidates = []
    for column in frame.columns:
        if column == date_column or deny.is_forbidden(column):
            continue
        values = frame[column]
        if values.isna().any():
            continue
        named = bool(_REGION_HINT.search(column) or _CATEGORY_HINT.search(column))
        numbers = to_numbers(values, decimal_comma=decimal_comma)
        if numbers is not None and not (named and (numbers % 1 == 0).all()):
            continue
        within_week = values.groupby(dates).nunique().max()
        if within_week > 1 or (named and values.nunique() == 1):
            candidates.append(column)

    def rank(column: str) -> tuple[int, int]:
        hint = 0 if _REGION_HINT.search(column) else 1 if _CATEGORY_HINT.search(column) else 2
        return (hint, int(frame.columns.get_loc(column)))

    keys: list[str] = []
    for column in sorted(candidates, key=rank):
        if keys and frame.groupby(keys)[column].nunique().max() <= 1:
            continue  # determined by the keys already taken
        keys.append(column)
    return keys


def read_panel(data: bytes, deny: DenyList | None = None) -> Panel:
    """Parse and check an upload, or raise ``IntakeError``."""
    deny = deny or DenyList()
    text = _decode(data)
    frame, sep = _read(text)
    decimal_comma = sep != ","
    date_column, fmt, dates = _find_dates(frame, decimal_comma)
    keys = _find_keys(frame, dates, date_column, deny, decimal_comma)
    subset = [date_column, *keys]
    duplicated = frame.assign(**{date_column: dates}).duplicated(subset=subset, keep="first")
    if duplicated.any():
        what = "week and region pairs" if keys else "weeks"
        hint = "" if keys else " Add a column that names the region of each row."
        raise IntakeError(
            "duplicate_keys",
            f"Some {what} appear more than once ({int(duplicated.sum())} extra rows, first in "
            f"{_row(int(duplicated.idxmax()))}).{hint}",
        )
    return Panel(
        frame=frame,
        date_column=date_column,
        date_format=fmt,
        dates=dates,
        keys=tuple(keys),
        decimal_comma=decimal_comma,
        deny=deny,
    )


def full_weeks(dates: pd.Series) -> int:
    """Weeks from the first to the last date, counting weeks with no row at all."""
    unique = dates.dropna()
    if unique.empty:
        return 0
    span = (unique.max() - unique.min()).days
    return span // 7 + 1


def gaps(panel: Panel, keys: list[str] | tuple[str, ...]) -> tuple[int, int]:
    """(missing rows, expected rows) for a balanced panel: every week for every key combination."""
    combos = len(panel.frame[list(keys)].drop_duplicates()) if keys else 1
    expected = full_weeks(panel.dates) * combos
    present = len(panel.frame.assign(_d=panel.dates).drop_duplicates(subset=["_d", *keys]))
    return max(expected - present, 0), expected
