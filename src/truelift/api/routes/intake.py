"""Upload, data profile and column mapping (G07; C12, C11, C3, C4; SB11).

Real projects are served by ``truelift.intake`` over the project store:

* ``POST /data`` accepts a ``.csv`` up to the configured size (50 MB by default; the body cap
  is enforced before the route runs, 413). The bytes are checked, not the declared type, then
  parsed, profiled and stored privately in ``<project>/data/vN.csv``. No route serves the file
  back (SB11). Plain-language rejections carry an ``IntakeErrorCode``.
* ``GET /data/profile`` returns the profile of the current upload. Ground-truth columns are
  flagged and carry no statistics (C4).
* ``GET``/``PUT /mapping`` show and change the column roles; each column is checked against the
  file (C12). ``POST /mapping/confirm`` checks the file again and refuses while any role fails.

The demo project (``petfood-de``) still answers from the G02 fakes: an upload named
``<IntakeErrorCode>.csv`` is rejected with that code.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Path, Request, UploadFile, status

from truelift.api.errors import ApiError, error_responses
from truelift.api.fakes import DEMO_PROJECT, FakeStore, check_role
from truelift.api.routes import Fakes
from truelift.api.schemas import (
    ColumnProfile,
    DataProfile,
    DataVersion,
    IntakeErrorCode,
    Mapping,
    MappingIn,
    MappingStatus,
    ProjectId,
    Role,
    RoleCheck,
    SemanticType,
    VersionIn,
)
from truelift.intake import uploads
from truelift.intake.panel import IntakeError
from truelift.intake.profile import Profile
from truelift.intake.validate import Assignment
from truelift.store import ProjectStore, VersionKind
from truelift.store.data import DataRecord
from truelift.store.versions import VersionRecord

router = APIRouter(prefix="/projects/{project_id}", tags=["intake"])

ProjectPath = Annotated[ProjectId, Path()]
_STALE = "The mapping changed since you opened it. Reload and try again."
_FAKE_REJECTIONS = {
    IntakeErrorCode.not_csv: "Only .csv files can be uploaded.",
    IntakeErrorCode.empty_file: "The file is empty.",
    IntakeErrorCode.missing_date: "No column holds dates. truelift needs one row per week and region.",
    IntakeErrorCode.not_weekly: "The dates are not weekly. truelift needs one row per week and region.",
    IntakeErrorCode.duplicate_keys: "Some week and region pairs appear more than once.",
    IntakeErrorCode.malformed_rows: "Some rows could not be read.",
}


def get_store(request: Request) -> ProjectStore:
    return request.app.state.store


Store = Annotated[ProjectStore, Depends(get_store)]


def _reject(code: IntakeErrorCode, message: str | None = None) -> ApiError:
    return ApiError(422, code.value, message or _FAKE_REJECTIONS[code])


def _filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(ch for ch in name if ch.isprintable())[:200]


# --- routes -------------------------------------------------------------------------------


@router.post("/data", status_code=status.HTTP_201_CREATED, responses=error_responses(404, 413, 422))
def upload_data(
    project_id: ProjectPath,
    request: Request,
    store: Store,
    fakes: Fakes,
    file: Annotated[UploadFile, File(description="A weekly panel as CSV.")],
) -> DataVersion:
    name = _filename(file.filename)
    stem, dot, ext = name.rpartition(".")
    if not dot or ext.lower() != "csv":
        raise _reject(IntakeErrorCode.not_csv)
    limit: int = request.app.state.settings.max_upload_bytes
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "payload_too_large", f"The file is larger than {limit // (1024 * 1024) or 1} MB.")
    if project_id == DEMO_PROJECT:
        if not data:
            raise _reject(IntakeErrorCode.empty_file)
        if stem in IntakeErrorCode.__members__:
            raise _reject(IntakeErrorCode(stem))
        return fakes.upload(name, len(data))
    try:
        record = uploads.upload(store, project_id, name, data)
    except IntakeError as exc:
        raise _reject(IntakeErrorCode(exc.code), exc.message) from exc
    return _data_version(record)


@router.get("/data/profile", responses=error_responses(404))
def get_profile(project_id: ProjectPath, store: Store, fakes: Fakes) -> DataProfile:
    if project_id == DEMO_PROJECT:
        return fakes.profile()
    record = _data(store, project_id)
    profile = Profile.from_dict(record.details["profile"])
    return DataProfile(
        data_version=record.version,
        rows=profile.rows,
        weeks=profile.weeks,
        regions=profile.regions,
        columns=[
            ColumnProfile(
                name=c.name,
                semantic_type=SemanticType(c.semantic_type),
                min=c.minimum,
                max=c.maximum,
                missing_share=c.missing_share,
                ground_truth_excluded=c.ground_truth,
            )
            for c in profile.columns
        ],
        observations=[o.text for o in profile.observations],
    )


@router.get("/mapping", responses=error_responses(404))
def get_mapping(project_id: ProjectPath, store: Store, fakes: Fakes) -> Mapping:
    if project_id == DEMO_PROJECT:
        return fakes.mapping
    return _view(store, project_id, _mapping(store, project_id))


@router.put("/mapping", responses=error_responses(404, 409, 422))
def put_mapping(project_id: ProjectPath, body: MappingIn, store: Store, fakes: Fakes) -> Mapping:
    if project_id == DEMO_PROJECT:
        return _fake_put(fakes, body)
    with store.open(project_id):
        record = _mapping(store, project_id)
        if body.expected_version != record.version:
            raise ApiError(409, "stale_version", _STALE)
        data = _data(store, project_id)
        assignments = [
            Assignment(a.column, a.role.value, a.semantic_type.value if a.semantic_type else None)
            for a in body.roles
        ]
        version = uploads.write_mapping(store, project_id, data, assignments, expected_current=record.version)
        new = store.read_version(project_id, VersionKind.mapping, version)
        assert new is not None
        return _view(store, project_id, new)


@router.post("/mapping/confirm", responses=error_responses(404, 409, 422))
def confirm_mapping(project_id: ProjectPath, body: VersionIn, store: Store, fakes: Fakes) -> Mapping:
    if project_id == DEMO_PROJECT:
        return _fake_confirm(fakes, body)
    with store.open(project_id):
        record = _mapping(store, project_id)
        if body.version != record.version:
            raise ApiError(409, "stale_version", _STALE)
        data = _data(store, project_id)
        if record.data_fingerprint != data.fingerprint:
            raise ApiError(
                409, "data_changed", "Your data changed after these roles were proposed. Review them again."
            )
        # C12: check every role against the stored file again, not the saved results.
        check = uploads.recheck(store, project_id, data, record)
        if not check.ok or "columns" not in record.content:
            message = " ".join(check.issues) or "Fix the columns marked in red before confirming."
            raise ApiError(422, "mapping_invalid", message)
        store.confirm_version(project_id, VersionKind.mapping, record.version)
        return _view(store, project_id, record)


# --- helpers ------------------------------------------------------------------------------


def _data_version(record: DataRecord) -> DataVersion:
    return DataVersion(
        version=record.version,
        filename=record.filename,
        fingerprint=record.fingerprint,
        rows=record.rows,
        columns=record.columns,
        uploaded_at=datetime.fromisoformat(record.uploaded_at),
    )


def _data(store: ProjectStore, project_id: str) -> DataRecord:
    record = store.read_data(project_id)
    if record is None:
        raise ApiError(404, "data_not_found", "No data yet. Upload your weekly panel as CSV first.")
    return record


def _mapping(store: ProjectStore, project_id: str) -> VersionRecord:
    record = store.read_version(project_id, VersionKind.mapping)
    if record is None:
        raise ApiError(404, "mapping_not_found", "No column roles yet. Upload your data first.")
    return record


def _view(store: ProjectStore, project_id: str, record: VersionRecord) -> Mapping:
    state = uploads.mapping_state(store, project_id, record)
    return Mapping(
        version=record.version,
        status=MappingStatus(state.value),
        data_fingerprint=record.data_fingerprint or "",
        roles=[
            RoleCheck(
                column=c["column"],
                role=Role(c["role"]),
                ok=bool(c["ok"]),
                reason=c.get("reason"),
                semantic_type=SemanticType(c["semantic_type"]) if c.get("semantic_type") else None,
            )
            for c in record.content.get("checks") or []
        ],
        issues=list(record.content.get("issues") or []),
    )


# --- the demo project's fakes (G02) --------------------------------------------------------


def _fake_put(fakes: FakeStore, body: MappingIn) -> Mapping:
    if body.expected_version != fakes.mapping.version:
        raise ApiError(409, "stale_version", _STALE)
    fakes.mapping = Mapping(
        version=fakes.mapping.version + 1,
        status=MappingStatus.proposed,
        data_fingerprint=fakes.mapping.data_fingerprint,
        roles=[check_role(a) for a in body.roles],
    )
    return fakes.mapping


def _fake_confirm(fakes: FakeStore, body: VersionIn) -> Mapping:
    if body.version != fakes.mapping.version:
        raise ApiError(409, "stale_version", _STALE)
    if not all(r.ok for r in fakes.mapping.roles):
        raise ApiError(422, "mapping_invalid", "Fix the columns marked in red before confirming.")
    fakes.mapping = fakes.mapping.model_copy(update={"status": MappingStatus.confirmed})
    return fakes.mapping
