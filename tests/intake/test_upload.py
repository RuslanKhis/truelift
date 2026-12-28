"""G07/A1 and A2: upload checks, private storage and panel detection (C12, SB11). Offline."""

from __future__ import annotations

import hashlib
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.api.support import BASE, ORIGIN, TOKEN, api_calls, make_settings
from tests.intake.conftest import upload
from tests.intake.support import MARKER, csv, frame, panel
from truelift.api.app import create_app
from truelift.api.settings import Settings
from truelift.intake.panel import IntakeError, read_panel
from truelift.store import VersionKind
from truelift.store import files as store_files

# --- A1: type, size, private storage, atomic write ------------------------------------------


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("panel.xlsx", b"PK\x03\x04 a zip archive"),
        ("panel", b"week,region\n"),
        ("panel.csv", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"),
        ("panel.csv", b"<!doctype html><html><script>alert(1)</script></html>"),
        ("panel.csv", b"  <svg onload=alert(1)>"),
    ],
)
def test_only_csv_text_is_accepted(client, project, store, name, data):
    r = upload(client, project, data, name)
    assert r.status_code == 422
    assert r.json()["code"] == "not_csv"
    assert store.read_data(project) is None


def test_oversize_file_is_413_with_a_message(tmp_path):
    app = create_app(make_settings(tmp_path, max_upload_bytes=1024 * 1024))
    headers = {"Authorization": f"Bearer {TOKEN}", "Origin": ORIGIN}
    with TestClient(app, base_url=BASE, headers=headers) as c:
        pid = c.post("/api/projects", json={"name": "Big"}).json()["id"]
        big = panel(weeks=60) * 80
        assert len(big) > 1024 * 1024
        r = upload(c, pid, big)
        assert r.status_code == 413
        assert r.json()["message"] == "The file is larger than 1 MB. Upload a smaller CSV."
        assert app.state.store.read_data(pid) is None


def test_upload_limit_is_configurable(monkeypatch):
    monkeypatch.setenv("TRUELIFT_MAX_UPLOAD_MB", "5")
    assert Settings.from_env(port=1, launch_token=TOKEN).max_upload_bytes == 5 * 1024 * 1024
    monkeypatch.setenv("TRUELIFT_MAX_UPLOAD_MB", "lots")
    assert Settings.from_env(port=1, launch_token=TOKEN).max_upload_bytes == 50 * 1024 * 1024


def test_accepted_file_is_stored_privately_and_never_served(client, project, store, app):
    data = panel()
    r = upload(client, project, data, name="../../etc/sales_panel.csv")
    assert r.status_code == 201
    body = r.json()
    assert body["version"] == 1
    assert body["filename"] == "sales_panel.csv"  # no path from the client survives
    assert body["fingerprint"] == "sha256:" + hashlib.sha256(data).hexdigest()
    assert (body["rows"], body["columns"]) == (240, 10)

    stored = store.projects_dir / project / "data" / "v1.csv"
    assert stored.read_bytes() == data  # byte for byte, inside the project folder
    web_dir = app.state.settings.web_dir
    assert not web_dir.exists() or not any(web_dir.rglob("*.csv"))

    # No API route, documented or not, returns the file's content (SB11).
    for method, path in api_calls(app):
        if method != "GET":
            continue
        response = client.get(path.replace("petfood-de", project))
        assert MARKER not in response.text, path
        assert "text/csv" not in response.headers.get("content-type", ""), path
    for path in (f"/{project}/data/v1.csv", "/data/v1.csv", f"/api/projects/{project}/data/v1.csv"):
        response = client.get(path)
        assert MARKER not in response.text


def test_same_bytes_again_make_no_new_version(client, project):
    data = panel()
    first = upload(client, project, data).json()
    again = upload(client, project, data).json()
    assert again == first
    assert client.get(f"/api/projects/{project}").json()["data_version"] == 1


def test_a_failed_write_leaves_no_version_behind(client, project, store, monkeypatch):
    real = store_files._replace

    def fail_on_pointer(src, dst):
        if str(dst).endswith("current") and "data" in str(dst):
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(store_files, "_replace", fail_on_pointer)
    r = upload(client, project, panel())
    assert r.status_code == 500
    assert r.json()["code"] == "save_failed"
    monkeypatch.setattr(store_files, "_replace", real)
    assert store.read_data(project) is None
    data_dir = store.projects_dir / project / "data"
    assert not any(data_dir.glob("v*")) if data_dir.exists() else True
    assert store.read_version(project, VersionKind.mapping) is None


def test_unknown_project_is_404(client):
    assert upload(client, "no-such-project", panel()).status_code == 404


# --- A2: panel detection and plain-language errors ------------------------------------------


def _refusal(data: bytes) -> IntakeError:
    with pytest.raises(IntakeError) as info:
        read_panel(data)
    assert MARKER not in info.value.message  # never echoes a cell
    return info.value


def test_weekly_region_panel_is_detected():
    p = read_panel(panel())
    assert (p.date_column, p.date_format, p.keys) == ("week", "%Y-%m-%d", ("region",))


def test_region_and_category_keys_are_detected():
    p = read_panel(panel(categories=("Dry food", "Wet food")))
    assert p.keys == ("region", "product")


def test_semicolon_decimal_comma_and_day_first_dates():
    df = frame()
    df["week"] = pd.to_datetime(df["week"]).dt.strftime("%d.%m.%Y")
    p = read_panel(csv(df, sep=";", decimal=","))
    assert p.date_format == "%d.%m.%Y"
    assert p.numbers("revenue").notna().all()


@pytest.mark.parametrize(
    ("change", "code", "words"),
    [
        (lambda df: df.drop(columns=["week"]), "missing_date", "No column holds dates"),
        (
            lambda df: df.assign(
                week=[(date(2025, 1, 6) + timedelta(days=i // 4)).isoformat() for i in range(len(df))]
            ),
            "not_weekly",
            "1 day apart",
        ),
        (
            lambda df: df.assign(
                week=[date(2020 + (i // 48), 1 + (i // 4) % 12, 1).isoformat() for i in range(len(df))]
            ),
            "not_weekly",
            "not one week",
        ),
        (
            lambda df: pd.concat([df, df.iloc[[7]]]),
            "duplicate_keys",
            "week and region pairs appear more than once",
        ),
        (lambda df: df.drop(columns=["region"]), "duplicate_keys", "Add a column that names the region"),
        (
            lambda df: df.assign(week=df["week"].where(df.index != 30, "soon")),
            "malformed_rows",
            "data row 31",
        ),
        (
            lambda df: df.assign(week=df["week"].where(df.index != 12, None)),
            "malformed_rows",
            "1 rows have no date",
        ),
    ],
)
def test_panel_problems_are_refused_in_plain_words(change, code, words):
    error = _refusal(csv(change(frame())))
    assert error.code == code
    assert words in error.message


def test_ragged_row_names_its_line():
    text = panel().decode().splitlines()
    text[5] += ",extra"
    error = _refusal(("\n".join(text) + "\n").encode())
    assert error.code == "malformed_rows"
    assert error.message.startswith("Line 6 has 11 values, but the header has 10 columns.")


@pytest.mark.parametrize(
    ("data", "code", "words"),
    [
        (b"", "empty_file", "The file is empty."),
        (b"week,region,revenue\n", "empty_file", "no data rows"),
        ("week,région\n2025-01-06,Bayern\n".encode("latin-1"), "malformed_rows", "CSV UTF-8"),
        (b"week,region,week\n2025-01-06,Bayern,1\n", "malformed_rows", "same name"),
        (b"week,,revenue\n2025-01-06,Bayern,1\n", "malformed_rows", "Column 2 has no name"),
    ],
)
def test_unreadable_files_are_refused(data, code, words):
    error = _refusal(data)
    assert (error.code, words in error.message) == (code, True)


def test_gaps_are_measured_not_refused(client, project):
    df = frame()
    df = df.drop(index=df.index[(df["region"] == "Berlin") & (df.index % 7 == 0)])
    r = upload(client, project, csv(df))
    assert r.status_code == 201
    profile = client.get(f"/api/projects/{project}/data/profile").json()
    assert profile["weeks"] == 60 and profile["regions"] == 4
    assert any("expected rows" in o and "are missing" in o for o in profile["observations"])


def test_api_refusal_carries_the_intake_code(client, project):
    r = upload(client, project, csv(frame().drop(columns=["week"])))
    assert r.status_code == 422
    assert r.json()["code"] == "missing_date"
    assert r.json()["message"] == "No column holds dates. truelift needs one row per week and region."
