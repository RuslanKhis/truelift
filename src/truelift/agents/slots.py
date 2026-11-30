"""Loader for the interview's slot catalogue, ``templates/slots.yaml`` (design D5; C3, C11).

Thao owns the file (D18); the Interviewer (G13) reads it. Each slot says what the interview must
establish, what the answer changes in the diagram, where its facts are recorded and what happens
on "I don't know", with example phrasings. Loading refuses a malformed file with the slot and the
field, and it enforces the phrasing rules that must always hold (A2): open questions first,
balanced follow-up choices that include "Not sure" and "Something else", business words only,
and no wording that hints which answer lets the analysis go ahead. Judging subtler leading
wording stays a human review (Ruslan, G12) and, later, a rubric (G26).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from truelift.causal.rules import DEFAULT_ROOT, RulesError, SlotId, read_yaml
from truelift.store.knowledge import KNOWLEDGE_FILES

SCHEMA = "truelift.slots/1"
DEFAULT_PATH = DEFAULT_ROOT / "templates" / "slots.yaml"

NOT_SURE = "Not sure"
SOMETHING_ELSE = "Something else"

# A question starting with "Do", "Is", "Are" and the like invites yes or no: a closed question.
# "Do you think ...?" asks for the user's view and counts as open (design section 5, module 6).
CLOSED_STARTS = (
    "do ", "does ", "did ", "is ", "are ", "was ", "were ", "can ", "could ", "would ", "should ",
    "have ", "has ", "will ",
)  # fmt: skip
OPEN_EXCEPTIONS = ("do you think",)

# Statistics words a CMO should never have to read (R2), and phrases that steer the answer.
JARGON = (
    "confounder", "mediator", "covariate", "dag", "back-door", "backdoor", "identification",
    "identif", "regression", "causal", "treatment", "outcome variable", "endogen", "instrument",
    "cate", "heterogene",
)  # fmt: skip
LEADING = (
    "the analysis", "so we can", "so that we can", "to pass", "lets us run", "allows us to run",
    "don't you", "isn't it", "wouldn't you", "aren't they", "right?", "correct?", "surely",
    "obviously", "of course", "presumably", "you must", "we need you to",
)  # fmt: skip

Text = Annotated[str, StringConstraints(min_length=10, max_length=600)]
Phrase = Annotated[str, StringConstraints(min_length=10, max_length=200)]
Choice = Annotated[str, StringConstraints(min_length=2, max_length=80)]
ModuleId = Annotated[str, StringConstraints(pattern=r"^m[1-8]$")]

DagEffectKind = Literal[
    "template_choice", "context", "edges", "mediators", "modifiers", "threshold", "spend_meaning",
    "columns", "data_gaps",
]  # fmt: skip
# What each kind of slot may write into `supports` on the facts it proposes.
SUPPORTS_BY_KIND: dict[str, frozenset[str]] = {
    "template_choice": frozenset(),
    "context": frozenset(),
    "edges": frozenset({"edge", "no-edge", "node"}),
    "mediators": frozenset({"edge", "no-edge", "node"}),
    "modifiers": frozenset(),
    "threshold": frozenset(),
    "spend_meaning": frozenset({"column"}),
    "columns": frozenset({"node", "column"}),
    "data_gaps": frozenset({"node", "column"}),
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class DagEffect(_Strict):
    kind: DagEffectKind
    summary: Text


class RecordsTo(_Strict):
    file: str
    section: str

    @model_validator(mode="after")
    def _known(self) -> RecordsTo:
        sections = KNOWLEDGE_FILES.get(self.file)
        if sections is None:
            raise ValueError(f"unknown knowledge file {self.file!r}; use one of {sorted(KNOWLEDGE_FILES)}")
        if self.section not in sections:
            raise ValueError(f"{self.file} has no section {self.section!r}; use one of {list(sections)}")
        return self


class UnknownPolicy(_Strict):
    retry: Literal["simpler", "example", "data_grounded"]
    retry_question: Phrase
    then: Literal["template_default", "default_value", "leave_out", "ask_again"]
    default: str | None = None

    @model_validator(mode="after")
    def _default(self) -> UnknownPolicy:
        if (self.then == "default_value") != (self.default is not None):
            raise ValueError("`default` is given exactly when `then` is default_value")
        return self


class FollowUp(_Strict):
    question: Phrase
    choices: list[Choice] = Field(min_length=5, max_length=8)

    @model_validator(mode="after")
    def _balanced(self) -> FollowUp:
        if len(set(self.choices)) != len(self.choices):
            raise ValueError("choices repeat")
        if self.choices[-2:] != [NOT_SURE, SOMETHING_ELSE]:
            raise ValueError(f'choices must end with "{NOT_SURE}" and "{SOMETHING_ELSE}"')
        if len(self.choices) - 2 < 3:
            raise ValueError("give at least three real choices, so no single answer stands out")
        return self


class Slot(_Strict):
    id: SlotId
    required: bool
    establishes: Text
    dag_effect: DagEffect
    records_to: RecordsTo
    unknown_policy: UnknownPolicy
    open_questions: list[Phrase] = Field(min_length=2, max_length=3)
    follow_up: FollowUp

    @model_validator(mode="after")
    def _phrasing(self) -> Slot:
        for q in self.open_questions:
            if not is_open_question(q):
                raise ValueError(f"open_questions: {q!r} is not an open question")
        for text in self.phrasings():
            problem = phrasing_problem(text)
            if problem:
                raise ValueError(f"{problem}: {text!r}")
        return self

    def phrasings(self) -> list[str]:
        """Every sentence the Interviewer may show for this slot."""
        return [
            *self.open_questions,
            self.unknown_policy.retry_question,
            self.follow_up.question,
            *self.follow_up.choices,
        ]

    @property
    def allowed_supports(self) -> frozenset[str]:
        return SUPPORTS_BY_KIND[self.dag_effect.kind]


class Module(_Strict):
    id: ModuleId
    title: str = Field(min_length=5, max_length=80)
    purpose: Text
    slots: list[Slot] = Field(min_length=1)

    @model_validator(mode="after")
    def _prefix(self) -> Module:
        for s in self.slots:
            if not s.id.startswith(self.id + "."):
                raise ValueError(f"slot {s.id} is listed under module {self.id}")
        return self


class SlotCatalogue(_Strict):
    schema_: Literal["truelift.slots/1"] = Field(alias="schema")
    modules: list[Module]

    @model_validator(mode="after")
    def _complete(self) -> SlotCatalogue:
        ids = [m.id for m in self.modules]
        if ids != [f"m{i}" for i in range(1, 9)]:
            raise ValueError(f"modules must be m1 to m8 in order, found {ids}")
        slots = [s.id for m in self.modules for s in m.slots]
        if len(slots) != len(set(slots)):
            raise ValueError("a slot ID appears twice")
        return self

    @property
    def slots(self) -> dict[str, Slot]:
        return {s.id: s for m in self.modules for s in m.slots}

    def required(self) -> list[str]:
        return [s.id for m in self.modules for s in m.slots if s.required]


def is_open_question(text: str) -> bool:
    low = text.strip().lower()
    return low.startswith(OPEN_EXCEPTIONS) or not low.startswith(CLOSED_STARTS)


def phrasing_problem(text: str) -> str | None:
    """Why a phrasing breaks the rules, or None. Placeholders such as {column} are allowed."""
    low = re.sub(r"\{[a-z_]+\}", "", text.lower())
    words = set(re.findall(r"[a-z][a-z-]*", low))
    for term in JARGON:
        hit = term in words if " " not in term and "-" not in term and len(term) <= 4 else term in low
        if hit:
            return f"statistics word {term!r}"
    for phrase in LEADING:
        if phrase in low:
            return f"leading wording {phrase!r}"
    return None


def load_slots(path: Path | None = None) -> SlotCatalogue:
    path = path or DEFAULT_PATH
    data = read_yaml(path)
    try:
        return SlotCatalogue.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        loc = ".".join(str(p) for p in first["loc"])
        raise RulesError(f"{path.name}: {loc}: {first['msg']}") from None
