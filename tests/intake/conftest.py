"""Fixtures for the intake tests (G07): the real app, middleware, store and intake; offline."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.api.support import BASE, ORIGIN, TOKEN, make_settings
from truelift.api.app import create_app
from truelift.store import ProjectStore


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(make_settings(tmp_path))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    headers = {"Authorization": f"Bearer {TOKEN}", "Origin": ORIGIN}
    with TestClient(app, base_url=BASE, headers=headers, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def store(app: FastAPI) -> ProjectStore:
    return app.state.store


@pytest.fixture
def project(client: TestClient) -> str:
    response = client.post("/api/projects", json={"name": "Pet food chain"})
    assert response.status_code == 201
    return response.json()["id"]


def upload(client: TestClient, project: str, data: bytes, name: str = "sales_panel.csv"):
    return client.post(f"/api/projects/{project}/data", files={"file": (name, data, "text/csv")})
