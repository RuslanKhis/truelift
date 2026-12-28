---
goal: G07
title: Data intake, profiling and mapping validation
design: docs/architecture/truelift.md
plan: docs/plans/truelift.md
primary_skill: adk-fastapi-backend
supporting_skills: []
docs: [adk-fastapi-backend/references/validation.md]
blocked_by: [G01, G02, G05, G06, G08]
touches: [src/truelift/intake/, src/truelift/api/routes/intake.py, tests/intake/]
parallel_safe: no
contracts: [C12, C3, C4, C8, C11]
companion_skills: [fastapi]
security: [SB11]
design_system: none
contract_deltas: []
pass_to_pass: [G02/A1, G02/A6]
phase: 1
type: implementation
profile: MVP or pilot
estimate:
  hands_on: 3-5
  review_and_verify: 1-1.5
  total: 4-6.5
  handoff: 0.25
  calendar_waits: none
owner: Thao            # suggested owner; anyone may pick this ticket
status: verified_local
---

# G07 Data intake, profiling and mapping validation

## Outcome

An uploaded panel is checked, profiled and mapped to roles that the user can confirm only when they are valid (C12, C3, C4, C8, C11; D20).

## Scope

- In: `intake/profile.py` and `intake/validate.py` (pandas); upload and mapping routes replace the G02 stubs.
- Route: `intake/profile.py` and `intake/validate.py` (pandas); upload and mapping routes replace the G02 stubs.
- Depth: MVP depth per design §3; floor kept (no secrets, spend stop, pinned models).

## Constraints

Keep D12 (launch token, loopback only), D2 (stage machine in code; agents only propose) and C13 (nothing from `private/` in the repo). Pins live in AGENTS.md and the plan's *Destination and constraints*.

## Resources created

none

## Acceptance

- [x] A1 Only `.csv` files up to 50 MB (configurable) are accepted; other types and oversize files are rejected with a message. Files are stored in the project, never served inline (SB11, C12).
- [x] A2 Panel detection: weekly dates, region and category keys, duplicate keys, gaps and malformed rows produce plain-language errors (C12).
- [x] A3 A role fails validation when it breaks its rule: rate in [0, 1], spend ≥ 0, outcome numeric, population > 0. A failing role cannot be confirmed (C12).
- [x] A4 A new upload with a different fingerprint marks the mapping and DAG as needing review. An unchanged schema carries the mapping proposal over (C12).
- [x] A5 Profile observations (zero-discount share by region and season, missing values) become `data.md` proposals (C11).
- [x] A6 The variation thresholds from `rules/identification.yaml` produce block reasons that `identify` uses (C3).
- [x] A7 Columns matching the forbidden patterns are flagged "ground truth: excluded" and dropped from the profile sample that the gateway may send (C4, C8).

Verification, automated: `uv run pytest tests/intake` exits 0 (offline).
Verification, manual: none.

## Evidence

Built on branch `g07-data-intake` from `2406b93`, 2026-12-27, Ruslan's machine (Apple arm64, 8 cores, macOS 27.2.1, Python 3.12.16, pandas 3.1.1, FastAPI 0.141.1). Plain Python, pandas and FastAPI: no model, no ADK code and no network in any intake test.

- `src/truelift/intake/`: `panel.py` (byte checks, CSV reading, date, week and key detection, gaps), `profile.py` (semantic types, column profile, observations, `panel_summary` for identification, `gateway_sample` for the model gateway), `validate.py` (the C12 role rules, mapping-level issues, the first role proposal), `uploads.py` (upload and mapping flow over the store, carry-over, review state).
- `src/truelift/store/data.py` and `ProjectStore.write_data`, `read_data`, `data_bytes`: `data/vN.csv` (the bytes as uploaded), `data/vN.yaml` (record and profile) and `data/current`, written in one `Transaction`. `ProjectInfo.data_version`, so `GET /api/projects/{id}` now reports it.
- `src/truelift/api/routes/intake.py`: real projects go through intake. The demo project keeps the G02 fakes. `routes/dag.py`: a DAG built on an earlier upload shows as `stale`, and building again on new data writes a new version even when the content is unchanged. `middleware.py`: the upload 413 says "The file is larger than N MB." `settings.py`: `TRUELIFT_MAX_UPLOAD_MB`.
- `src/truelift/worker/scripted.py`: `truelift sample-project` now uploads the synthetic panel through intake with the scripted roles (one mapping version, as before), so sample projects carry a data record and profile proposals.
- API contract (additive, `make client` run): `RoleAssignment.semantic_type` and `RoleCheck.semantic_type` (optional, so the user can confirm the kind of a column, as `rules/normalisation.yaml` expects), and `Mapping.issues` (default empty).
- Dependency: `pandas>=3.1` declared with `uv add` (already locked as a transitive dependency; the lock changed by two lines, the version did not).
- Tests: `tests/intake/` (60): `test_upload.py` (A1, A2), `test_mapping.py` (A3, A4), `test_profile.py` (A5, A6, A7).

Results (tier, outcome):

- pass_to_pass G02/A1 and G02/A6: `uv run pytest tests/api` gave 122 passed before any change, and passes with the change (inside `make check`).
- A1: `offline, pass`.
  - Only `.csv` names are accepted, and the bytes are checked: a zip, a PNG, an HTML page and an SVG named `.csv` are refused as `not_csv`, and nothing is stored.
  - A file over the cap is refused with 413 and "The file is larger than 1 MB. Upload a smaller CSV." (cap set to 1 MB in the test). The default cap is 50 MB, and `TRUELIFT_MAX_UPLOAD_MB` changes it.
  - An accepted file is stored byte for byte in `<project>/data/v1.csv`, and the client's path is stripped from the name. Every GET route was called after an upload with a marker value in the file, and none returns the marker or `text/csv`.
  - An injected write failure leaves no data version, no mapping and no file behind (500 `save_failed`). The same bytes uploaded again create no new version.
- A2: `offline, pass`. Each case below is refused with a plain sentence:
  - no date column (`missing_date`);
  - daily or monthly dates (`not_weekly`, "mostly 1 day apart");
  - duplicate week and region rows (`duplicate_keys`, with the first data row);
  - no region column (`duplicate_keys` with "Add a column that names the region");
  - a ragged row ("Line 6 has 11 values, but the header has 10 columns.");
  - a value that is not a date or a missing date (`malformed_rows`, with the data row);
  - empty or header-only files;
  - non-UTF-8 text;
  - duplicate or empty header names.

  Messages never contain a cell value; the tests assert it. The region and category keys, semicolon files with decimal commas and day-first dates are all detected. Missing weeks are measured, not refused (R1).
- A3: `offline, pass`. Each of these fails with its reason, and confirm answers 422 `mapping_invalid`:
  - a discount rate in percent ("between 0 and 1… divide it by 100");
  - negative spend;
  - text in sales;
  - a zero population;
  - a ground-truth or text column used as a control;
  - two columns for sales, or a column that is not in the file;
  - a week and region pair that is not unique once the category is ignored;
  - a semantic type that does not fit its role.

  A missing role is a mapping issue ("Choose the column that holds sales."). Confirm validates the stored file again: a hand-edited version that claims every check passed is still refused.
- A4: `offline, pass`. New data with the same columns gets a new mapping version with the roles and the user's chosen type carried over, status `needs_review`, and the DAG built on the old data shows `stale`. New data with other columns gets a fresh proposal, also `needs_review`. After the mapping is confirmed again, the run gate still refuses the old DAG (`data_changed`).
- A5: `offline, pass`. On a panel where January, February and Hamburg rarely discount, the profile says "Discounts were zero in …% of region-weeks, most often in January and February", names Hamburg, and reports "Values are missing in media_grps (4% of rows)." Each observation is a pending `data.md` proposal with source `data profile` and `column(…)` supports. No knowledge file changes until the user accepts. A re-upload repeats no open proposal.
- A6: `offline, pass`. The synthetic market (seed 1) passes identification. From the profiled panel, each threshold in `rules/identification.yaml` blocks through `identify`: weeks, regions, treated share, untreated share, discount depths and gaps. Through the API, the identification route answers "Only 4% of your region-weeks had a discount. We need at least 10%…".
- A7: `offline, pass`. On the synthetic market, the `truth_*` columns are flagged `ground_truth_excluded` with no statistics. No observation names them, and the mapping proposes them as `ignore` and refuses any other role. `gateway_sample` holds 20 rows, column types and summaries without them, and `build_payload` accepts it. Columns listed in a truth sidecar are excluded the same way.
- Verification: `uv run pytest tests/intake` 60 passed, exit 0 (offline). `make check` exit 0: guard clean (312 files), ruff clean, 728 passed and 2 skipped (private materials absent), `client-check: no drift`, pip-audit clean (4 named ignores), npm audit below its threshold (3 moderate, existing frontend tooling). `uv run truelift sample-project --name demo --seed 1` in a scratch folder wrote `data/v1.csv`, `data/v1.yaml`, a confirmed mapping v1 and the profile proposals.

Contracts:

- C12: evidenced offline, G07/A2, G07/A3, G07/A4. The validator runs in the confirm route against the stored file.
- C3: evidenced offline, G07/A6.
- C4: evidenced offline, G07/A7.
- C8: evidenced offline, G07/A7 (the gateway sample only; G13 sends it).
- C11: evidenced offline, G07/A5.
- SB11: evidenced offline, G07/A1. The type and size are checked on the server, the bytes are checked, files are stored privately in the project, and no route serves them.

Companion skills: `fastapi` (bundled with FastAPI 0.141.1, `.venv/…/fastapi/.agents/skills/fastapi/`): `Annotated` dependencies, return-type response models, and a sync `def` for the pandas work so it runs in the threadpool. Skills: adk-engineer 2026.10.28, adk-fastapi-backend 2026.10.28 (primary).

Rulings:

- R1 Missing weeks are measured, not refused at upload. `gap_share` feeds the `panel_gaps` block, and the profile names the count. Refusing them would make that block unreachable. Cost if wrong: a very sparse file reaches the mapping screen before it is blocked.
- R2 The semantic type is profiled from values and column names, and the user may change it per column (optional `semantic_type`, additive API change). Name hints match at word starts, so "discount" holds no "count". Cost if wrong: a mistyped control is scaled wrongly until the user corrects it.
- R3 Empty cells block date, keys, sales, discount, spend and population, but not controls; the profile reports them. Cost if wrong: if doubleml-pipeline 0.2.3 refuses NaN in a control, the run fails with G09's plain reason instead of at mapping.
- R4 A mapping version written by a new upload stays `needs_review` until it is confirmed, whether the roles were carried over or proposed afresh.
- R5 Upload error bodies cite row and line numbers, never a cell value or a column name (the G02 error contract). Per-column reasons in the mapping may name columns.
- R6 Only UTF-8 text is read. A cp1252 file (German Excel's default "CSV") is refused with "save it as 'CSV UTF-8'". Cost if wrong: one extra step for many German Excel users. Revisit at G20.
- R7 `treatment_levels` counts distinct non-zero rates at 3 decimals (spend: whole units), and `weeks` counts the span from the first to the last week. The observation threshold "a month or region is named when its zero-discount share is 15 points above the overall share" lives in `intake/profile.py`. These are econometric choices for Thao to review. Moving them into `rules/` would be a small follow-up.

Deferred: no breaking-change check (oasdiff) or Schemathesis over the intake routes (adk-fastapi-backend's MVP items). Trigger: before the first outside user (G29). No anonymiser on the gateway sample (D22 seam). Trigger: paid support.

actual: not reported.

Human effort still owed (about 1–1.5 h):

- Review the detection heuristics in `intake/panel.py` and `intake/profile.py` (name hints, key detection) on one or two real exports.
- Thao reviews R7 (rounding, span, the 15-point threshold).
- Check the G15 mapping screen against the real routes; G20/A1 covers this end to end.
- Ruslan commits.

## Run this ticket

```text
/adk-engineer Carry out docs/tickets/truelift/G07-data-intake-profiling-and-mapping-validation.md. Read its design and plan,
use its primary and supporting skills and its companion skills at the pins
in AGENTS.md, keep its constraints and security rules, run its
verification locally, fill in the Evidence section and set status
(verified_local when every acceptance case that can run offline has run here,
in_progress with the owed run named when the SDK is absent, verified_live after
the authorised run, done only when every acceptance item has fresh evidence and
the owner accepts). If Evidence starts with a Progress block, resume from it.
Leave changes uncommitted.
```
