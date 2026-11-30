"""Scripted interview personas: what a CMO answers, slot by slot (design D15; C11, C14).

A persona is the answer key for the interview. ``data/sample/persona_cmo.yaml`` answers every
slot for the synthetic market (``data/sample``), and each answer lists the facts a correct
Interviewer should propose from it, with the ``supports`` items the DAG builder reads. Difficult
variants under ``data/sample/personas/`` start from a base persona, change some answers, and state
the outcome the product must reach (G12/A4). The benchmark harness (G18) drives the real
Interviewer with a persona's ``says`` lines; the tests feed the expected facts straight to the
builder and the identification check, which makes the persona's expectations checkable offline.

Personas for the private hackathon panel live only under ``private/`` (C13).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from truelift.agents.slots import SlotCatalogue, load_slots
from truelift.causal.mapping import ColumnMapping
from truelift.causal.rules import NodeId, Remedy, RulesError, SlotId, read_yaml
from truelift.store.knowledge import MAX_QUOTE, MAX_TEXT, Fact, FactStatus, Source, SourceKind

PERSONA_SCHEMA = "truelift.persona/1"
VARIANT_SCHEMA = "truelift.persona_variant/1"

_SUPPORT = re.compile(
    r"^(?P<kind>edge|no-edge)\(\s*[a-z][a-z0-9_]*\s*->\s*[a-z][a-z0-9_]*\s*\)$"
    r"|^(?P<one>node|column)\(\s*[A-Za-z][A-Za-z0-9_]*\s*\)$"
)

Text = Annotated[str, StringConstraints(min_length=10, max_length=MAX_TEXT)]
Quote = Annotated[str, StringConstraints(min_length=2, max_length=MAX_QUOTE, pattern=r'^[^"\n]+$')]
Prose = Annotated[str, StringConstraints(min_length=10, max_length=600)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class PersonaFact(_Strict):
    """A fact the Interviewer should propose from the answer, as the user would accept it."""

    text: Text
    status: Literal["confirmed", "unknown"] = "confirmed"
    supports: list[str] = []

    @model_validator(mode="after")
    def _supports(self) -> PersonaFact:
        for item in self.supports:
            if not _SUPPORT.match(item):
                raise ValueError(f"cannot read supports item {item!r}")
        if self.status == "unknown" and self.supports:
            raise ValueError("an unknown fact supports nothing")
        return self

    def kinds(self) -> set[str]:
        return {(m["kind"] or m["one"]) for m in map(_SUPPORT.match, self.supports) if m}


class Answer(_Strict):
    slot: SlotId
    says: Quote  # what the persona says, verbatim; becomes the fact's quote (C11)
    facts: list[PersonaFact] = []


class ExpectedBlock(_Strict):
    code: str
    node_ids: list[NodeId]
    remedies: list[Remedy]


class Contradiction(_Strict):
    """Two answers that disagree about one arrow. The later proposal is marked a contradiction
    and shown with the earlier fact as a choice card; nothing is applied until the user picks."""

    slots: list[SlotId] = Field(min_length=2, max_length=2)
    arrow: str = Field(pattern=r"^[a-z][a-z0-9_]* -> [a-z][a-z0-9_]*$")
    keep: Literal["first", "second"]  # the persona's choice on the card


class Expected(_Strict):
    outcome: Prose  # what the user sees, in plain words
    decision: Literal["identified", "blocked"]
    adjustment_set: list[NodeId] = []
    x_cols: list[str] = []
    left_out: list[NodeId] = []  # factors the discount causes, kept out of the controls (C3 a)
    assumed_arrows: list[str] = []  # arrows with no fact behind them, shown as assumed
    blocks: list[ExpectedBlock] = []
    contradiction: Contradiction | None = None


class Persona(_Strict):
    schema_: Literal["truelift.persona/1"] = Field(alias="schema")
    id: NodeId
    title: str = Field(min_length=5, max_length=120)
    describes: Prose
    template: NodeId
    mapping: ColumnMapping
    answers: list[Answer] = Field(min_length=1)
    expected: Expected

    def answer(self, slot: str) -> Answer | None:
        return next((a for a in self.answers if a.slot == slot), None)

    def facts(self, catalogue: SlotCatalogue | None = None) -> list[Fact]:
        """The facts in interview order, with IDs F001, F002, ... and the answer as the quote."""
        slots = (catalogue or load_slots()).slots
        out: list[Fact] = []
        for turn, answer in enumerate(self.answers, start=1):
            where = slots[answer.slot].records_to
            for f in answer.facts:
                out.append(
                    Fact(
                        id=f"F{len(out) + 1:03d}",
                        text=f.text,
                        status=FactStatus(f.status),
                        source=Source(SourceKind.interview, turn, answer.says),
                        supports=tuple(f.supports),
                        file=where.file,
                        section=where.section,
                    )
                )
        return out


class Variant(_Strict):
    """A difficult persona: a base persona with some answers changed (G12/A4)."""

    schema_: Literal["truelift.persona_variant/1"] = Field(alias="schema")
    id: NodeId
    title: str = Field(min_length=5, max_length=120)
    difficulty: Literal["unknown", "contradiction", "missing_confounder"]
    extends: str
    describes: Prose
    replace_answers: list[Answer] = []
    drop_columns: list[str] = []
    expected: Expected


def check_against_catalogue(persona: Persona, catalogue: SlotCatalogue) -> None:
    """Every answer names a known slot, once, and proposes only what that slot may propose."""
    slots = catalogue.slots
    seen: set[str] = set()
    for a in persona.answers:
        if a.slot not in slots:
            raise RulesError(f"persona {persona.id}: slot {a.slot} is not in templates/slots.yaml")
        if a.slot in seen:
            raise RulesError(f"persona {persona.id}: slot {a.slot} is answered twice")
        seen.add(a.slot)
        allowed = slots[a.slot].allowed_supports
        for f in a.facts:
            extra = f.kinds() - allowed
            if extra:
                raise RulesError(
                    f"persona {persona.id}: {a.slot} ({slots[a.slot].dag_effect.kind}) cannot propose "
                    f"{sorted(extra)} items"
                )


def _validate(model: type[BaseModel], data: Any, path: Path) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first["loc"])
        raise RulesError(f"{path.name}: {loc}: {first['msg']}") from None


def load_persona(path: Path, catalogue: SlotCatalogue | None = None) -> tuple[Persona, Variant | None]:
    """Load a persona, or a variant merged onto its base. Returns the persona and the variant."""
    catalogue = catalogue or load_slots()
    data = read_yaml(path)
    if isinstance(data, dict) and data.get("schema") == VARIANT_SCHEMA:
        variant: Variant = _validate(Variant, data, path)
        base, _ = load_persona((path.parent / variant.extends).resolve(), catalogue)
        replaced = {a.slot: a for a in variant.replace_answers}
        unknown = sorted(set(replaced) - {a.slot for a in base.answers})
        if unknown:
            raise RulesError(f"{path.name}: replace_answers names slots the base does not answer: {unknown}")
        missing = sorted(set(variant.drop_columns) - {c.name for c in base.mapping.columns})
        if missing:
            raise RulesError(f"{path.name}: drop_columns names columns the base does not map: {missing}")
        mapping = ColumnMapping(
            columns=[c for c in base.mapping.columns if c.name not in variant.drop_columns]
        )
        persona = base.model_copy(
            update={
                "id": variant.id,
                "title": variant.title,
                "describes": variant.describes,
                "mapping": mapping,
                "answers": [replaced.get(a.slot, a) for a in base.answers],
                "expected": variant.expected,
            }
        )
        check_against_catalogue(persona, catalogue)
        return persona, variant
    persona = _validate(Persona, data, path)
    check_against_catalogue(persona, catalogue)
    return persona, None
