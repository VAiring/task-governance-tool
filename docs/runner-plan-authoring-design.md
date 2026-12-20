# Runner Plan Authoring And Control Design

This document owns the current Runner Plan authoring/control implementation
structure delegated by the [implementation design](design.md#current-runner-plan-authoring-and-control-design),
for the behavior in the
[Runner Plan authoring specification](runner-plan-authoring-specification.md).
The shared [Plan values and target admission](runner-execution-design.md#target-plan-implementation),
[Task Contract revisions](task-operation-design.md#immutable-task-contract-revisions), and
[post-commit coordinator](setup-state-design.md#post-commit-coordinator) remain at their
existing owners.

## Current Runner Plan Authoring And Control Design

This is the current implementation design for bounded Runner Plan authoring.
Plan authoring adds no CLI leaf and exposes the one explicit action option on
`task edit`; reading this section alone authorizes no config write, Task edit,
process launch, target mutation, or external operation. The separate explicit
Setup selector can toggle global trust/create an empty Plan through the same
codec/publisher; the existing `review target set` parent service remains the sole
Runner dispatch. Authoring adds no schema or alternate Runner, Evidence, Viewer
or completion graph; current Task ownership admission also applies.

### Separate Authoring Control Boundary

The activated design keeps Plan authoring outside the closed Runner execution
graph. It adds these exact ownership boundaries:

| Owner | Responsibility | Forbidden responsibility |
|---|---|---|
| `verification_runner_plan.py` | Existing physical capture/resolution plus shared pure PlanV1/PlanV2 value decode, validation, and canonical encoding used by both readers and authoring. | No Plan publication, Task/SQLite write, CLI decision, process launch, or Runner graph write. |
| `verification_runner_plan_authoring.py` | Strict versioned RunnerPlanDraft decode and pure `replace|rebind|detach|disable` transforms over one validated Plan value. | No filesystem, SQLite, Git, target, CLI, process, Evidence, Viewer, or logging I/O. |
| `verification_runner_plan_publisher.py` | Capture/revalidate the one canonical physical authoring source for every action and, when supplied, publish one already-canonical bounded candidate through the complete-file replacement boundary. | No Task or Contract decision, database access, action selection, process launch, target materialization, or Runner graph write. |
| `verification_runner_plan_edit.py` | Parent control orchestration, option compatibility, current/future basis selection, DB-first sequencing, publisher invocation, and typed success/partial-success result. | No parser/text formatting, Runner dispatch, process/lifecycle/native call, schema change, Evidence/Viewer write, automatic action, or command inference. |
| `cli.py` | Parse the one action option, read bounded stdin for `replace`, call the parent control service, format the closed result/warning, and schedule ordinary maintenance for a committed Task mutation. | No Plan semantics, basis derivation, physical publication, Runner launch, or second approval protocol. |

The new control-edge set is exactly:

```text
cli -> verification_runner_plan_edit
verification_runner_plan_edit -> tasks/contracts/reviews
verification_runner_plan_edit -> task_ownership/session_identity
verification_runner_plan_edit -> verification_runner_plan_authoring
verification_runner_plan_edit -> verification_runner_plan_publisher
verification_runner_plan_publisher -> verification_runner_plan
verification_runner_plan_publisher -> state_paths
verification_runner_plan_authoring -> verification_runner_plan
verification_runner_plan_authoring -> verification_runner (supported Plan version values only)
verification_runner_plan_authoring -> task_values (common privacy guard only)
setup_features -> verification_runner_plan (validated values and codec only)
setup_features -> verification_runner_plan_publisher
```

The explicit control edges stay separate from Runner dispatch. The delegated
standard-entry service uses `delegated_runner_plan.py` for the additional
read-only candidate and bounded publication. That module reuses the pure
authoring transform and physical publisher. It supplies no process, evidence,
or completion logic and preserves the existing Plan decoder and reader.

The Task preflight snapshot carries the typed ownership basis alongside Task
and Contract. It reuses an existing read transaction or opens/closes its own,
never abandoning the caller's transaction. Config-only publication rechecks
that exact generation and caller in a short writer before closing for the
publisher. Task-only basis changes and combined edits pass the observed basis
to `edit_task`, whose ordinary writer guard detects handover, including
same-session reacquisition. Already-admitted publication retains the existing
filesystem source check, not a new database/filesystem transaction.

`verification_runner_plan.py` may expose immutable Plan/Entry value objects and
pure canonical decode/encode helpers instead of duplicating its existing
closed validators. Its current `VerificationRunnerPlanSource`, source capture,
error sanitization, normalized digest, exact-basis selection, and fallback/
block behavior remain byte- and semantics-compatible for v1. The authoring transform
accepts only a validated value and the future basis supplied by its parent. It
preserves Plan ID, global trust except for `disable`, all unrelated entries,
and their order, with the cardinality and insertion rules fixed by the
specification. It creates the fixed initial Plan only for `replace` against an
absent source. No action reads the ambient target, verifies entrypoint
existence, predicts command success, or evaluates test coverage.

The immutable `RunnerPlanDraft` retains its explicit version. Initial replace
uses it; present-Plan replace uses the maximum of source and draft versions.
Other actions retain the source version. The explicit v1-to-v2 upgrade is the
only exception to preserving unrelated physical Step representation; their
normalized values and entry digests remain unchanged. Encoding is selected by
the owning Plan version, while canonical normalized values retain the existing
flat limit pair and digest domains defined by the execution design.

The draft decoder, and not the shared Plan reader decoder, applies the
existing pure `task_values.reject_private_or_raw_content` guard to every recognized
caller-supplied StepV1/StepV2 string leaf with the fixed field label
`Runner Plan draft`. It performs that complete leaf pass before enum, grammar,
UTF-8, draft version/Step-version consistency, candidate, or transform validation, returns the existing
`privacy_rejected` error without the rejected value, and emits no candidate on
failure. It does not call `validate_text`, add a second privacy pattern set, or
change admission of an existing physical Plan source. Closed known Step shape
and member-type recognition precede privacy; version selection does not.

`runner_plan_update.status=unchanged` means the pure action produces the same
normalized Plan semantics. A semantic no-op returns no publication candidate
and does not normalize valid noncanonical bytes as a side effect, but it still
requires post-transaction confirmation of the expected source before the
parent may return `unchanged`. Changed semantics produce canonical candidate
bytes, and their successful publication is `updated`. The pure action result
therefore determines the intended status without a later semantic guess; the
publisher determines whether that disposition was safely confirmed.

### Publisher Boundary

The publisher receives the already resolved governed repository root and
physical package root, one expected `RunnerPlanAuthoringSource`, and either
complete canonical candidate bytes or an explicit confirmation-only marker.
The closed source record contains state
`absent_directory|absent_file|present`, the observed package/config/file
physical identities applicable to that state, and raw bytes/digest only for a
present file. It is a new authoring-only value; the current execution
`VerificationRunnerPlanSource` stays unchanged. Capture and revalidation reuse
the current no-follow physical path, regular-single-link, size, case-alias,
current-index absence, and effective-ignore rules for
`config/verification-runner.json`. It never accepts a caller path and never
changes an index entry, selected review-target material, database, setup
artifact, release artifact, or any target-project path other than the one
canonical ignored config directory/file authorized by the invocation.

Every action invokes this boundary after the SQLite writer is closed. The
publisher first revalidates the expected source record. With the confirmation-
only marker it then returns success without creating a directory, temporary
file, or canonical file. With candidate bytes it proceeds to publication. A
source mismatch is never treated as an unchanged semantic result.

Only `replace` against `absent_directory` may create the exact physical
`config` directory, exclusively and without a reparse traversal, after the
repository/index/ignore checks pass. No other action creates it. If later
publication fails, that identity-owned empty ignored directory may remain; it
contains no Plan source and is not recursively removed. A present foreign,
linked, replaced, or nonempty unexpected directory fails closed.

For a detected mismatch, unsafe path, concurrent source change, invalid
candidate, temporary-file failure, or replacement failure, the publisher
returns one sanitized closed failure and does not claim a confirmed disposition
or a new canonical Plan.
Temporary material is created exclusively in the resolved or just-created
physical config directory, has one bounded purpose, is never a Plan source,
and is removed on ordinary failure. Successful publication replaces the
canonical name only with complete bytes; a reader sees a complete old or new
file, not a partially written JSON document.

The standard entry, explicit Plan operations, and Setup Runner trust writes
hold the existing canonical project state lock through their final checks and
whole-file replacement. Task verification-authority edits use the same lock
through their SQLite commit. A cooperating concurrent operation receives a
bounded busy result. Direct edits outside Taskgov are observed through the
physical source checks and later exact-basis comparison.

### Parent Coordination Sequence

`verification_runner_plan_edit.py` owns one bounded operation:

1. resolve the existing project/package boundary and read the selected stored
   Task, its Contract/criterion basis, and the physical Plan source;
2. validate the action, Task-field compatibility, current matching-entry
   rule, and the bounded stdin draft, without writing;
3. for Plan-only work, obtain the exact current basis through a read
   transaction and bypass `edit_task`, so no Task event or business write is
   created;
4. for a real basis-changing edit, use the existing Task/Contract write
   transaction, derive its exact future Task/Contract/expectation/criterion
   basis, compute the pure action result, and build and validate full candidate
   Plan bytes in memory only when semantics change, then commit and close
   SQLite;
5. for every action, invoke the publisher only after the writer is closed,
   using the originally captured expected source and either the candidate or
   the confirmation-only marker; and
6. return the typed Plan result together with the existing Task result and one
   mutation classification for CLI maintenance.

Preflight obtains the validated internal Task and ownership together through
`read_mutation_basis` in the same read snapshot. Only Plan-only actions build
the public Task from that value; ordinary and combined edits leave that unused
projection absent. Locked writer rereads and generation checks remain fresh,
and no preflight value is reused across a different snapshot as validation proof.
The CLI resolver and both Plan writer branches explicitly select operation-local
admission. `_edit_plan_only` repeats it in `begin_initialized_write` before the
selected Task and ownership check; `_edit_combined` uses `_commit_task_edit`
to call the existing Task/Contract writer. Global defaults remain
unchanged for lifecycle and unconverted consumers. The selected readers still
validate complete Task, Contract and criterion relationships before candidate use.
Plan preflight and both fresh writers additionally call the Contract
repository's content validator in that same snapshot, because pointer and
authority-snapshot checks do not cover all immutable Contract metadata. The
combined check runs before candidate computation even for verification-only
edits that do not otherwise project Contract content.

The locked Task reread must still match the preflight basis. Candidate creation
inside the Task transaction performs only pure computation; no temporary or
canonical filesystem write occurs while SQLite owns a writer. If Task
validation, Contract revision, basis derivation, candidate bounds, or DB commit
fails, the transaction rolls back and publication is never called.

After a committed basis change, a publisher source-confirmation or publication
failure returns the committed Task result plus
`runner_plan_update.status=unconfirmed`; it does not reopen SQLite or compensate
the Task. Whether the expected source stayed unchanged or another authorized
writer caused the mismatch, the service makes no eligibility claim; the Task
basis commit itself can change an unchanged entry's prior exact-match status.
The caller must not rely on Runner execution until a later explicit Plan-only
action succeeds. A Plan-only publisher failure has no Task result to preserve
and uses the ordinary failed Task-edit envelope. No hidden retry, journal,
pending row, second connection, worker, daemon, or automatic follow-up exists.

The CLI maps a committed Task plus Plan failure to `ok=true`, the fixed
`task_applied_runner_plan_unconfirmed` warning, and the closed unconfirmed
projection. This keeps the existing coordinator eligible for exactly one
ordinary post-commit maintenance opportunity for the actual Task mutation.
The one authoring warning precedes any existing maintenance warnings and is not
a claim that the requested Plan action succeeded or that current eligibility
is known. A config-only success or failure performs no Task maintenance; an
invocation without a Plan action remains byte-shape compatible with the
existing CLI.

Completion/done/reopen modes are rejected before this control service because
the compatibility completion path has its own Runner selector and cannot be
combined with authoring. A combined edit must produce an actual basis change;
other metadata may accompany that change but cannot make a Plan action valid
by itself. A Plan-only branch is the only supported way to make a config change
without a basis edit. `replace` implies one bounded stdin read; other actions
do not read stdin.

<a id="activation-and-test-allocation"></a>

### Test Coverage And Contract Synchronization

The tests follow the authoring responsibilities above:

- Shared Plan values, draft decode, and transforms have focused action,
  round-trip, and privacy coverage, including privacy precedence over a
  recognized leaf's grammar or size failure and no candidate emission.
- The physical publisher has focused path, no-op confirmation, drift,
  replacement, failure-cleanup, and privacy coverage.
- The parent coordination service has focused database ordering,
  partial-success, and no-launch coverage.
- Public CLI integration has end-to-end, help/output, and compatibility
  coverage for the existing `task edit` leaf.

The public CLI, active formal owners, CLI contract reference, README opt-in
examples, and package manifest describe the same authoring boundary. Changed
packaged files retain release-manifest synchronization. Focused tests and
applicable manifest, lane, and document checks verify the changed
responsibilities; the full deterministic offline suite provides integrated
acceptance. The active Task Contract and existing repository
[verification](../AGENTS.md#testing-and-verification-rules) and
[review](../AGENTS.md#review-standard) rules determine the checks and review
gates for a change.

Authoring reuses the current schema and supported Plan versions. Its control boundary adds no
setup/doctor/Viewer/Evidence route, Skill trigger, public leaf, Runner execution
command, automatic command discovery, re-enable action, hostile-code
qualification, or network action. Runner execution and its qualification
remain with the [Runner execution owner](runner-execution-design.md#trusted-local-runner-architecture).

## Conditional Procedure Authoring

Under [R2](automatic-completion-redesign-plan.md#runner-storage) reuse
the existing closed decoder, privacy checks and canonical step model.
Pass the [applicable byte limit](runner-plan-authoring-specification.md#conditional-runner-input)
through both acquisition and decoding. Bound stdin reads to the limit
plus one byte and enforce the document bound on Git blob output.
Resolve input before the writer. Validate each envelope independently.
For a shared definition, invoke the Task coordinator's transaction check
immediately before reading Git and verify the digest over the raw bytes.
Within one registration batch, acquire and validate the immutable definition
once per repository, exact path and digest. Check each Task's scope separately.
Reacquire on the next operation. Inline input requires no Git check.

For bare, inline and shared drafts, recognize the complete version 1, 2
and 3 step shapes before inspecting literals. Reject malformed structures
first. Apply the common privacy check before checking version and values.
Only version 3 steps qualify for execution. Give the same fixed replacement
guidance for a bare draft, a legacy draft in either envelope or a step with
a time field, without including supplied literals.
Keep the shared path, digest and full ordered tuple of criterion digests
with the resolved steps.
Check membership using the exact verification criterion digest whenever
binding the procedure to a Task basis. Validate the captured source,
authority, basis and requested changes again at
the [Task update boundary](task-operation-design.md#conditional-procedure-update).
Share the same canonical encoder and length accounting across registration,
editing, migration to the new format, reapproval, opening and restore.
Encode `version` then `steps`, with lexicographically ordered keys in each
step and Windows limits object. Require byte equality on restore after
revalidating the stored draft and scope without reading Git.
Keep the legacy decoder's original bounds. Return validated steps directly to
the process request builder. Keep OS-specific limits in the adapters.

After [R4](automatic-completion-redesign-plan.md#runner-transition), retain
the physical Plan decoder only for migration and historical interpretation.
Remove the Task publisher, whole-file ordering and duplicate checks from
normal execution. No post-commit file disposition, pending repair journal,
completion-time purge or fallback to the former publisher remains. Work
associated with project configuration stays under explicit Setup.
