# Task Workflow

Examples use the target-project root (`python3` on Linux/macOS). Task IDs come
from `data.selected.task.task_id` (`task context`) or `data.task.task_id`
(successful `task add`), never titles or invented IDs.

## Contents

- [Source Of Truth And Install Boundary](#source-of-truth-and-install-boundary)
- [First Use And Optional Diagnosis](#first-use-and-optional-diagnosis)
- [Choose Optional Setup Features](#choose-optional-setup-features)
- [Upgrade And Recovery](#upgrade-and-recovery)
- [Read-Only Diagnosis](#read-only-diagnosis)
- [Bounded Operating Loop](#bounded-operating-loop)
- [Selection And Execution Boundary](#selection-and-execution-boundary)
- [Task Contract](#task-contract)
- [Contract Revision](#contract-revision)
- [Concise Contracts With Current Owners](#concise-contracts-with-current-owners)
- [Optional Effort Advisory](#optional-effort-advisory)
- [Optional Continuation Checkpoint](#optional-continuation-checkpoint)
- [Pause, Resume, And Block](#pause-resume-and-block)
- [Scope Control And Local Handoff](#scope-control-and-local-handoff)
- [Review And Completion](#review-and-completion)
- [Choose The Completion Route](#choose-the-completion-route)
- [Continue After Reviews](#continue-after-reviews)
- [Collected Review Answers](#collected-review-answers)
- [Direct Review Transport](#direct-review-transport)
- [Manual Completion](#manual-completion)
- [Review Handoff Recovery](#review-handoff-recovery)
- [Independent Reviewer](#independent-reviewer)
- [Repair Findings](#repair-findings)
- [Reopen](#reopen)
- [Taskize Or Add Scope](#taskize-or-add-scope)
- [Split And Merge Cases](#split-and-merge-cases)
- [Reassess Task Boundaries](#reassess-task-boundaries)
- [Design-First Registration](#design-first-registration)
- [Registration Example](#registration-example)
- [Explicit Mid-Task Scope Addition](#explicit-mid-task-scope-addition)
- [Partial-Add Recovery](#partial-add-recovery)
- [Safety Boundary](#safety-boundary)

## Source Of Truth And Install Boundary

The target project's applicable `AGENTS.md`, specifications, design, tests,
and current user instructions outrank local Task state. Before changing
material, read their relevant current responsibilities and exceptions.
The [Skill invocation](../SKILL.md#scope-and-invocation) owns the physical
project-scoped install and execution-directory rules. If state reports
`project_relocation_required`, use the [explicit preview/approval procedure](cli_contracts.md#relocation-preview-and-approval);
never infer move/copy/fork intent or confirm automatically.

## First Use And Optional Diagnosis

After physical installation and ignore protection, run the one explicit first-use
operation when the user intends to use taskgov:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --json
```

Setup is the only command that initializes or migrates state. It also opts into
local continuity and repairs canonical offline projections, noninteractively
and idempotently. The normal Skill flow supplies no maintenance-policy options.
When the database is missing, setup selects valid managed recovery material;
it does not ask the LLM for a path or generation or silently replace invalid
recovery material with empty state. See [setup results and failure handling](cli_contracts.md#setup-result-fields)
when previewing or interpreting setup.

Check `data.task_folders` for the separate work folder result. Explicit
setup can create `task-work/` and missing Task directories. Under Git, ensure
that the work area is ignored and untracked. Report incomplete preparation
and its reason separately from core success. Keep existing materials in place.

After core success, use [optional choices](#choose-optional-setup-features) for
unresolved offers. For an upgrade or recovery, use [that procedure](#upgrade-and-recovery)
before changing the package; for explicit diagnosis or a returned readiness
error, use [read-only diagnosis](#read-only-diagnosis). These are conditional
entries, not extra normal-loop steps.

## Choose Optional Setup Features

After core success, use `data.optional_features.offer` to ask only the unresolved
ON/OFF choices together (or accept deferral). Preserve existing choices; reuse
answers already given. Explain that new Viewer reload uses 30 seconds, Runner
ON still needs a separate Task Plan, and usage collection requires user-operated
hook trust. Review wait ON enables local policy only and separately needs the
[project MCP connection](review_wait.md#setup-and-connection). Answer collection
ON additionally prepares its project hook; it still needs user-operated trust
and an available host adapter. Optional correction may be unavailable even when
normal collection works. Apply only explicit answers with the corresponding
[Setup options](cli_contracts.md#optional-setup-features), using that same answer as authorization;
no second confirmation is required. Report per-feature selection, effective
configuration and outcome, not just core `ok`. Unavailable settings need
inspection, never a success claim or automatic retry of the entire workflow.
Missing/deferred choices and optional failures do not block normal Task work.
Do not repeat this offer during the normal loop.

Selected-ON or existing usage hooks are prepared separately. If `data.usage_hooks.next_action`
is `review_and_trust_hooks`, tell the user to review/trust the project's
definitions in Codex; prepared is not enabled or observed collection. For
`review_hook_configuration`, explain that preparation needs inspection, not
another Task write. Use [hook guidance](usage_hooks.md#installation-and-trust)
only for introduction or diagnosis. Trust is user-operated and never a normal
Task-loop prerequisite.

## Upgrade And Recovery

For an upgrade, preserve project-local state and `task-work/`. Run explicit
setup. If using host preapproval, follow the
[package update and trust rules](cli_contracts.md#optional-task-preapproval). When
the review-wait MCP is connected, also follow its
[runtime upgrade procedure](review_wait.md#runtime-upgrade-and-reconnection):
settle known waits before replacement and reload the existing reviewed service
after Setup. A fresh CLI does not reload a resident MCP process. When
moving from package-local state to `.taskgov/`, follow the
[offline transition requirements](cli_contracts.md#offline-upgrade-and-recovery); preserve the old
retirement marker and retained recovery material. This is not a normal-loop
action or an invitation to select a storage path.
There is no downgrade or restore command. Release rollback restores one
matched pre-migration package, database, and managed-artifact set together;
never run an older runtime against a newer schema, mix generations, or treat a
Git checkout alone as state rollback.

## Read-Only Diagnosis

Only for explicit diagnosis, install/release validation, or a returned
setup/migration/package/layout/state-readiness error, use the read-only
[doctor](cli_contracts.md#doctor):

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py doctor --json
```

Doctor never initializes or repairs and is not a prerequisite for setup or normal
work. Recognized advisory/maintenance results keep `suggested_action=continue`;
do not turn them into a question, handoff, pause, blocker, or routine stop.

## Bounded Operating Loop

Use this normal no-finding Tier 2 task sequence. Examples run from the
target-project root; optional branches are read only when their condition occurs.

Both review transports use these shared gates: Tier 2 normally requires two
distinct independent PASS receipts for the exact current target/generation.
Taskgov evaluates qualifying PASS and `changes_requested` receipts only for that
current basis; `changes_requested` blocks completion. Unresolved high/medium
Findings from any recorded generation also block; low Findings alone do not.
Use [Repair Findings](#repair-findings) for corrections and the
[isolated reopen procedure](#reopen) for approved follow-up to a done Task.
Distinct reviewer keys prove distinct stored strings, not distinct people,
LLMs, machines, independent processes, independence or authenticated provenance.
Caller declarations do not prove actual model/Skill use or review truth.

1. Immediately after registration, use its ready `context_preparation.context`
   as the context below, without another read. Otherwise select or resume with
   **no Task ID argument**:

   ```powershell
   python .agents/skills/task-governance-tool/scripts/taskgov.py task context --json
   ```

   On `ok=true`, use `data.selected.task.task_id` as `<task-id>` below.
   The tool resumes this caller's first owned `in_progress` or `review_pending`
   Task, otherwise selects the first ready candidate. `data.current` recalls held work;
   `data.selected` provides the complete Contract, latest checkpoint, and gates.
   Do not reread current/next/show. `selection=none` is successful absence;
   `ok=false` stops selection rather than falling through to another candidate.
   For explicit inspection of a known Task only, `task show <task-id>` requires
   that returned ID; [audit](cli_contracts.md#task-audit-detail) is historical
   investigation, never another normal read or current completion evidence.
   `task current` remains available for explicit held-work inspection;
   `paused_tasks_present` is an advisory, not another normal read.
   Caller ownership is automatic; do not obtain or supply session IDs. For an
   unknown owner or ownership rejection, use [pause/recovery](#pause-resume-and-block),
   never changed environment values or replay of a stale write.
2. If `data.selected.task.status=ready` and its implementation is authorized,
   start that Task:

   ```powershell
   python .agents/skills/task-governance-tool/scripts/taskgov.py task edit <task-id> --status in_progress --json
   ```

   An already active/review-pending Task, including one registered for authorized
   immediate work as described in [registration](#registration-contract-and-ordering),
   needs no redundant start write. Selection and stored status do not grant
   implementation permission.
   State the intended outcome, write scope, verification gate, and review tier
   from current authority before implementation. Ready optional Tasks are
   actionable; a ready sequential Task also needs every earlier Task in its
   lane done or cancelled. One blocked lane does not stop unrelated optional
   Tasks or other lanes. Keep the CLI's deterministic priority/lane/order
   selection; do not re-rank candidates semantically.
3. Use `data.selected.task_folder_path` from `task context`, the same field
   in the prepared context, or `data.task_folder_path` from a successful
   start or resume edit.
   This project-relative path identifies the Task's folder. Reads and edits
   neither check nor create it. When authorized to save investigation notes,
   comparison results or temporary verification files, put them there.
   At write time, use only an existing physical folder with no links, reparse
   points or nested Git roots. Under Git, keep the area ignored and untracked.
   If unavailable, report the problem and use [explicit Setup](#first-use-and-optional-diagnosis)
   for authorized repair. Folder preparation grants no permission to move,
   overwrite, delete or monitor files. Keep formal deliverables, Evidence
   and review materials at their designated locations.

   Finish the exact governed material. Use [handoff](#scope-control-and-local-handoff)
   for out-of-scope discoveries and [checkpoint](#optional-continuation-checkpoint)
   only at a useful continuation boundary.
4. Only when `data.selected.effort_advisory_enabled=true`, make one
   [Effort observation](#optional-effort-advisory) at the verification/review boundary.
5. [Choose the completion route](#choose-the-completion-route) **before the first
   preparation**. For [delegated completion](#delegate-verification-through-completion),
   offer the staged snapshot and end this turn on confirmed acceptance. The
   worker performs verification, reviewer dispatch and gated finalization.
   On its result, continue at step 8. For the other routes,
   [set the exact review target](#set-the-review-target).
   Replace `<review-directory>` using the
   [handoff path rules](cli_contracts.md#handoff-path-and-validation): choose a
   project-authorized, unused, Git-ignored physical directory, not a default path.
   Use the shared-file operation selected there in the target and Receipt
   examples below; [direct transport](#direct-review-transport) owns its alternative
   calls and response fields. Never run both preparations for one operation.
   Keep its `source.review_target.generation`, `source.verification_route` and
   `source.blocking_code`; no post-target show or inferred route is needed.
6. Apply that response:
   - `not_required` or `runner_pass`, with null `blocking_code`: use the returned
     complete Packet only when `handoff.status=ready`, without another
     prepare, external verification, or Verification Receipt. On failure use
     [bound preparation recovery](cli_contracts.md#review-prepare);
   - `receipt_required`, with null code: run the governed verification against
     that exact material, then record one aggregate result as below;
   - `blocked` with a non-null returned gate code: stop closed;
   - any other/missing pair: stop closed.

   Only in the Receipt-required branch, use the actual measured result,
   duration, coverage, and the returned generation:

   ```powershell
   python .agents/skills/task-governance-tool/scripts/review_handoff.py prepare --repo . --directory <review-directory> receipt <task-id> --result <pass|fail|timeout> --duration-ms <milliseconds> --scope-coverage <full|partial> --expected-target-generation <generation>
   ```

   `full` describes the whole Task verification expectation, not merely success.
   Taskgov does not run this external verification or retain its command/output.
   If the verifier already emits the [fixed structured result](cli_contracts.md#structured-verification-result),
   send its bytes unchanged with `--from-stdin` instead of those four options;
   do not add an LLM reading/conversion step. Otherwise keep the manual form.
   A `fail`, `timeout`, or `partial` Receipt requires a fresh target **before**
   another run can become current; a Receipt cannot override a blocked Runner.
   See [Receipt conditions](cli_contracts.md#verification-receipt-rules) only for their
   exact bounds or a rejected/stale basis.
   The helper replaces the direct Receipt command, not an additional call.
   Source registration success does not mean verification passed. Continue only
   with `handoff.status=ready`; do not
   run a second prepare/show/context. `blocked` or `failed` does not permit
   review continuation. For preparation-only failure or an uncertain response,
   follow [same-Receipt retry](cli_contracts.md#verification-receipt-rules); never
   blindly register the result again.
7. [Record the actual reviews](#prepare-and-record-reviews) using the returned
   Packet; neither successful route needs standalone Packet preparation.
8. A received integrated report matching the original Task/target generation,
   with `status=completed`, successful stages, actual Task done and sufficient
   visible reporting facts, can be reported directly when no contradiction or
   action remains; no extra guide read, routine query or replay is required.
   Preserve Findings, warnings, limitations and `not_recorded` facts in the report.
   For other results use [Continue after reviews](#continue-after-reviews);
   use [explicit manual completion](#manual-completion) only when applicable.

`doctor`, completion `--check`, and `task checkpoint` are optional and absent
from the default success path. No mandatory question, additional confirmation,
or routine user-return stop is added.

## Selection And Execution Boundary

The [bounded operating loop](#bounded-operating-loop) owns selection, lane
ordering and the before-start declaration; this compatibility entry adds no
normal read. For explicit held-work inspection, `paused_tasks_present` from
`task next` is an advisory recall hint. The bounded paused subset remains
available without changing returned candidates:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task current --repo <target-project> --status paused --json
```



## Task Contract

Use a Contract only when scope and acceptance are already explicit in the
current user request, an approved roadmap, or task-registration input. Copy
those values deterministically. Never ask for missing Contract fields and
never infer that duration, effort, or risk makes a Contract mandatory.

Record revision 1 during registration. For work explicitly authorized in a
conversation, a stable reference can be recorded as follows:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task add --repo <target-project> --title "Bounded change" --contract-scope "Authorized files and behavior" --contract-acceptance "Exact completion condition" --contract-constraints "No unrelated cleanup" --contract-authority-ref "conversation:example-session:approved-change-1" --json
```

Replace the example session and instruction identifiers with the actual stable
reference to the authorizing instruction, not its text. `conversation:` is an
illustrative convention, not a required prefix; other stable authority
identifiers remain valid, and the initial authority reference remains optional.
Recording a reference does not authenticate an instruction or grant approval.

Alternatively, activate revision 1 only on an exact revision-zero
`ready|blocked -> in_progress` transition:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit --repo <target-project> <task-id> --status in_progress --contract-scope "Authorized files and behavior" --contract-acceptance "Exact completion condition" --json
```

Explicit constraints use strict normal [privacy validation](cli_contracts.md#stored-input-privacy).
Do not use a document produced by the current Task to authorize its own
expansion; hand off proposed hardening outside the current Contract.
Only for a later authorized change, use [Contract Revision](#contract-revision).
For an illustrative concise Contract referring to existing shared owners, see
[the authoring example](#concise-contracts-with-current-owners) only when needed.

## Contract Revision

Make a later semantic revision only from later explicit authority. Supply
`--contract-scope`, `--contract-acceptance`, `--contract-authority-ref`, and
`--contract-change-reason` together: the authority reference identifies the
already-explicit instruction; the reason explains the accepted boundary change.
Copy explicit scope and acceptance together; do not infer missing
Contract facts or use a document produced by the current Task to authorize its
own expansion. Initial creation instead uses [Task Contract](#task-contract).
Later revisions are Contract-only; apply status, Tier, metadata, notes and other
edits separately. Initial revision-zero activation instead combines only the
Contract with the required ready/blocked to `in_progress` transition and omits
the change reason. Exact canonical content replay is write-free and needs no
later authority/reason labels; any supplied labels still undergo validation.

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit --repo <target-project> <task-id> --contract-scope "Revised explicit scope" --contract-acceptance "Revised explicit acceptance" --contract-authority-ref "user_instruction:<task-id>:<revision>" --contract-change-reason "User changed the accepted boundary" --json
```

The reserved `user_instruction:` form checks the actual Task ID returned by
taskgov, not a conversation ID, and an allowed positive Contract revision.
For a semantic edit, use the next Contract revision. The existing concurrent
write path also accepts the current revision and binds it to the next allocated
revision; an exact content replay may use an older positive same-Task reference.
A new `task add` has not returned its Task ID yet: the
[initial reference example](#task-contract) avoids guessing that ID.
A conversation ID in the reserved Task-ID slot
is rejected. These checks do not authenticate user approval.

For several operations, inspect each success response before the next dependent
write; stop that sequence at a failure. If raising `--review-tier` with
`--review-tier-change-reason` succeeded but the Contract edit failed, retain the
higher Tier and unchanged Contract. Correct only the failed Contract input and
resume using the complete example above and the already-known Task ID/revision.
Do not replay or undo the successful Tier edit. Missing required options,
unrecognized arguments and missing option values are different corrections;
follow the diagnostic and `task edit --help` without echoing rejected input.
If an operation's result is unknown, inspect the existing Task through public
`task show <task-id>` before deciding which operation remains; never infer
success or blindly retry. This conditional recovery adds no normal-path read.

Hand off proposed hardening outside the current Contract. A semantic revision
invalidates current completion/review eligibility; fresh gates apply without
another scope question.

Any explicitly supplied constraints use strict normal privacy validation.
Omitting later constraints preserves the already-validated prior bytes,
including [read-only legacy compatibility](cli_contracts.md#legacy-stored-counter-compatibility).
This carry-forward grants no authority or exception for new input; use the
[stored-input rules](cli_contracts.md#stored-input-privacy) for new content.

## Concise Contracts With Current Owners

Use this example when authoring a concise Contract; the
[Task Contract rules](#task-contract) still apply.

A concise Contract can retain the Task-specific outcome, scope, acceptance,
exceptions, and existing consultation conditions while referencing shared rules
at their current owners. References do not replace those Task-specific facts or
create a second authority. There is no word/line target or mandatory truncation.

For example, suppose an explicit registration instruction is:

> Register a Task to clarify the existing CLI example in README.md. A directly
> linked example fixture may also change, only if needed to validate that example.
> The example must match the implemented CLI and pass existing document checks
> and Tier 1 review. Keep CLI behavior unchanged; consult the user if changing it
> is necessary. Apply the project's current shared mutation and verification
> rules and its current product authority routing.

In this illustrative target, those owners are `AGENTS.md#target-project-safety`,
`AGENTS.md#testing-and-verification-rules`, and
`docs/authority.md#trigger-routing`. These references resolve from that target's
root, not the installed package. Their names are examples, not required project
files; use the governing project's actual current owners and their applicable
conditions and exceptions.

The existing `task add` fields can capture that instruction without copying the
shared rules into the Contract:

| Field | Example value |
|---|---|
| `--title` | Clarify the README CLI example |
| `--contract-scope` | Clarify README.md's existing CLI example; only its directly linked fixture may also change, if needed to validate the example. |
| `--contract-acceptance` | Example matches implemented CLI; existing document checks and Tier 1 review pass. |
| `--contract-constraints` | Preserve CLI behavior; consult the user if changing it is necessary. Apply current AGENTS.md#target-project-safety and AGENTS.md#testing-and-verification-rules, with product owners routed by docs/authority.md#trigger-routing. |
| `--contract-authority-ref` | conversation:example-session:approved-change-1 |
| `--review-tier` | 1 |

The fixture exception and consultation condition are explicit input in this
example, not defaults to add to other Tasks. Referring to common owners keeps
their rules applicable without duplicating them or broadening permission.

## Optional Effort Advisory

The selected detail from `task context` (also available through explicit
`task show`) supplies `effort_advisory_enabled=true|false`. Only `true`
mechanically adds:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task effort --repo <target-project> <task-id> --read-only --json
```

Run it once at the existing verification/review boundary. Continue directly
when `suggested_action=continue`. When
`suggested_action=reconcile_scope`, read
[reconciliation.md](reconciliation.md#reconciliation-and-test-repair) and run one non-blocking
session-local episode for the whole result, not one episode per exceeded
metric. Neither action by itself asks the user, creates a handoff, expands
acceptance, pauses, blocks, fails, or adds a completion/review gate. A separate
concrete safety problem still follows the project's existing safety rules.

Do not create or change an Effort Advisory profile without explicit
project/user authority. Repeated observations add no value and require no
acknowledgement.

## Optional Continuation Checkpoint

Record a checkpoint only at a genuine continuation boundary when a compact
structured resume note is useful:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task checkpoint --repo <target-project> <task-id> --summary "Completed bounded implementation slice" --next-action "Run focused verification" --unresolved-risk "Review exact staged revision" --json
```

Keep summary and next action within 1,024 UTF-8 bytes each. Supply
`--unresolved-risk` at most eight times, at most 512 bytes each and 4,096 bytes
combined; the caller payload is capped at 6,144 bytes. Exact replay of the
latest checkpoint for the same Contract revision writes nothing.

A checkpoint is optional. Never require it for pause, resume, review, or
completion. It does not change task status, selection, gates, or
`tasks.updated_at`. Default `task current`, `task show`, and the selected
detail from `task context` expose only the
latest checkpoint; compact selection intentionally omits its content.
New checkpoint content uses strict normal privacy validation. Already-stored
summaries retain their original text through
[read-only legacy compatibility](cli_contracts.md#legacy-stored-counter-compatibility);
this creates no Task or external-operation authority.

## Pause, Resume, And Block

Pause only `in_progress` or `review_pending` work with a concise reason:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit --repo <target-project> <task-id> --status paused --pause-reason "Waiting for a safe continuation window" --json
```

For explicit held-work inspection use `task current --status paused`. Resume the known Task
explicitly:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit --repo <target-project> <task-id> --status in_progress --json
```

Record a blocking condition on its owning task:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit --repo <target-project> <task-id> --status blocked --blocked-reason "Waiting for user decision on the accepted boundary" --json
```

After blocking one lane, return to `task context` to resume another active Task
or select unrelated ready work with its complete context.

In-progress and review-pending share one caller/project slot. Review-pending
retains completion responsibility and holds that slot until explicit release or
completion, so start B only after A releases it. Returning A to in-progress keeps
its execution and continuous usage interval. It is not an initial status: start
before entering review-pending. Legacy overlaps are retained during Setup and
can be explicitly released/recovered or completed; no new conflicting start is allowed.
Paused work requires an isolated resume before other updates. Blocked reason
or metadata edits, return to ready and cancellation need no resume or active
slot; existing state/lane gates remain. Caller identity and ownership comparison
are automatic.

For explicitly authorized takeover, including migrated unknown ownership, use
only the isolated pause command above with the concrete reason, then resume.
Do not combine takeover with notes, metadata or Contract edits. No inactivity
timeout authorizes takeover. `task_ownership_changed` means the earlier write
basis is stale; inspect current state rather than replay it. Missing identity
permits reads but cannot acquire/complete work: report the host identity issue,
never invent an ID or substitute another session. Review registration remains
with the parent owner/completion owner; do not ask reviewers to register directly.

## Scope Control And Local Handoff

Classify each discovery once:

1. Keep it in the current Task only when it is within accepted scope and
   current authority safely permits the repair. This includes
   acceptance-required work and regressions introduced by that Task; a failing
   test alone establishes neither condition.
2. Record it as the current Task's blocker only when it prevents acceptance
   and safe authorized work for the affected Task or lane is exhausted.
3. Otherwise, durably hand it off before continuing:

   ```powershell
   python .agents/skills/task-governance-tool/scripts/taskgov.py handoff record --repo <target-project> <task-id> --summary "Concise out-of-scope discovery" --rationale "Outside current acceptance" --json
   ```

Always use `handoff record`, regardless of whether Issue tooling is absent or
may be added later. This release stores `pending_handoff` locally and performs
no delivery, claim, semantic triage, prioritization, or Issue lifecycle work.
A successful handoff never expands acceptance or changes task selection,
completion, events, or timestamps.

Exact canonical replay returns the existing record. Supply
`--occurrence-id <stable-id>` only when a user or deterministic source already
provides a stable identity for a genuinely distinct occurrence.

Rediscover records with:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py handoff list --repo <target-project> --json
python .agents/skills/task-governance-tool/scripts/taskgov.py handoff show --repo <target-project> <handoff-id> --json
```

Use `handoff withdraw` only when the user explicitly withdraws or handles an
undelivered record out of band:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py handoff withdraw --repo <target-project> <handoff-id> --reason "Explicit user direction" --json
```

If a record returns `privacy_rejected`, never repeat, quote, log, store, or
forward the rejected raw input. Make at most one new attempt with a newly
written concise sanitized abstraction. If local persistence returns
`handoff_not_persisted`, stop only that execution unit until the same record is
durable or the user explicitly accepts forgetting risk.

## Review And Completion

Follow the [normal loop](#bounded-operating-loop) for sequencing and shared
review gates. Use the applicable procedure below; for `changes_requested` or
Findings use [Repair Findings](#repair-findings), and for approved follow-up to
a done Task use the [isolated reopen procedure](#reopen).

### Wait Across Parent Turns

For authorized reviews that may outlive this parent turn, use the optional
[normal waiting procedure](review_wait.md#normal-wait). That section owns the
prerequisites, direct reviewer dispatch, wait/end/resume steps and conditional
recovery routes for both review transports. The parent retains review judgment
and originals; the selected completion route owns registration. Waiting does not
change review or completion gates.
It adds no Setup or approval step to ordinary work and does not apply to
non-review waiting.

### Choose The Completion Route

Setup selects automatic completion by default. Start authorized staged-snapshot
work with the [standard verification entry](#delegate-verification-through-completion).
Use the existing project permissions for Runner, independent reviews, Git and
result delivery. For a missing Task Plan, that entry uses the procedure already
approved and recorded for the current Task. If `verification_procedure_required`
is returned, report the missing exact procedure and preserve the declared
verification scope. Follow explicit manual selection with ordinary `prepare` and
[manual completion](#manual-completion). For full Packet/result bytes use
[direct transport](#direct-review-transport).

When the standard entry reports disabled policy, unavailable permissions or no
eligible Plan, report the reason. It starts no legacy workflow. Continue
authorized manual work under its own route after resolving retained effects.

### Delegate Verification Through Completion

Stage the exact authorized files and select an unused ignored directory under
the [handoff path rules](cli_contracts.md#handoff-path-and-validation). Supply a
single commit subject in the project's language. Taskgov adds the Task trailer.
Use the required review count and any selected model and effort before `target`.

```powershell
python .agents/skills/task-governance-tool/scripts/review_handoff.py prepare-finalization --repo . --directory <review-directory> --reviewers 2 --commit-message "<change-summary>" target <task-id> --kind git_snapshot
```

Run from the governed project root as one Desktop shell call. On Windows allow
up to 30 seconds before yielding the shell tool to a background session. Shell
stdout `awaiting_host_hook,parent_may_end=false` confirms preparation only.
End the turn only on the same invocation's trusted PostToolUse result confirming
`parent_may_end=true`. The parent makes no separate MCP call, passes no
reservation IDs, and performs no intermediate polling or reviewer launches.

A missing hook response leaves admission unconfirmed. Use the same standard
entry with unchanged material only to reconcile the retained attempt. If the
Runner passed and the original Packet was saved but its preparation was not
issued, use [integrated resume](cli_contracts.md#recover-integrated-finalization)
for the original Task and generation. On an automatic recovery's trusted
`parent_may_end=true`, end the turn and let the worker finish the recovered
reviews. Use the same recovery entry for an interrupted completion stage.
Report the result under [Continue after reviews](#continue-after-reviews).

### Set The Review Target

These examples apply to the manual route. Replace `<review-directory>` with the project's permitted
unused ignored physical area under the
[handoff path rules and excluded roots](cli_contracts.md#handoff-path-and-validation).
Only after the exact material is ready, stage precisely the intended Git files
through the project's approved Git workflow. Confirm that staging itself
succeeded before capturing the staged candidate. When the specific files and
Git operation are already authorized and no intermediate decision is needed,
run these in one caller tool invocation (a disposable PowerShell process):

```powershell
$ErrorActionPreference = 'Stop'
git add -- <intended-project-paths>
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python .agents/skills/task-governance-tool/scripts/review_handoff.py prepare --repo . --directory <review-directory> target <task-id> --kind git_snapshot
exit $LASTEXITCODE
```

On a POSIX shell, use the same ordering with success-only chaining:

```sh
git add -- <intended-project-paths> &&
python3 .agents/skills/task-governance-tool/scripts/review_handoff.py prepare --repo . --directory <review-directory> target <task-id> --kind git_snapshot
```

This is caller composition, not a taskgov Git operation or permission grant.
Resolve repository, file scope, and required approvals before the call.
If the current environment's `.git` write protection is already known, use the
existing appropriate approval route for authorized `git add` or `git commit`
without first repeating a predictable permission failure; Git does not always
require elevation. For a separate subsequent Taskgov record or preparation call,
including `prepare receipt`, judge the actual operation and current
environment separately instead of inheriting Git's elevation requirement. This
does not waive that operation's existing approval boundary.
Stop at any failed, uncertain, or judgment-dependent step; do not append later commands
that hide its exit status. Inspect the final JSON `ok`, `operation_status`, and
`handoff.status` as well as the route below; an outer shell exit of zero alone
does not establish readiness. A saved target with failed Packet preparation is
partial success: recover only preparation. If the outcome is `unknown` (including
a target error after dispatch or a lost response), inspect
existing public state before deciding which tail remains, never blindly set
another target. See [bound preparation recovery](cli_contracts.md#review-prepare).

This shared-file form invokes the existing target command once, captures its
complete response before display and prepares the handoff only if ready. No
separate mkdir or path-check call is needed. A Receipt-required target creates
no directory, so the later Receipt
form uses the same name. Once created, do not reuse it for another generation.
For direct complete-byte transport instead, use the
[direct route](#direct-review-transport); do not run both forms.
Use the Task ID from `data.selected.task.task_id` in the context response.
`git_snapshot` rejects `--revision`; unstaged/untracked material is excluded.
For already committed or non-Git material, the existing `git_commit`,
`diff_fingerprint`, or `external_revision` kind requires `--revision`.
See [target input](cli_contracts.md#review-target) for those forms.

Every successful set advances the generation. Retain
`source.review_target.generation` and apply that response's
`source.verification_route` / `source.blocking_code` in the normal loop.
For a migrated capture-version-0 target, apply the
[legacy target restrictions](cli_contracts.md#legacy-review-targets).

### Prepare And Record Reviews

This is the parent's orchestration procedure. Assigned independent reviewers
use the separate [reviewer procedure](#independent-reviewer), not this section
or target-setting/completion instructions. Unknown or different review roles
retain the full Packet and the [direct route](#direct-review-transport); do not
classify them from a Task tier or allocated reviewer count.

Before dispatching authorized reviews that may outlive this parent turn, use
the [normal waiting procedure](review_wait.md#normal-wait) directly.

Both shared-file routes were selected before the [target step](#set-the-review-target).
Use only its `handoff.status=ready` output. It has already saved and confirmed
the complete Packet and unused result paths; give each reviewer its returned
`review_requests[].request` unchanged together with the project's review scope
and authority. Retain the selected route's generated continuation command.
If reviewers are known to lack fixed-reader or live Git access, supply the
owner-authorized, read-only snapshot export before initial dispatch, including
automatic dispatch. Place its index at `../material.json` relative to the chosen
Packet directory. Include the Task and target identity, base commit and tree
proof, full stage-0 inventory, every changed entry and diff, and the bound
sources for required authority and dependencies. Keep unpublished working tree
content outside the export. The request names this location even when an export
has not been provided. If the authorized material cannot be shared, report the
missing review prerequisite.
Do not extract/serialize a displayed Packet, write preparation/save/validation
code, issue a routine path check, or re-query the Packet. The full Packet and
exact read/output instructions arrive in the same request. The read replaces the
raw Packet read with an independent-role display, preserving required material
while omitting parent-only registration and inapplicable format explanations.
Do not additionally deliver the raw Packet or this parent guide to ordinary
reviewers. Their view is not the complete transport Packet used for save/submit.
For `handoff.answer_protocol=review-answer-v1`, use the
[collected-answer procedure](#collected-review-answers) below. Legacy successful reviewers
return the short acknowledgement once, in their final response, without a
duplicate success message; questions and failure reports remain appropriate.

Each legacy reviewer supplies its actual judgment, provenance and every Finding in
the returned template, never inferred PASS or filled-in missing declarations.
Preserve complete originals until registration is known; do not regenerate them
from summaries. A reviewer's `ok=true,status=saved` acknowledges its save; the
selected continuation independently confirms complete saved originals before
registration. Neither confirms review truth, independence or completion. The fixed
[save operation](cli_contracts.md#save-review-original) documents UTF-8 input
when needed; its command is already in each generated request.

After all dispatched reviewers end, report an already received complete integrated
success directly under the normal loop's conditions; otherwise use
[Continue after reviews](#continue-after-reviews).
Missing, failed or uncertain handoff/registration uses [handoff recovery](#review-handoff-recovery).
If shared ignored files are unavailable, use the [direct route](#direct-review-transport).

### Collected Review Answers

Use this procedure only when the issued handoff names `review-answer-v1`.
Send each generated request unchanged to a new dedicated independent reviewer
and retain actual returned IDs in the prepared slot order. Before adding another
request to those children, use the selected normal wait; it establishes their
fixed source bindings. Pass actual returned `/root/...` handles directly to
`review_wait_wait`; do not contact reviewers to obtain UUIDs. Wait readiness is
separate from collection success; retain its bounded collection failures.
With waiting OFF, unavailable or parent-managed, call
`review_answer_collect` once with the original `task_id` and ordered
canonical reviewer UUIDs already available from dispatch while still in the
dispatching turn. This separate tool does not accept `/root/...` handles; do
not obtain missing identity by messaging the reviewer. This binds the same sources
and attempts collection without a worker or timer. It may report unfinished
slots; that is not review failure or Task completion. Do not invent hook events.

Reviewers return the supplied five-field JSON as their final answer. They do
not save files, submit Receipts, or fill bookkeeping/provenance identifiers.
New requests include one best-effort read-only MCP connection-preparation call
in the reviewer's own context before the fixed read. It is already in the
generated request: add no parent preflight, follow-up message or repeated call
on material rereads. Missing/failed connection preparation does not stop review;
the reviewer reports a sanitized limitation and parent recovery remains available.
The collector preserves the original; the existing generated submit/finalize
command confirms it and uses the same registration and completion gates.
`unable_to_review` and invalid/missing answers block completion. Preserve every
Finding, check and limitation; never convert a rendered summary to an original.

Newly issued version-two collection bases track that dedicated reviewer until
the first valid completed answer is captured, then freeze it. A valid NG or
unable answer also stops tracking; it is not a PASS. An invalid-format answer
may be followed by a later corrected answer while the same review remains
current. Do not reuse the child for unrelated work or start competing review
requests. A changed Task/target or superseding preparation makes its old
tracking ineligible; do not revive it by presenting an old final answer.
Previously issued version-one bases retain their fixed-turn recovery rules.
A Hook may report `collection_pending` with a non-error message when its admitted
version-two turn is still running. This is not answer capture, completeness,
PASS or Task completion. Leave confirmation to the existing worker or the
explicit parent recovery below; add no poll, timer or retry. Other collection
errors retain their existing failure handling.

When the parent later handles ended reviews without a working wait, use the same
tool once for missing bound answers or `save_unknown`, then continue with the
retained command only after collection succeeds. For an interrupted save, this
explicit call checks the saved intent and existing file without saving it again.
If exact recovery remains unavailable, report the limitation and required
external change, and end the ordinary turn. Do not poll, add a timer, replace a
fixed/frozen answer with a newest turn, replay unknown persistence, or manufacture
a binding after lost dispatch context. Saved protocol and IDs survive restart. Old issued read/save
requests keep their original procedure; do not translate them into this format.

### Continue After Reviews

This section owns result processing for both same-turn completion and resumption.
Keep the original Task/Packet, originals and selected route's continuation command.
An ended reviewer, a save acknowledgement, `ok=true`, review PASS,
`reviews_ended`, accepted sending, notification correlation or a
`delivery.source_body=complete` label alone does not establish Task completion
or unseen content. Resolve previously reported material or judgment questions.
If a return notification supplies `wait_observation`, report its original
Task/attempt/worker and snapshot time separately from the current receiving turn.
Distinguish request phase, exact worker state and direct/saved exit confirmation,
timer/send/receipt, runtime, persistence and the observed work scope. Unobserved
children, verification or later cleanup remain unknown. Its remaining receipt
observation/exit rules do not prove future exit or its own send/receipt. Use the
available observation; no routine extra inspect/ACK/stop or exit-only turn is
needed. These facts never replace the result gates below.

The report's `completion_gate.observation=before_completion` labels its retained
check, not current Task status or an instruction to complete again. Use current
`task_status`, stages and root `next_action`. An original's `review.summary_ref`
is a JSON Pointer to its exact matched summary in the same response, with
`registered_receipt_id` preserving the link. Use that body directly without
another read or restoration code; keep original provenance, all Findings and
resolution states, warnings and unavailable facts in the report.
Use `reported_receipts` to explain retained judgments and registered reassessment
predecessors alongside `registered_findings`; these report relationships do not
replace the current gate. Saved combined-edit note bodies are included in
`recorded_work.recent_notes` with their existing coverage, not reconstructed prose.

- **Complete integrated success received:** when the body actually available
  matches the original Task/target generation, shows `status=completed` with
  successful stages and actual Task done, and provides the facts needed to
  report without unresolved contradiction or action, report directly. No extra
  guide read, routine state retrieval/check or successful-operation replay is
  required. Use its actual Task/target, work coverage,
  verification, original and registered reviews, every Finding/ID (including low
  and resolved Findings), gates, stage outcomes, confirmed commit, limitations,
  missing fields, warnings and next action. Findings, warnings, limitations or
  `recorded_work.status=not_recorded` alone do not exclude this path: disclose
  them faithfully, including the absence of a recorded work summary. Do not
  invent missing work details. This is a reporting shortcut, not a reading ban
  or a waiver of the next Task's authority reads, review or completion gates.
- **Other integrated report available:** handle the named blocker or judgment
  using the applicable routes below. Preserve all actual results and successful
  stages; incomplete, unknown, failed or contradictory results never become
  success from a label. Do not replay successful registration, commit or completion.
- **Integrated explicit recovery:** use the retained `finalization_command` or its
  `--check` spelling to inspect stage outcomes. Use the
  [recovery entry](cli_contracts.md#recover-integrated-finalization) to confirm
  exact saved registration or advance a complete initial batch or continuation
  with bound reviewer turns and registration confirmed unstarted. The same
  entry can also recover a fully collected dispatch if the writer proves
  absence of registration effects under lock. Preserve unresolved attempts.
  On `resume_accepted`, keep the turn active and use the
  [read-only recovery observation](cli_contracts.md#recover-integrated-finalization)
  with the shell's `resume_id`. Check actual registrations before proceeding.
  Never infer success or another dispatch permission from acceptance or silence.
- **Parent-managed shared-file registration:** only for the `prepare` route,
  use the retained `submit_command` under [manual completion](#manual-completion).
- **Direct complete-byte transport:** use its retained originals and
  [registration procedure](#direct-review-transport).

When Findings require judgment, use [Repair Findings](#repair-findings).
A partial success preserves every successful stage; resolve the reported blocker
and continue only the remaining tail. An incomplete, lost, uncertain or contradictory report
uses [finalization recovery](cli_contracts.md#recover-integrated-finalization)
for an integrated intent, or [handoff recovery](#review-handoff-recovery) for
parent registration. Recovery alone is not a reason for a new target or review.
Changed material/basis requires its new target and fresh gates. For same-basis
NG, missing material or failed reviewer observations, use the explicit
[same-basis continuation](#same-basis-review-continuation); preserve old results
and successful stages.
No individual ACK, result re-query or routine status call is added.
If waiting or notification failed, retain this same selected route and command.
`host_mutation=not_dispatched` for the latest call does not settle prior effects.
Unknown mutation or cleanup results use the applicable recovery before an
effectful continuation; successful registration, commit and completion are not
repeated. When recovery needs an external change, report the limitation and
resume condition and end the ordinary turn without claiming Task completion.

### Same-Basis Review Continuation

Use this exceptional route only for an admitted shared-file preparation when
same-basis results need supplementation or actual reviewer reassessment. First
use already qualified required judgments; do not restart reviewers or update
the target just because their chats advanced. Changed material, Contract or
conditions still require a new target. NG and unresolved Findings remain
blocking; explain a claimed error to the actual original reviewer and record
their successor judgment and [explicitly linked Finding
resolution](cli_contracts.md#finding-resolution) using its returned Receipt ID.

Invoke `review_handoff.py continue --repo <project> --task-id <original Task>
--target-generation <retained generation> --directory <review-directory>`
selected as a new unused area under the same
[handoff path rules](cli_contracts.md#handoff-path-and-validation),
with closed UTF-8 stdin: `{"version":1,"reviewers":[{"session_id":"<actual UUID>",
"action":"supplement","prior_receipt_id":null,"reason":"<bounded sanitized reason>"}]}`.
Select only needed actual reviewers; reassessment uses `action=reassess` and
the exact current prior Receipt ID. The helper derives the remaining original
inventory and preserves the preparation's manual/integrated route. No new
commit permission, intent, reviewer dispatch or host effect is authorized.

To explicitly move selected reviewers from a legacy save-based preparation to
enabled answer collection, add `--migrate-legacy-reviewers` for their first new
continuation. This saves their future dedication while preserving old results;
it does not manufacture an initial dispatch binding. Later continuations reuse
that saved dedication. Do not add the flag to reinterpret an already issued
round, bypass registration of saved answers, or replace missing native proof in
a collected initial preparation. The returned pre-send arm procedure below
still applies, and each new continuation needs its own observation boundary.

For an old version-two saved answer that current storage-field privacy rejects,
the same explicit command may add `--replace-rejected-answers`. Select exactly
the rejected reviewers with `supplement` and null prior Receipt; do not copy,
edit or summarize their rejected bodies. The helper must prove complete
unregistered state under exclusion and retain healthy siblings before returning
new requests. This is distinct from resuming registration of the same original.
Registered, partial, unproven-effect, changed-basis or legacy/mixed cases cannot be
forced through it. Preserve its exact fence/directory on interruption; use only
returned readiness/arm instructions. Valid NG/unable results retain their gates.

If known cleanup is required, use the existing authorized `review_wait_stop`
once, then reconcile the same saved request/directory. Unknown effect or worker
exit blocks replacement; do not replay or choose another output location.
For a newly issued version-two collected continuation, use the returned
pre-send arm instructions: call `review_answer_collect` with the original
Task, the selected actual reviewer IDs in order, and `action="arm"` before
sending the returned requests. It records the prior terminal turn as excluded;
it does not send anything. Do not arm after sending, reset an existing
boundary, or resend after an unknown outcome. An unfinished previous turn must
settle first. Then send only the returned selected requests under existing
permission. An integrated round uses `review_answer_collect` with the original
Task and selected reviewers to recover any missing saved originals, then uses
its generated `resume_command` once the exact originals are complete. Manual
rounds retain their authorized wait and submit route. Valid results are frozen
once; further reassessment needs another explicit continuation. Legacy issued
requests keep their returned read/save instructions.
A reconciled request returns no redispatch instructions. A fenced or settled
transition with no Packet digest has not exposed executable requests; after known cleanup
settles, its first ready response supplies the selected requests. Retain its new Packet,
continuation identity, actual reviewer handles and generated commands. Manual
rounds may use the existing wait operation with only those reviewers. An
integrated round can inspect saved stages with `finalization_command` and
continue from the authenticated Desktop invocation with `resume_command`.
Registered retained results are reused; complete unregistered originals join
one atomic batch. A partial or changed original never authorizes registration.
Direct-byte transport and legacy preparation without a locator retain their
existing procedure; missing binding is not permission to reconstruct it.

### Complete Work

Report a complete received integrated success directly under the normal loop's
conditions; otherwise use [Continue after reviews](#continue-after-reviews).
Integrated completion already includes the confirmed commit and native Task
completion. Only the parent-managed route or an applicable explicit alternative
uses [manual completion](#manual-completion); review PASS alone is not Task done.

### Direct Review Transport

Use this alternative only when supplying complete Packet/result bytes instead
of the shared-file preparation route. The [normal loop](#bounded-operating-loop)
owns the shared current-target independence and Finding gates. Follow it
with direct `review target set <task-id> --kind git_snapshot --json` and, only
for `receipt_required`, `verification receipt add` instead of the helper.
Use the returned target generation and route; never invoke both transports for
one operation. Retain `data.task.review_target_generation`,
`data.verification_route` and `data.blocking_code` from the target response:
`not_required` or `runner_pass` with null code uses its Packet;
`receipt_required` with null code requires verification and one aggregate Receipt
under the normal loop's result/duration/coverage rules. `blocked` with a non-null
code, or any missing/other pair, stops closed. See [target inputs](cli_contracts.md#review-target) or
[Receipt inputs](cli_contracts.md#verification-receipt) when those forms are needed.

Use the actual
`data.review_preparation.packet` only with `data.review_preparation.status=ready`
by Receipt registration, or directly by target setting for `not_required` or
`runner_pass`. No second prepare/show/context, extra verification or Receipt is
needed on those successful routes. Source registration success alone is not
verification PASS; `blocked` or `failed` preparation stops review continuation.
Pass the complete obtained object directly when the review
transport supports it; do not save and reread a Packet merely to relay it.
A shared Packet file is optional when the transport needs one: preserve the
complete obtained object mechanically, without reconstructing it from displayed
excerpts. A missing, cut-off or differently bound Packet is not delivered;
recover the complete retained response or use the [bound recovery procedure](cli_contracts.md#review-prepare).
Do not repeat target setting or Receipt registration. The Packet's bounded
`changed_paths_truncated` flag is not transport truncation and never narrows
the exact material to review.

Give that actual packet to the required independent reviewers; do not rebuild
Task/Contract/target prompts from separate reads. The command launches no
reviewer and stores no packet/result. Use the Packet's `review_target`,
`contract.revision`, and `task.task_id` for result binding. Standalone
preparation success by itself is not verification gate success.
Before dispatching authorized reviews that may outlive this parent turn, use
the [normal waiting procedure](review_wait.md#normal-wait) directly.
Follow the Packet's target-kind inspection instruction:

- `git_snapshot`: matching stage-0 index against the stored base, never
  unstaged or untracked worktree material;
- `git_commit`: target commit tree/blobs against first parent, or empty tree
  for a root, not ambient HEAD/worktree;
- `diff_fingerprint` or `external_revision`: no PASS until exact supplied
  material is demonstrably bound to that value.

Ask each reviewer to complete the Packet's `result_template` using its
`result_instructions`, preserving the filled identity. Null placeholders are
unfinished, not defaults: supply actual verdict, sanitized summary, provenance
and Findings, using an empty Findings array only after finding no issues.
This format guidance does not replace exact artifact and authority inspection.
The [structured result reference](cli_contracts.md#structured-review-results)
remains available for registration detail; a normal Packet needs no separate
format lookup.
Pass each complete original JSON by reference or bytes; do not regenerate its
content from a summary or fill missing provenance. Where shared files are
available, fix each reviewer's distinct unused ignored result path and the
registration command before dispatch. Supply those exact paths with the complete
Packet in the same review request, so neither side rediscovers or retypes them
later. Retain originals until the registration outcome is known.

Submit complete original JSON through the existing
[stdin interface](cli_contracts.md#structured-review-results). Use its returned
Findings and `review_gate`, not a routine confirmation read. If the source
instead supplies actual single-Receipt declarations or requires correction,
use [handoff recovery and alternative results](#review-handoff-recovery);
never invent missing claims or use single calls to bypass a rejected batch.
Then use [manual completion](#manual-completion) when its gates and authority permit.

## Manual Completion

Use only for the parent-managed route, explicit user choice, or an unsupported
integrated target/environment. Existing authorization and current verification,
review and evidence gates still apply. A completed integrated report needs no
manual tail; use [Continue after reviews](#continue-after-reviews).

For shared-file `prepare` only, after all reviewers end, run the retained
`submit_command` once. It confirms the Packet, complete originals, bindings and
bytes before registration. Do not first obtain save reports with
`list_agents`/`read_thread`, display original JSON or add a routine show/check.
Missing/invalid files stop the whole batch; failed or unknown registration uses
[handoff recovery](#review-handoff-recovery). Use the returned
`data.receipts[].findings`, summaries, IDs and `data.review_gate`, including every
low Finding and older blocker. `changes_requested` is a result to judge with
[Repair Findings](#repair-findings), not a transport failure; a short
acknowledgement cannot replace Findings. The review gate neither asserts
verification PASS nor completes the Task. Direct transport performs its own
registration before reaching this completion step.

For manual completion of a reviewed `git_snapshot`, create the completion commit through the
project's approved Git workflow without changing the reviewed staged tree.
Only after confirming that commit itself succeeded, use its full commit ID
for completion. Once the specific commit is authorized and all required
verification/review judgments are settled, the caller may do this in one
disposable PowerShell tool invocation:

```powershell
$ErrorActionPreference = 'Stop'
git commit -m "<project-approved message>"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$taskgovCommit = git rev-parse --verify 'HEAD^{commit}'
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Output $taskgovCommit
python .agents/skills/task-governance-tool/scripts/taskgov.py task complete <task-id> --verification-complete --review-complete --completion-evidence-kind git_commit --completion-revision $taskgovCommit --json
exit $LASTEXITCODE
```

POSIX equivalent:

```sh
git commit -m "<project-approved message>" &&
taskgov_commit=$(git rev-parse --verify 'HEAD^{commit}') &&
printf '%s\n' "$taskgov_commit" &&
python3 .agents/skills/task-governance-tool/scripts/taskgov.py task complete <task-id> --verification-complete --review-complete --completion-evidence-kind git_commit --completion-revision "$taskgov_commit" --json
```

Keep the full commit ID and complete CLI response. A successful commit followed
by failed completion leaves a real commit, not an entirely failed operation.
Resolve the returned gate failure and retry only the necessary completion tail;
never recommit merely to recover registration. After a lost response, inspect
Git and public Task state first, preserving any successful completion. New
approval or unresolved judgment ends the combined call.

The commit must have exactly one parent equal to the captured base and the same
tree; root and merge commits do not satisfy a snapshot target. Taskgov does not
stage, create branches, push, open PRs, or write Issue comments. Only the
explicit integrated helper creates the fixed-target local commit.
Completion revalidates current verification/review gates, unresolved Findings,
sequential predecessors, and the evidence binding.

Only when applicable, use one of the other evidence forms instead:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task complete <task-id> --verification-complete --review-complete --completion-evidence-kind external_revision --completion-revision <revision> --completion-evidence-reason "Approved external release" --external-revision-approved --json
python .agents/skills/task-governance-tool/scripts/taskgov.py task complete <task-id> --verification-complete --review-complete --commit-not-required --json
```

External revision requires an actual approved durable revision and reason.
`commit_not_required` is for no managed material change and requires a matching
`diff_fingerprint` target. These forms are mutually exclusive.

Optional inspection only: add `--check --read-only` to the intended complete
command. This is absent from normal success, records no authorization token,
and never replaces the write's fresh revalidation.
Maintenance warnings preserve the successful business result; follow
[continuity warnings](cli_contracts.md#internal-continuity-boundary), not a new retry loop.

## Review Handoff Recovery

Use only for a failed, incomplete or uncertain handoff/registration, a result
requiring correction, or the alternative received-result format below. Stop
continuation and preserve originals and residue. A helper submit error with
`registration_status=not_started` requires correcting/recovering the indicated
input, not a routine core-state read. Missing, corrupt or mismatched files never
authorize submitting a valid subset. A lost save acknowledgement can be resolved
by the retained submit's file confirmation; do not repeat save. For an unknown
registration outcome (`registration_status=unknown`, lost/truncated output or
post-commit emission failure), inspect existing public recorded evidence before
deciding whether any retry is safe. A failed save/readback
needs a new unused path, never overwrite. Preparation-only recovery uses its
saved binding/Receipt ID and [bound recovery](cli_contracts.md#recover-review-handoff),
not another target or Receipt write.

Invalid input saves no prefix. Obtain corrections from their actual source.
Post-commit display warnings or emission failure do not undo saved results.
If a response is lost, inspect recorded state before retrying. For an unchanged
all-collected manual preparation, the retained submit command supports
[locked recovery or exact recorded-batch confirmation](cli_contracts.md#recover-review-handoff);
it never repeats a committed registration. Legacy replay remains rejected, and
changed ownership or target cannot be repaired by reusing stale answers.
JSON grants no approval. Use a named-reviewer approval flag
only with actual current user approval under the existing fallback rule.
If the received review is not in that structured format but supplies the actual
Receipt declarations, use the [single Receipt path](cli_contracts.md#review-provenance)
and record its actual Findings through the existing Finding command. Do not
invent missing verdicts, provenance, or target binding to manufacture either
input. Correct invalid/incomplete results at their source; splitting a rejected
batch into single calls must not bypass its rejection. This is a choice from
the received result, not another routine comparison, probe, or reference read.

## Independent Reviewer

Use this section when explicitly assigned an independent review. You review
the complete exact target under the project's current authority; you do not
set targets, register results, commit, or complete the parent's Task. If your
role is different or uncertain, ask the caller to use the applicable
[full-Packet route](#direct-review-transport); do not infer independence.
That conditional route is not an additional ordinary read.

Read the applicable project authority and inspect the complete change list and
every complete diff according to the view's or supplied Packet's target-kind
instruction, including additions, deletions, renames and mode changes. Follow
affected source, tests, dependencies and governing sections as needed for judgment.
Read needed before/after context; complete before/after file bodies are not a
blanket prerequisite. Follow project mandatory reading rules and expand to full
files when needed. Do not
substitute ambient HEAD/worktree content or a prior review. A supplied
fingerprint/external revision needs demonstrably bound material before PASS.
Use the provided verification evidence; do not invent unobserved checks.
Failure, missing text, output truncation or a target/material mismatch prevents
judgment until the required material is recovered. A bounded
`changed_paths_truncated` list never narrows your review to those paths.
No normal `show`, `doctor`, format lookup or parent-guide read is needed.

When the fixed reader or live Git is inaccessible, a staged-snapshot request
can identify a saved Packet by path and SHA-256 and point to an owner-supplied
snapshot index. Read the Packet and index directly. Verify the Packet bytes,
Task and generation, base commit and tree, stage-0 fingerprint, changed-path
set and required blobs and diffs. A confirmed mismatch takes precedence over a
saved export. Report unavailable live checks and use the issued protocol's
insufficient-material outcome if the required content cannot be verified.

Each reviewer reads required common rules, procedure, and focus material
themselves and judges the whole target independently. When locations and
necessity are already known and no read depends on another read's result,
retrieve them together in one supported tool invocation. Keep each source,
complete text and individual outcome visible; no parent's or other reviewer's
interpretation substitutes for your reading or judgment. For example, an
already-required review rule and an already-identified API contract can be
separate results in one invocation. Read newly discovered dependencies later,
not as guessed inputs. Recover failed, missing or tool-truncated required material
before PASS; successful siblings need not be repeated. Unread unrelated full
bodies are different from information still needed for judgment. Use individual reads when
batching cannot deliver complete material. Project AGENTS/authority reread
rules remain; no fixed file/line cap, summary substitute, reading ledger or
extra prerequisite is added.

Fill the provided `result_template` using `result_instructions` and your actual
judgment, provenance and every Finding, including exact file/line references.
If the generated request specifies the five-field final answer, follow that
request directly: preserve all Findings/checks/limitations, use `unable_to_review`
when the assigned independent review cannot be affirmed, and run no save/submit
operation. The legacy provenance declarations below apply only to its template.
Use honest unknown model/Skill identity/version declarations when unavailable;
do not search internals merely to fill them.
Keep the supplied identity unchanged. Null claims and collections are unfinished,
not defaults for independent, PASS or no Findings. Preserve the complete original
JSON. Neither route authorizes you to invoke the parent's registration command.

### Direct Packet Reviewer

For direct transport without shared-file operations, read the supplied complete
Packet itself; do not create a file or run a helper to relay it. Its format
instructions already apply; parent registration and inapplicable format detail
in the full Packet are not your operations. An absent/incomplete Packet is a failed
handoff to report, not permission to reconstruct one or select another transport.
Return the complete original through the caller's existing byte/reference
channel; do not replace it with a summary or claim a saved-file acknowledgement.
Report questions, missing material and uncertain delivery to the caller;
preserve the original and do not blindly resend after an unknown outcome.

Use the Packet's `verification_evidence` when present as preparation-time
context bound to its Task/Contract/full target. The expectation is not a result;
manual Receipts are caller attestations, qualifying Runner results are observations,
and waiver is not execution. An absent legacy summary or an unsatisfied gate is
not PASS. Independently judge quality; investigate or ask when needed.

### Shared-File Reviewer

The generated shared-file request and its output are self-contained; this
section is fallback/reference guidance, not an additional normal prerequisite.
The request supplies the role and fixed commands; its read output's
`result_instructions` supplies the review/save procedure. Follow explicit
section/page/range recovery until required context and material are complete.
If matching content cannot be recovered, report the insufficiency before judgment.
When the request supplies shared-file operations, use its fixed
`review_handoff.py read --repo <root> --packet <path>` command in place of reading the raw
saved Packet. Its output retains Task/Contract/target,
verification requirements, review tier, changed-path limits, focus, required
output and the unfinished result template with all applicable format rules.
It also returns `context_check=matched_at_read` after comparing the saved
Task/Contract/target with the existing public read, plus `review_material`.
Its current `verification_evidence` and `verification_guidance` supply the
saved verification summary and its source/limits in that first read. Do not
require parent transcription or routine extra lookup for already supplied
information. Evidence availability is not execution authentication, sufficient
testing or review PASS; necessary investigation and questions remain allowed.
For Git, the read returns fixed material mappings and collection/recovery
commands. Use collection for the first required governing/source/test reads,
selecting only needed dependencies as JSON paths; known paths need no listing.
Read governing text before judgment and follow discovered dependencies.
Complete matching immutable bodies may be reused across authority reading and
review. A filename, summary or incomplete delivery cannot establish that match.
Confirm every changed entry and complete diff, then retrieve the before/after
context needed for the affected behavior and its dependencies. Whole-file
addition/deletion diffs require their referenced body. Complete before/after file
bodies are not a blanket prerequisite; project reread obligations still apply.

Small reads/collections remain complete in one response. Overflow is explicit:
fetch the returned context/material/verification section commands and all their
contiguous ranges, and use changed-entry pages or individual object ranges as
directed. Retain Packet/selection/content digests and returned coordinates;
continue collection with the same selected-path stdin. Never substitute a
summary, ambient HEAD/index/worktree file or a different generation.
`--material-details` supplies retrieval instructions without listing unchanged
files. Only explicit `inventory_command` requests its bounded 20-entry/4096-byte
pages. Omitted paths remain directly collectible; unknown locations can use
fixed-revision directory discovery.

Allow enough output capacity in both the execution tool and outer return for
up to 100,000 response bytes, one response per call without batching/echoing.
Token-based host limits are separate from these byte limits. The helper allows
20,000 UTF-8 bytes for the aggregate body text, another 20,000 for patch text,
and up to 20,000 per individual text/section range, within a 100,000-byte
wrapper-inclusive response limit. These are decimal 20 KB/100 KB capacities,
not exact measured model tokens or a guaranteed 5,000-token ceiling.
Actual host truncation still requires recovery.
`list` supplies selectors; `partial` supplies only a page/range; `incomplete`
reports unavailable material. The last range alone does not constitute the full
document. Reuse only matching fully received text and fetch missing ranges or
new dependencies instead of repeating successful siblings. Do not relabel a partial
collection as complete because only needed context was read: remaining unrelated
full bodies alone do not prevent judgment, but missing required context or diffs,
binary files or submodules need resolution/reporting before PASS.
Delivery status and exit zero never prove review coverage or PASS.
This is not a replacement Packet or future freshness guarantee.
When independently selected, already-authorized verification needs files, the
ordinary Git view's short `verification_workspace` notice directs you to the
existing `recovery_command`. Only when needed, that detailed read supplies
`template_ready`, `caller_language=python` and a fixed `caller_code` template.
It does not yet select/probe temporary storage or prove workspace availability.
Run the template in one host/tool invocation: selection, preparation, your
already-selected verification and cleanup. Supply the existing argv/timeout and
its known all-processes-ended condition; do not rebuild lifecycle shell code or
split a host-scoped temporary parent across calls. This is not a normal
read/collect/save prerequisite.
Prepare restores the fixed target; it never executes
code. Run the existing approved check only after ready, in its returned working
directory, and inspect your own actual results. Do not reconstruct source or
tests, substitute another reviewer's PASS, or treat failure/timeout/incomplete
output as success. This copy is not a security sandbox. The template emits the
exact cleanup command before creation. Keep it until all its processes end,
including failed/timed-out checks, then use it. A child exit alone does not prove
descendant exit. Timeout/interruption or unknown process lifetime retains the copy
for inspection; the helper never supervises or terminates verification processes.
Lost preparation output is recovered through that retained cleanup handle;
uncertain cleanup requires inspection, not blind preparation or deletion.
The generated location stays fixed across temporary-environment changes. Keep
the retained cleanup binding unchanged; do not substitute a destination or change permissions
to force admission. An unknown cleanup state does not prove residue exists;
not_started does not prove absence or safe retry. Read the closed diagnostic
stage/reason and inspect the actual limitation before recovery. Missing parents
are never recreated or reselected. Loss of whole-call output remains unknown.
Unsupported material retains the existing retrieval route. This option adds no
parent choice, mandatory test or completion gate and is absent in records-only
mode. It does not enable Runner, configure a Plan or grant execution trust.
Opaque diff/external targets explicitly require supplied material and binding
evidence; a successful read does not supply or verify that external content.
An absent/incomplete Packet is a failed handoff to report, not permission to
reconstruct one or select another transport. Give the complete original once
to the request's fixed UTF-8 save operation, without writing save/validation code.

For shared files, only `ok=true,status=saved` confirms the saved original; it proves neither review
truth, independence, registration nor completion. Read that acknowledgement and
return its path, verdict and Finding count once in the final response, without
echoing JSON or a duplicate normal-success message. Questions and failure reports
remain appropriate. On failure or a lost response, preserve the original/residue
and report the uncertain outcome: do not overwrite or blindly resend. Necessary
investigation remains allowed; the caller handles registration/recovery through
the [handoff failure rules](#review-handoff-recovery).

## Repair Findings

For returned Findings, use their actual `review_finding_id` from the successful
registration response (batch: `data.receipts[].findings[].finding.review_finding_id`).
After confirming fixes, record [selected resolutions](cli_contracts.md#structured-finding-resolutions);
share a reason only for explicitly grouped IDs, never derive resolution from PASS.
Preserve successful resolutions after a lost response and resubmit only IDs
proven still open. Unselected Findings and original content remain unchanged.

A current-generation `changes_requested` Receipt or unresolved high/medium
Finding blocks completion. A fix changing material, Contract or conditions
requires a newer target and fresh qualifying reviews. If that basis is unchanged
and an actual judgment needs correction or missing material needs supplementation,
use [same-basis continuation](#same-basis-review-continuation) under its admission,
original-reviewer and explicit Finding-resolution conditions. A PASS alone never
resolves a Finding. A result that remains blocking counts as an unsuccessful
remediation cycle. If test or review failure recurs after an
attempted repair, read [reconciliation.md](reconciliation.md#reconciliation-and-test-repair) before another
materially equivalent repair.
Resume the [normal loop](#bounded-operating-loop) only with qualifying evidence
for the applicable current basis; unresolved blockers still stop completion.

## Reopen

Done Tasks are write-locked. Reopen approved follow-up work only as an isolated
transition using the known Task ID:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task edit <task-id> --status in_progress --reopen-reason "Approved follow-up correction" --json
```

Do not combine reopen with other edits. History is preserved for audit, not
current gates; fresh verification basis, target, reviews, and completion
evidence are required.

## Taskize Or Add Scope

Registration and scope changes use two explicit authority events: a request to
register or taskize already-authorized work, and an explicit scope addition to
an `in_progress` or `review_pending` Task. Discovery, a test failure, an Effort
result, task size, difficulty, or model preference does not authorize either. Replies
and clarifications about the same outcome stay in the same event; only
materially changed scope, order, or permission authority starts another event.
New concrete evidence within the same request may instead justify a
[write-free boundary reassessment](#reassess-task-boundaries). It grants no
registration or Contract-change authority.
Keep the authority envelope, candidates, fragment coupling, grouping, and Tier
basis session-local; do not persist a classifier record, worksheet, or basis.
For an explicit addition to active work, apply
[the scope-addition disposition](#explicit-mid-task-scope-addition).
On failed, partial, or uncertain registration, stop blind replay and follow
[Partial-Add Recovery](#partial-add-recovery); successful registration needs no
recovery read.

### One-Pass Select-Split-Merge

Apply this fixed sequence once, including when the result is one Task:

1. **Select** one authority envelope containing the complete authorized
   outcome, its permission boundary, binding order, explicit Contract facts,
   and binding Review Tier mappings.
2. **Split** once into flat candidate responsibilities where separate completion
   has a concrete purpose: separate approval, usable early handoff, or finishing
   one outcome while another is held, or a foundation releasing already-authorized
   downstream work through a stable, independently accepted interface, including
   handoff to another owner. Being separately implementable or testable,
   or having different files, modules, or feature names, is not enough. Conserve
   the complete, non-overlapping scope and explicit permission unions without
   omission or expansion; use only order representable by existing lane/order.
3. **Merge** coupled fragments and internal work on the same outcome when separate
   completion would change no decision or use and mainly repeat gates. Form all
   concrete transitive groups in one global pass. Preserve explicit approval,
   order, and acceptance boundaries, and keep responsibilities separate when
   combining them would obscure which changes and checks satisfy each acceptance
   condition. Shared files or tests alone do not force a Merge; ambiguous
   ownership uses the fallback below instead of a guessed owner.
4. Treat the result as final on that evidence and authority. Do not recursively
   classify, run a second Merge or re-Split on the same facts, create a
   parent/child graph, or optimize by size or Task count. New evidence uses the
   reassessment route above before any authorized repartition.

A provisional candidate states one bounded responsibility, its authorized
consumed inputs and produced outputs, and any concrete fragment-to-owner
coupling; judge final viability only after Merge. Each final group must own its
bounded responsibility, leave a correct repository state after represented predecessors, carry locally
attributable verification and review, use existing lane/order, and be resumable
by a fresh agent from its Contract, routed authority, and predecessor outputs.
Every group keeps acceptance, verification and review sufficient for its entire
combined scope, including normal, failure and recovery paths within its
responsibility. Implementation completion and production activation are separate
decisions: a correct inactive intermediate state can complete, while activation
still waits for all required units and final integration verification/review.
Shared activation alone does not require one Task; local gates and final
integration gates never replace each other. Use these criteria in the existing pass, without
scores, token estimates, recorded split reasons, or extra confirmation steps.

For fragments, enabling foundations, or uncertainty about separate-completion
benefit, use [Split And Merge Cases](#split-and-merge-cases). These cases apply
the same pass; they do not authorize another classification.

### Registration, Contract, And Ordering

Register only explicit user-approved work. Use [single-Task flags](cli_contracts.md#task-add)
for one group; for a finalized multiple-Task set use
[batch registration](cli_contracts.md#batch-task-registration) once.
After registration commits, Taskgov can create only the new Tasks' missing
folders under a prepared `task-work/`, even before work starts. Registration
does not authorize implementation, other project edits, Git writes, network
access or external operations. A non-zero Contract copies only
explicit scope, acceptance, constraints, and authority reference.
For initial reference examples, see [Task Contract](#task-contract).
When checking the reserved Task-ID reference form, use its
[ID and revision rules](#contract-revision); reading them grants no revision authority.

Set the whole Task's verification expectation, or an explicitly justified
`--verification-not-required` reason, in that same registration or an existing
edit. An unknown requirement may remain unspecified during work, but cannot
complete. Acceptance prose and `--verification-complete` do not declare it.
Use no extra read or question solely to repeat already-authorized requirements.

Use initial `in_progress` only when registration **and immediate implementation**
are authorized and existing selection/predecessor order permits starting it;
never displace active work or an earlier ready candidate. Otherwise use the
appropriate initial state, normally `ready`. Registration-only authority,
`selection=none`, omitted candidates, initial status and context selection grant
no start permission or proof that competing work is absent. Paused/blocked work
alone does not prevent unrelated ready work. Use the response's ready
`data.context_preparation.context` for the selected ID, complete Contract and
gates; that selection need not be newly registered. No second context read or
redundant start edit is needed. Failed context preparation follows a committed
registration: recover with `task context`, not another add. See the exact
[registration result](cli_contracts.md#task-add).
Registration `task_ref` and `event_ref`, when present, point to the proven
identical content within that same response. Use the destination directly;
do not compare, rebuild, reread or register again. Registered IDs and batch
input indices remain explicit even when the selected work differs.

Check `data.task_folders` separately from context preparation. On `incomplete`,
report the reason and affected Tasks, retain all registered IDs and use
[explicit Setup](#first-use-and-optional-diagnosis) for authorized repair.
Never register again to recover folders. Use the selected Task's path when
working, even if the response also lists folders for different Tasks.

When the outcome and registration permission are clear but the authority lacks
truthful split or complete Contract detail, register one whole-outcome
revision-zero Task. Ask one grouped question containing all and only the missing
facts, with no partial write, only when user-mandated separate boundaries cannot
be represented truthfully or the outcome or permission boundary is too unclear
for one honest whole-outcome Task. Missing size, implementation, path, or test
detail alone does not cross that sole question boundary.

When binding authority requires a design decision before an implementation
Contract can be truthful, apply [Design-First Registration](#design-first-registration)
before writing. For an illustrative initial-state command, see the optional
[Registration Example](#registration-example).

Do not invent dependency graphs or import a project plan. Initial `done` and
initial `paused` are rejected. For an initially blocked task, supply
`--blocked-reason`. Let the deterministic CLI fill omitted sequential
lane/order fields and return them.

### Review Tier Selection

A binding authority mapping is the minimum Review Tier for its governed scope.
Ordinary registration or splitting cannot lower that floor. With no binding
mapping, use this closed fallback:

| Scope delta | Review Tier floor |
|---|---|
| Schema or migration; JSON contract; CLI write behavior; target-project mutation; privacy or logging; Skill trigger; verification, review, or completion gate; milestone or plan acceptance; implementation-binding normative documentation | Tier 2 |
| Wholly mechanical and meaning-preserving work | Tier 0 |
| Every other bounded scope | Tier 1 |

An explicitly authorized higher Tier is allowed. Unknown facts, size,
difficulty, duration, failure count, safety wording, or reviewer availability
never alone selects Tier 2. Splitting cannot lower a Task's applicable floor,
and a sibling Task's Tier does not propagate. Every final Task must satisfy its
own gate rather than relying on later integration review.

## Split And Merge Cases

Use with the [one-pass rules](#one-pass-select-split-merge) when candidate
fragments, enabling foundations or separate-completion benefit need resolution.
A provisional fragment may expose that it cannot stand alone; do not reject it
before the global Merge. A foundation need not provide standalone user value.
Its stable inputs/outputs, correct intermediate state, independent acceptance
and normal/failure/recovery checks must support handoff for already-authorized
downstream work, including a later unit of the same request, not an imagined
future consumer. A separate team or immediate production launch is not required.

For example, a JSON contract needed for an approved consumer team's early start
may remain separate from its later CLI consumer. If both only complete one
inseparable responsibility with no independent acceptance or handoff, their different tests do not justify
separate Tasks. A fixture-only fragment Merges into its concrete consumer. A
tutorial with a separately scheduled handoff can remain independent even when
it shares files or checks with the feature. These examples add no outcome or
permission beyond the selected authority envelope.

## Reassess Task Boundaries

During already-authorized investigation or work, newly established dependency,
persistence or recovery boundaries, or concrete inability to map acceptance to
changes and checks, may show that the current Task boundary is unsuitable even
within the same request. Explain that new evidence and propose a bounded
alternative using the [one-pass criteria](#one-pass-select-split-merge), including
its normal, failure, recovery and final integration gates. This is a write-free
proposal, not permission to register, revise, move scope, reset evidence or
declare an unfinished remainder done.

Size, difficulty, elapsed effort, failure count, a merely suspected dependency,
or a preference for more/fewer Tasks is insufficient. Do not repeat a split or
merge proposal on the same evidence, including during reconciliation. Continue
safe authorized work under the existing Contract while a proposal is pending;
pause/block only under the existing conditions.

Apply a proposed repartition only after explicit authority for its concrete
registration, scope moves and Contract revisions. Reuse already-given authority
that covers those exact changes; otherwise obtain the missing decision once.
Then apply the common pass to that authorized event, conserve the full scope,
permissions and represented order, and use existing registration/revision paths.
Retain prior evidence as history; semantic revisions require fresh exact-target
verification and review. Neither renamed Tasks nor old PASS receipts complete
new responsibility boundaries. No proposal ledger, new Task model or recurring
check is introduced.

## Design-First Registration

When explicit authority or an implementation-binding owner requires a design
decision before an implementation Contract can be truthful, apply the
[common registration rules](#taskize-or-add-scope) and register only the bounded
design responsibility unless existing authority already states truthful ordered
design and implementation Contracts. The produced decision is authority and a
declared input for a later explicit implementation-registration event; do not
invent an implementation Task. If already-authorized design and implementation
cannot each satisfy the final-group conditions, the same global Merge keeps
them together. Each Task retains its own verification and review gate.

## Registration Example

This optional example illustrates the [common registration rules](#taskize-or-add-scope).
For a bounded non-mechanical contributor-guide update with no protected delta,
Tier 1, explicit registration and immediate-work permission, and all earlier
Tasks in its lane complete, an eligible revision-zero registration may be:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py task add --repo <target-project> --title "Clarify localized contributor guide" --kind sequential --lane TG-EXAMPLE --order 20 --priority normal --status in_progress --review-tier 1 --json
```

The example leaves verification unspecified; declare its actual requirement
before completion. Contract revision zero remains valid under the existing
gates and does not itself require later Contract creation. The example creates
no permission to start other work.

## Explicit Mid-Task Scope Addition

Only for an explicit scope addition to an `in_progress` or `review_pending`
Task, use the [taskization authority and one-pass rules](#taskize-or-add-scope).
Discovery or a failed check alone does not authorize this branch.
New concrete evidence without a scope-addition instruction uses
[boundary reassessment](#reassess-task-boundaries) to propose changes only.

Apply the same completion-purpose and Merge criteria once to the addition and
its relationship to the current responsibility, then choose one disposition:

- `keep-current`: already-covered scope makes no Contract write and preserves
  the current Tier;
- revise or Merge into current: use the maximum of the current Tier and every
  resulting floor. When higher, raise the Tier first and then make the semantic
  [Contract revision](#contract-revision), using its complete four-option example
  and partial-failure recovery; never auto-lower or advance review between those writes;
- successor: use the successor's own scope floor and existing lane/order.
  Register it only when explicit taskization or separate placement is present;
  otherwise make one write-free proposal; or
- Handoff: when truthful placement is not yet possible, use the existing
  bounded Handoff and then continue, pause, or block only under their existing
  conditions.

Moving already-covered work requires explicit repartition authority. An
unrepresentable order creates no implicit dependency. Scope preservation occurs
before any pause or block, and this guidance adds no normal-loop call. A
semantic Contract revision retains the existing target and evidence
invalidation effects; `keep-current` preserves them only under ordinary
exact-target rules.

## Partial-Add Recovery

Use this branch only after failed, partial, or uncertain registration under
the [current registration authority](#taskize-or-add-scope).

A structured batch either registers every input or rolls back its entire set;
after a confirmed rollback, correct the invalid input and resubmit that explicit
set. A missing response is not a confirmed rollback: inspect the registered
Tasks first, preserve successes, and add only a proven missing remainder under
current authority. Never blindly replay the batch or delete successful Tasks.
No extra confirmation is needed after a successful mapped response.

If a strict subset of a multi-Task `task add` sequence succeeds, stop and read
the exact registered set. During the same uninterrupted event, compare it with
the still-transient final set, preserve successful additions and the authorized
remainder, then add only groups proven missing after the ordinary failure is
resolved. Do not delete, duplicate, repartition, batch-retry, or rerun
Select-Split-Merge.

If interruption loses the transient final set, do not reconstruct or rerun it.
Use existing Handoff only for a truthful bounded remainder summary. Any later
write requires current explicit authority; use the sole grouped question when
the exact remainder or permission is unclear, or one confirmed revision-zero
remainder Task when both are clear.

## Safety Boundary

- Keep secrets, tokens, authorization data, raw stdout/stderr, stack traces,
  environment dumps, private prompts/reasoning, full chats/reviews, and large
  diffs out of local task inputs.
- Do not submit `dispatch_authorization=<value>` or a
  `"dispatch_authorization":<value>` JSON key. Both are rejected for new
  input. Use neutral `operation_sequence` only as non-authorizing correlation
  or idempotency evidence.
- Use concise summaries, reasons, notes, checkpoints, findings, and receipts.
- Do not let inspection authorize target-file, Git, Issue, PR, network, or
  external-service mutation.
- Leave Evidence JSON and Viewer refresh to setup and bounded same-process
  post-commit maintenance. An eligible mutation can request an asynchronous
  backup from the existing project MCP service. No LLM action is needed to
  schedule or monitor maintenance.
