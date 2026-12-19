# Task Operation Implementation Design

This document owns Task state/selection, stored Task and Contract relationships,
Contract revisions, Checkpoints, local Handoff, Effort Advisory, and
instruction-layer structure delegated by the
[implementation design](design.md#task-state-and-selection), for the behavior in
the [Task operation specification](task-operation-specification.md).
The shared [runtime ownership](design.md#runtime-module-boundaries),
[CLI/serialization](design.md#public-cli-and-serialization),
[connection/transaction](design.md#journal-and-connection-rules),
[completion/review](review-completion-design.md),
[completion history](review-completion-design.md#completion-cycle-history), and
[privacy/failure](design.md#privacy-safety-and-failure-boundaries) contracts
remain with their existing owner. Evidence and Runner detail retain their
separate owners routed by the [authority index](authority.md).

## Task State And Selection

<a id="task-state-and-selection"></a>

### Task Model And Events

Tasks have stable random `tg_task_...` IDs, project ownership, bounded title
and description, kind (`sequential` or `optional`), lane/order, priority
(`low`, `normal`, `high`, `urgent`), status, blocker/pause reasons, review tier,
verification text, tags, timestamps, completion evidence, current review
target, current Contract pointer, Effort activity, and completion-history
coverage. IDs never encode a path.

`verification_declaration.py` owns only the three-state classifier, bounded
explicit reason validation and grouped common/item replacement. Tasks store
verification text and `verification_not_required_reason`; public Task converters
derive `verification_requirement`. No prose parser is used. An explicit edit of
one declaration member clears the other. A reason-only semantic edit participates
in existing target invalidation even when the authority snapshot is reused.
The selected Task/Packet carries the reason; Viewer keeps its existing allow-list.

`verification_procedure.py` admits the closed inline or committed shared
procedure using the existing Plan Draft and privacy validator. Shared files
are resolved to bounded Git blob bytes in the preflight, checked against the
declared content digest and verification criterion. Schema 39's
`verification_procedure_repository.py` records the canonical draft and optional
shared source reference inside the same Task writer, after capturing its
authority and criterion. A basis-changing edit deactivates or replaces the
record in that same savepoint. The stored steps are outside general Task,
Packet, Viewer and evidence projections.

Statuses are:

```text
ready
in_progress
paused
blocked
review_pending
done
cancelled
```

Blocked requires a reason. Paused requires a pause reason exactly while paused
and may be entered only from in-progress or review-pending; its normal exit is
in-progress and clears the current reason. Initial paused and initial done are
forbidden. `completed_at` is set only on done and cleared on reopen.

Task events are append-only concise audit summaries with stable random IDs.
The internal completion-cycle link added in schema v15 is never in
`PUBLIC_EVENT_FIELDS`; all event-return paths construct the six-field
allow-list explicitly. Latest-event ordering is
`created_at DESC, rowid DESC`. Tool events remain bounded operational records,
not raw logs.

Schema 28 adds `note_body` to the same Task event. `create_task_event` stores the
validated accepted body separately from `note_event_summary`; it does not widen
the summary limit. Every edit, with or without a note, creates its event,
rereads its Task and records transition bookkeeping inside one Task-write
savepoint. Registration, batch registration, completion and reopen use the
same private savepoint boundary in `tasks.py`; Contract edits include their
inner Contract writer and subsequent transition bookkeeping in that boundary.
Failure rolls back that complete slice even if the outer caller later commits.

Savepoint cleanup checks actual `in_transaction` before rollback/release.
SQLite may already have aborted the entire transaction; then cleanup issues no
SQL and the original failure survives. If rollback of a still-active slice
itself fails, the unusable transaction is rolled back (or the connection is
closed if rollback fails), preserving the operation failure. This fallback
does not roll back a healthy outer transaction. Successful repository calls
release only their own savepoint and never commit the caller's transaction.
Nested Contract cleanup follows the same rule. Effort's optional bookkeeping
may absorb its existing local advisory failures only while the Task's owning
transaction still exists; whole-transaction abort propagates.

Single/batch add and edit test canonical lane/order collisions before changing
the row, under the already-held writer lock. Thus known input conflicts do not
depend on SQLite exception text or an arbitrary constraint failure. Unknown
`IntegrityError` becomes a sanitized `internal_error` with the original Python
cause retained internally, including Contract insertions. Explicit row-count
and current-basis conflict checks keep their existing domain error codes.

`validated_event_note` checks stored text without trimming or reconstructing it,
using the existing note limit/privacy validator and closed event types. The
event fetch boundary sanitizes SQLite/text decode errors. Detail queries include
body-bearing events even if an invalid project/type binding would otherwise
hide them. Normal/audit detail use the full-body converter with expected
Task/project IDs; null describes unretained legacy bodies. Other consumers keep
the six-field `PUBLIC_EVENT_FIELDS` converter. Global storage, Viewer and
backup/recovery validate all retained bodies and their parent relationships.
Ordinary Task reads validate consumed bodies; unrelated note history is
outside operation-local admission.

The shared event converter validates each stored summary before any projection,
including summary-only callers. It maps invalid type, capacity or privacy to
the sanitized unreadable-state error and leaves stored bytes unchanged. The
converter's explicit `deduplicate_note_summary` option is used only by
normal detail and CLI JSON body-bearing write acknowledgements. It validates the original
summary before `note_display_summary` compares it against the existing bounded
generator and retained body. A unique exact note-summary interpretation keeps
the recorded suffix; ambiguity keeps the original. Complete transition suffixes
below capacity may be removed without changing their reason prefix; capacity
boundary cases remain intact. Services retain the original event, so human text,
Audit and other consumers retain stored summaries.
This is a pure display projection, with no schema, storage or extra read change.

### Shared Stored Task Row/Batch Validator

`session_identity.py` captures only the invocation's validated thread UUID.
`task_ownership.py` owns ownership repositories, the state matrix, generation
comparison, slot acquisition, immutable execution/transition history and exact
completion-cycle links. Neither creates a connection or commits. The caller's
existing writer/savepoint includes ownership and the business mutation; a partial
unique index plus combined acquisition triggers serialize in-progress and
review-pending session slots. Legacy overlaps survive migration until explicit
release/recovery, and every new acquisition checks both states. `read_mutation_basis` captures Task
content and owner generation in one short snapshot before external preflight,
and the writer checks that exact generation. It never accepts a displayed self
flag as authority. Completion includes this basis in its existing semantic token.
Returning started work to ready/cancelled clears the current execution link in
that same writer and records the actor/generation; immutable execution history
remains. An intervening blocked state cannot resurrect the ended execution.

The public converters remain pure. Selected ownership/Task/execution relationships
are validated by bounded ID batches; `project_tasks` attaches caller-specific
display on the same read/writer transaction. Global admission additionally
validates the complete immutable ownership history and cycle relations. The
selected-Task connection stays selected-only; global consumers retain all prior
Runner/Task/Evidence validation. Shared Viewer/Evidence omit per-caller projection.
Ordinary Task adapters use the
[operation-local storage boundary](database-design.md#conditional-review-continuation-storage);
they retain selected current ownership and locked generation checks, rather
than replaying all immutable transition history. Slot acquisition still checks
the combined session/project holdings and SQL guards remain unchanged.
The [schema-32 lookup index](database-design.md#combined-slot-index-migration)
supports that same predicate in `_free_slot` and the retained INSERT/UPDATE
guards. Active registration, start/resume, pending-to-active, reopen and later
reacquisition share it; release does not add a lookup. It is non-unique so the
existing legacy-overlap and writer-rollback behavior remains controlling.
Packet content binding excludes ownership display, while all writes still compare
its independently captured generation.

`list_current_tasks(for_context=True)` applies caller ownership eligibility in SQL
before its limit. Explicit current/list/show remain inspection of any owner; next
keeps its existing ready predicate. The CLI passes one typed caller through all
components without another normal-loop call. Missing identity remains null and
produces the fixed context warning; it is never inferred from another Task.

Runner pre-T1/restart admission uses the observed ownership basis; its internal
post-T1 terminal/cleanup continuation deliberately does not acquire or recheck an
owner. Plan-only publication has its existing short writer authorization point
before filesystem publication; already-admitted publication may finish after a
concurrent takeover. It holds no SQLite writer during filesystem work and gives
the previous owner no additional publication or Task mutation. Combined Plan edits
retain their existing database-first/publication outcome contract.

`stored_task_validation.py` owns one source-schema-aware validator for complete stored Task
rows. Raw fetches, scalar/relationship composition, current authority checks,
and the single-Task snapshot helper stay together in that repository-facing
module. Task operations, shared row converters, and Viewer proof consumption stay
in `tasks.py`; `task_show_projection.py` assembles the Task detail result from
the caller's snapshot and existing validation/readers. Its latest-history
summary is only a text fallback, not an additional public JSON field.
The bounded current/next result retains its already validated raw rows privately
for a direct selected-detail consumer. `cli.read_task_detail` matches the exact
Task ID and original active connection before passing one row to
`task_show_projection.show_task`. A private random-name savepoint on the
query-only read connection accompanies
that handoff: checking it before the routing decision and releasing it at
projection rejects a row whose original transaction ended, even when the same
connection later enters a new transaction. The savepoint contains no write and
is not an external token, persisted proof or cache. The projection also rejects
a mismatched connection, Task, or project. A standalone detail reads and
validates its own row. Marker-2
compares only stored Task fields; current/next count and latest-event display
columns are excluded from the internal Task projection. It
discards the pre-physical row, rereads and validates on the new connection, and
only then reuses that fresh row for projection. The Contract repository skips
its redundant latest-revision aggregate only when the relationship was already
validated in the active transaction; Contract content validation and all other
detail readers remain unchanged. No retained row is persisted or exposed in
public output.
For the narrow missing-review hint, it passes its already-read review and
verification evidence to `tasks.py::suggested_next_action`. That pure formatter
uses `reviews.py::first_review_gate_error` and existing required/qualifying
counts only when required verification is satisfied on `review_pending`.
It does not rescan receipts, query storage/Git, or own a second gate evaluator.
Its missing-review text retains the count and unperformed-review instruction,
then refers to the caller's already selected completion route and retained
continuation. The formatter neither detects that route nor reads finalization
state; it adds no route parameter or persisted field. Registration ownership
stays with the existing integrated, manual/shared-file or direct continuation,
including their recovery rules, rather than a separate parent-registration hint.
Callers without that evidence, including compact next, retain the fixed mapping;
compact current keeps its existing formatter. Completion revalidation is unchanged.
That module also owns the fixed normal/audit presentation boundary. The audit
form preserves the previous bounded detail; normal presentation removes
redundant parent values and historical detail only after the same validation.
Numerical usage is a separate acquisition boundary in `cli.read_task_detail`:
only public audit detail calls `read_task_usage` and adds its result. Both the
ordinary and live marker-2 read branches apply this condition before numerical
access. Normal show, context and post-registration context never load the usage
reader or open its store for display. Internal finalization's existing
`public_display=False` path remains unchanged, as do constant pending write
acknowledgements and all selected Task/evidence validation.
Show-only collectors reuse the validated Review and Verification streams for
operational Findings and exact-current Receipts, not their recent-ten windows.
The normal event query retains the newest event and all four note-capable
operation types defined by the Task read contract, with the existing timestamp/
rowid ordering. It does not infer supersession from age, checkpoints, or prose.
The CLI's pure `write_task_projection` filters unchanged `description`,
`verification`, `kind`, `lane`, `lane_order`, `priority`, `tags`, and `created_at`
from validated edit, completion, and target-set results only. Membership in
`changed_fields` always retains the saved value, including empty strings or null.
It does not change repository result objects, text formatting, registration
context, or Packet inputs, and performs no additional read.
No storage writer, schema, global admission, gate evaluator, or Viewer reader
changes its contract because of this presentation choice.
Connection creation and proof issuance remain in `storage.py`.
Its capability object is constructed once per top-level read from the
already-observed source schema and describes the verification limit (500
through v17, 1,000 at v18) and the
presence of review-target base, Contract pointer, and completion-history
coverage fields. The validator receives rows and expected project identity; it
does not query schema metadata, mutate a row, or issue a database write.

Exact text/nullable-text and SQLite integer storage classes are checked before
any value helper can trim or coerce. The validator then applies field privacy
and capacity, stable identity, enum, canonical lane/order/timestamp, and Task
cross-field rules. It raises only `StorageError("project_state_unreadable",
"project state could not be read safely")`. Current Task converters remain
pure allow-list builders and are invoked only after their complete input batch
passes.
The public `task add` and explicit `task edit --verification` ingress is
independently capped at 1,000; every stored/read/internal path uses the source-
schema limit and never revalidates untouched bytes as new caller input.
The shared Task fetch helpers map non-busy SQLite query or UTF-8 decode failure
to that fixed error before a row reaches the validator, while preserving the
existing `database_busy` result for actual busy/locked state.

`list_tasks`, `list_current_tasks`, and `select_next_tasks` select complete
rows with their existing SQL bounds and validate that selected batch before
tag filtering, conversion, or compact omission; they never add a whole-project
validation query. Single-Task reads and lifecycle/write bases route through
the same validator. Whole-project consumers—doctor and Viewer—and setup or
recovery validation load every Task row without a project filter and pass that
complete ownership-checked batch. Managed recovery
sets its explicit verification-local flag so only that field's privacy or
source-capacity failure remains candidate-local; every other Task fault is
structural and set-fatal.

Viewer supplies the source version returned by snapshot validation. For exact
schema v18-v28, that validation completes the full Evidence Ledger and Task batch
checks before issuing one private, one-shot batch proof bound to the same
query-only connection and transaction, project, source version, exact sorted
Task IDs/count, issuance data version, and a fixed nested savepoint held only
in a module-private exact-object issuance registry. The private Viewer ordering
path revokes and consumes that proof once; mismatch, reconstruction, reuse, or
a changed
transaction fails closed. Other callers and source schemas v5-v17 retain the
ordinary complete Task validator. Review evidence consumes the already-
validated Task where available and derives column capability from that
version, removing the per-Task `PRAGMA` path. Routine Viewer failure occurs
before rendering/replacement and preserves the last-good file; its caller
applies the existing fixed maintenance warning.

### Stored Contract Pointer Relationship Boundary

For source schema v8 and later, `validate_stored_task_rows` receives the active
SQLite connection in addition to the already loaded complete Task batch. Only
after all stored-Task scalar checks pass, `stored_task_validation.py` extracts the exact selected
Task IDs and performs one `task_contract_revisions` query whose predicate is a
single JSON-encoded ID set consumed by `json_each`. The query intentionally
does not filter `project_id`, so a foreign owner using a selected Task ID is
observable as corruption. An empty batch and source schemas v1-v7 issue no
relationship query.

The relation predicate derives both the exact TEXT key and its UTF-8 BLOB form
from each selected Task ID. The BLOB form exists only to surface a
wrong-storage-class alias to the raw validator; it neither admits an unrelated
Task ID nor changes the selected-batch boundary into a general table audit.

The relationship reader returns raw `project_id`, `task_id`, and `revision`
values for only those selected IDs. Python validates exact TEXT identity and
positive SQLite INTEGER revision before calculating the latest revision; it
does not use `MAX(revision)` or `int(...)` before storage-class validation.
Revision zero requires no returned row. A positive pointer requires a matching
row, same-project/same-Task ownership for every returned row, and equality to
the raw latest revision. Duplicate, dangling, foreign, nonlatest,
revision-zero-with-row, decode, storage-class, and ownership faults all raise
the existing fixed stored-state `StorageError`.

The composed validator is called once by add post-read, list/current/next,
show, Viewer, `read_task`, `read_internal_task`, locked write-basis reads,
setup/doctor preflight, migration/reentry, and recovery. Review Packet,
checkpoint, handoff, Effort, and evidence/completion lifecycle paths inherit it
through their existing Task reader. No consumer owns a second relationship
rule or per-Task query. `contracts.py::read_current_contract` retains Contract
content validation after this boundary; unrelated Contract history is not a
general audit target. Recovery's verification-local result is evaluated only
after relationship validation, so every relationship fault remains structural
and set-fatal.

Checkpoint and Handoff record compose selected Task validation, its already
validated ownership basis and current Contract row within the existing writer.
Only this write-free interval lends those facts: the private typed borrow is
bound to the connection, exact project/Task set, write count, schema cookie and a nested
savepoint. Scope exit revokes it; a transaction replacement, DDL, other Task or write
rejects reuse. Contract content validation remains, while the checked pointer
needs no new latest-revision query. Ownership policy still checks the actual
caller in the fresh writer; public mutation helpers retain their fresh reread.
Handoff withdrawal directly captures and authorizes one fresh ownership basis
in its writer instead of rereading the same basis. List/current/next use the same
selected validation results for their immediate caller-relative ownership
projection, including bounded tag batches, without persisting caller flags.
Next retains its complete selected rows, readiness/count query and ordering;
only the duplicate ownership query before projection is removed.
No preflight snapshot or borrow grants writer authority or survives a mutation.

The shared single-Task fetch helper opens one short read transaction only when
its caller has not already established a transaction. The Task row and its
relationship rows therefore come from one SQLite snapshot even when another
writer commits a Contract revision between calls. Existing query-only and
locked write transactions are reused unchanged; the helper performs no write
and closes only the read transaction it owns.
The selected-detail reuse above requires the caller's retained transaction.
When a caller has no retained transaction, detail uses the ordinary fresh
validation path and does not treat a row from a closed read as current proof.
The original read savepoint disappears at transaction end; a later transaction
on the same connection cannot revive that handoff.

### Sequential Ordering

One repository rule determines whether an earlier same-project,
same-lane sequential row is incomplete. Only done and cancelled predecessors
are complete. `task next` and direct transitions to in-progress,
review-pending, or done use that rule. Task add and edits that change
kind/lane/order/status validate every already-active, review-pending, and done
row in both affected lanes inside the serialized write, preventing
registration or reordering ahead of active successors. There is no override.

`ordering.lane_ordering_cte` calculates the first incomplete order per
canonical lane and the population of each canonical lane/order once in the
current statement. The advanced-row guard restricts that relation to the
affected lanes; next selection and its count use one eligible-row set from
the project relation. Optional candidates bypass that set, so optional-only
selection does not scan sequential history. SQLite window grouping and
statement-local materialization replace
per-candidate predecessor/collision rescans, including all-done lanes. The
same SELECT still owns the complete matching count, sort and output limit.
This is a query-local relation, not a persistent verification cache or a
whole-project semantic audit. It reads only ordering columns for related
rows, and does not load their review or Contract histories. Complete returned
Task rows retain their existing validation. There is no schema/index change.

The eligible-row set uses SQLite rowid only within that statement, never as a
stored/public business identity. A nullable malformed Task ID must still reach
selected-row validation. Collision counts include only non-null Task IDs and
a null candidate ID cannot collide under the scalar SQL inequality; this also
preserves valid candidates beside null-ID neighbors. Neither membership nor
grouping may silently discard an otherwise selected malformed row.

Single-Task completion-basis/proposed-done checks retain their scalar
predecessor and collision predicates. Append-order MAX and direct collision
checks also remain single scans: unlike batch eligibility, they have no outer
candidate loop. Single/batch registration, Contract activation, state edits
and reopen reuse the affected-lane guard inside their existing transactions;
both old and new lanes, input-order visibility and whole-write rollback stay
unchanged. Canonical whitespace, strict earlier order and null-order SQL
semantics are shared with the scalar predicates. The query-cost tests use
current table/index DDL and actual issued SQL, while lifecycle tests retain
real triggers and row validation; no synthetic query fixture proves writes.

Lane input is trimmed and validated once. Sequential omission chooses the
deterministic default lane and next order; all integers fit SQLite signed
64-bit and next-order overflow fails before addition. The unique
project/lane/order index enforces final storage uniqueness.

Next-task order is priority (`urgent`, `high`, `normal`, `low`), lane,
lane-order with nulls last, creation time, then task ID. Default limit is 5.
Paused, blocked, active, review-pending, done, and cancelled rows are not next
candidates. A positive paused population adds one fixed count-only advisory
without changing candidate data or exit status.

`task list` uses the same priority, canonical-lane, nulls-last lane-order,
creation-time, and task-ID order. Its default limit is 20 and maximum is 100.

`task current` selects in-progress, review-pending, paused, and blocked rows,
optionally one valid status, with default limit 20 and maximum 100. It reuses
the latest event/checkpoint and deterministic fixed next-action mapping. It
does not calculate staleness or write a checkpoint. List/current/next remain
bounded and have no pagination cursor.

`cli.py` shares current/next batch-read and result-projection helpers between
the individual command handlers and `handle_task_context`. The aggregate uses
fixed arguments and selects from the existing validated bounded batch, then
uses the same batch for compact presentation under its original command label.
It does not select from a display prefix or reread omitted candidates. Selection
defaults and compact budgets stay unchanged, with the caller eligibility predicate
owned by the Task repository. It owns only the fixed aggregate
envelope, first-candidate routing, warning combination, and no-partial-result
failure projection, never a second selection predicate, Task validator, or
state writer. `cli_text.py` combines the selected show text with held-work
recall. Public state resolution retains one admitted read for the composition;
the existing live marker-2 show path still closes it before physical selection
and checks the observed Task on its final Task-local read. The aggregate does
not add global Runner validation or infer cross-phase snapshot atomicity.

After successful composition, `context_candidate_projection` compares visible
same-ID candidates with the complete selected Task using exact JSON equality,
including nested scalar types. It removes only matching Task fields and keeps
identity and all differing or candidate-only observations. A fixed `task_ref`
points to that selected Task within the enclosing response; registration passes
its embedded destination to the same context handler. The projection copies
component/row dictionaries without modifying the read models, selected detail,
compact budgets or human-text inputs. It performs no I/O or selection and is
also used by registration's prepared context. Numerical usage attribution reads
the existing complete selected Task through its separate registration-reference
contract; it does not consume or restore candidate fields.

### Done Immutability And Reopen

Every task/review mutation loads the owner and applies the shared done guard.
A done Task accepts only the exact reopen edit:

- resulting status `in_progress`;
- one non-empty sanitized reopen reason; and
- no other task, note, completion, review, or Contract input.

Canonical reopen takes the same Task fence as completion and marks the old
review generation for reconciliation before entering the native writer. This
includes a legacy done Task at generation zero. An unavailable marker leaves
the original Task and completion history in place. The reopen writer rechecks
the old generation, then checks review-generation overflow and sequential ordering,
clears current completion evidence and review target/base, advances review
generation, clears completion time and hold reasons, and appends
`task_reopened`. It preserves prior events, receipts, findings, Contract
revisions, and completion cycles. Schema-v16 reopen additionally validates and
links the latest saved cycle under [completion history](review-completion-design.md#completion-cycle-history). All other done writes return
`done_task_requires_reopen`.

A review-tier increase is a normal edit. A decrease needs one sanitized reason
and is permitted only while ready, in-progress, paused, or blocked, before any
review target ever existed: generation 0 and empty kind/value/base. It cannot
share completion input or a transition to review-pending/done. Generation
greater than zero permanently proves structured review started.

## Task Contracts, Checkpoints, Handoffs, And Effort

<a id="task-contracts-checkpoints-handoffs-and-effort"></a>

### Immutable Task Contract Revisions

`contract_content.py` validates supplied values or rows without database I/O,
using the shared value/error helpers. `contracts.py` retains revision-zero
projection, current/latest queries, activation, allocation, replay, and
transaction/event coordination; `storage.py` calls the same content validator
for rows it selects. Content validation does not own DB-backed Task/Contract
pointer integrity.
The stored-row validator also checks every raw field's storage type, nonempty
revision/project/Task identifiers, positive bounded integer revision, and
canonical UTC creation time before projection. These are the same row-envelope
requirements as full authority admission, applied to the supplied selected row
without database I/O; neither projection coercion nor an authority digest
substitutes for them.

Input diagnostics remain at their existing boundaries: `cli_parser.py` classifies
Task-edit syntax failures with fixed categories and registered option names;
`contract_content.py` identifies missing content fields; `contracts.py` owns
later authority/reason and Contract-only edit guidance after replay selection.
No diagnostic parses or emits caller values, infers authority, changes the
write ordering, or retries/rolls back a previous successful operation. The Skill
links mid-task additions directly to the complete Contract-revision example and
keeps known-success, failed and unknown-result recovery distinct.

Schema v8 gives Tasks a current revision pointer and adds append-only
`task_contract_revisions`. Revision 0 has no row and projects empty fields.
Each positive row stores normalized scope, acceptance, optional constraints,
stable authority reference, change reason, and timestamp. Repository reads
require the pointer to reference the latest same-project/same-task revision;
the shared Contract-pointer boundary enforces this before Contract projection or
Task-backed lifecycle use.
Scope and acceptance are each capped at 4,000 characters, constraints at
2,000, authority reference at 500, and change reason at 1,000.

Supplying any Contract option supplies the group and requires scope and
acceptance. Initial Contract recording is allowed:

- on Task add only for ready, in-progress, blocked, or review-pending; or
- for an existing revision-0 Task only in the exact ready/blocked to
  in-progress activation, with empty completion/review state and no companion
  mutation.

Initial change reason is empty. Later revisions are Contract-only edits while
ready, in-progress, paused, blocked, or review-pending and require a semantic
scope/acceptance/constraints change, bounded non-empty reason, and stable
authority reference. Done must reopen and cancelled rejects Contract input.
Authority can name a revisioned governing file/decision or exact
`user_instruction:<task-id>:<next-revision>`; raw prompt text and current Task
output are not authority.

Normalization converts CRLF/CR to LF and strips outer whitespace while
preserving internal text. Omitted later constraints retain the current value;
explicit empty removes them. Exact semantic replay returns the current
revision without write even if authority/reason labels differ. A real change
allocates the next revision under the writer, updates the pointer, resets all
completion evidence, clears/advances any started review target, moves
review-pending to in-progress, updates time, and appends a content-free
`contract_revised` event atomically. Old Contracts and review history remain.
Canonical edits that can change review authority use the same Task fence as
reopen. The native writer marks the old generation when its checked update
retires that generation. A semantic replay does not mark it. Plan source
capture and publication remain outside the Task fence.

Stored Contract projection has one narrow compatibility path for legacy
operation counters: only `constraints_text` uses the bounded stored-text reader
for positive canonical integer `dispatch_authorization` counters and is returned unchanged.
The exact [privacy-only guard](design.md#privacy-safety-and-failure-boundaries)
retains all other detectors. Normal Contract input never selects that reader.
When later constraints are omitted, the established carry-forward rule may copy
those already-validated bytes into the new immutable revision; this preserves
lineage and supplies neither caller-input acceptance nor authority.

Concurrent identical input records once and replays; different valid input
serializes into successive revisions. Current-or-next user-instruction
placeholders are rebound to the locked allocation. A lost-response retry with
the older placeholder may replay; an unrelated placeholder cannot authorize a
new semantic change.

### Typed Checkpoints

`checkpoints.py::_row_to_checkpoint` checks the raw stored Contract revision's
exact integer type and nonnegative SQLite range before building a public
checkpoint. It does not use `int(...)` on stored values. Standalone current,
show, and context use that same repository conversion before compact omission
or detail reuse; a malformed latest row fails closed without a write.

Context reuses the current selection's validated latest checkpoint, including
validated absence, only for the selected Task on the same retained connection
and active read transaction. Standalone current still validates checkpoints
before compact omission. Next fallback reads its selected checkpoint normally;
marker-2 detail rereads after physical selection releases the original read.
No checkpoint proof or cache survives that boundary or another operation.

`task checkpoint` requires bounded summary and next action and accepts at most
eight bounded unresolved risks. Limits are 1,024 UTF-8 bytes for summary and
next action, 512 per risk, 4,096 aggregate risks, and 6,144 for caller input.
One append-only row stores those fields, Task/project, current Contract
revision, and time. The same transaction adds fixed event
`checkpoint_recorded` / `Checkpoint recorded` without content and does not
change `tasks.updated_at`.

Exact replay of the latest same-Contract checkpoint is no-write. Done Tasks
reject it. Current/show expose only the latest checkpoint; Viewer excludes
checkpoint content. A checkpoint is optional and changes no Task status,
scope, selection, review, evidence, or completion gate.

Only stored checkpoint `summary` projection may use the bounded legacy
operation-counter reader for the former numeric `dispatch_authorization` JSON
field, under the shared [privacy-only guard](design.md#privacy-safety-and-failure-boundaries).
It returns the original canonical stored summary and writes nothing. New
summaries and all other checkpoint fields use the ordinary privacy path.

### Local Handoff Outbox

`cli_handoff.py` owns command handling for record/list/show/withdraw, including
the record transaction and its single fresh-transaction retry. Shared context,
state resolution, retained-reader cleanup, and post-commit coordination remain
in `cli.py`; `handoffs.py` retains the outbox domain operations below.
Only these four public leaves select operation-local admission. Record's
initial and retry connections and withdraw's immediate writer repeat structural
admission under the lock. Record keeps selected Task/Contract validation and
exact-replay checks; withdraw keeps selected ownership and delivery predicates.
List/show keep their existing query-only snapshot and full stored-row validator,
and batch-check only the returned source Task/project identities, without
traversing source Task histories. Record keeps its selected source and canonical
replay identity check; withdraw keeps its selected ownership check. Unconsumed
outbox rows are not audited when recording another handoff. Default global consumers remain
global; no validation result crosses these connections or transactions.

Schema v7 owns `handoff_records` with source Task/current Contract revision,
canonical idempotency key, optional explicit occurrence ID, bounded
summary/rationale, state, adapter/delivery metadata, internal claim lease,
bounded receiver receipt, and withdrawal data. Public states are:

```text
pending_handoff
handed_off
handoff_withdrawn_by_user
```

The state matrix requires pending without terminal timestamps, handed-off with
acknowledgement time and no withdrawal, and withdrawn with user reason/time,
no receiver receipt, and zero delivery attempts. Claim tokens are never
public. Every stored free-form field and matrix is revalidated before output;
corrupt/private stored content returns a fixed internal error rather than
redaction.

Canonical compact JSON over project, source Task, source Contract revision,
normalized summary/rationale, and occurrence ID is SHA-256 hashed as the
unique idempotency key. Omission canonicalizes to empty; an explicit occurrence
must come from explicit user instruction or deterministic external identity.
Summary and rationale are each capped at 1,000 characters and occurrence ID at
200; an explicitly empty or invalid occurrence is rejected rather than treated
as omission.
Exact replay returns the row and writes nothing. The local transaction commits
before any possible delivery; success reports durable only after commit.
Handoff never changes source Task state, acceptance, timestamps, events, or
selection.

List defaults to pending, oldest-first, limit 20/max 100, with exact
`total_matching` and rows in one snapshot. Terminal states require explicit
filter. Show uses the full public allow-list, while Task show exposes only
per-state counts. Withdraw requires pending, zero attempts, no claim ever, and
a sanitized user reason; it is a single immediate transaction.

The shipped product has no receiver and no public sync command.
`adapter_enabled=false`; pending records remain durable and rediscoverable.
The schema reserves a local versioned idempotent claim/delivery state machine,
but a concrete Issue adapter remains blocked until a separately approved
local intake contract exists. Task Skill never performs Issue triage,
priority, lifecycle, network/GitHub access, arbitrary code loading, shell
execution, or Issue-database access.

Any later sink must use stable `handoff_id` as receiver idempotency key and
return only accepted/retryable/permanent plus a bounded receipt. Claims use
compare-and-swap and expiry; an ever-claimed row is never withdrawable.
Retry stages are fixed 60-second then 300-second waits, then exhausted, with
permanent error terminal for delivery attempts. This reserved state does not
add a normal Task-loop call until a real adapter is approved.

### Optional Effort Advisory

`effort.py` reads only strict optional
`<skill>/config/effort-advisory.json`. Version 1 accepts exactly profile
`informational-v1`, explicit enabled, and thresholds for five fixed metrics.
Missing or valid disabled configuration is off; invalid present configuration
is disabled with a bounded continuation diagnostic. There is no generic
configuration store, inheritance, environment override, or configured command
runner. The separate Setup-only selector may create/toggle this profile,
preserving existing thresholds; `effort.py` remains read-only.

Thresholds are nonnegative JSON integers for only changed files, changed
lines, changed modules, Contract revisions, and handoffs, and exceed only when
the measurement is strictly greater. An invalid profile uses the fixed
continuation warning; a threshold result uses at most one warning with code
`effort_advisory_threshold_exceeded`, key
`effort_advisory.threshold_exceeded.v1`, and fixed non-content message.

When enabled, the first transition to in-progress may best-effort capture
canonical Git basis, cleanliness, timestamp, project/subject activity
generations, and whether another task was active. Git observation is
argument-vector, optional-lock-disabled, no-lazy-fetch, fsmonitor-disabled,
submodule-ignored, no-external-diff/text-conversion, and read-only. Capture
failure stores no partial basis and never blocks start.

Metrics are changed files, changed lines, modules, Contract revision count,
and source-task handoff count. Attribution is unknown for non-Git, dirty or
uncertain endpoints, incomplete line coverage, or activity evidence of
overlap. Untracked/binary content makes line coverage unknown instead of
guessed. With a basis, pre/post DB observations are separately coherent around
Git; the post-read refresh detects overlap without keeping a transaction open.
That refresh uses operation-local structural admission and reads only project
and selected-Task activity generations; it never audits unrelated histories.
Strict-off databases do no advisory bookkeeping.

The advisory never writes acknowledgement, asks a question, chooses a
handoff, changes status, expands scope/acceptance, or blocks completion.
`task show` and its `task context.selected` projection mechanically expose
enablement. The Skill calls `task effort`
once at the existing verification/review boundary only when enabled.

## Ordinary Record Authorization Adapter

`task_record_policy.py` owns a closed, exact-spelling argv inventory shared by
the optional host hook and executing CLI/helper. It scans every argument, consumes
option values structurally, distinguishes command words from data, rejects
duplicate singleton/repository options and does not infer approval from text.
It returns the one explicit repository; normal parsers and domain validators
still validate shape, values, authority-dependent semantics and current gates.
The first-position `--records-only` restriction is checked before project/state
dispatch; it is not stored in the DB or passed as an approval attestation.
Both registration forms reuse the same [post-commit folder preparation](#registration-adapter-and-partial-add-recovery)
with or without this restriction. A new package still requires a reviewed
proposal before its hook can approve that scope.

`task_preapproval.py` owns bounded, transient PermissionRequest decoding,
conservative literal PowerShell/POSIX parsing, physical-path binding, and
manifest/content pinning. It executes no inspected command, imports no target
code, records no event/command/stdin/transcript or environment, and abstains on
unknown/invalid input. The fixed host definition embeds a stdlib-only bootstrap
that hashes the entry, source-import bootstrap, package initializer, policy and
argv-policy modules before importing them. `scripts/source_imports.py` is itself
compiled directly from source before package imports. Its exact-package finder
always compiles `.py` bytes and never falls back to bytecode or native extensions;
the two shipped package names (`task_governance_tool` and its `review_wait_runtime`)
have fixed `__init__.py` origins, and their modules have fixed sibling `.py`
origins. Filesystem directory discovery never chooses an alternate origin;
same-named package directories cannot replace flat modules before validation.
the hook and restricted CLI/helper entries use it, including child invocations.
They do not add the scripts root to isolated Python's general import path, so
unlisted scripts-root modules cannot shadow standard-library imports before
the policy's inventory check.
Ordinary unrestricted entry points retain their existing import behavior.
The policy verifies every manifest member and rejects unlisted non-cache files
under scripts. Physical `__pycache__/*.pyc` may remain but are never imported by
the package finder. Isolated `-I -S -B` separately excludes site/PYTHONPATH and
bytecode writes; `-B` alone does not suppress bytecode reads. The pinned
definition is configuration, not an interpreter-prefix exception. Host execution
and concurrent hostile replacement remain outside this trusted-local check.

The `propose` helper deep-copies existing hooks data, preserves every existing
group/value and adds one exact PermissionRequest group idempotently. It emits
JSON only. It neither writes `.codex`, edits global/inline/MCP settings, adds
trust, invokes setup nor grants future package revisions. The target physical
package must be the project's supported install or development self-host path.
The host must load and trust the concrete proposed definition separately.

The same helper's optional `invocation` operation reads at most the existing
1-MiB JSON limit from an explicitly supplied physical hooks file. It decodes
literal generated PowerShell or POSIX command syntax as data, extracts the
interpreter and shell, and compares the complete group with a reconstructed
current proposal. It never evaluates the embedded bootstrap. Unrelated groups
are ignored; zero or multiple distinct matching bindings fail with the fixed
unavailable result. Current pins and physical package/project/interpreter checks
remain required. Success renders only the bounded invocation fields and literal
commands defined by the specification, with host activation explicitly unchecked.
No stored summary, Task record, normal-loop prerequisite, hook allow case or
trust/configuration mutation is added. Known introduction inputs and generated
restricted continuations are the ordinary handoff; extraction is only a missing-
information fallback. Tests cover both shells, candidate preservation, ambiguity,
drift, hostile/unrelated hooks, no writes and the actual restricted call shape.

The core target handler passes `allow_runner=False` only for restricted calls.
The Runner service retains its ordinary eligibility/preflight, then rejects an
eligible execution before any Runner lock, cleanup, T1 or target persistence.
There is no record-first deferred launch or new Runner state. Manual fallback
continues unchanged. Restricted handoff preparation passes the option to its
fixed isolated child and generated continuations; a definite authorization
rejection remains `operation_status=failed`, not an unknown committed target.
All other uncertain outcomes retain the existing transport contract. Tests use
physical isolated installations and the public CLI, along with service-boundary
fault/launch assertions and host-shaped hook fixtures; they do not certify live
host activation or savings.

## Reduced Loop Discipline Design

<a id="reduced-loop-discipline-design"></a>
<a id="approved-tg-m16-reduced-loop-discipline-trial-design"></a>

The existing Effort result chooses:

```text
valid enabled profile AND a nonempty ordered exceeded list
  => suggested_action=reconcile_scope
otherwise
  => suggested_action=continue
```

The same value appears in the one existing threshold warning. Attribution and
unknown reasons remain evidence only: unknown without an exceeded threshold
continues; an exceeded threshold with unknown attribution reconciles. This
adds no metric, profile field, database write, stored acknowledgement, routing
framework, or Task/handoff/review operation.

Reconciliation is session-local guidance, not persisted state.
`references/reconciliation.md` is loaded only after `reconcile_scope` or a
repeated test/review failure. After two materially equivalent failed repairs,
a third equivalent execution is prohibited without new evidence. Renaming a
wrapper, command, directory, Task, or execution unit is not new evidence; a
diagnostic is new only when its result can materially change the causal
hypothesis, authorized repair, or expected result. A fresh session resets the
comparison and relies on durable Task/event/review/handoff state.

Tests are never weakened merely to obtain PASS. A failing test or Effort
signal is evidence, not authority. A test may change only when current
authority establishes it is wrong; a Task Contract or acceptance change still
needs later explicit authority.

Scope reconciliation reuses the existing three-way classifier: work stays in
the current Task only when accepted scope and current authority cover it;
other discoveries go to local handoff; a blocker is used only after safe
authorized repair for the affected Task/lane is exhausted. Paused remains an
explicit temporary interruption, and unrelated ready lanes continue.
Remaining user decisions are batched.

Review remediation starts from the current blocking receipt/finding. A
fix changing material, Contract or conditions sets a fresh target and obtains
a fresh current-generation result. Unchanged-basis supplementation or actual
judgment reassessment uses the existing
[conditional continuation composition](review-completion-design.md#conditional-continuation-composition)
with its original-session binding and explicit Finding-resolution links; PASS
alone cannot resolve a Finding or bypass unresolved blockers.
A result that remains blocking counts as one unsuccessful cycle;
completion still requires fresh qualifying PASS receipts. After two
materially equivalent unsuccessful cycles without new evidence, no third
equivalent cycle runs; the same bounded blocker/decision path applies.

No reconciliation setup stage, Task seed, policy version, instruction-chain
inspection, target `AGENTS.md` mutation, persisted counter, alternate state
machine, or normal-loop call exists.

## Task Decomposition And Registration Design

<a id="task-decomposition-and-registration-design"></a>
<a id="current-m25-select-split-merge-register-design"></a>

The [Task decomposition and registration contract](task-operation-specification.md#task-decomposition-and-registration)
is implemented in Skill guidance and the task-workflow package reference. The
classifier is instruction-layer behavior; it adds no deterministic CLI,
repository interface, schema, Viewer, Runner, or command-inventory behavior.

### Session-Local Select-Split-Merge Classifier

The Skill treats one semantic taskization or scope-addition outcome as
one session-local event and classifies it as either `registration` or
`mid_task_scope_addition`. Replies, clarifications, paraphrases, and answers
about that outcome remain the same event; only materially changed authority for
scope, order, or permission creates a new event. An in-scope discovery, test
failure, Effort result, cross-module failure, inferred dependency, task size,
or model preference does not create either mutation-authority event. New concrete
evidence may instead enter the write-free reassessment path below.

For the event, session-local reasoning holds only:

- the complete authorized outcome and unchanged permission boundary;
- explicit Contract facts, binding Review Tier mappings, order, and placement;
- flat candidate responsibilities with their consumed inputs, produced outputs,
  repository-state boundary, local verification/review attribution, and
  existing lane/order representation; and
- concrete coupling and the decision or use affected by separate completion,
  used by the one global Merge.

These values are not a database record, JSON contract, Task field, dependency
model, parser input, helper-owned worksheet, or prompt-log artifact. A fresh
agent boundary is satisfied when the final group's existing Task Contract,
routed authority, and declared predecessor outputs are sufficient; it has no
numeric token, file, line, or duration threshold.

The classifier runs this fixed sequence once:

1. `Select` the one explicit authority envelope.
2. `Split` once into a flat candidate set whose exact unions conserve the whole
   outcome and explicit permission envelope without omission or expansion, and
   whose sequence uses representable order. Choose boundaries for concrete
   separate-completion purposes, not just implementable or testable units:
   separate approval, early use or handoff, independent completion while other
   work is held, or a foundation that releases already-authorized downstream
   work through independently accepted inputs/outputs and a correct intermediate
   state that another owner can take over. This includes approved later work in
   the same request, without requiring an external consumer team or standalone
   user value. A provisional
   fragment may expose its missing state or gate independence for Merge.
3. `Merge` all concretely coupled fragments and same-outcome work whose separate
   completion changes no decision or use and mainly repeats gates. Form their
   transitive groups in one global pass, preserving explicit approval, order,
   and acceptance boundaries. Keep responsibilities separate when combining
   them obscures the mapping from acceptance to changes and checks. Multiple
   disjoint groups may merge at once; shared files or tests alone create no
   coupling. Ambiguous ownership invokes the fallback, not an arbitrary group.
4. Treat the resulting groups as final on that evidence and authority. There is
   no recursive classification, second Merge or re-Split on the same facts,
   parent/child graph, or size/Task-count optimization. New concrete evidence
   follows reassessment before an authorized new event.

Only final groups must each own one bounded responsibility and its authorized
inputs/outputs, leave a correct repository state after represented predecessors,
carry locally attributable verification and review, and be resumable from
Contract, routed authority, and declared predecessor outputs.
Local acceptance and gates cover normal, failure and recovery behavior within
the responsibility. A correct inactive implementation can complete before
production activation; shared activation waits for all units and final integration
verification/review, not an artificial Merge of all implementation. Local and
integration gates do not replace each other, and unfinished responsibility cannot
be moved away merely to declare completion.
The combined scope retains all applicable gates. These criteria use the existing
session-local decision, not a scorecard, token estimate, split-reason output or
record, or extra confirmation step.

### Evidence-Based Boundary Reassessment

New concrete dependency, persistence/recovery or acceptance-to-check evidence
found during authorized work can invalidate the current partition assumptions,
even within the same request. The instruction layer compares that evidence to
the existing responsibility and proposes a bounded alternative using the same
final-group criteria. It performs no Task write, evidence reset or automatic
completion. Mere size, difficulty, effort, failure count, model preference and
suspected dependencies do not enter this path; the same evidence does not justify
another split/merge proposal during ordinary work or reconciliation.

An accepted concrete repartition proceeds as a new authorized event through
existing registration, Tier and Contract-revision operations. Reuse explicit
authority already covering the exact changes; otherwise obtain the missing
decision after presenting the proposal. Preserve scope/permission unions and
represented order, retain historical evidence, and preserve ordinary semantic
revision invalidation and fresh exact-target gates. Until that authority exists,
safe authorized work continues under the original Contract, with only existing
Handoff, pause and blocker conditions. The proposal has no persisted classifier,
new fields or recurring check. It does not bypass partial-add recovery or let a
new Task reuse old current evidence.

### Registration Adapter And Partial-Add Recovery

For explicit taskization, final groups use the existing `task add`, with its
structured stdin mode for a finalized multiple-Task set. The
group's non-zero Contract copies only explicit scope, acceptance, constraints,
and authority reference. Inputs and outputs remain prose in those existing
fields, while order remains existing lane/order; no dependency or worksheet
field is introduced.

For a new Task already authorized for immediate implementation, the instruction
layer carries its existing start decision into the existing initial `status`
input, using `in_progress` only when existing selection and predecessor order
permit that work. It does not infer permission from registration, a status value,
context selection/absence, or omitted display rows, and does not promote new
work around active or earlier ready work. Held work alone does not stop unrelated
ready work. The registration response's prepared context selects and supplies
complete Contract/gates; a ready preparation replaces a separate context call,
and an already active selection needs no redundant start edit.
Single/batch writers, initial Contract activation, sequential guards, and
read-only context composition remain unchanged. This is instruction guidance,
not a new eligibility helper, automatic start, or additional user decision mode.

`task_registration.py` owns the fixed version-one JSON decoder, strict member
types, explicit common-value expansion, and caller-value validation. It emits
only existing `add_task` keyword inputs; it neither assigns IDs nor reads/writes
state. `cli.py` rejects mixed individual options before state access, rejects
read-only before stdin consumption, reads the bounded binary input, then owns
the existing initialized connection and outer commit/rollback. It returns the
input-order index-to-Task mapping and one mutation outcome for maintenance.

Before opening the writer, retain the physical identity of the resolved
project for folder preparation. After commit and close, `cli.py` supplies
only the IDs in the writer results to [folder preparation](setup-state-design.md#task-work-folder-preparation)
once with root creation disabled. It preserves the committed response and
identifies unchecked destinations if the identity or service is unavailable.
No database query, inventory scan or durable folder record is needed.

For public detail and explicit starts or resumes, the CLI derives the
relative path through the same pure ID mapping. The public detail also
supplies both context forms. This leaves stored Task rows, internal review
detail and the registration comparison below unchanged.

Regardless of the folder outcome, `cli.py` prepares one context for the
whole successful registration through `connect_initialized_readonly`, retaining
ordinary operation-local admission, then calls the existing `handle_task_context` with
fixed read-only arguments and that read connection. Its existing marker-2 show
path releases the read before physical selection and compares the Task on the
final bounded read. Selection semantics and physical-observation rules are unchanged;
storage admission follows the operation-local boundary. One closed `context_preparation` result separates successful
registration from a failed post-commit read; unexpected exceptions are sanitized.
It returns no partial context and triggers no retry or writer. Existing common
post-commit maintenance remains once, after command preparation; the embedded
context claims neither write/read atomicity nor a post-maintenance snapshot.

`registration_context_projection` is a pure CLI projection after that read.
It compares all validated writer-returned Task fields against the corresponding
selected fields with exact JSON scalar types, retaining the complete registration
body on any difference. A matching Task uses its stable ID and a fixed same-response
`task_ref`; extra show-only destination fields remain read observations. A
registration event uses its stable ID and `event_ref` only when exactly one
selected event matches every returned field. These comparisons are independent,
retain batch indices/Contract write acknowledgements, and never mutate service
results or the complete prepared context. Failed preparation preserves every
registration body. Text uses the same proven Task match to avoid repeating
selected details, retaining registration identity, event and Contract outcome.
There is no storage access, new validation bypass, mode, retry or consumer restore
step in this projection.

The numerical `usage_turn_adapter.py` consumer accepts these closed same-response
references for both single and batch registration. It resolves only the fixed
selected Task or canonical selected-event index, checks the referenced identity,
then projects its existing allowlisted operation metadata. Invalid references
remain unbound; core event/ownership revalidation and transcript exclusion remain
unchanged. Tests that need original registration fields use a test-only accessor;
ordinary LLM consumption adds no restoration step or read.

`tasks.py` factors single-add preparation from its existing row writer. Both
single and batch registration use that same row writer, Contract activation,
authority snapshot, events, stored validation, and sequential checks. Batch
prepares every normalized input, generated ID, initial Contract check, and
optional Effort Git observation before acquiring the writer; it does not skip
later Tasks' observations by preparing them inside a transaction. Under the
existing initialized writer, an outer batch savepoint encloses all row writes;
automatic lane orders see earlier batch additions, and locked Effort generation
and overlap checks remain unchanged. Failure rolls back the entire batch even
if a repository caller catches the error. The batch entry requires a connection
outside a transaction for preflight; the single-add calling contract is retained.
No schema, retry ledger, new state-admission rule, or Task lifecycle is added.

If outcome and registration permission are clear but split or Contract detail
is missing, the adapter adds one whole-outcome Task with Contract revision zero.
It asks no per-candidate question. It asks one grouped question, with no partial
write, only when exact user-mandated boundaries conflict with a truthful final
set or outcome/permission is too unclear for one honest whole-outcome Task.

If explicit authority requires an implementation-binding design decision first,
the adapter registers only that design responsibility unless the same authority
already states truthful ordered design and implementation Contracts. A later
implementation Task requires a later explicit registration event based on the
produced design authority; the adapter does not synthesize it.

After a strict subset of an existing `task add` sequence succeeds, the adapter
stops and reads the exact registered set. During the same uninterrupted event,
it compares that read with the still-transient final set, preserves successful
additions and the authorized remainder, then adds only groups proven missing
after the ordinary failure is resolved. It performs no deletion, duplicate add,
repartition, batch retry, or second Select-Split-Merge pass.

If interruption loses the transient final set, the adapter does not reconstruct
or rerun it. It uses existing Handoff only for a truthful bounded remainder
summary, never as a hidden worksheet or registration authority. Any later write
requires current explicit authority; unclear remainder or permission uses the
one grouped question, and a confirmed unsplit remainder may be one revision-zero
Task without changing successful additions.

Registration can change governance state and prepare only the
[new Tasks' work directories](task-operation-specification.md#registration-work-folders).
It grants no implementation, other project mutation, Git write, network
or external-system permission.

### Review Tier Resolver

The instruction layer resolves each final group before registration:

1. apply every explicit binding authority floor governing that scope;
2. with no binding mapping, select Tier 2 for schema/migration, JSON contract,
   CLI write behavior, target mutation, privacy/logging, Skill trigger,
   verification/review/completion gate, milestone/plan acceptance, or
   implementation-binding normative documentation;
3. otherwise select Tier 0 only for wholly mechanical meaning-preserving work;
   and
4. select Tier 1 for every remaining scope.

An explicitly authorized higher Tier is permitted. Ordinary registration input
cannot lower a binding floor; only an explicit governance change can change the
mapping. Unknown, size, difficulty, duration, failure count, safety wording, or
reviewer availability never alone selects Tier 2. Each Task retains its own
review gate; later integration review is not a substitute.

### Mid-Task Adapter And State Effects

For an explicit addition to an `in_progress` or `review_pending` Task, the
Skill applies the same completion-benefit and Merge criteria once to the addition
and its relationship to the current responsibility:

1. already-covered scope selects `keep-current`, performs no Contract write,
   and preserves the current Tier;
2. a final group kept in or globally merged into current computes
   `max(current Tier, resulting floors)`. When higher, the existing Tier edit
   occurs first; the semantic Contract-revision write follows. It never
   auto-lowers and review does not advance between those writes. A failed second
   write therefore leaves unchanged scope at a conservative higher Tier;
3. a successor uses its own scope floor and existing lane/order. The same
   message registers it only when explicit taskization or separate placement is
   present; otherwise the adapter emits one write-free proposal; and
4. an addition that cannot yet be placed truthfully uses existing bounded
   Handoff, then continue, pause, or block only under their existing conditions.

Moving already-covered work requires explicit repartition authority, and an
unrepresentable order never creates an implicit dependency. Existing semantic
revision continues to invalidate stale target, review, and completion evidence;
`keep-current` preserves them only under ordinary exact-target rules. A pending
proposal is not persisted as a new model or reconstructed from Handoff. The
same event cannot run another Split after global Merge on unchanged evidence;
new concrete boundary evidence follows the separate write-free reassessment path.
Scope preservation
precedes any pause or block, and the normal Task loop gains no new call.

### Instruction-Layer Ownership And Synchronization

<a id="atomic-instruction-layer-synchronization-boundary"></a>

The concise trigger gate and disposition rules belong in
`task-governance-tool/SKILL.md`. The full one-pass sequence,
responsibility/fragment cases, Tier table, ordering examples, and recovery rules
belong in `task-governance-tool/references/task_workflow.md`. Package digests in
`task-governance-tool/release-manifest.json` track the shipped guidance under the
current version/release rules. Display metadata in
`task-governance-tool/agents/openai.yaml` describes the same registration and
scope-preservation triggers.

The product and implementation owners route the current instruction-layer
contract, while `plan.md` retains its separately owned decisions and static
contracts. Coupled checks belong in `tests/test_skill_self_containment.py`,
`tests/test_m14_integrated_acceptance.py`, and `tests/test_document_history.py`.
The classifier itself has no implementation in runtime scripts, migrations,
repositories, CLI parsing/output, or Viewer code/template, and introduces no
public command leaf. Each authorized change uses its applicable scope and
existing verification and review gates.

Consumer guidance uses the Skill as the concise invocation and conditional
entry point, the workflow reference as the single normal operation sequence,
and the CLI reference for exact input/output and failure contracts. Direct
section links select existing operations, states, or errors; they do not add
commands, user choices, confirmation, reading records, or limits. Examples use
the governed-project root unless an exception is stated locally and identify
the public response fields supplying Task IDs and target generations. Optional
checks follow, rather than precede, the ordinary operation.

Package-only users receive all actionable input, permission, gate, failure,
partial-success, retry, and audit guidance in those references. Internal schema
lineage, serialization, recovery stage mechanics, and browser state remain in
their existing formal owners, not duplicated as ordinary consumer reading or
replaced by a requirement to read development-repository documents. Related
checks validate package links, examples, and retained behavior without requiring
each rule or internal detail to be repeated in every consumer document.

Review handoff routing is chosen before the first preparation in the bounded
loop. The workflow's Choose The Completion Route section owns applicability,
Prepare And Record Reviews owns dispatch, and Continue After Reviews owns the
shared post-review/resumption procedure. Skill, waiting, helper, MCP and notification
entries state its compact direct-report condition rather than requiring that
procedure's retrieval after every successful notification. The condition uses
the actually visible matching Task/target generation, `status=completed`,
successful stages, actual Task done and sufficient reporting facts, with no
unresolved contradiction or action. Findings (also low/resolved), warnings,
limitations and `not_recorded` remain visible without automatically excluding
success. Labels or message/review success never stand in for unseen results.
All other outcomes retain conditional result/recovery links. No prose classifier,
runtime branch, new gate, blanket reading ban or next-Task authority exemption
is introduced. Manual Completion and CLI recovery
detail are linked conditional siblings, excluded from normal subtrees. The
Review/completion owners retain output contracts and runtime behavior. The bundled fixed handoff
helper replaces caller-generated Packet extraction, directory preparation,
save/confirmation/transport code and per-reviewer command assembly without a
new taskgov command or scheduler. Representative transport tests and
semantic review check these instructions rather than matching natural-language
wording or treating a local call count as measured LLM token savings.

Each parent review-transport entry links directly to
[host-owned waiting](review-completion-design.md#host-owned-review-waiting)
for both transport routes. The parent dispatches unchanged independent-review
requests directly; the project MCP runtime owns the ten-minute check and
same-parent resumption. The workflow supplies applicability and a direct link
to `references/review_wait.md#normal-wait`, the single home for waiting itself;
its resumption step permits reporting a complete actual success directly and
links other outcomes to Continue After Reviews. Explicit Setup and
failure/compatibility paths have separate entries.
The older `wait-across-parent-turns` anchor remains compatible; ordinary
transport entries do not route through it. Selection/ownership response use
and shared review gates live in the already-read bounded operating loop. The
Skill start entry and inherited Review And Completion introduction are concise
routes to that loop, rather than repeated copies of its detail. The reader
continues to return complete ancestor introductions and applicable subtrees.
The parent retains Task decisions. Authorized integrated preparation delegates
fixed registration/commit/completion to the Review/completion orchestrator;
manual preparation retains parent-side evidence registration. This guidance adds
no public taskgov leaf or host trust/shared-setting change. Retained legacy
supervisor usage markers and numerical-only persistence belong to
[Review/completion](review-completion-design.md#review-wait-usage-marker).

Known-review-material selection remains reviewer-owned instruction guidance in
the separate Independent Reviewer workflow section. The transient fixed Git
material collector is owned by Review/completion; it adds no Markdown reader
API, persistent collection service, shared reviewer summary or reading ledger.
Each reviewer keeps full independent responsibility.
Transport fixtures compare separately identified complete outputs with grouped
outputs, including failure and truncation recovery; semantic scenario review
checks dependency discovery and judgment boundaries. Outer calls, internal reads,
and delivered bytes are separate observations, not a total-usage estimate.

The Skill routes assigned reviewers to the self-contained generated request and
read output; the sibling reviewer section is fallback/reference guidance, not
another ordinary read. Actual Skill authority or changed Skill artifacts remain
required review material. Role-specific Packet explanation
is owned by Review/completion, not by the Markdown reader. The latter keeps its
unchanged section/ancestor semantics; tests inspect actual retrieved subtrees.
Parent operations and alternative review paths remain conditionally reachable
without making both guides ordinary reviewer prerequisites.

`scripts/read_reference.py` is a standalone standard-library document reader,
not a taskgov command or runtime dependency. It resolves an existing
package-relative reference filename and heading/explicit-anchor fragment in
the shipped workflow, CLI contracts, reconciliation, optional usage-hook,
review-wait and Runner-application references. It returns the selected heading subtree plus
ancestor introductions verbatim (line endings normalized to LF), retaining
links and their source-relative interpretation. Fenced examples are not
headings. Unknown or ambiguous fragments, invalid filenames, and unreadable
resources fail without returning unrelated text. It has no project discovery,
state connection, subprocess, network, write, or recursive dependency loading.
The Markdown remains the only instruction source; no duplicate prose registry
or natural-language operation classifier is introduced.

Conditional workflow detail uses directly linked sibling sections outside
ordinary retrieval subtrees. Each route retains its applicability and stop
condition; each moved section keeps its required shared-rule links. Concise
Contract examples are likewise separate from the operative Contract rules.
Legacy target restrictions, explicit integrated continuation and retained-wait
notification detail have conditional sibling entries. Common ancestor text
keeps only shared applicability and routing; the detailed report field guidance
stays in Continue After Reviews. Each success entry still states the complete
short direct-report condition without requiring another read.
Reader implementation and output semantics stay unchanged; focused retrieval
checks exercise the actual public output and conditional link reachability,
with semantic scenario review rather than natural-language matching rules.

Taskize Or Add Scope keeps its common Select-Split-Merge, final viability,
Contract, ordering and Tier children together. Its trigger links go directly to
the sibling Split And Merge Cases, Design-First Registration and optional
Registration Example sections, outside that reader subtree. Conditional sections
link back to their required common rules, not to another index. Scope addition
and partial-add recovery keep their existing direct routes. A single resulting
Task does not bypass classification or gates. Retrieval tests cover ordinary
registration and the split, design-first and scope-addition routes through the
unchanged reader, including retained failure/question boundaries.

Single-add and batch schema are sibling CLI sections sharing explicit links to
the existing registration conditions/result. Initial Contract guidance keeps a
conditional link to its sibling revision procedure. Review target, shared-file
orchestration, completion and direct transport share the review introduction;
handoff correction/recovery is outside that subtree. The helper reference
links from its introduction to a shared path/validation child, so recovery can
read that boundary without loading operation-specific prepare/read/save/submit
or compatibility siblings. Manual and structured Verification Receipt entries
are siblings linked to common basis, coverage, result and recovery rules.
Normal links select the needed child, not all sibling modes. Shared-file examples
use the operation selected once by Choose The Completion Route, with helper
`source`/`handoff` fields. Direct Review Transport owns direct CLI response fields;
Manual Completion owns parent-managed submission inputs and result handling.
The Skill retains direct condition links and known preapproval invocation reuse;
its reader introduction need not repeat the reader's implementation contract.
Normal waiting retains the caller protocol, while service mechanics stay with
Review/completion. These placements preserve applicable gates and recovery
without a new index level or mandatory read. Retrieval tests exercise these actual
routes, input/ID/result fields and failure links; semantic review checks the
retained rules, without a prose classifier or wording-lock tests.
README operation links use those same section destinations. The repository
document checker admits the shipped workflow, CLI, usage-hook and review-wait
references only as link targets, with its existing physical-file, encoding and
Markdown checks. Their
headings do not join the repository authority routes or document metrics;
missing sections still fail closed. Package-internal link checks remain separate.

The package has no separate host-permission guide or approval-tool examples.
Taskgov-specific write boundaries stay in the CLI operation contracts; uncertain
write outcomes use existing public-state inspection in the error/retry guidance.
The workflow's target and completion steps retain successful-staging and
successful-commit ordering directly, without routing through a Git permission
guide. Existing Review/Completion owners retain exact binding behavior. This
instruction-only boundary adds no permission detector, Git wrapper, or runtime
change.
Executable shell examples in the workflow compose those already authorized
steps with immediate native-exit checks (PowerShell) or success-only chaining
(POSIX). They retain complete CLI responses and the full completion commit ID;
the parent still interprets existing JSON success/partial-success and gate
outcomes. Isolated example tests execute the documented commands against real
Git and the public CLI, including stopped tails and recovery without replay.
Grouped reads and composed shell examples reduce only outer caller invocations:
stage/target still uses one Git and one CLI call; commit/hash/complete uses two
Git and one CLI call. Outer calls, internal reads and delivered bytes are distinct
measurements and do not establish total LLM token savings. This methodology is
development guidance, not an additional consumer procedure or completion gate.

### Neutral Forward-Test Boundary

Neutral forward tests for this instruction layer give fresh, minimal-context
agents the candidate Skill and neutral workloads without revealing the expected
branch or prior study result. A separate evaluator checks both the response and
resulting Task DB. The reusable coverage matrix includes:

- separately testable internal work on one outcome, multiple work phases, and
  small complex changes that do not need separate completion; distinct approval,
  independent outcomes, early handoff, and mixed acceptance responsibilities
  that do, including shared files/tests and an enabling slice for an already
  authorized consumer without standalone user value; concrete transitive Merge
  groups with no re-Split;
- exact scope/permission conservation, representable ordering, fresh-agent
  reconstruction from Contract/authority/predecessor output, and ambiguous
  ownership falling back instead of being guessed;
- one whole-outcome revision-zero Task, the sole grouped-question boundary,
  design-first without automatic implementation registration, same-event
  partial-add recovery that preserves successful writes and adds only proven
  omissions, and interruption after a partial add with no reconstruction;
- binding Tier floors, one example for every Tier 2 protected category, wholly
  mechanical Tier 0, residual Tier 1, every excluded Tier-2 rationale, explicit
  higher Tier, and no ordinary lowering of a binding floor;
- mid-Task keep, revise, successor, and merge-into-current Tier effects,
  including separate Contract/Tier writes and no auto-lowering; and
- newly established multi-store recovery or acceptance-attribution boundaries
  within the same request, contrasted with unchanged facts, size/failure counts
  and merely suspected dependencies; proposal-only permission versus explicitly
  approved repartition, with preserved history and fresh exact-target gates;
- independently accepted foundations for approved later work and correct inactive
  intermediate states before shared activation; retain normal/failure/recovery
  coverage per responsibility and final integration gates without oversplitting;
- unchanged current command leaves, schema, Runner, no additional normal-loop calls,
  target/evidence freshness, Handoff bounds, and no invocation from discovery,
  test failure, Effort, or cross-module failure alone. Each Task's review gate
  must pass independently of later integration review.

Positive, negative, and unknown cases use parallel wording and equal available
authority so the prompt does not reveal the expected result. A valid result
must match the specification branch and actual stored effects; self-reported
intent alone is insufficient. This matrix describes verification coverage;
whether forward testing is required for a particular change follows its current
Task Contract and the repository's existing validation rules.

## Conditional Procedure Update

For [R2](automatic-completion-redesign-plan.md#runner-storage), the existing
edit coordinator derives the future eligible Task basis once. Under the
short Task writer it checks ownership and expected versions, applies
the [approval and invalidation rules](task-operation-specification.md#conditional-procedure-approval)
and persists the requested selection through the same repository connection.
A compare failure or rollback leaves every related change unapplied.
No external call occurs inside the writer. The existing status, Contract
and verification edit combinations remain restricted.

Keep the candidate injectable only in isolated handlers until cutover.
Reuse the Task edit coordinator’s effect fence for retirement and reopen,
and its late reservation for completion. The candidate skips physical
Plan publication. For approval or selection, read the Task, owner, full
current Contract and addressed procedure together. Check the original
status before resolving input. A cancelled Task admits only standalone
detach among these operations. Enforce the isolated revision-zero
activation rule while the selection action and Contract fields are both
visible, before resolving a replacement. The locked comparison for
combined edits includes the original Contract revision.
Registration and edit share the input
resolver and reject unresolved shared Git reads inside a transaction.

Revalidate the selected Contract in the writer and compare the expected
record and requested identity against the resulting basis. A plain
Contract revision uses the locked Task and procedure for serialization
and invalidation. An identical revision replays without a write. A change
of approval content uses the same target retirement as a criterion edit.
The Contract and ordinary edits both call `runner_procedure_store.update`
inside their existing savepoints after the Task authority is known.
Selection-only edits still check the locked owner and expected record.
Build their complete result, including the ownership projection, inside
the savepoint without inventing a Task event.
Keep the current physical Plan coordinator on the active path until
the replacement is ready.

The reapproval path names a stored definition by its exact identity.
Compare the reviewed legacy digest and future basis under the writer
before replacing the old time fields with the fixed policy. Reject
stale input without a partial update. Mark changed selection authority
even for detach and later reselection of identical steps. Return only
the bounded Task result and disposition. Do not expose the draft.
