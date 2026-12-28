"""Upload and mapping flow over the project store (C12, C11, C3; SB11).

``upload`` parses and checks the file first, so a refused file leaves nothing behind. It then
stores the bytes as the next data version, writes the mapping version for that data and files
the profile's observations as pending ``data.md`` proposals, all under the project's lock:

* a new fingerprint always gets its own mapping version. When the columns are the same as the
  previous upload's, the previous roles (and any type the user chose) are carried over; when
  they differ, roles are proposed afresh. Either way the version is marked for review whenever an
  earlier mapping existed, and the DAG built on the old data shows as stale (A4);
* the same bytes uploaded again change nothing.

A mapping version's content holds what the user chose (``assignments``), the check results shown
per column (``checks``, ``issues``) and, only when every check passes, the confirmed form that
identification and the compiler read (``columns``, ``panel``; ``truelift.causal.mapping``).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import asdict
from enum import StrEnum
from typing import Any

from truelift.intake.panel import Panel, read_panel
from truelift.intake.profile import Profile, panel_summary, profile_panel
from truelift.intake.validate import Assignment, MappingCheck, check_mapping, propose_roles
from truelift.store import FactStatus, ProjectStore, Source, SourceKind, VersionKind, VersionStatus
from truelift.store.data import DataRecord, fingerprint_of
from truelift.store.versions import VersionRecord

DATA_FILE = "data.md"
PROFILE_SECTION = "Data profile"
_CACHE_SIZE = 2
_cache: OrderedDict[str, tuple[Panel, Profile]] = OrderedDict()
_cache_lock = threading.Lock()


class MappingState(StrEnum):
    proposed = "proposed"
    confirmed = "confirmed"
    needs_review = "needs_review"


def _remember(fingerprint: str, parsed: tuple[Panel, Profile]) -> None:
    with _cache_lock:
        _cache[fingerprint] = parsed
        _cache.move_to_end(fingerprint)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)


def parse(data: bytes) -> tuple[Panel, Profile]:
    """Read and profile an upload; raises ``IntakeError``. Recent files are kept parsed."""
    fingerprint = fingerprint_of(data)
    with _cache_lock:
        if fingerprint in _cache:
            return _cache[fingerprint]
    panel = read_panel(data)
    parsed = (panel, profile_panel(panel))
    _remember(fingerprint, parsed)
    return parsed


def load(store: ProjectStore, project_id: str, record: DataRecord) -> tuple[Panel, Profile]:
    """The stored upload, parsed again (it passed the checks when it was uploaded)."""
    with _cache_lock:
        if record.fingerprint in _cache:
            return _cache[record.fingerprint]
    return parse(store.data_bytes(project_id, record.version))


def _content(
    panel: Panel, profile: Profile, assignments: list[Assignment], *, review: bool
) -> tuple[dict[str, Any], MappingCheck]:
    check = check_mapping(panel, profile, assignments)
    content: dict[str, Any] = {
        "schema": panel.columns,
        "assignments": [asdict(a) for a in assignments],
        "checks": [asdict(r) for r in check.roles],
        "issues": list(check.issues),
        "review": review,
    }
    if check.ok:
        mapping = check.column_mapping(panel)
        content["columns"] = mapping.model_dump(mode="json")["columns"]
        content["panel"] = panel_summary(panel, mapping).model_dump(mode="json")
    return content, check


def assignments_of(record: VersionRecord) -> list[Assignment]:
    return [Assignment(**a) for a in record.content.get("assignments") or []]


def write_mapping(
    store: ProjectStore,
    project_id: str,
    data: DataRecord,
    assignments: list[Assignment],
    *,
    expected_current: int | None,
    review: bool = False,
) -> int:
    panel, profile = load(store, project_id, data)
    content, _ = _content(panel, profile, assignments, review=review)
    return store.write_version(
        project_id,
        VersionKind.mapping,
        content,
        expected_current=expected_current,
        data_fingerprint=data.fingerprint,
    )


def _propose_observations(store: ProjectStore, project_id: str, profile: Profile) -> None:
    known = {v.proposal.text for v in store.proposals(project_id)}
    known |= {f.text for f in store.knowledge(project_id).facts.values() if f.file == DATA_FILE}
    for obs in profile.observations:
        if obs.text in known:
            continue
        store.propose_fact(
            project_id,
            file=DATA_FILE,
            text=obs.text,
            source=Source(SourceKind.data_profile),
            summary=f"From your data: {obs.text}",
            fact_status=FactStatus.confirmed,
            section=PROFILE_SECTION,
            supports=obs.supports,
        )


def upload(
    store: ProjectStore,
    project_id: str,
    filename: str,
    data: bytes,
    *,
    assignments: list[Assignment] | None = None,
) -> DataRecord:
    """Store ``data`` as the next data version. ``assignments`` replaces the proposed roles
    (the scripted sample project); otherwise roles are carried over or proposed."""
    store.get(project_id)  # 404 before any parsing
    panel, profile = parse(data)
    with store.open(project_id):
        current = store.read_data(project_id)
        if current is not None and current.fingerprint == fingerprint_of(data):
            return current
        record = store.write_data(
            project_id,
            data,
            filename=filename,
            rows=profile.rows,
            columns=len(panel.columns),
            details={
                "date_column": panel.date_column,
                "date_format": panel.date_format,
                "keys": list(panel.keys),
                "profile": profile.to_dict(),
            },
        )
        _remember(record.fingerprint, (panel, profile))
        previous = store.read_version(project_id, VersionKind.mapping)
        same_schema = previous is not None and previous.content.get("schema") == panel.columns
        if assignments is None:
            assignments = (
                assignments_of(previous) if same_schema and previous else propose_roles(panel, profile)
            )
        write_mapping(
            store,
            project_id,
            record,
            assignments,
            expected_current=previous.version if previous else None,
            review=previous is not None,
        )
        _propose_observations(store, project_id, profile)
    return record


def mapping_state(store: ProjectStore, project_id: str, record: VersionRecord) -> MappingState:
    """Confirmed only while the user's confirmation holds for the current data; needs review
    when the data changed under it, its file was edited, or a new upload replaced it."""
    data = store.read_data(project_id)
    if data is None or record.data_fingerprint != data.fingerprint:
        return MappingState.needs_review
    status = store.version_status(project_id, VersionKind.mapping, record.version)
    if status is VersionStatus.confirmed:
        return MappingState.confirmed
    if status is VersionStatus.stale or record.content.get("review"):
        return MappingState.needs_review
    return MappingState.proposed


def recheck(store: ProjectStore, project_id: str, data: DataRecord, record: VersionRecord) -> MappingCheck:
    """Validate the version's assignments against the stored file again (the confirm route)."""
    panel, profile = load(store, project_id, data)
    return check_mapping(panel, profile, assignments_of(record))


def current_fingerprint(store: ProjectStore, project_id: str) -> str | None:
    data = store.read_data(project_id)
    return data.fingerprint if data else None
