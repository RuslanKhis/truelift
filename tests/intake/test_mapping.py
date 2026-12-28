"""G07/A3 and A4: role validation gates confirmation; a new fingerprint sends the mapping and the
DAG back to review (C12, C1). The real app, store and intake run. Offline."""

from __future__ import annotations

import pytest

from tests.intake.conftest import upload
from tests.intake.support import csv, frame, panel
from truelift.store import VersionKind
from truelift.worker.scripted import scripted_dag


def _mapping(client, project):
    return client.get(f"/api/projects/{project}/mapping").json()


def _roles(mapping) -> dict[str, dict]:
    return {r["column"]: r for r in mapping["roles"]}


def _put(client, project, version, roles):
    return client.put(
        f"/api/projects/{project}/mapping",
        json={"expected_version": version, "roles": [{"column": c, **v} for c, v in roles.items()]},
    )


def _assignments(mapping) -> dict[str, dict]:
    return {r["column"]: {"role": r["role"]} for r in mapping["roles"]}


# --- A3: a failing role cannot be confirmed -------------------------------------------------


def test_proposed_roles_pass_and_confirm(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    assert mapping["status"] == "proposed" and mapping["issues"] == []
    roles = _roles(mapping)
    assert {c: r["role"] for c, r in roles.items()} == {
        "week": "date",
        "region": "region",
        "revenue": "outcome",
        "discount_rate": "treatment_rate",
        "discount_spend": "treatment_spend",
        "population": "population",
        "holiday": "control",
        "media_grps": "control",
        "notes": "ignore",
        "truth_roi": "ignore",
    }
    assert all(r["ok"] for r in roles.values())
    assert roles["discount_rate"]["semantic_type"] == "rate"
    r = client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"


@pytest.mark.parametrize(
    ("change", "column", "role", "reason"),
    [
        (
            lambda df: df.assign(discount_rate=df["discount_rate"] * 100),
            "discount_rate",
            "treatment_rate",
            "between 0 and 1",
        ),
        (
            lambda df: df.assign(discount_spend=df["discount_spend"].where(df.index != 3, -5)),
            "discount_spend",
            "treatment_spend",
            "zero or more",
        ),
        (
            lambda df: df.assign(revenue=df["revenue"].astype(str).where(df.index != 9, "n/a?")),
            "revenue",
            "outcome",
            "Sales must be numbers",
        ),
        (
            lambda df: df.assign(population=df["population"].where(df.index != 0, 0)),
            "population",
            "population",
            "above zero",
        ),
    ],
)
def test_role_rule_violations_block_confirmation(client, project, change, column, role, reason):
    upload(client, project, csv(change(frame())))
    mapping = _mapping(client, project)
    roles = _assignments(mapping)
    roles[column] = {"role": role}
    mapping = _put(client, project, mapping["version"], roles).json()
    check = _roles(mapping)[column]
    assert check["ok"] is False and reason in check["reason"]
    r = client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]})
    assert r.status_code == 422 and r.json()["code"] == "mapping_invalid"
    assert _mapping(client, project)["status"] == "proposed"


def test_ground_truth_and_text_columns_cannot_be_controls(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    roles = _assignments(mapping) | {"truth_roi": {"role": "control"}, "notes": {"role": "control"}}
    checks = _roles(_put(client, project, mapping["version"], roles).json())
    assert checks["truth_roi"]["reason"] == "This is a ground-truth column and is always excluded."
    assert "must hold numbers" in checks["notes"]["reason"]


def test_a_missing_role_is_a_mapping_issue(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    roles = _assignments(mapping) | {"revenue": {"role": "ignore"}}
    mapping = _put(client, project, mapping["version"], roles).json()
    assert mapping["issues"] == ["Choose the column that holds sales."]
    r = client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]})
    assert (r.status_code, r.json()["message"]) == (422, "Choose the column that holds sales.")


def test_two_columns_for_one_role_and_unknown_columns(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    roles = _assignments(mapping) | {"media_grps": {"role": "outcome"}, "ghost": {"role": "control"}}
    checks = _put(client, project, mapping["version"], roles).json()["roles"]
    by = {c["column"]: c for c in checks}
    assert by["ghost"]["reason"] == "This column is not in the uploaded file."
    assert "Only one column can be sales" in (by["media_grps"]["reason"] or by["revenue"]["reason"])


def test_keys_must_be_unique_for_the_mapped_roles(client, project):
    upload(client, project, panel(categories=("Dry food", "Wet food")))
    mapping = _mapping(client, project)
    roles = _assignments(mapping) | {"product": {"role": "ignore"}}
    checks = _roles(_put(client, project, mapping["version"], roles).json())
    assert checks["region"]["ok"] is False
    assert "week and region combinations appear more than once" in checks["region"]["reason"]


def test_a_type_that_does_not_fit_the_role_is_refused(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    roles = _assignments(mapping)
    roles["media_grps"] = {"role": "control", "semantic_type": "money"}
    roles["revenue"] = {"role": "outcome", "semantic_type": "rate"}
    checks = _roles(_put(client, project, mapping["version"], roles).json())
    assert checks["media_grps"]["ok"] and checks["media_grps"]["semantic_type"] == "money"
    assert checks["revenue"]["ok"] is False and "cannot have the type rate" in checks["revenue"]["reason"]


def test_confirm_checks_the_file_again_not_the_saved_results(client, project, store):
    upload(client, project, csv(frame().assign(discount_rate=lambda d: d["discount_rate"] * 100)))
    record = store.read_version(project, VersionKind.mapping)
    # A hand-edited version that claims every role passed.
    forged = dict(record.content)
    forged["checks"] = [{**c, "ok": True, "reason": None} for c in forged["checks"]]
    forged["issues"] = []
    forged["columns"] = [{"name": "week", "role": "date", "type": "date"}] * 1
    store.write_version(
        project,
        VersionKind.mapping,
        forged,
        expected_current=record.version,
        data_fingerprint=record.data_fingerprint,
    )
    r = client.post(f"/api/projects/{project}/mapping/confirm", json={"version": record.version + 1})
    assert r.status_code == 422 and r.json()["code"] == "mapping_invalid"


def test_stale_versions_are_409(client, project):
    upload(client, project, panel())
    mapping = _mapping(client, project)
    assert _put(client, project, mapping["version"] + 1, _assignments(mapping)).status_code == 409
    r = client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"] + 1})
    assert r.status_code == 409


def test_no_data_yet_is_404(client, project):
    assert client.get(f"/api/projects/{project}/mapping").json()["code"] == "mapping_not_found"
    assert client.get(f"/api/projects/{project}/data/profile").json()["code"] == "data_not_found"


# --- A4: a new fingerprint sends the mapping and the DAG back to review ---------------------


def _confirmed_project(client, project, store) -> dict:
    upload(client, project, panel(seed=1))
    mapping = _mapping(client, project)
    roles = _assignments(mapping)
    roles["media_grps"] = {"role": "control", "semantic_type": "money"}  # the user's own choice
    mapping = _put(client, project, mapping["version"], roles).json()
    client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]})
    store.write_version(
        project,
        VersionKind.dag,
        scripted_dag(),
        expected_current=None,
        data_fingerprint=mapping["data_fingerprint"],
    )
    store.confirm_version(project, VersionKind.dag, 1)
    assert client.get(f"/api/projects/{project}/dag").json()["status"] == "confirmed"
    assert _mapping(client, project)["status"] == "confirmed"
    return mapping


def test_new_data_with_the_same_columns_carries_the_roles_over(client, project, store):
    before = _confirmed_project(client, project, store)
    r = upload(client, project, panel(seed=2))
    assert r.json()["version"] == 2
    after = _mapping(client, project)
    assert after["version"] == before["version"] + 1
    assert after["status"] == "needs_review"
    assert after["data_fingerprint"] == r.json()["fingerprint"] != before["data_fingerprint"]
    assert {c: x["role"] for c, x in _roles(after).items()} == {
        c: x["role"] for c, x in _roles(before).items()
    }
    assert _roles(after)["media_grps"]["semantic_type"] == "money"  # carried over
    assert client.get(f"/api/projects/{project}/dag").json()["status"] == "stale"

    # Confirming again clears the review; the DAG stays stale until it is rebuilt.
    client.post(f"/api/projects/{project}/mapping/confirm", json={"version": after["version"]})
    assert _mapping(client, project)["status"] == "confirmed"
    assert client.get(f"/api/projects/{project}/dag").json()["status"] == "stale"


def test_new_data_with_other_columns_gets_a_fresh_proposal(client, project, store):
    _confirmed_project(client, project, store)
    upload(client, project, csv(frame(seed=3).drop(columns=["media_grps"])))
    after = _mapping(client, project)
    assert after["status"] == "needs_review"
    assert "media_grps" not in _roles(after)
    assert all(
        r["semantic_type"] != "money" or r["column"] in ("revenue", "discount_spend") for r in after["roles"]
    )


def test_the_run_gate_refuses_the_old_dag_after_new_data(client, project, store):
    from truelift.causal.rules import load_rules
    from truelift.worker.gate import GateRefused, admit

    _confirmed_project(client, project, store)
    upload(client, project, panel(seed=2))
    mapping = _mapping(client, project)
    client.post(f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]})
    with store.open(project) as folder, pytest.raises(GateRefused) as info:
        admit(folder, 1, "quick", load_rules())
    assert info.value.code == "data_changed"
