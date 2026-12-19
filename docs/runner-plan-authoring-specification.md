# Runner Plan Authoring And Control Specification

This document owns the current Runner Plan authoring/control behavior delegated
by the [product specification](specification.md#current-runner-plan-authoring-and-control-contract).
Implementation structure belongs in the
[Runner Plan authoring design](runner-plan-authoring-design.md).
The shared [Plan values and target admission](runner-execution-specification.md#eligibility-plan-and-materialization),
[Task Contract](task-operation-specification.md#task-contract), and
[maintenance](setup-state-specification.md#same-process-maintenance) contracts remain at
their existing owners.

## Current Runner Plan Authoring And Control Contract

This section is the current implementation contract for bounded Runner Plan
authoring. Explicit Plan authoring uses the action option to the existing
`task edit` leaf. The separate [standard verification entry](runner-execution-specification.md#delegated-integrated-verification)
may publish a missing Task entry under its own authenticated worker contract.
Both routes reuse the same closed Plan format and physical publisher.
Task-associated actions obey
the current [session ownership contract](task-operation-specification.md#session-ownership-and-recovery).

The separate explicit [Setup feature selection](setup-state-specification.md#optional-feature-selection)
may toggle only project `trusted_local` or create an empty Plan, preserving all
existing entries. It is not a Task-entry authoring action, bypasses no source
validation, and never dispatches Runner. The actions below keep their existing
Task-specific ownership and basis rules.

### Closed Draft And Actions

Authoring reuses the one existing ignored physical file
`<physical-package>/config/verification-runner.json` and the exact current
PlanV1/PlanV2 and corresponding Step member sets. It adds no second config,
per-entry enabled flag, tombstone, setup generation, or Git-tracked plan. The
only new caller document is strict UTF-8 JSON from standard input with the
closed shape:

```text
RunnerPlanDraft = version, steps
```

`version` is exactly integer `1|2`. The raw stdin document is capped at 65,536
UTF-8 bytes by reading at most one byte beyond the limit before rejection.
`steps` is one through 16 exact StepV1 or StepV2 objects matching that version
under all existing per-step,
aggregate timeout, literal-argument, and separate 65,536-byte final-plan
bounds. Unknown, missing, duplicate, floating,
non-finite, differently typed, malformed, trailing, empty, or over-bound input
is rejected before mutation. The draft never accepts Task ID, Contract
revision, expectation or criterion digest, coverage, Plan ID, trust, shell,
PATH lookup, review target, or command-discovery input. Taskgov derives the
addressed Task ID and exact future Contract/verification basis and fixes
`coverage="full"`; it does not infer a command, entrypoint, argument, coverage,
test sufficiency, or trust from repository files, project documentation,
verification prose, prior evidence, or an LLM decision.

After bounded UTF-8, duplicate-free JSON, closed-member, and member-type
recognition of either known Step shape, every caller-supplied string leaf (`step_id`, `mode`,
`entrypoint`, each `argv` item, and `cwd`) is passed unchanged through the
existing common deny-by-default privacy guard under the fixed field label
`Runner Plan draft`. This complete pass precedes draft version and matching
Step-version validation, leaf enum, grammar, UTF-8, and candidate validation.
Native Windows UTF-16 checks belong to process
admission, not the shared Plan decoder. A privacy rejection for an otherwise
recognized string leaf therefore takes precedence over `invalid_argument` and
returns `privacy_rejected`; malformed or duplicate JSON, unknown or missing
members, non-string member types, and raw-document overflow remain
`invalid_argument`. The guard is draft-input admission only: it neither changes
current Plan reader validation nor reclassifies an existing manually authored
Plan source.

The existing-leaf option is
`task edit <task-id> --runner-plan-action <action>`, where the closed action set
and effects are:

| Action | Standard input | Exact Plan effect |
|---|---|---|
| `replace` | one RunnerPlanDraft | Remove every entry for the addressed Task and insert one future-basis entry with the supplied steps at the earliest removed position, or append it when none existed. It is the only initial-set/upsert action. |
| `rebind` | not read | Require one existing entry for the Task, preserve its steps and position, and replace only its basis with the exact future basis. |
| `detach` | not read | Remove every entry for the addressed Task while preserving all other relative order; absence is an idempotent no-op and an empty entries array remains a valid retained Plan. |
| `disable` | not read | Set only global `trusted_local=false`; preserve Plan ID, every entry, and their order. An absent or already-disabled Plan is an idempotent no-op and no file is created for absence. |

On the first `replace` when the file is absent, taskgov creates a Plan with
the draft's version, fixed `plan_id="taskgov-local-plan"`,
`trusted_local=true`, and the one derived entry. On every present Plan,
`plan_id`, unrelated entries, and their order are preserved. `replace`,
`rebind`, and `detach` never change `trusted_local`; in particular, they do not
re-enable a disabled Plan. This contract adds no dedicated re-enable action or
restore workflow. It does not claim that a user cannot later make a separately
authorized direct local edit.

Only an explicit version-2 `replace` upgrades an existing v1 Plan to v2.
That publication re-encodes every step into the v2 shape while preserving
unrelated entry bases, order, limit values, and selected-entry digests. The
whole-Plan version and raw/semantic digests change; old basis/history records
are not rewritten. A v1 draft replacing an entry in a v2 Plan retains v2.
`rebind`, `detach`, and `disable` preserve the source version. There is no
automatic upgrade, downgrade, extra config, normal-loop call, or inferred OS
choice. The [StepV2 limit semantics](runner-execution-specification.md#eligibility-plan-and-materialization)
apply equally to decoding, authoring, and execution.

Per-Task cardinality is closed: `replace` and `detach` deterministically repair
zero, one, or multiple distinct-basis entries as defined above; `rebind`
requires exactly one and returns a bounded missing-entry or ambiguity error
otherwise; and `disable` is independent of Task-entry count after structural
Plan validation. An exact duplicate basis remains the existing invalid
`plan_ambiguous` source and no action rewrites it.

The first absent-file `replace` may create only the canonical physical
`config` directory when it is lexically absent, after the package-root,
containment, no-reparse, current-index, and effective-ignore checks succeed.
No other action creates that directory. A publication failure may leave only
that identity-owned empty ignored directory; it is not a Plan source or
authority and is never recursively cleaned as part of authoring.

### One-Invocation Task Coordination

A Plan action may be the only requested mutation, or it may accompany one
actual Task basis change in the same public invocation and under the same user
approval. A basis change is exactly a new Task Contract revision or a changed
Task `verification` value, including clearing it through an explicit
not-required declaration. Changing only a waiver reason with verification
already empty does not change the Plan basis. Title, description, status, priority, kind,
lane/order, tags, notes, review tier, pause/block state, reopen, completion, and
review-target changes do not independently require or authorize a Plan update.

When one valid present Plan has `trusted_local=true` and its sole entry for the
Task exactly matches the pre-edit current basis, a basis-changing edit must
include exactly one of `replace`, `rebind`, `detach`, or `disable`. Taskgov does
not choose an action or automatically carry the entry forward. An absent,
disabled, unreadable, malformed, ambiguous, already-stale, or no-entry Plan
does not hold Task authority hostage: a Task-only edit may still proceed under
the ordinary Task contract and the existing Runner remains fallback or
fail-closed. A requested Plan action still requires a valid source appropriate
to that action.

One invocation may combine a Plan action with other ordinary metadata fields
only when it also produces an actual basis change. Plan-only use supplies no
other Task-edit field. Runner Plan actions are incompatible with done,
completion-evidence, reopen, verification-complete, and review-complete modes;
they never invoke completion's Runner selector. A config-only `replace` or
`rebind` requires a current nonterminal Task and positive Contract plus
verification criterion. Config-only `detach` and global `disable` may address
an existing terminal Task because they perform no Task business write. The
positional Task ID binds project and Task scope; for `disable` it does not make
the global flag task-local.

The direct `task edit` invocation is the mutation authority. An agent should
present the combined Task and Plan disposition before invoking it, but no
mandatory preview command, confirmation token, second approval, or second
normal-path CLI round trip is added. `--read-only` retains its existing
write-rejection semantics.

The coordinator captures Task and ownership together before Plan preflight,
then checks the same generation in a short writer. For a config-only action
that check is the authorization point; its already-admitted bounded publication
can finish after a later handover. A new or stale operation is not authorized.
Combined edits use the same check in their existing Task writer. No SQLite
writer remains open for filesystem publication, and no new reservation record
or normal-loop confirmation is added.

Plan-only and combined edits use operation-local structural admission and
validate the complete selected Task, Contract pointer/content, criterion and
ownership relationships in their applicable reads. Unconsumed retained notes,
review histories and other Tasks are not audited merely to authorize an action.
The writer independently admits its current structure and selected basis; no
preflight result or caller-relative ownership display authorizes that writer.

### Ordered Commit And Partial Success

The coordinator first captures and validates the current Task, Contract,
criterion, Plan source, action, draft, option combination, and expected Plan
identity/digest. For a Task edit it derives the future basis and pure action
result in memory inside the existing bounded Task transaction, including
complete candidate Plan bytes only when normalized semantics change, then
commits and closes SQLite. Only afterward must the publisher revalidate the
expected absent-or-current Plan source for every action. A semantic no-op uses
that boundary only to confirm the expected source and performs no publication;
a changed action publishes the complete candidate by a single-file atomic
replacement. No SQLite writer spans a filesystem read or write.

The Task transaction and Plan publication are two separately committed
operations; they are not one atomic transaction. A Task/DB failure leaves the
canonical Plan unchanged. A detected source drift, failed required source
confirmation, or publication failure after a Task commit never rolls the Task
back and never guesses, merges, or overwrites newer Plan bytes. The requested
Plan disposition is then unconfirmed. Whether the expected source stayed
unchanged or another authorized writer changed it, no eligibility state is
inferred; the Task basis commit itself can change an unchanged entry's prior
exact-match status. The caller must not rely
on Runner execution until one explicit config-only `rebind`, `replace`,
`detach`, or `disable` succeeds. There is no compensating Task edit, two-phase
commit, pending SQLite row, retry daemon, or automatic repair.

The source check is a bounded compare-before-replace guard, not a claim of
cross-process linearizability, power-loss durability, Git/config transaction
atomicity, or zero drift after the final check. Existing target-set admission
remains the final freshness owner. Readers may observe only a complete old or
complete new canonical file; temporary material is bounded, private, and
removed on ordinary failure.

Without a Plan action, `task edit` retains its exact current success and
failure data. With an action, success adds exactly:

```text
runner_plan_update = action, status
action = replace|rebind|detach|disable
status = updated|unchanged|unconfirmed
```

`unchanged` means the pure action produces the same normalized Plan semantics,
including absent-source or missing-entry `detach`, absent/already-disabled
`disable`, and an otherwise identical replacement or rebind. A semantic no-op
has no candidate publication, does not normalize valid noncanonical raw bytes
as a side effect, and returns `unchanged` only after post-transaction
confirmation that the expected source still matches. `updated` means changed
normalized semantics were successfully published as complete canonical bytes.
`unconfirmed` is available only after an actual Task commit followed by an
unsuccessful required Plan source confirmation or publication.

Plan-only success returns the current Task, empty `changed_fields`, null
`event`, no Task/Contract write, and `updated|unchanged`. If required source
confirmation or publication fails after an actual Task commit, the command is
a successful partial result with the committed Task/event,
`status=unconfirmed`, and exactly one Runner-Plan-originated bounded warning:

```text
task_applied_runner_plan_unconfirmed
Task update completed but Runner Plan disposition is unconfirmed; apply an explicit Plan action before relying on Runner execution
```

Ordinary post-commit maintenance still receives exactly one opportunity for
that committed Task mutation. Its existing zero through three maintenance
warnings, when any, follow the one authoring warning in their existing order.
A pre-commit failure or config-only source-confirmation/publication failure
remains an ordinary failed command with the existing empty Task-edit failure
data and no maintenance. An action-bearing text success appends exactly
`Runner Plan: <action> <status>` after the existing Task/Contract lines; an
invocation without an action remains byte-compatible.

The new authoring failure map is closed:

| Condition | Code / exit | Fixed public message |
|---|---|---|
| caller Step string rejected by the common privacy guard | `privacy_rejected` / 1 | `Runner Plan draft appears to contain a secret, raw log, or dump content` |
| invalid action, stdin draft, candidate, or caller value | `invalid_argument` / 1 | `arguments are invalid` |
| incompatible Task-edit options | `invalid_option_combination` / 1 | `Runner Plan action cannot be combined with these task edit options` |
| required disposition omitted for an enabled exact-match entry | `runner_plan_action_required` / 1 | `Runner Plan action is required for this Task basis change` |
| `rebind` has no Task entry | `runner_plan_entry_required` / 1 | `Runner Plan entry is required for rebind` |
| unsafe, malformed, over-bound, duplicate-basis, or ambiguous source | existing `plan_source_invalid|plan_invalid|plan_too_large|plan_ambiguous` / 2 | existing sanitized Plan message |
| expected source changes before a config-only confirmation or publication | `runner_plan_changed` / 2 | `Runner Plan changed before update; no Plan change was made` |
| another config-only source-confirmation or publication failure | `runner_plan_update_failed` / 2 | `Runner Plan update did not complete` |

After a Task commit, any later Plan source-revalidation, drift, or publication
failure maps instead to the successful unconfirmed partial result above.
Existing Task, Contract, database, and storage errors keep their current
mappings. No response, warning, event, log,
database, Evidence, Viewer, or history projection contains Runner Draft/Plan
bytes, steps, argv, publisher paths, rejected input, or publisher exception
detail.

<a id="disable-evidence-and-activation-boundary"></a>

### Disable, Evidence, And Runtime Boundary

`disable` affects only admission of future attempts; it neither cancels an
in-flight process nor deletes entries, canonical files, Runner graph rows,
observations, References, Bundles, completion cycles, or history. `detach`
removes every entry for the addressed Task from the current Plan and no other
entry. A Task basis change makes older Runner
observations historical; it never converts them into a current Receipt or lets
them satisfy a new current gate.

Authoring never calls `review target set`, captures a review target, launches a
process, creates a Receipt or Runner graph, or changes the existing
target-plan/process/lifecycle/native/completion/Evidence/Viewer paths.
Authoring adds no Skill trigger or normal Task-loop call.
[Test coverage and contract synchronization](runner-plan-authoring-design.md#test-coverage-and-contract-synchronization)
follow the current authoring responsibilities.

## Conditional Runner Input

In the [redesign candidate](automatic-completion-redesign-plan.md#runner-redesign),
Task registration and editing accept a single procedure per Task. Keep the
[inline and shared envelopes](task-operation-specification.md#approved-verification-procedure)
and shared document version 1. Both forms require a draft with exactly
`version` (integer 3) and `steps`. Each ordered step has the StepV2 members
except `timeout_seconds` and `cpu_seconds`. Reject either time field.
Keep the nullable Windows limits pair, fixed output limit, unique step IDs,
entrypoint and directory grammar, full coverage and fixed no-shell,
no-PATH execution. Preserve strict framing, duplicate rejection and the
[privacy scan](#closed-draft-and-actions) on all recognized literal leaves
before grammar checks.

Use two inclusive UTF-8 byte limits. Reject overflow before mutation.

- **Input document, 262,144 bytes.** Apply the existing registration
  limit to each complete input, including whitespace, escapes and wrappers.
  One registration batch shares this limit across all Tasks. Apply the
  same bound separately to procedure edit stdin and to each referenced
  shared document at HEAD, including its version and 1–64 criteria.
  Preserve the path, digest, scope and membership checks.
- **Resolved draft, 65,536 bytes per Task.** Count only the canonical
  `{version, steps}` UTF-8 JSON, compact without ASCII escaping of Unicode.
  Include delimiters, required escaping and every argument occurrence,
  including empty strings. Preserve order and duplicates. Admit 1–16
  steps and at most 4,096 UTF-8 bytes per literal argument. The draft
  byte bound replaces the separate limit on the argument count.

Keep the original physical Plan limit for legacy reads. Never wrap a
new draft in a second size-limited project Plan.
[Process admission](runner-execution-specification.md#run-limits-and-results)
checks the final OS representation. There is no project-wide procedure byte
or Task count limit.

| Former operation | Candidate responsibility |
|---|---|
| Explicit replace | Approve and select one exact Task procedure in one DB edit with explicit authority for both effects. |
| Explicit rebind | Require explicit approval for the new basis and exact retained steps. Reuse the stored definition once, subject to its approved scope. |
| Explicit detach | Clear the addressed selection or its invalidation, preserving the procedure and history. Repeating an absent detach has no effect. |
| Project disable | Use the [Setup choice](setup-state-specification.md#conditional-runner-choice). No Task edit changes project permission. |
| First automatic append | Bind only on [authenticated capture](runner-execution-specification.md#selecting-a-new-verification). |
| Publish, reserialize, confirm or repair a Plan file | Remove from the new Task path. Reconcile any outstanding legacy publication before migration. |

These are dispositions of operations. Unsupported legacy syntax must
explain its replacement without executing a broader action. Neither the
first edit nor a retained definition implicitly enables the Runner.

In the isolated candidate, use the existing structured registration input
or `task edit --verification-procedure-from-stdin` to approve a procedure
without selecting it. `--runner-plan-action replace` reads that same
envelope and authorizes both approval and selection. Combining the two
flags reads stdin once. A bare legacy draft cannot grant either permission.

Validate every occurrence of `--runner-plan-action` before reading stdin or
inspecting Task status. Repeated identical actions name a single choice.
Different supported actions are incompatible in either order. Reject a
retired `disable` with guidance to use `setup --runner off`, even alongside
another action. No later action can override invalid input.

`--runner-plan-action rebind` takes one closed JSON object on stdin.
Use integer `version` 1, the exact `retained` binding digest from the
selected Task, integer `contract_revision` and `criterion_digest` for the
intended resulting basis. An unchanged basis can use the complete
`data.runner_procedure.rebind` object from the candidate Task detail.
For an authorized basis edit, identify its intended revision and criterion
instead. Compare all fields and the saved scope before granting either
effect. Missing, pending, changed or ambiguous material cannot qualify.
`detach` takes no procedure input. Keep the existing action and
`updated` or `unchanged` disposition in the edit response.

The Task detail's `runner_procedure` is null for confirmed absence. Otherwise
return `revision`, `approval`, `selection` and, for a retained non-pending
definition with a verification criterion, the reference above. The reference
identifies material, grants no authority and contains no steps or arguments.
These candidate inputs and projections remain outside the active CLI until
[activation](automatic-completion-redesign-plan.md#runner-redesign).
