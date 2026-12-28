"""G07/A5, A6 and A7: profile observations become data.md proposals (C11); the variation
thresholds reach identification (C3); ground truth is flagged and kept out of what the gateway
may send (C4, C8). The real app, store, intake and causal core run. Offline."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from tests.intake.conftest import upload
from tests.intake.support import csv, frame, panel
from truelift.agents.payload import build_payload
from truelift.causal.build import DagDraft
from truelift.causal.forbidden import DenyList
from truelift.causal.identify import identify
from truelift.causal.rules import load_rules
from truelift.intake.panel import NameHint, read_panel
from truelift.intake.profile import gateway_sample, panel_summary, profile_panel, semantic_type
from truelift.intake.validate import check_mapping, propose_roles
from truelift.sample.generator import PANEL_FILE, generate
from truelift.store import VersionKind
from truelift.worker.scripted import scripted_dag

# --- A5: observations become pending data.md proposals --------------------------------------


def _winter_policy(week, region, rng) -> float:
    if week.month in (1, 2) or (region == "Hamburg" and rng.random() < 0.6):
        return 0.0
    return float(rng.choice((0.0, 0.05, 0.1, 0.15, 0.2)))


def test_zero_discount_share_by_season_and_region(client, project, store):
    df = frame(rate=_winter_policy, weeks=104)
    df["media_grps"] = df["media_grps"].where(df.index % 25 != 0)  # 4% missing
    upload(client, project, csv(df))
    profile = client.get(f"/api/projects/{project}/data/profile").json()
    texts = profile["observations"]
    assert any(t.startswith("Discounts were zero in") and "January and February" in t for t in texts)
    assert any(t.startswith("Weeks without a discount were most common in Hamburg") for t in texts)
    assert "Values are missing in media_grps (4% of rows)." in texts

    proposals = client.get(f"/api/projects/{project}/proposals").json()
    by_text = {p["new_text"]: p for p in proposals}
    assert set(texts) <= set(by_text)
    for text in texts:
        p = by_text[text]
        assert (p["file"], p["status"], p["kind"]) == ("data.md", "pending", "fact")
    views = {v.proposal.text: v.proposal for v in store.proposals(project)}
    assert views[texts[0]].source.kind == "data profile"
    assert views[texts[0]].supports == ["column(discount_rate)"]
    # Proposals change no knowledge file until the user accepts them (C11).
    assert not [f for f in store.knowledge(project).facts.values() if f.file == "data.md"]


def test_reupload_does_not_repeat_open_proposals(client, project, store):
    upload(client, project, panel(rate=_winter_policy, seed=1))
    first = len(store.proposals(project))
    upload(client, project, panel(rate=_winter_policy, seed=1, weeks=61))
    texts = [v.proposal.text for v in store.proposals(project)]
    assert len(texts) == len(set(texts))
    assert len(texts) >= first


def test_always_on_discount_is_observed():
    p = read_panel(panel(rate=lambda w, r, rng: 0.1))
    texts = [o.text for o in profile_panel(p).observations]
    assert texts[0].startswith("Discounts were above zero in every region-week")


# --- A6: the variation thresholds produce the blocks identification uses --------------------


def _market(tmp_path: Path) -> pd.DataFrame:
    generate(1, tmp_path)
    return pd.read_csv(tmp_path / PANEL_FILE)


def _blocks(df: pd.DataFrame) -> list[str]:
    p = read_panel(csv(df))
    profile = profile_panel(p)
    check = check_mapping(p, profile, propose_roles(p, profile))
    assert check.ok, check
    mapping = check.column_mapping(p)
    dag = DagDraft.from_content(scripted_dag()).dag
    return [b.code for b in identify(dag, mapping, panel_summary(p, mapping), load_rules()).blocks]


def test_the_synthetic_market_is_identified(tmp_path):
    assert _blocks(_market(tmp_path)) == []


@pytest.mark.parametrize(
    ("change", "block"),
    [
        (lambda df: df[df["week"] < sorted(df["week"].unique())[30]], "too_few_weeks"),
        (lambda df: df[df["region"] == "R01"], "too_few_regions"),
        (lambda df: df.assign(discount_rate=(df.index % 25 == 0) * 0.1), "too_few_treated_rows"),
        (lambda df: df.assign(discount_rate=(df.index % 50 != 0) * 0.1), "too_few_untreated_rows"),
        (lambda df: df.assign(discount_rate=(df.index % 3 == 0) * 0.1), "too_few_treatment_levels"),
        (lambda df: df.drop(index=df.index[df.index % 9 == 0]), "panel_gaps"),
    ],
)
def test_thresholds_block_through_identify(tmp_path, change, block):
    assert block in _blocks(change(_market(tmp_path)).reset_index(drop=True))


def test_identification_route_reads_the_profiled_panel(client, project, store, tmp_path):
    df = _market(tmp_path)
    df["discount_rate"] = (df.index % 25 == 0) * 0.1
    upload(client, project, csv(df))
    mapping = client.get(f"/api/projects/{project}/mapping").json()
    assert (
        client.post(
            f"/api/projects/{project}/mapping/confirm", json={"version": mapping["version"]}
        ).status_code
        == 200
    )
    store.write_version(
        project,
        VersionKind.dag,
        scripted_dag(),
        expected_current=None,
        data_fingerprint=mapping["data_fingerprint"],
    )
    result = client.get(f"/api/projects/{project}/dag/identification").json()
    assert result["identified"] is False
    block = next(b for b in result["blocks"] if b["code"] == "too_few_treated_rows")
    assert block["message"].startswith("Only 4% of your region-weeks had a discount. We need at least 10%")


# --- A7: ground truth is flagged and never in the gateway sample ----------------------------


def test_ground_truth_is_flagged_and_left_out(client, project, tmp_path):
    df = _market(tmp_path)
    truth = [c for c in df.columns if DenyList().is_forbidden(c)]
    assert truth  # the synthetic market carries truth_* columns
    upload(client, project, csv(df))
    profile = client.get(f"/api/projects/{project}/data/profile").json()
    flagged = {c["name"]: c for c in profile["columns"] if c["ground_truth_excluded"]}
    assert set(flagged) == set(truth)
    assert all(c["min"] is None and c["max"] is None for c in flagged.values())
    assert not any(t in o for t in truth for o in profile["observations"])
    roles = {r["column"]: r["role"] for r in client.get(f"/api/projects/{project}/mapping").json()["roles"]}
    assert all(roles[t] == "ignore" for t in truth)

    p = read_panel(csv(df))
    sample = gateway_sample(p, profile_panel(p))
    assert len(sample["sample_rows"]) == 20
    for part in (sample["columns"], sample["summary"], *sample["sample_rows"]):
        names = [c["name"] for c in part] if isinstance(part, list) else list(part)
        assert not any(DenyList().is_forbidden(n) for n in names)
    payload = build_payload(**sample)  # the gateway's own checks accept it
    assert set(payload.categories) == {"columns", "summary", "sample_rows"}


def test_sidecar_truth_columns_are_excluded_too():
    deny = DenyList(["uplift_secret"])
    df = frame().assign(uplift_secret=1.0)
    p = read_panel(csv(df), deny=deny)
    profile = profile_panel(p)
    assert profile.column("uplift_secret").ground_truth
    assert "uplift_secret" not in gateway_sample(p, profile)["summary"]


# --- semantic types ------------------------------------------------------------------------


def test_name_hints_match_at_word_starts():
    assert not NameHint("count").search("discount_rate")
    assert NameHint("rate").search("DiscountRate")
    assert NameHint("grp").search("media grps")


def test_semantic_types_of_the_synthetic_market(tmp_path):
    p = read_panel(csv(_market(tmp_path)))
    kinds = {c: semantic_type(p, c) for c in p.columns if not p.deny.is_forbidden(c)}
    assert kinds == {
        "week": "date",
        "region": "key",
        "population": "count",
        "weighted_distribution": "rate",
        "media_grps": "index",
        "holiday": "flag",
        "season_index": "index",
        "competitor_promo": "rate",
        "discount_rate": "rate",
        "discount_spend": "money",
        "store_traffic": "count",
        "revenue": "money",
    }
