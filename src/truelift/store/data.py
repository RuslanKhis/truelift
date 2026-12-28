"""Uploaded data versions: ``data/vN.csv`` with its record ``data/vN.yaml`` and a pointer (C12, SB11).

The CSV is kept byte for byte as the user uploaded it, so its fingerprint (``sha256:<hex>`` of
the bytes) is the one the run gate checks (``truelift.worker.gate``). The record holds the
upload's file name, counts and the details intake measured (``details``, owned by
``truelift.intake``). A write puts the CSV, the record and the pointer down in one transaction,
so a failure leaves the previous version current and no half-written file behind.

Nothing here serves a file: the CSV is read only by intake and the worker, never sent to the
browser (SB11).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from truelift.store.errors import NotFound, ParseFailed, ParseIssue
from truelift.store.files import Transaction
from truelift.store.folder import ProjectFolder

DATA_DIR = "data"
_RECORD = re.compile(r"^v([0-9]{1,6})\.yaml$")
_POINTER = re.compile(r"^v([0-9]{1,6})\n?$")


def fingerprint_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class DataRecord:
    version: int
    filename: str
    fingerprint: str
    rows: int
    columns: int
    uploaded_at: str
    details: dict[str, Any]


class DataVersions:
    def __init__(self, folder: ProjectFolder):
        self.root = folder.root
        self.dir = folder.root / DATA_DIR
        self.pointer = self.dir / "current"

    def current(self) -> int | None:
        try:
            text = self.pointer.read_text()
        except FileNotFoundError:
            return None
        m = _POINTER.match(text)
        if not m or not (self.dir / f"v{m.group(1)}.yaml").exists():
            raise ParseFailed(
                [ParseIssue(f"{DATA_DIR}/current", 1, "Expected an existing version such as v3.")]
            )
        return int(m.group(1))

    def all(self) -> list[int]:
        return sorted(int(m.group(1)) for p in self.dir.glob("v*.yaml") if (m := _RECORD.match(p.name)))

    def csv_path(self, version: int) -> Path:
        return self.dir / f"v{version}.csv"

    def read(self, version: int) -> DataRecord:
        name = f"v{version}.yaml"
        try:
            raw = (self.dir / name).read_bytes()
        except FileNotFoundError:
            raise NotFound(f"No data version {version}.", code="data_not_found") from None
        try:
            data = yaml.safe_load(raw)
            return DataRecord(
                version=int(data["version"]),
                filename=str(data["filename"]),
                fingerprint=str(data["fingerprint"]),
                rows=int(data["rows"]),
                columns=int(data["columns"]),
                uploaded_at=str(data["uploaded_at"]),
                details=dict(data.get("details") or {}),
            )
        except (yaml.YAMLError, KeyError, TypeError, ValueError) as exc:
            raise ParseFailed(
                [ParseIssue(f"{DATA_DIR}/{name}", 1, "This data record is not valid.")]
            ) from exc

    def write(
        self,
        data: bytes,
        *,
        filename: str,
        rows: int,
        columns: int,
        details: dict[str, Any],
        now: datetime,
    ) -> DataRecord:
        version = max(self.all(), default=0) + 1
        record = DataRecord(
            version=version,
            filename=filename,
            fingerprint=fingerprint_of(data),
            rows=rows,
            columns=columns,
            uploaded_at=now.isoformat(),
            details=details,
        )
        envelope = {
            "version": record.version,
            "filename": record.filename,
            "fingerprint": record.fingerprint,
            "rows": record.rows,
            "columns": record.columns,
            "uploaded_at": record.uploaded_at,
            "details": record.details,
        }
        txn = Transaction(self.root)
        txn.write(f"{DATA_DIR}/v{version}.csv", data)
        txn.write(
            f"{DATA_DIR}/v{version}.yaml",
            yaml.safe_dump(envelope, sort_keys=False, allow_unicode=True).encode(),
        )
        txn.write(f"{DATA_DIR}/current", f"v{version}\n".encode())
        txn.commit()
        return record
