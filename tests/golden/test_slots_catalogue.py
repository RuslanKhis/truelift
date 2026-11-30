"""The interview's slot catalogue, templates/slots.yaml (G12/A1, A2; C3, C11). Offline."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from truelift.agents.slots import (
    DEFAULT_PATH,
    NOT_SURE,
    SOMETHING_ELSE,
    SlotCatalogue,
    is_open_question,
    load_slots,
    phrasing_problem,
)
from truelift.causal.rules import RulesError, RuleSet, load_rules

# Design section 5, "Interview design": the eight modules, in order.
MODULE_TITLES = [
    "Business and channel",
    "Market and calendar",
    "How discounts are decided",
    "Other sales drivers",
    "What a discount changes",
    "Where and when it differs",
    "Economics",
    "Data check-back",
]

# What each design module's slot must set in the diagram (design section 5, "Slot -> DAG meaning").
MODULE_EFFECTS = {
    "m1": {"template_choice", "context"},
    "m2": {"edges"},
    "m3": {"edges"},
    "m4": {"edges"},
    "m5": {"mediators"},
    "m6": {"modifiers"},
    "m7": {"threshold", "spend_meaning"},
    "m8": {"columns", "data_gaps", "edges"},
}

# The slots identification cannot do without: the business type, the market's units, the
# calendar and seasons, how discounts are decided, other sales drivers, what a discount changes,
# the spend column and the column meanings.
REQUIRED = {
    "m1.business_type",
    "m1.market_units",
    "m2.calendar_events",
    "m2.seasons",
    "m3.discount_drivers",
    "m4.sales_drivers",
    "m5.discount_side_effects",
    "m7.spend_recording",
    "m8.column_meanings",
}


@pytest.fixture(scope="module")
def catalogue() -> SlotCatalogue:
    return load_slots()


@pytest.fixture(scope="module")
def rules() -> RuleSet:
    return load_rules()


@pytest.fixture
def raw() -> dict:
    return yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))


def write(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "slots.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return path


# --- shape ------------------------------------------------------------------------------------


def test_slots_eight_modules_from_the_design(catalogue: SlotCatalogue) -> None:
    assert [m.title for m in catalogue.modules] == MODULE_TITLES
    for m in catalogue.modules:
        kinds = {s.dag_effect.kind for s in m.slots}
        assert kinds <= MODULE_EFFECTS[m.id], (m.id, kinds)


def test_slots_required_set(catalogue: SlotCatalogue) -> None:
    assert set(catalogue.required()) == REQUIRED


def test_slots_template_loader_still_skips_the_catalogue(rules: RuleSet) -> None:
    # templates/ holds slots.yaml beside the business templates; the template loader ignores it.
    assert "slots" not in rules.templates


# --- A1: every template edge is confirmable, every slot names its DAG effect ------------------


def test_slots_every_template_edge_is_confirmable(catalogue: SlotCatalogue, rules: RuleSet) -> None:
    missing = sorted(
        f"{t.id}: {e.from_} -> {e.to} ({s})"
        for t in rules.templates.values()
        for e in t.edges
        for s in e.confirmed_by
        if s not in catalogue.slots
    )
    assert not missing


def test_slots_confirming_slots_change_arrows(catalogue: SlotCatalogue, rules: RuleSet) -> None:
    """A slot named in a template's confirmed_by is one whose answers change arrows."""
    for t in rules.templates.values():
        for e in t.edges:
            for s in e.confirmed_by:
                assert catalogue.slots[s].dag_effect.kind in ("edges", "mediators"), (t.id, e, s)


def test_slots_mediator_slots_confirm_only_what_the_discount_changes(
    catalogue: SlotCatalogue, rules: RuleSet
) -> None:
    for t in rules.templates.values():
        mediators = {n.id for n in t.nodes if n.role == "mediator"}
        for e in t.edges:
            if any(catalogue.slots[s].dag_effect.kind == "mediators" for s in e.confirmed_by):
                assert {e.from_, e.to} & mediators, (t.id, e.from_, e.to)
            elif {e.from_, e.to} & mediators:
                pytest.fail(
                    f"{t.id}: {e.from_} -> {e.to} touches a mediator but no module-5 slot confirms it"
                )


def test_slots_every_arrow_slot_is_used(catalogue: SlotCatalogue, rules: RuleSet) -> None:
    used = set().union(*(t.slot_ids() for t in rules.templates.values()))
    unused = {s for s, v in catalogue.slots.items() if v.dag_effect.kind in ("edges", "mediators")} - used
    # Data-profile probes can explain any pattern, so no template names them.
    assert unused == {"m8.profile_probes"}


def test_slots_every_slot_names_its_effect_and_where_it_is_recorded(catalogue: SlotCatalogue) -> None:
    for s in catalogue.slots.values():
        assert s.dag_effect.summary.strip() and s.establishes.strip()
        assert s.records_to.file in ("business.md", "market.md", "data.md")


def test_slots_unknown_policy_follows_the_design(catalogue: SlotCatalogue) -> None:
    """Arrow slots fall back to the template default, shown as assumed; the margin to its
    stated default; the slots without which nothing can be built ask again."""
    for s in catalogue.slots.values():
        policy = s.unknown_policy.then
        if s.dag_effect.kind in ("edges", "mediators") and s.id != "m8.profile_probes":
            assert policy == "template_default", s.id
    assert catalogue.slots["m7.margin"].unknown_policy.then == "default_value"
    assert "1.0" in (catalogue.slots["m7.margin"].unknown_policy.default or "")
    for s in ("m1.business_type", "m1.market_units", "m7.spend_recording"):
        assert catalogue.slots[s].unknown_policy.then == "ask_again"


# --- A2: open first, balanced options with "Not sure", no hint --------------------------------


def test_slots_open_question_first_and_balanced_follow_up(catalogue: SlotCatalogue) -> None:
    for s in catalogue.slots.values():
        assert all(is_open_question(q) for q in s.open_questions), s.id
        assert s.follow_up.choices[-2:] == [NOT_SURE, SOMETHING_ELSE], s.id
        assert len(s.follow_up.choices) - 2 >= 3, s.id
        assert 2 <= len(s.open_questions) <= 3, s.id


def test_slots_no_statistics_words_or_leading_wording(catalogue: SlotCatalogue) -> None:
    problems = [(s.id, t, phrasing_problem(t)) for s in catalogue.slots.values() for t in s.phrasings()]
    assert [p for p in problems if p[2]] == []


def test_slots_design_examples_are_kept(catalogue: SlotCatalogue) -> None:
    """The design's example opening questions are the catalogue's first phrasings."""
    s = catalogue.slots
    assert (
        s["m1.business_type"].open_questions[0]
        == "Walk me through how a customer ends up buying your product."
    )
    assert (
        s["m2.calendar_events"].open_questions[0]
        == "Which times of year are busiest or quietest for you, and why?"
    )
    assert s["m3.discount_drivers"].open_questions[0].startswith("Think of the last few discounts you ran.")
    assert s["m4.sales_drivers"].open_questions[0] == "Apart from discounts, what moves your weekly sales?"
    assert (
        s["m5.discount_side_effects"].open_questions[0].startswith("When a discount runs, what else changes")
    )
    assert s["m6.effect_modifiers"].open_questions[0].startswith("Do you think discounts work better")
    assert s["m7.margin"].open_questions[0] == "Roughly what share of each sale is gross margin?"


@pytest.mark.parametrize(
    ("text", "open_"),
    [
        ("What made you decide on those weeks?", True),
        ("Walk me through how a customer buys.", True),
        ("Do you think discounts work better in summer?", True),
        ("Do you discount around the holidays?", False),
        ("Is your margin above 40%?", False),
        ("Are there local events?", False),
    ],
)
def test_slots_open_question_rule(text: str, open_: bool) -> None:
    assert is_open_question(text) is open_


@pytest.mark.parametrize(
    "text",
    [
        "Is that a confounder for you?",
        "Which mediator do you see?",
        "Do discounts cause sales, so we can run the analysis?",
        "Surely you discount at Christmas?",
        "You discount around holidays, right?",
        "What would let the DAG pass?",
    ],
)
def test_slots_phrasing_problems_are_caught(text: str) -> None:
    assert phrasing_problem(text)


def first_slot(d: dict, module: int) -> dict:
    return d["modules"][module]["slots"][0]


UNBALANCED = ["Yes", "No", "Not sure", "Something else", "Maybe"]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda d: first_slot(d, 2)["open_questions"].insert(0, "Do you discount at Christmas?"),
         "is not an open question"),
        (lambda d: first_slot(d, 2)["follow_up"]["choices"].remove("Not sure"), "Not sure"),
        (lambda d: first_slot(d, 2)["follow_up"].update(choices=UNBALANCED), "Not sure"),
        (lambda d: first_slot(d, 4)["open_questions"].append("Which mediators does a discount create?"),
         "statistics word"),
        (lambda d: first_slot(d, 2)["open_questions"].append("Which reasons, so we can run the analysis?"),
         "leading wording"),
        (lambda d: first_slot(d, 0)["records_to"].update(section="Pricing"), "no section"),
        (lambda d: d["modules"][1]["slots"].append(copy.deepcopy(first_slot(d, 1))), "appears twice"),
        (lambda d: d["modules"].pop(), "m1 to m8"),
        (lambda d: first_slot(d, 6)["unknown_policy"].pop("default"), "default"),
        (lambda d: first_slot(d, 3).update(id="m3.sales_drivers"), "listed under module m4"),
    ],
    ids=[
        "closed-first-question",
        "no-not-sure",
        "not-sure-not-last",
        "statistics-word",
        "leading-wording",
        "unknown-section",
        "duplicate-slot",
        "missing-module",
        "default-value-without-default",
        "slot-in-wrong-module",
    ],
)  # fmt: skip
def test_slots_loader_rejects(tmp_path: Path, raw: dict, change, problem: str) -> None:
    bad = copy.deepcopy(raw)
    change(bad)
    with pytest.raises(RulesError, match="slots.yaml") as exc:
        load_slots(write(tmp_path, bad))
    assert problem in str(exc.value)


def test_slots_loader_round_trip(tmp_path: Path, raw: dict) -> None:
    assert load_slots(write(tmp_path, raw)) == load_slots()
