# AGENTS.md

## Purpose

This workspace lives at `C:\WorkSpace\task-governance-tool`.

It is intended to develop `task-governance-tool`: a reusable, local-first Codex
skill/tooling project for high-discipline task execution across projects. The
product may include a concise Codex skill, deterministic helper scripts, a
SQLite-backed local state store, and project profile detection for governance
rules, verification gates, review gates, and task history. The previous working
project name/path `task-governance` is superseded by `task-governance-tool`.

This project is separate from `C:\WorkSpace\KuraKoma`. Files copied from
KuraKoma or other projects are references only and are not authority for this
workspace.

## Current Project Shape

- The intended repository root is `C:\WorkSpace\task-governance-tool`.
- The installable package, CLI, migrations, tests, and formal documents already
  exist; inspect them before changing an established contract.
- The [repository authority index](docs/authority.md) routes current and
  conditional owners; Source Of Truth below defines precedence. Live Task
  state and evidence belong in the project-local database through the public
  CLI, not in this file.
- The workspace is Git-managed. The checked-out committed lineage determines
  which revision of the active governing documents applies locally; a default
  or legacy branch name is not authority by itself. Continue to verify Git
  state and ancestry before workflow steps because clones or copied workspaces
  may differ.
- Root `references/` and copied task-status material are external examples only;
  they are not authority or current project status.
- Installable skill package references, such as
  `task-governance-tool/references/` inside a skill folder, are distinct from
  root copied references. Skill package references are governed by `SKILL.md`;
  root copied references are examples only.

## Environment Rules

- The workspace is Windows-based. Prefer PowerShell-native commands and Windows
  path conventions.
- For Japanese text files, set PowerShell output encoding before reading when
  needed:
  `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`.
- Prefer `rg` / `rg --files` for search. Fall back only when unavailable.
- Use `apply_patch` for manual file edits.
- Do not use destructive git or filesystem commands unless the user explicitly
  asks for them.
- Do not assume Node.js, Python packages, or Codex skill helper scripts are
  installed unless the workspace or governing docs show they are available.
- Do not run `pip install`, `git clone`, network downloads, or external setup as
  a side effect of ordinary planning, inspection, or skill use.

## Source Of Truth

At the start of every Task, read and follow the minimal start set:

1. `AGENTS.md`
2. `docs/authority.md`
3. the live Task Contract through the public CLI

Then use the authority index and exact Task Contract to locate the complete
relevant current or conditional owner sections, including their conditions and
exceptions, directly required common contracts, and coupled code, config,
schemas, tests, examples, and fixtures. Selected links are a starting set, not
a maximum; follow concrete dependencies as described in the Reread Rule.
Files under root `references/` remain reference only. Do not load history during
normal implementation or search.

If these documents conflict:

- Follow `AGENTS.md` for agent behavior, safety, and workflow discipline.
- For product behavior, prefer `docs/specification.md`.
- For implementation structure, prefer `docs/design.md`.
- For current decisions, open issues, cross-sequence gateways, and static
  contracts not delegated by the authority index, prefer `plan.md`.
- For indexed execution detail, prefer the exact current or conditional formal
  document and anchor routed by `docs/authority.md` and the Task Contract for
  that unit's purpose, scope, order, dependency, permission boundary, and gates.
  Product behavior and implementation structure remain owned above.
- `plan.md` is not the execution-status, evidence, or historical milestone log.
  Inspect live Task state and evidence through the public CLI.
- If a required product decision is missing, record it as an open issue in
  `plan.md` or ask the user before hard-coding behavior.

## Reread Rule

- Re-read the minimal start set at the start of each new Task and at every
  milestone or execution-unit boundary before planning, editing, verification,
  or review.
- Before an implementation-affecting decision, read every owner and exact
  section applicable to the current Task in full, including relevant
  conditions, exceptions, and directly required common contracts. Read the
  coupled implementation and tests; do not substitute search snippets, memory,
  or a milestone summary for those sections.
- Expand reading when an owner route, call/import dependency, schema
  relationship, affected test, or observed failure reveals further impact.
  Read the additional affected responsibility and its governing conditions.
  A behavior, schema, CLI, privacy, or permission label alone does not require
  a full read of every governing document.
- Use wider or full reads of affected owners when an actual authority-layout
  change, cross-owner impact, conflicting owners, or an incomplete route
  requires them to establish the governing requirements and change boundary.
  Unresolved missing authority or material conflict still requires resolution
  under Source Of Truth before the affected semantic write.
- Normal investigation is sufficient when the governing rules, affected
  boundary, and verification basis are identified and no concrete unresolved
  material impact question remains. This does not require proving that no
  other dependency exists anywhere. There are no read/file/link-depth caps,
  persisted reading logs or counters, or extra approval per read. Existing
  product, permission, privacy, verification, and review requirements retain
  their force regardless of how their applicable sections are located.
- If remembered context and current documents differ, follow the current
  documents.

## Product Baseline

`task-governance-tool` should help Codex and the user run complex projects with
clear task boundaries, repeatable checks, and auditable progress.

The expected product direction is:

- a Codex skill named something like `task-governance-tool` or
  `task-governance`
- a small deterministic CLI/script layer for detection, status, task planning,
  verification recording, and bounded review-packet generation
- a local SQLite database for cache, indexes, project profiles, execution
  history, and verification summaries
- project-specific profiles that point to governing docs and verification
  commands without copying those docs into the database as authority
- JSON/text outputs that Codex can use reliably in later turns

The product must not become:

- a hidden authority over project decisions
- a replacement for a repository's own `AGENTS.md`, specs, design docs, tests,
  or decision log
- an automatic mutator of target projects
- a network service or cloud workflow by default
- a secret store

## Skill Design Rules

- Keep the skill's `SKILL.md` concise. Put long guidance, schemas, or examples
  into one-level skill package reference files and load them only when needed.
- Roadmap proposal, authoring, persistence, versioning, and retirement are not
  Task Skill capabilities. The Skill may consume an explicitly approved,
  currently active repository roadmap routed by `docs/authority.md` as
  authority for an explicit taskization event, but that event authorizes only
  the bounded Task writes and does not authorize a roadmap or other governing-
  document mutation.
- The skill metadata description must clearly state when the skill should
  trigger.
- Advertise only implemented triggers: task planning and state, current/next
  selection, blocker and pause handling, local handoff, bounded Review Packet
  preparation, evidence-gated completion, optional checkpoints, setup, and
  read-only diagnosis.
- Do not advertise deferred behavior such as verification-command execution,
  external Issue delivery, cross-project profiles, automatic browser launch,
  browser mutation control, or network synchronization. Optional same-file
  reload inside an already opened generated Viewer is presentation behavior,
  not a Skill trigger or normal-loop action.
- Prefer deterministic scripts for repeated or fragile operations:
  - detect a project profile
  - summarize current task state
  - list required governing docs
  - suggest verification gates
  - record a verification result
  - generate review request text
- The skill should be useful without network access and without external model
  calls.
- Forward-test substantial skill revisions on realistic tasks when sub-agent
  tooling is available and the user approves any risky or time-consuming
  validation.

## Skill Packaging And Validation

- Skill folder names must use lowercase letters, digits, and hyphens only, and
  should stay under 64 characters.
- The skill folder name must match the skill `name` in `SKILL.md`.
- `SKILL.md` frontmatter must contain only `name` and `description` unless a
  later approved Codex skill standard explicitly requires another field.
- The `description` must include the concrete trigger contexts for the skill,
  because this is the primary discovery surface.
- If `agents/openai.yaml` is present, keep its display metadata consistent with
  `SKILL.md`.
- Validate the skill before install/export when validation tooling is
  available. If validation tooling is unavailable, run a documented self-check
  for required files, frontmatter, naming, trigger description, and reference
  links.
- Do not install or overwrite a user or project skill directory without
  explicit user approval and a shown destination path.
- Use one physical project-scoped install. User-wide, symbolic-link, and
  Windows junction layouts are unsupported. The development-only self-host
  exception requires explicit `--repo`, the recognized physical source package,
  no competing install, and the same canonical project state; follow the exact
  [package layout and admission contract](docs/specification.md#package-runtime-and-generated-state).

## Architecture Rules

- Keep skill instructions, CLI commands, SQLite storage, project profile logic,
  and output formatting as separate boundaries.
- SQLite access must go through a storage/repository layer. Do not scatter raw
  `sqlite3` calls through feature code.
- The CLI must support dry-run or read-only behavior for inspection commands.
- Any command that writes to the task-governance-tool database must say what it
  will record. Any command that writes to a target project must require explicit
  user intent and should offer a dry-run first.
- Follow the bounded [same-process maintenance contract](docs/setup-state-specification.md#same-process-maintenance)
  after explicit setup opt-in. Inspection, including `doctor`, never authorizes
  Viewer writes; there is no public Viewer/export command or custom output.
- Profile detection must emit evidence, confidence, matched governing docs,
  reference-only exclusions, and an `unknown` or `needs_user_confirmation`
  state when confidence is low.
- Low-confidence profile detection must not authorize target-project mutation
  or expensive verification. It may suggest the concrete user confirmation
  needed next.
- Store SQLite schema version and migration history.
- Prefer explicit JSON contracts for machine-readable command output.
- Use stable IDs for records that cross boundaries, such as `project_id`,
  `profile_id`, `task_id`, `execution_unit_id`,
  `verification_receipt_id`, and `review_request_id`.
- Keep a stored project identity separate from its mutable filesystem binding.
  A path change never changes durable business-record IDs, and only the
  explicit setup confirmation flow defined by the current specification may
  advance a binding. Normal commands and `doctor` never infer or perform a
  rebind.
- Avoid abstractions broader than the implemented and tested profile and CLI
  flows.

## Product Contract Routing And Durable Agent Guardrails

- Do not duplicate release- or milestone-specific contracts, status, command
  inventories, schemas, constants, truth tables, acceptance matrices, or
  history here. Use the owners routed by Source Of Truth and the authority
  index, including the exact execution-unit owner and live Task evidence.
- Treat the current CLI, storage, setup/doctor, maintenance, Viewer, and output
  contracts as established. Read their exact current formal sections and
  directly coupled code and tests before changing them; do not reconstruct them
  from milestone summaries.
- Use only the current implemented Skill workflow and public CLI. Do not invent
  removed or administrative commands, compatibility aliases, or raw storage
  paths. `doctor` is read-only and not a normal Task-loop prerequisite;
  initialization, migration, maintenance opt-in, and Viewer repair require
  explicit `setup`.
- [Optional same-file Viewer reload](docs/viewer-specification.md#optional-visibility-aware-reload)
  and its one-shot UI-state handoff are
  presentation-only. They authorize no Skill trigger, normal Task-loop call,
  automatic browser launch, network action, or target-project/config write.
- Approved but not-yet-implemented agent guidance is an acceptance boundary,
  not an active normal-loop instruction. Follow the current Skill until the
  owning execution unit and synchronization gate are complete; a runtime
  advisory does not itself expand authority or activate later guidance.
- Historical and audit projections never satisfy a current verification,
  review, or completion gate. Use current Task state and evidence bound to the
  current review-target generation; preserve older evidence only as history.
- `docs/history/README.md` is the sole historical-document index. Every
  document routed through it is non-authoritative even when its preserved
  wording says `current`, `approved`, or `implemented`. Every contract required
  for supported current behavior must remain in the active governing
  documents; history may preserve lineage, rationale, and old evidence but
  never fills a gap in current authority.
- Normal repository search must exclude `docs/history/`. Search history only
  when the current Task explicitly needs lineage, migration review, or recovery
  evidence, and name that reason before doing so.

## SQLite And State Rules

- Runtime state uses only the validated governed project's canonical `.taskgov/`;
  no public alternate path or `--db` is supported. Internal repositories and
  tests retain path injection. Use the shared [fixed state resolver](docs/setup-state-design.md#fixed-state-resolver);
  feature code must not reconstruct identity or paths. Future layouts stay
  inactive until their owning activation unit is complete.
- Only explicit setup may perform [state separation and source retirement](docs/setup-state-specification.md#project-state-separation).
  Package-local state is migration material, never an ordinary-write target
  or fallback. Keep code/config and generated-state permissions distinct.
- Keep generated state ignored or otherwise out of source commits before any
  write, and out of release artifacts. The canonical Viewer is only a SQLite
  projection. Its optional presentation policy is separate from backup/state;
  only [explicit Setup selection](docs/setup-state-specification.md#optional-feature-selection)
  may create or toggle it, and absence means disabled.
- The SQLite database is a helper state store, not the source of truth for a
  target project's decisions.
- Store references to governing files, command names, hashes, timestamps,
  status codes, and sanitized summaries.
- Verification Receipt retention is deny-by-default: only the bounded fields
  and structural binding metadata in [Receipt meaning and record](docs/review-completion-specification.md#receipt-meaning-and-record).
  Version-one subjects are tool-owned; never accept a caller label or subject.
- Never store in Verification Receipts the verification command body or
  arguments, exit code, stdout/stderr, stack trace, environment, log, exception, prompt, diff,
  credential, arbitrary coverage prose, or debug-retention variant.
- Do not store API keys, tokens, cookies, authorization headers, raw provider
  bodies, full private prompts, full chat logs, or large raw diffs by default.
- Separately enabled local development debug and performance logs follow the
  [diagnostic logging requirements](docs/specification.md#local-development-debug-and-performance-logs),
  including secret exclusion or masking before recording. Their diagnostic
  content is not an exception to Task-input, Receipt, or Evidence contracts.
- Prefer deactivation, supersession, or history rows over hard deletion for
  durable records.
- If hard deletion is added, document what is deleted, why it is safe, and what
  history is lost.

## Target Project Safety

- Inspect target projects read-only by default.
- Taskgov-managed Runner Plan publication uses either explicit
  `task edit --runner-plan-action` under its [closed action/write boundary](docs/runner-plan-authoring-specification.md#closed-draft-and-actions)
  or the authenticated [standard verification entry](docs/runner-execution-specification.md#delegated-integrated-verification)
  for a missing Task entry with an approved, exact-basis procedure. The explicit
  action grants only its bounded config publication; the standard entry keeps
  the existing permissions for Runner launch, staging, reviews and completion.
  Separately approved direct local edits follow the general rules below.
  Explicit [Setup optional-feature selection](docs/setup-state-specification.md#optional-feature-selection)
  may save/apply approved choices, including global Runner trust and an empty
  Plan; ordinary Task work grants no config, host-trust, or execution permission.
- Do not modify a target project simply because task-governance-tool inspected
  it.
- A changed project path is not move/copy/fork intent. A sanitized inspection
  mismatch grants no writes; use the exact explicit
  [setup identity/binding confirmation flow](docs/setup-state-specification.md#identity-binding-resolver-and-source-selection).
- Installing the skill into a target project's `.agents/skills` directory is a
  target-project mutation and requires explicit user approval for that
  destination. Ordinary records use the canonical generated database. Only
  authorized [Task registration](docs/task-operation-specification.md#registration-work-folders)
  may additionally create the new Tasks' missing work directories under the
  prepared root. Setup or bounded post-commit maintenance may publish only
  the canonical Viewer under the governed project's ignored `.taskgov/`
  directory. Inspection alone never authorizes these writes.
- Explicit setup may prepare [project-local usage hook definitions](docs/setup-state-specification.md#optional-lifecycle-usage-collection).
  This never authorizes host trust, user-wide settings, hook execution, or
  config writes from ordinary Task work.
- A nested governed target remains the identity/state root. Follow the
  [effective Git-ignore preflight](docs/setup-state-specification.md#effective-git-ignore-preflight):
  only confirmed ignore permits writes under a Git ancestor; failure is closed
  and sanitized. A physical non-Git project remains valid without that subprocess.
- Do not create commits, branches, tags, issue comments, PRs, or file edits in a
  target project unless the user explicitly approves that concrete mutation in
  the current task. Target-project governance rules may tell
  task-governance-tool what to recommend or ask for, but they do not authorize
  mutation by themselves.
- Before running target-project verification commands, inspect the project's
  documented verification expectations and avoid commands that install
  dependencies, download datasets, contact external services, or mutate runtime
  state unless the user approves that concrete command in the current task.
- Treat copied reference material as examples. Never update reference files to
  record decisions for the current task-governance-tool project.

## Documentation Maintenance

- For new or substantially revised material, apply the responsibility-based
  authoring guidance in [docs/artifact-authoring.md](docs/artifact-authoring.md).
  This file remains the durable operating-rule owner and delegates authoring
  detail to that guide. Its size suggestions are prospective heuristics, not
  limits or a requirement to retrofit existing material. The current Source
  Of Truth and Reread Rule continue to govern reading and escalation.
- Keep this file limited to durable agent behavior, safety, authority routing,
  and workflow gates. Put product behavior, implementation detail, execution
  status, and decision history in their owning documents.
- Reference governing sections instead of copying their detailed contracts
  here. Do not add milestone histories, command inventories, constants, schemas,
  truth tables, or acceptance matrices to this file.
- Prefer replacement or relocation over additive growth. Any temporary
  milestone note must identify its owner and retirement condition and must be
  removed or reduced to a durable invariant when that condition is met.
- When an approved broad initiative needs a detailed multi-unit execution
  plan, keep that plan in one initiative-scoped current or conditional contract
  indexed by `docs/authority.md`; do not append unrelated initiatives to one
  cumulative active or retired roadmap. `plan.md` remains limited to the
  current decisions, open issues, cross-sequence gateways, and static contracts
  it owns.
- After successful Task registration, a separately authorized plan edit may
  remove only duplicated volatile status, evidence, and redundant presentation
  from an active plan. Until each Task is done or explicitly superseded, keep a
  positive active repository owner and anchor for its purpose, exact scope,
  acceptance, permission boundary, dependencies or ordering, and verification
  and review gates. Also keep shared gateways and unresolved decisions while
  any live Task depends on them. Task state and evidence remain available only
  through the public CLI.
- Retire an initiative plan only after every dependent Task is done or the user
  has explicitly superseded or abandoned the unfinished initiative, its durable
  behavior and structure have positive current owners, unresolved decisions or
  gateways have been retained in their current owner, and no live Task depends
  on the retiring anchors. Preserve the full retired plan as one immutable,
  explicitly non-authoritative initiative capture indexed by
  `docs/history/README.md`, then remove its active route and physical active
  copy in the same reviewed authority transition. Meeting these retirement
  conditions does not itself authorize the document, history, or routing
  writes; the concrete transition still requires explicit authority.
- An authority-layout transition must add and index its historical destination
  before switching affected active documents and routing, and the complete
  switch must land in one reviewed revision. Do not commit an intermediate
  state with mixed authority, an ambiguous active document, or a dangling
  governing link.
- Update this file only when durable agent behavior, safety, authority routing,
  or workflow discipline changes. Product changes still update their owning
  formal documents and directly coupled artifacts in the same task.
- Keep local-only logs, scratch outputs, caches, generated databases, virtual
  environments, and test artifacts out of public commits by default.

## Task Execution Standard

- Work in bounded, coherent slices.
- Before implementing, identify the intended outcome, write scope,
  verification gate, and review gate.
- Prefer one verified slice over broad unfinished scaffolding.
- For design-affecting work, update the applicable owner routed by
  `docs/authority.md` in the same Task.
- For code work, add or update focused tests proportional to risk.
- If verification cannot be run, state the limitation and run the strongest
  relevant check available.
- Do not silently change SQLite schema, JSON contracts, CLI behavior, skill
  trigger behavior, privacy behavior, or target-project mutation semantics
  without updating governing docs in the same task.

## Execution Plan Before Substantial Implementation

- Before broad implementation, first present a bounded, write-free execution-
  plan proposal. Do not create, expand, or replace a persisted roadmap or
  implementation plan until the user explicitly approves that plan's scope and
  persistence. Authority to implement a broad outcome is not by itself
  authority to persist speculative phases, follow-up work, or safety conditions.
- After that approval, create or update the initiative-scoped plan in the
  static or conditional owner routed by `docs/authority.md`.
- The execution plan should define:
  - milestones or phases
  - execution units categorized as sequential or optional
  - dependencies, ordering lanes, known blockers, and which tasks may be
    consumed in any order
  - expected changed areas
  - verification gates
  - required review gates
  - completion criteria
- It must also identify its active owner and retirement condition. Do not mirror
  live status or evidence that belongs to the public CLI.
- Obtain approval for the resulting execution-unit set before consuming a
  multi-step implementation loop. Approval to persist the plan and approval to
  start its implementation may be given together when the user states both.
- Narrow direct edits may proceed without a full execution plan when the user
  asks for a specific edit and it does not start broad implementation.

## Task Consumption Loop Rule

- When the user approves an implementation plan or execution-unit set,
  continue through ready approved execution units by default.
- Sequential tasks may block their own lane or dependency chain, but they should
  not stop unrelated ready optional tasks or ready tasks in other lanes.
- A failed verification or current blocking review result prevents completion
  of the affected unit; it does not by itself stop safe authorized diagnosis,
  repair, or unrelated ready lanes. Never weaken a test merely to obtain PASS.
  Change a wrong test only under current governing authority; changing a Task
  Contract or acceptance still requires later explicit authority.
- When `task effort` returns `reconcile_scope`, or a test or review failure
  recurs after an attempted repair, read
  `task-governance-tool/references/reconciliation.md` before another materially
  equivalent repair. Apply the referenced session-local invariants without
  adding a normal-path command, persisted counter, or unrelated-lane stop.
- Stop only when all approved units are complete; when no safe authorized
  approved work remains because affected repair paths are exhausted, remaining
  work is blocked or dependent, a required user decision is missing, or an
  external state change is needed; or when the user changes scope or asks to
  pause.
- At every execution-unit boundary, re-read the governing material required by
  the Reread Rule, declare intended outcome, write scope, verification gate,
  and review tier, then record live status only through the public CLI.
- Completion of one routine execution unit is not itself a stop condition while
  approved work remains.

## Review Standard

- Use tiered review gates.
- Every execution unit/task must declare its review tier before work begins.
- An execution unit/task is complete only after required verification passes and
  the required review gate has no blocking findings.
- `Tier 2` changes require two independent review passes when review tooling is
  available. This applies to SQLite schema/migrations, JSON contracts, CLI
  write behavior, target-project mutation behavior, privacy/logging behavior,
  skill trigger behavior, execution-plan/milestone acceptance, and
  documentation that changes implementation-facing rules.
- If Tier 2 review tooling is unavailable, do not silently downgrade the gate.
  Run the strongest feasible documented self-review and ask the user before
  treating the execution unit as complete or explicitly blocked.
- `Tier 1` changes require at least one independent review or documented
  self-review when sub-agent tooling is unavailable. This applies to narrow
  scaffold changes, low-risk docs updates, fixtures, and localized tests that
  do not change contracts or product behavior.
- `Tier 0` changes may skip independent review only for purely mechanical edits
  with no behavior, schema, API, privacy, setup, persistence, or documentation
  contract risk. State the skip rationale in the closeout.
- Review findings with valid high or medium severity block completion until
  fixed or explicitly marked blocked.

### Review Request Template

Use this structure for independent reviews:

- `Task:` what was supposed to change
- `Scope:` changed files or planned write scope
- `Governing docs:` exact docs or sections to use as authority
- `Artifacts:` diff, files, or relevant excerpts
- `Verification already run:` commands or checks completed
- `Review focus:` specific concerns to judge
- `Required output:` verdict, severity-ordered findings, exact file references,
  remaining risks, and recommended changes

## Testing And Verification Rules

- Verify the narrowest meaningful slice for the current task.
- For docs-only work, run the repository document-contract checker and verify
  internal consistency across every applicable owner selected by the authority
  index.
- For CLI work, verify help text, dry-run/read-only behavior, JSON output shape,
  error behavior, and write behavior when applicable.
- For SQLite work, verify migrations, repository behavior, schema versioning,
  idempotent initialization, and realistic temp-database scenarios.
- For skill work, validate skill metadata and run representative task examples.
- Tests must run without network access and without real target-project
  mutation by default.

### Measurement Policy

- Use GPT-6.1 Sol (`gpt-6.1-sol`), Medium effort (`medium`), for future
  validation runs unless the user explicitly selects otherwise. This does not
  set the model for specification discussions or ordinary development.
- Use the same setting for measured parents and independent reviewers, with
  and without the Skill. Set it in each environment's `AGENTS.md` and actual
  launch settings; documentation alone does not select the runtime model.
- Normally measure the latest Skill version and compare it with the previous
  measured version and retained Skill-free baseline. Repeat Skill-free runs
  only when test conditions (including model/effort) or the Codex version
  change, or when the user explicitly requests them; a Skill update alone
  does not require another Skill-free run.
- Preserve comparison logs, evidence and summaries with their actual Skill,
  Codex, model and effort versions/settings. Identify changed conditions in
  comparisons; never relabel historical measurements as matching a new setup.

## Git Rules

- Verify whether `C:\WorkSpace\task-governance-tool` is under git control and
  inspect status before using git workflow steps.
- Do not initialize a Git repository unless the user asks.
- Do not revert user changes unless explicitly requested.
- Keep commits scoped to one coherent, verified execution unit/task.
- Write commit subjects for this repository in English.
- Do not commit generated SQLite databases, caches, logs, virtual environments,
  local secrets, copied private reference material, or generated task artifacts
  by default.

## Default Bias

When multiple options are acceptable, bias toward:

1. project docs as source of truth over hidden tool state
2. read-only inspection before mutation
3. explicit JSON contracts over ad hoc text parsing
4. SQLite repository boundaries over scattered database calls
5. local/mock-testable behavior over API-dependent behavior
6. configurable paths over hard-coded personal paths
7. sanitized summaries over raw prompts, raw diffs, or secrets
8. narrow verified slices over broad scaffolding
9. concise skill instructions with progressive disclosure
10. updating governing docs together with behavior changes
