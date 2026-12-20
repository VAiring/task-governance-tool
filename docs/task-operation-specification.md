# Task Operation Specification

This document owns Task selection, state, Contract, Checkpoint, local Handoff,
Effort Advisory, and instruction-layer operation delegated by the
[product specification](specification.md#task-state-scope-review-and-completion).
Implementation structure belongs in the [Task operation design](task-operation-design.md).
The shared [CLI/output](specification.md#public-cli-and-output-contract),
[privacy and stable errors](specification.md#privacy-safety-and-stable-errors),
[review and completion](review-completion-specification.md),
[completion history](review-completion-specification.md#completion-cycle-history), and
[SQLite operation](specification.md#sqlite-migration-and-concurrency) contracts
remain with their existing owners. Evidence and Runner detail retain their
separate current owners routed by the [authority index](authority.md).

## Task Selection And Read Commands

<a id="task-selection-and-read-commands"></a>

Task statuses are `ready`, `in_progress`, `paused`, `blocked`,
`review_pending`, `done`, and `cancelled`; priorities are `low`, `normal`,
`high`, and `urgent`; kinds are `sequential` and `optional`; review tiers are
0, 1, and 2.

`task add` requires a title and accepts description, kind, lane/order,
priority, initial status, blocker reason, review tier, verification, tags, and
the optional complete Task Contract group. Defaults are optional kind, normal
priority, ready status, and Tier 1. A sequential Task may receive a
deterministic default lane and append order; output exposes the stored values.
Initial blocked requires a reason. Initial review_pending requires a previous
owned execution and is therefore rejected with `invalid_status_transition`.
Initial done and paused fail respectively
with `initial_done_forbidden` and `initial_paused_forbidden`.
The exact editable Task arguments are title, description, kind, lane, order,
priority, status, blocked/pause reason, review tier, verification, tags, note,
reopen reason, review-tier-change reason, typed/legacy completion evidence and
confirmations, and the Contract group. A write response states the fields and
event it recorded.
The corresponding exceptional options are exactly `--reopen-reason`,
`--review-tier-change-reason`, `--completion-evidence-kind`,
`--completion-revision`, `--completion-evidence-reason`,
`--external-revision-approved`, `--completion-commit-hash`,
`--commit-not-required`, `--verification-complete`, and
`--review-complete`.

`task list` is a compact bounded read with status, kind, lane, priority, tag,
limit, and include-done filters. Its default limit is 20 and maximum is 100;
order is priority urgent/high/normal/low, canonical lane, lane order with nulls
last, creation time, then Task ID. `task next` returns only ready optional
Tasks and ready sequential Tasks whose earlier same-lane Tasks are done or
cancelled. Its filters are kind, lane, priority, and limit; default limit is 5.
Order is priority urgent/high/normal/low, canonical lane, lane order with nulls
last, creation time, then Task ID. Paused, active, blocked, review-pending,
done, and cancelled Tasks are excluded.

When paused work exists, successful `task next` adds exactly one
`paused_tasks_present` warning with the exact paused count and suggestion
`taskgov task current --status paused`. It does not change candidates, data,
exit status, or state. Zero paused Tasks or a failing next command emits no
such warning. The count and candidate selection may be separate committed read
transactions; each is coherent, but no cross-transaction linearizability is
claimed.

`task current` returns only `in_progress`, `review_pending`, `paused`, and
`blocked`, with the latest event, reasons, update time, and deterministic next
action. Default limit is 20 and maximum is 100. Order is status in that listed
order, priority urgent/high/normal/low, newest `updated_at`, then Task ID.
Optional `--status` accepts only one current-work status; JSON reports the
effective `statuses`. It is bounded rediscovery, not stale-age, working-tree
freshness, exhaustive history, or pagination.

Only `task current` and `task next` accept `--compact`, and compact requires
`--json` or fails before state access with `invalid_option_combination` and
exact message `--compact requires --json`. Compact current is at most 24,576
UTF-8 bytes and compact next at most 16,384. Rows remain in deterministic
order; the first row that would cross the cap and all later rows are omitted
and `truncated=true`. Event summary is at most 256 UTF-8 bytes at a code-point
boundary.

Compact current data is exactly `tasks`, `total_matching`, `returned_count`,
`limit`, `statuses`, and `truncated`; each Task contains `task_id`, `title`,
`status`, `kind`, `lane`, `lane_order`, `priority`, `review_tier`,
`blocked_reason`, `pause_reason`, `latest_event`, and
`suggested_next_action`, and `ownership`. A compact event contains `event_type`, `summary`,
`created_at`, and `summary_truncated`.

Compact next data is exactly `tasks`, `total_matching`, `returned_count`,
`limit`, and `truncated`; each Task contains `task_id`, `title`, `kind`,
`lane`, `lane_order`, `priority`, `review_tier`, `tags`, and
`suggested_next_action`, and `ownership`.

`task show` defaults to one fixed working-context projection. It retains the
complete Task and current Contract, latest checkpoint, handoff counts, current
review/verification gates and operational evidence, completion-history counts,
and suggested action. Repeated target, tier, and verification text are emitted
once at their Task/Contract owner, rather than again in evidence summaries.
The [Review/completion owner](review-completion-specification.md) defines the
working evidence and explicit audit projections.

For `review_pending` detail only, when required current verification is satisfied
and the existing review gate reports only insufficient independent PASS receipts,
the suggested action states the remaining count and directs the caller to obtain
any unperformed reviews and process actual results through the already selected
completion route and its retained continuation instructions. This route-neutral
hint does not select or inspect a route, prescribe separate parent registration
for integrated completion, or require a manual-input guide read. The existing
[result continuation](review-completion-specification.md#integrated-review-finalization)
and Skill guidance retain integrated, manual/shared-file, direct and recovery
procedures. It reuses the already-read gate evaluation and required/qualifying
counts, with no new state or I/O. Old-generation PASS, blocking Findings
(including resolved Findings awaiting a newer target), changes-requested results,
and accepted fallbacks retain their existing gate meaning. All other cases,
including verification not required, retain the status-based hint. Both show
modes and `task context.selected` share this hint; current/next remain unchanged.
The hint neither asserts implementation completion, review execution, approval,
commit success, or final completion eligibility, nor adds a read or permission.
Final writes retain their existing locked revalidation.

`task show --audit` explicitly obtains the previous bounded detail projection,
including recent Receipt/provenance and Finding rows and saved completion
cycles, plus the [current Packet recovery binding](review-completion-specification.md#git-snapshot-and-target-binding).
It is for explicit investigation/recovery, not another normal-loop read, a
free-form field selector, an exhaustive export, or a current completion basis.
The paired `--collection-preparation` and `--collection-submission` selectors
conditionally add the exact collected-registration inventory under the
[review-result recovery contract](review-completion-specification.md#collected-review-answers).
They require `--audit` and each other. Ordinary show/audit retains its shape;
the selected lookup reads only its consistent core snapshot, without answer
file access, host calls, mutation, maintenance or retry authority.
Normal use requires no mode choice, remembered reads, or follow-up detail query.
Both modes perform all existing selected-Task, evidence, history, privacy, and
Runner validation before presentation; hiding a detail never bypasses a check
or changes a gate, stored row, Evidence artifact, or Viewer projection.

Normal events retain the newest event and every `note_added`, `task_updated`,
`review_tier_changed`, and `task_reopened` event, without duplication, ordered by
`created_at DESC, rowid DESC`. These types can carry caller notes, transition
reasons, or reopen context. They have no age/generation cutoff: neither a newer
mechanical event nor a checkpoint is proof that an older note is superseded.
No event prose is parsed to infer relevance. The retained subset can therefore
grow with genuine operation history. Audit events keep the previous newest-ten
window; normal events are not derived by filtering that window.
Every emitted stored event summary, including latest-event, compact, normal,
audit, edit acknowledgement and Viewer projections, must satisfy the existing
event-summary type, capacity and privacy limits before output. The validation
does not depend on note-body presence, event age or display mode. Original bytes
are preserved in storage; normal display may apply the exact note comparison
below. Rejection uses the existing sanitized `project_state_unreadable` failure
without a partial result or write. This local output check does not change
global state admission.

Both detail modes additionally return each event's `note_body`: the complete
normalized text accepted by `--add-note`, at most 2,000 characters, or null when
a full body was not retained. Normal detail retains every body-bearing event,
including one outside the recent-event window. Stored body type, text/privacy,
capacity, event type and Task/project binding are checked before output;
invalid content fails with the existing sanitized unreadable-state error.
Normal detail and note-bearing edit acknowledgements retain the body once and
remove its proven generated repetition from `summary`. Note-added summaries
must exactly match the existing bounded generator, including any complete
recorded-item suffix; competing interpretations preserve the original summary.
For pause/resume/reason and Tier-change summaries, only a complete matching
note suffix below the summary capacity is removed, retaining all reason and
recorded-item text. At the capacity boundary, absent bodies, unmatched formats
and other ambiguous cases preserve the original summary. No natural-language
classification, delimiter-only deletion or missing-body reconstruction occurs.
Stored summaries, concise human text, audit detail, list/latest-event and Viewer projections stay
unchanged. Every body and emitted summary still receives its applicable safety
validation before deduplication; IDs, ordering and gates remain unchanged.
Note-bearing edit acknowledgements also include their full body. The Task edit,
ownership/transition changes and body-bearing event are one atomic write;
rejected input or failed body storage leaves no partial edit. Display summaries,
compact/list/latest-event and Viewer fields retain their existing bounds and
shape. No additional normal-loop read, operation or gate is introduced.

The read is query-only. Both modes return exactly one routing Boolean
`effort_advisory_enabled`; invalid advisory configuration returns false plus
the existing continuation warning. Human text remains concise and does not
replace the complete JSON Contract or gate information.

Normal `task show`, selected `task context`, and registration's prepared context
omit `usage` and do not fetch, validate or format numerical usage. They neither
call `read_task_usage` nor open the numerical database for display. This is an
acquisition boundary, not output filtering after a read. Task selection,
Contract, notes, ownership, review/completion gates and query-only behavior
retain their existing checks. Internal finalization already excludes display
usage; edit/complete's constant pending acknowledgement is unchanged.

Explicit audit detail additionally contains `usage`: a numerical-only read with
`status`, `coverage=registered_only`, `periods`, and `cycle_links`. It never
initializes or refreshes usage. Unknown/missing/corrupt/busy/incompatible usage
returns `status=unknown`, empty lists and fixed `diagnostics=[usage_unavailable]`
without failing the Task read. Admitted captures return `status=pending`; no
final coverage is inferred. Audit selects the latest ten periods in core order.
Internal numerical consumers retain their existing period selection.
Each period has `completion_cycle_id`, current `snapshot_ids`, `own_executions`,
`shared_executions`, `models`, `response_count`, `quality`, and fixed `gaps`.
Links contain `snapshot_id`, `completion_cycle_id`, and `task_id`. Model counters
and immutable adoption follow the
[usage evidence contract](database-specification.md#immutable-usage-evidence).
Reopened ready work has an empty pending period, not the preceding cycle's cost.
Numbers describe the last captured registered shared work, not Task-exclusive
cost or a complete session total. Collection, capture and publication are
unchanged. Text output and read failure projections stay unchanged.

Within that read, numerical originals are validated only for this Task's current
components, including shared components and successors; unrelated numerical
originals retain the existing rotating-audit policy. Snapshot selection metadata
and common capture-basis identities remain validated. These bounds and
transaction-local reuse follow the same usage evidence contract; detail never
replays collection or publishes an index.

`task context` is the fixed read-only start/resume operation; it accepts only
the common CLI options. It uses the existing validated current batch (limit
20), filtered to the caller's owned/completion-owned work before the SQL limit,
resumes its first `in_progress` or `review_pending` row in existing
order, or otherwise uses the existing validated next batch (limit 5) and picks
its first candidate. Selection uses these bounded batches before display
omission, not the compact prefixes. Explicit `task current` retains held and
other-owner inspection. Missing caller identity selects no owned work and adds
`session_identity_required`; ready fallback remains read-only inspection, not
start permission. It returns the selected Task's complete normal `task show` data, including
Contract, latest checkpoint, current constraints/blockers, gates, and routing.
It never starts a Task or changes state, evidence, or gate requirements.
The selected detail includes the Task's [work folder path](#registration-work-folders).

Success data is exactly `selection`, `current`, `next`, and `selected`.
`selection` is `current`, `next`, or `none`; `current` is the existing compact
current data with the same-response projection below; `next` is the existing
compact next data only when fallback ran,
otherwise null; `selected` is the complete normal show data or null when no candidate
exists. Each compact component is projected from the same batch used for
selection; an omitted display row may still be the selected Task. Component
ordering, row limits, and omission budgets remain unchanged. Successful
component warnings are retained once. Any read failure stops without another
candidate and preserves its sanitized code/exit status, with no warnings and
exact empty data `{selection: "none", current: null, next: null, selected: null}`.
Thus successful absence is distinct from failure through `ok`.

After those reads and compact omission decisions, only a visible candidate
with the exact selected Task ID may share repeated Task fields. Every candidate
retains `task_id`, its current/next position and its candidate-only fields.
A Task field present on both sides is omitted from that candidate only when
its exact JSON value and types match `selected.task`; a retained differing
field is the candidate's own observation, not an override of the selected
detail. A row with any such omissions adds `task_ref`, the unique same-response
JSON Pointer `/data/selected/task`. In `task add`'s embedded context that pointer
is `/data/context_preparation/context/selected/task`. Omitted compact Task
fields are supplied at this destination; they are not missing or null.
`suggested_next_action` and `latest_event` keep their candidate meaning and
remain on the candidate, even if their wording matches detail. Other Task IDs,
unmatched fields, absent selected detail and omitted display rows receive no
reference or inference. The complete selected detail, warnings, counts, order,
truncation and original omission budgets remain unchanged. This presentation
requires no extra LLM read, reconciliation or restoration procedure and does
not change standalone current/next/show or their validation.

The public operation reuses the resolver's retained read for selection and
detail. For a selected Task in that same connection and read transaction, detail
consumes the already validated complete Task row and Contract-pointer relationship
without fetching and validating them again. It still reads and validates the
current Contract content and all dependent evidence before presentation. A
standalone show or a different connection/snapshot performs its own Task and
relationship validation; a different Task ID cannot borrow the selection.
Live marker-2 show retains its existing release, physical Runner-basis
selection, and Task comparison before final projection; there is no claim of a
single SQLite snapshot across that physical phase or a second global scan.
Its post-selection detail uses a fresh validated Task row from the new read
transaction, never the row retained before physical selection.
Individual current/next/show commands remain available for explicit inspection.

Every Task-loading operation applies the current stored-row and
Contract-relationship contracts
before an allow-list projection, compact omission, derived-state use, or
write-basis use. Bounded list/current/next reads validate the complete rows in
their selected batch and do not add an unrelated full-table scan. `task show`
and Task-backed lifecycle operations validate the selected complete row before
reading or mutating dependent state. The shared failure result is defined in
the [stored-Task validation contract](#stored-task-read-and-privacy-contract).

The deterministic Skill call graph is:

- one `task context` call to select or resume and read the complete current
  Contract, latest checkpoint, and Effort Advisory routing flag, without
  intermediate LLM branching or follow-up current/next/show calls;
- one task edit only when the selected Task is ready and implementation is
  authorized; an already active Task needs no redundant start write;
- only for a deterministically enabled Effort Advisory profile, one existing
  `task effort` observation at the verification/review boundary;
- one review target set call after the exact material is ready; its returned
  `verification_route` and `blocking_code` deterministically select the
  not-required, Receipt-required, qualifying Runner-pass, or blocking branch;
- only for `verification_route=receipt_required` on the marker-`0` manual branch
  or exact closed no-launch fallback, one `verification receipt add` call after
  the caller runs the complete governed verification against that exact target;
  the not-required and qualifying Runner-pass branches need no Receipt call;
- the Packet returned by qualifying Receipt registration or Receiptless target
  setting, instead of separate Task, Contract,
  target, and Git context reads;
- one `review result add` to record the actual structured Receipts and Findings
  together for the packet's exact Task/Contract/target; and
- one thin complete call.

The [Review/completion handoff guidance](review-completion-specification.md#structured-review-results)
uses the bundled fixed helper from before Packet-producing CLI invocation
through caller-owned Packet/result saving, confirmation and submission. Its
prepare operation replaces the direct target/Receipt (or bound recovery) call;
its submit operation replaces the direct registration invocation,
not an extra governance command or weaker review/registration check. Helper
invocations are transport operations, not included in the governance-call count.
After all-ended shared-file review resumption, the retained submit operation
also owns saved-original confirmation before dispatch. The parent uses its
registration response for judgment without a routine agent/thread list,
separate original read or Task show/check. Conditional transport and unknown
registration recovery remain governed by the linked Review/completion owner.

For authorized integrated `git_snapshot` completion, `prepare-finalization`
replaces the same preparation call. The integrated operation performs the same
native registration and completion gates with the fixed local commit between
them; a waiting parent receives the actual results without additional normal
calls. This changes orchestration, not the manual call graph or its gates.

A default-off no-finding Tier 2 manual/fallback path therefore has at most
six governance subprocess calls; a profile-enabled path has at most seven.
The qualifying Runner-pass and not-required paths obtain the Packet directly
from target setting and use five/six calls respectively without/with Effort.
The existing individual Receipt
path remains available and takes one additional call for two Receipts without
Findings. All counts exclude real progress updates, the external verification
process and the two independent review model decisions; fewer registration
calls are not a measurement of total LLM tokens.
For a new Task whose registration and immediate start are already authorized,
the [registration rule](#explicit-registration-and-contract-population) records
initial `in_progress`. A ready `context_preparation` in the registration response
replaces the following context call, and an already active selection needs no
start edit. With individual Review Receipts, this new-registration manual flow
uses six calls including add; with grouped Review Results it uses five. Against
the same initial-start flow with a separate context read, each saves one call.
Already registered/active flows gain no registration saving. Counts hold automatic
Packet preparation fixed and exclude failed preparation recovery; they do not
measure token savings.
`task complete --check`, `doctor`, and `task checkpoint` are absent from the
default success path.

## Task State, Scope, Review, And Completion

<a id="task-state-scope-review-and-completion"></a>

### Task Record And State Transitions

The current Task projection includes stable Task/project IDs, title,
description, kind, lane/order, priority, status, blocker/pause reason, review
tier, verification, tags, timestamps, current typed completion evidence plus
its legacy compatibility projection, current review target/generation/base,
Contract pointer, and completion-history coverage. Concise events retain notes
and transitions; events are not a generic payload/log store.

Typed completion storage is exactly `completion_evidence_kind`,
`completion_evidence_revision`, `completion_evidence_reason`,
`external_revision_approved`, `completion_commit_required`, and
`completion_commit_hash`. Current target storage is
`review_target_kind`, `review_target_value`,
`review_target_base_revision`, and generation. Values and their legacy
projection must satisfy one cross-field matrix before storage or output.
For a supported schema-v18-through-v28 source, every complete loaded Task row is validated
for exact SQLite/Python storage class, bounded text/privacy, closed enums, and
all Task cross-field matrices before any field can be omitted or exposed.
Stored values are never coerced, trimmed, repaired, or rewritten by a read.
Write acknowledgements omit only the unchanged context fields enumerated by
the [JSON output contract](specification.md#json-text-limits-and-exit-status);
they are not replacements for the complete working Task context.

Optional work is actionable when ready. Sequential work is actionable only
when every earlier Task in its lane is done or cancelled. That same predicate
guards entry into `in_progress`, `review_pending`, or `done`; paused is
incomplete. Add/edit validates the complete resulting row and both affected
lanes when kind/lane/order/status changes. It rejects inserting or moving an
incomplete predecessor before active, review-pending, or done work with
`sequential_predecessor_incomplete` and no event/write. Blocked lanes never
hide unrelated ready optional work or other ready lanes.

Batch lane eligibility and next selection aggregate their ordering facts once
per statement rather than rescan predecessor history for each candidate.
Canonical same-order collisions still exclude sequential next candidates,
regardless of the colliding row's status. The complete matching count,
priority/lane/order/timestamp/ID ordering and bounded output remain unchanged.
Required cross-Task status checks confer no review-history validation or gate
evidence; no result is reused across operations or transactions.

Blocked requires a concise reason. Paused requires a concise reason and is
reachable only from in-progress or review-pending; normal resume is paused to
in-progress. Initial paused is prohibited. Lane values are trimmed, and
explicit/automatic order must fit signed 64-bit.

A done Task is write-locked. Every write except an exact reopen fails
`done_task_requires_reopen`. Reopen alone requires a sanitized reason, changes
done to in-progress, clears completion/blocker/pause/current target, advances
review generation, preserves all history, appends `task_reopened`, applies the
lane guard, and cannot share metadata, note, evidence, confirmation, or other
mutation. Fresh verification, target, review, and completion evidence are then
required.

A review-tier downgrade is allowed only while ready, in-progress, paused, or
blocked, before structured review (`generation=0` and target empty), with a
reason, and without completion evidence, gate confirmation, or transition to
review-pending/done. Once review begins, including after reopen, tier may only
stay or rise. Invalid downgrade is `review_tier_downgrade_forbidden`.
Successful change appends `review_tier_changed` with old/new tier and reason.

Task registration (including a batch), edits with or without a note, Contract
edits, completion and reopen each preserve operation-level atomicity. The Task
rows, related events, ownership, derived state and transition bookkeeping are
one rollback scope, including the repository's final reread. A caller catching
an operation failure and committing its outer transaction cannot retain only
part of that failed operation. A successful rollback of that slice preserves
earlier outer-transaction changes; SQLite's whole-transaction rollback removes
those earlier changes too. Cleanup must retain the original failure rather
than replace it with an error for an already removed Savepoint.

Known lane/order collisions are checked under the writer lock and remain
`invalid_argument`. Explicit Contract pointer races retain `contract_write_conflict`.
An otherwise unclassified storage constraint failure is `internal_error`, not
evidence of invalid caller input. Public errors contain neither SQL nor the raw
SQLite exception. This does not change the normal CLI's outer rollback, gates,
ownership rules or schema, and adds no automatic retry.

### Session Ownership And Recovery

The CLI reads and validates canonical UUID `CODEX_THREAD_ID` once per invocation
and passes that caller through services. It never falls back to `CODEX_SESSION_ID`,
which may be shared by parent and reviewer. There is no session flag, registration
command, manual ID comparison or role declaration. Missing/malformed identity
allows reads, help, setup and existing explicit configuration, but acquisition,
owner-only writes and completion fail `session_identity_required`. IDs are not
credentials and do not defend against direct DB/environment tampering.

`in_progress` and `review_pending` together occupy one session/project slot.
The status names and owner/completion-owner projection remain distinct.
Start of ready work creates an execution and advances its owner generation.
Pause/block releases the slot; resume to in_progress reuses the execution,
acquires the caller and advances generation. Paused work requires isolated
resume before other updates. Blocked work, whether previously started or not,
keeps existing non-executing organization permissions: reason/metadata edits,
return to ready and cancellation do not acquire a slot or require resume.
Existing status, lane, evidence and completion gates still apply, and a writer
rejects a basis made stale by concurrent acquisition. Returning to ready or
cancelling ends that execution and clears its current link, while preserving
history. That execution-ending transition records the automatically identified
caller but acquires no slot. A later start, including through another blocked
state, or the existing exact reopen of done, creates a new execution.

Entry into `review_pending` requires the caller's existing in-progress execution.
It retains the slot and that caller as completion owner at the same
execution/generation. Direct entry from ready/blocked/cancelled/paused or initial
single/batch registration is rejected; a free slot does not make it valid.
Repeating known review_pending is an owner-only no-op. A Contract revision or
other return of A to in_progress retains the same Task's slot and execution;
its existing owner-generation check and increment still apply. Two simultaneous starts
cannot claim one Task or one caller slot. A second active Task fails
`session_task_in_progress`; a different owner fails `task_not_owned`.

Schema-26 Setup preserves existing multiple held Tasks, owners, statuses and
history without selecting a winner. Such legacy overlap remains readable and
can be reduced by ordinary authorized completion/release or explicit reasoned
pause recovery. It never permits acquiring another Task. Returning a legacy
pending Task to in_progress requires the other held Tasks to release first;
the complete mutation rolls back on conflict. Unstarted organization, reads,
other sessions/projects and independent reviewer participation remain unaffected.
No operation silently pauses, cancels or reassigns another Task.
Schema 32 indexes that same combined actor/project and held-state predicate
without changing acquisition or release semantics. Its non-unique lookup
index preserves legacy overlap and the existing atomic guards; unrelated
inactive holdings, actors or projects are not candidates for a slot conflict.

Explicit cross-session recovery is exactly a status edit from active/review-pending
to paused with a nonempty pause reason and a valid caller. It may not include
metadata, note, Contract, evidence or completion inputs. It records the recovery
actor/reason and advances owner generation, then ordinary isolated resume acquires
ownership. No expiration, silent takeover or guessed legacy owner exists. Migration
leaves existing active/review-pending Tasks unknown; use this same recovery. A
takeover between preflight and writer rejects stale generation with
`task_ownership_changed`, even if the same caller later reacquires the Task.

The guard applies to all Task-scoped writes: active registration/batches, edits,
notes, Contracts, checkpoints, Effort bookkeeping, local handoff mutations, Runner
Plan publication, target/restart, Verification/Review Receipts, results and Findings,
and both completion forms. Existing done locks and handoff outbox rules remain.
Review registration and Finding insertion into a reviewer's own bound Receipt
have the narrow [schema-25 reviewer exception](review-completion-specification.md#reviewer-session-binding).
Unbound legacy forwarding still requires the execution owner/completion owner;
the exception grants no other owner-only mutation authority. Read-only completion
check reports ownership blockers without acquiring anything. Runner admission
checks before T1; mandatory cleanup/terminal audit for the admitted attempt still
finishes after an owner change and grants no new launch or Task mutation.

Every public Task record in list/current/next/show/context and write acknowledgements
has `ownership={state,owner_session_id,completion_session_id,execution_id,generation,
is_owner,is_completion_owner}`. State is `none|owned|completion_only|unknown`; IDs
are full or null. Unknown ownership or caller means null self flags; known none
means false. These fields describe authority, not process liveness. Self flags
are calculated per invocation and never saved to SQLite, Evidence or shared Viewer.
They do not invalidate otherwise valid quality evidence or change the Packet
content binding; the writer separately checks owner generation. Compact budgets
and no-partial-result failures remain unchanged.

### Structured Task Registration

`task add --from-stdin` registers one already-approved, caller-finalized Task
set. It is an input mode of the existing leaf, not a splitter, authority
resolver, implementation-start permission, or new normal-loop step. Individual
Task/Contract options cannot accompany this mode; the combination is rejected
before state access. Single-Task flags and defaults remain valid; the result
uses the exact same-response references below for duplicated bodies.

Stdin is one UTF-8 JSON object, at most 262,144 bytes, with exactly required
`version=1`, `common` (object), and `tasks` (array of 1 through 64 objects).
Unknown/duplicate keys, BOM, invalid UTF-8, non-finite/fractional numbers,
surrogates, and wrong JSON types are rejected without retaining input bytes.

Each item requires its own `title` and `contract`. `contract` is either `null`
(revision zero), or an object with required `scope` and `acceptance` and optional
`constraints` and `authority_ref`. Common Contract values are limited to those
last two optional fields and never activate a null Contract or supply scope or
acceptance. `contract_change_reason`, IDs, timestamps, and target/evidence fields
are not inputs. Initial Contract status/content/authority rules remain unchanged.

Common and per-item Task fields are `description`, `kind`, `lane`, `lane_order`,
`priority`, `status`, `blocked_reason`, `review_tier`, `verification`,
`verification_not_required_reason`, and `tags`.
Only per-item input permits `title`. The optional `common.contract` is an
object containing only `constraints` and/or `authority_ref`. Per-item explicit
values override common values, including empty text; missing values otherwise
use existing single-add defaults. The LLM must explicitly select each effective
`review_tier`, individually or in `common`; the batch does not infer it.
Integers are JSON integers, not booleans or strings; `lane_order` also permits
null for the existing automatic-order behavior. Other scalar inputs are
strings and use existing privacy, bounds, normalization, and enum checks.
Common values are checked even when overridden or unused. Effective Task and
Contract combinations undergo the existing validators and sequential guards.

Registration is all-or-nothing in input order under one writer transaction,
including Task, Contract, authority snapshot, event, and Effort bookkeeping.
Success `data.tasks` contains one entry per input with zero-based `input_index`,
the existing `task` and `event`, and `contract_write` only when recorded.
Handled batch input/storage failures return `data.tasks=[]`; pre-dispatch parse
and read-only rejection retain the ordinary error envelope. No successful
subset from this invocation survives a rollback; previously registered Tasks
are never removed. Post-commit maintenance runs once for the whole mutation.

After either single or batch registration commits and closes its writer,
[work folder preparation](#registration-work-folders) runs once. Then one
read-only context preparation uses ordinary operation-local state admission and the
existing fixed `task context` composition. Success adds exactly one
`data.context_preparation={status:"ready",context:<task.context data>,errors:[]}`,
not one copy per batch item. Component warnings appear once in the outer warnings.
After both validated observations are available, the registration projection
compares every writer-returned Task field, including nested scalar types, with
the selected Task's corresponding fields. Only an exact match replaces that
registration `task` with `{task_id,task_ref}`. The JSON Pointer `task_ref` is
`/data/context_preparation/context/selected/task`; additional show-only fields
at that destination describe the read, not an expanded writer observation.
An exact registration event match at precisely one selected `events` index
similarly becomes `{task_event_id,event_ref}`, pointing to that same-response
event. Task and event comparisons are independent. IDs alone never imply
equality; missing, changed or ambiguous bodies remain in full. Batch input
indices and Contract recording results are retained. The selected context
remains complete and unchanged. Text identifies the registered ID and matching
selected details once; different registration observations remain explicit.
No comparison, reconstruction or extra read is required of the LLM consumer.
Selection, held-work recall, complete Contract/checkpoint/gates, validation,
privacy and live Runner read-release behavior are unchanged. The new Task is
not necessarily selected. Use this actual context without a separate context
call for the same information. Registration inputs and returned IDs never grant
start permission. This is a post-registration read, not a snapshot atomic with
the write or subsequent bounded maintenance; concurrent changes remain possible.

If preparation fails, registration still returns `ok=true`, exit zero, its
complete committed registration results, and
`context_preparation={status:"failed",context:null,errors:[<sanitized errors>]}`.
There is no partial context or component warning. This is not successful absence
of work: retry only the ordinary read-only `task context` after addressing the
read failure, never registration. Text output states this distinction too.
Registration failure does not attempt preparation or add this success field.
Unknown post-commit exceptions use a fixed sanitized `internal_error` message.
No automatic retry, new option, permission, gate, or persistence is introduced.
Output comparisons include the replaced add-plus-context envelopes and normal
flow, not add alone; the complete working context is not truncated to save bytes.

A confirmed rollback permits resubmitting the corrected explicit set. There is
no idempotency ledger or automatic retry: a lost response does not prove
rollback. Inspect the exact registered set through existing reads before any
further write and add only a remainder proven missing under current authority.
Never blindly replay, delete successful Tasks, or rerun splitting. Existing
partial-add recovery still applies to a sequence of separate single-add calls.

<a id="registration-work-folders"></a>

#### Registration Work Folders

Authorized single and batch registration includes one bounded directory
operation after commit. For exactly the IDs returned by this writer, in
input order and regardless of initial status, create only missing directories
under the existing project `task-work/` root. Apply the [Task work folder
mapping and safeguards](setup-state-specification.md#task-work-folders)
including physical identity, Git exclusion and tracking checks. Only explicit
Setup may prepare the root or fill gaps for prior Tasks. A failed registration
performs no folder work.

Success includes one `data.task_folders` report in the Setup shape. Text shows
each path and outcome and gives the reason and Setup remedy on failure.
If the checked root is missing, report `incomplete`, root status `missing`,
error `folder_unavailable` and all rows `not_checked`. If the project identity
or folder service is unavailable, use the same result with root status
`not_checked`. Preserve known partial outcomes. Folder and context preparation
are independent. Neither changes the successful registration, exit status
or the other result. Correct the cause and run explicit Setup for missing
folders. Never register the same Tasks again to recover.

Public `task show` (including audit) and an explicit successful
`task edit --status in_progress` return the Task's project-relative
`data.task_folder_path` and show it in text. Both ordinary and embedded
`task context` report the selected Task's own path in its detail, even
when it differs from every registered Task. Absent selection stays null.
These projections derive the path from the validated ID without looking up
or creating directories. They confer no write permission or proof of readiness.

Use that Task's available folder for permitted working materials such as
investigation notes, comparisons and temporary verification material.
Keep formal outputs, evidence and review originals in their designated
locations. No automatic filing, relocation, deletion, sharing or monitoring
of existing materials is authorized.

### Verification Declaration

Task verification has three structural states: `unspecified`, `required`, and
`not_required`. Nonempty-after-trimming `verification` declares `required`;
otherwise a nonempty `verification_not_required_reason` declares `not_required`;
with neither it is `unspecified`. Both nonempty values are invalid. No title,
acceptance, Contract prose, keyword or prior result supplies this declaration.
Unspecified Tasks, including revision zero, may be registered and worked on but
cannot newly complete. `--verification-complete` never replaces the declaration.

The existing single add/edit operations accept `--verification-not-required
<reason>` as the reason field. A supplied reason must be nonempty, sanitized and
at most 1,000 characters; it is a trusted-caller justification, not a machine
proof that verification is unnecessary. Supplying `--verification` in an edit
clears the old reason; supplying a reason clears old verification text. Supplying
both nonempty inputs is rejected. Explicit empty/whitespace verification resets
the declaration to unspecified. Omission on edit preserves it.

Batch common/item inputs accept `verification_not_required_reason`. An item
that supplies either declaration field replaces the common declaration pair;
otherwise it inherits that pair. Common fields are still validated even when
overridden. Whole-batch input and write atomicity are unchanged. Normal Task
JSON exposes the reason and derived `verification_requirement`, without an extra
read or new command. The declaration is not inferred from the compact output.

Changes to either verification text or the not-required reason invalidate the
current target, generation, completion evidence and reviews by the existing
verification-edit rule. Old evidence is retained as history. Prior blank Tasks
remain unspecified, including after a prior done Task is explicitly reopened;
their old completion history is not retroactively reclassified.

#### Approved Verification Procedure

A Task with a positive Contract revision and required verification may record
the approved executable procedure in its existing registration or edit.
`task add --from-stdin` accepts `verification_procedure` in the individual Task
item. `task edit --verification-procedure-from-stdin` accepts the same bounded
JSON value, alone or with a verification declaration. Existing rules for an
explicit Runner Plan action and Contract-only revisions still apply.

`{"kind":"inline","draft":...}` admits one closed Runner Plan Draft.
`{"kind":"shared","path":"...","digest":"sha256:..."}` selects a bounded,
regular committed JSON document from the governed repository's HEAD when the
Task records the procedure. Its exact fields are `version: 1`, `criteria` (one
through 64 unique verification criterion digests), and `draft`. Its bytes
must match the explicitly supplied digest and its scope must include this
Task's exact verification criterion. The resolved validated steps and scoped
reference are retained with the Task's Contract revision and criterion.
Authorizing the procedure records its declared scope; it implies no Runner
trust, Plan publication, or execution. Changing or clearing verification or
revising the Contract invalidates the old procedure. Changing the approved
procedure after target capture requires a fresh target and evidence. A Task with legacy
prose may continue to use manual verification until its procedure is confirmed.

### Task Contract

The optional Task Contract copies already-explicit authority and adds no
question or heuristic. Revision 1 is allowed only when scope and acceptance
are explicit in the current user instruction, approved execution plan or
execution-unit set, or explicit registration input. Supplying any of
`--contract-scope`, `--contract-acceptance`, `--contract-constraints`,
`--contract-authority-ref`, or `--contract-change-reason` supplies the group;
partial explicit input fails `invalid_argument`.

Revision 1 may be created on add with status ready, in-progress, blocked, or
review-pending, or in one revision-0 transition from ready/blocked to
in-progress. The edit boundary additionally requires empty completion
evidence, target, and generation, and cannot share note, metadata, review-tier,
completion, or confirmation input. Paused/review-pending/done/cancelled Tasks
cannot activate revision 1. Omitted Contract input leaves revision 0 without
making acceptance optional or prompting for fields.

A Contract stores scope and acceptance (each at most 4,000 characters),
optional constraints (2,000), optional initial stable authority reference
(500), and for later revisions a reason (1,000) and timestamp. Purpose remains
in title/description. Text normalizes line endings to LF and outer whitespace;
internal content is preserved.

Selected stored Contract reads validate the full row before projection:
identifiers and text retain their required storage types, revision is a positive
bounded integer, and creation time is canonical UTC. An authority-content digest
does not validate metadata outside its encoding. Invalid selected metadata is
rejected without scanning unrelated Contract history.

Later semantic revision is Contract-only, allowed while ready, in-progress,
paused, blocked, or review-pending, and requires at least one changed content
field, a nonempty stable authority reference, and reason. User authority may
use `user_instruction:<task-id>:<next-revision>`; governing authority uses a
repository-relative path plus known revision/hash. Neither stores prompt/body.
A current Task output cannot authorize expansion of that same Task.
Out-of-scope hardening is handed off.

The `task edit` help and installed Contract-revision procedure distinguish the
four required later semantic options from initial activation and exact replay.
Missing scope/acceptance or later authority/reason diagnostics name the required
CLI options using fixed guidance; forbidden companion edits explain that other
edits must run separately, retaining their existing error codes. For a sequence
of edits, the agent confirms each successful result before the next dependent
operation. A failed Contract edit does not undo a successful Tier change: retain
that state and correct only the failed edit. An unknown result requires public
state inspection before retry; ordinary success adds no read or approval step.

An exact canonical content replay is a successful write-free no-op even if
authority/change labels are omitted or relabeled after their privacy/size
validation. It returns `recorded=false`, current revision, `event=null`, and
`changed_fields=[]`. Same-content concurrency produces one row plus one
replay. Different valid semantic writes serialize; pointer races fail
`contract_write_conflict`.

On later revision, omitted constraints preserve the current value and an
explicit empty value clears it. The exact
`user_instruction:<task-id>:<revision>` form is validated mechanically.
Semantic change accepts only the locked next revision placeholder; exact replay
may accept an older same-Task positive placeholder. A caller-supplied authority
label never creates a revision when Contract content did not change. Omission
may therefore carry forward byte-identical constraints already validated by
the [stored legacy counter compatibility path](specification.md#privacy-safety-and-stable-errors)
as immutable lineage. This path preserves bounded positive canonical integer
`dispatch_authorization` counters in stored text; it does not validate
caller-supplied legacy vocabulary or grant new authority. Any explicitly
supplied constraints use the normal strict input guard.

A semantic revision appends immutable history, advances the pointer, clears
completion evidence, preserves generation 0 if review never began or otherwise
clears target and advances generation, moves review-pending to in-progress,
updates time, and appends `contract_revised` atomically. Fresh gates are
required. Done must reopen; cancelled rejects.

`task show` and `task context.selected` expose the full `contract` object: revision, scope,
acceptance, constraints, authority reference, change reason, and creation time.
Revision 0 uses empty strings and null time. Compact/list/current/next/Viewer
omit Contract text.

The [Review Packet](review-completion-specification.md#review-packet) also
carries the already-read `authority_ref` unchanged as a context hint. A stored
identifier is not approval or a guarantee about its referent; an empty or opaque
identifier does not imply a filesystem path.

### Handoff Outbox

The four public outbox operations use
[operation-local admission](database-specification.md#operation-local-admission).
Record, including exact replay, validates its selected source Task and current
Contract and requires fresh mutation authority. List/show validate every
returned Handoff's full stored privacy/state matrix and source Task/project
identity; displaying a retained
source reference does not consume its Task review or Contract history.
Withdraw validates the selected Handoff and its source's current ownership
and mutation authority before checking delivery/claim restrictions. These
operations do not certify unrelated Task histories. Structural, project,
binding, FK enforcement and selected-reference checks remain required,
including fresh writer checks. Whole-store physical/FK audits follow the
explicit-audit boundary linked above.

For every discovery, classify once:

1. Keep it in the Task when resolution is within accepted scope and current
   authority.
2. Block the affected Task when an unmet condition prevents acceptance and no
   safe authorized resolution remains.
3. Otherwise run the same `handoff record` command immediately and continue.

Safety is orthogonal: report credible risk promptly, block only unsafe affected
work, and continue other safe ready lanes. Pending handoffs never expand or
block source acceptance.

`handoff record` first commits one local sanitized record regardless of Issue
adapter presence. States are only `pending_handoff`, `handed_off`, and
`handoff_withdrawn_by_user`; allowed transitions are pending to either terminal
state. Withdrawal means the user handled/withdrew undelivered work, not Issue
resolution, and is forbidden after any delivery claim.

The outbox stores source Task/Contract revision, bounded summary/rationale,
optional occurrence ID, stable idempotency identity, state, bounded delivery
bookkeeping, and timestamps. It stores no Issue priority/lifecycle/triage,
semantic duplicate decision, `resulting_task_id`, threat model, raw
output/review, secret, stack trace, or diff. Public records never expose an
internal `claim_token`.

Exact source/canonical-payload replay returns the same record. A separate
occurrence requires an explicit stable ID; omission is canonical empty.
Invalid/empty explicit/over-200 occurrence ID is
`handoff_occurrence_invalid`. Summary and rationale are at most 1,000
characters.

Local commit is the success boundary. It may retry one complete fresh
transaction after transient SQLite failure and may replace rejected content
once with a shorter sanitized abstraction. Persistent failure returns
`handoff_not_persisted`, never claims durability, and stops the current unit
until persistence or explicit acceptance of forgetting risk. Delivery absence
or failure after local commit leaves pending and source work continues; enabled
delivery failure adds warning `handoff_delivery_pending` with action
`continue`.

Public leaves are record/list/show/withdraw; base Skill has no dead sync
command. List defaults to pending, oldest `created_at, handoff_id`, limit 20,
maximum 100, and returns exact `total_matching` from the same read snapshot.
Compact rows contain only `handoff_id`, `source_task_id`,
`source_contract_revision`, `summary`, `state`, `created_at`, and
`updated_at`. Full public records never expose internal claim tokens and are
revalidated before output. `task show.handoff_summary` contains exact counts
for all three states.
Successful withdrawal reports
`changed_fields=["state","withdraw_reason","withdrawn_at"]`.

Adapter delivery is not implemented and remains disabled until a separately
approved versioned local Issue intake exists. Doctor therefore reports the
local pending count with adapter/due false. Task Skill never opens an Issue
database, shells, uses a URL/network/GitHub, imports, reconciles, prioritizes,
or mutates Issue lifecycle. Any later adapter must preserve the same local
record command and source-task non-blocking boundary.

### Effort Advisory

The optional project-scoped profile exists only at
`config/effort-advisory.json`; only explicit
[Setup selection](setup-state-specification.md#optional-feature-selection) may
create it or toggle enabled while preserving thresholds. Strict
profile v1 requires `profile="informational-v1"` and Boolean `enabled`.
Optional nonnegative integer thresholds are limited to `changed_files`,
`changed_lines`, `changed_modules`, `contract_revisions`, and `handoffs`, and
exceed only when measurement is greater than the threshold. Unknown/duplicate
keys or invalid values disable the profile with a bounded diagnostic.

`task effort <task-id>` reports those five deterministic metrics when covered.
Git measurement is read-only; Contract/handoff counts use structured DB data.
Missing coverage or dirty/uncertain/non-Git endpoints and overlapping active
work produce `unknown`, never inference. Optional basis capture on the first
in-progress write is best-effort and never blocks start. An absent/disabled
profile performs no Git work; disabling after a prior basis may retain only
hidden activity counters. Best-effort advisory handling applies only while
the owning transaction survives: a whole-transaction storage abort fails the
Task operation and retains its original cause.

The basis captures project/subject activity generations and
`other_active_at_capture`; later attribution is exclusive only when both
endpoints and generation bridge remain reliable. A bounded observation failure
may report `activity_generation_uncertain`. These fields are advisory
bookkeeping, never Task authority or a completion gate.

## Optional Ordinary-Task Preapproval

Preapproval has exactly two classes: ordinary records already authorized by the
user/project, and operations that retain their existing authorization rules.
It does not establish intent, authorize unsolicited Task creation, reinterpret
a Contract, or waive ownership, ordering, verification, review or completion.
An optional project-local Codex `PermissionRequest` hook may admit only the
first class. It makes no Task record, new normal-loop call, LLM classification
step or per-Task approval record. Absence of host activation changes nothing.

The first-position `--records-only` option restricts existing `taskgov.py` and
`review_handoff.py` invocations before state access. It requires one explicit
`--repo` and exact option names; duplicate singleton options, abbreviations,
unknown arguments and excluded combinations fail `record_operation_not_allowed`.
The taskgov failure uses its existing parse error envelope and exit 2; the
helper uses its sanitized failure envelope and nonzero exit. This option grants
no host permission by itself and never weakens an ordinary validator.

Admitted operations are existing read/selection/diagnosis, explicit Task
registration (including its initial Contract and [new Task folders](#registration-work-folders),
individual or structured stdin),
ordinary state/reason/note updates, checkpoints, local Handoff recording and
reads, target/Packet preparation without Runner execution, Verification/Review
Receipt and Finding registration/resolution, and ordinary `task complete`.
Their existing bounded post-commit maintenance, including the short asynchronous
backup opportunity publication, is included. Task edit admits
only `--status`, `--blocked-reason`, `--pause-reason`, and `--add-note`, besides
common options; status is ready, in_progress, review_pending, paused or blocked.
Other edits, including purpose/metadata, existing-Task initial or revised
Contract, quality declaration/tier, Runner Plan, cancellation, reopen and the
legacy edit-to-done form retain the ordinary route. New registration may state
its already-approved initial quality/Contract; that is not an existing-Task edit.

Setup, trust/permission/configuration changes, Git writes, external operations,
Handoff withdrawal and explicit approval overrides (external-revision approval,
Tier-2 self-review approval) remain outside preapproval. `task complete` records
completion using existing evidence; it does not create a commit. Helper
`prepare-finalization`, `finalize`, and review-wait controls retain their existing
route, including MCP approvals, reservations, notifications and automatic commit.
Preapproval cannot be used to change the existing integrated/manual route choice.

Restricted target setting still resolves current Runner eligibility. If it
would take the Runner route, it fails `runner_execution_requires_authorization`
before target, attempt, cleanup, lock or launch writes. It does not silently
substitute manual evidence or change a Plan. That definite no-write result may
continue through the same existing operation without the restriction only when
its execution is already authorized under project/host rules. Other failed or
unknown outcomes retain ordinary recovery, with no blind retry. Manual target
and Receipt preparation use their existing routes. Restricted helper preparation
propagates isolation/restriction to its source child and generated read/save/
submit/material commands; the helper preserves ordinary full-batch validation.

The hook checks the complete literal command, fixed absolute Python/package/
project, single repository argument, and pinned package revision. Only the
configured PowerShell or POSIX literal invocation is recognized, with isolated
Python `-I -S -B`; arbitrary interpreter options, other scripts/projects, shell
expansion, chaining, redirection and unrecognized syntax decline to decide.
The existing fixed UTF-8 literal stdin transports are supported. Package
reference reads through the fixed `read_reference.py` are also eligible.
No blanket interpreter, script-directory, `task edit` or command-prefix allow
rule is provided. Unknown input, policy/package drift or inspection failure
returns `{}` to preserve the existing host approval flow, never an implicit allow.

`scripts/task_preapproval.py propose` produces a preserving `hooks.json`
candidate on stdout, incorporating an explicitly supplied existing hooks file.
It writes no configuration and enables/trusts nothing. Applying it requires
explicit approval for the concrete project `.codex/hooks.json` change; existing
user/managed/inline config and other hooks remain untouched. Project-layer trust,
hook-definition trust, enabled hooks, compatible host support and restart/load
are host prerequisites. A fixed bootstrap embedded in the reviewed definition
checks policy code before importing it; the policy then checks the complete
manifest and shipped files. The pinned bootstrap and restricted entry points
compile package modules from source, never bytecode or native-extension substitutes.
Each module retains its fixed shipped source origin; a same-named directory
cannot substitute a new package initializer before validation.
Existing physical `__pycache__` bytecode is inert and is not deleted; unlisted
non-cache import artifacts decline to decide. A changed package requires a newly reviewed proposal,
not automatic permission refresh. This is trusted-local drift detection, not an
execution lease against hostile concurrent code replacement. Managed restrictions
and other denying hooks remain controlling.

The host behavior is based on the official [PermissionRequest contract](https://learn.chatgpt.com/docs/hooks#permissionrequest)
and [hook trust/configuration](https://learn.chatgpt.com/docs/hooks#review-and-trust-hooks).
Prefix-only [command rules](https://learn.chatgpt.com/docs/agent-configuration/rules)
cannot distinguish arbitrary trailing Task arguments. Fixtures and candidate
validation prove their bounded contracts, not live Guardian reduction. Report
actual host activation/results separately; no token, billing or savings claim
follows from examples, local timing or `project_root_uninspectable` alone.

Normal use retains the configured absolute Python/package/project, shell,
isolated `-I -S -B` flags and `--records-only` from introduction or handoff,
without rereading the full hooks file, bootstrap or approval guide. Generated
restricted continuations are reused unchanged. Introduction/update guidance
passes these already-known inputs and the separately observed host activation
outcome onward; this requires no new configuration store or per-Task record.

For a session missing that information, the optional read-only
`scripts/task_preapproval.py invocation --repo <project> --existing-hooks <file>`
returns only `python`, `package`, `repo`, `shell`, `python_flags`, `records_only`,
`task_context_command`, `handoff_prefix`, and `host_activation="not_checked"`.
An available Python 3.12+ can run the reader; the returned interpreter is the
configured one. The output describes one current generated definition, not host
trust, loading, permission or execution evidence. It requires an unambiguous
exact match to the current package's proposal and pins, never executes hook
code or the returned invocation, and makes no state/configuration/trust writes.
Missing, stale, ambiguous, invalid or uninspectable input yields only
`{"error":"preapproval_invocation_unavailable"}` with exit 1. It preserves the
existing approval route; neither success nor failure authorizes setup, re-trust
or blind retry. Full hook inspection belongs to introduction, update or explicit
diagnosis. Existing known information needs no retrieval command or question,
and `propose` retains its preserving candidate-only output.

## Reduced Loop Discipline

<a id="reduced-loop-discipline"></a>
<a id="approved-post-mvp-extension-tg-m16-reduced-loop-discipline-trial"></a>

The nonempty deterministic `exceeded` list is the sole predicate that changes
an enabled valid result's `data.suggested_action` and matching threshold-warning
action from `continue` to `reconcile_scope`. Absent, disabled, invalid,
unknown-only, and non-exceeded observations continue. The warning remains
`effort_advisory_threshold_exceeded`, key
`effort_advisory.threshold_exceeded.v1`, and message
`One or more configured effort thresholds were exceeded.` Any number of
exceeded metrics creates at most one session-local episode.

The signal is non-blocking. It never asks the user, writes a handoff, changes
Task status, Contract, acceptance, review tier/evidence, completion evidence,
pauses, blocks, or fails a Task. It adds no second observation, command, or
green-path judgment.

Reconciliation guidance is session-local. Without new evidence, after two
materially equivalent failed repair attempts the agent must not execute a
third equivalent repair. Command spelling, working directory, wrapper, Task
label, or execution-unit label alone is not new evidence. A safe diagnostic or
genuinely different repair is new only when it can materially change the
causal hypothesis, authorized repair, or expected outcome.

Never weaken a test merely to pass. A test may change only when current
authority shows it is wrong; a Task Contract or acceptance change still needs
later explicit authority. A failing test alone proves neither scope nor
authority. Work inside accepted scope/current authority remains in the Task;
out-of-scope work is handed off; a blocker is recorded only after safe
authorized work is exhausted; paused is reserved for temporary interruption;
unrelated safe ready lanes continue and remaining decisions are batched.

Review repair changing material, Contract or conditions requires a fresh target
and fresh current-generation review. Unchanged-basis supplementation or actual
judgment reassessment instead follows the existing
[conditional review continuation](review-completion-specification.md#conditional-review-continuation),
including its admission, original-reviewer and explicitly linked Finding
resolution requirements. PASS alone never resolves a Finding; unresolved
blockers still prevent completion. A result that remains blocking counts as one unsuccessful remediation
cycle. Without new evidence, two materially equivalent unsuccessful review
cycles prohibit a third equivalent cycle. Completion still requires qualifying
fresh PASS receipts; unrelated safe lanes continue.

No attempt counter, persisted latch, semantic-failure parser, automatic
Task/Contract/status/handoff mutation, mandatory checkpoint, project test
strategy, instruction-chain adoption, or workflow engine is added. Setup
creates no bootstrap Task and edits no consuming-project instruction.

## Typed Checkpoint

<a id="typed-checkpoint"></a>

`task checkpoint <task-id>` requires summary and next action and accepts up to
eight unresolved risks. UTF-8 limits are 1,024 for summary, 1,024 for next
action, 512 per risk, 4,096 combined risks, and 6,144 total caller payload.
One append-only row stores only that content, Task/project, Contract revision,
and time. The same transaction adds event type `checkpoint_recorded` with
fixed summary `Checkpoint recorded`, does not copy content into the event, and
does not update `tasks.updated_at`.

Exact replay against the latest same-Contract checkpoint is write-free with
`replayed=true`. Done is immutable. Checkpoints are optional, never automatic,
and change no status, scope, acceptance, selection, review, evidence, or gate.
`task show`, `task context.selected`, and default current expose only the latest object.

The stored-summary read path alone retains bounded compatibility for the
already-recorded numeric `dispatch_authorization` JSON counter and returns the
original summary unchanged, under the
[stored legacy counter privacy contract](specification.md#privacy-safety-and-stable-errors).
New checkpoint input uses the normal strict guard, and the compatibility read
neither records nor authorizes an external operation.

Command data is exactly `checkpoint`, `created`, `replayed`, and `event`.
Checkpoint keys are `checkpoint_id`, `task_id`, `contract_revision`,
`summary`, `next_action`, `unresolved_risks`, and `created_at`. New event
output contains only ID, type, and time; replay event is null. Text is
`Checkpoint <checkpoint_id>: recorded|replayed for task <task_id>\n`.
The stored checkpoint Contract revision must be an exact SQLite INTEGER from
zero through the signed 64-bit maximum. Reads reject other storage classes
before projection without coercing or rewriting the value; current, show, and
context retain the existing fixed stored-checkpoint error.

## Task Decomposition And Registration

<a id="task-decomposition-and-registration"></a>
<a id="current-m25-select-split-merge-register-contract"></a>

Task registration and scope changes apply to two explicit
user-authority events: an instruction to register or taskize already-authorized
work, and an explicit scope addition to an `in_progress` or `review_pending`
Task. This contract is implemented only in current Skill and task-workflow
guidance. Discovery, a test failure, an Effort result, task size, or model
preference does not create either event. Newly established concrete evidence
may justify a write-free [boundary reassessment proposal](#boundary-reassessment)
within the same request, without creating mutation authority.

### Candidate-First Split And One Global Merge

The Skill instruction layer first fixes one authority envelope containing the
complete authorized outcome, its permission boundary, any binding order, and
any explicit Contract or Review Tier mapping. It then performs one flat
candidate-first Split at responsibility boundaries with a concrete need or
benefit for separate completion. Such completion changes an actual approval,
use, or handoff decision, allows one outcome to finish while another is held,
or releases a foundation needed by already-authorized downstream work. A
provisional candidate states its bounded responsibility, authorized inputs and
outputs, and concrete coupling to other work. A candidate that cannot stand
alone is input to the one global Merge, not rejected before Merge.

After that Merge, each final slice must:

- own one bounded final responsibility with its authorized consumed inputs and
  produced outputs;
- leave the repository in a correct state when completed after its represented
  predecessors;
- have independent acceptance, verification and review whose result is locally
  attributable to that responsibility, including its normal, failure and recovery paths;
- use the existing sequential/optional lane and order model; and
- be resumable by a fresh agent from its Task Contract, routed authority, and
  declared predecessor outputs without relying on prior chat or a hidden
  worksheet.

A foundation need not deliver standalone user value. A stable interface,
correct intermediate state, independent acceptance/gates and handoff to another
owner can justify separate completion for already-approved later work, including
within the same request. An external consumer team is not required; an imagined
future consumer does not justify separate completion. Independent implementation
or inspection, different files, modules, feature names, tests, or work phases
do not alone justify separate Tasks. Nor do file/line counts, estimated effort,
duration, or risk wording. Shared files, tests, commands, or fixtures alone
neither require nor prevent separate slices.

The flat candidates must conserve the authority envelope exactly: their scope
union is complete and non-overlapping, their permission union preserves the
complete explicitly authorized permission envelope without omission, no group
exceeds that original boundary, and their ordering adds no unapproved outcome.
The instruction layer then performs one global Merge pass over the complete
flat set. Merge fragments into their concrete consumer or acceptance owner,
and combine internal work on the same outcome when separate completion changes
no decision or use and mainly repeats verification, review, and completion
gates. A fragment cannot leave a correct repository state, carry attributable
local gates, or own the complete inseparable responsibility. Concretely coupled
work forms transitive groups in that same pass, which may merge several disjoint
groups at once. Do not cross explicit approval, order, or acceptance boundaries.
Keep separate responsibilities when combining them would make acceptance
conditions hard to map to the relevant changes and checks. Every resulting
group retains the gates required for its entire scope. Ambiguous ownership uses
the [registration fallback](#explicit-registration-and-contract-population)
rather than an arbitrary Merge.

Implementation completion is distinct from production activation. An inactive
intermediate state may be correct and independently complete; activation must
still wait for all required units and final integration verification and review.
One shared activation does not itself require one implementation Task. Each
unit's gates and the final integration gates remain required, and neither
substitutes for the other. No partial responsibility is marked done by renaming
its unfinished normal, failure or recovery work as a later Task.

The merged set is final for that evidence and explicit event. It is not Split
again or optimized through another Merge on the same facts. Newly established
evidence uses [boundary reassessment](#boundary-reassessment) before any authorized
repartition; it is not recursive classification. Neither one
Task nor the fewest Tasks is a target. The criteria add no scorecard, token
estimate, split-reason output or record, or new confirmation step. If a valid
flat set cannot be formed, the registration and grouped-question fallbacks
in [registration](#explicit-registration-and-contract-population) apply instead of inventing another boundary. A reply, clarification,
paraphrase, or answer about the same taskization or scope-addition outcome stays
in the same event; only materially changed authority for scope, order, or
permission starts a new event.

### Boundary Reassessment

During authorized investigation or implementation, new concrete evidence about
dependencies, persistence/recovery boundaries, or inability to attribute
acceptance to changes and verification may establish that an existing Task
boundary is inappropriate. Even within the same request, the agent may explain
that evidence and propose a bounded alternative using the common final-slice
criteria. Distinguish this write-free proposal from registration, moving covered
scope, Contract revision and completion. Size, difficulty, effort, failure count,
model preference or an unconfirmed dependency alone is insufficient. Do not
repeat split/merge proposals on the same evidence, including reconciliation.

Applying a proposal requires explicit authority for the concrete registration,
repartition and semantic revisions involved. Already-given authority covering
those exact changes remains valid; otherwise ask for the missing decision once,
after making the proposal reviewable. The authorized event uses the same flat
pass and existing public operations, conserving the entire scope, permissions,
ordering, Review Tier floors and acceptance. Keep prior evidence as history;
semantic revisions retain ordinary target/evidence invalidation and fresh-gate
requirements. A new Task or renamed scope cannot inherit old PASS as current
evidence or hide an unfinished remainder.

While awaiting a decision, continue safe authorized work under the existing
Contract, using existing Handoff, pause and blocker conditions. A proposal adds
no automatic stop, recurring check, stored classifier, Task model, or permission.

### Explicit Registration And Contract Population

An explicit request to register or taskize work authorizes registration of
each final group through `task add`; multiple finalized groups use its
[structured input](#structured-task-registration) in one atomic registration.
Beyond the [new Task folders](#registration-work-folders) it authorizes no
implementation, target-project mutation, Git write, network operation, external delivery, or
permission expansion. Each non-zero Contract copies only scope, acceptance,
constraints, and authority reference that the governing sources or user
instruction state explicitly. It never infers acceptance or permissions merely
to make a split look complete.

When registration and immediate implementation are both already authorized,
the instruction layer uses the existing initial `in_progress` value for work
that can start under existing selection and predecessor order. It must not use
that value to bypass an existing active Task or an earlier ready candidate.
Otherwise it retains the appropriate initial state, normally ready. Registration
alone, successful `selection=none`, or candidate display omission supplies no
start permission or proof that no competing work exists. Paused/blocked work
alone does not prevent unrelated ready work. Use the registration response's
ready `context_preparation.context` for selection, complete Contract and current
gates; only failed preparation needs a separate `task context` recovery read.
Neither context selection nor initial status itself authorizes implementation.
This reuses the existing start decision at registration, without a new mode,
confirmation command, selection algorithm, or storage/Contract/evidence behavior.

When the authorized outcome is clear but the authority lacks the detail needed
for a truthful multi-Task Split or complete non-zero Contracts, register one
whole-outcome revision-zero Task. Revision zero records that Contract detail is
still absent; it does not prove or invent that detail. This is the normal
fallback and does not trigger one question per candidate.

There is one grouped-question boundary. Ask one question containing all and
only the missing facts when the user mandated separate boundaries that cannot
be represented truthfully, or when the outcome or permission boundary is too
unclear to register even one honest whole-outcome Task. Do not register a
partial interpretation before that answer. Missing size, implementation, path,
or test detail alone does not cross this boundary.

If several final groups are being added and the existing `task add` sequence
fails after a strict subset succeeds, stop the pass and inspect the exact
registered set through existing reads. While the same uninterrupted event still
holds the transient final set, preserve the authorized remainder and, after the
ordinary failure is resolved, add only groups proven missing. Never delete a
successful registration, duplicate one, repartition the set, widen a Contract,
or restart Select-Split-Merge.

If the transient final set is lost before recovery, do not reconstruct or rerun
it. Preserve a bounded Handoff summary when its existing limits can state
the unregistered outcome truthfully, then require current explicit authority
before any new write. If the exact remainder or permission boundary is no longer
clear, use the [grouped-question boundary](#explicit-registration-and-contract-population); a confirmed whole remainder may use
one revision-zero Task, without disturbing successful registrations.

### Review Tier And Design-First Rules

A binding authority mapping sets the minimum Review Tier for the scope it
governs. Ordinary Task registration, partitioning, or wording cannot lower that
floor; changing the mapping is an explicit governance change. With no binding
mapping, use this closed fallback:

| Scope delta | Review Tier floor |
|---|---|
| Schema or migration; JSON contract; CLI write behavior; target-project mutation; privacy or logging; Skill trigger; verification, review, or completion gate; milestone or plan acceptance; implementation-binding normative documentation | Tier 2 |
| Wholly mechanical and meaning-preserving work | Tier 0 |
| Every other bounded scope | Tier 1 |

Unknown facts, size, difficulty, duration, failure count, safety wording, or
reviewer availability never alone selects Tier 2. Each final group receives its
own applicable floor. An explicitly authorized higher Tier is allowed, but
ordinary registration input cannot lower the floor. A later integration review
never replaces that Task's required review.

When explicit authority or an implementation-binding owner requires a design
decision before an implementation Contract can be truthful, register only the
bounded design responsibility unless existing authority already states both
truthful ordered slices. Its produced decision becomes declared authority and a
consumed input only for a later explicit registration event; design-first never
invents an implementation Task. If already-authorized design and implementation
responsibilities cannot each meet the [final-slice conditions](#candidate-first-split-and-one-global-merge), the global Merge
keeps them together.

### Explicit Mid-Task Scope Addition

For one explicit addition to an `in_progress` or `review_pending` Task, first
preserve the scope and permission envelope, then apply the same completion-benefit
and Merge criteria once to the addition and its relationship to the current
responsibility:

- an addition already wholly covered by the current Contract is `keep-current`;
  it makes no Contract write and preserves the current Review Tier;
- an addition that remains in or globally Merges into the current
  responsibility has the maximum of the current Tier and every applicable
  resulting floor. When that value is higher, raise the Tier through its
  existing edit before using the existing semantic Contract-revision path; it
  never auto-lowers. Review does not advance between the two writes. A failed
  Contract write can therefore leave only unchanged scope at a conservatively
  higher Tier, never expanded scope below its floor;
- a final successor group uses the floor for its own scope, not the current
  Task's Tier. Registration requires an explicit taskization or separate-Task
  direction; otherwise present one proposal without a Task write; and
- an addition that cannot yet be placed truthfully uses the existing bounded
  Handoff path, followed by continue, pause, or block under their existing
  preconditions. Status never substitutes for preserving authorized scope.

A current-before-successor relationship must fit existing lane/order. Moving
already-covered work to a successor requires explicit repartition authority.
Contract revision retains all existing target/evidence invalidation effects;
`keep-current` retains evidence only while the ordinary exact-target rules do.
An unresolved proposal is not persisted as a new model or reconstructed from a
Handoff. The same explicit addition event never starts another Split after its
global Merge on unchanged evidence. New concrete boundary evidence without an
addition instruction uses [reassessment](#boundary-reassessment), not this write
branch; any resulting revision or scope move still requires explicit authority.

### Active Instruction-Layer Boundary

The parent directly dispatches authorized independent reviews; the optional
project MCP service owns the ten-minute check and same-parent resumption under
[Review/completion](review-completion-specification.md#host-owned-review-waiting).
The normal waiting section owns the caller protocol and its prerequisites;
Setup, failures and retained legacy controls are conditional routes. No resident
supervisor is needed. This adds no Skill trigger, taskgov call or completion
gate. Host limits, authorization and current execution rules remain controlling;
ordinary non-review waits and the independent reviewer's role do not change.
Each parent review-transport procedure links directly to normal waiting; the
older workflow bridge remains a compatible entry, not an intermediate normal
read. The bounded operating loop owns selection/ownership response handling and
the shared Tier, current-generation, Finding and independence rules. The Skill
entry and review ancestor introduction retain concise routing to that existing
loop, preserving conditions without another mandatory read or call.

Before target or Receipt preparation, that loop chooses integrated completion
for authorized supported `git_snapshot` work. Explicit manual selection,
unsupported material/environment and required Git hooks/signing retain the
parent-managed path. The choice adds no approval argument or repeat question.
The workflow's Continue After Reviews section owns caller result processing.
The Skill, waiting, MCP description and notification guidance expose its short
success condition directly: the received body matches the original Task/target
generation, shows `status=completed` with successful stages and actual Task done,
and supplies reporting facts without unresolved contradiction or action. The
parent may report directly from that body without an additional guide read,
routine state query or replay of successful work. Findings (including low and
resolved), warnings, limitations and `not_recorded` work must remain disclosed;
their presence alone does not disqualify this path or justify inventing details.
`ok=true`, review end/PASS, accepted sending, notification correlation and
`delivery.source_body=complete` alone prove neither completion nor unseen content.
Other results route conditionally to the existing result/recovery procedure,
including incomplete, unknown, failed, conflicting or action-requiring reports.
This adds no blanket reading prohibition, decision gate or command; subsequent
Task authority reads and existing review/evidence/completion gates remain required.
Unknown outcomes remain distinct from not-started stages. Workerless `finalize` remains ordinary
explicit continuation as well as recovery. Long manual completion examples and
recovery detail are conditional siblings. Task completion still requires the
existing evidence gates; review end, PASS and message acceptance are not done.

Package explanation retrieval may replace whole-reference reads or line-range
searches with `scripts/read_reference.py "references/<file>.md#<section>"`.
The supported files are the shipped workflow, CLI contracts, conditional
reconciliation, optional usage-hook, review-wait and Runner-application references. The complete
selected section and ancestor introductions are returned as UTF-8 text without truncation; applicable linked
requirements still need reading. The caller chooses the existing link, not a
new operation taxonomy. Invalid/unavailable sections return failure with no
document body, never an unrelated whole reference. This is an optional document
read replacement, not a normal-loop addition, prerequisite, state operation,
permission grant, or change to the public taskgov command inventory. Local
retrieval measurements do not establish total LLM token or elapsed-time savings.

Each independent reviewer may group already-known, mutually independent required
reads into one supported tool invocation, retaining each source, complete text,
and outcome. New dependencies are read when discovered; failures, missing text,
or transport truncation require affected-material recovery before judgment.
Individual reads remain valid when batching cannot deliver complete material.
This does not narrow required Skill/project reading, delegate common judgment,
cap reads, or add a normal-path command; AGENTS/authority reread rules remain.

Assigned independent reviewers use the self-contained generated request and
Review/completion-owned read output, not a Skill procedure or the parent
target/registration/completion subtree. Its fixed read/save operations, exact
material access, applicable format and failure instructions require no extra
normal lookup or taskgov-specific fingerprint implementation study. Unknown
model/Skill identities remain honestly unknown, not an internal version search.
The separate reviewer procedure remains fallback/reference guidance;
unknown/different roles route conditionally to existing full guidance.
Necessary authority/source/tests and failure recovery are never removed.
An assigned independent reviewer receiving the complete Packet directly instead
uses that supplied object and returns the complete original by the existing
byte/reference transport. No shared file, helper call or parent-guide read is
required for that route; absent material is reported, never reconstructed.

Normal retrieval keeps commands, required inputs and ID sources, ordering,
success/stop conditions, and applicable exception routes. Scope-addition,
registration recovery, review repair, and reopen detail can be sibling sections
outside ordinary subtrees, linked by their triggering conditions. This changes
document organization only: no extra normal-path call, search, reread, choice,
reader behavior, or gate is introduced. Compare actual reader output, including
ancestor introductions and descendants, rather than file length alone.

The registration entry retains both explicit triggers, the complete one-pass
decision and final-group conditions (also for a one-Task result), Contract and
permission rules, Tier floors, ordering, and the sole question boundary.
Fragment/foundation cases, design-first detail and command examples are direct
conditional siblings. Their applicability is visible before a registration
write; examples are optional. This placement never skips a required judgment or
adds an intermediate index, routine question, or normal read.

Operation entries distinguish single registration from structured batch input,
initial Contract creation from later semantic revision, manual Verification
Receipt input from an already structured verifier result, and shared-file review
from direct complete-byte transport. Receipt input routes link directly to shared
basis, coverage, result and recovery rules. Shared rules remain on the applicable
path; conditional input, correction and recovery detail is linked at its trigger
rather than inherited by unrelated ordinary operations. Helper preparation,
reviewer read/save and parent submission have separate detail entries. The normal
shared-file sequence uses helper response fields; direct CLI field mappings stay
with direct transport. Parent-managed registration detail belongs on the manual
completion path. Existing direct links and compact success conditions remain at
entry points; consolidation adds no intermediate index or success-path read.
Configured preapproval reuse retains its known invocation and conditional missing-
information route, without normal bootstrap or host-implementation explanation.
This is routing of existing operations, not a new taxonomy or permission decision;
Select-Split-Merge, Tier floors, exact-target review, original-result retention
and uncertain-outcome recovery retain their full force.

Select-Split-Merge decisions remain instruction-layer guidance in current
`SKILL.md` and `references/task_workflow.md`. The separately defined structured
registration mode only transports those explicit decisions. The guidance itself
adds no public command or normal Task-loop call and changes no
SQLite schema, JSON contract, Viewer field, automatic Task creation,
runtime Task splitting, parent/child or dependency model, background LLM work,
network behavior, or target-project mutation. Its grouping and tier-basis
reasoning remain session-local and are not persisted as a basis or worksheet.
Inputs and outputs use existing Contract prose only when explicit authority
supplies them; only the selected Task, Review Tier, and lane/order results use
other existing fields. In-scope discovery, test-driven cross-module failure,
and unrequested work remain governed by current rules. They grant no registration
or revision authority; only new concrete boundary evidence permits the write-free
reassessment above.

The Skill documents taskgov-specific authorization and write boundaries. The
[optional preapproval adapter](#optional-ordinary-task-preapproval) has an explicit
host-activation route, not a normal permission-guide read or repeated approval
question. Host enforcement and the separate authorization for installation,
setup, Runner Plan publication, Git, and external operations remain unchanged.
Intended staging must succeed before snapshot target capture, and the intended
commit before completion registration; a later command's success cannot replace
either result. These existing operation-order rules add no Git authority,
normal-path inspection, or restriction on intentional partial staging.
Already authorized caller operations may share one tool invocation when no
intermediate judgment is needed: stage then target, or commit then full commit
ID then completion. Each native failure stops its tail; shell success alone
does not replace the CLI JSON result or preparation/verification route. Saved
targets and commits survive downstream failure. Lost responses require existing
state inspection and tail-only recovery, not blind replay. This changes caller
round trips, not internal command counts or the runtime Git boundary.

## Stored Task Read And Privacy Contract

<a id="stored-task-read-and-privacy-contract"></a>

The [incremental Viewer contract](viewer-specification.md#conditional-incremental-projection)
selects changed Tasks during routine maintenance and all display Tasks during
rebuild. Both retain this complete consumed-row/privacy boundary; explicit
full inspection and other consumers are unchanged.

Every Task-loading operation reads the source-schema capability once and
validates each complete loaded Task row through one shared row/batch validator
before public allow-listing, compact-field omission, filtering, derived-state
use, or use as a write basis. The validator does not normalize, coerce,
truncate, repair, or rewrite stored values.

Ordinary Task adapters enter through
[operation-local admission](database-specification.md#operation-local-admission).
Their selected repositories retain the complete consumed-row and relationship
checks below. Starting or editing a Task is not a whole-project history audit;
required lane, predecessor and session-slot predicates remain unchanged.

For supported schemas through v22, exact text and nullable-text storage classes, exact SQLite
integers, stable IDs/project ownership, canonical lane/order, closed
kind/priority/status/review-tier enums, canonical timestamps, bounded
free-form privacy, and the blocker, pause, completion, current-review-target,
Contract-pointer, and completion-history cross-field matrices are validated as
one row contract. Text privacy is checked before its capacity. The validator
uses source-schema capabilities rather than per-row schema introspection and
accepts only columns valid for that supported source.
Task-row fetches share the same boundary: malformed or undecodable SQLite TEXT
and other non-busy fetch/decode faults use the fixed stored-state error before
projection, while genuine SQLite busy/locked state retains `database_busy`.

Bounded `task list`, `task current`, and `task next` operations select complete
Task rows and validate only that selected batch before filtering or projection;
they add no unrelated whole-table rescan. `task show`, Review Packet basis,
checkpoint, handoff, Effort Advisory, completion/review/verification lifecycle,
and metadata-only writes validate their selected Task row before dependent
content or mutation. Doctor, explicit full Viewer inspection, setup, migration/reentry, and
managed recovery load every Task row without a project filter and validate the
complete batch, including project ownership. A caller that
already holds a validated Task row passes it to dependent review/history
readers, avoiding per-Task schema introspection or duplicate Task reads. The
selected detail consumer may use that row only while its original read transaction
and exact Task identity are retained; this internal handoff does not weaken
standalone show or later-snapshot validation.

A current stored Task fault always fails closed with exit 2, code
`project_state_unreadable`, and message
`project state could not be read safely`. A normal command returns its existing
command-specific empty data shape, no warning, no partial projection, no
rejected bytes, and no write. Doctor uses its [component mapping](setup-state-specification.md#doctor-contract).
A routine post-commit Viewer refresh preserves the committed business result
and last-good Viewer and emits only the existing fixed
`viewer_refresh_failed` warning; setup preflight fails no-write with the fixed
stored-state error, while a failure confined to setup's later Viewer stage
remains `setup_incomplete`.

Managed recovery preserves exactly one candidate-local exception: only stored Task
`verification` privacy or source-schema capacity failure is candidate-local.
Wrong storage class, enum, cross-field matrix, another Task field's
privacy/capacity fault, or any other structural Task fault is whole-set fatal
as `project_state_unreadable`; it cannot publish a canonical database or
select an older candidate.

## Stored Contract Pointer Integrity Contract

<a id="stored-contract-pointer-integrity-contract"></a>

After the scalar stored-Task row checks pass, the same shared validation boundary performs
exactly one bounded bulk relationship read for the loaded Task IDs when the
source schema is v8 or later and the batch is nonempty. Source schemas v1-v7
have no Contract capability and perform no relationship read.

For each loaded Task, `current_contract_revision=0` requires no related
`task_contract_revisions` row. A positive pointer requires every related row
to have exact TEXT same-project/same-Task ownership and an exact positive
SQLite INTEGER revision; the pointed revision must exist and equal the latest
raw related revision. Dangling, foreign-project, nonlatest,
revision-zero-with-row, duplicate, wrong-storage-class, malformed, or
ownership-mismatched relationship state fails before Task projection,
dependent-state use, or write. Values are not coerced through `int(...)` or a
SQLite aggregate before their storage classes are checked.

The relationship read is scoped only to the already validated selected batch.
It does not query once per Task, scan an unselected Task's Contract history, or
perform a general cross-table audit. Existing Contract-content validation
remains owned by the Contract repository after this relationship boundary.
The detail consumer need not repeat a latest-revision aggregate inside that
same validated snapshot; a standalone Contract read without that relation
validation retains its own latest-pointer check.
Bounded list/current/next therefore retain their selected-row behavior, while
Doctor, Viewer, setup, migration/reentry, and managed recovery apply the check
to their existing whole-Task batch.

Every relationship fault uses the stored-Task validator's fixed exit-2
`project_state_unreadable` / `project state could not be read safely` result,
with no rejected bytes, warning, partial projection, or write. It is a
structural whole-set failure during recovery and never receives the candidate-local
verification privacy/capacity candidate-local exception. Valid revision-zero
and latest-positive states remain byte-compatible. Intentional empty review
target with positive generation and canonical stored-lane behavior are
unchanged.

## Conditional Procedure Approval

The [redesign](automatic-completion-redesign-plan.md#procedure-reuse)
separates approval of one procedure from selection of that procedure
for Runner execution. Preserve existing Task ownership and exact criterion
requirements for both inline and committed shared inputs. Shared input
keeps its source digest and allowed criteria. A changed shared file cannot
substitute different steps at execution. A declaration, approval or
selection alone never starts a process.

A change to the Contract revision, verification criterion or approved
procedure revokes earlier execution authority and requires a fresh target
and evidence after capture. This includes changing only the procedure.
Apply the following rules in the same edit transaction.

- With explicit authority to select an approved replacement, bind it to
  the new basis. With explicit detach, clear the selection, including
  any outstanding invalidation. Preserve any still valid approval.
- Otherwise a previously selected Task remains invalidated until explicit
  reselection or detach. Later edits, including a return to identical
  steps, cannot clear that state. A previously unbound Task stays unbound.

A semantic replay creates no authority. Both routes use the resulting
[selection state](runner-execution-specification.md#selecting-a-new-verification)
for fresh requests. No earlier request can use a later selection.

Use the [candidate edit inputs](runner-plan-authoring-specification.md#conditional-runner-input).
Keep the existing ownership and status rules. A completed Task must be
reopened before any selection change, including detach. A cancelled Task
allows selection-only detach. Keep initial Contract activation on an
existing revision-zero Task isolated. It cannot include procedure approval
or any selection action, including detach. A selection action can stand
alone or accompany a later semantic Contract revision or an actual change
to verification text.
Completion, reopen and evidence markers cannot accompany selection.
A criteria-only change with no action remains valid and invalidates any
selection. A selection-only change leaves the captured target and its
required evidence intact.

A retained legacy procedure requires **explicit reapproval at next use**
under the [new limits](runner-execution-specification.md#run-limits-and-results).
Identify the exact retained content, Task and basis and disclose the
resource change before approval. Reuse the saved steps without retyping
them. Recheck provenance and scope. If the original basis is stale,
require the existing explicit basis-change authorization as well.
A missing, ambiguous or changed source cannot be approved by guesswork.
Refusal or deferral keeps the stored content and prevents execution.
A former Plan-only entry cannot grant an automatic approval. No legacy
execution branch or recurring question for an unchanged approval is added.
