# Review And Completion Specification

This document owns Review Target/Receipt/Finding operations, Git snapshot
binding, Review Packets, completion evidence and eligibility, completion-cycle
history, and Verification Receipt operations delegated by the
[product specification](specification.md#review-and-completion).
Implementation structure belongs in the
[Review and completion design](review-completion-design.md).
[Evidence formats and provenance](evidence-specification.md) and
[ordinary Task state and Checkpoints](task-operation-specification.md) retain
their separate owners. Shared [CLI/output](specification.md#public-cli-and-output-contract),
[privacy and stable errors](specification.md#privacy-safety-and-stable-errors),
[SQLite operation](specification.md#sqlite-migration-and-concurrency),
[current persistence](database-specification.md#current-schema-v22-persistence-contract),
[the schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol),
and [maintenance](setup-state-specification.md#same-process-maintenance) remain with the
owners routed by the [authority index](authority.md).

## Operation-Scoped Review Admission

Review target preparation, Verification/Review/Finding writers, Packet reads,
answer collection and registration, continuation, waiting and integrated
finalization use [operation-local storage admission](database-specification.md#operation-local-admission).
Each operation validates its original native Task, required own review storage
and consumed authority, criteria, target, ownership, preparation and source
relations. Own history keeps all required generations; foreign evidence is
rejected rather than importing another Task's review history.

Fresh observations and existing locked writers repeat the applicable validation.
Synchronous consumers within one unchanged read share their selected validated
rows and immutable originals. Sharing ends at transaction/connection changes,
relevant writes, DDL (including TEMP objects), or external-effect boundaries.
Preparation admission reads the current pointer and its exact issued record;
explicit history consumers retain complete preparation-history validation.
Every source group retains its full slot inventory and source lease. A frozen
collection may supply all reviewers in one effect guard, with fresh admission
on the next guard; this does not replace original-file confirmation or native
registration/completion checks.
One synchronous selection/readback may observe the common preparation, native
Task basis/history, shared continuation transition and Git target once for
its complete bounded source group.
Each source still proves its independent issuance, policy and selection; each
distinct Packet is checked after source reads, and the complete operational
records are confirmed afterwards. Batched original readback brackets the byte
reads with fresh admission and confirms every physical original. No group
observation survives the call or authorizes a later effect. A subsequent guard,
registration, recovery or completion starts fresh; registered Receipt identity
never substitutes for current original-file confirmation. Historical report
reads retain their existing non-current mode and per-original unavailability.
Locating canonical state or reading schema/policy metadata alone is structural,
not proof of Task eligibility. A retained resolver snapshot validates its selected
Task before consuming that Task's review graph. Runner control/audit reads keep
their selected Runner-row checks and required cross-Task pending-attempt/lock
inventory; this does not authorize unrelated historical review traversal.

Current basis, actual reviewer, first adopted original, obsolete-selection
retirement, leases, ownership generations and unknown-effect recovery retain
their existing rules. No observation authorizes replay of successful registration,
Git, completion or notification. There is no public scope selector, cache,
schema, Hook, host behavior or permission change. Explicit Runner Plan authoring,
Setup, doctor, recovery and whole-project publication keep their separate
admission contracts.

<a id="review-target-receipt-and-finding-ledger"></a>

## Review Target, Receipt, And Finding Ledger

A current target is one of:

- `git_commit`: a canonical existing commit;
- `git_snapshot`: an internally captured staged snapshot;
- `diff_fingerprint`: exact `sha256:<64-lowercase-hex>`; or
- `external_revision`: a caller-approved durable external identity.

Every target set, including identical or A-to-B-to-A values, increments a
positive signed-64-bit generation. Historical receipts never reactivate.
Target setting is forbidden on done Tasks.

The optional [records-only restriction](task-operation-specification.md#optional-ordinary-task-preapproval)
rejects a Runner-eligible target before persistence or execution. It does not
change generation or substitute a different verification route. Ordinary target
setting and integrated finalization retain their existing authorization.

Task-scoped writes also obey the [session ownership boundary](task-operation-specification.md#session-ownership-and-recovery).
Target/Runner admission and Verification/Review/Finding writes recheck the
observed ownership generation under the writer. Review Receipt, structured
result and Finding insertion use the narrow schema-25
[bound-reviewer exception](#reviewer-session-binding) where applicable;
unbound legacy forwarding remains restricted to the current Task owner or
retained completion owner. An already admitted Runner still performs mandatory
cleanup and terminal audit after a handover; that continuation authorizes no new
launch or target.

`review receipt add` binds a sanitized reviewer key, independent/fallback/
not-required kind, PASS or changes-requested verdict, summary, user-approval
flag when required, and timestamps to the exact current target/generation.
One reviewer cannot replace or contradict a receipt in the same generation.
`review finding add` requires a same-project/Task receipt and severity.
A collected-answer Receipt's Finding set is fixed by its original answer:
standalone additions fail with `invalid_review_evidence` before any row,
Reference or event is persisted. This
includes low-severity, duplicate, carried and reassessed Receipt additions.
Only initial atomic collected registration creates its original Findings;
legacy Receipt additions and explicit original-Finding resolution retain their
existing rules. Resolution preserves the original finding.

This prevention does not repair a previously inconsistent collected set.
Such state remains rejected by exact-source validation; show, resolution and
target replacement cannot remove the extra assertion or rewrite the original.
Recovery of existing inconsistent data requires separate explicit authority;
neither automatic deletion nor weaker validation is a supported recovery.

Tier 2 requires two PASS receipts from distinct independent reviewer keys;
Tier 1 requires one. Tier 2 fallback requires one documented self-review PASS
plus explicit user approval; Tier 1 fallback requires the self-review PASS.
Tier 0 permits not-required only with a mechanical-change rationale. Any
current-generation changes-requested or effective `unable_to_review` receipt, unresolved high/medium finding
from any recorded generation, or fresh-review-required condition blocks
completion. Resolving a blocking finding is insufficient: advance to a newer
target and obtain fresh receipts.

Reviewer keys prove only normalized-string distinctness. The trusted caller
attests the actual returned result; taskgov neither launches/authenticates a
reviewer nor proves person/model/process identity, independence, expertise,
provenance, or summary truth.

Public receipt kinds are exactly `independent`, `self_review_fallback`, and
`not_required`. Legacy inputs retain `pass`, `changes_requested`, and
`not_required`; only the [collected-answer arm](#collected-review-answers)
adds `unable_to_review` for an independent Receipt with v2 provenance.
Detailed rows remain in `review_receipts` and `review_findings`. Completion
cycle basis selection is independent of the existing diagnostic
`fallback_kind` projection.

Normal `task show.review_evidence` contains exactly `gate`, `counts`,
`current_receipts`, and `current_findings`. The Task already supplies the current
target/generation and review tier, so these are not repeated here. Gate retains
`required_independent_passes`, `qualifying_independent_passes`, `fallback_kind`,
and `satisfied`. Counts retains `receipts_current_generation`,
`changes_requested_current_generation`, and `open_high`, `open_medium`, `open_low`.
From schema 30, counts additionally report `unable_current_generation`, counting effective
unsuspended unable judgments for the exact current basis. The shared gate,
manual completion and integrated finalizer return `review_unable` while this
count is nonzero, even with two other PASS receipts. An unable result is valid
evidence, not malformed JSON or content NG; only legitimate reassessment or a
fresh target may supersede it.

Current Receipts match the complete current target and generation and expose
only `review_receipt_id`, `reviewer_key`, `receipt_kind`, `verdict`, `summary`,
`user_approved`, and `created_at`, newest first under the existing timestamp/
rowid order. Current Findings retain every open Finding, including low severity
and older generations, plus resolved high/medium Findings that still require
fresh review. Each appears once with its existing structured fields and nullable
`blocking_reason`: `unresolved` or `fresh_review_required` only when it blocks,
otherwise null. Neither collection is derived from a recent-ten window.

`task show --audit` retains the previous `target`, full `gate` and `counts`,
`blocking_findings`, `recent_receipts`, and `recent_findings` projection, including
bounded recent provenance and lifetime Receipt counts. It also includes the
current `preparation_binding` for [Packet-only recovery](#git-snapshot-and-target-binding).
Audit collection bounds
do not alter the complete validated inventory or the current gate. Neither mode
emits raw review content or changes Receipt/Finding storage and gate evaluation.

For `review.target.set`, `review.receipt.add`, `review.result.add`,
`review.finding.add`, and scalar or batch `review.finding.resolve`, a text
formatting failure after commit retains successful JSON data and adds
`review_result_display_failed`. The fixed fallback states that results were
saved and must not be resubmitted blindly. Target preparation still runs and
retains its separately observed outcome, packet and warnings; failing to render
that packet does not discard the saved target or a ready preparation.
Serialization, stream and flush failures use the saved-outcome emission
boundary in [Structured Review Results](#structured-review-results).
These protections do not turn pre-commit failures or read-only preparation
into successful writes, and introduce no automatic replay or extra state read.

## Structured Finding Resolutions

`review finding resolve --from-stdin` applies caller-confirmed resolutions to
explicitly selected existing Findings of one Task. It neither discovers which
Findings are fixed nor derives resolution from PASS. Existing single-ID input
is unchanged. Combining stdin mode with the positional Finding ID or
`--resolution` returns `invalid_option_combination` before state access;
read-only rejects the write before consuming stdin.

The exact UTF-8 JSON input (no BOM; at most 262,144 bytes) is:

```text
{version: 1, task_id: string,
 resolutions: [{finding_ids: [string, ...], resolution: string}, ...]}
```

Every key shown is required; no other keys, duplicate JSON keys, noninteger
version, invalid Unicode, or non-finite numbers are accepted. Groups and their
ID lists are nonempty, with 1 through 64 selected IDs in total. Version is
exactly integer 1, not a boolean. IDs retain the existing 128-character bound
and resolution the existing required 1,000-character bound, normalization and
privacy checks. Normalized duplicate IDs across or within groups are invalid.
Each group's reason applies only to its listed IDs; use one ID for an individual
reason. No target tuple, Contract revision, status, timestamp, reviewer verdict,
or caller-created ID is accepted. Malformed shape uses `invalid_review_evidence`;
existing value/privacy errors retain their codes without input echo.

All selected Findings must belong to the declared Task and current project.
Missing/foreign-project IDs return `not_found`; a same-project different-Task
selection returns `invalid_review_evidence`. The existing owner, stored-ledger,
done-immutability, and already-resolved rejection remain in force. Old-generation
and capture-version-zero Findings remain resolvable: this is not new evidence
creation and requires no recapture merely to resolve a Finding.

One writer transaction applies all resolutions and their existing events, or
rolls back the entire batch. Success `data.findings` is an input-order flattened
array of existing `{finding,event}` results, mapping by Finding ID. Batch
failures expose `data.findings=[]`; parse rejection retains the ordinary parse
envelope. Unselected Findings, original Finding content and prior resolutions
remain unchanged. Maintenance runs once only after the successful commit.

Within that writer, repeated selected validation may reuse already validated
immutable manifest and authority material for the same Task. Every Finding's
owner, Receipt, Reference, status and resolution relation remains independently
validated, as do the current Task basis and ownership. Standalone operations keep
their fresh preflight and locked checks. Mutable projections, different
transactions and later operations cannot reuse this material.

Confirmed rollback permits correcting and resubmitting the explicit selection.
There is no automatic replay, overwrite, or idempotent success for resolved IDs.
A lost response requires inspecting the stored state before another write;
preserve completed resolutions and submit only IDs proven still open under
current authority. If that cannot be established, do not guess or blindly retry.
Resolving high/medium Findings still requires a newer target and fresh qualifying
Receipts; current changes-requested and unselected blockers retain their gates.

<a id="structured-review-results"></a>

## Structured Review Results

The legacy arm of `review result add <task-id>` accepts one version-1 UTF-8 JSON document or an
array of complete version-1 documents on stdin and atomically records new
Receipts and their nested new Findings for
one Task, Contract revision, and exact review target. The caller attests the
submitted results; JSON content is neither user approval nor authenticated
review evidence. Existing single-item operations and all gates remain available
and unchanged. The operation launches no review and does not merge judgments,
resolve Findings, or complete a Task.

Instruction guidance chooses this path from actual received version-1 results
with matching Task/Contract/target, preserving their Receipt declarations.
Pass original complete documents by reference/bytes, not by regenerating their
content from rendered or truncated summaries. An array adds only framing around
the originals; the CLI validates each document and combines only their Receipts
in document order. One result may also use it. The existing single-Receipt path applies to reviews
received outside that format when actual required declarations and the exact
reviewed basis are available, with actual Findings recorded separately through
the existing command. Missing declarations require correction at their source,
not fabrication. Neither route may rebind old results, omit Findings, or split
rejected batches to bypass validation. Unknown registration outcomes require
saved-evidence inspection before retry. In a shared-file handoff, the caller
fixes distinct unused ignored result paths and the submission operation before
dispatch. The bundled [review handoff helper](#caller-owned-review-handoff)
implements saving, necessary confirmation and short acknowledgement, and passes
unchanged originals to this stdin registration. The LLM supplies actual review
data and ordinary arguments, not new validation or transport code. All returned
Findings, including low severity, inform repair; a short acknowledgement cannot
replace them. Necessary inspection and unknown-outcome investigation remain
allowed. This claims no measured token saving.

Each complete document has this closed shape:

```text
{version: 1, task_id: string, contract_revision: integer,
 review_target: {kind: string, value: string, base_revision: string,
                 generation: integer},
 receipts: [{reviewer: string, kind: string, verdict: string, summary: string,
             provenance: object|null,
             findings: [{severity: string, summary: string}]}]}
```

The [Review Packet](#review-packet) supplies this shape as an unfinished
`result_template` with only its known identity filled. Null placeholders are
not declarations and do not change this input contract: the existing decoder
rejects an unfilled template. Reviewers supply the actual Receipt, provenance
and Findings before registration; no completion values are inferred.

Every shown field is required. `provenance` is null only for `not_required`;
otherwise it has exactly the existing caller declaration fields
`reviewer_class`, `model_state`, `declared_model_id`, `skill_state`,
`declared_skill_id`, `declared_skill_version`, `review_profiles`, `review_lenses`,
`context_relation`, and `method_codes`. Unused declared identifiers are explicit
null; the three code arrays are explicit, including when empty. The existing
[provenance vocabulary, bounds and matrix](evidence-specification.md#versioned-review-provenance-and-bundle-boundary)
apply without inferred values. Receipt/Finding enums and text normalization,
limits and privacy checks are identical to single-item registration.

The whole stdin input, including array framing and whitespace, is at most
262,144 UTF-8 bytes. An array has 1–8 complete documents, never nested arrays
or Receipt fragments. Each document and the combined document retain the same
byte, 1–8 Receipt and at most 64 Finding limits; these are not per-document
allowances to enlarge the batch. Version is exactly integer 1, Contract revision is a nonnegative
signed-64-bit integer, and target generation is a positive signed-64-bit
integer. Booleans are not integers. Unknown/missing keys, duplicate JSON keys,
wrong exact JSON types, non-finite numbers, invalid Unicode, or an exceeded
bound fail `invalid_review_evidence` without echoing input. After closed-shape
validation, privacy checks inspect every typed declaration before enum,
text-limit, duplicate-reviewer and provenance-matrix validation.
Caller IDs, timestamps, assurance, approval and resolution fields are not accepted.

Safely identified result-input failures additionally name a closed schema path
in the existing error `field`, with that path and a fixed reason in `message`
(also visible in text). For example, `receipts[].provenance.method_codes`
identifies duplicate method declarations without exposing their values.
`[]` means an unspecified element, not an input index: original-document and
Receipt positions are not inferred after concatenation. Code-array element
failures name that array's `[]` element, not its valid container. Correlation
failures may name the Receipt or provenance group; approval-option failures name
`--user-approved-reviewer`. No input value, unknown key, raw JSON or exception
detail enters diagnostics. Malformed JSON, duplicate/unknown keys, invalid
Unicode and input-size failures retain the general error. Validation order,
privacy precedence, error codes and atomic rejection are unchanged. This adds
neither an input field nor a normal-path operation or automatic correction.

All documents must have identical version, Task ID, Contract revision and
complete target values, without normalization or rebinding; mismatch fails
`review_target_mismatch`. Closed-shape and privacy validation of every document
precedes this comparison. The command Task ID must match the document. Under one writer, its Contract
revision and complete target tuple must match the selected current Task;
mismatch fails `review_target_mismatch`. Missing target, done Task and
capture-version-0 rejection retain their existing single-item errors. No old
result is rebound to the current target. A normalized reviewer key must be
unique within the batch and among existing Receipts for that Task/generation;
duplicates and committed replay fail `review_receipt_already_recorded`.
Identical normalized `(severity, summary)` pairs within one Receipt fail
`invalid_review_evidence`; matching Findings from distinct reviewers remain
separate. No semantic deduplication or partial replay is performed.

Only repeatable `--user-approved-reviewer <key>` outside JSON can attest current
explicit user approval for a named Tier-2 self-review PASS. Its normalized keys
must be distinct, match submitted Receipts, and be eligible under the existing
fallback rule. Missing required approval, unmatched or ineligible flags fail
`invalid_review_evidence`. Independent reviews never use this option.

Any validation, conflict or persistence failure rolls back all Receipts,
provenance, Findings, Evidence References, events and timestamps from the batch.
Legacy and collected registration may share immutable manifest/authority
validation across the Findings of one Receipt on the same writer and Task,
under the boundaries in [Structured Finding Resolutions](#structured-finding-resolutions).
The final review gate still validates its complete applicable mutable inventory.
Failure data is exactly `{receipts: []}`. Success data contains exactly
`receipts`, `review_gate`, and `omitted_details`. `receipts` retains flattened
input document/Receipt order and each Receipt's Finding order as
`[{receipt, findings: [{finding}]}]`; no new Receipt or Finding is truncated.
Receipt fields are `review_receipt_id`, `reviewer_key`, `receipt_kind`,
`verdict`, `summary`, and `user_approved`. Finding fields are
`review_finding_id`, `review_receipt_id`, `severity`, `summary`, and `status`.
Every Finding body and ID, including low severity, remains available without
another read. The IDs and order map the response to the submitted inputs.

`review_gate` contains the existing `review_tier`,
`required_independent_passes`, `qualifying_independent_passes`, `fallback_kind`,
and `satisfied`, plus nullable `blocking_code` from the existing first review
gate error and `basis: {task_id, contract_revision, review_target}`. The target
contains `kind`, `value`, `base_revision`, and `generation` (empty-string absent
base, as in the input). It observes the gate after all inserts on the writer's
same locked basis. All generations' blocking Findings, current-generation
changes-requested results, fresh-review requirements and valid fallback retain
their existing semantics. This observation does not assert verification PASS,
whole-Task completion, commit success or future authorization. It adds no gate,
writer-side Git observation, required show/check call or completion bypass;
the final completion write still revalidates its own current basis.

`omitted_details` is the fixed list `provenance`, `repeated_binding`, `events`,
`timestamps`, `resolution_metadata`. These describe omitted response details,
not deleted storage. Full provenance/digests, References, events and audit
projections remain unchanged. This intentionally changes the prior full-item
success JSON; consumers of those details must use the existing audit surface.
Text reports counts, ordered Receipt IDs/reviewer/kind/verdict/summary/approval,
all nested Finding IDs/severity/status/body, basis and review-gate observation,
and the omission notice. No input document or new batch ledger is stored.
`--read-only` rejects the write before consuming stdin. Successful commit and
connection close precede one existing post-commit maintenance invocation;
maintenance failure remains a warning and does not undo committed evidence.
Post-commit text formatting failure keeps successful JSON data and adds
`review_result_display_failed`; fallback text states that results were saved
and must not be resubmitted blindly. Emission flushes stdout inside the protected
boundary. Serialization or stream failure returns
exit 2, with a sanitized saved-outcome diagnostic on stderr when available,
not an empty unsuccessful-registration envelope. If both channels are lost,
the outcome requires public-state investigation before retrying. No automatic
replay or extra normal-path read is introduced.
When a failed stdout exposes a descriptor, it is redirected to the null sink
so interpreter finalization cannot retry that failed destination. Embedded
caller-owned streams without descriptors remain the caller's lifecycle concern.
This registration command accepts stdin only, not file paths. The separate
helper below performs caller-owned transport without changing this writer.

<a id="collected-review-answers"></a>

### Collected Review Answers

An explicitly opted-in preparation on current schema 40 fixes protocol
`review-answer-v1` and attestation `assigned-independent-review-v1` in its
immutable request basis. The reviewer returns exactly:

```text
{verdict, summary, findings:[{severity,summary}], checks:[], limitations:[]}
```

All five keys are mandatory; unknown or duplicate keys are invalid. `verdict`
is exactly `pass`, `changes_requested` or `unable_to_review`. `summary` is a
nonempty sanitized string of at most 1,000 Unicode scalar values. Findings are
zero through 64 objects with exactly `severity=high|medium|low` and a nonempty
sanitized summary of at most 1,000 scalars. Checks and limitations are each
zero through 32 nonempty sanitized strings of at most 1,000 scalars. Explicit
empty arrays remain explicit; checks are reviewer claims, not verification
Receipts. Preserve every Finding and the exact sanitized strings and array
order. Existing normalized duplicate-Finding rejection remains controlling.
No identity, path, provenance, approval or internal transport field is requested
inside the answer.

The fixed request says that returning PASS or changes-requested attests that
the responder performed the assigned review in an independent reviewer role.
A responder unable to affirm that role or sufficient review returns unable
with an explanatory summary and preserves any concrete Findings obtained.
Assignment labels, turn completion and empty arrays do not establish an
independent PASS. A conflicting structural role rejects registration; no prose
classifier, inferred provenance or parent rewrite supplies missing declarations.
Self-review fallback and Tier-0 waivers keep their separate approval rules.

Accept bare JSON with surrounding JSON whitespace or one sole `json` fence
with LF/CRLF fence lines and no indentation or suffix. No mixed prose,
substring extraction, multiple blocks, parent repair, BOM, duplicate key,
invalid Unicode, non-finite number or wrong exact type is accepted. The complete
original is at most 262,144 UTF-8 bytes. Structural types precede privacy;
privacy precedes enums, scalar/count limits, duplicate semantics and binding.
The original and payload ranges retain exact delivered UTF-8 bytes; no trimming,
normalization or reserialization changes their hashes. The payload range
excludes only surrounding JSON whitespace and, where present, the fence lines.

One internal operation may pass its freshly decoded immutable original and
validated detached values to its direct consumers. It still compares every
original/range/digest fact and validates complete metadata and provenance
structure and context binding. This is not reusable admission: external inputs,
standalone validators, physical rereads and effect-boundary writer admission
remain fresh. No public skip-validation option, cross-call cache, original
reserialization, or change to diagnostic order or protocol arms is permitted.

`review result add` accepts collected originals only through this distinct
closed stdin discriminator, never by guessing a legacy result's shape:

```text
{format:"taskgov-collected-review-results-v1", preparation_id,
 continuation, items, retained_receipt_ids, retained_originals}
```

Each collected item is exactly `{kind:"collected",slot,original_base64,metadata}`.
Canonical padded base64 contains one complete original without whitespace or
alternate alphabet. `metadata` and the nullable continuation identity use the
[closed collection value schemas](database-design.md#collected-answer-value-schemas).
They bind the complete project/Task/Contract/authority/criteria/target,
execution/owner generation, preparation, request, assigned reviewer, exact turn
and final message, admitted source operations, publication and terminal outcome.
The helper supplies these machine facts; answer JSON cannot override them.
`original` includes the exact prepared path, byte/range bounds and both digests;
readback must reproduce them before dispatch. Only `terminal="completed"`
qualifies. Unknown, failed or interrupted execution never becomes completion.

Items cover every required unregistered slot in prepared order: newly selected
slots first, then retained originals in session order. New selected metadata's
slot equals its outer slot. A retained collected original preserves its source
slot and metadata and names its consumer slot through the admitted capture.
The legacy arm is exactly `{kind:"legacy",slot,source_packet_digest,
original_base64,binding}` and is permitted only for an admitted retained
unregistered legacy original. It keeps its old bytes and v1/v2 sidecar. New
selected legacy answers cannot be inserted into a collected batch. Retained
Receipt IDs and the closed retained-original union are derived from the exact
continuation inventory, with one-to-one capture consumption and no aliases.
Both retained arrays are empty without a continuation.

A continuation with an uncaptured, never-selected initial original uses
`format="taskgov-collected-review-results-v2"`. It retains the same envelope
members and item shapes. Its retained-original union additionally admits exactly
`{kind:"initial",session_id,original_digest,metadata_digest}`. Both digests have
the `sha256:` prefix; the metadata digest seals the unchanged collected Metadata
or legacy sidecar under its own existing digest domain. This reference declares
a proposed source use, not a stored capture or registration permission. Version
one rejects this arm and retains its exact ordering and capture checks.

Version two orders new selected originals first, the existing captured subset
next in its original session order, and uncaptured initial originals last in
session order. Existing capture `consumer_slot` values still equal actual
dispatch slots. A later arrival never inserts ahead of or rewrites that frozen
subset. Every initial reference matches exactly one source with null source
continuation, no existing judgment, and no selection anywhere in the current
Task/target generation's admitted continuation history. Source issuance, complete required
reviewer coverage, exact bytes and settled effects are checked under the existing
source leases; current basis, history, unregistered source and complete native
selection are rechecked in the one public registration writer. Registration
records the original initial judgment, source, dispatch membership and consumer
registration atomically. It creates no synthetic capture or historical
continuation. Existing read/inspect/composition and hook collection stay free of
registration effects. A saved negative or unable judgment retains its ordinary
gate; unknown publication or registration effects still forbid replay.
After a known native registration with a lost outer acknowledgement, recovery
uses the consumer's exact committed dispatch membership and submission digest,
including its initial originals. It does not rebuild a smaller batch from the
remaining unregistered heads or convert an earlier reserved envelope to version
two. This exact registered-batch confirmation is the only exception to the
unregistered-source requirement; it grants no new registration.

One through eight original slots, at most 64 combined Findings and the complete
262,144-byte serialized stdin cap include base64, metadata and framing. Do not
split a failed batch, drop Findings or register successful siblings separately.
Every slot must have a valid published answer, completed bound turn and settled
correction/save/registration effects. Exclusive publication, flush and physical
readback are followed by a separate readback/current-basis confirmation before
the one public registration dispatch. No file or host I/O spans its SQLite
writer. The writer atomically records all Receipts, Findings, v2 provenance,
actual session/source relations, References and exact dispatch inventory, or
rolls back the whole batch. Normalized Receipt/Finding rows must match the
retained payload strings under current normalization. The
[Evidence owner](evidence-specification.md#collected-answer-evidence) defines v2
provenance, unknown runtime facts, reference attribution and immutable history.

Once the core transaction has confirmed commit, collection acknowledgement or
connection/admission cleanup failure preserves the successful registration
response with `collection_registration_acknowledgement_unavailable`. It never
returns an empty failed-registration result or authorizes resubmission. A
transaction exit that fails before confirming commit remains unconfirmed;
creating response data inside that transaction is not commit evidence.

Version-one collection retains at most two attempts per slot. A privacy-admissible complete answer's
observed digest survives semantic format failure; syntax/shape that prevents
privacy admission and rejected privacy retain only source identity and fixed
failure metadata, never body/hash or a correction intent. Such a failed arrival
is not duplicate success. Equal known source/digest is idempotent; a changed
source or digest latches conflict without replacing the first original. Each
publication compares to its own attempt's digest; a correction's initial digest
compares only to ordinal zero. Unknown effects are inspected, never replayed.

Newly issued collection bases use version two. Parent-dispatched reviews
track the dedicated reviewer until the first successfully observed, valid,
completed answer. This is the
first answer admitted by observation, not a claim to find the chronologically
first answer in inaccessible history. A valid `changes_requested` or
`unable_to_review` is also a result: freeze it and stop tracking; it does not
satisfy the PASS gate. Format-invalid responses are not adopted. Retain only
bounded sanitized failure/source facts while awaiting a later answer, without
an automatic correction send. A frozen answer is never replaced by a newer
turn. A [worker-launched review](#worker-launched-initial-reviews) admits only
its assigned first turn and returns a malformed answer to the parent as a
bounded failure. Further review requires an explicit new continuation; prior results and
Findings retain their history and existing reassessment rules.

Failure classes remain distinct through hook, helper, CLI and parent report:
`format_invalid`, `privacy_rejected`, `capacity_exceeded`,
`collection_unavailable`, `binding_mismatch`, `save_unknown`,
`registration_unknown`, `review_unable`, and `review_changes_requested`.
Diagnostics contain only closed field paths and fixed reasons, with no rejected
body, unknown key, exception or provider envelope. Capacity/privacy failure
never asks a reviewer to delete Findings or consumes a format correction.
Recovery, readback and submission preserve the validated failure stored for an attempt;
they do not replace it with missing-content failure. An unresolved publication
still takes precedence as `save_unknown` until its exact effect is settled.
A latched conflict remains recorded and prevents publication reconciliation.
The shared bounded stdin reader retains its existing general input error when
it rejects input before a complete collected discriminator can be decoded;
it never infers a protocol from a clipped prefix. Typed collected framing and
admitted collected input preserve the distinct classes above, including the
whole framed-byte and combined-Finding limits.

#### Rejected Unregistered Answer Replacement

Answer admission applies the storage fields' privacy rules to the receipt
summary and every Finding summary before freezing or publishing an answer.
The generic answer/privacy scan still covers all other strings. Registration
uses the same field validation and never relaxes its rejection policy.
The reviewer binding likewise applies the storage `reviewer_key` privacy rule
before it can identify a frozen answer. Its diagnostics contain no rejected key.

Explicit `continue --replace-rejected-answers` is limited to a complete
version-two collected batch containing a saved answer admitted by the older
policy but rejected by the current storage-field privacy rules. Selected
reviewers must be exactly those rejected sources, using `supplement` with null
prior Receipt. A valid negative or unable answer is not a rejection and cannot
be replaced through this option. Legacy/mixed batches, unresolved publication,
changed material/basis, incomplete inventory and unproven effects reject.

Before admitting a replacement, hold the existing preparation, transition,
request, dispatch and optional finalization leases, then all source leases.
Recheck every original's saved identity and bytes, complete execution basis,
current source selection and known old-worker/timer/send cleanup. Under the
existing core writer, repeat current identity/ownership/Contract/target checks
and prove complete absence of the old dispatch, entries, source identities and
partial consumer/capture results. Snapshot absence is not permission. Any
registered or conflicting source rejects replacement; complete registration
continues through the existing confirmation/reassessment route.

The saved continuation fence records only bounded structural source identities,
the previous registration tuples and closed rejection fields. It fences old
writers before native admission. Native admission binds the successor and its
healthy retained originals atomically. Interrupted admission reconciles only
that fence and destination, repeating fresh absence proof when native admission
has not committed. A different replacement cannot overtake an unfinished fence.

Old originals and registration attempts remain immutable history. Rejected
sources are logically retired, never edited, deleted, moved, re-published or
registered. A narrow retirement reader validates their old structural/byte
binding and returns only a closed rejection field; it is not an alternate
normal decoder. No rejected text, summary or newly retained body hash enters
the replacement audit. Healthy siblings keep their exact original metadata and
judgment, including NG/unable facts, in the successor's complete atomic batch.
Their later registration is a new explicit attempt: retain the old tuple and
reserve the new dispatch directly, never reset an old attempt to `not_started`.

The integrated finalizer appends a new registration round only for that admitted
replacement. The prior round's dispatch remains historical; candidate, commit
and completion effects never reset. Same-original settled registration recovery
remains distinct. Neither path retries unknown effects or permits a second
registration, commit or completion after known success.

<a id="collected-answer-host-boundary"></a>

#### Collected Answer Host Boundary

Initial assignment has two origins. A parent dispatch uses the public
parent/child evidence below. An expressly authorized worker launch uses the
[worker's own launch and first-turn evidence](#worker-launched-initial-reviews).

Each newly generated collected-review request, initial or continuation, includes
one connection-preparation instruction before its fixed material read. The
reviewer uses its own tool context to call the configured project's existing
`review_wait_inspect` once with the request's fixed Task ID, if available. Reuse
an available definition; discover only that tool when needed. The call is
read-only and independent of waiting policy or reviewer registration. `absent`
is expected when that reviewer owns no wait; it proves neither a binding nor
Hook success. Unavailable/failed preparation leaves review work enabled and is
reported as a sanitized limitation. No retry, reconnect, settings change,
collection call or extra parent message is introduced. Material rereads do not
repeat the instruction. Existing parent collection remains the fallback; one
successful call cannot guarantee a connection through an arbitrary later Hook.
The complete instruction is fixed before the request digest; saved requests
are never rewritten. Legacy requests retain their issued procedure.

Adapter `codex-app-tools-review-answer/1`, retained for issued version-one
bases, admits an initial binding only for a
new dedicated child created by this exact parent turn's public `started`
dispatch. The flow retains its pre-binding creation context, issues no further
request to that child and rejects reuse, `interacted`, known competing sends or
unknown send effects. Bounded parent/child public pages must identify the exact
parent dispatch and exactly one own child turn, with no additional-page signal;
inherited context is not an own turn. A child already completed at first
observation can qualify: one distinct, complete `completed` activity for that
same child may accompany its unique `started` activity. It is not another
dispatch or proof of the child's terminal outcome. Duplicate starts/completions,
reused activity IDs, interactions and other activity kinds remain conflicts;
the child's exact sole own turn is still checked independently.
Initial assignment uses the host-selected official Windows Desktop executable
and matching Codex home independently of the Desktop and App Server build
numbers. Public read capabilities and the returned evidence determine admission.
For a parent with public item pagination, initial assignment observes all
items of the dispatch turn, checks every assigned child's sole own turn, then
reads forward from the last item through the final tail page. The last page
of that second read fixes the observation boundary. Ordinary messages may
extend the turn. A conflicting dispatch or contact through that boundary
rejects the assignment. Later contact follows the saved answer and continuation
rules. Both readers admit a completed legacy `collabAgentToolCall` wait from
the same parent with an explicitly empty recipient list and no send effect
only before the first start of any requested reviewer. Its ID and position
count toward the observation boundary. The host may also report when the wait
started or completed. Only the item's position establishes its dispatch order.
Missing recipients, unknown effects and a legacy wait between or after
requested starts leave assignment unconfirmed.
Missing pages, ambiguous identity or an exhausted read budget leave the
assignment unconfirmed. Explicit legacy history or an unsupported initial
pagination method permits a bounded complete Desktop read. A whole parent
turn must retain its ordered prefix, dispatches and handle identities on a
second read after all child checks. An explicitly legacy child still requires
its single complete own turn. Unknown replies, identity or home mismatches,
changed capabilities during traversal and unconfirmed cleanup reject the
assignment. The same requirements apply to returned handles and direct IDs.
The resulting operational slot records bind the
observed parent turn and final item to the issued request and assignment.
Already bound slots retain their original evidence. Starting a wait still
requires a fresh observation of the active parent and its exact running turn.
The durable binding precedes answer admission. A
restart without the necessary pre-binding context cannot infer it from one page.

Initial parent guidance uses the actual returned `/root/...` handles in prepared
slot order with `review_wait_wait`, before any additional reviewer message or
ending the dispatching turn. It requires no child UUID query or manual UUID
transcription. The separate workerless `review_answer_collect` keeps its
canonical-UUID-only input; handles are not admitted there. Missing identity
does not authorize contacting a reviewer before binding.

An otherwise unambiguous initial dispatch with validated same-child `interacted`
activity fails as `{class:"binding_mismatch",field:null,
reason:"initial_binding_interacted"}`. This fixed reason identifies observed
additional contact before initial binding only. Ambiguous/duplicate dispatches,
identity faults, incomplete activity, other competing activity and unknown
send effects remain rejected without inferring that cause; no message text is interpreted
or exposed. Single and multi binding use the same classification without an
additional host read. Parent collection and wait responses preserve this
failure, including under `answer_collection.unavailable` when waiting starts
successfully. It also survives later collection failures when the reviewers
have already ended. Wait readiness never establishes successful answer collection.
The reason changes no binding admission, continuation, deadline or fallback
timer behavior and authorizes no recovery effect.

When no initial slot has a saved binding and a complete observation of the
actual current parent turn contains no activity for a requested reviewer,
initial admission returns `{class:"binding_mismatch",field:null,
reason:"initial_dispatch_unobserved"}`. This reports only unestablished initial
binding and absence of that dispatch in this turn. It does not infer a previous
wait failure, restart, lost request or wrong reviewer. Older-turn pagination is
not followed. The single-dispatch adapter requires the same complete observation;
an expected dispatch naming another reviewer remains a conflict. Malformed or
clipped activity, unreadable pages, duplicate/ambiguous dispatch, missing caller
context and known uncertain sends retain their existing rejection categories.
For multiple requested reviewers, defer the absence diagnosis until the other
requested reviewers' activity has been checked. An observed non-absence failure
for another requested reviewer takes precedence in either slot order, before
any child-turn read or binding write.
Partial saved bindings retain their existing conflict/reconciliation boundary;
complete exact saved bindings remain reusable across parent turns without a
fresh dispatch read. Wait and collect preserve the new reason even after all
reviewers end. Report the missing initial proof and retain the original review
route; this diagnosis permits no redispatch, rebinding, overwrite, historical
answer adoption or new recovery path.

Fresh collection rechecks the current preparation and issued continuation at
each admission boundary, including after a host observation and before original
publication. An unchanged execution basis or old Packet alone cannot admit a
superseded selected request. The
[unchanged initial-slot exception](#continuation-transport-and-failure-contract)
and exact retained-original capture/registration remain available; retained or
historical read admission never authorizes fresh collection for an obsolete slot.

Version-one answer recovery is at most one public `read_thread` call per missing slot,
with `hostId=local`, fixed `turnLimit=2`, `includeOutputs=false`,
`maxOutputCharsPerItem=256` and no cursor. Select only the saved turn ID and
exactly one `agentMessage` with `phase=final_answer`; if a message ID is already
saved, it must match too. A missing ID is discovered inside that same exact-turn
call. A turn outside the window, ambiguous final item, transport error,
explicit clipping/incompleteness, invalid shape or size excess fails closed.
No latest-turn substitute, pagination, preliminary lookup or transcript/private
API fallback is permitted. `complete:true` means this observed bound public
final item has no explicit omission; it does not prove absence of inaccessible
provider omissions. Answer validity and the same turn's terminal outcome remain
separate checks.

Only one automatic correction intent is allowed for a complete, bounded,
privacy-admissible format failure, after already accepted work and existing wait
effects settle and a live observer is available. The saved intent consumes the
opportunity even when sending fails or is unknown. A correction must reach the
same actual reviewer and bind its exact follow-up turn before ordinal one is
admitted. This adapter currently returns correction `not_sent` and supplies no
follow-up binding: malformed answers take the format-failure path to the parent.
Reused-session continuation likewise cannot use fresh-child admission; without
an independently admitted exact follow-up binding, collection is unavailable.
No implementation or fixture PASS certifies real-host follow-up support.

On the parent-dispatch route, version-two tracking preserves the initial dedicated-child assignment proof
above, but does not require each subsequent response to be paired with an
observed parent dispatch. It fixes the actual reviewer, complete current basis,
and a turn boundary before selecting an answer. Initial assignment includes
its admitted sole own turn. For a new continuation the parent first invokes
`review_answer_collect` with `action="arm"`, before sending the returned
continuation request. This observes that same dedicated reviewer's latest
terminal own turn and saves it as an exclusive boundary. An in-progress
baseline cannot arm a continuation. No timestamp or unknown send outcome is
used to manufacture this boundary. A retained strict version-one assignment
may establish dedication for a new version-two continuation. A legacy save-based
preparation instead requires the explicit migration declaration below; absence
of native initial assignment is normal for that route, not missing dispatch
evidence to reconstruct.

For a new continuation under a legacy preparation, the parent may specify
`continue --migrate-legacy-reviewers`. With collection enabled, this explicitly
dedicates the selected actual sessions to this Task, preparation and unchanged
review basis from this operation forward. The transition fence freezes a
versioned declaration before exposing requests. It asserts no historical
fresh-child dispatch, prior model execution or message delivery. Registered
reassessment preserves the exact predecessor's session and reviewer key.
An unanswered session receives its actual UUID as its new key only through this
explicit declaration; existing keys and saved originals must not conflict.
Saved but unregistered selected answers still require the existing complete
batch registration first. The flag never discards or bypasses them.

Later continuations reuse that same preparation's saved dedication, including
across an intervening legacy round, while arming a new exclusive pre-send
boundary for each new round. Re-arming the same issued slot verifies its saved
declaration and binding and returns the unchanged boundary without a host read.
Neither path requires a nonexistent initial collection store. A new previously
undeclared legacy reviewer requires the explicit flag. Native collected
preparations retain their strict initial-assignment checks; missing or corrupt
native proof is not a legacy-migration fallback.

For a worker-issued integrated preparation, the original launch journal can
prove the assignment when the first turn ended without an initial answer
binding. Explicit continuation accepts only selected reviewers whose original
offer, preparation, Packet, slot, issued request, actual reviewer and first
turn match the recorded launch. When the parent
[recovered an unissued automatic preparation](runner-execution-specification.md#delegated-integrated-verification),
this proof includes the recovery journal bound to the original failed offer,
its attempt, parent turn and recovered preparation. A recorded worker binding
mismatch for that slot prevents continuation issuance, arming and fresh
collection. Eligibility can resume when the recovered initial original proves
the same issuance, first turn and saved bytes under the
[original result reconciliation rules](runner-execution-specification.md#delegated-integrated-verification).
A new explicit continuation verifies current Worker progress before creating
its missing operational journals. It checks again before fencing and retains
that same attempt's qualification until the local preparation
publishes the selected requests. Concurrent settlement cannot invalidate that
qualification between the read and publication. An incomplete local preparation
still requires current qualification before writing its missing stage, even
when its saved Packet digest precludes returning requests again. Once the
current native round, Packet, request and applicable collection and finalization
records agree, the exact repeated selection returns its saved response without
new requests or preparation writes. That read-only response does not require
current Worker qualification.
A later terminal observation alone leaves the mismatch unresolved. Before the
follow-up send, arming observes and excludes that reviewer's latest terminal
turn. The original slot, its outcome and sibling results retain their existing
records.

For a Worker-issued preparation, a new follow-up arm, publication or explicit
adoption checks that same attempt's current progress after any host observation.
The check holds through the short local effect and original-file confirmation.
If a first-turn mismatch was recorded first, the operation saves no new arm or
original and does not advance an unconfirmed publication. A busy or failed
observation does not establish successful publication or permission to resend.

Arming is idempotent for the same issued slot and never moves its boundary.
It sends no reviewer message. An unknown arm or send outcome is inspected
rather than replayed; an after-send observation cannot establish the required
pre-send boundary. Already issued version-one bases keep their original
semantics and bytes. No runtime update silently upgrades an outstanding slot.

While watching, one bounded public observation per slot examines the newest
own turn and its unique final answer. A running, failed, interrupted, excluded,
missing, clipped or invalid answer cannot be adopted. The reviewer chat is
dedicated to this review; only one issued selection is active for that reviewer.
No private transcript, pagination, unbounded history scan or extra timer is
introduced. Format validation alone is not a PASS decision. The first admitted
valid completed response is frozen under the collection lease with its actual
turn/message identity before publication. All later calls use that frozen
identity and saved original, not a fresh latest-answer selection. Existing
publication/registration uncertainty rules prevent replacement and replay.

Tracking must remain current through observation, adoption, publication and
registration. Completion through another route, inactive Task/ownership,
changed Contract/execution/target or reviewed material, a superseding
preparation, and replacement of that reviewer's issued selection prevent late
answers from affecting the current result. A proven reviewed-material mismatch
during collection closes that slot even if material is later restored;
read-only inspection rejects the mismatch without changing state. Transient transport failure is not
a new result or permission to reset an old slot. Unselected required reviewers
and qualified retained PASS results keep their existing continuation exception.
Registration serializes the current preparation with source admission and
rechecks native eligibility under the writer; a newer review cannot slip
between admission and commit. Explicit reassessment creates a new watching
slot with a new boundary; it never overwrites the frozen predecessor.

The project-owned MCP `review_answer_collect` is a separate bounded collection
entry, not an external host API. Its arguments have exactly one of two closed
arms: `{event}` or `{task_id,reviewer_ids}`; the parent arm additionally admits
only optional `action="arm"` for a new version-two continuation's pre-send
boundary. Omitting action performs ordinary collection, never implicit arming
of an unbound continuation. Successful arming returns exactly
`{ok:true,status:"armed",task_id,bound:true,reviewer_ids}` for those actual
reviewers; this confirms only the saved observation boundary, not message
delivery or a review result. Event has exactly
`hook_event_name="SubagentStop"`, `session_id`, `agent_id`, `turn_id` and
Boolean `stop_hook_active`; UUIDs are identity hints only. It can select only
an already admitted parent/reviewer slot. Hook `turn_id` never substitutes for
the saved assigned turn, and no unbound answer body is retained.

The genuine MCP executor thread must be the saved parent or saved reviewer.
A hook may omit executor-turn metadata: this permits only recovery through an
independently admitted saved assignment, never fresh dispatch binding. A supplied
executor turn retains all shape, alias and conflict checks; for a version-one
reviewer executor it must equal the saved active attempt's turn. One current
issued slot must bind that reviewer to the event's parent. For that reviewer-origin call,
pin its complete basis, binding and active attempt; pin the exact turn for
version one or an already frozen version-two answer. Revalidate these before
collection, each host read and publication. A watching version-two slot may
observe only its assigned reviewer beyond its admitted boundary; any supplied
reviewer executor turn is validated but is not an answer selector. A changed
issued selection or version-one active attempt is rejected rather than followed.
Event identities alone grant no admission;
missing, ambiguous, stale or conflicting bindings fail closed. The reviewer
route can only read its own assigned answer through the fixed two-turn public
observation. It cannot bind a new slot, reconcile publication, send a message,
manage waiting, register results or complete a Task. Forward genuine executor
metadata unchanged; never impersonate the parent. Parent controls retain their
existing ownership checks.

For version one, the synchronous hook may observe a complete final answer before its bound turn
has ended. Its neutral success confirms only valid original publication and
exact readback; it does not assert terminal completion. Pending terminal state
remains pending. Parent/wait collection and every registration admission still
require independently observed `completed`; failed or interrupted turns never
qualify. This hook-only distinction changes no conflict, privacy, current-basis
or unresolved-publication check and performs no extra terminal poll.
Version-two tracking leaves an in-progress response unadopted. After the Hook's
existing caller/assignment/current-basis checks and one bounded public read,
a watching slot with an admitted latest turn in `inProgress` and no turn error
returns a non-error pending result. Envelope, thread, page and turn shape and
explicit completeness checks still precede this distinction; an explicitly
clipped final item also fails closed. The result establishes only running
turn state, not final-item presence, answer/JSON completeness, validity, original
publication, review PASS or Task completion. A later existing parent/wait
observation may freeze that same turn only after completed is observed.

The internal Hook summary is exactly
`{ok:true,status:"collection_pending",reason:"turn_in_progress"}`.
Its MCP wire result has `isError=false` and one JSON text object containing
only a fixed `systemMessage`: collection is pending, no answer was adopted or
saved, and the existing worker or explicit parent collection must confirm it.
Use the supported [Hook common output field](https://learn.chatgpt.com/docs/hooks#common-output-fields),
which may appear as a UI/event-stream warning, not an MCP tool error.
No block/continue decision is returned. Collected/disabled Hook successes retain
the neutral `{}` wire output. No event field or answer body enters the message.

Pending is call-local and writes no answer identity, digest, terminal state,
publication, receipt or failure replacement. Recheck the saved selection and
current basis after the read before returning it. Concurrent saved publication
uses exact readback; an unsettled publication remains `save_unknown`.
Generic `incomplete`, failed/interrupted turns, turn errors, explicit omissions,
completed-answer missing/ambiguous/invalid content, binding/basis changes,
invalidated/old selections and unknown effects never become pending.
Previous rejected-answer facts are not erased by a later running observation.
Parent/wait recovery and registration still require a valid completed source.
There is no Hook completion loop, extra host call, retry, worker, poll or timer;
the existing deadline/parent resumption remains the recovery boundary.

The parent arm names the original Task and one through eight distinct actual
reviewer UUIDs. Parent, wait and hook collection resolve each reviewer against
the current issued selection and saved exact bindings. The admissible order is
the current selected requests in prepared order, followed by never-selected
initial slots in their original prepared order; a requested subset preserves
that order. Superseded selected slots and retained originals are not fresh-source
fallbacks. Complete new dispatches still require the full prepared slot set;
subsets reuse already bound slots. Collection response slot numbers are one-based
positions in the requested reviewer list, so two sources with the same local
slot number remain distinct. Native source slots and registration-batch order
are unchanged. Genuine connected MCP caller
metadata independently establishes the current parent and turn. Immediately
after dispatch, before ending that parent turn, this arm may persist exact new
child bindings under the strict started/sole-own-turn rule above; a prior
request, reused/interacted child, missing creation context or known conflict
prevents fresh initial admission. Later calls reuse saved exact bindings or
version-two tracking assignments and recover/observe missing answers once.
Only explicit pre-send arm admits a new continuation boundary. Normal wait already performs binding/collection;
the separate parent arm serves authorized workerless preparation or explicit
missing-source recovery, not an additional parent poll. It also reconciles an
interrupted publication only against its saved intent, exact prepared path and
complete matching bytes. This explicit recovery settles the existing state;
it never reads the answer again from the host, recreates the file or retries an
unknown effect. Missing, partial or conflicting residue remains `save_unknown`.
Automatic hook/wait collection and read-only inspection preserve that unknown
state until explicit parent recovery. The parent arm returns bounded
collection/unavailable facts without answer bodies and starts no worker/timer,
correction send, registration or completion.

Collection therefore uses the same bounded operations with waiting OFF,
unavailable, parent-managed or workerless. Lost hooks and answers received before
binding use exact recovery after binding. Unrecoverable or uncertain work is
not complete; the existing ten-minute wait deadline or parent resumption
handles confirmation. Add no timer, resident monitor, hidden retry or numerical
usage-hook dependency. Setup selection, hook preparation, host trust/execution,
collection, correction sending, Git and Task completion remain distinct
permissions. Optional host model/Skill/method facts stay unknown; this contract
does not claim runtime hooks enabled or an unverified host activated.

#### Worker-Launched Initial Reviews

For an authorized integrated snapshot, the owner may select
`--launch-reviewers` on the [delegated verification offer](runner-execution-specification.md#delegated-integrated-verification).
This requires authority to create the independent reviewer chats and send
their issued initial requests, enabled project review waiting and effective
answer collection. The optional `--reviewer-model` and `--reviewer-effort`
apply to this offer's reviewers and require the launch option. Their values
record requested settings. An offer without reviewer launch ends at the
published preparation. Reviewer launch alone ends when the originals are
ready. The owner selects `--auto-finalize` together with reviewer launch
to entrust the existing integrated finish and its result notification to the
worker. Each saved offer retains the authority granted at issuance.

A qualifying Runner PASS and its exact current integrated preparation admit
one independent reviewer for each issued request. Publication fixes the worker
as the assignment source for every initial slot, including the interval before
any reviewer starts. Parent dispatch admission rejects these slots. Binding
and result registration require the actual reviewer and first turn recorded
for that slot's launch intent in the selected attempt. Before launch the worker
binds each slot to its request, Packet, preparation and execution/target
basis. It records the actual chat and first turn supplied for that slot.
The recorded intent and the returned IDs distinguish slots even when issued
texts are identical or answers arrive in reverse order. A partial start,
restart or lost response keeps the original assignments. An outstanding launch
with an unknown effect goes back to the parent for inspection.
While the original caller holds the reservation, a temporary failure in a
pre-dispatch check can be retried. Issuing the request requires the same
reservation and current authority. If a local lock delays this check, the
worker confirms the chat is still empty before resuming it or sending its
first request. A confirmed refusal before dispatch records the reason on
that slot. Once the host request has been issued, a lost response
consumes its reservation and requires reconciliation.
If the host confirms an existing turn before sending the initial request,
the slot retains `binding_mismatch` and its consumed send reservation.
Each new host effect requires a current Runner result, Git target, integrated
preparation and issued slot. A parent re-presenting the ready handoff during
collection receives the current readiness judgment. A refusal of the
preparation carries its original reason and recovery action.

The worker checks the public history of each assigned chat for its sole first
turn, the exact issued request and its complete final answer. Each accepted
original retains the worker as its source under the
[collected value contract](database-design.md#collected-answer-value-schemas).
Valid `changes_requested` and `unable_to_review` answers retain their full
payload and keep their ordinary gate effect. If all originals are available,
`answers_ready` makes them available to the existing integrated finalizer.
Registration, commit and Task completion remain separate operations.
For an auto-finalizing offer, the worker submits the confirmed initial
originals through its bound finalization intent. A repair request or
inconclusive verdict is registered and returned to the parent with the
actual gate result. On success, the same parent receives the registered
reviews, the published local commit and the recorded Task outcome.
If answer collection becomes unavailable after the originals are ready,
the worker stops automatic finalization. While delivery is authorized, it
reports the observed registration, commit and completion stages and the reason
to the original parent once. A result already recorded before the change is
still deliverable. During report preparation the worker retains the result
of every Git ignore check for the Packet, the original files and the project
state directory. If any location is confirmed unignored, it leaves the send
right unused. If a check is unavailable, it retries the report under current
authority.
Once the originals are collected, re-presentation checks the same bound
report before registration, during partial finalization and before delivery.
The parent may end its turn when the worker can continue the original
intent or deliver its actual blocker. A confirmed unignored location returns
`handoff_ignore_required` and preserves the outstanding work and send right.
An inconclusive read keeps the re-presenting parent active for reconciliation.
Once the original paths are eligible again, the same offer resumes from its
recorded stages. A damaged original remains reportable with its available siblings.
Both finalization and slot-attention notices advise the original parent to
identify the cause and expected condition, inspect other affected entry points
and states within the Task, and verify the fix before rereview. Include this
advice only for a current change request. Use the native effective judgment
after registration. Before registration a delegated original must match its
issued slot, reviewer, turn and saved bytes. Loss of the last such basis removes
the advice from an otherwise deliverable slot notice. A compact notice can
carry the advice even when its omitted facts cannot demonstrate registration.
Reading existing results for delivery grants no collection or registration right.
A confirmed database read conflict while checking the original inputs or
the Task at a stage boundary leaves the same offer available for recovery.
The worker rechecks the intent and authority before continuing an undispatched
stage. If a read-only Git command cannot start or its response is temporarily
unavailable, the same check protects the registered reviews and the saved
candidate. Once the branch and candidate match, the worker can publish that
candidate and complete the Task. A confirmed change of target stops publication.
If a read conflicts while assembling the result after execution or
building the notification, the worker reads the report again. It retains the
operation's error and the recorded stages, including any outstanding dispatch.
After the final idle-parent read, the worker rechecks delivery authority and
the actual materials it will use. It confirms the bound initial preparation,
current Task and round, Git ignore coverage for the issued files, and the
physical and recorded evidence supporting the report. Any confirmed ignore
loss observed while reading a Packet, original or sidecar refuses the whole
notice, even when an individual fallback read later succeeds. Replacement of
the Task target or round closes the old finalization offer's unused send right.
An independently deliverable slot-attention notice may retain its existing
slot facts and omit repair advice when the original target or repair basis
has changed. It still requires delivery authority and applicable ignore
coverage. After reading the materials and selecting either notice body, the
worker confirms that delivery is still authorized before recording its send
intent. A confirmed withdrawal leaves the intent unused. An unavailable
authorization check defers delivery for fresh observation under current
authority. Fixed failures before preparation follow the
[Runner notice contract](runner-execution-specification.md#delegated-integrated-verification).
While checking the local basis for a finalization notice or slot-attention
advice, a temporary failure to read required state leaves the send right
unused. The worker releases its dispatch lease and repeats the observation
under current delivery authority.
If saving the send intent encounters SQLite contention, the worker confirms
that the write rolled back before releasing its lease and repeating the checks.
The final report uses the Task outcome observed after the last parent read.
The reservation binds the exact selected source body to the original parent,
notification and pre-send turn. It records the exact initial Receipt IDs only
if the actual body includes those IDs, the effective registered repair fact
and the repair guidance within the parent read limit. Other current reservations
record an explicit absence of this proof. Older reservations have no proof
field. Correlation of a shortened event does not establish its unseen evidence.
The worker rechecks shutdown and any applicable monotonic deadline immediately
before calling the host. A committed reservation remains consumed if stopping
at that check. After a host response, recovery records the bounded transport
outcome or receipt without another send.
Ownership release by the original, confirmed Task completion
permits delivery of that result. A reconstructed report includes observed maintenance
warnings and lists `prior_maintenance_warnings` in `unavailable` when
earlier warnings cannot be recovered. The recorded stages retain their
observed outcomes.
If an earlier collection issue already required a parent notice, the
parent continues through the existing finalization command after recovery.

An invalid format leaves the slot unregistered and retains its bounded
failure. The original parent decides whether to request a follow-up, including
when answer correction is enabled. Once the worker has accounted for the
issued slots, its single authorized same-parent attention notice lists each
affected slot and reason in `review_issues`. That notice has
`status=attention_required` and `reason=review_answer_attention`.
If the worker cannot observe the parent's eligibility for the notice or
confirm its receipt, it continues collecting running siblings from their
assigned turns. The saved notification state governs any later dispatch.
Only the live sender can match a variable finalization or slot-attention
notice against the [structured receiving event](#structured-parent-notification-receipt).
Losing its exact attempted body leaves receipt unconfirmed and never
permits a resend. A previously saved receipt remains valid.
After a temporary history-read failure or confirmed SQLite contention, the
worker rechecks authority and the saved slot before reading the same turn
again. On restart, the saved chat and first-turn assignment identifies the
turn to recover, including before the first parent notice. A temporary lock
while checking collection permission, the Task or the review target leaves
that assignment and any saved original available for reconciliation.
Retrying a write after contention requires a confirmed rollback.
A rolled-back launch reservation can be acquired while the slot is still
unused. Once the host returns a chat or turn ID, recovery of its record
uses that ID and the original reservation. A lost write reply requires
reconciling the saved result. If collection remains pending, the parent can
present the original offer to resume it. The notice distinguishes `collection_pending`,
an uncertain launch and a still-running turn. Recovery preserves the original
send fence and any completed sibling answers. A temporary failure to read a
notified slot preserves its last known running or collection-pending status.
Once all originals are confirmed,
the same offer returns `answers_ready` even when the earlier notice has no
confirmed receipt. The reply retains its actual transport and acknowledgment.

Each request for reviewer history requires current collection permission,
including empty-history checks on a new or resumed chat and each page of an answer.
When a complete, uniquely identified final answer exceeds the collection
limit, the worker retains its source identifiers and capacity refusal only.
Capacity, privacy, binding and uncertain save or registration outcomes retain
their distinct collection classifications.

#### Exact Collected Registration Inspection

After a lost registration response, public
`task show <Task> --audit --collection-preparation <preparation-id>
--collection-submission <sha256-digest>` inspects only that exact dispatch.
Both selectors and `--audit` are required together; malformed/partial selection
is `invalid_argument`. Ordinary show/audit without selectors retains its shape.
The added `collection_registration` is exactly `{status,preparation_id,
submission_digest,current_basis,entries,reason}`. Status is
`recorded|absent|conflict|unknown`; current basis is nullable Boolean, entries
are the complete slot-ordered inventory of at most eight, and reason is null or
a fixed diagnostic. The canonical inventory has a 32,768-byte cap.
Each entry records slot/protocol/Receipt, project/Task/Contract and five-field
target, source preparation/nullable continuation, actual reviewer/turn/message,
basis/original/payload/submission digests. Collected-only turn/message/basis/
payload facts remain null for legacy entries.
This lookup includes exact historical registrations after target advancement;
`current_basis=false` never refreshes their authority. A complete matching
inventory proves the recorded effect. Snapshot absence, conflict or unknown
alone never proves rollback or authorizes replay, a recent-ten search or another
send.

An outer finalization reservation can precede the actual registration dispatch.
For an exact absent inventory, the retained finalizer may establish that no
registration was issued only by freshly admitting the complete all-collected
submission and observing every exact source's registration as
`not_started` with no submission digest or Receipt ID while holding all source
leases under its finalization lease. Missing or partial source coverage, a
retained legacy item, changed basis or any dispatched/registered source does not
qualify. This proves non-dispatch, not rollback, and resets no saved state.
After releasing those source leases, the same public writer must reacquire and
recheck them before marking dispatch; an intervening writer prevents duplicate
registration. Conflict or unknown inventory retains the existing refusal.

For sources already marked `dispatched` or `unknown`, the retained finalizer may
instead request settled-effect recovery through the same public writer. The
internal request identifies the exact preparation and submission and requires
the existing non-null finalization basis; it is intent, not proof. Admission
must cover the complete all-collected submission, with every exact source in
one of those two states, matching the submission digest and naming no Receipt.
All source leases remain held through the fresh core writer transaction,
connection close and source confirmation, excluding cooperating in-flight
registration of those sources.

Inside that transaction, current identity, ownership, Contract, preparation and
target admission must still pass. The writer must establish absence of the
exact dispatch header and entries, source rows for that preparation/submission,
and any registered source with a submitted reviewer/turn/message identity.
Partial or conflicting residue is never repaired or adopted. Any relevant
continuation must remain prepared, and captured originals being registered
must name no existing Receipt; retained historical Receipts outside that
submitted batch keep their existing rules. Only this complete fresh proof
permits the existing atomic registration once. Source intents remain
dispatched/unknown until normal confirmation records the committed Receipt;
they are never reset to `not_started`.

This proof concerns settled effects in the currently admitted canonical state,
not historical non-commit across an arbitrary database restoration. Known
identity, binding or restore conflicts, changed basis, incomplete or mixed
submissions, busy leases, unreadable state and any registration residue remain
closed. First-time registration still requires `not_started` sources; a complete
matching recorded inventory uses confirmation only. Neither this recovery nor
the non-dispatch proof adds a normal-loop query, CLI option, schema or separate
finalizer.

The parent-managed `submit` route also supports settled-effect recovery for a
complete all-collected manual submission through the same public writer. It
requires the unchanged current preparation, exact original bytes and complete
execution basis, including current ownership generation. Its internal request
does not supply or impersonate a finalization basis. Matching dispatched/unknown
source intents with no Receipt may proceed only after the same complete absence
proof under all source leases and the native writer lock described above. No
intent is reset, and a prior busy error or read-only absence is not that proof.

If the complete current native inventory already matches every submitted source,
original, target and digest, manual recovery returns the existing Receipts and
Findings and confirms only their source acknowledgements. Any previously
confirmed source Receipt must agree. It never creates another Receipt, Finding
or dispatch, and it reports the current review gate rather than inferring PASS.
Incomplete or conflicting inventory, mixed legacy/integrated sources, changed
ownership or target, unresolved publication, busy admission and unavailable
state remain closed. Ordinary resume does not refresh old answer bindings;
stale ownership requires fresh review preparation under the existing rules.
Recovery uses the retained submission once after investigating the failed or
uncertain outcome; it adds no automatic retry loop, new source metadata or
permission to complete a Task.

For an unresolved outer registration reservation, retained `finalize --check`
adds a read-only `registration_observation` for collected or mixed submissions.
Its closed fields are `version:1`, nullable `preparation_id` and
`submission_digest`, nullable `native`, `sources`, `classification`, and `reason`.
The selectors come from the complete saved submission; `native` is the exact
closed audit above. `sources` is the complete submitted order of at most eight
rows, each exactly `{slot,protocol,source_slot,state,submission_digest_match,
receipt_id}`. Collected source state is `not_started|dispatched|unknown|registered`;
digest match is `absent|matching|different`. Legacy rows use their actual protocol
and null source fields. No partial source prefix or unvalidated native response
is returned. Classification is `not_dispatched|dispatched|recorded|inconsistent|
unavailable`; it describes the observed relation only. Reason is null or
`finalization_unavailable|submission_unavailable|basis_changed|source_unavailable|
native_unavailable|busy|mixed_protocol|native_conflict|native_unknown|
source_native_mismatch`. Complete all-collected sources with absent native
inventory distinguish no source dispatch from matching dispatched/unknown
sources; exact current recorded inventory must also agree with source digests
and any confirmed Receipt IDs. Other valid combinations are inconsistent.

The diagnostic uses existing finalization and source leases in that order,
then the public native audit. It creates no lease file, retries no busy lease,
contacts no host, and performs no registration, confirmation or state reset.
Unreadable, busy, changed or invalid inputs yield a sanitized unavailable
observation. Source/native fields remain empty/null if full admission or lease
cleanup fails. This snapshot never authorizes replay or replaces fresh writer
admission. Normal checks without an unresolved reservation and valid pure-legacy
checks retain their existing shape; this is not a normal completion prerequisite.

#### Collected Protocol Compatibility

Preparation fixes the protocol and request digest before dispatch. Existing
issued save-based requests finish as legacy; restart never substitutes the
installed default. A new continuation has its own immutable protocol tag and
request bases before readiness; tagged collection with a missing store fails
closed, without a legacy fallback. Superseded selected originals transfer
through explicit supersession with unchanged source metadata and both seals;
they require the new batch's exact native captures. A never-selected initial
original instead retains its initial issuance and uses the explicit
[late-initial submission](#collected-review-answers) when it was not captured
during preparation. Disablement cannot turn an
outstanding collected original into a newly selected legacy result.
The existing `save` entry remains solely for outstanding legacy requests until
their supported inventory is proven settled. Unknown drainage is not permission
to remove it. Keep old readers, originals, sidecars and sealed Evidence; remove
no material-retrieval, parent-submit or finalization operation. Current runtime
behavior is owned here and by the linked current database/Evidence owners;
conditional plans retain implementation acceptance, not a runtime fallback.

Legacy migration applies only to a newly fenced continuation. Its declaration,
protocol and request bases remain fixed on replay, regardless of current flags
or settings; an issued legacy or unanchored collected round is never upgraded
in place. Explicit migration while collection is disabled is unavailable before
the new fence. Without a saved dedication or explicit migration, a new collected
continuation under a legacy root is likewise unavailable rather than returning
an arm instruction that cannot succeed. Protocol selection, readiness and arm
consume the same typed dedication eligibility.

### Conditional Review Continuation

The helper exposes `continue --repo <project> --task-id <Task>
--target-generation <generation> --directory <unused ignored directory>` with
the closed selection on bounded UTF-8 stdin. The optional
`--migrate-legacy-reviewers` explicitly establishes future dedication for a new
collected round under a legacy preparation; it changes neither the selection
shape nor old originals. The separate optional `--replace-rejected-answers`
applies only under the
[unregistered rejection boundary](#rejected-unregistered-answer-replacement).
The records-only route permits
this exceptional operation only for an admitted manual preparation; an integrated
locator is rejected before any continuation write and never acquires automatic
finalization authority from records-only invocation.

This closed extension requires its admitted schema and matching preparation;
ordinary commands do not migrate or invent either. Its current storage and
graph rules belong to the [database owner](database-specification.md#conditional-review-continuation-persistence)
and [Evidence owner](evidence-specification.md#collected-answer-evidence).
It adds no public MCP operation, new normal-loop call or Git authority.

The core records an explicit continuation for the complete project/Task,
Contract, captured authority/criteria, target and applicable owner/execution
basis. Its tool-owned `tg_review_continuation_<16-lowercase-hex>` ID binds one
prepared transport root, predecessor, sequence, selected actual sessions and
monotone preparation/registration state. Selected reassessment suspends the old
verdict; any required pending judgment blocks completion. Valid unselected PASS
remains available. Neither timestamps nor reviewer aliases choose a head.

Each Receipt has a positive judgment revision. Revision one has no predecessor;
later revisions require an explicit same-basis continuation and exactly one
predecessor from the same reviewer key and actual session. The complete chain is
validated, including immutable References and applicable conditions. One reviewer
still counts once. Ordinary registration retains duplicate/replay rejection;
only the typed continuation writer may append a successor. Legacy absence of a
session never becomes a binding through inference.

`review_handoff.py continue` takes explicit repo, Task, target generation, an
unused ignored directory and one bounded UTF-8 stdin selection. It has exactly
`version:1` and `reviewers`; one through eight distinct entries have exactly
`session_id`, `action=supplement|reassess`, `prior_receipt_id` and sanitized
`reason` (at most 1,000 characters). Null predecessor is permitted only for a
supplement with no registered judgment. IDs, revision, original paths, judgment,
approval, destination and schedule are derived, not additional caller inputs.
Existing 262,144-byte input and physical-path rules apply. A same-operation retry
observes its saved identity and settled outcomes; it never repeats unknown effects.
Preparation success requires agreement of the current preparation, latest
non-superseded core continuation, physical Packet and digest, request round and
applicable integrated round. The same rule applies to first execution and retry.
An interrupted local save may resume only its proven missing stages at the
already recorded destination. Complete matching Packet bytes may be reconnected;
missing or changed published content and unprovable residue remain unavailable.
No retry deletes, overwrites or selects another destination to escape that state.
Historical success alone never returns current submit/finalize readiness.

Ready preparation publishes an operational locator of its exact Packet/result
references and manual/integrated route. A continuation keeps validated registered
results and exact unregistered originals, creates only selected reviewer requests,
and never rewrites old bytes. A valid saved NG must first be registered under the
existing complete-batch rule. Ambiguous, unavailable or changed original binding
is reported rather than selecting a route or hiding the judgment. Initial legacy
transport remains valid under its existing rules without an inferred locator.

The unchanged version-one judgment is accompanied by machine-owned continuation
Packet context and a version-two save sidecar. That sidecar retains all v1 fields
and additionally binds preparation ID, continuation ID/sequence, selected action
and expected predecessor. Save captures the actual caller, and all metadata must
match the selected session and exact Packet. Submission uses a distinct closed
continuation envelope; missing continuation metadata cannot fall back to ordinary
or legacy registration. Complete new originals and the exact retained inventory
are checked before one atomic core batch. Registered originals are not resubmitted.

An explicit Finding resolution may additionally reference the actual successor
Receipt. It must belong to the superseded same-session chain and match the
unchanged target/Contract. The immutable link also binds the explicit resolution
state; it does not create a verdict or automatically resolve a Finding. An already
resolved Finding may acquire this link without changing its original resolution.
Only a valid link permits that Finding's same-generation fresh-review exception;
unlinked high/medium Findings and every unresolved Finding keep their existing
manual/integrated gate meaning. Existing resolution inputs remain unchanged.

One validated effective-evidence evaluator supplies manual and automatic gates,
Task/Viewer projection and locked completion selection. A complete valid existing
result set precedes new reviewer-activity requirements. An existing matching
wait retains its saved reviewer/turn identity for readiness duplicates and known
cleanup even when qualified judgments remove the need for fresh child reads.
That saved identity never establishes new reviewer activity or authorizes another
occurrence; same-turn and unknown-effect rules remain unchanged. Incidental turn mismatch
alone cannot invalidate a fully bound valid judgment; genuine required-review
failure, interruption or unknown remains distinct and needs evidence-backed
continuation. Old observations and blockers remain historical, never overwritten
by PASS. Changed material or conditions still require a fresh target and review.
An all-completed historical `finalization_reviewer_mismatch` may qualify only
when each observed actor has a validated judgment for the current exact basis.
The ordinary verdict, required-count and Finding gates still apply. Empty
observations and unknown/failed/interrupted execution cannot use that exception.
A current-round mismatch additionally requires its already registered exact
original set and a satisfied current review gate, with every observed actor
bound to a validated current judgment. It can then use the same intent without
new reviewer activity or continuation. The retained blocker is not cleared.
Failure guidance distinguishes same-basis continuation from a changed-material
fresh target, and never treats an unknown effect as permission to replace it.

Manual continuation returns its generated submit command and retains authorized
manual completion. The matching existing integrated intent returns a read-only
finalization command and the explicit Desktop resume command for that exact round. Continuation
retains the saved intent and its commit authority. All successful old
registration, candidate/publication and completion stages remain monotone.
Unknown effects block replacement. The old worker must actually exit and known
timer/send cleanup settle before publishing a new selected-reviewer occurrence.
For a worker-issued preparation, a known qualification refusal creates no
new continuation journal or request journal. First initialization for issuance
is inside the same qualification boundary as the new fence. Previously
observed uncertain effects still require reconciliation.
An earlier target's closed request may remain the latest per-Task request.
Explicit continuation validates that request and its native historical binding
against its own saved basis, separately from the new current preparation basis.
Only a strictly older target with the same project/binding/Task/parent and
proven joined cleanup qualifies; same-generation drift, future targets and
unavailable history remain rejected. Old requests and judgments are not rebound.
If no wait attempt was ever recorded, an exact empty request journal and a
validated older native round may retire its unused preparation without a worker
join. This cannot substitute for cleanup of any recorded wait attempt.
No core SQLite writer spans host I/O or join. Success and invalidation share one
bound send decision; notification identity includes the continuation/occurrence.
Capacity, deadlines, real host metadata and all existing permission gates remain.

#### Continuation Transport And Failure Contract

The machine Packet `review_session_context` version two retains `project_id`
and `execution_id` and adds exactly `preparation_id`, `continuation_id`,
`continuation_sequence`, `selected_reviewers`. Each selected row has exactly
`session_id`, `action`, `prior_receipt_id`; generated reason belongs to the
review request and the bounded core record, not the judgment. A v2 sidecar adds
those first three scalar fields and the selected `action`, `prior_receipt_id`
to the existing v1 binding fields. Actual caller session must select exactly
one row. Original result JSON remains version one and is never annotated.

The continuation submission envelope has exactly
`format="taskgov-review-continuation-handoff-v1"`, `preparation_id`,
`continuation_id`, `continuation_sequence`, `items`, `retained_receipt_ids`.
Items have the existing exact `original_base64` and `binding` members; every
new selected result uses a v2 binding. Retained unregistered original results
keep their existing binding. A nonempty optional `retained_originals` member
is a closed list of `prior_continuation_id`, `session_id`,
`original_result_digest`, `metadata_digest`. It permits only exact captured
old-v2 originals from superseded ancestors; all other mixed-continuation
metadata remains invalid. Both the envelope and native stored capture must
match, and each capture must name exactly one provided original. The helper
derives these references, with no new caller-supplied path or approval input.
Registered retained IDs are derived from the
locator/core relation, not supplied as an unvalidated alternative inventory.
The decoder rejects missing, extra, conflicting or uncaptured mixed-continuation metadata
before the atomic writer. The complete retained/new inventory must still fit
one through eight original slots and the existing input byte bound. The writer
rechecks expected heads and full basis, validates all originals, skips only
exact already-registered immutable originals and publishes one batch.
For a worker-issued preparation, every submitted original used for a new
Receipt must have current proof of the actual reviewer's original dedication.
This applies to selected, captured and late initial originals in both
collected and legacy continuation registration. Legacy `save` records the
original and its binding under its existing admission and creates no Receipt.
A valid capture preserves the original and its binding. A known first-turn
binding mismatch still requires exact proof of the saved first-turn answer under the worker
contract before that reviewer can contribute a new Receipt. Inspection and
acknowledgement retain the exact original, selection and registration checks.
A complete matching current native inventory can be acknowledged even when
later worker progress makes an actor ineligible for a new Receipt.
For new registration, the same attempt's progress stays stable from
qualification through the short native transaction. For both continuation
formats, a refused new registration qualification leaves an unstarted
integrated intent unstarted. Collected registration reserves that intent after
source admission and Worker qualification, immediately before marking any
source dispatched. A recorded reservation or a possibly dispatched writer
still requires its existing recovery proof. When a separate authorized result
registration already recorded the exact collected batch, an unstarted
finalizer may acknowledge the complete matching native inventory and issued
originals. That acknowledgement uses the existing parent and Task admission
without requiring new reviewer activity, Worker eligibility or dispatch.
Its write-free preparation may share one fully validated continuation history
and exact-basis judgment graph across legacy and collected registration checks.
The sharing is confined to the same connection, Task and transaction scope;
source and ownership checks remain, and registration writes end that scope.
Explicitly superseding an unjudged pending round requires exact settled old
effects and worker termination, preserves all required slots/captured originals,
and atomically admits its successor. It cannot erase a saved result from a
newly selected slot: use the existing registration boundary first. Save and
switching share preparation admission through complete exclusive file readback;
obsolete selected contexts fail before creation. Unselected initial slots may
still save against their unchanged admitted basis. Partial Save residue is
unavailable evidence and cannot be discarded as an absent result.

The existing explicit Finding resolution gains optional
`--reassessment-receipt <Receipt ID>`. The owner supplies the existing resolution
summary; the linked successor must have a registered actual original-session
reassessment of that Finding's chain. If already resolved, retain its original
resolution and append the typed link using the supplied sanitized summary.
No ordinary resolution or unlinked Finding gains the same-generation exception.
The same optional argument may accompany the unchanged version-one grouped
stdin input; it applies to every explicitly selected Finding in that atomic
batch. A Finding from another successor chain rejects and rolls back the batch.
An already recorded identical link is not a new resolution or event: the public
operation rejects it and directs stored-state inspection. No blind replay is
introduced.

Schema-29 Receipt acknowledgements/projections add `judgment_revision` without
changing the immutable assertion projection. Current detail lists only effective
heads and adds `judgment_state=effective|pending_reassessment`; bounded recent
history retains predecessor judgments. `review_evidence.continuation` is null
without a current continuation, otherwise exactly `state=pending|settled`,
nullable `pending_continuation_id`, `pending_sessions`, `effective_receipt_ids`
and `suspended_receipt_ids`. Pending required judgments prevent completion even
when the old PASS count would have been sufficient. Current-generation counts
and qualifying passes use heads/unsuspended results; total and recent inventories
remain historical. A valid typed link removes only its resolved Finding's
same-generation fresh-review blocker, never its original row or an open Finding.

Ready/recovery responses identify `continuation_id`, sequence, route,
`retained_receipt_ids`, selected requests and one route-specific submit/finalize
command. A version-two collected continuation also supplies
`answer_collection_arm`, exactly `{tool,arguments,instruction}`: tool is
`review_answer_collect`, arguments are exactly `{action:"arm",task_id,
reviewer_ids}` with the original Task and ordered selected actual reviewers,
and instruction explains the required pre-send observation boundary and
unknown-send limitation. This guidance authorizes neither a send nor a replay;
the caller follows the existing review authorization. It is absent for legacy
and issued version-one continuations. Repeated selection reconciles the admitted operation; it never grants
permission to rewrite files or resend a reviewer request.
An existing `fenced` or `settled` transition with no Packet digest proves that executable requests have
not yet been published. After its known cleanup settles, the first ready
response returns the selected requests with `replayed=false`. Once Packet
publication may have begun, reconciliation retains the no-redispatch rule,
including lost readiness acknowledgements.
Fixed failures are
`review_continuation_unavailable`, `review_continuation_conflict`,
`review_continuation_pending`, `review_continuation_capacity`,
`review_continuation_effect_unknown` and `review_continuation_basis_changed`.
Incomplete old-worker cleanup returns `review_continuation_cleanup_required`;
absence of provable same-worker termination returns
`review_continuation_worker_exit_unknown`. Neither outcome publishes new reviewer
requests or readiness. The exceptional continuation response names the existing
`review_wait_stop` for known cleanup and then the same explicit continuation
invocation for reconciliation; it adds no caller-chosen operation identity,
timer argument or normal-path step. Unknown results direct diagnosis, never
repeat an effect. A saved pending continuation with no transition row is a
recoverable incomplete admission, not authorization for new worker startup.
The response supplies known preparation/registration stage, fixed reason and
next action: supply a missing original, use existing complete-batch registration,
settle a known old wait, inspect an unknown outcome, use a fresh target for
changed basis, or report unavailable legacy preparation. It never returns raw
host/SQLite/path exception detail or treats a lost persistence acknowledgement
as proof of absence.
The helper failure projection includes `preparation_stage=admission|cleanup|preparation`.
It uses `inspect_incomplete_admission` for an unproven admission,
`inspect_saved_packet` for missing or changed physical content, and
`use_current_preparation` for a conflicting or superseded operation; these are
diagnostic next actions, not authority for new effects or file repair.

<a id="caller-owned-review-handoff"></a>

### Caller-Owned Review Handoff

The shipped `scripts/review_handoff.py` has `prepare`, `read`, `material`, `workspace`, legacy `save` and parent `submit`
operations, separate from the taskgov command inventory. All require explicit
`--repo`. The Packet remains context, not authenticated evidence, and the helper
never launches a reviewer or replaces current-state registration checks.
Its independent read-only [wait-basis](#review-wait-basis) operation supplies
current structural admission for the development wait controller. The legacy
[wait-ended marker](#review-wait-usage-marker) retains its separate numerical role.

`prepare --directory <unused-relative-directory> [--reviewers 1..8]` starts
before one explicit Packet-producing operation. Its closed actions are
`target <task-id> --kind ... [--revision ...]`,
`receipt <task-id>` with the existing four manual Receipt fields or
`--from-stdin`, and `recover <task-id>` with exactly one of
`--expected-binding` or `--verification-receipt-id`. They invoke respectively
the sibling public `review target set`, `verification receipt add`, or bound
`review prepare` exactly once. These replace the direct invocations; they do
not add a query. Reviewers default to two; allocated slots are not evidence of
independence or a changed gate. There is no arbitrary-command input.

Preparation captures the complete structured CLI response before LLM display,
bounded to 262,144 bytes in memory; excess is drained without retention. No
envelope, log, stdout/stderr or exception detail is saved or relayed. It checks
the exit/envelope, preparation status, complete Packet shape and exact
Task/Contract/target consistency. Captured stored Contract constraints retain
the existing [read-only privacy compatibility](specification.md#privacy-safety-and-stable-errors),
unchanged; this is not an exception for new caller input or other fields.
Only ready success creates the explicitly
named missing physical directory chain and its exclusive `packet.json`, then
confirms the complete saved bytes and distinct unused `review-N.json` paths.
It returns the Packet path, exact per-reviewer instructions for the saved
protocol ([collected answers](#collected-review-answers) or legacy read/save) and the
selected continuation: parent submit for `prepare`, or the integrated command
defined below for `prepare-finalization`. There is no LLM extraction/serialization, save-path check call,
second normal Packet query, new prerequisite or response-count limit. Only the
complete Packet and later reviewer originals are transport files.

Its result separates `operation_status` (`not_started`, `succeeded`, `failed`,
`unknown`) and `source_exit_code` from `handoff.status`. `source` retains the
target tuple/route/blocking code and recovery binding, or registered Receipt
ID/result/coverage/Contract/target. Existing sanitized warnings remain visible.
The helper's target uses Packet spelling: an absent non-snapshot base is `""`,
corresponding to the Receipt projection's `null`; no identity or target is rebound.
`handoff.status=ready` supplies `packet_path`, `review_requests` and
`submit_command` for ordinary `prepare`. Integrated preparation replaces that
command with its finalization fields below; `not_applicable` is successful without files or requests
(for example, a target requiring a manual Receipt). `blocked`, `failed` and
`unavailable` supply no reviewer requests. `ok`/exit 0 means ready or
not-applicable, not review PASS. A committed operation followed by preparation
or transport failure remains `succeeded`. `not_started` means no source launch;
`failed` covers a confirmed rejection without a state write (including the
public CLI's `parse` rejection). After target dispatch, an `ok=false` response
instead remains `unknown`: the response does not prove whether target/Runner
intent or restart cleanup committed. Preserve `ok=false`, the child exit and
original errors, with a fixed state-inspection warning; do not infer persistence
from an error code. Receipt rejection and read-only recovery retain their
existing `failed` classification. An unusable or lost response after launch
also remains `unknown`, never a claimed rollback. Do not replay a target or
Receipt write. Retain residue, use the existing public-state investigation and
bound preparation-only recovery with a new unused directory when appropriate.

Legacy `save` and parent `submit` require `--packet`, the complete actual Packet file. A caller
that already holds a complete Packet may still use them directly; missing,
display-truncated or differently bound Packets must not reach reviewers.
Prepare, read, save and submit share one pure complete-Packet validator,
including Task verification declarations, Contract scope/acceptance/constraints,
the optional saved `authority_ref`, target/template consistency and display
metadata. Older complete Packets without `contract.authority_ref` remain
accepted without filling that field. When present, it is a single-line string
of at most 500 characters under ordinary privacy validation, not the
stored-constraints exception. No missing required field is filled in.
Incomplete input creates no result file and launches no registration CLI;
stored-constraints compatibility above remains unchanged. These file checks
do not replace live registration checks.

`read --repo <root> --packet <path>` replaces the assigned independent
reviewer's raw Packet read with the display defined below, without a role
selector. Existing saved Packets need no reconstruction or new review solely
because the selector was removed. It validates
the complete saved Packet through the same preparation checks before projection,
using existing physical/ignored-path and bounded-read rules. It then reuses
existing target-capture Git observation and one read-only public `review prepare`
inside this replacement read. Before returning, saved Task, Contract, complete
target and path metadata must equal the current public Packet, and the saved
file must be unchanged. For an older Packet without `authority_ref`, compare
all its existing Contract fields and omit only that new field from the current
comparison; keep the saved bytes and display absent, without reconstruction.
A present reference must match exactly. A stale Contract/generation, mismatched
index, missing objects, unavailable state or incomplete response returns no view.
Malformed public envelope/Packet structures, including nested context/value
validation, report `handoff_response_invalid`. A structurally valid different
Task retains `review_target_mismatch`; valid public errors keep their own code.
It writes nothing and creates no second Packet. Saved-protocol
lookup additionally reads only the admitted structural preparation/collection
records; it never upgrades a legacy request. Its display is compact
UTF-8 JSON plus LF, without shell-codepage conversion or
ASCII escaping of non-ASCII Contract prose. The generated ordinary
independent-review row contains only `result_path` and a self-contained `request`.
For the legacy protocol the request embeds the exact read and save commands and is
directly forwardable; separate `read_command`/`save_command` keys do not repeat
them. No extraction, reconstruction or command matching is required of the parent.
The independent assignment and first-read failure boundary form its stable
opening; the bound read
command and then the save invocation follow in labeled sections. Paths and
commands retain their exact arguments and correspondence. This presentation
does not change steps or require an extra read. A stable request prefix may
permit cache reuse, but actual host/conversation caching, token use and cost
effects are unmeasured; neither padding nor a performance gate is introduced.
The request never supplies the parent's submit
command. Assignment is not an attestation of actual independence. For legacy
declarations, a different or uncertain role requires the existing full-Packet
route, not an inferred declaration. Collected answers instead use the explicit
unable/attestation rules above. Direct complete-Packet transport and legitimate fallback/Tier-0
paths remain available with their existing rules and external approval boundary.

For new staged Git snapshot requests, the reviewer can locate the saved Packet
and the caller's optional snapshot index from the initial request itself. The
request supplies the expected SHA-256 of the exact Packet bytes and the location
of `../material.json` relative to the Packet directory. When the fixed reader
or live Git is inaccessible, the reviewer may read these files within the
existing permissions. The caller supplies the export before dispatch when
relying on this route. Handoff preparation never copies repository content
into the Packet, state store, or export.

The reviewer must match the Packet digest, Task and complete target, authenticate
the base commit and its tree, recompute the stage-0 fingerprint, and inspect the
complete changed entries and diffs against the corresponding Git objects. The
export must cover the governing sections and dependencies required for judgment.
Unavailable live checks remain explicit limitations. Confirmed staleness,
mismatched content or missing required proof prevents PASS. A saved verification
summary retains its preparation-time meaning. Already issued requests retain
their original bytes and collection bindings.

The display adds `context_check=matched_at_read`, sanitized public `warnings`,
`review_material`, and fixed `verification_guidance`. Its `verification_evidence`
comes from that same current public Packet after full context comparison, even
when the saved older Packet omits the optional field. It refreshes the observation
without changing saved bytes; an old saved summary is never substituted for the
current one. No additional public command, parent transcription, or reviewer
lookup is required. Guidance distinguishes the declared expectation from results,
caller attestation from qualifying Runner observation, waiver from execution,
and missing/stale/incomplete evidence from success. It preserves independent
quality judgment and legitimate investigation/questions; neither the summary nor
its successful delivery authenticates execution or proves sufficiency or PASS.
For Git, the existing manifest observer verifies the exact stable index
fingerprint/base or immutable commit/first-parent (root: empty tree), retaining
its path, object-presence, entry and manifest-size limits. Material selectors
preserve every change's kind, ordinal, old/new path, mode and before/after
object ID, comparison base and dependency revision. Snapshot changed files use
after objects; deleted/renamed old paths remain absent. Unchanged dependencies
use the base commit; commit dependencies use that exact commit. Never substitute
ambient HEAD/index/worktree or an enclosing project's same-named document.
Paths are governed-project relative, including nested Git projects. An empty
directory selects that project's root; directory output is directory relative.
Links are link text, never followed; required submodule material remains
unavailable until supplied. Opaque targets require supplied material and binding.

Delivery has two independent **20,000-byte allowances (20 KB each)**: the aggregate unique
before/after and selected dependency body text, and the unique patch text.
These are not per-file allowances or a combined body-plus-diff allowance.
Each individual text range, including a section's serialized JSON text, also
allows up to 20,000 original UTF-8 bytes. KB is decimal (1,000 bytes).
These are selected byte limits, not exact model-token measurements or a
guaranteed 5,000-token ceiling. They introduce no tokenizer dependency or
measured savings claim. The limits permit capacity; they do not pad responses.
A whole-file addition/deletion diff refers to the already delivered body and
operation without duplicating its text; that body is charged once to the body
allowance. Identical blobs share their immutable ID; patches share only after
complete byte equality, including headers and line endings. Patch IDs are
response-local. A body that exceeds its allowance does not consume the separate
patch allowance or prevent a bounded patch from being supplied.

Every response also obeys a separate 100,000-byte (100 KB) transport allowance:
compact UTF-8 JSON plus LF, serialized as an execution `output` string and again
as an outer `text` string, plus 1024 bytes reserved for wrapper metadata.
Instructions, selectors, dependencies, JSON escaping and next commands count.
The generated procedure requests sufficient output capacity at both the
execution tool and outer return for that byte allowance, one response per call
without echoing or batching. Token-based host settings are separate from these
byte limits; 100,000 bytes is not a claim of 100,000 tokens or a measured host
capacity. This model does not guarantee delivery through smaller host caps or
additional wrappers; actual tool truncation is an incomplete delivery to recover.
Even when both text groups fit, combined wrapper overflow switches to a bounded
mapping page and individual body/diff responses, preserving both allowances.
No helper emits a prefix that falsely claims to be its complete response.

Small first reads retain the ordinary complete independent display. Oversized
reads return `status=partial` with fixed commands for context, material guidance
and current verification evidence; workspace guidance is optional. Each section
is a complete JSON document delivered as contiguous UTF-8 byte ranges if needed.
The saved Packet is unchanged. Context retains every applicable field except
the already excluded parent receipt command; current verification evidence is
separate from that static context. Its observation time is not part of a paged
content digest. Each section read repeats complete Packet, target and public
live-context validation. Packet SHA-256 and section/content digests reject mixed
or changed pages. Workspace caller guidance is one bounded response, supplying
the complete template before invocation without allocating a handle during the
read. All required context and result
rules must be received before judgment/save; a navigation response is not them.

The first read provides `collect_command`, `changes_command` and an explicit
`inventory_command`. `--material-details` supplies individual retrieval and
quoting guidance, not an unchanged inventory. Only `material inventory` lists
unchanged locations. It streams the fixed dependency tree, excludes all old/new
changed paths, and returns whole entries in Git byte order up to **20 entries
or 4096 compact UTF-8 JSON-array bytes**, whichever comes first, subject also
to the total response allowance. `start`, `end`, `total`, `remaining`,
`next_start` and a fully bound `next_command` expose every omitted entry.
`material changes` similarly pages complete changed entries at the same Packet
digest and target. Listing is explicitly `status=list`, never relevance,
availability or scope exclusion. Known paths are directly collectible without
listing; unknown locations may use the fixed-revision directory command.

Collection accepts the existing bounded 16 MiB UTF-8 JSON array of validated
project-relative selected dependencies. Duplicate paths collapse in first-input
order. It returns changed entries first, then selected dependencies, with
explicit page coordinates, total counts, Packet digest and selection digest.
Continuation repeats the same selected-path stdin with the generated command;
a changed selection or target is rejected. At most 20 mappings enter a page,
and whole mappings are removed before output if their combined response is too
large. A single overlarge mapping retains its exact selectors and reports
`range_required` before switching to individual reads. No path is silently
dropped from the complete paged sequence.

Each change retains `ordinal`, `kind`, `before`, `after` and `diff`;
absent sides are null. Sources retain path, revision, revision kind, side, mode,
object ID, body ID and delivery status. `bodies` and `patches` contain exact
provided UTF-8 text and original byte counts, preserving CRLF and missing final
newline. Gitlink, missing, binary and absent-at-target statuses remain explicit.
Successful siblings remain usable. `complete` means the full requested
collection was delivered in one response; `partial` means pages/ranges remain
or this is a later page; `incomplete` means unavailable material and returns
nonzero. A valid bounded page returns zero without implying full delivery.

Individual blob/diff/dependency/directory reads return bounded JSON with fixed
`identity`, full-stream `content_sha256`, `start`, `end`, `total_bytes`,
exact `text`, `next_start` and `next_command`. Byte intervals are [start,end),
never split UTF-8 code points, and support huge files and single lines.
A subsequent range must match the retained digest. Reassemble only contiguous
ranges of the same identity/hash; the last page alone is not a full document.
The helper hashes and validates the full stream while retaining only the
requested window. Invalid UTF-8/NUL, missing content, invalid offsets and digest
mismatch fail closed with sanitized failure JSON before text output. Batch
accepts full blob IDs on bounded stdin and returns bounded body pages under the
same aggregate body allowance, with per-ID outcomes and individual recovery.

All material calls retain safe Git isolation: no fetch, replacement refs,
external diff/textconv, optional locks or prompts. Named path arguments preserve
empty roots; host-native shell literals preserve punctuation. PowerShell
substitution doubles the same single-quote delimiter U+0027 or U+2018–U+201B,
without normalizing smart quotes. No caller environment is changed.
Packet bytes are rechecked before collection/list output, and submission retains
its existing live validation. This trusted-local observation is not a lock.

Review the complete changed-entry list and every complete diff, including
additions, deletions, renames and mode changes. Use the existing collection,
listing and individual range commands; follow affected source, tests,
dependencies and governing sections needed for independent judgment. Obtain
the corresponding before/after context, and expand to whole files when needed
or required by the target project's mandatory reading rules. Complete
before/after file bodies are not a blanket prerequisite. A whole-file
addition/deletion diff refers to its body, so that body must be read completely.

Use collection for the first required governing/source/test reads. It may also
provide bounded before/after bodies without requiring recovery of every full
body. Reuse a previous complete body only when its immutable object identity or
exact revision/path matches the current mapping. Filename, summary, previous
review or unknown/truncated delivery is insufficient. Follow newly discovered
dependencies and recover only missing required ranges or material. Project
reread obligations remain. A collection may remain explicitly partial because
unrelated full bodies have not been retrieved; do not relabel that as complete
delivery. Missing unrelated full bodies alone do not block review, while missing
required context or diffs must be recovered or reported before PASS. Listing,
partial delivery, exit zero and complete transport never establish review
coverage or PASS; unrecoverable required material needs a precise insufficiency
report and next action. Mechanical full-stream validation and hashing remain
unchanged even when the reviewer needs only a bounded text range.
No body, patch, dependency list or reading ledger is saved in the Packet, DB or
cache. Save/registration, review judgment, completion, permissions and usage
attribution are unchanged.

`material --repo <root>` accepts only `collect`, `changes` or `inventory` with
`--packet=<path> --packet-sha256=<digest>`, `blob <full-object-id>`, `batch`,
`diff <before-full-id> <after-full-id>`, `dependency <full-revision>
--path=<project-relative-path>`, or `directory <full-revision>
--path=<project-relative-directory>`. The emitted commands include the actual
helper/root/revision; only the displayed placeholders need substitution. No
additional normal help/guide read or caller-built Python program is needed. The full
lowercase SHA-1/SHA-256 selectors come from the material display, not HEAD,
abbreviations or worktree paths. Dependency paths reuse manifest path safety;
the directory-only empty path names the root, including on PowerShell 5.1.
All material actions accept `--start` for their documented entry or byte
coordinate. Collection continuation binds `--selection-sha256`; batch and text
ranges bind `--content-sha256`. The helper permits no arbitrary Git options or
operation. Diff always disables external diff and text conversion. It does not
reselect or attest a target: the existing `read` comparison and final
registration checks remain controlling. `batch` validates the complete bounded
stdin of full IDs (LF/CRLF or a final unterminated line) before emitting a page;
missing and non-blob objects remain explicit per-ID outcomes. Every material
action emits the bounded JSON described above, not raw Git output. Invalid
selectors, paths or input fail nonzero with sanitized JSON and no text prefix.
No body is saved, no parent environment is changed, and no network or Git write
is added.

Diff-fingerprint/external targets instead return `requires_supplied_material`
with no Git-derived delta. The caller must provide complete material and evidence
binding it to the exact value; display success is not that evidence. The generated
request and read output are self-contained together. The request assigns the
independent role under current project authority, supplies fixed read/save, and
requires recovery of missing required fixed-target content after incomplete delivery,
and reporting the insufficiency before judgment if identity or required recovery
cannot be established. The existing read's `result_instructions`
owns whole-target judgment, routes to material and verification guidance, and
supplies format/provenance/Finding declarations plus fixed-save, acknowledgement,
uncertain-outcome and reviewer permission rules. No extra normal read, argument
or parent reconstruction is needed. Moving instructions between these two
already consumed surfaces alone is not a total-input or token-saving claim.
The default read output owns concrete artifact/dependency selectors, normal
collection, reuse conditions and the conditions requiring its optional detailed
read. Collection explains its body/patch tables and recovery of incomplete
delivery using the first read's binding/reuse guidance. The detailed read owns
individual discovery/retrieval commands and their quoting and mode exceptions. Keep cautions at
their applicable retrieval step rather than requiring each explanation exactly
once; neither scope nor material is reduced. Skill guides/internal fingerprint
or version code are not normal
prerequisites; Skill material remains required when actually governing/reviewed.
Unknown declarations remain unknown. Reviewers do not take over Task management,
target resets, evidence registration, completion or transport recovery code.

`save --output <path>` reads one complete original version-1 document with one
Receipt from bounded UTF-8 stdin. Existing decoder/normalizer, privacy, tier and
external-approval rules run before creating any result file. Version, Task,
Contract revision and all four target fields must match the Packet exactly.
The helper then creates the absent file exclusively, writes the original bytes,
flushes them, reads the physical saved file, revalidates it and compares exact
bytes and unchanged Packet input. Normalized values never replace original
bytes. Only all-success returns `{ok:true,status:"saved",path,verdict,finding_count}`.
This is neither registration success nor a review/completion or independence proof.

`submit <path>...` reads 1-8 original object documents completely, surrounds
the unchanged bytes with JSON array framing, and uses the same validation and
aggregate limits before invoking the sibling taskgov entry once through binary
stdin. It passes explicit `--user-approved-reviewer` values unchanged, never
infers approval, and exposes the existing registration output/exit status,
including every Finding. It has no direct DB access or alternate writer.
Submit owns the parent's saved-handoff confirmation: after all dispatched
reviewers end, the parent may invoke its retained command without separately
retrieving save acknowledgements, listing agents/threads or displaying original
JSON. Complete physical originals, Packet equality, applicable session sidecars,
exact digests and final byte rechecks must all pass before dispatch. This
confirms the currently available handoff, not the success of a past save or
reviewer process. A lost save acknowledgement alone does not require another
parent read or replay of save. Known material/quality questions still require
resolution; transport validation never certifies review quality.
PASS and `changes_requested` use this same operation. The ordinary successful
registration response supplies each actual verdict/summary, every Finding and
its IDs (including low severity), and the gate on the registered basis. A
negative review is not a registration error. No result body or save claim is
added to the fixed all-ended notification, and that notification proves neither
saved files, registration, gate satisfaction nor Task completion.
Save and submit each require any applicable explicit approval flag; a saved
file cannot transfer user approval. The writer still rechecks live Task,
Contract, tier and exact target under its existing lock.

Paths are explicit project-relative `.json` paths using `/`, within existing
physical directories. Each must be Git-ignored and untracked; non-Git projects
can continue to use the existing stdin interface but cannot use this ignored-file
helper. Absolute/traversal/ADS/device paths, links/reparse points including
ancestors, nonregular files and multiply linked files are rejected. `.git`,
`.agents`, `.codex`, `.taskgov` and the repository development package are not
transport locations. Only `prepare` may create its explicitly named missing
directory chain after ready preparation; preflight validates the ignored area
before launching the source operation. Existing destination directories are
not adopted. Each missing directory on Windows uses default parent ACL
inheritance; on POSIX it uses mode `0700`. The selected parent must already
permit the intended participants; this does not repair insufficient access.
Existing directory/file permissions and ACLs are not changed. The helper
changes no ignore rule and never overwrites or deletes a file. Explicit
invocation authorizes only that source operation and
bounded Packet preparation, named result creation (save), or existing Task
evidence registration (submit).
File ownership, authorized location choice and retention remain with the caller.

Packet reads are capped at the existing 32,768 bytes; originals and the framed
batch retain the 262,144-byte registration limit. Reads check physical identity,
size and timestamps before/after, and submit rechecks originals before delivery.
These are trusted-local race checks, not isolation against a hostile process
with the same filesystem permissions. The operation does not lock a namespace
or claim protection after its final observation. Ordinary transport adds no
network, reviewer launch, Git write, scheduler, ledger, platform adapter or
automatic cleanup. The integrated operation below owns its separate exception.

Invalid input creates no result. A write/readback failure may leave an incomplete
file, which is retained and never called ready. Correct source data and select
a new unused result path; do not overwrite residue. Submit may perform the
necessary original confirmation after a lost save response, without repeating
save or adopting incomplete/mismatched files. Lost submission responses require public recorded
state inspection before deciding whether any retry is safe. No operation
automatically retries. Preparation, Packet display and result-transport failures
return `ok:false` with a sanitized code
and fixed message, no rejected content or exception detail. An uncertain result
never authorizes a duplicate registration.

For the identified result-input failures above, save/submit also expose the
same safe `field` and fixed reason, retaining the instruction to preserve
originals and inspect uncertain outcomes. Result validation still precedes
file creation or registration, and readback failure may still leave residue.
Other helper failures keep their existing general diagnostics.

Known operational-repository failures during legacy Save admission return
nonzero with fixed `handoff_writer_busy` for a lease conflict, otherwise
`handoff_state_unavailable`, and `save_status=not_started`. No original or
sidecar has been created by that attempt. Once the admitted save body starts,
a repository failure instead returns `handoff_outcome_unknown` and
`save_status=unknown`, including failure on lease exit after successful file
writes. This conservative observation never authorizes retry or removal.
Existing sibling originals and any partial output remain untouched. Other
shared-helper repository failures use fixed `handoff_state_unavailable` and
retain any existing submit dispatch observation. Repository diagnostic text
is never forwarded; unrelated programming exceptions are not reclassified as
safe retries or success. Issued legacy requests and collected-protocol rejection
retain their existing boundaries.

For a parsed `submit` invocation, a helper-local failure additionally returns
`registration_status=not_started|unknown`. `not_started` means all failure
handling remains before registration dispatch; recover the indicated transport
input without a routine core-state query. Missing Packet/original/sidecar input
uses `handoff_input_missing`; invalid, unsafe, changed or inaccessible input
retains its sanitized existing code/field. All inputs must pass together; no
valid subset is registered. At dispatch the status becomes `unknown`: a local
exception/interruption cannot establish rollback and requires existing public
evidence inspection before any retry. A child response/exit is forwarded
unchanged, including atomic rejection, successful registration with a blocking
gate, and post-commit output failure. No wrapper success assertion, retry or new
completion gate is added. Absent/truncated output itself remains unknown.

### Optional Reviewer Verification Workspace

For Git material, the ordinary reviewer read supplies
`review_material.verification_workspace` with only `status=optional` and short
`instructions` describing applicability and directing needed use to the existing
`review_material.recovery_command`. It does not allocate a workspace handle,
inspect temporary-location availability, or return prepare/cleanup commands and
lifecycle guidance. `optional` describes the capability, not admitted availability.
The same validated read with `--material-details` supplies complete workspace
guidance: `status=template_ready`, `caller_language=python`, literal `caller_code`
and `instructions`. The code is a fixed caller template, not an executed script.
Neither view selects a temporary parent, probes its availability or allocates a
workspace handle. `template_ready` means instructions are supplied, not that
preparation or verification succeeded. The detailed response no longer issues
a location-bound prepare/cleanup pair whose parent may expire before use.
This detail read revalidates the complete saved Packet and live target/context
before returning the template. It is conditional on needed retrieval or workspace
use, never a prerequisite for ordinary read/collect/save. Reading remains write-free.
No parent selection, extra argument, environment registration, mandatory test
or additional completion gate is introduced. Both ordinary and detailed
records-only reads omit this capability; opaque targets also omit it.
Records-only invocation rejects both workspace operations.

The caller runs location selection, preparation, its independently selected
already-authorized verification, process-end confirmation and cleanup in **one
host/tool invocation**. The template leaves only the selected existing argv,
timeout and known process-lifetime condition for the caller to supply; it does
not reconstruct project files or choose verification. An empty argv exits before
selection. Its `Workspace` support selects once and retains a cleanup command
before creation; the template prints that command before calling prepare.
The support never launches a command, callback, Runner or background process.
Verification is ordinary caller code and runs only after `ok=true,status=ready`.
Normal return permits cleanup only when the caller has evidence that this
command joins **all** processes using the copy, including on nonzero return.
A direct child exit alone is insufficient. Timeout, interruption, launch error
or unconfirmed descendants leaves process-end confirmation false, so the support
refuses cleanup without filesystem effects. After separate inspection confirms
every process ended, the retained exact cleanup command remains usable.
This is no new process guarantee, mandatory verification or permission grant.
Splitting the old location-bound pair over host invocations remains unsupported
when that host removes its temporary parent between invocations; a stable parent
still works. Two subprocesses within one host invocation do not test that issue.

`workspace prepare|cleanup` requires explicit `--repo`, saved `--packet`, its
`--packet-sha256`, a generated 32-lowercase-hex `--workspace-id` and generated
`--workspace-location` retaining the admitted physical temporary parent and
its identity, bound to that repository, Packet digest and workspace handle.
Use the generated pair unchanged; it is not a custom destination option or
an authorization token. Later processes use that saved location without
selecting again from TMPDIR/TEMP/TMP. A changed environment therefore neither
relocates the copy nor prevents cleanup of its original location.
Older commands containing only `--temp-root-sha256` remain supported with their
original strict comparison against the current selector. They cannot recover
an old path from a digest, search for copies, or silently upgrade the binding.
Both forms together are invalid. A legacy mismatch reports an unconfirmed
location, not proof that residue exists or is absent.
The caller allocates the ID and exact cleanup handle inside the execution
invocation before any creation effect, so a lost prepare response within that
invocation does not require another prepare. Previously issued pairs retain
their exact binding semantics. Loss of the whole invocation or its output may
also lose observation of the handle/outcome; it never proves absence or permits
blind replay, relocation or global discovery. Prepare is exclusive, never replayed into an
existing workspace. It validates the complete unchanged Packet, live Task,
Contract and target generation, then the complete fixed Git material before
creation. It reuses the Runner's bounded material preflight, blob/hash and exact
inventory checks, and rechecks the Packet/live binding after restoration.
Only complete success returns `status=ready`, `working_directory`, exact
Task/Contract/target, material digest/counts and `verification_status=not_run`.
Missing, stale, unsupported, oversized or incomplete material returns no ready
workspace. Linked/submodule/sparse/unsafe target entries retain the existing
materializer's rejection. Nested governed roots with different Git coordinates
are unsupported by this optional helper; existing material retrieval remains
available. There is no ambient worktree/untracked fallback or network fetch.
Git administrative paths in the target are rejected. The new POSIX copy retains
tracked executability (owner-only execute permission); Windows uses its native
file semantics. No existing source permissions change.

The destination is the physical OS temporary directory's exclusive
`taskgov-review-<workspace-id>/target`, outside the governed repository and
without a Git administrative marker in its ancestor chain. The OS temp selector
is resolved read-only to an existing physical path before admission; OS aliases
do not require a user's environment change. All effects use that validated
physical path, never the alias. Prepare and cleanup revalidate the saved
parent's physical identity and safe ancestor chain. Missing, replaced,
inaccessible or linked original parents fail without alternate selection,
environment/permission changes, or automatic discovery/movement. Links within
the destination and source material retain their no-follow checks. It contains only
the complete fixed target. The sibling bounded `owner.json` records the Packet
digest, Task/Contract/target, repo-path digest, handle and physical root identity.
No custom destination, configuration, source/Git write or database row is added.
This disposable copy is not a security sandbox and does not authorize executing
target code. After reading project authority, each reviewer may run their
independently selected, already-authorized existing verification in the returned
directory using normal execution tools. They inspect their own actual results,
including failure, timeout and incomplete delivery, and retain independent
judgment and additional investigation. Neither ready nor another reviewer's
PASS is verification success. Runner trust/Plan, process guarantees and Receipt
registration remain separate; no command, dependency installation or test is
launched by this helper.

After every process using that copy has ended, explicit cleanup validates the
same retained Packet/owner/root, inventories a bounded physical tree without
following links, then removes only those individually revalidated files and
directories. It accepts already-absent as success, and need not match live Task
state that may have advanced since preparation. Foreign/replaced ownership,
links, excessive inventory, timeout or IO uncertainty after observing an
existing copy returns failure with `cleanup_status=retained`. Failure before
its presence can be established returns `cleanup_status=unknown`. Preparation
before successful creation remains `not_started`; confirmed cleanup or absence is `absent`.
These distinguish attempted effects and observed presence, not speculative
residue inferred from a failed command. In particular, `not_started` does not
prove the root is absent or retry safe: a concurrent creator may win after the
absence check and before mkdir. Callers inspect rather than
delete an uncertain tree or blindly prepare again. A failed preparation tries
the same bounded cleanup only for its own newly created root. Process termination
or lost acknowledgement may leave residue recoverable by the retained cleanup
command. No global temporary sweep, persistent execution/log ledger or automatic
verification result is created. Temporary source and ownership metadata are
removed on confirmed cleanup and never enter Packet, Receipt, Task DB or exports.
An error echoes the workspace handle only when it meets the exact ID grammar;
otherwise `workspace_id` is null, never the rejected value. A created root whose
physical identity could not be established is reported retained and is not
automatically removed.

Failures add a closed `diagnostic={stage,reason}` alongside existing codes and
cleanup state. Stages are `selection`, `packet`, `location`, `live_before`,
`material`, `creation`, `identity`, `restoration`, `live_after`, `cleanup`, and
`caller`. The following pairs are recognized; every other operation failure
uses `reason=unavailable` at its observed stage:

- `selection|location`: `parent_missing`, `parent_inaccessible`, `parent_changed`,
  `invalid_binding`, or `parent_unavailable`.
- `live_before|live_after`: `public_response_incomplete` for malformed/incomplete
  public response structure, or `binding_changed` for a changed Packet/context.
- `creation`: `creation_denied`, `creation_conflict`, or `parent_missing`.
- `identity`: `identity_unconfirmed` after creation or restoration.
- `caller`: `process_end_unconfirmed` or `preparation_already_attempted`.

These labels describe observed boundaries, not a diagnosis of all historical
failures. No path, exception text, raw public response, verification output or
secret enters them. The direct lifecycle caller retains sanitized handling of
known domain/input, OS and subprocess failures, including Git-ignore timeout;
it does not rely on the CLI's outer exception wrapper. Interruption returns
`review_workspace_interrupted`, keeps an observed copy retained (otherwise
unknown), and attempts no cleanup on an uncertain interrupted operation.
This includes caller construction: interrupted identity allocation, parent
selection, binding or cleanup-command formatting returns `selection/unavailable`
with unknown cleanup state, no partial cleanup command and no preparation,
verification, cleanup or reselection.
If interruption occurs inside best-effort cleanup after an earlier preparation
failure, it returns that interrupted code with `stage=cleanup`, retained state
and no further cleanup attempt; it never escapes as a traceback.
The shared live-Packet read normalizes malformed envelope or Packet structures,
including nested context/value validation, to `handoff_response_invalid` before
workspace classification. A valid public error or complete-but-different Task/
Packet remains distinct from a malformed response. Parent failure does not authorize recreation, reselection,
environment/ACL changes or elevation. The support refuses repeated prepare on
the same instance, including after failure; it is not a retry engine. Cleanup
uncertainty retains its original meaning and requires inspection before a
later explicit cleanup. No persistent workspace, locator, execution ledger,
network action or new public executor is added. The six-test representative
fixture establishes functional equivalence only, not token/time savings.

### Integrated Review Finalization

The [approved integration plan](review-finalization-plan.md) defines this
conditional execution boundary. The implementation and two independent review
gates must pass before host activation; saving this contract is not activation.

`review_handoff.py prepare-finalization ... target <task> --kind git_snapshot`
is the standard automatic verification entry. The caller supplies one commit
subject. Eligibility requires the exact configured Runner Plan and existing
Git, independent-review, completion and host permissions. Review PASS and
Task metadata grant no permission. Manual `prepare`, `save`, `submit` and
explicit manual completion retain their existing behavior.

On a new integrated target or delegated offer, the caller supplies one
`--commit-message` describing the change in the target project's language.
The subject must fit the 8,192-byte bound for its ASCII JSON string representation
and the complete preparation records, and pass the existing checks for sensitive
text. The Git message itself uses UTF-8. Horizontal
tabs are allowed within a subject, while other control characters are rejected.
A missing, whitespace-only or multiline subject is rejected before target,
offer, Packet or Runner effects. The subject remains bound to that preparation
and its Task and target generation through verification, reviews, continuation
and recovery. Re-presentation cannot replace it. Both parent and worker use
the supplied subject verbatim, followed by a blank line and one final
`Task: <Task ID>` trailer derived from the bound Task. A preparation saved by
an earlier version without a subject retains its original message on recovery.
This includes an ordinary Git target already saved before migration to schema
38 while waiting for a verification Receipt, before an offer or finalization
intent existed. A new ordinary target created on schema 38 or later continues on its
manual route. An integrated Receipt or recovery call for that target is
refused before recording a Receipt or publishing a Packet, even if the caller
supplies a subject at that point. If a restore replaces the checked manifest
before the Receipt is written, the operation stops before saving a Receipt,
even when the staged contents, owner and target generation still match.
Integrated preparation checks its source manifest and verification evidence
against the canonical database before publishing the Packet, saving the intent
and selecting the ready preparation. Each check and its publication are
serialized with [Setup's managed restore](setup-state-specification.md#setup-recovery-evidence-backup-and-viewer-maintenance).
If Setup restores first, the restored database must satisfy the same checks.
Contention stops the affected publication before it takes effect.
Restoring an earlier database and recapturing identical staged contents under
the same owner, generation and subject cannot transfer the earlier
verification result to the new manifest.
If verification evidence changes after the intent is saved, the preparation
returns a failed handoff with no reviewer requests. A Packet file or intent
already written is retained under the existing failed-write recovery rules.
If a delegated Runner passed and the original Packet and unstarted
finalization intent were saved before preparation publication failed, the
original parent can use the authenticated integrated resume operation to issue
the missing preparation. The operation checks the same project, ownership,
target, Runner attempt, Packet and unstarted intent. If the original offer
selected automatic completion, the same hook admits the recovered preparation
to the existing review and completion worker. Once accepted, the parent can
end the turn and receives the worker's result on the same chat. The worker
uses the recovered ID and existing launch records to reconcile any known or
uncertain dispatch. A slot can start only when its record permits first
dispatch. Neither verification nor any previously issued review is repeated.
An originally manual offer retains its parent-managed handoff and returns the
same preparation while its slots are unused. Missing or changed evidence and
earlier downstream effects follow their existing recovery or refusal paths.

Rewriting the Git index, Runner Plan or current Setup and hook configuration
with the same staging or the same file contents can retain the recovered
preparation. An observed physical change requires a bounded revalidation.
A different target, pending merge, changed Plan, withdrawal of permission or
unavailable comparison prevents the affected readiness or publication.
Once a subject-bearing target is captured, a change of execution or ownership
on that same target prevents integrated Receipt admission and recovery, even
when the parent thread is unchanged. An unused offer for different staged
material permits a new ordinary preparation in a separate unused directory.
The captured target retains its subject requirement through a core database
backup and restore. Integrated recovery needs the original, verifiable subject.
An inconsistent finalization intent stops further effects and preserves
completed stages and any saved candidate for recovery.
The operation adds no subject input to the MCP control, finalizer or manual
completion command.

Setup defaults to the single automatic route. The shell stores a pending
offer. The trusted PostToolUse hook joins that offer to the public command
record of the authenticated parent turn, then admits the existing worker.
The parent makes no dedicated MCP call, offer-ID transfer, intermediate
verification query or reviewer dispatch. Once accepted, the worker owns all
stages and sends the result once to the original parent. A missing prerequisite
gives its reason without an older automatic fallback. Explicit manual selection
uses ordinary preparation and can retain authorized manual review waiting.
Integrated ready material carries an observation command and omits
`submit_command`. Earlier integrated preparation and delegation cannot resume
or launch automatic effects.

Integrated preparation requires a current owned `git_snapshot`, an exact
Packet and one set of named original paths. It binds the actual parent,
execution/ownership generation, project/binding, Contract/target generation,
base and fingerprint, existing current branch, Packet digest and original paths.
Capture checks the base/index before and after observation; drift prevents
preparation. References, unstaged/untracked content and ignored local artifacts
are not automatically staged or added, and their presence alone is not drift.

All originals must pass complete-batch file and saved-protocol metadata validation
before any registration. Missing or invalid originals preserve all-or-nothing
registration while reporting each available and unavailable result. The existing
registration, current verification/review/Finding, ownership, ordering and
completion validators remain controlling. Any unresolved Finding requires parent
judgment before automatic commit, even where the manual completion gate would
permit a low-severity Finding. Registration success is not PASS or Task done.
The integrated all-severity check is repeated from fresh evidence immediately
before publication and inside the native completion writer. Retained execution,
owner generation, Contract and target constraints reach both native registration
and completion writers; same-parent pause/resume does not refresh an old intent.

The local Git exception creates one fixed-tree commit with exactly the reviewed
base as its sole parent. It never stages, changes worktree content, creates a
branch, pushes, runs arbitrary commands, or broadens material. Tree construction
uses every validated immutable index object ID and mode under the
[snapshot's streaming contract](#git-snapshot-and-target-binding), checked
against the same fingerprint.
It may first create unreachable immutable Git objects; this is separate from
publishing a commit on a branch and does not assert Task completion. The candidate
ID is retained before publication. The adapter checks the exact current snapshot
and gates immediately before updating only the already existing current branch
with an old-ID comparison, then verifies the actual resulting commit again.
Ordinary index/HEAD writers are excluded during this final comparison and ref
publication. It does not execute hooks, signing, editors or filters; callers
whose project requires them use manual Git completion. A pending merge in the
selected worktree excludes integrated preparation and commit publication, even
after all index conflicts are resolved. The adapter leaves the merge for Git
to finish. Detached HEAD and nested project-relative snapshots also retain the
manual path. For nested projects, manual completion and material reads use
the governed-subtree binding below.

Within one integrated finalizer execution, a successful complete candidate
parent/tree/fingerprint validation may be shared by candidate creation,
publication observation, native completion preflight and the final report.
The internal value binds the actual repository/worktree and governed scope,
full candidate ID, exact expected base/fingerprint and validation rules. It
contains no Task eligibility claim. Initial validation consumes every leaf;
failed, unavailable or changed observations never populate a successful value.
Git source identity, commit resolution/header and tree availability are checked
again when consuming it. HEAD/branch equality, current index, ref/index locks,
old-ID publication, current Task/Contract/owner/target, all-severity Findings,
exact registered originals and native writer admission remain fresh.
The value expires at execution exit, including failure. Recovery and standalone
checks validate any candidate they use anew. Manual calls do not inherit an
active finalizer's value. There is no persistent cache, public bypass or evidence
change.

Registration, commit publication, completion and notification have separate
not-started, successful and uncertain outcomes. A failed later stage never undoes
earlier success. Recovery compares the original checked-out branch ref with
the reviewed base and the validated candidate. A candidate saved before Git's
ref commit request can still be unpublished. If that request might have been
sent, an exact published candidate can settle it. Seeing the old base again
leaves the request unresolved. A confirmed publication still requires the
original branch history, the exact single-parent Git snapshot and the native Task's
Contract, target and execution ownership before completion can proceed.
For a recorded successful publication with an open Task, the original branch
may still point to that revision or to a descendant containing it. Recovery
uses that same validated revision for native completion and freshly checks
its membership before dispatch. Existence only on another branch does not
qualify. Confirmed absence is reported as `commit_observation=not_published`,
separately from the retained successful commit stage; an unavailable or changing
ref/history observation remains unavailable. Neither case completes the Task,
re-registers reviews, creates another candidate, republishes, or rewrites a ref.
An uncertain publication retains its stricter existing reconciliation; ancestry
alone does not settle a dispatched but unconfirmed ref write. Already completed
Tasks are never rolled back by these observations.
Final pre-dispatch observations finish before the completion dispatch is
recorded. If these observations fail, an eligible recovery can still perform
the unstarted native completion. An unresolved native completion dispatch
stays pending in both worker execution and explicit resume. Exact native
completion evidence permits recovery of its result without a second dispatch.
Changed material/base/generation/owner gives no authority to recapture or
reuse older evidence. No raw command output,
environment, exception, original body or notification body is added to durable
operational state. Only structural bindings, references, digests, IDs, bounded
exact reviewer/turn/status observations, closed blocking codes and phases
are retained under the canonical resolver's operational subtree, together with
the explicitly supplied commit subject for new integrated preparations.
Observed failed/interrupted, unavailable or changed reviewer turns remain blockers
on that intent across lost notifications, `--check` and explicit retries. Missing
later host information is not a successful reviewer observation. For unchanged
bound material, the [explicit continuation contract](#conditional-review-continuation)
governs qualified judgment reuse and evidence-backed retirement of named old
failures; it preserves those observations and partial successes. Changed material
or conditions require a new target generation and intent. Ordinary manual
completion is unchanged.
This retention begins with the integrated wait's admission and ordinary child
observations, before another child/parent read, cancellation or scheduled-turn
handoff can interrupt dispatch. A healthy unfinished child is not a failure.
Within each finalization guard check, the same fresh child observation serves
readiness and immediate retention; no separate reviewer-set read precedes it.
Every subsequent effect boundary still obtains fresh observations, including
after deferral. This shares neither observations across boundaries nor a batch
saved only after all children have been read.
On explicit resume, reserve each required reviewer observation durably before
the host read. An interrupted read or a failure to retain its outcome leaves
an unresolved blocker, even after registration succeeded. A later call cannot
use an older completed observation to clear it. Recording another observation
and obtaining a successor judgment for that observation cannot settle the
outstanding read. After the last reviewer read,
confirm the service is open and recheck runtime, policy and the original
active parent command before admitting the effect. Revalidate runtime and
policy after the parent read, even when no new reviewer is selected.
Before resumed registration, Git publication and completion, reconfirm
service availability and the enabling policy after the last material checks.
Renew canonical binding and effective state exclusion before operational
writes, including reservations and settlements on opposite sides of host I/O.
Refusal leaves outstanding reservations unresolved. A service that closes
during claim publication must not launch the recovery worker.
Check current permission before reserving each reviewer observation and
again before requesting that reviewer's history. If permission is withdrawn
after reservation but before the request, release only that fresh reservation
without recording a reviewer failure. Confirmed database contention during
project, source or authority admission stops the operation with `database_busy`.
Before registration succeeds the journal must contain no newly issued Receipt
IDs. A pending dispatch binds the ordered originals, their continuation
locations and the exact retained Receipt IDs, including an empty inventory.
Reject disagreement before writing or acknowledging an existing batch.
Preparation's fresh child reads belong to the same admission and retain the
captured pairs even if later startup fails. A closed ordinary manual wait without
an integrated intent does not pin reviewer turns for a new explicit association.
An unavailable initial read retains the blocking reason without inventing a
turn. A successor judgment for another reviewer cannot clear that failure,
regardless of which read failed first. A scheduled `reviews_ended` return
therefore cannot bypass an already observed failure through retained `finalize`.

The retained `finalization_command` invokes `finalize --repo <project>
--task-id <task> --target-generation <generation>`. With or without `--check`,
it observes only the original bound report, without registration, publication,
completion or host send. Explicit `prepare-finalization ... resume <task>
--target-generation <generation>` uses the same Desktop entry and verified
original parent. A continued round requires its generated `--continuation-id`.
The shell and the effect lease both validate the original round, and replacement
with a newer round invalidates the earlier command and any pending selector.
The report uses the same round and verifies it again before returning results.
It reuses all successful stages, including an exact saved
registration confirmed against the native inventory after a lost response. A
saved initial batch or explicitly prepared continuation whose registration has
never started can register its complete originals after the hook confirms the
bound reviewer turns and current permission. A collected original identifies
its authenticated turn. A save-based original needs an existing exact completed
turn observation from its issuing round. A continuation can use that
round's evidence for a retained original only if the binding is exact
and the observations agree. Before registering on explicit resume, a fresh host read
must confirm the exact reviewer and latest bound turn as completed with
an idle or unloaded (`notLoaded`) thread. An active or error-state thread,
a changed turn, or an unavailable observation cannot qualify. This does not
change the parent command check. This covers every new Receipt in the batch,
including captured or late initial originals in a continuation. Already
registered heads retained by ID require no new reviewer activity.
New legacy registration reserves the outer intent only after
its current qualification is established. A dispatched outer reservation can enter that path if complete
source proof establishes that registration was never issued. For a complete
integrated batch of collected answers already marked `dispatched` or `unknown`,
the authenticated resume may request the same settled-effect recovery as the
retained worker. It checks the original completed turns and current authority
before the writer repeats admission and proves absence under all source leases
and the core writer lock. Neither a busy error nor an empty inspection alone
authorizes a write. An unresolved dispatch stays pending. A dispatched legacy
registration requires its exact native inventory for confirmation. An unpublished candidate
with no Git commit request can advance after observing the original base and
index and rechecking gates with the same old-ID comparison.

An explicit resume returns a `resume_id` derived from the original parent
and command call. For an interrupted automatic registration with a retained
delegation, `dispatching` intent and bound originals, the authenticated hook
hands execution to a service-owned worker after checking the current command,
policy, runtime and round. Ordinary delegation requires automatic finalization
progress matching the issued preparation and initial intent. A manual offer,
unconfirmed delegation or a parent takeover after review-answer attention
does not select the worker. Later settlement of all answers preserves that
takeover. The ordinary finalizer still checks its own admission requirements.
Confirmed nonblocking read contention on the delegation or issued preparation
returns `observation_busy` with `parent_may_end=false`. It starts neither the
ordinary finalizer nor a worker. A subsequent authority read under the
finalization lease reports confirmed SQLite contention as `database_busy`
and likewise stops intake. After intake, confirmed native SQLite read
contention during explicit finalization, including reads of preparation
and continuation records, retains `database_busy` through source admission,
including the second inventory check for an earlier dispatch. This also
applies when rechecking a worker's original assignment before and at writer
admission or reconciling prior originals and legacy registration history.
Ordinary historical inspection keeps its existing unavailable projection.
After a busy batch read, individual reads may recover originals for the
report. They cannot clear the stop or permit subsequent effects. If the
synchronous report itself cannot be read due to database contention, the
hook returns `database_busy` with `parent_may_end=false`.
`resume_accepted` confirms launch only.
`parent_may_end` remains false. Keep the original turn active for the fresh
command and child checks. This path never launches verification or reviewers
and never sends another notification. A busy service, an uncertain claim or
an uncertain start gives no permission to replay the operation. A new explicit
call must still qualify against the retained intent. Both claim and result
must be confirmed absent for that ID before a new claim. Preserve any
surviving record even when its sibling is missing. Service restart never
launches a saved claim. A recovered automatic preparation with an interrupted
registration follows this same registration path after validating its recovered
progress. If that recovery registered the batch and stopped before completion,
the next authenticated resume uses the same worker to confirm the saved
registration and reconcile the remaining Git and completion stages.
The prior notification fence and its result stay intact.
For a definite refusal (`resume_busy`, `service_closed` or confirmed
`database_busy` during claim admission), no worker was
launched by this call. Inspect the existing work or the ordinary read-only
report after it settles. Uncertain claims or starts may have no terminal
observation and do not establish absence of effects.

The existing read-only `finalize` command accepts `--resume-id` with that
64-character lowercase hexadecimal digest. A validated `resume_observation`
for the exact parent, Task, generation, round and call returns `outcome=returned`
with a processing stage, closed reason (null on success) and elapsed milliseconds
alongside current evidence. A successful return has stage `result` and a null
reason. A stopped worker has another stage and a recognized worker reason.
Confirmed contention remains the public stop reason after the contention
clears, even when an earlier original failure determines the diagnostic.
Contradictory pairs and intake-only reasons are malformed observations.
Reconstructed reports with or without this
selector and synchronous resume reports identify unavailable prior
maintenance warnings. Terminal storage
requires a fresh matching project binding and effective Git exclusion.
If either check fails or execution observed exclusion loss, preserve the
business outcome and leave the observation unavailable.
A missing, interrupted, malformed or mismatched
observation, including unavailable project admission or an unreadable journal
for a valid selector, returns `ok=false`, `status=unavailable`, `resume_observation`
with the supplied ID and `outcome=unknown`, and `next_action`. This response
omits the business report to keep the observation from competing for the
worker's finalization lease. Missing output cannot distinguish an active worker
from an interrupted one. After a confirmed interruption the ordinary read-only
command without the selector remains available. Stage decisions always use the fresh
native report. An observation cannot prove registration, authorize a retry,
change a gate or grant completion. Other finalization routes retain their
existing behavior.

Before the automated ref commit request, an ordinary Git publication on the
original branch can supply the revision. The actual commit must have exactly
the reviewed parent and snapshot. It can have a different ID from a saved
candidate, even when that unused candidate is no longer available. Publication
observation checks the actual branch ref first. Candidate material and message
remain required whenever the operation relies on the candidate. While the
original branch remains at the base and no ref request is pending, the report
uses the same candidate validation as recovery. It retains the unpublished ref
observation when a saved candidate is missing or inconsistent, and gives the
blocking reason for that candidate.
When the Task remains open, the existing finalization authorization and all its
gates apply to the completion tail. When the native completion writer already
finished, recovery checks that its recorded Git revision matches the observed
publication and that the original execution released ownership. It can then
reconcile the saved stages without repeating the native writer. A manual
completion uses its ordinary review, verification and evidence requirements.
Manual verification evidence remains eligible under those requirements.
For an issued delegated Runner preparation, ordinary worker finalization and
explicit resume use that exact observed revision for the existing native
completion check and writer. Runner verification retains its original attempt,
Plan, policy, implementation and material requirements. A same-offer replay
observes the same Git publication without issuing effects. Before publication,
the original staged basis remains required for new registration and Git
publication. New legacy and collected registrations require the original
branch to remain checked out at its base through writer admission, even when
another checkout has identical staged content. This applies to version-one
collected originals too. Redirection through an intermediate symbolic ref
invalidates the observation. Through registration admission, each supplied
original, its issuing Packet and any required legacy sidecar must remain
physically present, unchanged from submission assembly and positively
excluded by Git. Unavailable or changed staged material prevents new
registration at the writer, while
exact native confirmation remains available. An ordinary publication alone
cannot admit a new registration.
Recovery can recognize a manually registered initial or continued batch whose
integrated registration stage is unsettled. It checks the original ref before
reconciling the registration. An open Task can still be at its original base.
An exact batch observed after publication can reconcile a registration whose
outer acknowledgement was lost. The worker and explicit resume use the same
readback requirements before continuing completion.
It first compares the required physical originals and their saved source
bindings with the exact native registration for that preparation and round.
Each original remains bound to its issuing Packet's saved location and byte
digest and to its own issued result path. This physical check applies to both
collected and legacy continuations, including originals issued in earlier rounds.
Collected and mixed batches require the complete ordered native dispatch;
save-based batches require the issued originals, their exact sidecars and
native Receipt attribution for the complete round, including retained sources.
Recovery reads the originals and receipt IDs in the confirmed round's order.
An original newly registered in that round remains part of its inventory even
after becoming an effective head. An earlier retained judgment keeps its
separate Receipt reference. A save-based original requiring explicit approval
is available only if its exact native Receipt proves that approval for the
same reviewer, original digest and binding. Later original checks and reports
repeat this comparison against the saved Receipt ID.
Turn observation for new registration applies only when admitting that
writer. An open Task requires the current execution, ownership and native
registration basis. Its existing completion gates still apply and recovery
invokes only the completion tail. A completed Task requires the original
execution's proven ownership release and completion revision for the same read.
Unconfirmed native registration or ref publication grants no authority to
repeat either write. The read leaves active registration admission unchanged.
Exceptional recovery projects the report in the original invocation and sends
no new host message.

A successful registration journal is not evidence that its Receipts survived a
core restoration. Before candidate creation, each publication preflight and
native completion dispatch, the finalizer freshly validates the saved originals
and their complete ordered expected Receipt bindings in the current core.
Another PASS or a same-body Receipt with a different identity cannot substitute.
Missing or mismatched expected registration stops with
`finalization_registration_incomplete`; unreadable evidence remains unavailable.
This check also applies to saved-result readiness, notification admission and
completed/read-only recovery reports. Unconfirmed registration yields
`attention_required`, preserving actual Task/Git observations and successful
journal phases. It never resets the journal, re-registers a successful batch,
creates a replacement candidate or infers historical non-commit from absence.
Existing fresh gate checks and native writer admission remain independent.

Internal finalization reads validate the selected Task, Contract, ownership,
review and verification relationships at each existing fresh boundary. They do
not acquire numerical usage or assemble public display-only fields. Exact
collected-registration inspection validates that same selected Task/review
boundary and exact registration inventory without reading report-only detail.
Public audit and internal numerical consumers retain their separate usage read;
ordinary show/context and registration context omit it under the Task read
contract. Native writer checks, completion gates and report content are unchanged.

Reports distinguish journal intent from observed registration IDs, Git publication
and Task status. Git observation can establish candidate-only, publication or an
unavailable outcome even if the index has changed since the original review.
The observed published ID can differ from the separately reported candidate.
A matched Task can report a verified manual publication while the registration
phase remains unstarted or unresolved. An unavailable or conflicting Git ref
produces an attention report for Git reconciliation. A verified published
revision remains visible if the matched native completion needs reconciliation,
including when a core restore leaves the Task open after recorded completion.
The report directs recovery to the native completion and preserves both stages.
Reports include every registered Finding, including resolved low
Findings, and all available original verdicts/summaries. `completion_gate`, when
present, carries `observation=before_completion`: its retained status/decision
describes the pre-completion check, not the current Task. Its old
`suggested_action` is omitted; current `task_status`, stages, observations and
root `next_action` remain distinct and control continuation.
`registered_findings` covers the report's related Receipt set: the observed
newly registered originals, explicitly retained `retained_receipt_ids`, and
registered reassessment predecessors reachable from those Receipts, including
multiple revisions. It contains each Finding ID once, with its saved resolution
state, including low/resolved Findings omitted by ordinary current gate detail.
`reported_receipts` identifies that set as rows of `review_receipt_id`, `roles`
(`registered`, `retained`, `reassessment_source`) and `successor_receipt_ids`.
Roles may overlap; successor IDs describe direct registered reassessment edges.
These are reporting relationships, not current qualifying PASS judgments.
Each row also has `review_details={status,provenance_version,checks,limitations}`.
Validated version-two provenance supplies `status=available` and the exact saved
`answer_attestation.payload` checks and limitations, preserving strings, order
and explicit empty arrays. Version-zero/one evidence did not record these fields:
it has `status=not_recorded`, its actual provenance version, and null arrays.
Missing or inconsistent required provenance is unavailable evidence, not a
legacy absence or an empty result. Summaries and requested methods never fill
these fields. The same projection covers retained PASS and registered
reassessment ancestors without presenting ancestors as effective judgments.
Unrelated Tasks, target generations and unregistered reassessment selections
are excluded. Missing or inconsistent related evidence returns null report
collections and a named unavailable field, never an empty successful history.
Registration reconciliation, `observed_registered_receipt_ids` and original
summary matching continue to use only the exact newly registered original set.
Registration, post-registration comparison and recovery interpret an original's
immutable source identically. A retained legacy or collected answer belongs to
its source continuation, or to the initial preparation when that source is null;
the current consuming continuation never replaces that identity. The same-body
Receipt from another judgment is ineligible. Reconciliation retains exact
project, Task, target, execution, reviewer and original binding checks and never
starts a writer. Source interpretation alone grants no registration or completion
permission; current-basis, selection and publication checks remain required.
Only after the existing immutable session/original-digest/execution bindings
confirm the complete original batch's registered Receipt IDs may an exact
matching original summary be replaced by `originals[].review.summary_ref`.
That JSON Pointer resolves to one `/reviews/current_receipts/<index>/summary`
in the same response; the original descriptor also carries
`registered_receipt_id`. Reviewer, kind, verdict and summary must match exactly
and the Receipt must appear once. Paths, availability, original provenance and
Findings, registered Findings and resolution states remain visible. Unmatched,
unregistered, unavailable or ambiguous results retain their complete available
summary. This projection never rewrites originals, adds a state read or changes
registration/gates. Direct CLI results and same-parent notifications use the
same report; consumers need no restoration code or follow-up read.
Recorded work uses the
latest checkpoint and recent Task notes with explicit coverage or `not_recorded`;
notes include legacy `note_added` events and every validated non-null `note_body`
in normal Task detail, including combined edits and review-tier changes. Event
IDs, bodies, order and the existing coverage label are preserved; bodyless edits
are not inferred to be notes. It never invents a work summary. Maintenance
warnings remain visible. Missing
current data is named, and no unknown effect is presented as successful.

### Host-Owned Review Waiting

The project service accepts an explicitly configured absolute `--server`
wrapper path or `--server auto`. Automatic selection is read-only and limited
to the local `openai-bundled/codex-app-tools` layout under the supplied Codex
home. It requires the user configuration to enable that plugin and select
`<codex-home>/.tmp/bundled-marketplaces/openai-bundled`, with one exact local
catalogue entry. The selected manifest's three-part numeric package version
identifies the only eligible cache directory. Source/cache identity and wrapper
bytes must agree; missing, linked, malformed, ambiguous or changed material is
unavailable. No newest-version scan, old-version fallback, install or repair
occurs. Project/ancestor plugin overrides may only enable the plugin and/or its
`codex_app` server with boolean true; disabling or overriding other values is
unsupported. Relevant profile or marketplace overrides also fail closed.
This resolver does not replace Codex's effective policy
or host permissions. An explicitly approved wrapper path remains available.

Each automatic host exchange resolves afresh, then validates MCP initialization
and discovery of the requested tool before dispatch. Selection must still match
after discovery. No operation is replayed after an update or failed exchange.
Discovery may use the existing bounded read capacity; mutation requests and
results keep their existing smaller limits. Existing executor identity, effect
journals and process-cleanup requirements apply unchanged. A source change
between exchanges can therefore be adopted without restarting this service;
this does not promise compatibility with a future host protocol or eliminate
host/Node restart requirements. Selecting automatic mode or changing host
settings still requires the existing explicit configuration authority.

The existing project MCP service also hosts the separate
[backup opportunity observer](setup-state-specification.md#asynchronous-backup).
That observer does not depend on review-wait policy being on, reviewer activity
or a reservation. It changes no public review input, executor metadata, timer
or gate. Review-wait completion/cancellation does not stop backup activity, and
backup completion does not stop the service. Host/service shutdown may interrupt
backup under its own recovery contract.

The optional project MCP service owns deterministic waiting for authorized
independent reviews. When its existing policy, availability and authorization
prerequisites hold and dispatched reviews still need waiting, use this service
normally and end the parent turn after confirmed readiness. An explicit user
request for parent-managed waiting remains an exception. Existing dispatch or
result information showing all reviewers ended leads directly to result
processing; do not create a wait or add a status call for that case. The parent
dispatches the unchanged requests, retains the
original Task/Packet, actual reviewer handles and result transport, and calls
`review_wait_wait(task_id, reviewer_ids)` once. The service creates its fixed
same-parent PAUSED heartbeat, prepares the association and starts the ten-minute
check. It returns `{ok:true,status:"waiting",task_id,parent_may_end:true,
replayed:false}` only after confirmed activation and a live worker. That response
permits ending the parent turn with waiting delegated to the service. It is not
Task completion. Failure reporting and ordinary turn ending are separate under
[failure diagnosis and recovery](#review-wait-failure-diagnosis-and-recovery).
A matching duplicate in the same actual turn may
return the same readiness with `replayed:true`, without another host effect.

Setup's explicit `--review-wait on` enables local policy only. Host connection,
configuration, timezone and permission remain separate prerequisites. No Setup
or read-only CLI call creates a reservation, records receipt or changes trust.
The wait input has exactly the original Task ID and 1..64 distinct actual
reviewer references; it accepts no destination, prompt, schedule, automation or
probe ID, path or arbitrary downstream operation. Optional diagnosis
`review_wait_inspect(task_id)` is read-only. Explicit
`review_wait_stop(task_id)` stops that parent's wait and cleans up known effects.
Neither is a routine parent success-path duty or a Task completion gate. The
generated reviewer-only connection preparation follows the separate
[collected-answer host boundary](#collected-answer-host-boundary).

The six earlier controls remain compatible for existing associations:
`review_wait_prepare(task_id, automation_id, reviewer_ids)`,
`review_wait_view(automation_id)`,
`review_wait_direct_delete_start(automation_id)`,
`review_wait_direct_status(automation_id)`,
`review_wait_direct_cancel(automation_id, probe_id)` and
`review_wait_direct_ack(automation_id, probe_id)`.
They are recovery/compatibility controls, not the normal wait procedure.
Their discovery descriptions identify that role and point to the corresponding
normal wait, diagnosis or stop control; normal receipt is automatic. All nine
wait controls remain discoverable with unchanged inputs and execution semantics.
The same service separately accepts [answer collection](#collected-answer-host-boundary)
and [delegated verification](runner-execution-specification.md#delegated-integrated-verification).
Neither operation reserves a review wait.
Normal guidance selects the exact `review_wait_wait` tool in the connected MCP
namespace and reuses an available complete definition; broad catalogue display
or rediscovery is not a prerequisite. Host-qualified names follow the actual
server registration. Missing, incomplete or changed definitions and conditional
diagnosis, stop or compatibility work may need further discovery. This is
discovery guidance, not a restriction on necessary reading or a new gate.
Every control requires genuine executor metadata; wait/prepare/start additionally
require the actual current turn and enabled policy.

Reviewer references are canonical UUIDs or exact returned `/root/...` handles.
Ordinary reviewer state checks use dedicated fresh public `read_thread` lookups
with the minimum current-state arguments, no cursor and no history traversal. Validate every requested
chat ID, latest turn ID/state and chat state; missing, conflicting or mismatched
observations fail closed. For both reads and waits, a non-null turn error
contradicts `completed` or `inProgress`. Reject it before projecting status.
An explicit resume retains the unresolved reviewer observation without the
error body. A completed earlier turn while the chat is active is
not an ended reviewer or an idle parent. Failed/interrupted turns may be ended
but never prove review PASS. Preparation, pre-effect and finalization guards
remain; ordinary observation follows the bounded cycle below. The existing parent status read retains its bounded
public `read_thread` route. Structured handle mapping below and exact notification
receipt checks also use public `read_thread`; UUID references require no mapping/history lookup.
The four purpose-specific readers return only current-state facts, selected validated
dispatch facts, or validated receipt-match/navigation facts. They do not return
raw history to orchestration. Read-only `read_thread` and `wait_threads` exchanges
admit at most 4,194,304 bytes per response frame and nested JSON, with bounded
stdout totals; initialization, requests, mutations and notification sending keep
their 262,144-byte limit. Exact resource ownership and limits are defined by the
[query design](review-completion-design.md#accepted-review-wait-query-design).
Resolve handles only from the admitted parent's structured public
`read_thread.subAgentActivity` records with `kind=started|interacted`,
`agentPath` and `agentThreadId`. The nearest dispatch turn owns the mapping.
Conflicting same-turn mappings, unknown paths, parent-as-child or duplicate
resolved UUIDs fail before a reservation effect. Lookup is bounded to sixteen
parent turns and the host deadline, with matching active first/final parent
observations. UUID input retains its strict direct route. Only actual canonical
reviewer/turn pairs reach durable state; no manual UUID transcription, message
inference, session-log identity recovery or duplicate dispatch is needed.

The single entry first validates the complete current Task/owner/basis, actual
reviewer turns and active caller. A canonical parent/Task request journal records
creation intent before the public host create. The fixed heartbeat explicitly
sets `destination=thread`, genuine `targetThreadId`, PAUSED status, a code-chosen
ten-minute rule and a fixed original-Task recovery prompt. Creation must return
its real ID, then physical configuration readback must confirm that same parent,
rule, PAUSED status and fixed prompt. No assumed slug or display text supplies
an ID. Missing/malformed/lost create results stay unknown and prevent another
creation, including across process restart.

The shared reservation-config reader also accepts the optional host-owned
`model_prompt_sha256` field, only as a string of exactly 64 lowercase hexadecimal
characters. Its absence remains supported. This auxiliary metadata is neither
a model override nor Taskgov identity or success evidence; Taskgov does not
derive or validate its relationship to the prompt, retain it in snapshots, or
send it in create/update requests. All other unknown fields, missing required
fields, binding mismatches and unsafe physical files remain rejected. The same
reader applies to creation verification, preparation/start, updates, stop/delete,
failure cleanup, compatible controls and diagnosis. Admitting this field does
not settle a previously unknown attempt or authorize replay or replacement.

Each confirmed reservation owns an immutable association under the resolver's
canonical `.taskgov/current/review-wait/` subtree; its direct-state sibling
retains timer and send intent/result separately. Preparation rechecks basis and
actual reviewer turns before start. A request journal serializes creation,
preparation, start and subsequent cleanup across competing callers, outside
short database transactions. It retains earlier attempt rows, never overwrites
an unknown intent, and admits at most 64 attempts per parent/Task journal.
The existing process bound of 64 loaded associations remains. Capacity failure
never evicts a worker or authorizes deleting history.

The existing version-two [delete-confirm-send
protocol](#development-direct-review-wake) governs each occurrence: observe
every exact reviewer ended and the original parent idle, save deletion intent,
delete once, confirm its exact receipt and physical configuration absence,
recheck basis/reviewers/parent/cancellation/deadline, save send intent and send
once to that same parent. Failed/interrupted reviews qualify as ended, not as
PASS or available originals. External UI changes are not serialized by the
local writer lease; this is not atomic host compare-and-send.

Managed waits bind the original parent identity, Task, execution/owner generation,
Contract, target and reviewer turns, not the parent's latest turn. Work or receipt
for another legitimate Task does not cancel that association. A busy parent
defers effects within the original deadline. Same-project workers for that parent
serialize fresh checks, deletion, integrated finalization and sending under one
internal OS lease. Each notification still has its own one-shot send intent;
cancel or genuine basis change affects only its association. The explicit legacy
development experiment retains its original-turn restriction.

<a id="review-wait-observation-cycle"></a>

Ordinary observation uses a ten-second cadence for the admitted reviewers,
parent and bounded control state. It retains cancellation, policy/OFF,
occurrence replacement, EOF and deadline handling without repeatedly opening
the core database while its file-change hint and observed progress are unchanged.
A changed physical hint may read the original Task's minimal control values in
one short snapshot, so owner/target changes and saved valid results remain
detectable during review. This is distinct from completion-decision polling;
it grants no eligibility proof, and relevant changes require fresh admission.
The ten seconds bound repeated observation, not a transaction's lifetime.
Connections and read transactions close before a host call or sleep.

Host observation of the exact requested review turn ending is separate from
answer collection and its stored terminal evidence. Collection cannot be a
prerequisite for detecting the event that starts collection. A newly ended
reviewer may trigger its required individual collection; a handled end does not
keep all-reviewer tracking or completion inspection active while another
reviewer runs. Pending individual collection remains explicit. Handled changes
are scoped to the admitted preparation, request and reviewer turn, and cannot
be carried into a new request or reassessment. Existing valid saved-result
precedence remains; unrelated later chat activity cannot invalidate that result.
That precedence includes initial observation setup and reconstruction: a valid
saved result does not require collection-source admission for an active Task.
Control observation and fresh dispatch checks still apply after legitimate
completion releases ownership.

Completion-decision database observation starts only when all required reviews
have ended and the same parent is idle, or existing valid saved results already
satisfy the result-readiness route and that parent is idle. Only outstanding
collection or database reflection is rechecked, no more often than every ten
seconds. A busy parent returns the worker to light observation. Ready results
proceed to the existing completion/notification route and end waiting; a known
review failure takes its failure route. Unavailable observations do not become
ended reviews, and unknown outcomes never become unlimited reflection waiting.
The original due cutoff and outer deadline still apply.

Pending answer collection first compares bounded public-host candidate facts.
Candidate observation honors the separate current answer-collection policy.
An unresolved tracked reviewer keeps this light candidate observation while
another reviewer runs; unchanged host terminal status does not consume pending
answer changes. Frozen results need no new answer probe.
OFF neither reads an answer body nor marks an uncollected answer as handled.
Re-enabling collection freshly admits tracking and permits the same unchanged
pending answer to be observed again. Policy changes discard only transient
comparison/progress hints, never frozen results or uncertain-effect records.
An unchanged candidate does not repeat core admission or answer collection,
except after known pre-lease writer contention when a fresh operational
snapshot still shows watching, no publication and
not-started registration. Generic failures or publication/registration intent
and unknown outcomes never authorize that reset; busy re-observation retains
only the bounded retry request until the next normal poll.
The comparison includes completeness, exact source identity, terminal state and
the full bounded body's digest; the same message ID with newly complete or
changed content is a new observation. These worker-only hints retain no body,
are discarded with the wait or basis change, and are never persisted, logged,
returned, or used as an answer/evidence/validation proof. They do not change
the collection record's privacy admission or `observed_digest` retention rules.
New candidates enter the existing fresh collection admission before adoption.
The collector's actual successful or unavailable host read replaces the
comparison hint, so a different rejected body or a failed second read cannot
mark the earlier probe's candidate as handled.

Ordinary direct-state observation does not acquire its independent OS writer
lease. It reads direct status once per ordinary cycle; checks between host
observations retain in-memory stop and deadline checks without rereading that
snapshot. Actual journal, collection and dispatch effects retain fresh state
checks and cannot use that cycle's observation as authorization.
Direct, request and continuation occurrence observation use short
query-only snapshots; native SQLite busy contention closes
that attempt and defers observation, without inferring failure, stopped state or
permission to delete a timer or send. Other invalid state remains rejected.
SQLite's own read locking is retained. Ordinary direct-record reads and writes
allow up to one second of native SQLite busy waiting so a short observation
does not immediately fail cancellation or result persistence. This bounded wait
repeats no transaction or external effect; timeout rolls back without claiming
the write succeeded. Observation itself retains zero busy timeout.
This observation-only path does not
replace the serialized read/write and fresh Task, binding, reviewer, parent,
cancellation and deadline checks at actual effects. Those checks are outside
the ten-second observation throttle and retain the existing writer and
same-parent dispatch leases.

For ordinary review-only preparation, the fixed direct message identifies the original Task and directs its
existing result processing. It requires no ACK, ID handoff or routine view/status.
On all-ended resumption, normal shared-file processing goes directly to the
retained submit command and its confirmation/registration contract above.
Failed or interrupted children still trigger the ended notification; unavailable
or invalid originals are reported by submission, not silently waited for by
the host. This manual route does not read result files or infer saved status/verdicts.
For an exact integrated intent, after confirmed deletion and before sending,
the worker runs finalization to its next success or blocking boundary. It sends
the actual Task/target, recorded work, verification, original and registered
reviews/Findings/IDs, gates, stages, confirmed commit, limitations and next action.
Failed/interrupted reviewers permit complete-batch registration but stop commit.
Fresh parent/reviewer/cancellation/deadline checks guard every effect. Legitimate
completion and its owner release preserve delivery to that original parent;
unrelated basis drift permits only a bound failure report, never Task/Git writes.
Bound failure notification also rechecks enabled policy, current admitted basis,
idle parent, cancellation, clock and outer deadline after reading the ACTIVE
reservation and immediately before deletion intent. The ten-minute due cutoff
forbids starting a new deletion/send sequence on this route too. Suppression
only after deletion is insufficient. Already-started deletion may settle and
confirmed deletion may precede one fresh-guarded send within the original outer
deadline. Failure suppression retains its existing known-ACTIVE cleanup; it
does not replay pending/unknown effects or change normal due-time observation.
Neither preparing a manual handoff nor merely enabling waiting grants this intent.
When the integrated result reports one or more current-generation requests
for changes, the original parent's notification includes
「指摘箇所を修正する際は、今回のTaskの範囲で、同じ原因の不具合がほかの処理経路にもないか確認してください。」 once.
This includes an available, bound independent original requesting changes
before batch registration, even when another original is missing. A legacy
original whose reviewer key, kind or verdict contains surrounding whitespace
uses the same comparison as registration. Registered
reviews use their current effective judgments. Earlier-generation or
superseded requests, inability to review, and communication or collection
failures alone do not trigger the sentence.
The complete available result is sent in one notification. A history-read cap
is not a send limit and never authorizes omitting work, verification, verdicts,
Findings or other required fields. Source data unavailable for a result remains
explicitly unavailable. Only a demonstrated transport constraint permits an
exceptional incomplete-delivery notice naming the actual constraint, omitted
fields and retained read-only recovery; it is not successful full delivery.
The current local relay's encoded-frame bound is such a constraint, distinct
from any host send limit. No assumed host limit, split send or routine parent
retrieval is introduced.

Delegated-result re-presentation over MCP stdio also admits the complete
JSON-RPC response frame against its existing 262,144-byte bound, including
UTF-8, escaping, request identity and newline. A valid result that exceeds
that bound returns an explicitly incomplete response naming
`mcp_response_frame_limit`, the omitted fields, and the retained
`finalization_command --check` for read-only full-result recovery. It preserves
the observed Task identity, target, registration/publication/completion stages,
Receipt IDs and Task status; incomplete presentation is not full delivery or
permission to end the parent turn. It never repeats a business effect. The
same connection remains available for subsequent calls such as ping. Normal
responses retain their full body; invalid text is not a size-only fallback.
If even the incomplete response cannot fit, a bounded protocol error replaces
that response without ending the connection.

<a id="structured-parent-notification-receipt"></a>

Host acceptance, notification correlation and full-body observation remain
separate. `delivery.source_body` describes complete or incomplete composition
at the source; `delivery.receipt_scope=notification_correlation_only` never
claims full delivery from an identifier or sender-supplied digest.
After settled accepted or
unknown sending, the existing session worker may observe for at most two further
minutes within the original twenty-minute outer deadline. Receipt requires a
new actual turn after the fresh pre-send parent turn, containing the matching public structured
`functionCallOutput` for `codex_app.send_message_to_thread`. An untruncated event
must match the exact same-parent delegation envelope and outgoing message.
For integrated results, a truncated read may establish notification correlation
only when its host-provided prefix contains the complete original-parent,
notification, Task and target identity, matches the visible outgoing prefix,
and the host's original character count agrees. Missing identity, incompatible
truncation, a plain message echo, wrong parent, old turn, different notification
or unavailable read is not receipt. Unseen suffix content remains unverified;
neither correlation nor a matching original length proves that content. Only the
observed turn UUID is retained. Bounded newest-first public history cursor traversal
must reach that attempt's pre-send turn before choosing the first matching receiving
turn. Later unrelated turns do not hide receipt. Missing boundaries, ambiguous or
cyclic pages, exhausted bounds and unavailable reads remain unconfirmed. The
pre-send fence, cursors and event bodies stay transient; restart never resumes
receipt observation. Missing
receipt remains unverified, without an added LLM call, resend or completion gate.
Old explicit acknowledgements remain available only for their compatibility use.

At the ten-minute scheduled check, a new parent turn alone preserves the managed
wait. The existing due cutoff prevents starting a fresh deletion/send sequence.
If reviews are
healthy but unfinished, call the same `review_wait_wait(task_id, reviewer_ids)`
once with the retained reviewers. It validates their same actual turns and
basis, joins/stops the old worker, settles known cleanup, records deletion
intent for its PAUSED timer, confirms deletion, then creates/prepares/starts
the next fresh occurrence internally. If those reviews have ended, cleanup
returns `status=reviews_ended,parent_may_end=false` and creates no next timer.
The same rule applies after an explicit review continuation: its published
round remains the judgment binding while each scheduled wait has its own
attempt, worker, timer and delivery decision. A later actual parent turn may
renew only the latest occurrence's unchanged basis, selected reviewer/turn pairs
and continuation identity after settled cleanup and proven worker exit. It does
not append a review round or redispatch a reviewer. Same-turn calls remain
readiness-only duplicates; a round published without an occurrence cannot use
renewal to start new reviewer activity.
No reviewer redispatch, separate registration, phase choice or manual reservation
management is required. The repeated request is not an automatic retry of an
unknown effect. Changed reviewer identity or an unsettled changed basis requires
explicit recovery of the old association before another wait.

A fresh ordinary target may instead retire the latest strictly older target's
settled wait within that same normal call. Under request writer admission,
validate its exact attempt, request, controller, direct binding, original parent
turn and reviewer pairs; project identity/path binding/generation, parent and
Task must match the new basis. Its actual worker must be confirmed joined and
stopped by the exact owned thread or matching durable exit evidence. Missing
in-memory ownership alone is never exit proof. Send outcome and timer state
must be settled; a known PAUSED timer uses existing cleanup and a deleted timer
is not deleted again. Receipt absence alone does not block this transition and
never permits resend. Unknown creation, sending or timer effects, incomplete
closing, missing/mismatched exit proof and same-generation drift remain closed.
Once settlement is proven, an unfinished ordinary review that needs a new
attempt requires a different actual parent turn. A call from the older
attempt's turn returns `review_wait_unavailable` with diagnostic reason
`new_parent_turn_required` before closing the old request or deleting its
reservation. A later parent turn can start the new wait with the same reviewers.
Only after this proof may the existing cleanup advance the old request to
closed. Revalidate the new basis before creating one new attempt under the same
lease. Retain prior identities and history; never reuse an old judgment or
worker. Interruption after closure can resume from that exact settled record;
an uncertain intent cannot be replayed. Already-ended reviewers keep the existing
`reviews_ended` result without another attempt, timer or worker. The existing
different-parent-turn, same-basis duplicate/renewal and explicit-stop rules remain.
The per-parent/Task request history may retain an older target's continuation
round. A fresh ordinary target selects only an applicable current-basis round;
it never rebinds the old one. Validate the historical native record, unchanged
project/binding/parent identity and strictly older generation. Before retiring
an unused prepared round or replacing older effects, prove the exact latest
request's settled timer/send and actual worker exit. Only then may its monotone
phase become published while its identity, Packet and earlier records remain
history. This later check also accepts the exact joined local worker after
revalidating its identity; failed persistence cannot discard directly confirmed
exit while that owner remains available. Without that owner, valid saved exit
evidence is still required. Same-generation drift, unknown cleanup and missing
exit proof block the fresh wait. A later ordinary attempt uses its own new basis, with no old
continuation identifier and no reused judgments.

Pending/unknown create, arm, delete, pause or send results forbid replay,
competing cleanup and replacement. An explicit stop may clean up only a known
PAUSED/ACTIVE reservation using the same identity and writer admission. Restart,
discovery and inspection never start a worker; a duplicate after restart cannot
claim readiness from a stored active flag. Corrupt or missing associated state
is never repaired from caller text. OFF rejects new waits and reaches bounded
known-ACTIVE cleanup at the next basis check; optional inspect/stop remain
available. Due cutoff, cancellation, EOF and original twenty-minute expiry stay
as defined by the per-occurrence protocol.

Original review requests, judgments, saved originals, registration validators,
Task gates, non-review waiting and legacy markers are unchanged. Only an actually
observed integrated notification turn may be numerically associated with the
retained original execution after completion, under the
[usage contract](database-specification.md#review-wait-decision-attribution).
No resident supervisor or fabricated usage turn is introduced.
Operational state stores bounded structural identities, phases and receipt
turns only, outside core Task/usage schemas and backup inventory. When required
public host facilities or permission are unavailable, disclose that limitation
and continue permitted review transport; do not enable settings, change sender,
use a private API or silently substitute a supervisor. Coupled offline checks
and two independent Tier 2 reviews precede real-host activation; the normal
single-call/end/delete/send/observed-receipt path requires actual host validation.
Fixture success and accepted sending alone are insufficient.

Ready handoff responses retain the original Packet, reviewer read/save requests,
the selected preparation route's continuation command and
`review_wait={status,task_id,wait_tool,guide}`. Its fixed guide
is `references/review_wait.md#normal-wait`, including the applicable permission
prerequisites and conditional recovery links. They do not emit the legacy
`wait_ended_command`; the separately documented legacy helper remains available
only for its retained supervisor context. No mode selection, extra lookup call
or configuration is added to the normal request.

The MCP description identifies effects, readiness and the existing guide links;
the Skill owns caller sequencing. The workflow's Continue After Reviews section
is the single consumer procedure for result handling. Entries expose its direct
reporting condition: a received body matching the original Task/target generation
with `status=completed`, successful stages, actual Task done and sufficient
reporting facts, without unresolved contradiction or action, needs no extra
guide read, routine query or replay. Findings (including low/resolved), warnings,
limitations and `not_recorded` remain reported and alone do not require recovery.
Source labels, correlation, `ok=true`, review end/PASS and send acceptance are
insufficient; incomplete, unknown, failed, conflicting or action-requiring
results use the existing result/recovery routes. This is instruction guidance,
not a change to report fields, runtime completion/delivery or any existing gate.
The procedure preserves all required report fields and
successful stages, routes parent submission only from manual preparation, and
keeps incomplete/unknown recovery conditional. Recovery alone does not require
new review; changed basis and observed reviewer failures retain their gates.

<a id="conditional-external-timer-deletion-reconciliation"></a>

#### Recovery When The Original Timer Configuration Is Absent

An explicit `review_wait_stop(task_id)` may close an exactly bound managed wait
whose last confirmed timer state was ACTIVE or PAUSED. New waits retain a
bounded identifier for the physical automation store observed at creation.
In the same healthy store, the service checks the original automation ID's
directory and configuration immediately before recording `config_absent`.
This records what was observable at recovery time. The earlier proposal
required a host tombstone to establish who deleted an instance. Current host
interfaces do not supply that history, and closing the wait requires only the
narrower observation plus independent worker and send evidence.

A matching, physically present configuration follows the existing cleanup
procedure. A replacement, inaccessible or changed path, missing store, unknown
effect or missing worker proof leaves cleanup unresolved. Records predating
store identification remain readable and ineligible for absence recovery.
The service independently confirms termination of the bound worker and a
settled send state. It records the observation before closing the original
request. Restart after that write can finish local closure without a host
mutation. The ordinary receipt-based deletion and one-send rules still apply.

A delayed notification for a closed or superseded occurrence grants no action.
A later ordinary wait requires fresh admission for its own occurrence. Recovery
does not send a message, register a review, commit work or complete a Task.
See the [observation and crash boundaries](review-completion-design.md#external-timer-deletion-evidence).

#### Conditional Notification Recovery After Confirmed Deletion

This design covers a managed wait whose service confirmed deletion of its own
timer and then lost the opportunity to notify the original parent. Current
releases retain their existing suppression and unknown-effect handling. The
candidate requires a separately implemented, verified one-send record for both
the normal worker and recovery.

For the exact project, parent, Task, owner, target generation, reviewer set and
wait occurrence, the service may finish the **first** notification only when
durable records prove that the send right is still unused. The original due
cutoff governs starting deletion. The original outer deadline, cancellation,
parent and reviewer guards govern sending after deletion. An already resumed
parent can obtain the retained result directly. Recovery creates no timer and
does not repeat deletion or extend either deadline.

A durable send intent consumes the right even if the process died before the
host call. A lost reply, uncertain result, rejection or acceptance without a
correlated receipt permits zero additional sends. A deleted timer, stopped
worker, absent receipt or diagnostic entry cannot establish an unused right.
Older or incomplete records lead to explicit recovery in the original parent.

Show the delivery outcome separately from the review judgments, registration,
Git commit and Task completion. Preserve confirmed stages and identify the first
unresolved stage and its existing recovery action. Only the original completion
route can authorize its remaining work. The [decision table and crash boundaries](review-completion-design.md#confirmed-deletion-notification-recovery)
define the required evidence and permitted action for each case.

#### Accepted Review Wait Query Routing

This routing and bounded-read change is approved for implementation. Each changed
part becomes active only with its corresponding implementation, verification,
two independent Tier 2 reviews and synchronization of the existing owners.
This design-only approval does not claim deployment, increase a runtime limit,
or authorize additional normal-loop calls. Live work state remains in the
public Task CLI.

Public `wait_threads` rejects the calling chat itself, including `timeoutMs=0`.
The worker retains genuine parent executor metadata; changing the sender or
using another chat to evade this restriction is not an alternative. The approved
routing therefore distinguishes the reviewer from its original parent:

| Required observation | Public route and admitted result |
|---|---|
| Reviewer current state | Dedicated bounded `read_thread` lookup for the admitted reviewer; validated chat and latest-turn identities and both states |
| Original parent current state | Dedicated bounded `read_thread` lookup; validated original parent, latest turn and both states, without using turn-item bodies for the state decision |
| Reviewer handle identity | Dedicated structured dispatch/interact lookup under the existing nearest-dispatch and conflict checks; a known UUID skips this lookup |
| Notification receipt | Dedicated structured event lookup under the existing notification identity, pre-send fence and correlation rules |

When a parent's dispatch history spans item pages, handle resolution checks all
pages of the same turn for conflicting assignments before using a match or
consulting an older turn. Partial history, an unconfirmed current assignment or
an exhausted read budget leaves identity unconfirmed and prevents wait creation.

The two state routes use their own admitted target ID while preserving the
genuine calling parent/turn metadata. The host may cancel `wait_threads`, even
with `timeoutMs=0`, on the calling parent turn's normal end; that route cannot
provide post-turn reviewer observation. No failed-wait fallback or automatic
communication retry is added. The parent route preserves active-parent
admission and fresh idle-parent guards before effects. An older completed turn
cannot establish that an active parent is idle. Handle resolution and receipt
remain distinct from state observation; parent resumption alone is not receipt.

All four dedicated `read_thread` purposes share the accepted finite read-response
capacity policy in the [query design](review-completion-design.md#accepted-review-wait-query-design).
Keeping the existing parent reader does not claim that its response always fits
the current capacity. Completely received and validated independent results may
be retained after a later read fails; incomplete JSON is never a successful
result. Missing information keeps every conclusion that depends on it unknown.
Unconfirmed parent state prevents dependent effects; unconfirmed reviewer
identity prevents that reviewer's wait admission; missing receipt remains
unverified. None reverses a confirmed commit or Task completion or authorizes
resending, reopening, or repeating successful finalization. Existing deadlines,
one-send semantics, privacy and quality gates remain unchanged.

Semantic rejection in the parent, identity and receipt routes preserves the
settled read exchange facts. After readiness, a failed parent observation has
the same transient, exact-worker inspection boundary as receipt failure; see
[failure diagnosis](#review-wait-failure-diagnosis-and-recovery). Neither path
adds persistent diagnosis, inferred helper termination or a routine caller read.

#### Review Wait Worker Observations

Separately opted-in [common wait diagnostics](logger-design.md#wait-checkpoints)
retain typed transitions and caught causes with bounded intermediate publication.
They distinguish service cleanup, worker control-flow return, outer join and
exit-evidence persistence. These logs never supply the operational observation
or completion/recovery proof below; missing terminal records remain unknown.
Logging adds no host/DB observation, wait policy, retry, effect or public field.

Optional inspect, explicit stop and the one-shot managed return notification
share `observation` version 1 (notification report: `wait_observation`, or a fixed
labelled JSON line for review-only delivery). `observed_at` is UTC snapshot time,
not the later receiving turn. `identity` retains Task, parent, request attempt
number, automation and probe IDs; unavailable identities remain null.
`request.status=present|absent|unknown` and saved `phase` are separate from
`worker.status=running|stopped|unknown`. Absence, request phase, service response,
Task done, timer deletion, send acceptance and receipt do not prove worker exit
or each other's states. This is reporting, not future MCP availability or
next-Task authorization.

Running requires direct observation of the exact live owned thread and worker
UUID, with matching immutable controller/request/reviewer binding. Stopped
requires an actually started exact thread joined and observed not alive, or
valid same-worker saved `thread_join` evidence. `worker.source` distinguishes
`direct_thread|saved_thread_join|unavailable`; `confirmed_at` labels exit
confirmation separately from snapshot time. `persistence=confirmed|not_recorded|
failed|unknown` separates saving from direct observation. Saving failure does
not negate directly confirmed exit; restart without valid saved confirmation
remains unknown. Start intent, an unstarted thread, expiry, finally/self-exit
markers and successful stop/cleanup alone never prove termination. Missing
ownership, mismatched attempts/controllers/reviewers/workers, corrupt or
unreadable records and contradictory live/exit evidence remain unknown.

Version-two direct operational payloads may retain only an additional worker
UUID, canonical UTC stopped time and fixed `thread_join` basis. Existing probe
and binding digest link this evidence to Task/parent/reservation/reviewer turns.
An additional structural checksum binds that confirmation to its original probe,
worker UUID and binding digest; changing those fields cannot reuse older proof.
This checksum is not authentication of local evidence.
The same protected operational store remains outside core/usage schema and
backup inventory. There is no migration or read repair; old payloads remain
readable without supplying stopped evidence. Only a bounded external join
observer or explicit stop after actual join may save confirmation, never the
worker target or its finally block. Process loss before durable confirmation
leaves unknown; after persistence another process can retrieve confirmation
read-only. Same-worker concurrent confirmation preserves the first timestamp;
different-worker or attempt evidence cannot overwrite or satisfy it.

`delivery` retains timer/send/receipt independently. `runtime` keeps its existing
source-comparison contract. `service` describes only the responding call, or
unknown service availability from a notification worker. `work` is limited to
last direct observations of bound reviewer turns, with their individual
timestamps/status/thread status/ended fact. Other children and verification
processes stay unknown: a Verification Receipt is not process-exit evidence.
Synchronous finalization `postprocessing=returned` means only this worker's
known call returned, not all background work ended. Unobserved work is never
an empty global process inventory. Existing complete results, Findings,
verification, warnings and limitations remain distinct and preserved.

Stop preserves its original operation outcome, adds `operation.status` and
`cleanup`, and observes the same latest attempt without starting/replacing it.
Its legacy top-level stopped denotes cleanup success, not a worker exit claim.
A later observation failure affects observation alone: successful cleanup
remains successful, with no reason to stop again. Failed/partial, already-closed,
absent and never-started attempts retain their actual operation and applicable
unknown/running/stopped observation.

Only return notifications explain that the sending worker remains running and
accepted/unknown send settlement permits receipt observation for at most 120
seconds within the original twenty-minute deadline. Receipt confirmation,
unavailable observation, cancellation and existing deadline/state conditions
end observation. This future rule is not observed exit. Snapshot precedes send
intent: this notification's own send and receipt remain unconfirmed in its
frozen body. No later rewrite, resend, exit-only notification, extra LLM turn,
routine poll/inspect/ACK/stop or new completion gate is introduced. Inspect and
stop do not include this notification-specific explanation.

#### Review Wait Failure Diagnosis And Recovery

Normal project-service failures preserve their existing `ok:false` and `error`
and add one bounded `diagnostic` object. Successful wait readiness keeps its
existing shape. The diagnostic is version 1, at most 2,048 UTF-8 bytes, and has
only the following fixed fields and allowlisted values:

| Field | Meaning |
|---|---|
| `version` | Integer `1`. |
| `stage`, `reason` | Fixed failure boundary and reason. Existing typed bootstrap/host/direct-state reasons are retained, with bounded project, policy and managed-wait reasons. Unknown exceptions use a fixed fallback; exception text is never a code. |
| `local_state` | `not_attempted` or `may_have_changed` for this call's local operational writes. |
| `host_mutation` | `not_dispatched`, `may_have_occurred` or `confirmed` for mutations initiated by this call. Read-only host observations are not mutations. |
| `retained_effects` | `not_inspected`, `absent`, `present_unresolved` or `settled`, based only on admitted observations of saved effects, including earlier calls and workers. |
| `cleanup` | `not_attempted`, `unresolved` or `confirmed`; an attempted cleanup without confirmation remains unresolved. |
| `recovery` | `respect_off`, `check_configuration`, `check_project`, `check_connection`, `correct_request`, `inspect_existing` or `report_and_resume`; these select the applicable recovery below and grant no operation permission. |
| `turn_end` | `report_limitation`: an ordinary turn may end after reporting the limitation and retained continuation, without claiming successful waiting. |
| `host_failure` | Optional closed object for an observed host exchange: fixed `operation=read_thread|wait_threads|automation_update|send_message_to_thread`, allowlisted host `reason`, and `termination=not_attempted|confirmed|unresolved` for its owned helper process/pipes. It is absent when these facts were not observed; absence is not successful termination. |
| `read_failure` | Optional closed purpose projection: `purpose=parent_state|reviewer_identity|notification_receipt`, integer `retained_pages=0..17`, `conclusion=unknown`, and the corresponding fixed `next_action=restore_parent_read|restore_identity_read|retain_known_results`. The count describes complete validated pages held transiently in this scan, not a successful identity/receipt conclusion or reusable current parent snapshot. |
| `hook_caller_relation` | Optional `event_reviewer|other` on an answer-hook `caller_mismatch` rejection of admitted executor metadata. `event_reviewer` means that thread equals the event's `agent_id`; `other` means it equals neither event identity. This is a comparison with event hints, not proof of parent/child relationship, prepared-slot identity or collection permission. |
| `hook_executor_context` | Optional `turn_missing|turn_invalid|turn_embedded_only` on an answer-hook `review_wait_unavailable` rejection with operation-stage reason `executor_context_required`. It distinguishes no executor turn, an invalid turn value/shape, and an embedded corroborating turn without an independently selectable executor turn. |

The rejected hook caller comparison preserves `error=caller_mismatch`,
`stage=operation` and `reason=caller_mismatch`, and never starts host access or
collection writes. An unrelated executor is rejected before slot lookup;
the reviewer candidate uses only the saved-binding admission above. The
diagnostic emits no IDs or raw metadata, retains no new state and itself grants
no retry or alternate caller. Other failures and successful
responses omit the optional relation; after restart, a past relation cannot be
reconstructed from ordinary caller or saved-review observations.

The hook executor-context classification is emitted only by the current call's
executor-turn admission failure, before slot lookup, host access or collection
writes. It changes no admitted alias, shape or conflict rule and reports no
identity, rejected value or raw metadata. The hook-only absent-turn recovery
rule above uses a saved answer source without filling executor metadata;
invalid or embedded-only supplied turns remain admission failures. The vocabulary
retains `turn_missing` for compatibility, without making genuine executor-turn
absence a failure of that hook-only recovery route. Other boundaries and successful responses
omit the field; absence does not establish valid executor context or reconstruct
a past failure. The field grants no retry or alternate caller.

Communication and termination are separate results. Preserve the first fixed
communication reason even if helper termination is unresolved; process exit
zero and joined readers do not repair a timeout, malformed/extra response or
other rejected exchange. Late extra replies remain communication failure.
Termination confirmation requires the existing process, reader-join and pipe
cleanup checks, independently of communication failure flags. When only cleanup
fails, retain `host_cleanup_unknown`. The optional exchange facts survive the
normal preparation/start failure projection and any later timer cleanup; they
do not describe the long-lived notification worker. Mutation wrappers retain
unknown effect semantics and the original exchange facts, never authorize replay.
No response body or exception text enters these fields or durable Task storage.

Frame, stream-total and queue overflow have the fixed exchange reasons
`host_response_frame_limit`, `host_response_drain_limit` and
`host_response_queue_limit`; partial EOF is `host_response_truncated`.
Initialization keeps its smaller admission and preserves an observed capacity
reason. Neither cleanup failure nor cleanup success rewrites that first cause.
Earlier complete validated purpose projections remain transiently available;
unseen alias conflicts, failed final freshness or an unreached receipt fence
leave the dependent conclusion unknown. A failed fresh parent read supplies no
idle evidence. No partial JSON is parsed as a successful page, identical oversized
read is automatically repeated, or known commit/completion is reversed.

On requested inspection only, `read_diagnostic` may expose the first failed
parent-state or receipt observation after wait readiness for the same worker:
its closed `read_failure` and, when observed,
`host_failure`. It is call/process-local, outside the worker observation schema
and durable journals; missing evidence after restart is not reconstructed.
Projection requires the exact admitted latest request attempt, controller/direct
binding, probe and owned worker. Unknown, unavailable, conflicting or mismatched
observation suppresses it. A correctly bound stopped worker may still supply its
transient diagnosis; saved exit evidence alone cannot recover a lost cause.
Semantic rejection of a completely returned parent-state, identity or receipt
response retains that exchange's actual operation and helper termination facts.
A failed exchange keeps its original cause/termination instead; no earlier page,
unobserved operation or generic exception supplies missing success facts.
It never implies that prior registration, commit or Task completion failed and
adds no routine inspect, ACK, resend or completion gate. Existing report stages
remain the evidence for each known successful operation.

`not_dispatched` describes this call only. It never establishes that a previous
reservation or send is absent. Failure before retained-state inspection, or an
unreadable state, leaves `retained_effects=not_inspected`. `confirmed` describes
only the specific host mutation confirmed during this call; it does not imply
review PASS, parent receipt or Task completion. An error after local intent
recording cannot be reported as `local_state=not_attempted`.
Before a fresh retained-state read or an uncertain journal write, invalidate
earlier absence/settled observations. A failed write that may have saved intent
requires existing-state inspection; it cannot reuse a pre-write absence claim.
These rules also cover both answer-collection arms and synchronous collection
inside normal waiting, including binding writes and original-publication intents.
Settled wait state cannot settle unresolved collection effects, or vice versa.
A failed fresh inventory read leaves the
current state uninspected; it does not settle an earlier observed unknown
effect or remove the need to inspect that effect.

Old-wait admission preserves `review_continuation_effect_unknown` for unsettled
timer/send effects, `review_continuation_worker_exit_unknown` for missing actual
worker-exit proof, and `review_continuation_cleanup_required` for a known request
that still requires cleanup. These fixed reasons survive diagnostic projection;
they do not authorize cleanup, replacement or replay. A non-settled fresh cleanup
proof invalidates an earlier absence/settled observation in new-generation
admission, continuation renewal and obsolete-round retirement alike. Previously
confirmed cleanup remains reported separately; it cannot certify worker exit or
settle a later unknown observation. This improves diagnosis, not operational
recovery or evidence of restored automatic completion.

Preparation and start failures retain their original safe stage/reason through
the normal entry point, including an allowlisted failure reason carried by a
successful direct-state summary whose activation failed. Unresolved cleanup or
host effects take precedence when choosing recovery, even when the original
failure was a request or configuration
problem. Unknown creation, activation, deletion, pause and send continue to block
replay, competing cleanup and replacement. Diagnosis never erases a saved intent
or settles an unknown result. The general host-tool failure is not evidence of a
permission denial.

The response and caller guidance distinguish normal policy OFF from unreadable
configuration; connection/discovery failure from project/root/binding admission;
and a read failure from an unknown mutation result. No raw exception, path,
provider body, environment value, executor metadata or rejected value enters the
diagnostic. The existing [privacy contract](specification.md#privacy-safety-and-stable-errors)
continues to apply.

On a failed wait, report the known state, safe continuation, required action and
condition for resuming together. Preserve the original Task/Packet, originals,
reviewer identities and selected continuation. If safe authorized work remains,
continue it. When recovery requires an external change or user action, the
parent may end its ordinary turn after this report. `parent_may_end=false` or a
missing readiness response forbids claiming delegated automatic resumption; it
does not require repeated errors or an indefinitely open turn. Neither turn
ending nor error diagnosis completes the Task or guarantees notification.

Recovery guidance must preserve these distinctions:

- Respect normal OFF; do not enable it or add Setup to the Task loop.
- For unreadable configuration or project admission, identify the bounded
  failed responsibility without disclosing values. Do not infer a connection
  failure, alter ACLs, escalate, bypass checks or change binding automatically.
- For a missing connection/tool, use available public connection evidence.
  Calling the unavailable service's own inspect control is not a prerequisite.
- Recommend reloading the same reviewed service only with runtime-mismatch
  evidence or the established upgrade context. A schema error alone does not
  distinguish a stale resident service from an old deployed package. Preserve
  successful Setup and all saved effects; do not repeat migration.
- When a read fails or a mutation/cleanup result is unknown, preserve that
  uncertainty and use only applicable authorized diagnosis. Do not repeat the
  same failed operation without a changed relevant condition or new evidence.
- Actual all-ended reviews with no conflicting unresolved effects proceed
  through the retained result-processing route. A failed wait never converts
  integrated finalization into manual registration or a different commit route,
  and never repeats successful registration, commit or completion.

Optional inspection includes a read-only `runtime` object with `version:1`, one
loaded-source `code_id` (SHA-256 or null), `supported_schema` and
`deployed_supported_schema` (integers or null), and
`comparison=matching|different|unknown`. It compares startup-captured source
identity against the deployed package without exposing a second digest or path.
The startup entry is bound by executing code-object equivalence; rereading its
source alone cannot establish loaded identity. This identifies an equivalent
implementation, without claiming recovery of the interpreter's original entry
source bytes. Missing or mismatching entry evidence leaves comparison unknown.
`different` establishes a code difference, not permission to reload. An
incompatible or older deployed schema calls for package consistency diagnosis;
it never recommends blindly loading that package. A schema difference alone,
uncaptured imports, mixed source or unavailable reads leave comparison unknown.
The diagnostic reads no Task DB, writes no state, runs no migration and starts
no process or worker. The ordinary inspect path retains its own admitted
read-only association inspection; a stored ACTIVE flag is never live readiness.
On the project service, admitted inspection also includes `backup_observer`
with `thread`, `stage`, and `reason` for that process. Startup admission,
standby, owner readmission, and presence publication are separate observations.
The project lease and last saved event are available in Doctor's
[`maintenance.backup.observer`](setup-state-specification.md).

Conditional diagnosis adds no normal-loop poll, doctor, status or ACK, automatic
restart, alternate sender, private API or substitute supervisor. The development
Hook relay remains separate. Connection, tool call, Hook result, worker readiness,
timer deletion, host send acceptance, observed receipt and Task completion are
distinct evidence; none substitutes for another.

<a id="development-review-wait-relay"></a>

#### Development Review Wait Relay

The source repository may explicitly run a development-only MCP relay to
verify the reservation-reference path into a SubagentStop hook. It exposes
only `view_review_wait_reservation` with empty arguments and pins one
already-authorized test reservation at process startup. It calls the existing
host `automation_update` tool with `mode=view`; it does not create, update,
activate, shorten, pause, or delete reservations. This utility is outside the
installable Skill, Setup, numerical collection, and the ordinary Task loop.

The relay forwards the incoming executor `_meta` unchanged. It requires the
executor's `threadId` and never obtains a substitute identity from arguments,
configuration, the environment, another chat, or the hook event's parent ID.
This is preservation of trusted executor context, not independent
authentication of arbitrary clients that can write to its stdio transport.

Only a validated successful host MCP result and completed process cleanup
permit an MCP text result containing `{}`, the no-decision Hook JSON. Missing
context, host errors, malformed responses, unsupported requests, timeouts, and
unknown cleanup produce bounded sanitized failures, never a successful Hook
decision. Provider text, metadata, environment values and stderr are not
retained or echoed. The relay never treats display text as structured schedule
readback or evidence of reviewer completion.

Preparing code or configuration examples does not enable or trust a hook.
Actual activation requires the existing explicit project configuration and
user-operated host trust boundary. A successful connectivity probe establishes
neither cold-start availability nor all-ended detection, schedule mutation,
parent resumption, or the full review-wait completion gate. The host-owned
workflow above remains controlling until the functional replacement is
implemented and verified.

<a id="review-wait-basis"></a>

#### Read-Only Review Wait Basis

`review_handoff.py wait-basis --repo <original-project> --task-id <original-task>`
reads one admitted current core snapshot for that Task. It never substitutes
the selected Task, initializes or migrates state, reads numerical logs, registers
a usage marker, writes a Task, prepares a Packet or accesses the host scheduler.
It preserves the canonical resolver, physical project binding and current
Evidence validation. Missing, stale or inconsistent state produces a sanitized
failure without a partially usable basis.

Success is exactly `{ok:true,status:"review_wait_basis",basis}`. The closed
`basis` has `version:1`, `project_id`, `project_path_hash`,
`project_binding_generation`, `task_id`, `task_status`, `execution_id`,
`ownership_generation`, `parent_thread_id`, `contract_revision`, `target_kind`,
`target_value`, `target_base_revision`, `target_generation` and
`artifact_manifest_id`. These are current stored structural values. Contract
revision zero retains its existing no-Contract meaning. The owner is a comparison
value, not an executor credential. A caller-created wait ID identifies only the
controller association and cannot replace any current core field.

Failure is `{ok:false,code,message}` with fixed text `Current review-wait basis
is unavailable.` and bounded codes `wait_basis_invalid_arguments`,
`wait_basis_inactive`, `wait_basis_target_required` or `wait_basis_unavailable`.
The existing argument parser retains its own handoff argument errors. No partial
basis or private exception appears in a failure.

The development provider invokes this public helper with fixed argument arrays,
bounded output and a deadline. It admits only the original Task's active review
basis owned by the designated actual parent. It cannot repair missing fields
using saved controller state, a computed filesystem hash, another Task or a
numerical declaration. Existing Task reads and Review Packets retain their
shapes; this helper adds no normal-loop call or completion gate.

On nonzero helper exit, a complete bounded failure with exactly those fields,
types, fixed message and known code retains that code for local diagnostics.
Invalid JSON, duplicate keys, unknown codes, extra/missing fields and success
JSON on nonzero exit are diagnosed as `wait_basis_response_invalid`; incomplete
capture or timeout cannot supply a known helper reason. No raw response or
arbitrary message is retained. A confirmed failure reason survives secondary
child-cleanup failure, while cleanup failure still prevents a successful read.
The provider's control/public failure code remains `wait_basis_unavailable` for
nonzero exit; diagnostic detail does not change existing fallback, notification,
effect guards or replay policy. In particular, `wait_basis_inactive` alone
proves neither Task completion, worker exit nor successful notification.

<a id="development-review-wait-controller"></a>

#### Development Event-Driven Review Wait

The accepted functional replacement moves all-ended decisions and serialized
timer control into deterministic code, without a resident supervisor LLM.
The shared controller, repository, public-host adapter and parent-session MCP
service support the canonical project entry above and retained source controls.
The latter keep their explicit scratch path and legacy timer variants; they
cannot enable the canonical workflow or select its state. Importing or testing
either entry establishes no host connection or delivery. The complete replacement
requires the real-host and synchronization gates in the
[acceptance owner](proposals/review-wait-notification.md).

The controller binds the original project, Task, execution, ownership generation,
Contract, complete
review target, parent and actual dispatched reviewer/turn pairs. A saved
original, intermediate message or SubagentStop invocation is not a terminal
fact. Only an admitted host terminal observation for that exact reviewer turn
can contribute to all-ended. OK, NG, failed and interrupted outcomes all end
the associated review; result interpretation and missing-original recovery
remain separate. A completed, failed or interrupted exact turn qualifies with
an idle, unloaded or error-state thread; an active thread or nonterminal turn
does not qualify. Unknown or mismatched observations cannot supply completion.

Each arm retains its chosen absolute occurrence and confirmed timezone/rule.
Neither a successful display card nor an automation file's update time supplies
a next-run instant. A shortening decision requires the current binding, matching
ACTIVE reservation readback and at least 90 seconds remaining. It emits one
intent for the same reservation and preserves its immutable identity. A parent
check, healthy rearm and terminal cancellation use the same serialized state;
old arms cannot reopen a closed wait. An unknown operation outcome remains
pending until both the prior operation's completion and exact readback are
established, including after process restart. An old readback after a timeout
does not prove that the timed-out operation can no longer take effect.

The development repository explicitly initializes only an injected development store;
ordinary reads do not initialize or migrate it. It retains a closed bounded
state snapshot and operation intent, with a revision check and exclusive writer
lease. No executor metadata, raw prompt, provider response, transcript or usage
record belongs in this store. A host operation occurs outside a database write
transaction and only after its intent has been saved. The lease prevents a
second controller writer from overtaking an unresolved operation.

The adapter preserves genuine executor identity and non-correlation metadata, uses only public host tools
and the documented exact automation configuration file, and returns bounded
structural observations. It never substitutes a stored parent ID as executor
identity. It cannot create a timer or obtain trust. Source-only code does not
authorize changing a real reservation. The parent-session process lifetime,
post-turn call admission, terminal observation, timezone correspondence and
full same-parent wake/stop path remain required integration checks. Deployment
must first connect state through the shared canonical resolver and explicit
Setup boundary; injected test paths are not an alternate production state mode.
Appointment admission checks whole-second schedule precision and the absolute
occurrence against its named timezone, rejecting ambiguous clock times. UTC
needs no external timezone data; other zones require the runtime's IANA data.
Missing data produces an explicit refusal, never an inferred fixed offset.
An explicitly configured existing TZif directory may supply that data through
the candidate process's standard `PYTHONTZPATH`; this does not authorize an
installation or shared environment change. Each production-transport view
checks the inherited Node runtime's current Intl timezone for ACTIVE admission. Missing or changed
zone information prevents an ACTIVE mutation; same-host equivalence still
requires the real-host check.
Stop-only inspection may retain the original zone as an identity value when
current zone information is unavailable or has changed. It explicitly marks
that observation as cleanup-only and can authorize PAUSED, never ACTIVE,
readiness or a timing decision. Immutable reservation identity and fresh status
readback remain mandatory, so a timezone problem cannot prevent an otherwise
admitted same-reservation stop.

The development MCP entry point pins the original Task, existing reservation,
expected host zone and one scratch store at startup. Its explicit `prepare`
call accepts only the actual dispatched reviewer IDs and genuine executor
metadata. It captures their actual turn IDs, reads the current Task basis before
and after host observation, and exclusively creates the store only for a matching
PAUSED reservation. It neither creates a reservation nor overwrites existing
state. Discovery, view and restart never initialize state or start observation.
This explicit development scratch path is not a production state mode.

Bootstrap failures retain `ok:false,error:"candidate_unavailable"` and add
fixed `stage` and `reason` diagnostics and, when observed, the closed optional
`host_failure` and `read_failure` facts defined in [failure diagnosis](#review-wait-failure-diagnosis-and-recovery).
Stages identify request, executor
admission, host context, the first/second Task-basis read, child/reservation
read, state creation or service loading. Reasons are explicitly allowlisted
internal boundary codes; unknown exceptions use `candidate_unavailable`.
These diagnostics expose no exception text, provider body, path, Task/reviewer
value or executor metadata and never establish a successful operation.
Host-call diagnostics distinguish child launch, initialization, unavailable
response, unconfirmed cleanup, an explicit tool error and an invalid response
shape using fixed codes. A tool error means only that the host tool reported
failure; it does not by itself establish a permission denial. The adapter's
existing general error code and all operation success conditions are preserved.
Response failures further distinguish deadline expiry, EOF, I/O or size limits,
invalid JSON/envelopes, unsupported server requests/notifications and validated
JSON-RPC errors. Only the five standard protocol error categories are named;
other numeric codes become one generic RPC error. Error messages, data, method
names and arbitrary codes are never exposed. Each category still fails closed,
and communication reason is retained separately from cleanup confirmation.
Unconfirmed cleanup still prevents success. An RPC error does not establish a
permission denial or authorize retry or a different caller.

The closed controls are arm, matching check, healthy rearm and cancellation.
Appointment calculation belongs to code; callers cannot supply arbitrary rules,
destinations or downstream tools. Each request verifies its genuine executor
metadata against the pinned parent, including conflicting recognized identity
aliases. Accepted metadata is retained unchanged only in memory. For each
distinct downstream operation, a transient copy removes only the public
wrapper's call-ID aliases and nested `call.id`, allowing that wrapper to assign
its own fresh request correlation ID. The outer call ID identifies the outer
operation and must not cause unrelated child reads or reservation operations
to be treated as duplicate executions. All executor thread, turn, sender and
other metadata fields remain unchanged; absent identity is never synthesized.
This correlation rule does not authorize a retry after rejection, failure or
an unknown outcome, and does not replay any retained mutation intent. The
single-operation connectivity relay keeps its separate unchanged-copy rule.
The embedded `x-codex-turn-metadata` may be an object or JSON text, matching
the public host wrapper. Both forms must agree with the required primary
`threadId`; neither supplies a missing identity.
After a confirmed arm, one session-owned non-LLM worker waits on public child
status and rereads exact terminal candidates through the controller. It holds
no writer lease while waiting, uses bounded calls and avoids a busy loop when
the host returns unchanged results. An optional boolean `cursorReset` in a
public wait poll is accepted; the returned cursor replaces the old cursor for
the next wait. This reset neither establishes termination nor relaxes the
remaining closed response validation. An unconfirmed terminal candidate remains
eligible for bounded rechecking because wait and read observations may converge
at different times. SubagentStop need not prove finality.

Parent controls join the prior observer before taking over; stale controls
that leave a healthy arm active retain observation. EOF cooperatively stops
and joins observation without implicitly changing the reservation. A dispatched
host operation completes or retains its pending intent; it is not abandoned as
if it never ran. Unknown worker cleanup is a failure, not permission to start
a competing worker. A timer-ready snapshot alone is not a working-observer
acknowledgement. No source test establishes that the host preserves the MCP
session or permits its calls after the parent turn ends.

These components emit no supervisor turn or wait-ended usage marker and have
no dependency on numerical collection. They do not remove or rewrite legacy
usage evidence. Full integration must retire the supervisor-only invocation
duty while preserving actual parent/reviewer measurement and historical replay.

<a id="development-direct-review-wake"></a>

#### Development Same-Parent Direct Wake

An explicit human request may select the source-only direct-message experiment
for one prepared development wait. Its controls are `direct_start`,
`direct_delete_start` and
`direct_status` with empty arguments, and `direct_cancel` and `direct_ack` with
only the generated `probe_id`. No caller supplies a destination, prompt,
schedule, downstream tool or sender identity. Every control requires genuine
executor thread metadata; start and acknowledgement additionally require an
actual executor turn. Recognized aliases must agree. The installed workflow,
Setup and numerical collection remain unchanged. The approved replacement
acceptance is deletion followed by direct sending; the earlier shortening
controls remain available only for their existing separate waits.

Start requires the original current Task basis, a never-armed open wait with no
pending operation, its same PAUSED reservation, actual reviewer/turn pairs and
the original current parent turn. One exclusive persistent experiment record
per prepared wait prevents replay and excludes subsequent timer arm/rearm for
that wait, including after cancellation or restart. The existing timer's stop
controls remain available only for the PAUSED-only variant. `direct_start`
never writes the reservation. `direct_delete_start` instead selects a fresh
version-two experiment, arms that PAUSED reservation once for a validated
ten-minute occurrence, and retains its timer lifecycle separately from sending.
Both variants require a new exclusive marker; neither can reuse an old record.

A session-owned deterministic worker observes the exact dispatched reviewer
turns and the original parent turn through public reads. Completed, failed and
interrupted reviewer turns with an idle, unloaded or error-state thread can
qualify as ended. The parent must be idle with its original turn terminal;
a later parent turn suppresses the send instead of steering it. Before dispatch,
recheck current Task basis, the same reservation and cancellation under
the prepared wait's writer lease. External UI changes are not serialized by
this local lease; an observation is not a host compare-and-send guarantee.
For version one, require PAUSED. For version two, require the exact confirmed
ACTIVE occurrence and recheck the complete reviewer set and idle parent before
deletion. Persist a deletion intent, invoke public automation delete once, and
require the exact structured deleted receipt for that identity plus physical
absence of its documented configuration. An errored view does not prove absence.
Recheck basis, reviewers, original idle parent, cancellation and deadline after
deletion before persisting send intent. Preserve confirmed deletion even if
those later checks suppress the send. Never recreate the deleted reservation.

Persist one send intent before invoking public `send_message_to_thread` with
the genuine executor context and the per-operation correlation rule above.
Its fixed visible message identifies the experiment
and probe and asks the same parent to acknowledge receipt. A validated successful
MCP response means only `accepted`; an explicit error is `rejected`; a missing,
malformed or unconfirmed response/cleanup is `unknown`. No outcome authorizes
automatic resend, another sender, alternate transport or timer fallback.

The separately retained receipt acknowledgement requires the exact probe and a
new genuine turn of the same parent. It does not derive delivery from response
prose or timing. Acknowledgement can coexist with an unknown send response and
cannot be erased by late settlement. A real parent-ended observation, send and
new-turn acknowledgement establish the bounded experiment's result; fixture
success or acceptance alone establishes no host resumption guarantee.

Version one stops starting further reads after ten minutes; version two has a
twenty-minute maximum observation deadline. Its scheduled occurrence remains
at ten minutes. Once that occurrence is due, do not begin a new deletion/send
sequence: keep the ACTIVE fallback while observing the actual parent for the
remaining ten-minute delivery window. Recheck this cutoff immediately before
deletion intent. If deletion intent was already saved before the cutoff, finish
its one attempt and, only after confirmation and fresh checks, its one send
within the outer deadline; do not strand an already deleted reservation merely
because the delete call crossed its former due time. This is a bounded delivery
window, not a scheduler delivery guarantee. Final expiry remains explicit failure.
Both variants stop on cancellation, stale basis,
changed identities or session EOF. It does not resume observation or replay an
intent on restart. Version two retains arming/active/deleting/deleted/pausing/
paused/unknown timer state. Known ACTIVE cleanup makes at most one public pause
attempt after persisting its intent; unknown or pending mutations receive no
competing effect. Cancellation, expiry, stale identity/basis and owning EOF
trigger that bounded cleanup. A new parent turn also suppresses sending and
cleans up, including a scheduled fallback check; a subsequent wait needs an
explicit new association. Restart itself only inspects; an admitted explicit
cancel may clean up a known ACTIVE reservation after acquiring the same writer
lease. The generic timer controls cannot bypass a version-two marker.
Once dispatch has begun, cancellation cannot recall it; an
unsettled intent remains unknown. A bounded join failure reports unknown cleanup.
An already-running bounded host call must finish or time out before worker
shutdown; the deadline is not a promise to interrupt that host call instantly.
Its separate scratch repository retains only closed structural identity,
timestamps, intent/result, fixed diagnostic codes and acknowledgement fields, never executor metadata,
prompt, provider body, transcript or usage. The canonical resolver/Setup boundary
for production integration still applies to this development-only state.
Setup and observation failures use the same fixed host-boundary diagnostics as
bootstrap; they do not turn a reported host error into a permission conclusion.

#### Review Wait Usage Marker

For a retained legacy supervisor context only, in the first turn where that
designated supervisor observes the full review set
ended and decides whether to shorten the current wait, it invokes the fixed
`review_handoff.py wait-ended` helper once. This compatibility operation remains
documented separately with explicit `--repo` and the retained `--packet` path;
normal ready handoff does not generate a `wait_ended_command`. Complete-Packet
transport instead supplies those same complete bytes on UTF-8 stdin using
`wait-ended --repo <project> --from-stdin`; no shared file is required. The helper
accepts exactly one of `--packet <ignored-path>` and `--from-stdin`. Ordinary
independent reviewer requests and their read/save duties do not change.

Invoke it in that decision turn even if the decision keeps a nearer timer or
the timer update fails. It is not a periodic check, dispatch, partial-completion,
parent receiving/resumption or cleanup operation. A duplicate terminal event or
repeated notice does not require another invocation. A cancelled/closed wait
cannot use a late event to invent a new decision. The helper's outcome never
controls whether an authorized timer stop or review recovery proceeds.

The helper validates the complete Packet, captures its actual caller without a
session/turn input, and checks its project, Task, Contract, full target and
execution against one admitted current core snapshot. It captures the existing
immutable artifact-manifest ID from that snapshot. Missing, stale or unavailable
basis produces a sanitized failure and no marker; never substitute the latest
Task or emit a later parent marker to fill the gap. Physical ignored-path rules
apply to file input; the same 32,768-byte Packet limit and validation apply to
stdin. No result file, Task/Receipt/event row or timer is created or changed.

Success is exactly `{ok:true,status:"review_wait_ended",review_wait}`. The closed
`review_wait` object has `version:1`, `session_id`, `project_id`, `task_id`,
`execution_id`, `contract_revision`, the four-field `review_target`, and
`artifact_manifest_id`. It best-effort registers this actual sender in the
existing numerical session registry without initializing, migrating or reading
logs. Registration failure does not change the validated marker. The numerical
[attribution owner](database-specification.md#review-wait-decision-attribution)
defines whole-turn coverage, replay and duplicate handling.

This is a trusted caller declaration with structural Task correlation. It does
not inspect host children, prove all-ended or notification delivery, authenticate
the sender, grant ownership, satisfy a review gate, or guarantee collection.
Only the actual supervisor uses it; the parent retains the acknowledgement as
context and never executes it upon receiving the result. Missing identity,
lost output or unavailable usage leaves coverage unknown and does not justify
repeating timer changes, Task completion or review registration.

<a id="conditional-reviewer-session-binding"></a>

### Reviewer Session Binding

This section applies from schema 25 (retained by current schema 40) under the
[approved participation design](session-usage-plan.md#reviewer-participation-without-new-manual-steps)
and preserves the version-1 reviewer's judgment template. Schema migration
remains setup-only; numerical collection and lifecycle integration are separate.

A schema-25-or-later Packet additionally contains `review_session_context` with exactly
`version:1`, `project_id` and `execution_id`. The project and nullable execution
come from the same admitted core read; an unknown execution permits inspection,
not a bound save. Reviewer read compares this context with the current public
Packet along with its existing basis, without another normal-loop command.

Save automatically captures the actual `CODEX_THREAD_ID` and writes the unchanged
original plus `<output>.session.json`. The latter contains exactly `version:1`,
`session_id`, `project_id`, `task_id`, `contract_revision`, `review_target`,
`execution_id` and the lowercase SHA-256 `original_result_digest` over the exact
original bytes. It obeys the same ignored physical-path/exclusive-write rules.
Missing identity or execution fails before file creation. Either failed write
may leave residue; neither file is overwritten, repaired or silently adopted.
On successful bound save, the response also carries that already validated
metadata as `review_session`. This is fixed numerical-correlation metadata,
not a new input, provenance declaration or LLM action. Unbound saves retain
their old response shape. A numerical collector may use this response and
the existing successful reviewer read display to identify inclusive review
turns, but counts them only after matching committed core Receipt/session
evidence. Parent forwarding cannot substitute its own turn for the reviewer.

Successful bound save best-effort registers that same caller in the existing
numerical session registry for the optional
[lifecycle collector](setup-state-specification.md#optional-lifecycle-usage-collection).
It stores no log path or body, initializes/migrates nothing and never changes
save success. Read/material helpers remain read-only. Missing registration is
recoverable from the later core Receipt binding; do not repeat a save or Receipt
to recover usage. Registration alone grants neither ownership nor attribution.

Submit validates every sidecar against its original and Packet, then forwards
the bytes once in the machine-only envelope
`{format:"taskgov-review-session-handoff-v1",items:[{original_base64,binding}]}`.
Each item contains one complete original and its metadata; canonical base64 is
transport encoding, not regenerated review JSON. The existing 1–8 Receipt and
262,144-byte whole-input limits also apply to this envelope, including encoding
overhead. Missing, malformed or mismatched binding cannot fall back to legacy.
An old Packet with a sidecar is rejected instead of discarding the binding.

The same core writer stores the Receipt, its immutable session relation,
Findings and events, rechecking current execution, Contract and full target.
An owner can forward bound originals without becoming their reviewer. A direct
reviewer uses its actual caller ID through the existing single/structured
registration path, acquires no Task slot, and may add Findings only to its own
bound Receipt. It gains no Task edit, target, completion or Finding-resolution
authority. Independent bound reviewers must differ from the current owner;
different names for the same session on one Task/Contract/target cannot create
additional independent passes, including concurrent registration. Existing
provenance, context and verdict rules remain mandatory; identity is not proof
that an independent or fresh review occurred and is not authentication.

Owner-forwarded legacy input without machine metadata remains explicitly
unbound and keeps its existing declared quality semantics; never assign its
cost to the parent. Old Receipts and sealed evidence are not backfilled. Core
registration, gate reads and completion do not read or attach the numerical DB,
so its absence, corruption or lock cannot invalidate an otherwise valid core
operation. A later numerical projection may replay committed Receipt IDs; it
must never retry registration or become a review gate.
Missing review-read history leaves partial/unknown reviewer coverage rather
than assuming the entire chat was review work. A directly registered Receipt
can establish its own actual registration turn; it does not invent earlier
review turns. The actual core identity and full target remain controlling
even when numerical boundaries are absent, conflicting or delayed.

<a id="git-snapshot-and-target-binding"></a>

## Git Snapshot And Target Binding

`review target set --kind git_snapshot` accepts no caller revision. It reads a
canonical HEAD and stage-0 index, rejecting unborn HEAD, unmerged index,
zero-object intent-to-add, and sparse-directory entries. A canonical manifest
binds base commit, mode, object ID, and raw path bytes; its SHA-256 plus base
are stored. No Git state, hook, config, worktree, object, index, or ref changes.
Unstaged/untracked content is outside the snapshot.

Capture, completion comparison and integrated candidate construction consume
the complete index/tree listing incrementally. A valid listing exceeding 16 MiB
is not rejected solely for its total size. Every leaf still contributes to the
same version-one fingerprint; no truncation or changed-path-only comparison is
permitted. The existing per-record, subprocess time/cleanup and separate changed
artifact-manifest limits remain controlling.

The governed project fixes the index/tree scope and raw path origin. At the
Git root this is the complete Git index/tree. For a nested project it is the
complete subtree under that project, with project-relative paths, for capture,
artifact differences and completion comparison alike. The base and sole-parent
check still use the enclosing repository's full commit IDs. Changes outside
the governed subtree are outside this target and cannot be represented as
reviewed project material; they neither enter its manifest nor change its
snapshot fingerprint. Such unrelated commit content does not waive the exact
parent or in-project tree match, verification or review gates. No operation
silently changes the governed root or expands its mutation permission.

Every newly set target is capture version 1 and atomically binds the current
authority snapshot, nullable acceptance and verification criterion IDs, and
one immutable artifact manifest. Git targets contain the complete bounded
HEAD-tree/index or commit/first-parent leaf difference; root commits compare
with the empty tree. Exact mode/object pairs become a rename only when unique
on both sides. Other moves remain delete/add. Safe relative POSIX paths, full
object IDs, fixed bytewise ordering, 10,000 entries, and 16 MiB canonical JSON
are hard limits. Diff-fingerprint and external targets instead receive one
zero-entry `opaque_target` manifest with `artifact_content_not_observed`. No
blob, patch, raw diff, untracked content, or caller file list is retained.
On success, the same target-set service returns exactly one closed route for the
target it just stored. `verification_route` is exactly `not_required` for an
explicit verification waiver with a reason, `blocked` with
`verification_requirement_unspecified` for an undeclared expectation,
`receipt_required` for the existing marker-`0`
manual path or exact closed no-launch fallback, `runner_pass` for the exact
qualifying complete-plan Runner pass, or `blocked` for every other stored Runner
terminal. `blocking_code` is null for nonblocked routes; `blocked` reports
`verification_requirement_unspecified` for an undeclared expectation or
`verification_receipt_blocking` for blocking Runner evidence. These fields expose
no Runner ID, observation, gate tuple, Receipt ID, command body, or raw result.
Target-set and completion success Task
objects follow the [write acknowledgement projection](specification.md#json-text-limits-and-exit-status),
without changing the saved target, completion evidence, or Packet inputs.

After target persistence and existing Runner processing finish, target-set
success adds `review_preparation` with exactly `status`, `binding`, `packet`,
and `errors`. Only `not_required` and `runner_pass` attempt the existing
read-only Packet preparation. `ready` contains the Packet and no errors;
`failed` contains null Packet and sanitized preparation errors. Both retain
the saved context binding. `receipt_required` and `blocked` do not prepare and
return `not_applicable`, null binding/Packet, and no preparation errors. Their
existing routing code and Receipt path remain controlling. Not-required
verification never means not-required review.

The binding is a transient SHA-256 comparison value over the complete
validated public Task projection (including full target kind/value/base/
generation) and immutable current Contract revision, captured inside the
target writer before commit. It is neither saved evidence nor permission.
Before the first Packet observation and at its final read, the exact saved
binding must match; drift fails `review_packet_stale` without following a
new Task/Contract/target. No schema or ledger change is made.

Preparation failure is partial success: outer `ok=true`, exit zero, saved
target/event and original mutation outcome remain intact. It neither undoes
the save nor runs a second maintenance pass. Text appends preparation status,
then the Packet or sanitized errors and retry binding. The Packet retains its
existing text/JSON component cap; the combined response is not a new Packet
size limit. No verification, review, result registration, or completion is
performed by preparation.

Retry only `review prepare <task-id> --expected-binding <binding>`. This
read-only option accepts exactly `sha256:` plus 64 lowercase hex digits and
cannot combine with `--verification-receipt-id`; invalid input is
`invalid_review_evidence`. It checks the same binding before and after
observation, never resets a target, advances generation, dispatches Runner,
stores evidence, or runs maintenance. Existing standalone and Receipt-bound
preparation retain their behavior.

After an unknown/lost target response, inspect saved state with `task show
<task-id> --audit --json` before any retry. Its `review_evidence.preparation_binding`
is the current validated Task/Contract binding, or null without a target.
Confirm the saved Task, Contract, and full target match the intended operation before using it
for preparation-only recovery; absence, ambiguity, or drift is not permission
to blindly replay target setting or to adopt a newer target. This audit
comparison value does not satisfy any current gate. It adds nothing to normal
show/context output and creates no routine mode choice or read.
Pre-v18 targets keep their tuple as capture version 0 with null snapshot,
criterion, and manifest bindings. They are audit-only: Verification Receipt,
Review Receipt, Review Finding, and completion source creation fails
`evidence_basis_stale` / `current evidence basis must be captured again`.
Review preparation and resolution of an existing Finding remain allowed.
Setting a fresh target is the only repair; no migration or command upgrades an
old target in place.

At `git_commit` completion, review binding succeeds when the current target is
the identical canonical commit, or when a snapshot target's completion commit
has exactly one parent equal to the stored base and its commit-tree manifest
has the identical fingerprint. Merge/wrong-parent/tree mismatch is
`review_target_mismatch`. External completion requires identical external
target; commit-not-required requires a diff fingerprint.

Git commits are resolved read-only. A unique abbreviation is accepted and
stored as a canonical full object ID; missing, ambiguous, or non-commit input
is `git_commit_not_found_or_ambiguous`. Done transition re-resolves stored Git
completion and target evidence immediately before update. Git observation is
outside the SQLite writer.

<a id="review-packet"></a>

## Review Packet

Reviewers may retrieve already-known required sources together, preserving each
source and its complete successful delivery under the instruction-layer rules
in [Task operation](task-operation-specification.md#active-instruction-layer-boundary).
Each reviewer still reads the common and focus-specific material themselves and
independently judges the whole target. A grouped read never replaces authority
inspection, exact-target access, or recovery of failed/truncated material.

`review prepare <task-id>` is bounded read-only stdout generation for all four
target kinds. Missing target returns `review_target_missing` and
`review target is required before preparing a review packet`.

Instruction guidance directly delivers an already obtained complete ready
Packet when the transport supports it. An optional transport file preserves
that actual object, not a reconstruction from a cut-off display. Missing,
transport-truncated or mismatched material requires the complete retained
response or existing bound preparation-only recovery before review. A bounded
changed-path list is distinct from a truncated Packet and does not reduce
review scope. No routine file save, reread or second preparation is required.

Snapshot targets are recaptured; commit targets resolve the commit and list
first-parent changes (root against empty tree); diff/external targets perform
no Git and report paths unavailable. Target-specific behavior is internal and
adds no Skill branch.

Data keys are exactly `task`, `contract`, `review_target`,
`verification_evidence`,
`changed_paths_available`, `changed_paths`, `changed_paths_total`,
`changed_paths_truncated`, `review_focus`, `required_output`, `result_template`,
`result_instructions`, and `receipt_command`. Task contains
ID/title/status/verification/verification_not_required_reason/tier;
Contract contains revision/scope/acceptance/constraints/authority_ref;
target contains kind/value/base/
generation. No diff, raw output, prompt, conversation, secret, absolute
path, or caller-authored focus is included. The template is not a review result.

`verification_evidence` contains exactly `observed_at` (canonical UTC summary
read time), `source_kind`, `current_verification_subject`, `gate`, `counts`, and
`current_receipt`. The last four reuse the normal
[verification projection](#public-and-read-projection), including its closed
types, exact-current selection and subject/Contract/full-target matching. The
enclosing Packet supplies the Task, Contract and complete target binding.
Only this final coherent read's summary is returned; historical Receipt lists,
other reviewers' judgments, raw commands and logs are excluded.
`source_kind` is `caller_attestation` when an exact-current manual Receipt is
present, `runner_observation` for the qualifying Runner gate without a Receipt,
`not_required` for an explicit waiver, `legacy_exemption` for the existing
historical exemption, and `unavailable` otherwise. An unavailable source can
mean missing, pending, stale or blocking evidence as distinguished by the
existing gate; it never asserts that no run happened. Failed/partial manual
Receipts remain caller attestations with an unsatisfied gate. Runner selection
reuses current physical and stored-basis validation without launching a process
or acquiring a manual Receipt. Legacy history never satisfies a new gate.
This is context, not authentication of an external run, test sufficiency or
review PASS. Direct transport receives the same preparation-time summary.
Older complete saved Packets may omit this field; when supplied, its closed
shape is validated by every handoff consumer. Save/submit never use it as a
replacement gate or change original bytes. Current reviewer read refreshes it
only after matching the saved Task/Contract/full target to the public Packet.
For caller attestation the gate is required: a satisfied gate needs pass/full
and that Receipt's qualifying ID. An unsatisfied gate has no qualifying ID;
it is either basis-stale (even a pass/full Receipt cannot satisfy a stale basis)
or Receipt-blocking with fail, timeout or partial coverage. Legacy nullable
subjects remain compatible; absence of a subject is not itself proof of success.

`contract.authority_ref` copies the already-read Contract value unchanged,
including an empty value (also for revision zero). It is a context hint, not
proof of approval or of a reference's existence, reachability or correctness.
Do not infer a path from an empty or opaque identifier. No reference resolution,
automatic fetch, additional database lookup or reviewer operation is added.
The independent display retains it; result identity and registration input are
unchanged. The field counts toward the existing output cap. Avoiding a separate
lookup solely for this value is a local use case, not measured token savings.

`result_template` has the closed version-1 structured-result shape, with only
integer `version=1`, Task ID, Contract revision and the complete current target
filled. Its single Receipt has null `reviewer`, `kind`, `verdict`, `summary`,
and `findings`, plus a provenance object with all ten caller fields null.
These deliberately invalid placeholders assert neither independence, verdict,
methods, context, model/Skill use, nor absence of Findings. Reviewers replace
them with actual declarations, including explicit arrays and permitted null
identifiers, or null provenance for a genuine Tier-0 not-required Receipt.
The existing registration validator remains the only input decision point.

`result_instructions` is fixed format guidance using the existing validator's
closed vocabularies and identifier grammars, with its Receipt/provenance
combinations, limits, privacy and exact-binding rules. It owns the result's
actual declarations, unknown-identity handling, every Finding (including low
severity), severity order, exact project-relative file/line references, remaining
risks and recommended corrections in bounded summaries. `required_output`
routes to that supplied guidance and the unfinished `result_template`; it does
not repeat those rules or require another document read. Existing complete saved
Packets with the earlier explanatory rows remain valid and are not rewritten.
This organization adds no reviewer
method, adapter, user decision, external verification fact, or normal-loop
call. Format guidance does not replace inspection of exact artifacts and
applicable authority. Template and instructions count toward the unchanged
Packet cap in both output modes; overflow still fails without a partial Packet.

The independent-reviewer display is a deterministic projection of that complete
validated Packet, not a replacement delivery format. It retains every field
unchanged except `receipt_command` (omitted) and `result_instructions` (the
explicit independent-role explanation). The latter retains exact binding,
actual claims, independent verdicts, provenance vocabulary/matrix, identifier
grammars, one-original/one-Receipt capacity, all Finding limits and privacy.
It also supplies the shared-file procedure described in
[caller-owned review handoff](#caller-owned-review-handoff), including its
material/verification routes and save/report/failure/permission boundaries.
It omits parent batch-registration and inapplicable fallback/Tier-0/approval
details. No null is filled or identity, verdict, method or independence inferred.
The complete Packet on disk is preserved. Existing save/submit consume only the full Packet and preserve
originals, validation, current-state revalidation and atomicity. Display success
is not PASS or future freshness: the handoff read adds the separately described
point-in-time context/material observations; exact-target/authority inspection and recovery of
missing or transport-truncated material remain required. Normal reviewers read
the self-contained request/output, not an additional Skill operating guide.

At most 100 bytewise-ordered changed paths, 240 UTF-8 bytes each and 16,384
bytes total, are returned. Unsafe paths fail `review_packet_path_unsafe` with
`review packet contains an unsafe project path`; no path is hidden. Complete
text or JSON is at most 32,768 UTF-8 bytes or fails
`review_packet_too_large` with `review packet exceeds the supported size`.
Target-path Git observation uses at most 10 subprocesses. A live Runner target
also uses the existing Runner selector's separately bounded physical-basis
checks to establish current verification context; it never launches verification.

Five common focus rows cover Contract compliance, state/completion integrity,
privacy/target safety, verification/regression, and performance. For performance,
trace the changed operation as input or history grows. Look for repeated reads,
validation and full scans. Use available evidence to distinguish observed cost
from projected growth. This focus adds no mandatory benchmark or completion gate.
The final target-specific row states the exact snapshot, commit, supplied diff-fingerprint material, or
supplied external material boundary. Required output requests completion of the
template according to its supplied result instructions. Those instructions
retain one reviewer's version-1 result, unchanged identity and all reporting
requirements above; no raw review reasoning is requested. Receipt command is
the non-executed `review result add` shape; the
packet itself never imports or records results.

Text order is `Task`, `Status`, `Verification`, `Verification not required reason`, `Contract revision`, `Scope`,
`Acceptance`, `Constraints`, `Authority reference`, `Review target`, `Changed paths`, `Review focus`,
`Required output`, `Result template` (compact ASCII JSON), `Result instructions`,
`Receipt command`, then `Verification evidence (point-in-time)` as compact JSON,
LF-terminated. After Git, a second short
read revalidates Task, Contract, and every target field/generation; drift fails
`review_packet_stale` with `review context changed while preparing the packet`.
When a Receipt ID is supplied, that final coherent read obtains and validates
its Task's Verification Receipt/Reference set once. The ID binding and
point-in-time verification summary consume the same validated set. The initial
and final reads remain separate across Git or Runner observation; neither set
is reused by later save, registration, or completion gates.

<a id="completion-evidence-and-commands"></a>

## Completion Evidence And Commands

The caller may combine an already authorized commit, full-ID read, and existing
completion command in a success-only tool invocation. This is not runtime Git
mutation. A failed completion does not undo a successful commit; recovery uses
the existing commit and current public state, while the completion command still
revalidates every binding and gate below. The executable caller examples live
in the Skill workflow's Complete Work section.

Skill guidance uses `task complete` and typed evidence, omitting the legacy
hash-input and edit-to-done usage routes. Both legacy inputs remain accepted
under the contracts below. Their documentation-only removal-pending notes live
in the [typed-evidence design](review-completion-design.md#typed-completion-evidence)
and [native-transaction design](review-completion-design.md#native-done-and-reopen-transactions);
neither changes runtime help/errors or authorizes implementation deletion.

Every done transition supplies exactly one:

- `git_commit`: canonical existing target-project commit;
- `external_revision`: revision plus reason and
  `--external-revision-approved`; or
- `commit_not_required`: explicit assertion that no managed material changed,
  with no revision.

External revision is never inferred. Missing approval is
`external_revision_approval_required`. The compatibility
`--completion-commit-hash` is Git-only and cannot store a generic string.
Existing migrated legacy values remain `legacy_unverified`; they are not
retrospectively strengthened or invalidated.

Managed material is source-controlled content or a user-approved durable asset
whose final state must be traceable. Generated local state, ignored SQLite,
caches, locks, logs, and scratch files are not managed material unless current
authority explicitly says otherwise. `commit_not_required` is valid only when
no managed material changed.

Both thin `task complete` and compatibility `task edit --status done` require
verification and review confirmations, typed completion evidence, sequential
eligibility, a matching current target, the qualifying current basis selected
by the sole schema-v21/v22 selector, sufficient current-generation review, and no
blocking finding/receipt. The manual arm uses the current Verification Receipt;
the Runner-pass arm uses its qualifying observation with a null Receipt link.
They use the same transition service.

Review storage admission is limited to the completing Task and its relevant
review history under [completion review admission](database-specification.md#completion-review-admission).
It rejects foreign-Task review links while preserving prior-generation Finding
and reassessment checks. Sequential predecessor eligibility reads predecessor
status; it does not revalidate predecessor or other Tasks' review histories.

The caller must own the active Task or its retained `review_pending` completion
responsibility. Completing review-pending A releases its existing combined slot;
ordinary current work cannot start B while A holds that slot. A retained legacy
overlap may still complete A while B is held, without acquiring another slot or
retroactively invalidating either Task. Ownership generation is part of the
optimistic completion basis; a delayed operation cannot complete after handover,
even if the same session subsequently reacquires the Task.

Thin completion emits `command="task.complete"` and data exactly `task`,
`changed_fields`, `event`, and `usage`; text starts
`Task completed: <task-id>`. It accepts no non-completion edit.

Successful thin and compatibility done acknowledgements report
`usage={status:pending,coverage:registered_only}` without reading or writing the
numerical store. Usage availability, collector failure, late endpoint records,
and another participant's unfinished work are never completion prerequisites.
Core transaction/write failure still fails normally. Existing execution/cycle
association is committed atomically with completion; a later numerical worker
may append snapshot links to that original cycle without changing the Task,
ownership, gates, original cycle or sealed Bundle. Do not retry completion to
recover numerical evidence. Automatic lifecycle collection is not activated by
this internal replay facility.

`task complete --check` accepts the same proposed evidence and confirmations,
is read-only, invokes the exact shared fail-fast validator, and is not an
authorization token. It captures one coherent basis, closes before Git, then
revalidates in a second coherent read. Drift returns not-ready with
`completion_check_stale`.

Check output is at most 8,192 UTF-8 bytes. Data is exactly `task_id`, `ready`,
`status`, `blocking_codes`, `contract_revision`,
`review_target_generation`, `completion_evidence_kind`, and
`suggested_action`. It returns only the first code in existing validation
order. Allowed readiness codes are `invalid_status_transition`,
`sequential_predecessor_incomplete`, `verification_required`,
`review_required`, `completion_evidence_conflict`,
`external_revision_approval_required`, `commit_required`,
`git_commit_not_found_or_ambiguous`, `invalid_review_evidence`,
`review_target_required`, `evidence_basis_stale`, `review_target_mismatch`,
`verification_receipt_required`, `verification_receipt_blocking`,
`verification_requirement_unspecified`,
`review_finding_unresolved`, `review_changes_requested`, `review_unable`,
`review_receipts_insufficient`, `session_identity_required`, `task_not_owned`,
`task_ownership_changed`, and `completion_check_stale`. Parse/privacy,
not-found, project/schema/journal/busy/storage/internal failures remain command
errors.

Both the ordinary second read and the post-Runner read preserve command
errors before considering basis drift or readiness blockers. When multiple
observed errors include a command error, the first command error is retained.
With no command error, drift takes precedence over a readiness blocker.
An unchanged post-Runner basis returns its actual allowed blocker.

Check text is exactly three LF-terminated lines:
`Task <task_id>: ready|not ready`,
`Blocking: none|<comma-separated codes>`, and
`Suggested action: <bounded suggested_action>`.

<a id="completion-cycle-history"></a>

## Completion Cycle History

Schema v15 adds `tasks.completion_history_coverage` (`legacy_unknown` or
`complete`, default legacy unknown), nullable internal
`task_events.completion_cycle_id`, and append-only
`task_completion_cycles`. Schema v16 is a marker-only
`completion_cycle_capture_activation` migration: it adds no object but prevents
a schema-v15 binary from writing after native capture activates. Schema v17
adds the Verification Receipt basis discriminator and link described under
[Receipt eligibility](#verification-receipt-eligibility-and-manual-completion).

Each cycle ID is `tg_completion_cycle_<16-lowercase-hex>` with a positive
signed-64-bit per-Task ordinal beginning at 1 and increasing exactly by one.
It stores ownership; origin (`native_done` or `legacy_current_done`);
completeness (`complete` or `partial`); completion/record times; Contract
revision; tier; specified/unspecified verification expectation and nullable
attestation; the exact six-field completion evidence; exact four-field review
target; and versioned accepted gate-basis counts plus up to two qualifying
review-receipt IDs. Schema v17 additionally stores internal
`verification_basis_version`, `verification_expectation_digest`, and
`verification_receipt_id` fields without changing the public cycle shape.

Schema 24 atomically links each new native cycle to its current execution in
`task_execution_cycles`, then releases Task ownership. Reopen acquires a new
execution and active slot; it preserves the earlier cycle and link. Migration
creates no execution or association for historical cycles, and the existing
partial legacy bridge remains unlinked. The public history and sealed Bundle
shapes do not gain caller-relative flags or an execution field.

The migration is named `completion_cycle_history`. Internal cycle fields
include `recorded_at`, `gate_basis_version`, and `review_basis_kind`; these are
project-owned validated values and do not broaden the public allow-list.

Post-v17 native rows are complete, have non-null completion time, true verification
attestation, gate basis v1, zero changes-requested/open-high/open-medium/
fresh-review-required, verification basis v1, and a valid tier basis:

- Tier 1/2 selects enough distinct independent PASS receipts ordered by
  `reviewer_key, review_receipt_id`;
- only when insufficient, Tier 1/2 selects the first valid fallback by receipt
  ID, including Tier 2 approval;
- Tier 0 selects the first valid not-required receipt.

The stored v1 basis kind is exactly `independent_passes`,
`self_review_fallback`, or `not_required`; a v0 legacy row uses `unknown`.

Migrated legacy rows are partial, have null attestation, unknown review basis,
gate basis v0 with null counts and no review-receipt IDs, verification basis
v0 with null digest/link, and may preserve `none` or `legacy_unverified`
without strengthening it. Cycles are immutable and never satisfy a current
gate.

Migration 15 is transactional: every existing Task remains
`legacy_unknown`; existing event bytes/links remain unchanged; each currently
done Task receives exactly one ordinal-1 partial cycle copied only from its
current projection; other statuses receive none. It never parses event prose
or infers reopened cycles.

Activation to v16 rereads current done unknown-coverage Tasks in binary Task-ID
order. It reuses an exact latest un-reopened partial cycle or appends one next
partial cycle; mismatch, overflow, ownership error, or inconsistent link rolls
back the whole activation and marker. From v16, new Tasks explicitly receive
complete coverage; older Tasks remain legacy-unknown permanently.

Migration 17 assigns every pre-existing cycle, including a complete
`native_done` cycle, verification basis v0 with null expectation digest and
null Verification Receipt link while preserving every existing field value
and public meaning. It synthesizes no Receipt. After migration, every new native
cycle uses verification basis v1; only the exact partial
`legacy_current_done` reopen bridge may still insert v0/null/null.

`legacy_history_incomplete` is true when coverage is not complete, any cycle is
partial, or any `task_reopened` event has null cycle link. A fresh
schema-v16-or-later Task with no cycle is complete-history and false.

Both done paths insert one complete verification-basis-v1 cycle, update Task,
create the existing linked completion event, record effort/Viewer state, and
commit atomically under one short writer after all external observation. A
nonempty manual arm links the exact qualifying pass/full Verification Receipt;
a nonempty Runner arm stores a null Receipt link and the exact qualifying
Runner-observation pointer. An expectation whose trimmed text is empty stores
the digest of its exact existing bytes and null links. The exact empty string uses
the fixed empty-text digest, while legacy whitespace-only bytes are not
rewritten. Reopen requires the current done projection to equal the latest
un-reopened cycle; it links the new reopen event and resets current state
atomically. The sole compatibility bridge may create an ordinal-1 partial
verification-basis-v0/null/null cycle for an unknown-coverage done Task with
no cycle. Other mismatch is `completion_history_inconsistent` and no write.

Ordinary compatibility-bridge insertion validates the selected cycle and its
consumed evidence relationships, not other Tasks' Bundle histories. Projection,
ordinal, event, ownership and source-generation checks remain atomic. Migration,
recovery and whole-project artifact consumers retain their global checks;
unrelated semantic corruption is not certified or repaired by a local reopen.

Normal `task show.completion_history` contains only `total` and
`legacy_history_incomplete`. Saved-cycle details are audit context, not required
for normal continuation. The same complete history validation still runs before
this presentation choice, including validation of details omitted from output.

`task show --audit` returns the previous `completion_history` object with
`total`, `returned_count`, `truncated`, `legacy_history_incomplete`, and
`cycles`. It returns the newest complete-row prefix, maximum 10. Each cycle is
at most 8,192 bytes and the complete component at most 32,768, measured with
canonical compact UTF-8 JSON including actual wrapper counts. It never skips
or partially serializes an oversized row.

Public cycle fields are exactly `completion_cycle_id`,
`saved_cycle_ordinal`, `origin`, `completeness`, `completed_at`,
`contract_revision`, `review_tier`, `verification_expectation`,
`verification_attestation`, `completion_evidence`, `review_target`, and
`gate_basis`. Nested evidence has `kind`, `revision`, `reason`,
`external_revision_approved`, `completion_commit_required`, and
`completion_commit_hash`; target has `kind`, `value`, `base_revision`,
`generation`; gate basis has `version`, `kind`,
`required_independent_passes`, `qualifying_independent_passes`,
`changes_requested`, `open_high`, `open_medium`, `fresh_review_required`, and
`qualifying_receipt_ids`.

Gate-basis v0 emits six null counts and an empty receipt array; v1 and the
validated continuation basis v2 emit integer
counts and exactly one qualifying ID for Tier-0/Tier-1/fallback or two for
Tier-2 independent basis. Attestation is true or null, never false. Public
events remain only `task_event_id`, `task_id`, `project_id`, `event_type`,
`summary`, and `created_at`; internal cycle link is never emitted.

Before a cycle is emitted, every public free-form completion-evidence and
review-target text field is revalidated with the normal strict privacy guard.
The stored `dispatch_authorization` counter compatibility exception for Contract
constraints and checkpoint summaries does not apply to completion history.
Private or corrupt stored text fails with the existing sanitized
`completion_history_inconsistent` result rather than being redacted or
returned.

Audit text show prints history returned/total/truncation/incompleteness and only the
latest cycle's ordinal, origin/completeness, time, evidence kind, target
kind/generation, and review-basis kind. Other list/current/next/effort/packet
outputs remain unchanged. Normal text omits saved-cycle detail. The audit switch
adds no history pagination or exhaustive export.

The only new error is exit-2 `completion_history_inconsistent` with exact
message `stored completion history is inconsistent`. It covers required-cycle
absence, projection mismatch, reused reopen link, ordinal overflow, invalid
gate relationship, and cycle/event ownership conflict; it is not a completion
check blocker code.

<a id="receipt-meaning-and-record"></a>

## Receipt Meaning And Record

One Receipt represents one verification run reported by the trusted
caller after the caller ran it outside taskgov. The only material observation
facts are:

```text
result source_revision duration scope_coverage
```

Stable ownership IDs, current Contract revision, a verification-expectation
digest, and recording time are structural binding metadata, not additional
observed facts. The public Receipt has exactly:

```text
verification_receipt_id project_id task_id contract_revision
verification_subject result duration_ms scope_coverage source_revision created_at
```

`verification_receipt_id` is `tg_verification_receipt_` plus 16 lowercase hex
characters. `verification_subject` is tool-owned and has exactly these keys:

```text
basis_version kind authority_snapshot_id verification_criterion_id
legacy_caller_label
```

Its closed compatibility matrix is:

| Durable row | Subject basis | Snapshot / criterion | Public subject |
|---|---:|---|---|
| Receipt or cycle migrated from schema v17 | `0` | both null | Receipt kind `legacy_caller_label` with the unchanged stored label; a cycle gains no inferred label or subject |
| Native Receipt | `1` | both non-null and equal to the capture-version-1 target binding | kind `task_verification_criterion`, the two IDs, and null legacy label |
| Native cycle with nonempty verification | `1` | both non-null and equal to its qualifying subject-v1 Receipt | the linked Receipt remains required and `pass/full` on the manual branch |
| Native cycle with trimmed-empty verification | `1` | both null | no Receipt or subject is invented |
| Exact partial legacy-reopen bridge | `0` | both null | its existing verification-basis-v0 behavior is unchanged |

The subject discriminator is independent of cycle
`verification_basis_version`; a valid v17 native cycle keeps verification
basis 1 while receiving subject basis 0/null/null. The retained physical
`command_label TEXT NOT NULL` column receives the unchanged caller label only
for basis-zero Receipts and the fixed internal compatibility value
`taskgov-owned-verification-subject-v1` only for basis-one Receipts. That value
is never caller input, a public label, an Evidence Reference or Bundle field,
or a digest input.

The public basis-zero subject is exactly version `0`, kind
`legacy_caller_label`, null snapshot/criterion IDs, and the unchanged label.
The basis-one subject is version `1`, kind `task_verification_criterion`, the
two non-null IDs, and null `legacy_caller_label`. A native Bundle uses a
separate four-key subject object containing only `basis_version`, `kind`,
`authority_snapshot_id`, and `verification_criterion_id`; because only basis
one is admitted, the legacy-label key is absent rather than null. Parent Task,
Contract, and target objects complete the compound identity.

`result` is exactly `pass`, `fail`,
or `timeout`. `duration_ms` is a nonnegative signed-64-bit integer.
`scope_coverage` is exactly `full` or `partial`; `full` is the caller's claim
that this run covers the entire exact current Task `verification` text, while
`partial` is audit context and cannot satisfy completion.

`source_revision` is not caller-authored text. It is the exact locked current
review-target object with keys `kind`, `value`, `base_revision`, and
`generation`. The Receipt writer copies that tuple, the current Contract
revision, and the SHA-256 of domain-separated exact stored verification text
in one short transaction. Its stored representation is the lowercase 64-hex
SHA-256 of `b"taskgov-verification-expectation-v1\0"` followed by the exact
UTF-8 verification bytes. The digest is internal binding data and is not in
the public Receipt. ID and canonical UTC `created_at` are also tool-owned.

For a branch that requires a Receipt, the normal order is: finish exact material,
set the existing review target, and retain its returned generation and closed
route. Only `verification_route=receipt_required` runs the governed verification
against that material and records the Receipt with that generation as the
expected basis. `not_required` and `runner_pass` proceed without that run or
Receipt; `blocked` and unexpected route/code pairs stop closed. The default
Tier-2 no-finding manual/fallback batch path is six governance calls, or seven when
Effort Advisory is mechanically enabled. Receipt registration includes Packet
preparation; a Receiptless Runner pass instead uses target-set preparation and
needs five calls, or six with Effort.

Receipt recording is allowed only for an in-progress or review-pending Task
with verification text that is nonempty after trimming and a nonempty current
review target. At most
one immutable aggregate Receipt is allowed per Task target generation. It
changes no Task timestamp, event, status, Contract, target, review evidence,
completion evidence, or Handoff. A second attempt, including after `fail`,
`timeout`, or `partial`, requires explicitly setting a fresh target generation;
otherwise it fails with `verification_receipt_already_recorded` and message
`verification evidence is already recorded for the current target`.

The public `verification receipt add` command does not run the caller-attested
verification represented by that Receipt, authenticate its caller or process,
assess test quality, infer coverage, or prove the result or that the run
actually exercised the copied target. Invoking Receipt add is the caller's
attestation of those facts. It stores no command body or argument, exit code,
stdout/stderr, log, environment, exception, stack trace, prompt/chat, diff,
credential, or free-form coverage prose. A gate-ineligible version-0 graph
created by the audit-only schema-v20 Runner remains separate: it neither
creates nor qualifies a Receipt and cannot satisfy the manual verification or
completion gate. Current gate-eligible version-1 Runner selection is governed
only by the [shared schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol).
The bounded [structured stdin mode](#structured-verification-result) below
accepts the same caller attestation, not a stronger observation. Arbitrary
result-file parsing, configured runners that create or qualify Receipts,
signatures, and debug retention remain outside this contract.

<a id="verification-receipt-eligibility-and-manual-completion"></a>

## Verification Receipt Eligibility And Manual Completion

A Receipt is exact-current only when all of its project, Task, Contract
revision, verification-expectation digest, and complete source-revision tuple
equal the locked current values. All other Receipts remain append-only audit
history and never reactivate.

The current explicit `--verification-complete` assertion remains required for
every done transition. This section defines the manual Receipt arm consumed by the
schema-v21/v22 three-branch selector in the [shared schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol).
When Task `verification` is empty on marker `0`, only an explicit not-required
reason permits Receiptless completion. An omitted or whitespace-only
expectation with no reason blocks both completion readiness and the write with
`verification_requirement_unspecified`; acceptance prose and the completion
assertion cannot satisfy it. Prior done history is preserved, but an explicit
reopen must meet the current declaration rule. When the selector chooses the manual
arm for nonempty verification, completion additionally requires the unique
exact-current Receipt to have `result=pass` and `scope_coverage=full`. A missing
Receipt is `verification_receipt_required`; any other result/coverage
combination is `verification_receipt_blocking`. A qualifying Runner-pass arm is
Receiptless and is governed only by the [shared schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol). Recovery of the manual
arm requires explicitly setting a fresh target generation and recording fresh
verification; setting an identical
target already advances generation under the current target contract. Partial
coverage never aggregates mechanically because taskgov owns no project test
strategy.

A semantic Task `verification` or `verification_not_required_reason` edit after review targeting begins clears the
current target and completion evidence, advances target generation, moves
review-pending back to in-progress, and requires fresh verification and
review when no status is supplied. In the same edit, an explicit
`in_progress`, `paused`, `blocked`, or `cancelled` transition follows its
normal validation after invalidation; explicit `review_pending` or `done` is
rejected because the target was cleared. Completion-evidence options in that
edit are rejected as `completion_evidence_conflict` rather than being silently
discarded. Contract revision and reopen retain their existing invalidation
behavior. None of these cases deletes historical Receipts. A failed Receipt
does not itself pause, block, revise, hand off, or otherwise mutate the Task.

The immutable completion cycle already stores the exact Task target tuple.
Schema v17 added internal `verification_basis_version`, nullable
`verification_expectation_digest`, and nullable `verification_receipt_id`
 fields to each completion cycle. Existing cycles migrate as version 0 with
 both nullable fields null. Every post-activation native cycle is version 1 and
 stores the same domain-separated digest computed from its exact Task
 verification text, including the empty string and any preserved whitespace.
 Through schema v20, and for the schema-v21/v22 `caller_attestation` arm, a
 verification expectation whose trimmed text is nonempty additionally requires
 a foreign-key link to the unique qualifying exact-current Receipt. The
 schema-v21/v22 `not_required` and `runner_observation` arms require a null Receipt
 link and are instead constrained by the [shared schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol).
Every normal post-activation native completion must insert version 1. The sole
existing reopen compatibility bridge may still insert version 0/null/null only
for its exact unknown-coverage done/no-cycle case; it remains
`legacy_current_done` and partial and cannot satisfy a current gate. No other
post-migration version-0 insert is valid. This discriminator makes an absent
link honest legacy lineage for old cycles and a fail-closed inconsistency for
a new native cycle instead of inferring validity merely from whether a Receipt
row happens to exist.

Schema v18 independently adds `verification_subject_basis_version` and
nullable subject snapshot/criterion IDs. Existing Receipts and cycles retain
subject version 0/null/null, including valid v17 verification-basis-version-1
cycles. A new Receipt and nonempty native cycle require subject version 1 and
the exact capture snapshot/verification criterion; trimmed-empty verification
uses subject version 1 with null IDs and no Receipt. No migration infers a
subject or changes an old label.

The digest and link are internal and do not add a completion-history field.
The linked Receipt must have the same project, Task, Contract revision,
stored expectation digest, and complete target tuple as the cycle and must be
`pass/full`.
Existing cycles and pre-v17 completions receive no synthesized Receipt and
keep their existing public meaning. Initial activation adds no new public
completion-history or Viewer Receipt projection.

Completion-check fail-fast ordering retains the existing missing-attestation
and target checks, then applies the schema-v21/v22 three-branch selector before
review-receipt sufficiency. When that selector chooses the manual Receipt arm, the
missing/blocking Verification Receipt gate retains these readiness codes and
fixed messages:

| Code | Message |
|---|---|
| `verification_requirement_unspecified` | `declare verification or an explicit not-required reason before completion` |
| `verification_receipt_required` | `current verification evidence is required` |
| `verification_receipt_blocking` | `current verification evidence does not satisfy the required result and coverage` |

Invalid stored Receipt structure or binding fails closed with
`invalid_verification_evidence` and message
`stored verification evidence is inconsistent`; no unsafe value is returned.
Receipt-ID Packet preparation still checks both the initial and final Task
snapshot. Within the final snapshot, its exact-current pass/full ID check and
the displayed verification summary share one validated Receipt/Reference set;
direct callers and completion use their own fresh reads.
An invalid completion-cycle basis version or link fails through the existing
`completion_history_inconsistent` contract before a success projection.

<a id="public-and-read-projection"></a>

## Public And Read Projection

The sole Verification Receipt write leaf is public leaf number 21:

```text
taskgov verification receipt add
```

Its individual-argument mode accepts Task ID plus exactly `--result`, `--duration-ms`, `--scope-coverage`, and
`--expected-target-generation`, together with applicable common `--repo`,
`--json`, and `--read-only`. Expected generation is a positive integer copied
from the target-set result and is only an optimistic concurrency guard; it is
not a second source revision. The writer compares it under the same lock as
Contract, verification expectation, and target capture. Mismatch fails with
`verification_basis_stale` and message
`verification target changed after the reported run`, with no row or
maintenance. The command accepts no caller source revision, Contract revision,
timestamp, command body, or arbitrary file. Its alternative `--from-stdin`
mode accepts only the fixed declaration below. Registration failure data is
`{receipt: null}`; read-only rejects before any database or maintenance write.
Successful registration data contains exactly `receipt` and `review_preparation`.
`ok=true` and exit zero attest registration, not a verification PASS or completed
review. The Receipt's existing fields and transaction remain unchanged.

After committing and closing the writer, `pass/full` automatically prepares
the existing bounded Packet. `review_preparation` contains exactly `status`,
`packet`, and `errors`: `ready` has the Packet and no errors; `blocked` has null
Packet and `verification_receipt_blocking` for fail/timeout/partial, without
attempting preparation; `failed` has null Packet and the sanitized preparation
errors. Warnings remain in the outer envelope. A preparation failure never
undoes or duplicates the committed Receipt. No reviewer, verification process,
review registration, completion, or extra persistence is launched by this step.

Display formatting runs after the preparation result is retained. A formatting
exception does not change a ready Packet into a preparation failure or hide the
saved Receipt. Both input modes and JSON/text output retain the Receipt ID and
actual preparation state, with the fixed outer warning
`verification_receipt_display_failed`: `Verification receipt recorded; text display unavailable. Do not resubmit.`
Exception details are never included. If the Receipt formatter fails, text
retains its recorded-ID line; if the Packet formatter fails, text supplies the
same validated public Packet as compact ASCII JSON, subject to its existing
complete-envelope JSON budget and the text byte cap. A measured overflow still
returns `failed`, null Packet and `review_packet_too_large`; the display warning
never waives a bound. Available Packet text and preparation errors remain visible.
The warning requires neither resubmission nor another preparation/query. Output
serialization or stream delivery failure itself retains the existing failure
behavior and does not promise that a success response can reach the caller.

Preparation is bound to that immutable Receipt ID. Both existing Packet reads
validate the selected Task's exact-current Receipt snapshot, including Task and
project identity, Contract revision, expectation/subject, and target kind,
value, base, and generation. A changed basis fails `verification_basis_stale`;
non-pass/full evidence fails `verification_receipt_blocking`. Existing Packet
Git observation, second-read revalidation and bounds remain in force. These
checks neither replace nor expand the final completion/Runner selector.

After partial success, retry only `review prepare <task-id>
--verification-receipt-id <recorded-id>`. This read-only option repeats that
same binding check, never registers evidence or substitutes a newer Receipt.
The optional ID has the existing Receipt ID syntax; invalid input uses
`invalid_verification_evidence`. Without the option, standalone preparation
keeps its existing behavior and is not proof of verification eligibility.
Receiptless and qualifying Runner routes instead use the target-set preparation
defined above and do not acquire a Receipt. If a response is lost or times out, first inspect saved
state; do not infer success, rollback, or blindly replay registration. An
existing same-generation Receipt is immutable. Retry preparation with its ID
only when its actual result and basis allow it; stale evidence needs a fresh
target and verification, not rebinding.

The Packet component retains its existing complete-envelope 32,768-byte check;
the combined response additionally contains the bounded Receipt and connection
status. This is not a new 32,768-byte cap on the combined response. Combining
the two operations reduces this success-path segment from two public CLI calls
and two responses to one call/response, but retains registration and preparation
internally. It removes the intervening LLM relay, not verification or review
judgment. Output bytes and total LLM tokens are separate quantities; no total
token or elapsed-time reduction is claimed without measurement.

After applicable common CLI, project, and state preflight, Receipt-add
validation is fail-fast in this exact order: `--read-only`; Task ID, result,
duration, coverage, and expected generation; Task existence; done-state
rejection; other Task status; nonempty verification expectation; structurally
valid current target; expected-generation equality; capture-version-1 basis;
the current schema-v22 Runner selector; and same-generation uniqueness. The fixed
service failures are:

| Condition | Code | Message |
|---|---|---|
| `--read-only` | `invalid_argument` | `verification receipt add cannot run with --read-only because it writes the database` |
| invalid result | `invalid_verification_evidence` | `result must be one of pass, fail, or timeout` |
| invalid duration | `invalid_verification_evidence` | `duration_ms must be a nonnegative signed-64-bit integer` |
| invalid coverage | `invalid_verification_evidence` | `scope_coverage must be full or partial` |
| invalid expected generation | `invalid_verification_evidence` | `expected_target_generation must be a positive signed-64-bit integer` |
| done Task | `done_task_requires_reopen` | `done task writes require an explicit reopen` |
| any other disallowed status | `invalid_status_transition` | `verification evidence may be recorded only for an in-progress or review-pending task` |
| empty Task verification | `verification_expectation_required` | `task verification must be specified before recording verification evidence` |
| missing current target | `review_target_required` | `set a current review target before recording verification evidence` |
| expected generation differs | `verification_basis_stale` | `verification target changed after the reported run` |
| retained capture version 0 | `evidence_basis_stale` | `current evidence basis must be captured again` |
| Receipt already exists | `verification_receipt_already_recorded` | `verification evidence is already recorded for the current target` |

Task ID syntax/privacy and not-found retain their existing codes. A malformed
stored target or Receipt uses
`invalid_verification_evidence`, not a missing-target code. Concurrency is
rechecked under the writer lock in the same semantic order; no failed call
publishes backup or Viewer maintenance.

Normally successful text starts with the unchanged three LF-separated Receipt lines,
then `Review preparation: <status>` and either the existing Packet text or
sanitized code/message lines. There is no event line:

```text
Verification receipt recorded: <verification_receipt_id>
Result: <result>  Coverage: <scope_coverage>
Source: <kind>/generation <generation>
```

Normal `task show.verification_evidence` contains exactly
`current_verification_subject`, `gate`, `counts`, and `current_receipt`.
The Task's verification text and target and the Contract's revision are not
repeated. Gate retains its four fields below; counts contains only
`receipts_exact_current`, `qualifying_exact_current`, and `blocking_exact_current`.
`current_receipt` is null or the unique fully validated exact-current Receipt's
`verification_receipt_id`, `result`, `duration_ms`, `scope_coverage`, and
`created_at`. It is selected from exact-current rows, never inferred from a
recent-ten window. The subject's existing union and all gate/null rules below
apply unchanged. `task context.selected` uses this same normal projection.

`task show --audit` retains `verification_evidence` with exactly `expectation`,
`contract_revision`, `source_revision`, `current_verification_subject`,
`gate`, `counts`, and
`recent_receipts`. Gate contains `required`, `satisfied`, `blocking_code`, and
`qualifying_receipt_id`. Counts contains `receipts_total`,
`receipts_exact_current`, `qualifying_exact_current`, and
`blocking_exact_current`. Recent receipts are newest-first, at most 10, and
use the public Receipt allow-list. The existing Task target remains the source
of the current source-revision object. Other list/current/next/compact projections
remain unchanged. Review Packet Receipt details use the same normal current-only
projection above.

The projection types and null rules are fixed:

- `expectation` is the exact existing Task verification string;
  `contract_revision` is a nonnegative integer;
- `source_revision` is null when no current target exists. Otherwise it has
  exactly string `kind`, string `value`, nullable string `base_revision`, and
  positive integer `generation`; base is a full Git object ID only for
  `git_snapshot` and null for every other kind;
- `current_verification_subject` is null unless a capture-version-1 target has
  a nonempty verification criterion; otherwise it is the native subject object;
- `gate.required` and `gate.satisfied` are Booleans;
  `gate.blocking_code` is null or exactly `review_target_required`,
  `evidence_basis_stale`, `verification_requirement_unspecified`, `verification_receipt_required`, or
  `verification_receipt_blocking`; and
  `gate.qualifying_receipt_id` is null or one Receipt ID;
- all four count values are nonnegative integers. Exact-current, qualifying,
  and blocking counts are each zero or one; and
- `recent_receipts` is an array ordered by
  `created_at DESC, verification_receipt_id DESC`.
  Every row has exactly the [public Receipt fields](#receipt-meaning-and-record), including its nested
  `source_revision`; no digest or internal cycle link is exposed.

For an explicitly waived expectation empty after trimming on marker `0`, the gate is
`required=false`, `satisfied=true`, with both nullable fields null. An unspecified
non-done Task instead has `required=true`, `satisfied=false`,
`blocking_code=verification_requirement_unspecified`, and a null Receipt ID.
Old done Tasks with validated blank-expectation history retain their historical
satisfied projection without acquiring a waiver; reopening removes that exemption. For a
nonempty expectation on a non-done Task, no target yields
`review_target_required` and a capture-version-0 target yields
`evidence_basis_stale`. The manual Receipt arm then yields Receipt-required,
Receipt-blocking, or satisfied with the qualifying Receipt ID. Marker-`2`
targets instead use the [shared schema-v21/v22 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol): only the exact closed
no-launch fallback delegates to those manual Receipt values, while an exact qualifying
Runner pass is satisfied with a null Receipt ID. A legacy done Task whose matching
completion cycle has basis version 0, whether migrated or created by the sole
compatibility bridge, is an explicit legacy exemption:
`required=false`, `satisfied=true`, both nullable fields null, and
`source_revision` may be null. A version-1 done cycle must obey its stored
expectation/link rule and any mismatch fails closed instead of projecting a
gate.

Successful JSON `task.show` includes this one top-level key in both display
modes. Failure data also contains `verification_evidence=null`. Text does not
summarize Receipt state; agents use the normal JSON projection for the gate.

There is no Receipt list/show/import/export command or arbitrary file reader and no Viewer Receipt
panel or snapshot field. The Viewer accepts source schemas through v23 while
retaining snapshot v4 content. Its existing
bounded batch completion-history read internally joins only the Receipt fields needed
to validate version-1 cycle and subject links plus provenance, manifests, and
References, fails closed on inconsistency, then discards them; no ledger
dataset or fact enters the snapshot. Receipt writes are not
Viewer-relevant and perform no Viewer refresh. A successful write can retry an
already-due Evidence projection but does not trigger an automatic backup;
failed or read-only calls invoke neither artifact path.

<a id="structured-verification-result"></a>

### Structured Verification Result

`verification receipt add <task-id> --from-stdin` consumes a fixed external
verifier's aggregate output directly, without requiring the caller to rewrite
its result fields as individual arguments. It accepts exactly one UTF-8 JSON
document of at most 4,096 bytes on stdin:

```json
{"version":1,"task_id":"tg_task_0123456789abcdef","result":"pass","duration_ms":1250,"scope_coverage":"full","expected_target_generation":1}
```

Every shown key is required; no others are accepted. Version is exactly integer
1, duration and generation are exact JSON integers with the existing signed-64-bit
bounds, and the remaining values are strings using the existing field validation
and privacy rules. Boolean integers, floating/non-finite numbers, duplicate keys,
invalid Unicode, BOM, malformed JSON, missing/extra keys, and exceeded bounds
fail `invalid_verification_evidence` without echoing input. The normalized document
Task ID must match the command Task ID or fail `verification_basis_stale` with
`verification result belongs to a different task`.

The mode replaces all four result options, not any subset. Mixing them fails
`invalid_option_combination` with
`--from-stdin cannot be combined with verification result options`; without the
mode all four options remain required. These argument errors precede project/state
resolution. After common preflight, `--read-only` rejects before consuming stdin;
decoding and document validation precede the existing Receipt service. Its
status, expectation, target, generation, capture, Runner and uniqueness checks
then run unchanged, including locked revalidation. No supplied field replaces
the locked Contract, subject, target tuple, digest, Receipt ID or timestamp.
Task ID and generation identify the run context already selected before execution;
Contract or verification changes invalidate that generation under existing rules.

The producer must already emit this format and report the aggregate run against
that context. `full` remains the caller's explicit claim covering the entire
Task verification expectation; neither a zero exit nor `pass` implies it. Taskgov
does not execute/adapt/configure the producer, combine partial results, inspect
raw output, authenticate the run, or upgrade its assurance. Unsupported output
uses the existing manual attestation path, not an LLM format-repair step.

Success and failure data, text, exit codes, persistence and maintenance are the
same as individual-argument registration. The decoder retains no input document.
Any rejected call writes no Receipt or Reference and invokes no maintenance.
Successful replay is rejected by the existing one-Receipt-per-generation rule;
a failed, timeout or partial run needs a fresh target before another run. This
mode adds no command leaf, setup, schema, normal-loop call or completion branch.

## Conditional Verification Decision

In the [redesign candidate](automatic-completion-redesign-plan.md#runner-redesign),
target setting, preparation, readiness, publication and both completion
entries consume the same [verification selection](runner-execution-specification.md#selecting-a-new-verification).
Validate the required current graph even when all its rows are absent.
For a Runner attempt check the exact target generation, material, criterion,
selected procedure, policy, implementation and terminal result against the
[Runner evidence contract](evidence-specification.md#conditional-runner-provenance).
Do not resolve Python again for this comparison. A later interpreter change
alone cannot invalidate a PASS or create a no-launch exception. A change
to another Task's procedure cannot change that decision. Revalidate current
permission for each action.

For an open request, a change **only** to the project permission or Task
selection after the result was recorded leaves the manual evidence decision
intact. This includes OFF followed by ON and detach followed by reselection
of the same approved procedure. Compare the original target, current
approval, Contract and criterion, implementation, policy and complete
result. A proved no-launch exception still needs the qualifying Receipt.
The change grants no new execution right and cannot revive the old
automatic request. After [withdrawal and closure](automatic-completion-redesign-plan.md#closure)
no previous pass qualifies, even in the same generation.

For manual completion retain the full exact Receipt, explicit waiver and
qualifying Runner arms, and only the existing proved no-launch exception
for runtime unavailability or process setup failure. Preserve explicit
attestation. For the automatic path distinguish two decisions.

- **Initial dispatch.** A current complete Runner PASS and the matching
  authorized preparation for a [snapshot](#worker-launched-initial-reviews)
  or [published commit](#reviewing-a-published-commit)
  allow the single assigned group to start with zero current reviews.
  Preserve all request, permission and conflict checks. A replay does
  not start another group.
- **Git publication and completion.** Recheck that PASS and require the
  applicable independent passes from registered judgments and all other
  completion gates at each boundary. Dispatch or receipt of an answer
  alone satisfies none of these review requirements.

Partial execution, limit exhaustion, a missing terminal or uncertain
cleanup cannot qualify as a Runner PASS. Neither
a manual Receipt nor changing the project choice, detaching or handing off
the request can override an existing failed or incomplete run. Keep its
evidence bound to that run. Apply the [restart conditions](runner-execution-specification.md#restarting-verification)
independently of its verdict. A fresh run must supply its own evidence.

### Disposition of pending answers

At cutover the registration owner reports the outcome to
[closure](automatic-completion-redesign-plan.md#closure) for manual,
file and automated submissions, including supplements. Determine the
outcome for each authorized submission under the existing exclusion.
Treat an indivisible batch as one submission. Keep earlier individual
registrations separate. Apply these rules in actual commit order.

| Registration | Required evidence and action |
|---|---|
| Confirmed | Match the exact submission and its complete native registration under the original assignment and authority. Keep the Receipt IDs even after a lost acknowledgement, change of owner or publication. Never resubmit. |
| Confirmed absent | Establish that no writer can still commit the operation and that it was never issued or was reconciled with no effect. Check the original sources and native inventory for the applicable route. Register an eligible submission intact. Otherwise apply the termination rule below. |
| Unresolved | Hold conflicting work on an outstanding write, partial batch match, contradictory evidence or missing proof, including after restore. Reconcile with the original operation. Neither registration nor termination may proceed on that uncertainty. |

Zero visible Receipts, an unstarted journal stage, a refusal or Git
publication alone cannot prove absence. For a complete set of valid
answers allow the same user-approved termination as for irrecoverable
partial answers only when registration is confirmed absent for the pending
submission and its governing rules permanently preclude registering those
originals. Identify the failed requirement:

- The captured target was invalidated by a procedure, criterion or
  Contract change, or the submission requires a superseded execution or
  [ownership generation](task-operation-specification.md#session-ownership-and-recovery).
  Reacquiring the same Task as the same parent cannot revive that authority.
  Check the actual route. A change of owner alone cannot retire a still
  eligible submission or transfer the original assignment.
- A verified [manual publication](#integrated-review-finalization) of the
  reviewed snapshot preceded registration and the original writer requires
  the unpublished base. A changed checkout alone is insufficient.
- The indivisible batch exceeds its combined Finding or serialized byte
  limit. Check the fixed originals with the required framing for
  [structured results](#structured-review-results) or
  [collected answers](#collected-review-answers). Never trim findings or
  replace valid answers to fit.

Optional padding, a transient failure or a clipped input cannot establish
permanent ineligibility. Never split a batch, rebind answers or use a
different entry to bypass the original requirements. At closure the
currently authorized owner rechecks the disposition and any required user
approval under the same exclusion. Retain every admitted original by
reference and all findings with their sources, including earlier
individual registrations. Clear the pending obligation only with the
recorded disposition. No synthetic Receipts or
Finding IDs, new storage of rejected content or eligibility from unregistered
answers. Retain the [completion restrictions](automatic-completion-redesign-plan.md#closure)
through edits, handoff and restore.

### Reviewing unchanged work

At cutover apply one [restart rule](runner-execution-specification.md#restarting-verification)
before and after Git publication. After seeing answers, each new group
for the same work requires explicit user approval, even after an approved
termination without registration. Changing only the base, revising the
Contract or intervening attempts without answers cannot clear that
requirement. A supplement stays with its original group. This adds no
approval or selector to ordinary first verification or a retry before
any answers.

1. Confirm [closure](automatic-completion-redesign-plan.md#closure) of
   the preceding request by ID. Check actual registrations and dispositions
   against their original assignments and authority. Distinguish confirmed
   zero registrations from missing evidence or unsettled effects. Any
   missing proof of expected registration or unsettled effect blocks
   the conflicting request.
2. When any slot has been registered for this work, retain the generation
   check through later withdrawals and failed verifications. The automatic
   `--rereview-of-generation` selector names the **last actual capture**,
   even if it has zero registrations. Check the earlier registration
   separately. Manual entry checks the same predecessor through its bound
   request. If no slot has ever been registered for this work, check
   the approved termination of any retained answers without requiring a
   generation argument.
3. A [change of authority](task-operation-specification.md#conditional-procedure-approval)
   may advance the counter repeatedly without capturing a target. These
   empty numbers cannot be selected and create no requests to close.
   A rolled-back capture consumes no number. Replace the current adjacency
   and same-Contract requirements with the last capture check and fresh
   authorization under current conditions. Allocate the current counter
   plus one. Preserve earlier findings and require new verification and
   independent judgments. Old permissions and passes do not transfer.

Choose the capture from the work being reviewed and the established
publication history. Reconcile uncertain effects first. If this Task
already published the work, apply the [published commit rule](#reviewing-a-published-commit)
on either route. Otherwise, with completion unstarted and no outstanding
publication, retain the original kind and its [completion binding](#git-snapshot-and-target-binding)
on both completion entries.

| Target | Fresh capture of unchanged work | Required completion evidence |
|---|---|---|
| `git_snapshot` | Compare the [staged material](runner-execution-specification.md#delegated-integrated-verification) and capture against the current base. | Matching single-parent commit under the existing Git checks. Only the authorized integrated snapshot path creates a commit. |
| Direct `git_commit` | Resolve the identical canonical commit read-only. | That exact commit. A prior Task publication is unnecessary. |
| `external_revision` | Capture the exact external value. | Identical external revision, reason and explicit `--external-revision-approved`. |
| `diff_fingerprint` | Capture the identical fingerprint. | Explicit `commit_not_required` only when no managed material changed. |

The last three are independent manual targets. Never substitute staged
files, require a commit subject, publish a commit or grant automatic
preparation for them. A manual Runner PASS alone does not change the route.
Retain all other eligibility, evidence and approval requirements.

### Reviewing a published commit

At cutover distinguish continuation from a [new review after withdrawal](automatic-completion-redesign-plan.md#published-review).
For an uninterrupted request or a permitted resume without withdrawal,
retain the [existing publication check](#integrated-review-finalization).
Only a confirmed qualifying registration permits the original completion
tail. Withdrawal or approved termination ends that authority.
Reconcile any outstanding operation first. An unknown publication or
completion blocks conflicting work. If completion is confirmed, report
it and use the normal reopen rules for later work.

After closure with confirmed publication and no Task completion,
apply the [shared checks](#reviewing-unchanged-work) at every restart.
Verify the publication for this Task independently of the
[registration outcome](#disposition-of-pending-answers). A verified
manual publication can precede all registrations. If none occurred,
verify confirmed absence and closure, including preservation and approved
termination of any permanently unregistrable answers. No Receipt is due
for an unissued submission. Always verify any actual or expected
registrations, including those after publication. Missing publication or
registration evidence cannot establish a manual publication with zero
registrations.

Obtain the exact commit from that publication. Reuse the original branch,
single-parent and tree checks, including when the branch has advanced.
A candidate alone, another commit with the same tree or an unconfirmed
ref update cannot supply this proof.

Even after a Contract revision, the original records establish only that
this Task already published that commit. Preserve the original reference
and bind that same commit as the new `git_commit` target.
Manual capture stays manual. For automatic reassessment only, use the
standard authenticated target entry with `--kind git_commit`. Apply the
[same generation selector rule](#reviewing-unchanged-work) regardless
of publication. Resolve the revision solely from
the bound publication. Reject a supplied revision or commit message.
For this case the preparation below replaces the snapshot, current
index and new subject requirements in [integrated finalization](#integrated-review-finalization).
Keep the existing permissions for the operations actually requested.

Require the [automatic request binding](database-specification.md#conditional-runner-persistence)
and its [preparation checks](runner-execution-design.md#conditional-runner-execution-design)
through dispatch, continuation, registration and finalization. There is
no new subject to reserve or recover. Use the commit reader and the
same fixed commit in the Packet, including when unrelated changes are
staged. Missing required material or proof holds the affected operation.
The existing all-severity Finding check still applies to automatic completion.

For both manual completion entries and automatic completion, recheck
the publication and all current gates before recording that same commit.
There is no candidate creation or ref update for this request. That
restriction survives interruption, further withdrawal and restore.
