---
goal: G12
title: Question bank, slot catalogue and personas
design: docs/architecture/truelift.md
plan: docs/plans/truelift.md
primary_skill: adk-agent-instructions
supporting_skills: [adk-agent-evaluation (personas)]
docs: [adk-agent-instructions/references/exemplars.md, adk-agent-instructions/references/instruction-vs-code.md]
blocked_by: [G04, G05]
touches: [templates/slots.yaml, data/sample/persona_cmo.yaml, data/sample/personas/]
parallel_safe: no
contracts: [C3, C11, C14, C13]
companion_skills: []
security: []
design_system: none
contract_deltas: []
pass_to_pass: [G01/A2, G05/A2]
phase: 1
type: implementation
profile: MVP or pilot
estimate:
  hands_on: 4-6
  review_and_verify: 1-2
  total: 5-8
  handoff: none
  calendar_waits: Ruslan reads the question phrasing (manual check)
owner: Thao            # suggested owner; anyone may pick this ticket
status: verified_local
---

# G12 Question bank, slot catalogue and personas

## Outcome

The interview's content, meaning that each slot and what it establishes in the DAG, is defined by the econometrician and testable with personas (C3, C11, C14, C13; D5, D18).

## Scope

- In: `templates/slots.yaml` (modules 1–8 from design §5, each slot with its DAG meaning, whether it is required, its unknown policy and two to three example phrasings that are not leading); `data/sample/persona_cmo.yaml` (answers for the synthetic market); three difficult variants (says "I don't know", contradicts an earlier answer, names a confounder that has no data); the hackathon persona written **only** in `private/`.
- Route: see design
- Depth: MVP depth per design §3; floor kept (no secrets, spend stop, pinned models).

## Constraints

Keep D12 (launch token, loopback only), D2 (stage machine in code; agents only propose) and C13 (nothing from `private/` in the repo). Pins live in AGENTS.md and the plan's *Destination and constraints*.

## Resources created

none

## Acceptance

- [ ] A1 Every template edge is confirmable by at least one slot, and every slot names its DAG effect (C3).
- [ ] A2 Each slot has phrasing guidance: an open question first, balanced options including "not sure", and no hint about which answer passes (C11).
- [ ] A3 The synthetic persona answers every required slot. The hackathon persona exists only under `private/`, and the guard passes (C14, C13).
- [ ] A4 The three difficult variants exist with their expected outcomes: unknown → assumed and shown; contradiction → choice card; missing confounder → block with options (C11).

Verification, automated: `uv run pytest tests/golden -k slots` exits 0 (offline); `make check` exits 0. Manual: Ruslan reads the phrasing guidance for leading questions.
Verification, manual: see above.

## Evidence

Taken by Thao, the suggested owner (assigned by Ruslan on 2026-11-27). All runs on 2026-11-30 on Thao's machine (Windows 11 10.0.26200, Python 3.12.10).

Built:

- `templates/slots.yaml`: 27 slots in the eight design modules (m1 3, m2 5, m3 6, m4 6, m5 1, m6 1, m7 2, m8 3), 9 of them required. Each slot gives what it must establish, its effect on the diagram (`dag_effect.kind` and a one-line summary), the knowledge file and section its facts go to, its unknown policy (a retry question, then `template_default`, `default_value`, `leave_out` or `ask_again`), two or three open questions and a balanced follow-up.
- `src/truelift/agents/slots.py`: the catalogue loader. It refuses a malformed file with the slot and the field, and enforces the phrasing rules that must always hold.
- `src/truelift/agents/personas.py`: the persona loader. Variants are merged onto their base, every answer is checked against its slot, and `Persona.facts()` turns the answers into store `Fact`s (IDs F001…, the answer as the verbatim quote).
- `data/sample/persona_cmo.yaml`: the synthetic-market CMO, answering all 27 slots.
- `data/sample/personas/`: `cmo_unknown.yaml`, `cmo_contradiction.yaml` and `cmo_missing_confounder.yaml`.
- Tests: `tests/golden/test_slots_catalogue.py` and `tests/golden/test_slots_personas.py` (50 tests plus 1 private).

Decisions made here, for review:

- **The synthetic market uses the `brand_via_retailers` template.** Its mediator is display space, while the market's is store traffic. The persona says so: it adds store traffic with two arrows and denies discount → display space. The builder then labels store traffic a mediator from its position.
- **The persona denies the template's discount drivers that the market does not have:** slow sales and category demand, ageing stock, and the retailers' calendar. Without those answers, three unobserved confounders would block the run. This is the interview doing its job, and the test checks that every arrow into the discount rests on a fact.
- **Fixed rules live in code, judgment stays human** (adk-agent-instructions, instruction-vs-code). The loader refuses a first question that invites yes or no (with an exception for "Do you think…?", the design's own module-6 example), a follow-up that does not end with "Not sure" and "Something else" or has fewer than three real choices, statistics words (confounder, mediator, DAG and so on), and a short list of leading phrases ("so we can run the analysis", "surely", "right?"). Subtler leading wording is Ruslan's manual check and, later, G26's rubric.
- **Placeholders** such as `{column}`, `{factor}` and `{observation}` in data-grounded questions are for the Interviewer to fill from the data profile (G13). They never carry raw rows (C8).

Acceptance:

- pass_to_pass G05/A2: `test_schema_template_slots_are_the_g12_handoff` and the rest of `tests/golden/test_templates_schema.py` pass. No template or slot ID changed. G01/A2: `guard_public.py --tree` is clean (300 files).
- A1: `offline, pass`. Every `confirmed_by` slot of every edge in the five templates is defined. Every slot named by a template changes arrows (kind `edges` or `mediators`). Every edge touching a mediator is confirmed by the module-5 slot and nothing else confirms such edges. Every arrow slot is used by a template, except `m8.profile_probes`, which can explain any pattern. Every slot states its diagram effect and where its facts are recorded, and each module's slot kinds match the design table.
- A2: `offline, pass`. All open questions pass the open-question rule, and every follow-up ends with "Not sure" and "Something else" after at least three real choices. No phrasing (open questions, retry questions, follow-ups, choices) contains a statistics word or a leading phrase. The design's example opening questions are kept as first phrasings. Ten broken variants of the file are each refused, naming the problem.
- A3: `offline, pass` for the public part. The synthetic persona answers every slot; every required slot has confirmed facts. Its mapping is exactly the panel's header, with the truth columns mapped `ignore`. Through the real builder and `identify`, it is **identified**, with adjustment set {competitor_promo, distribution, holiday_weeks, media, season} and `x_cols` {competitor_promo, holiday, media_grps, season_index, weighted_distribution}. Those are exactly `truth.yaml`'s confounders; the mediator `store_traffic` is labelled a mediator and stays out. No truth column appears in any persona's `supports`, and no hackathon persona is in `data/`. **Owed:** the hackathon persona under `private/personas/cmo_hackathon.yaml`. This machine has no `private/` folder, so it must be written by a core developer who holds the private materials (Ruslan). `test_slots_private_hackathon_persona_loads` is marked `private` and skips here ("private materials absent").
- A4: `offline, pass`, each checked through the real builder and `identify`:
  - Unknown (`m2.weather`, "I don't know" twice): the fact is recorded `unknown`, the arrow weather → sales stays with basis `assumed`, and the run is still identified with the base controls. The base persona has no such arrow, because it answered.
  - Contradiction (m3.discount_drivers "we never react to competitors" against m3.competitor_response "we go deeper"): with both confirmed, the builder stops with "Facts F014 and F010 disagree…", naming both. After the persona keeps the later answer (the earlier fact marked `contradicted`), the run is identified with the base controls.
  - Missing confounder (the `--hidden-confounder` panel, whose header the variant's mapping matches): **blocked** with `unobserved_confounder` on competitor_promo, remedies add data, use a stand-in (`competitor_price_index`, last week's prices) or accept the risk. The message names "Competitors' promotions".
- Verification: `uv run pytest tests/golden -k slots` gave 50 passed and 1 skipped (private), exit 0. `ruff check` and `ruff format --check` are clean, the client drift check found no drift, pip-audit is clean (2 named ignores from the Makefile), npm audit passes its high-level gate (8 moderate findings in eslint tooling, unchanged), and `guard_public.py --dist` is clean (229 package members). The full suite on this Windows machine gave 661 passed, 2 skipped (private) and **7 failed, none in this change's area**, and each is Windows-specific:
  - 5 in `tests/worker/test_lifecycle.py` (G09: killing and cancelling worker process groups). They also fail on an untouched checkout of `main` (`e951ecd`) here.
  - `tests/causal/test_compile.py::test_config_matches_the_committed_reference_bytes`: the reference `tests/causal/fixtures/g18_standard.config.json` is stored with LF but checked out with CRLF under `core.autocrlf=true` (`git ls-files --eol` shows `i/lf w/crlf`). A `.gitattributes` `-text` line for it would fix it, as G04 did for `data/sample/`.
  - `tests/agents/test_gateway.py::test_a9_provider_is_the_only_network_destination`: the blocked-socket probe gets `ConnectionRefusedError` on Windows where the test expects `unavailable`.
  
  None of these tests imports anything this change adds, and CI runs on Linux and macOS, where they passed. They are worth a ticket if Windows is to be supported (G23). `make` is not installed here, so the `make check` steps were run one by one.
- Manual: owed. Ruslan reads the phrasing in `templates/slots.yaml` for leading questions (the ticket's calendar wait).

Finding for G31 and G16, not fixed here: when confirmed facts give a template node a new role, the builder keeps the template's label. In the synthetic persona, competitors' promotions become a confounder, because the brand discounts in answer to them, but stay labelled `predictor`. Identification is unaffected, since it reads the arrows, but an edge card or the colour-coded graph (G16/A3) would show the wrong role. `_infer_role` already exists for new nodes and could be applied to template nodes whose arrows changed.

Contracts:

- C3: `offline`. The slots that establish confounders (m2, m3, m4) and mediators (m5) are defined, and the personas show the C3 a and C3 b outcomes end to end through G06's `identify`.
- C11: `offline`, content only. Every slot says where its facts go and what happens on "I don't know". The contradiction variant pins the choice-card outcome. Enforcing it in the agent is G13.
- C14: `offline`. The synthetic persona's facts reach exactly the generator's confounders. G18 runs it through the real Interviewer.
- C13: `offline`. The guard is clean, there is no hackathon persona in the public tree, and the private test is skip-guarded.

Companion skills: none named by the ticket. Skills: adk-engineer, adk-agent-instructions (primary; `references/exemplars.md`, `references/instruction-vs-code.md`), adk-agent-evaluation (personas). No model or ADK code runs here.

Changes outside `touches`:

- `src/truelift/agents/slots.py` and `src/truelift/agents/personas.py` (new). G13's Interviewer needs the catalogue at runtime and G18's harness needs the personas, so the loaders live in the package rather than in the tests, as G05 did with `rules.py`.
- `tests/golden/test_slots_catalogue.py` and `tests/golden/test_slots_personas.py` (new). They are named so the ticket's `-k slots` selects them.

## Run this ticket

```text
/adk-engineer Carry out docs/tickets/truelift/G12-question-bank-slot-catalogue-and-personas.md. Read its design and plan,
use its primary and supporting skills and its companion skills at the pins
in AGENTS.md, keep its constraints and security rules, run its
verification locally, fill in the Evidence section and set status
(verified_local when every acceptance case that can run offline has run here,
in_progress with the owed run named when the SDK is absent, verified_live after
the authorised run, done only when every acceptance item has fresh evidence and
the owner accepts). If Evidence starts with a Progress block, resume from it.
Leave changes uncommitted.
```
