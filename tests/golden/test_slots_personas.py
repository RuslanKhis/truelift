"""Interview personas answer the slots, and their answers lead where they should (G12/A3, A4).

Offline. Each persona's expected facts go straight to the real DAG builder (G31) and the
identification check (G06), so the personas' stated outcomes are checked, not just written down.
The synthetic persona must reach exactly the confounders in data/sample/truth.yaml (C14).
"""

from __future__ import annotations

import csv
from pathlib import Path

import pytest
import yaml

from truelift.agents.personas import Persona, Variant, load_persona
from truelift.agents.slots import SlotCatalogue, load_slots
from truelift.causal.build import BuildError, build_dag
from truelift.causal.forbidden import DEFAULT as DENY
from truelift.causal.identify import Identification, identify
from truelift.causal.mapping import PanelSummary
from truelift.causal.rules import DEFAULT_ROOT, RulesError, RuleSet, load_rules
from truelift.sample.generator import Switches, generate
from truelift.store.knowledge import Fact, FactStatus

SAMPLE = DEFAULT_ROOT / "data" / "sample"
BASE = SAMPLE / "persona_cmo.yaml"
VARIANTS = sorted((SAMPLE / "personas").glob("*.yaml"))
PRIVATE_PERSONA = DEFAULT_ROOT / "private" / "personas" / "cmo_hackathon.yaml"


@pytest.fixture(scope="module")
def catalogue() -> SlotCatalogue:
    return load_slots()


@pytest.fixture(scope="module")
def rules() -> RuleSet:
    return load_rules()


@pytest.fixture(scope="module")
def vocabulary(rules: RuleSet) -> dict[str, str]:
    return {n.id: n.label for t in rules.templates.values() for n in t.nodes}


def panel_summary(path: Path) -> tuple[list[str], PanelSummary]:
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        header = list(reader.fieldnames or [])
    rates = [float(r["discount_rate"]) for r in rows]
    regions = sorted({r["region"] for r in rows})
    panel = PanelSummary(
        weeks=len({r["week"] for r in rows}),
        regions=len(regions),
        rows=len(rows),
        treated_share=sum(x > 0 for x in rates) / len(rates),
        untreated_share=sum(x == 0 for x in rates) / len(rates),
        treatment_levels=len({x for x in rates if x > 0}),
        gap_share=0.0,
        levels={"region": regions},
    )
    return header, panel


@pytest.fixture(scope="module")
def sample_panel() -> tuple[list[str], PanelSummary]:
    return panel_summary(SAMPLE / "panel.csv")


def run(persona: Persona, facts: list[Fact], rules: RuleSet, vocab: dict, panel: PanelSummary):
    built = build_dag(rules.templates[persona.template], facts, persona.mapping, vocabulary=vocab)
    return built, identify(built.draft.dag, persona.mapping, panel, rules)


def assert_expected(persona: Persona, result: Identification) -> None:
    exp = persona.expected
    assert result.decision == exp.decision, result.blocks
    if exp.decision == "identified":
        assert result.adjustment_set == exp.adjustment_set
        assert result.x_cols == exp.x_cols
    blocks = [{"code": b.code, "node_ids": b.node_ids, "remedies": b.remedies} for b in result.blocks]
    assert blocks == [b.model_dump() for b in exp.blocks]


# --- A3: the synthetic persona answers every required slot ------------------------------------


def test_slots_persona_answers_every_required_slot(catalogue: SlotCatalogue) -> None:
    persona, variant = load_persona(BASE, catalogue)
    assert variant is None
    answered = {a.slot for a in persona.answers}
    assert set(catalogue.required()) <= answered
    for slot in catalogue.required():
        facts = persona.answer(slot).facts
        assert facts and all(f.status == "confirmed" for f in facts), slot


def test_slots_persona_answers_every_slot(catalogue: SlotCatalogue) -> None:
    persona, _ = load_persona(BASE, catalogue)
    assert [a.slot for a in persona.answers] == list(catalogue.slots)


def test_slots_persona_facts_are_store_facts(catalogue: SlotCatalogue) -> None:
    persona, _ = load_persona(BASE, catalogue)
    facts = persona.facts(catalogue)
    assert [f.id for f in facts] == [f"F{i:03d}" for i in range(1, len(facts) + 1)]
    for f in facts:
        assert f.source.quote in {a.says for a in persona.answers}
        assert f.file and f.section


def test_slots_persona_mapping_matches_the_panel(catalogue: SlotCatalogue, sample_panel) -> None:
    persona, _ = load_persona(BASE, catalogue)
    header, _ = sample_panel
    assert [c.name for c in persona.mapping.columns] == header
    truth = yaml.safe_load((SAMPLE / "truth.yaml").read_text(encoding="utf-8"))
    for c in persona.mapping.columns:
        assert (c.role == "ignore") == (c.name in truth["truth_columns"]), c.name


def test_slots_persona_reaches_the_truth(catalogue, rules, vocabulary, sample_panel) -> None:
    """The synthetic persona's answers give exactly the confounders the generator built in, and
    keep the mediator out of the controls (C3, C14)."""
    persona, _ = load_persona(BASE, catalogue)
    built, result = run(persona, persona.facts(catalogue), rules, vocabulary, sample_panel[1])
    assert_expected(persona, result)
    truth = yaml.safe_load((SAMPLE / "truth.yaml").read_text(encoding="utf-8"))
    assert set(result.x_cols) == set(truth["confounders"])
    assert not set(result.x_cols) & set(truth["traps"]["mediators"])
    assert not set(result.x_cols) & set(truth["truth_columns"])
    dag = built.draft.dag
    for node in persona.expected.left_out:
        assert dag.node(node).role == "mediator"
        assert node not in result.adjustment_set
    assert {n.column for n in dag.nodes if n.id in persona.expected.left_out} <= set(
        truth["traps"]["mediators"]
    )


def test_slots_persona_has_no_unexplained_assumptions(catalogue, rules, vocabulary, sample_panel) -> None:
    """Every arrow into the discount rests on something the persona said."""
    persona, _ = load_persona(BASE, catalogue)
    built, _ = run(persona, persona.facts(catalogue), rules, vocabulary, sample_panel[1])
    assumed_into_discount = [e for e in built.draft.edges if e.to == "discount" and e.basis == "assumed"]
    assert assumed_into_discount == []


def test_slots_hackathon_persona_is_not_public() -> None:
    public = [p for p in DEFAULT_ROOT.joinpath("data").rglob("*.yaml") if "hackathon" in p.name.lower()]
    assert public == []
    assert {p.name for p in VARIANTS} == {
        "cmo_contradiction.yaml",
        "cmo_missing_confounder.yaml",
        "cmo_unknown.yaml",
    }


@pytest.mark.private
def test_slots_private_hackathon_persona_loads(catalogue: SlotCatalogue) -> None:
    assert PRIVATE_PERSONA.is_file(), "write the hackathon persona to private/personas/cmo_hackathon.yaml"
    persona, _ = load_persona(PRIVATE_PERSONA, catalogue)
    assert set(catalogue.required()) <= {a.slot for a in persona.answers}


# --- A4: the three difficult variants and their outcomes --------------------------------------


@pytest.fixture(scope="module")
def variants(catalogue: SlotCatalogue) -> dict[str, tuple[Persona, Variant]]:
    out = {}
    for path in VARIANTS:
        persona, variant = load_persona(path, catalogue)
        assert variant is not None
        out[variant.difficulty] = (persona, variant)
    return out


def test_slots_three_difficult_variants(variants) -> None:
    assert set(variants) == {"unknown", "contradiction", "missing_confounder"}


def test_slots_unknown_becomes_assumed_and_shown(
    catalogue, rules, vocabulary, sample_panel, variants
) -> None:
    persona, variant = variants["unknown"]
    changed = [a.slot for a in variant.replace_answers]
    assert changed == ["m2.weather"]
    assert all(f.status == "unknown" for f in persona.answer("m2.weather").facts)
    assert catalogue.slots["m2.weather"].unknown_policy.then == "template_default"
    built, result = run(persona, persona.facts(catalogue), rules, vocabulary, sample_panel[1])
    assert_expected(persona, result)
    assumed = {f"{e.from_} -> {e.to}" for e in built.draft.edges if e.basis == "assumed"}
    assert set(persona.expected.assumed_arrows) <= assumed
    # The base persona answered the question, so the same arrow is not there at all.
    base, _ = load_persona(BASE, catalogue)
    base_built, _ = run(base, base.facts(catalogue), rules, vocabulary, sample_panel[1])
    assert ("weather", "sales") not in {(e.from_, e.to) for e in base_built.draft.edges}


def _conflicting(persona: Persona, catalogue: SlotCatalogue, arrow: str) -> tuple[list[str], list[str]]:
    a, b = (x.strip() for x in arrow.split("->"))
    items = {f"edge({a} -> {b})", f"no-edge({a} -> {b})"}
    first, second = persona.expected.contradiction.slots
    ids = {first: [], second: []}
    for fact in persona.facts(catalogue):
        slot = next(x.slot for i, x in enumerate(persona.answers, 1) if i == fact.source.turn)
        if slot in ids and items & set(fact.supports):
            ids[slot].append(fact.id)
    return ids[first], ids[second]


def test_slots_contradiction_becomes_a_choice(catalogue, rules, vocabulary, sample_panel, variants) -> None:
    persona, _ = variants["contradiction"]
    c = persona.expected.contradiction
    first_ids, second_ids = _conflicting(persona, catalogue, c.arrow)
    assert first_ids and second_ids
    # Both confirmed: building stops and names both facts, so nothing is applied silently.
    with pytest.raises(BuildError, match="disagree") as exc:
        run(persona, persona.facts(catalogue), rules, vocabulary, sample_panel[1])
    for fid in first_ids + second_ids:
        assert fid in str(exc.value)
    # The persona keeps one answer on the choice card; the other becomes contradicted.
    dropped = set(first_ids if c.keep == "second" else second_ids)
    facts = [
        Fact(f.id, f.text, FactStatus.contradicted, f.source, supports=f.supports) if f.id in dropped else f
        for f in persona.facts(catalogue)
    ]
    _, result = run(persona, facts, rules, vocabulary, sample_panel[1])
    assert_expected(persona, result)


def test_slots_missing_confounder_blocks_with_options(
    catalogue, rules, vocabulary, variants, tmp_path
) -> None:
    persona, variant = variants["missing_confounder"]
    # The variant's mapping is the hidden-confounder panel's columns.
    generate(1, tmp_path, Switches(unobserved_confounder=True))
    header, panel = panel_summary(tmp_path / "panel.csv")
    assert [c.name for c in persona.mapping.columns] == header
    truth = yaml.safe_load((tmp_path / "truth.yaml").read_text(encoding="utf-8"))
    hidden = {h["name"] for h in truth["hidden_confounders"]}
    assert set(variant.drop_columns) == hidden
    _, result = run(persona, persona.facts(catalogue), rules, vocabulary, panel)
    assert_expected(persona, result)
    block = result.blocks[0]
    assert "Competitors' promotions" in block.message
    assert set(block.node_ids) == hidden


def test_slots_variant_loader_rejects_unknown_slots(tmp_path: Path, catalogue: SlotCatalogue) -> None:
    data = yaml.safe_load(VARIANTS[0].read_text(encoding="utf-8"))
    data["extends"] = str(BASE)
    data["replace_answers"] = [{"slot": "m4.store_count", "says": "We have none.", "facts": []}]
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(RulesError, match="does not answer"):
        load_persona(path, catalogue)


def test_slots_persona_loader_rejects_proposals_outside_the_slot(
    tmp_path: Path, catalogue: SlotCatalogue
) -> None:
    data = yaml.safe_load(BASE.read_text(encoding="utf-8"))
    data["answers"][0]["facts"][0]["supports"] = ["edge(holiday_weeks -> discount)"]  # m1.business_type
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(RulesError, match="cannot propose"):
        load_persona(path, catalogue)


def test_slots_truth_columns_never_reach_the_diagram(catalogue: SlotCatalogue) -> None:
    for path in [BASE, *VARIANTS]:
        persona, _ = load_persona(path, catalogue)
        for f in persona.facts(catalogue):
            for item in f.supports:
                if item.startswith("column("):
                    assert not DENY.is_forbidden(item[7:-1]), (path.name, item)
