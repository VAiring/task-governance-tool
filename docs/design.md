# task-governance-tool Current Implementation Design

Status: the immutable published product remains v0.10.0/schema v16/Viewer v4
sources v5-v16/20 leaves; its identity is fixed in `docs/release-install.md`.
The current unpublished candidate is v0.13.0 with SQLite schema v40, Viewer
snapshot v4 accepting source schemas v5-v40, and 24 public command leaves. Its
active implementation includes tool-owned Verification Receipt subjects,
versioned Review provenance, immutable Evidence References and completion
Bundles, deterministic Evidence JSON, and the explicitly opted-in trusted-local
verification Runner with a closed manual fallback. Schema v20 remains a
supported migration source and
audit-only Runner lineage; schema v40 is current persistence and retains the
schema-v21 Runner gate protocol unchanged.
Select-Split-Merge-Register is active only in the Skill instruction layer.
The Task database owns live state and evidence; completed execution narrative
belongs only in indexed history.

This document is the current implementation design for the behavior specified
in `docs/specification.md`. The [authority index](authority.md) and live Task
Contract select the applicable current owners and sections. Historical design captures
under `docs/history/` are non-authoritative and are never needed to implement,
operate, migrate, or review the supported product.

Collected source/registration/capture persistence uses the
[current collection value/storage design](database-design.md#collected-answer-value-schemas),
the [collection orchestration](review-completion-design.md#collected-answer-collection),
and [Bundle 4/index 3 graph validation](evidence-design.md#continuation-graph-validation).

## Design Summary

`task-governance-tool` is a small local-first Codex Skill and deterministic
Python CLI. The Skill supplies concise agent routing; the CLI owns structured
state transitions; SQLite owns local helper state; and the generated Viewer is
a read-only projection. Governing project documents, not SQLite or the Skill,
remain authority for project decisions.

The implementation deliberately avoids a general issue tracker or workflow
engine:

- normal operation is offline and uses no external model call;
- inspection does not create, migrate, recover, or repair state;
- target-project or Git mutation requires separate explicit authority;
- durable text uses its defined per-field bounds and is privacy-validated;
- external work never runs while a SQLite writer is held;
- state and artifacts have one physical project-scoped owner; and
- historical evidence cannot satisfy a current completion or review gate.

### Passing Validated Data Between Internal Steps

When successive steps need the same data under the same rules, pass the
validated values the next step consumes. For example, pass parsed entries or
canonical bytes and their digest instead of selecting the same rows, decoding
the same JSON or hashing the same bytes again. Keep the values local to the
operation that established their identity and scope. Public and standalone
entry points validate their own inputs. A normalized request describes the
requested change; only the writer can establish that the change is still valid.

For a batch that registers Findings, the original answer fixes the list of
reported Findings. Each insert changes which Findings are registered and can
change the completion gate. Within the admitted writer, reuse the original
list and account for successful inserts before a later step uses the registered
set. Evaluate the final gate on the resulting state. Rollback discards batch
progress. The [review registration design](review-completion-design.md#structured-result-registration)
owns the atomicity and exact-source checks.

A relevant write invalidates the affected state. A new transaction or connection
establishes its own database basis. After external work, recheck the live facts
required for the next effect. Fixed bytes can still describe their bound
original where the feature permits it. Keep existing writer, recovery and audit
checks at their owning boundaries. Passing a value inside its established scope
requires no new confirmation query, full scan or long-lived lock.

The [structural read lifetime](#structural-read-lifetime) and
[Usage snapshot reader](database-design.md#immutable-usage-persistence) define
their database scopes. [Evidence publication](evidence-design.md#schema-v19-bundle-and-evidence-publication)
passes canonical content to rendering and checks freshness before publication.
The [Viewer cache](viewer-design.md#incremental-cache-and-publication) exposes
disposable display copies; eligibility for publication belongs to its validated
source and publication guards.

## Conditional Response Usage Attribution Design

[Response usage attribution](usage-response-attribution-design.md) defines the
accepted response boundaries, operation-to-response correlation, per-execution
aggregation, and partial-observation design. Its applicability section retains
the current owners and the implementation/verification/review synchronization
conditions; this design entry alone changes no runtime behavior or schema.

## Source And Package Layout

The source repository contains governing documents, tests, fixtures, and one
self-contained installable package:

```text
AGENTS.md
docs/
  authority.md
  specification.md
  design.md
  history/
plan.md
tools/
  document_contract.py
  release_contract.py
  review_wait_basis.py
  review_wait_controller.py
  review_wait_direct.py
  review_wait_direct_repository.py
  review_wait_host.py
  review_wait_mcp_relay.py
  review_wait_observer.py
  review_wait_repository.py
  review_wait_runtime.py
  review_wait_server.py
  review_wait_service.py
  test_lanes.py
task-governance-tool/
  release-manifest.json
  SKILL.md
  agents/openai.yaml
  assets/task-viewer.template.html
  references/
    task_workflow.md
    cli_contracts.md
    reconciliation.md
    review_wait.md
  scripts/
    taskgov.py
    review_handoff.py
    review_wait_server.py
    task_governance_tool/
      review_wait_runtime/
tests/
fixtures/
```

Normal stateful use supports exactly one physical package at:

```text
<governed-project>/.agents/skills/task-governance-tool
```

User-wide, symlink, junction, and other reparse-point installs are unsupported.
The source repository has one development-only self-host exception: an
explicit `--repo` may use the physical package at
`<repo>/task-governance-tool` when the four fixed source-shape marker files and the
fixed package entry/manifest files identify that source shape and no competing
project-scoped install exists. It uses the same governed-root state resolver;
it is not a second state mode or install recommendation.

The supported runtime is Python 3.12 or newer for ordinary functionality on
Windows, Linux, and macOS. Windows retains the Python 3.12/3.14 full-suite
policy; representative Ubuntu 24.04 x86-64 and macOS 15 Apple Silicon checks
use Python 3.12. Public Runner execution supports Windows, Linux, and macOS under
explicit opt-in. Exact support and
publication boundaries belong to [the release/install record](release-install.md).

The package is self-contained. `scripts/taskgov.py` disables bytecode creation
before package imports. Release archives contain the package only, including
its bundled HTML template and manifest, and exclude source-repository tests,
fixtures, root documents, local configuration, generated state, caches, and
logs.

## Runtime Module Boundaries

Numerical collection is separated into `usage_values.py` (closed values),
`usage_adapter.py` (one approved source), `usage_repository.py` (independent
SQLite), and `usage_collection.py` (collection/setup composition), as defined
in [numerical persistence](database-design.md#numerical-collection-persistence).
Those modules are not part of core admission or gates. Optional host integration
belongs to [lifecycle collection](setup-state-design.md#lifecycle-usage-hook).
Turn attribution adds `usage_turn_adapter.py` (closed
operation/turn metadata), `usage_attribution_repository.py` (numerical migration
and core-reference resolution), `usage_attribution.py` (inclusive intervals
and set-based shared totals), and `usage_review_attribution.py` (numerical
reviewer participation from committed bindings). Their boundary is defined in
[turn attribution structure](database-design.md#conditional-turn-attribution-structure);
it does not install lifecycle hooks or alter core quality gates.

`usage_evidence.py`, `usage_evidence_repository.py`, and
`usage_evidence_service.py` own respectively immutable metadata formats,
numerical schema-3 replay/links, and isolated publication/Task-detail reading,
as specified in [immutable usage persistence](database-design.md#immutable-usage-persistence).
Core completion never invokes that worker or opens its store.

Current numerical factories select the schema-11 integer reconciliation repository,
whose selected change propagation is owned by
[reconciliation tracking](database-design.md#usage-reconciliation-tracking).
Its preserved indexed attempt ordering and retained locators are owned by
[numerical persistence](database-design.md#numerical-collection-persistence).
Its preserved schema-7 resumable publication audit is owned by
[immutable usage persistence](database-design.md#immutable-usage-persistence). Closed
transport relations and pure response partitions are delegated to
[response attribution structure](database-design.md#response-relation-and-partition-structure);
retained turn-policy modules continue to own historical interpretation.

`usage_wait_attribution.py` and `usage_wait_repository.py` add the
[schema-4 wait-decision projection](database-design.md#review-wait-decision-structure).
`review_wait.py` captures its current core basis for the conditional handoff
helper; it performs no timer control, review judgment or Task mutation.

The implementation keeps these narrow ownership boundaries:

- `cli_parser.py` owns public parser construction, common options, and
  sanitized parser error types.
- `cli.py` preprocesses lexical root options, uses that parser, orchestrates
  state and maintenance, and dispatches services and output emission.
  Setup, Doctor, Task edit/Runner Plan, completion workflow, and Review write
  services are imported inside their consuming handlers. Read-only Review
  preparation does not load those unrelated command implementations; validation,
  state resolution, source-only loading and operation order stay unchanged.
- `cli_handoff.py` owns the Handoff command family and its fixed result shapes.
  It reuses CLI context/read helpers; state resolution, retained-read cleanup,
  dispatch, and post-commit coordination remain in `cli.py`.
- `cli_output.py` owns the shared `CommandResult`, result construction, JSON
  size/identity fitting, bounded errors, and JSON/text stream emission.
- `cli_text.py` formats the existing Task, completion-check, Handoff, Review,
  and Verification Receipt human text from supplied projections. It does not
  select Tasks or perform operations; Review Packet rendering stays in
  `review_packet.py`.
- `compact.py` owns compact task projections and final byte caps.
- `project_scope.py` validates the governed root, physical package layout,
  self-host exception, containment, and effective Git-ignore preflight.
- `state_paths.py` defines fixed state names and shared containment and
  physical-identity validation. Exclusive durable file creation and opaque
  copying share their closed-file adoption rule. Both retain their
  no-clobber create, physical object checks, write bound and fsync. After the
  writer closes, adoption requires the same created device/inode and rereads
  the complete bounded file through
  the normal physical hash validator. Only the expected size and exact payload
  digest may produce a new closed-file identity. Copying also rechecks its
  original source identity after destination adoption. Replacement, changed bytes,
  unsafe paths or unstable rereads fail closed. This common rule applies to
  every caller, including Setup, publication, configuration and worker records;
  it is not a per-operation filesystem exception or a cached validity claim.
  Equal size and timestamp do not waive this read: modified bytes with a
  restored timestamp must also be refused. The additional read stays within
  the caller's existing size bound and retains the raw-reader lifetime guard.
- `no_replace.py` owns the OS-neutral no-replace entry using those shared
  validators and selecting `windows_no_replace.py`, `linux_no_replace.py`, or
  `macos_no_replace.py` for the native move; callers retain publication and
  cleanup policy.
- `state_resolver.py` is the sole production resolver for fixed state, bounded
  legacy discovery, identity, binding, recovery observations, and artifact
  targets.
- `state_transition.py` owns private staging, no-clobber publication, and
  bounded legacy cleanup.
- `state_separation.py` owns the closed state-separation record and retirement
  marker codec, read-only observation and exact physical publication. It does
  not select a database or validate business records.
- `setup_state_separation.py` owns explicit offline state separation and its
  retry sequence. `setup_state_inventory.py` owns its domain-bounded inventory
  and copying; neither introduces a general filesystem migration service.
- `sqlite_connection.py` owns configured SQLite connections, registered SQL
  functions, journal/sidecar preflight, and sanitized low-level errors.
  Existing-file opens resolve paths non-strictly and preserve URI escaping.
  UNC filenames use an empty URI authority (`file:////server/share/...`) so
  SQLite builds without URI-authority support can open the same physical file.
  The closed `ro`/`rw` modes, file guards and query-only read admission are
  unchanged; existing-only opens never fall back to creating a missing file.
- `sqlite_file_access.py` owns explicit product cursor/connection close on all
  supported platforms and process-local POSIX descriptor lifetimes across
  SQLite connections and raw readers; it stores no validation proof.
- `sqlite_transaction_trace.py` observes SQLite transaction boundaries through
  an enabled-only Connection/Cursor subclass; `sqlite_diagnostics.py` owns the
  opt-in operation scope, sanitized bounded buffer and fixed diagnostic sink.
- `debug_log.py` owns common diagnostic scopes, spans and the finite protected
  buffer; `debug_log_values.py` projects values and exceptions before buffering;
  `debug_log_sink.py` admits and appends the fixed daily diagnostic files.
- `project_binding_repository.py` owns validated binding snapshots and lineage,
  binding compare-and-swap, and cleanup-pending metadata updates. It uses the
  initialized connection/writer entry in `storage.py`; relocation intent,
  filesystem cleanup, and initialization orchestration remain outside it.
- `backup_metadata_repository.py` owns maintenance-policy rows and atomic
  managed-backup generation, pointer, outcome, and retention metadata. It uses
  storage-owned admission, including the existing migration-source path;
  physical copy, reconciliation, pruning, locking, and recovery selection stay
  with their existing callers.
- `async_backup_opportunity.py` owns bounded request publication and service
  ownership; `async_backup_service.py` owns the existing MCP service's ten-second
  observer, with no database or package-content hashing on idle observations.
  `async_backup.py` and `async_backup_state.py` own service-invoked child startup,
  one-attempt ownership and its runtime observation. The dedicated
  `async_backup_repository.py` and `async_backup_capture.py` own short live
  control/metadata transactions and private-copy validation/publication,
  respectively; the [Setup/state design](setup-state-design.md#asynchronous-backup-worker)
  defines their relationship to unchanged synchronous Setup/recovery helpers.
- `viewer_metadata_repository.py` owns Viewer maintenance read/seed and
  publication/attempt-outcome metadata. It keeps storage-owned admission and
  the existing short writer transactions; snapshot capture, rendering, file
  publication, policy, and locking stay with their existing callers.
- `schema_viewer_projection.py` owns the schema-34 migration and exact owned
  validation. `viewer_projection_repository.py` owns transactional revision
  marking, typed projection metadata, indexed changed-ID selection and explicit
  private-restore invalidation; neither renders or publishes display files.
- `schema_runner_lookup_indexes.py` owns the schema-35 migration and exact
  owned validation for indexed selected Runner/Evidence closure, under the
  [migration boundary](database-design.md#runner-closure-index-migration).
- `schema_viewer_finding_index.py` owns the schema-36 migration and exact owned
  validation for unfiltered selected Findings under the
  [Viewer index migration](database-design.md#viewer-finding-index-migration).
- `schema_integrated_subject.py` owns the [schema-38 migration](database-design.md#integrated-subject-reference-migration) and validates the nullable reservation reference on native Git manifests.
- `schema_evidence_reference_index.py` owns the schema-37 migration and exact
  owned validation for [source reverse lookup](database-design.md#evidence-reference-source-index-migration).
- `evidence_projection_metadata_repository.py` owns projection-state read/seed,
  cycle-owned source-generation advance, and publication outcomes. Locked entries
  reuse the caller's transaction; the outer outcome writer uses storage admission.
  Bundle construction/capture and file publication remain with existing owners.
- `storage.py` remains the shared entry for migrations, initialized admission,
  repositories, and transaction-scoped queries, re-exporting the connection
  primitives, binding, operational metadata, Review, Verification Receipt, and
  completion-history/Bundle, Evidence, and Runner repository APIs for existing callers.
  Feature modules do not open raw SQLite connections; Task-row error mapping remains with
  stored-state validation.
- `schema_preservation.py` freezes and compares predecessor rows, identities,
  unaffected objects and migration history for the review and session-slot-index migrations,
  as defined in [migration sequence](database-design.md#migration-sequence).
  Each migrator retains admission, intentional DDL and transaction ownership.
- `schema_completion_cycles.py` owns the ordered completion-cycle SQL
  definitions; migration execution and transaction ownership stay in `storage.py`.
- `schema_verification_receipts.py` owns the ordered Verification Receipt SQL
  definitions and versioned completion Verification-basis guards; storage
  retains migrations, validation, and transaction ownership.
- `schema_evidence_ledger.py` owns the ordered Evidence Ledger capture SQL and
  its provenance trigger; storage retains schema validation and migration execution.
- `schema_completion_evidence_bundles.py` owns the ordered Bundle SQL
  definitions, versioned Bundle tables, criterion-link matrices, cycle
  Evidence-basis guards, and their immutable predecessor schema tags; storage
  retains migration, sealing, and Bundle/cycle transactions.
- `schema_automatic_completion.py` and `automatic_completion_repository.py`
  own [isolated automatic progress storage](database-design.md#conditional-automatic-completion-storage).
  The service selects the next stage and owns the transaction.
- `schema_verification_runner.py` owns versioned Runner table, index, and
  trigger SQL and pure SQL normalization support; storage retains schema
  recognition, migration composition/execution, and transaction ownership.
- `task_values.py` owns shared Task scalar/text/privacy validation, its
  constants, and the existing `TaskValidationError` type. Task, Contract,
  Review, and storage consumers import these values directly.
- `schema_task_event_notes.py` owns Setup-only schema-28 note-body DDL,
  migration, preservation proof and full-body storage validation.
- `tasks.py`, `ordering.py`, and `selection.py` own Task operation validation,
  lifecycle, current/list projections, the shared sequential predecessor
  predicate, and next-task selection.
- `task_registration.py` decodes explicit Task batches and expands only supplied
  common values into existing Task inputs; `tasks.py` retains the shared row
  writer and atomic registration boundary. After commit the
  [registration adapter](task-operation-design.md#registration-adapter-and-partial-add-recovery)
  reuses [folder preparation](setup-state-design.md#task-work-folder-preparation)
  for the new IDs only.
- `task_show_projection.py` assembles Task detail on the caller's snapshot,
  including its result type, fixed normal/audit presentation, and internal
  latest-history text fallback. Normal presentation retains operational
  evidence from the existing validated readers before omitting audit details.
  CLI Runner selection and connection orchestration remain in `cli.py`.
- `stored_task_validation.py` owns source-schema-aware stored Task row/batch
  validation, raw fetches, Contract relationships, and same-snapshot Task reads.
  `storage.py` supplies source-schema limits and the fixed stored-state failure
  boundary rather than duplicating Task semantics.
- `completion.py`, `completion_workflow.py`, and `git_snapshot.py` own typed
  completion evidence, read-only Git observations, completion planning, and
  review-to-commit snapshot binding.
- `completion_history_repository.py` owns latest, single-Task, and batched
  history reads plus their metadata queries on the caller's connection.
  It uses shared storage cycle/Receipt checks and the Evidence validation repository.
- `completion_history_projection.py` owns the bounded public cycle projection;
  `storage.py` alone inserts immutable cycles.
- `completion_bundle_repository.py` owns prepared Bundle validation and
  Bundle/member/Finding-snapshot persistence on the caller's writer. It uses
  the Evidence validation repository's stored Bundle reader; native Bundle/cycle
  coordination remains in `storage.py`;
  the repository neither opens a connection nor commits the operation.
- `verification_results.py` decodes the fixed external-verifier stdin declaration
  into existing Receipt inputs without executing verification or inferring coverage.
- `finding_resolutions.py` expands explicit selected ID/reason groups; `reviews.py`
  retains same-Task ownership, existing resolution writes, and atomic batch
  coordination without changing review gates.
- `verification_receipts.py` owns caller Receipt validation, exact-current
  classification, same-Receipt Packet binding, completion-gate evaluation, and the bounded Task-show read
  model.
- `verification_receipt_repository.py` owns Receipt snapshots, append queries,
  and version-aware legacy-label/internal-subject stored-row validation using
  the caller's connection and writer. `storage.py` retains schema/migrations
  and full database admission; Evidence References, events, and outer
  commit/rollback remain with their existing owners.
- `review_provenance.py` owns the closed Review provenance matrix, canonical
  v1/v0/null public union, and provenance digest without SQLite access.
- `review_repository.py` owns stored Review Receipt/Finding validation,
  provenance relation reads, and atomic Receipt/provenance insertion using the
  caller's connection and writer. Shared admission, Evidence Reference creation,
  events, and outer commit/rollback remain with their existing owners.
- `review_session_repository.py`, `review_session_transport.py` and
  `schema_review_sessions.py` own the core reviewer relation, pure
  exact-byte transport and setup migration respectively. Their
  [registration integration](review-completion-design.md#conditional-core-reviewer-binding-structure)
  is active in schema 25 after explicit setup. The
  repository rechecks the existing Receipt/Reference, current target and
  execution in its caller's writer; it neither uses numerical storage nor
  commits independently. Ordinary commands never initialize the relation.
- `review_handoff_transport.py` owns shared bounded physical-file operations,
  pure Packet/result validation and handoff JSON emission. Its consumers retain
  their own live admission, leases and effects. `review_handoff_originals.py`
  owns complete saved-batch confirmation and original inventory/composition;
  the CLI entry owns parsing, admitted save and public registration dispatch.
  Common consumers do not depend on the CLI entry's private helpers.
- The conditional [review continuation model](database-design.md#conditional-review-continuation-storage)
  separates pure selection in `review_continuation.py`, core persistence and
  registration in `review_continuation_repository.py` and
  `review_continuation_registration_repository.py`, snapshot acquisition in
  `review_continuation_handoff_repository.py`, and frozen Evidence composition
  in `review_continuation_evidence.py`/`review_continuation_evidence_repository.py`.
  `schema_review_continuation.py` owns only the explicit Setup migration.
  [Helper/finalizer composition](review-completion-design.md#conditional-continuation-composition)
  uses `review_handoff_continuation.py`, `review_handoff_originals.py`,
  `review_preparation.py`/`review_preparation_repository.py` and
  `review_finalization_continuation_repository.py`; host orchestration remains
  in the existing managed modules. Request-round codec, cross-store transition
  and cleanup observation are separate runtime repository responsibilities.
- `evidence_ledger.py` owns authority/criterion canonicalization, closed
  assurance/producer dispatch, Evidence Reference projections and digests,
  and capture-version source guards without SQLite access.
- `evidence_repository.py` owns authority/criterion, manifest, Reference, and
  criterion-link persistence and their local stored-data validation on the
  caller's connection. Its manifest-only Reference reader is shared by selected
  Task and Runner consumers.
- `evidence_validation_repository.py` owns shared all-source and selected
  Evidence validation, Bundle relation/history validation, stored/native Bundle
  acquisition, and projection snapshot assembly on the caller's connection.
  It consumes the local Evidence, Runner, and Bundle persistence repositories;
  global admission, recovery policy, and outer transactions remain storage-owned.
- `evidence_projection.py` owns canonical Bundle/index construction, stored
  Bundle reconstruction, digest validation, and captured-basis rendering.
- `verification_runner_repository.py` owns stored Runner record types, graph
  validation, generation/current snapshot reads, and T1, terminal, and restart-
  cleanup database operations on the caller's connection. It uses the local
  Evidence repository APIs; storage retains schema admission and the Evidence
  validation repository owns Bundle validation. The service retains selection,
  process/lock ownership, and outer commit/rollback.
- `verification_runner_selection.py` owns current-basis and snapshot selection,
  stored physical-basis checks, and the terminal classification shared by launch.
  It remains in the Runner service layer; `verification_runner_service.py`
  retains T1/T2 orchestration, process execution, locking, and cleanup.
- `evidence_publication.py` owns storage-backed capture, fixed-path publication,
  generation/outcome recording, and read-only physical projection status.
- `artifact_manifest.py` owns safe bounded Git leaf observation, exact rename
  classification/order, opaque/complete manifests, and manifest digests. Git
  observation is separate from the short DB binding transaction.
- `reviews.py` owns review target, receipt, finding operations and deterministic
  gate evaluation; `review_packet.py` owns bounded read-only review context.
  `review_packet_binding.py` owns its pure transient Task/Contract comparison
  value shared by target capture, Packet reads, and explicit audit recovery.
- `contract_content.py` owns Contract field selection, normalization, authority
  value validation, and supplied stored-row content validation/projection.
- `contracts.py` owns Contract reads, immutable revisions, and invalidation.
- `checkpoints.py` owns optional append-only checkpoints.
- `handoffs.py` owns the local handoff outbox; selection never depends on
  handoff or adapter state.
- `effort.py` owns the optional deterministic Effort Advisory and no task
  transition.
- `setup.py` orchestrates explicit initialization, migration, recovery,
  relocation, maintenance opt-in, and direct Viewer repair.
- `setup_features.py` owns the separate Setup-only optional selections;
  `setup_feature_config.py` owns their bounded choice file and physical profile
  writes. Feature readers and Runner's existing publisher retain ownership.
- `doctor.py` combines read-only package, scope, and project observations.
- `self_status.py` is the bounded package-integrity inspector used internally
  by doctor; there is no public `self` command.
- `backup.py`, `artifact_lock.py`, and `maintenance.py` own managed SQLite
  copies, one-byte artifact locks, policy state, and post-commit coordination.
- `viewer.py`, `viewer_config.py`, and `viewer_maintenance.py` own compatible
  snapshot reads, strict presentation configuration, safe HTML rendering, and
  generation-based publication.

The closed Runner architecture registry is at
[Trusted-Local Runner Architecture](runner-execution-design.md#trusted-local-runner-architecture).

The bundled template is a complete offline HTML/CSS/JavaScript application. It
has no external dependency, server, database connection, or network API.

The root `tools/release_contract.py` is repository-only verification tooling,
not an installable package module or public CLI leaf. It disables bytecode
generation before importing package code, derives parser leaves and release
versions from their owning runtime modules, delegates packaged-core inspection
to the runtime manifest inspector, and reads the tracked inventory with one
bounded shell-free `git ls-files -z`. Its deterministic findings cover
manifest/package drift, release metadata, license, active command inventories,
CI wiring, and generated-artifact exclusions without creating state or
changing a target project.

For the explicitly approved Task-specific verification procedure, the repository-only
`tools/release_contract_entry.py` adapts a metadata-free fixed Runner copy. Its
required expected tree comes from the original staged index after the adapter and
all reviewed changes are staged, and is pinned in that Task's procedure and Plan.
It reconstructs Git metadata only in a disposable directory outside the source,
ignoring inherited Git configuration, and compares the complete reconstructed tree
before passing its tracked paths to every unchanged release-contract check.
A mismatch fails verification. It neither infers the expected tree from the copy
nor adds a tree-input or Plan-registration prerequisite to normal automatic entry.
An explicit `--scratch-root` may select an existing temporary parent outside
the fixed source; only the newly created temporary child is removed. Without
that option the adapter retains the ordinary OS temporary location. Each Git
operation has a 180-second timeout to allow the approved shared-drive scratch;
the Task's Runner step retains its separately approved overall resource limits.

The root `tools/test_lanes.py` is the single repository-only owner for the
module-level `fast`, `integration`, and `release` test manifest and the CI
event/Python/lane matrix. It discovers with the same `unittest` start,
top-level directory, and pattern as the prior full command, rejects loader
errors, duplicate IDs, duplicate ownership, unassigned modules, and stale
manifest modules, and preserves discovery order when filtering. Within the one
mixed backup/Viewer performance module, a closed four-ID allocation identifies
two deterministic functional/capacity tests and two manual wall-clock
qualification tests. CI event filtering occurs only after the complete module
manifest and this allocation validate. `all` is a meta-lane over the unchanged
standard suite, not a fourth maintained list.
The runner disables bytecode generation, performs no network or repository
write, and is not an installable package module or public CLI leaf.
`test_lanes.isolated_cli_caller` supplies the existing deterministic caller for
disposable CLI fixtures and restores only the prior caller value, including absence,
on success or failure. `tools/unittest_entry.py` uses that same scope for explicit
selections in a clean verification process. Identity-negative fixtures can
remove or override the value. This is repository test setup; production Runner
environment construction and genuine executor identity admission stay unchanged.
The repository-only Windows comparison runner reuses that discovery. It writes
per-shard test outcomes and timings to the job's explicitly selected result directory.

### OS Operation Boundary

The [approved platform expansion](specification.md#package-runtime-and-generated-state)
separates only operations whose mechanics differ by OS. The following is the
implementation boundary for that expansion; the module inventory above and
the [Runner registry](runner-execution-design.md#closed-runner-slice-module-registry)
continue to describe the implemented runtime until their owning changes land.

| Operation | Shared or existing caller responsibility | OS implementation responsibility |
|---|---|---|
| Artifact lock | Validate the target and open-file identity, own the lifetime, and map contention/failure through existing callers. | Acquire and release a non-waiting exclusive lock. |
| No-replace publication | Validate containment, source/destination identity, publication order, and failure cleanup. | Perform the no-replace move without an overwrite fallback. |
| Execution environment | Select the admitted runtime and its use period under the Runner contract. | Observe the executable through OS-specific mechanics and construct the OS environment. |
| Process management | Define the execution request; interpret results, decide cleanup acceptance, and construct/persist Evidence through the existing Runner owners. | Launch, monitor, stop, enforce the applicable OS limits, and release native resources. |

Use small internal operation entry points to select the OS implementation;
consumers call the same operation without repeating Windows/Linux/macOS
selection. Do not introduce a general plugin registry or wrap standard-library
operations that already provide the required portable behavior. Task completion,
SQLite transaction ownership, canonical path resolution, and Evidence assembly
do not move into native adapters.

`artifact_lock.py` retains shared lock validation/lifetime; the native
acquire/release mechanism changes behind
it. Windows acquire/release calls reside in `_artifact_lock_windows.py`,
selected internally by `artifact_lock.py`; callers keep the existing
`zero_wait_artifact_lock` entry point and error handling. On Linux and macOS
the internal acquire/release functions use non-waiting `fcntl.flock` on the
independently opened descriptor, so same-process and cross-process contention
are both rejected. Other OS lock mechanics remain unchanged.
The logger selects `require_single_link=True` on this shared entry point,
checking both descriptor and pathname link counts before its first write and
after acquisition. Other callers retain their existing default admission.
`no_replace.py` retains containment and identity checks before and after the
native move;
`windows_no_replace.py` owns only the Windows rename call, while
`linux_no_replace.py` calls libc `renameat2` with `RENAME_NOREPLACE`, and
`macos_no_replace.py` calls `renamex_np` with `RENAME_EXCL`. Both use
filesystem-encoded paths. Missing API or rejected operation raises a failure;
neither falls back to rename, replace, or copy/delete. These OS
primitives do not themselves establish full ordinary-function support.
Setup, backup, Evidence, and Viewer callers retain their operation-specific
publication and recovery policy.
Existing replace-based publication is not converted to no-replace publication.
The existing same-process double-acquisition rejection and subsequent lock
reuse remain part of the lock behavior, not just cross-process exclusion.

Real-OS checks cover file operations, ordinary Task/storage flows,
[Runner preparation](runner-execution-design.md#typed-process-value-boundary),
and [private POSIX execution](runner-execution-design.md#private-posix-process-execution)
through the repository platform entry. Linux/macOS public dispatch connects the POSIX
adapter to the existing parent service, completion, and Evidence path under the
[OS-specific Runner guarantees](runner-execution-specification.md#approved-os-specific-runner-guarantees).
No all-function relocation, file-count target, or Windows-equivalent native
implementation is an acceptance condition.

## Public CLI And Serialization

### Command Surface

The parser implements the [formal command inventory](specification.md#command-inventory).
The [standalone CLI guide](../task-governance-tool/references/cli_contracts.md#invocation-and-public-inventory)
also retains a complete inventory for the distributed package.

The explicit `backup protect` operation follows the
[protection publication boundary](setup-state-design.md#explicit-protection-publication).
There are no public `db`, `self`, `web`, export, repair, general maintenance,
ordinary-backup control, live restore, relocation, or adapter commands.
Public `--db` is rejected. Internal
path injection remains available only to repositories, services, and tests.
`--repo` defaults to the current directory because a governed project need not
be a Git repository; runtime never silently re-roots it to a Git worktree.
Invocation while the current directory is either supported package root
requires explicit `--repo`, preventing the package from becoming the governed
project accidentally. Setup alone accepts the bounded backup interval,
retention, relocation-confirmation, and explicit optional-feature choices;
normal Skill routing supplies
backup defaults and passes a token only after the explicit preview/approval
flow.

Root preprocessing recognizes lexical `--json`, removed commands, and removed
or unknown root options before package, project, Git, or state resolution. A
rejected token or option value is never echoed. Argparse contains no
compatibility subparsers.

The Task-edit parser marks its diagnostic context explicitly; the root also
uses the parsed command identity when rejecting remaining arguments. It resets
that context for each parse, so values that resemble command words cannot
select another command's diagnostics. Syntax categories emit fixed text;
missing-value classification matches the complete parser-generated form against
registered actions and emits only that action's fixed option name. All unknown
forms use fixed help guidance. Other parser behavior and the bounded envelope
remain unchanged; Contract-domain guidance stays in the Task operation owner.

The optional `--records-only` restriction and read-only host configuration
proposal are owned by the [Task operation adapter](task-operation-design.md#ordinary-record-authorization-adapter).
Their two-class authorization boundary does not expand this command inventory.

`setup` is the only initializer, migrator, recovery/relocation confirmer,
maintenance opt-in, and direct Viewer repair surface. `setup --read-only`
builds a no-write plan. `doctor` is the sole diagnostic, is inherently
read-only, never repairs anything, and is not a normal Task-loop prerequisite.

### Output Boundary

`cli_output.py` carries the shared result and formats its public envelope.
Its internal mutation and maintenance metadata is preserved for `cli.py`,
never serialized. Command context, dispatch, connection ownership, and the
post-commit coordinator remain in the orchestration layer.

JSON uses the stable envelope:

```json
{
  "ok": true,
  "command": "task.show",
  "project_id": "tg_project_...",
  "data": {},
  "warnings": [],
  "errors": []
}
```

No public envelope contains `db_path` or another internal path. Errors use
stable codes and sanitized fixed messages. Text output is concise and
operational and likewise exposes no database, backup, Viewer, staging, or
package path.

Only final CLI JSON emission uses compact separators and unescaped Unicode.
It writes UTF-8 plus LF to the binary stdout stream (or Unicode to an in-memory
text stream), independent of the Windows console encoding. Keys retain their
existing recursive sort, except insertion-ordered Review Packets.
`serialized_json_size` deliberately retains the prior pretty/ASCII/CRLF
compatibility budget for row selection, diagnostic omission, and rejection.
It is not the wire serializer or the saved Evidence canonical serializer;
compaction changes neither the selected content nor Evidence/Viewer/text.

Exit status is 0 for success, 1 for parser/input validation, and 2 for
database, migration, project-state, or service failure unless a command's
fixed contract narrows it.

Default read models and compact projections use explicit allow-lists. They
never serialize a raw SQLite row. Compact current and next results are capped
at 24,576 and 16,384 UTF-8 bytes. Completion check is capped at 8,192 bytes,
checkpoint caller input at 6,144 bytes, and a complete Review Packet at 32,768
bytes. The final JSON boundary also bounds lexical parse errors and replaces an
otherwise unbounded message with a fixed omission message.

Inspection leaves are no-create and no-write except for the separately opted-in
[development diagnostic files](specification.md#common-debug-logger).
Explicit `--read-only` and `doctor` suppress that logger. A missing database,
migration-required source, unsupported journal, invalid identity/binding, or
busy database returns its stable error and the command's fixed empty data
shape. Successful business writes describe the record they committed; only
after commit may bounded maintenance warnings be appended.

## Canonical State And SQLite Boundary

### Fixed State Resolver

[Setup and state operation design](setup-state-design.md#fixed-state-resolver) owns this complete
section. Shared contracts retain their existing owners.

### Journal And Connection Rules

Live operational access supports rollback-journal SQLite only. Before any
existing-database read, write, or migration, the storage caller uses
`sqlite_connection.py` journal preflight, which:

1. rejects lexical `<db>-wal` or `<db>-shm` entries;
2. reads only the fixed SQLite header;
3. rejects a valid header whose read or write version indicates persistent
   WAL; and
4. leaves rollback `-journal` files to SQLite's normal locking/recovery rules.

The check does not open SQLite, checkpoint, change journal mode, delete a
sidecar, or disclose a path/header/OS error. WAL maps to
`unsupported_journal_mode`; unreadable headers use a sanitized internal error.
A short, invalid, or unknown header is not mislabeled as WAL and proceeds to
normal schema validation.

Every product opener supplies its admitted physical path to the shared
connection-lifetime wrapper, independently of logging. It tracks returned
cursors with weak references. Explicit connection close first checks native
thread/open eligibility and closes outstanding native cursors, then closes the
connection. SQLite's deferred native close must not leave a live statement,
database lock or last-write timestamp finalization waiting for cursor GC.
This applies on Windows as well as POSIX; native SQL, transaction and context
manager behavior remains unchanged. Owners still close explicitly in `finally`
on their owning thread. Same-thread GC retains native connection cleanup as a
fallback on every platform; it is not lifecycle authority.

On POSIX, native SQLite open and
close registration and raw-reader ownership share a short process mutex. The
registry keys device/inode, not path spelling, and counts connections and active
raw readers. Raw readers share one descriptor and use independent positional
reads; bytes and validation results are never cached. Closing a header, control
hint or hash reader defers the native descriptor close until no product SQLite
connection or raw reader remains for that inode. This protects other threads,
not just the caller's own transaction. SQL and hashing run outside the mutex.

Failed native close retains POSIX file protection. Same-thread garbage
collection is a fallback for its registration. An abandoned wrong-thread
connection fails closed by
retaining its raw descriptors until process exit. Repeated stable observations
reuse the descriptor, not its contents. Exceptional replacement descriptors
are retained against their actual inode; an unidentifiable descriptor is held
until all registered connections close. No failed OS close is retried.

All core, numerical, operational and private-copy product openers participate;
unmanaged external SQLite factories, forked live connections and independent
SQLite libraries in one process are unsupported. Windows uses ordinary
per-reader descriptors without the POSIX inode registry. Offline Setup copying and closed private-copy fsync
retain their existing ownership; no live raw-copy fallback, WAL conversion,
`immutable=1`, subprocess, retry or schema change is introduced.

Read connections use:

```text
file:<absolute-uri>?mode=ro
PRAGMA query_only=ON
BEGIN
```

They never use `immutable=1`. Schema history, required objects, project
identity/binding, and command rows are read from the same transaction.
An authorized numerical collector or explicit numerical Setup may recover a
failed read reporting SQLite's exact `READONLY_ROLLBACK` classification through
the bounded [numerical crash-recovery boundary](database-design.md#numerical-crash-recovery).
This is SQLite's native interrupted-transaction rollback, not semantic repair.
General readers, previews and diagnosis never switch to a writable connection.
`task show` combines task, events, review evidence, handoff summary, Contract,
checkpoint, completion history, and Verification Receipt evidence in one
snapshot. Handoff list reads count and rows together. Viewer capture reads
generation, tasks, events, and history in one compatible-schema transaction.
`task next` deliberately uses one
transaction for status/paused advisory and another for candidates; cross-phase
staleness is advisory only, while each phase remains internally coherent.
`task context` reuses the retained read for its default current/next selection
and complete selected detail; live marker-2 detail retains the existing
physical-observation and Task-revalidation phases outside that transaction.

Write services perform caller validation and all Git or other external
observation before opening the writer. They then:

1. run journal preflight;
2. acquire `BEGIN IMMEDIATE`;
3. revalidate schema, project ID, binding hash/generation, task status,
   ordering, Contract revision, review target/generation, and other
   operation-specific basis;
4. persist business rows and events in one savepoint/transaction; and
5. commit and close before formatting or maintenance.

`updated_at` alone is never a concurrency token. No external process, sleep,
backoff, copy, render, model call, or configured command runs while the writer
is held. Residual SQLite busy/locked results map after the normal driver wait to
`database_busy`, exit 2, with no raw SQLite text or retry question. Handoff
record may retry its whole fresh local transaction once. The Runner's
[terminal save](runner-execution-design.md#runner-parent-service-and-audit-graph)
reuses its proven in-memory result after native busy contention.

Asynchronous backup follows its private
[live-control admission](database-specification.md#asynchronous-backup-admission):
the live reader closes after SQLite captures the copy, before complete copied
content validation. Its short metadata writer admits only the consumed control
basis and performs no copy, full audit, artifact scan or child launch. This
does not change normal Task writer admission or Setup/recovery protections.

### Structural Read Lifetime

`sqlite_admission.py` composes repository structural readers inside a lexical
scope. `_inspect_database`, `_admit_current_database`, current structure/Task
read admission and standalone schema admission own their scopes; nested calls
join, and exit discards their structural facts. For public `task show` and
`task context`, the resolver also lends its observed migration version to
readers of that exact query-only transaction. It observes the connection
before the first version query and releases the observation on command exit.
The inner structural scope and the retained version share one native observer.
Each owner releases only the observer it acquired. If the connection object is
reinitialized, its replacement handle establishes its own observer and facts.
Nested savepoints and bounded read-only CTEs can preserve the version inside the
resolver's explicit query-only BEGIN. A traced write attempt, including a
CTE-prefixed write rejected by SQLite, revokes it. Unclassified or oversized
CTEs require a fresh read. Transaction end, DDL and connection replacement
also require a fresh read.
Readers after external Git selection establish a fresh basis. Task, Evidence,
Receipt and review validation still run on their original paths.

`same_read_fact` accepts only immutable values produced by the decorated
repository functions: schema version, fully validated migration-marker set,
complete current schema contract and frozen project/binding snapshot. It never
caches domain verdicts, caller proofs or failed validations. Unknown injected
connections and reads outside an active transaction validate afresh.

Core openers use `AdmissionConnection`, preserving the file-lifetime guard and
native SQLite semantics. Only an active admission scope installs its temporary
native trace callback. A bounded prefix distinguishes known read statements;
all other statements conservatively expire the epoch, including transaction
controls through cursors, scripts and implicit commits. No SQL text is retained
or logged. Existing caller trace callbacks are forwarded and restored, including
replacement during admission. Reuse also checks native transaction presence,
write count and row/text factories. Assigning or deleting either factory expires
that epoch, including a temporary replacement restored during a multi-query
read. Only the version acquired while the retained observation remains valid
can be reused. The main/temp schema cookies and query-only/FK
controls are read once for each observed epoch, then reused while those cheap
observations remain unchanged. Replacing the native authorizer, SQL functions,
collations, progress handler or execution limits expires the observations so
the next query uses the new policy and implementations. These changes, native
`setconfig`, copy and deserialize invalidate the affected connection before
and after the attempt, including failure.
Post-call invalidation also covers observation first established during native
argument conversion or callbacks; a pre-call increment alone cannot cover facts
created before the native change takes effect. A control change during probing cannot establish a
reusable basis. Separate connections cannot share
facts, and no savepoint owned by a consumer is released to test validity.

The Runner repository may separately batch fully validated historical domain
records within one connection and one observed read epoch. This is the lexical
[historical admission scope](runner-execution-design.md#delegated-verification-worker),
not an additional `same_read_fact` return type. It retains full generation
reconciliation, discards its records on exit, and opens a fresh scope for the
final native recheck. Structural admission and physical-file readers retain
their own validation and resource ownership.

The same temporary native trace multiplexer can notify the separately owned
[Usage component-registration reuse](database-design.md#usage-reconciliation-tracking)
scope of statements and native control invalidation. That writer-local consumer
does not add domain results to structural facts. Listener exit preserves other
observer owners and the caller's current trace callback; SQL is not retained.

This facility neither opens nor extends a transaction. Fresh writers retain
`BEGIN IMMEDIATE` and revalidation; external effects end the old read before
their guard. Full audit is the default for unconverted consumers. Ordinary
project control reads omit only the blanket completion-cycle count; full
admission retains it, including doctor/recovery's common-entry composition.

### Migration Sequence

Current detail is owned by the [Database persistence and migration design](database-design.md#migration-sequence).

### Schema-v20 Physical Foundation

<a id="exact-schema-v20-physical-contract"></a>
<a id="schema-v20-public-contract"></a>

Current detail is owned by the [Database persistence and migration design](database-design.md#schema-v20-physical-foundation).

<a id="schema22-reservation-cleanup-design"></a>

<a id="current-schema-v22-reservation-cleanup-design"></a>

<a id="current-schema-v24-ownership-and-verification-declaration-design"></a>

<a id="current-schema-v25-ownership-and-reviewer-binding-design"></a>

<a id="current-schema-v27-ownership-and-reviewer-binding-design"></a>

<a id="current-schema-v28-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v29-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v30-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v31-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v32-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v36-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v37-ownership-reviewer-binding-and-task-notes-design"></a>

<a id="current-schema-v38-ownership-reviewer-binding-and-task-notes-design"></a>

## Current Schema-v40 Ownership, Reviewer Binding, And Task Notes Design

Current detail is owned by the [Database persistence and migration design](database-design.md#session-ownership-migration)
and its [reviewer binding migration](database-design.md#conditional-reviewer-binding-migration)
and [combined session slot migration](database-design.md#combined-session-slot-migration)
and [Task event note body migration](database-design.md#task-event-note-body-migration)
and its [supported declaration delta](database-design.md#current-schema-v22-reservation-cleanup-design).

<a id="schema21-runner-gate-basis-design"></a>

## Schema-v21 Runner Gate-Basis Design

<a id="migration-identity-and-exact-owned-delta"></a>
<a id="closed-gate-tags-and-parent-guards"></a>
<a id="migration-reentry-and-preservation-algorithm"></a>
<a id="bundle-evidence-viewer-backup-and-recovery-compatibility"></a>

Current detail is owned by the [Database persistence and migration design](database-design.md#schema-v21-runner-gate-basis-design).

## Stable Project Identity, Binding, And Relocation

<a id="schema-v14-identity"></a>
<a id="bounded-legacy-and-recovery-discovery"></a>
<a id="relocation-token"></a>
<a id="staged-publication-and-cleanup"></a>

[Setup and state operation design](setup-state-design.md#stable-project-identity-binding-and-relocation) owns this complete
section, including the compatibility subsection anchors above. Shared contracts retain their existing owners.

## Task State And Selection

<a id="task-model-and-events"></a>
<a id="shared-stored-task-rowbatch-validator"></a>
<a id="stored-contract-pointer-relationship-boundary"></a>
<a id="sequential-ordering"></a>
<a id="done-immutability-and-reopen"></a>

Current detail is owned by the [Task operation design](task-operation-design.md#task-state-and-selection).

## Completion Evidence And Review

[Review, Verification, and completion structure](review-completion-design.md)
has one owner; Evidence provenance and construction retain their separate
delegation below.

### Typed Completion Evidence

Current detail is owned by the [Review and completion design](review-completion-design.md#typed-completion-evidence).

### Review Target And Git Snapshot

Current detail is owned by the [Review and completion design](review-completion-design.md#review-target-and-git-snapshot).

### Receipts, Findings, And Gate

Current detail is owned by the [Review and completion design](review-completion-design.md#receipts-findings-and-gate).

### Provenance, Evidence Ledger, And Bundle Structure

<a id="capture-and-projection-module-ownership"></a>
<a id="schema-v18-capture-and-subject-foundation"></a>
<a id="evidence-reference-and-manifest-construction"></a>
<a id="schema-v19-bundle-and-evidence-publication"></a>

Current detail is owned by the [Evidence design](evidence-design.md#provenance-evidence-ledger-and-bundle-structure).

### Review Packet

Current detail is owned by the [Review and completion design](review-completion-design.md#review-packet).

## Test-Only Independent Evidence Reader

Current detail is owned by the [Evidence design](evidence-design.md#test-only-independent-evidence-reader).

## Completion Cycle History

<a id="schema-v15-through-v20-activation"></a>
<a id="native-done-and-reopen-transactions"></a>
<a id="public-history-projection"></a>

Current detail is owned by the [Review and completion design](review-completion-design.md#completion-cycle-history).

<a id="schema-v21-manual-receipt-arm-and-bundle-integration"></a>

## Current Schema-v22 Manual Receipt Arm And Bundle Integration

<a id="ownership-and-data-model"></a>
<a id="receipt-write-and-freshness"></a>
<a id="completion-and-read-integration"></a>
<a id="schema-viewer-packaging-and-tests"></a>

Current detail is owned by the [Review and completion design](review-completion-design.md#current-schema-v22-manual-receipt-arm-and-bundle-integration).

## Task Contracts, Checkpoints, Handoffs, And Effort

<a id="immutable-task-contract-revisions"></a>
<a id="typed-checkpoints"></a>
<a id="local-handoff-outbox"></a>
<a id="optional-effort-advisory"></a>

Current detail is owned by the [Task operation design](task-operation-design.md#task-contracts-checkpoints-handoffs-and-effort).

<a id="approved-tg-m16-reduced-loop-discipline-trial-design"></a>

## Reduced Loop Discipline Design

Current detail is owned by the [Task operation design](task-operation-design.md#reduced-loop-discipline-design).

## Setup, Doctor, Backup, And Maintenance

<a id="shared-scope-preflight"></a>
<a id="doctor"></a>
<a id="setup-plan-and-stages"></a>
<a id="maintenance-policy-and-managed-backups"></a>
<a id="post-commit-coordinator"></a>

[Setup and state operation design](setup-state-design.md#setup-doctor-backup-and-maintenance) owns this complete
section, including the compatibility subsection anchors above. Shared contracts retain their existing owners.

## Static Viewer

The current snapshot publication, presentation profile, browser application,
and security structure is owned by the [Viewer design](viewer-design.md).
Shared state, validation, completion-history, and post-commit orchestration
remain in their respective sections of this document.

## Privacy, Safety, And Failure Boundaries

`task_values.py` is the shared value-validation owner. Caller input and the
existing bounded stored-legacy mode remain distinct paths using the same
exception type and unchanged validation order. Task operation records,
lifecycle, stored-row relationships, and database work remain outside it;
`tasks.py` imports the shared exception rather than defining a second type.

Every stored business-record free-form input uses the common deny-by-default
privacy guard. Fields with defined contracts also have code-point/UTF-8 bounds; the existing `lane`
and `blocked_reason` fields are privacy-validated but have no numeric character
cap. `lane` is trimmed; `blocked_reason` is retained as supplied after
string/privacy and state validation. The guard rejects likely credentials and raw dumps,
including authorization/Bearer headers, private-key blocks, password/token/API
key assignments, Python traceback headers, raw stdout/stderr headings, and
repeated raw Git diffs.

The broad sensitive-key assignment branch excludes only the three exact
numeric metadata forms defined in the specification (`max_tokens`,
`token_count`, `password_length`). A branch-local lexical exclusion keeps the
original input visible to every other detector; it neither short-circuits the
guard nor transforms stored bytes. The test-only Evidence reader independently
implements the same policy without importing the production guard. Existing
field limits, JSON scalar handling, legacy reads, and error mapping are unchanged.

The authorization-assignment branch similarly excludes only the complete
plain-text redacted Bearer example defined by the specification. Its lexical
header/value boundaries are checked within that branch; all other detectors
still see the original input. The independent Evidence oracle implements the
same policy separately. No sentinel replacement, automatic redactor, new mode,
or stored-content rewrite is introduced.

The Task `title`/`description` manual-diagnostic branch is field-gated beside
the existing raw-output matcher. It recognizes exactly one case-sensitive
literal `: stderr: ` or `: stdout: ` delimiter, nonblank context and body, and
requires `value.splitlines() == [value]`; comparing the value itself, rather
than only the returned element count, rejects trailing line breaks. A candidate
with one literal delimiter but an empty side or a line boundary remains a
privacy rejection. Bare, nonliteral, and multiple-delimiter candidates receive
no new branch and retain the existing field-specific raw-output decision;
therefore strict `description` still rejects them while `title` retains its
pre-existing benign-wording allowance.

The common guard applies every existing detector to the unchanged full value.
For a valid form it admits only the raw-output match whose offset is the outer
literal heading, then applies the guard to the extracted body with the manual
branch disabled and raw-output handling forced strict. This makes an inline
stack frame visible at the body boundary and prevents nested headings from
using either the manual branch or the title wording allowance. Other fields
retain their existing raw-output behavior. Stored Task validation, authority
snapshot capture/read, and Review Packet preparation already route
`task_title`/`task_description` through the `title`/`description` names and need
no separate matcher or shape change. Completion Evidence retains the existing
Task fields. The test-only Evidence reader implements the same decisions
independently and does not import the production matcher.

The ordinary matcher receives caller text unchanged. It rejects both
`dispatch_authorization=<value>` and the JSON key
`"dispatch_authorization":<value>`, including numeric values; no generic
allow-list or mode exists. Neutral `operation_sequence=<positive canonical
integer>` passes without preprocessing and represents correlation or
idempotency evidence only. External authority remains an independent current
user/Contract decision.

The bounded legacy counter stored-text helper creates a privacy-only guard view:
it substitutes bounded lowercase positive-canonical-integer equality and
numeric JSON counter forms with a fixed non-secret sentinel, runs the complete
ordinary detector set, and returns the original text. Call sites are limited
to stored Contract constraints and stored checkpoint summary projection.
Completion history deliberately uses only the ordinary matcher. The helper
does not rewrite a row, broaden a schema or writer, or authorize a Task,
dispatch, Git, network, or other external mutation. Compound credential/token
content remains visible after substitution and fails closed.

Business records and public projections exclude secrets, cookies, provider
bodies, authorization material, automatically captured or free-standing raw
stdout/stderr, stack traces, environment dumps, full prompts/conversations,
private reasoning, raw reviews, large diffs, unsafe paths, and OS/SQLite/Git
exception detail. The only stream-text exception is the validated manual Task
quotation above, retained within existing Task title/description fields rather
than a new stream field. Review, Contract, handoff, checkpoint, completion, and
history projections use explicit allow-lists and revalidate stored text before
output.

Separately enabled local debug and performance diagnostics follow the
[development logging requirements](specification.md#local-development-debug-and-performance-logs).
Their recording boundary is separate from `task_values.py` and the Task,
Receipt, Evidence and public-output serializers. A diagnostic implementation
must remove or mask secrets before queueing, formatting to an output sink or
persisting records, including exception and context fields. Only sanitized
records may reach a sink or a logging-failure fallback. The existing stored-input
guard continues to reject prohibited Task content; it is not a log sanitizer.

Logging configuration and sinks own verbosity, capacity and retention;
instrumentation owns meaningful operation boundaries, correlation and
measurements with explicit units/scope. Preserve primary operation outcomes
on recording failure and measure instrumentation overhead.

The [common logger design](logger-design.md) owns its enabled-only internal API.
Each entry's existing state/binding admission permits publication without another DB inspection. A
Collector record-sink adapter reuses SQLite observation and connection tracking;
only sanitized fields enter the common operation buffer. Common publication
replaces the dedicated SQLite sink for that invocation and waits for all
registered connections to close. The daily sink performs bounded inventory and
zero-wait thread/OS locking, including oldest-first deletion of strictly known,
physical single-link daily logs outside the retained date generations. Its
[daily-file contract](logger-design.md#daily-files) bounds inventory and capacity,
preserves newer generations against late events, and excludes unrelated and
archived files. It adds no background work, retry or whole-log content scan.
Doctor, explicit read-only and read-only review/MCP inspection suppress both
scopes, including nested scopes. Write Setup, usage, review handoff and MCP
requests enter finite scopes; workers create independent scopes from the
configured project/package, never inheriting a mutable request collector.
Other individual diagnostic components keep their own scope.

The common Session checks ownership before general API observation, mutable
handle updates, scope reuse and output admission. A foreign-thread or suppressed
borrow marks its collector untracked so owner-thread finalization cannot publish
the unsaved batch. Live handles additionally require their current, unsealed
scope and reject use after their own exit. Session publication uses a separate
lifetime guard: context restoration and SQLite sealing do not prohibit its
legitimate final summary/checkpoint, but completed Session output cannot restart.
Rejected scope entry owns context-local suppression and cleanup separately from
the original scope's stack. Context-token validation precedes that cleanup so a
copied context cannot consume it. Publication rechecks eligibility after aggregate
finalization and before each daily batch or summary dispatch, including checkpoints.
Final publication temporarily detaches the restored ambient logger so the
sink's instrumented file reads cannot borrow a caller or copied parent scope.
No lock, wait, database query or change to the measured operation is added.

Long review waits use [bounded checkpoints](logger-design.md#wait-checkpoints)
inside that same common scope. The runtime's `worker_diagnostics` projects closed
typed transitions, causes and already-known identities; `debug_log.Session`
owns separate finite important/detail buffers and safe intermediate publication.
SQL and method aggregates keep their operation identity and are sealed only at
exit. Checkpoints require all connections closed, admission, thread ownership
and no suppression; they add no connection, query, timer or retry. An outer join
reuses the exact admitted owned worker/probe to record both actual termination
and a separate failed/successful evidence save. Diagnostic observations are
never operational proof. Service transport cleanup and worker return stay distinct.
The same reservation covers admitted pre-worker request diagnostics and the last
observed readiness conditions. `debug_log_wait_sql` retains bounded protected
connection context from the existing Collector sink for failures; it performs
no query or native call and shares the wait byte budget. Collector's close
callback releases context after trailing transaction observations, without I/O.
Closed timer-config
read reasons remain distinct without changing public failure classification.

`debug_log_metrics.py` owns bounded operation-local method aggregates and item
counts; `debug_log.py` exposes `aggregate(function, unit="items")`, its closed
decision-state `mark(state)` and `span(...).count(n)`
through the existing admitted scope. Callers supply already-known counts without
result traversal or extra SQL. Aggregates keep code-owned method identity, call
counts, total/maximum inclusive time, item counts and explicit coverage; they
emit once per retained method at operation exit, not once per iteration.
The [performance design](logger-design.md#performance) owns the limits and
unknown/saturated meanings. Whole-operation OFF/ON comparison includes admission,
instrumentation, final aggregation and sink I/O. The
[processing inventory](logger-design.md#processing-inventory) owns the coarse
sites, count meanings and small loops included in their parent measurements.
No decorator, process-wide tracing or extra validation query is introduced.

For [SQLite diagnostics](specification.md#sqlite-transaction-diagnostics),
`sqlite_diagnostics.py` admits the physical project/package and the fixed
marker before runtime state resolution, without opening a database. Nested
operation scopes reuse the current collector. CLI scopes enclose resolution,
command handling and synchronous maintenance; usage lifecycle scopes enclose
target resolution and collection. Both entries permit publication only after
their existing state/binding admission succeeds, without another database read.
Rejected resolution discards buffered observations. Explicit read-only calls and `doctor` do
not enter a diagnostic scope. A direct worker's original deadline bounds its
scope; legacy observation flushes before the next blocking wait. The join observer
scopes only its exact worker/binding-confirmation operation, not the join wait.
The collector accepts sanitized closed fields, never SQL or exception
objects, and defers file I/O until connection cleanup; ordinary scopes publish at
exit, while admitted long waits may use the bounded intermediate checkpoints.

Shared connection factories enable diagnostic observation only when a
collector is active. Core connections also support the independent
[structural read lifetime](#structural-read-lifetime), without enabling
diagnostic observation or output. Other disabled product connections with a
physical path use the shared [connection-lifetime wrapper](#journal-and-connection-rules)
on every supported platform. Calls without that path retain the native factory;
explicit caller-supplied factories remain authoritative and uninstrumented.
Connection and default Cursor execution, commit, rollback, close and context
exit delegate to the original driver exactly once. In particular, context
exit is observed around `sqlite3.Connection.__exit__`, not reimplemented with
Python commit/rollback calls. Before/after `in_transaction` observations govern
transaction lifetime; savepoint rollback is not a whole-transaction end.
Active-to-active restart inference additionally requires a native commit,
rollback or context exit with autocommit=False before and after the call.
SQL execution and autocommit=True no-op methods cannot establish a restart.
The bounded classifier skips comments between control tokens as well as before
them; an incomplete prefix remains unclassified.
`executescript` is aggregate-only because its internal boundaries cannot be
observed by these methods. Any script invalidates lifetime measurement because
an internal commit/restart may have occurred. SAVEPOINT/RELEASE/ROLLBACK TO use
closed labels without names. Backup API calls have one aggregate observation;
private destinations use the low-level observer without changing configuration.
For common logging, `sqlite_sql_trace.py` supplies the shared default cursor
observer for explicit cursors and connection shortcuts. A shortcut constructs
one default native cursor subclass and invokes its native Cursor API once;
it does not also call Connection.execute and double-count the operation.
Fetch/iteration delegate once without inspecting SQL, parameters or row values.
Native connection context exit remains unchanged. Dedicated SQLite-only logging
keeps native shortcut cursors and its existing transaction-only behavior.
Caller-supplied cursor factories are passed through unchanged and counted as
unmeasured. Caller-supplied connection factories remain authoritative and
suppress publication because their close cannot be tracked.
SQL classification remains transient and only a
closed phase label reaches the collector. Public error mapping, driver waits
and retry policy remain with their existing owners. Admission and buffered
instrumentation costs are separate from SQLite attempt/lifetime measurements.
The counters exclude final serialization and sink I/O, which take place after
tracked connections close and cannot lengthen their measured transaction span.
Scope exit seals the collector: late close cannot revive an ended operation.
Cross-thread use without an independent collector makes publication unavailable.
That guard and current read-only suppression also apply to borrowed existing
connections/cursors before native SQL, fetch, creation or close dispatch. The
common publisher rechecks its owning thread and suppression at finalization.
Unobservable native outcomes start unknown; captured failure/cancellation is
retained before fallible aggregation. Iterator EOF is inferred only under
known built-in conversion without enabled converters; otherwise its exception
is an explicitly unknown outcome, including in errors-only output.
The [inventory](logger-design.md#connection-inventory) maps every application
opener and entry, including no-write exceptions and static regression coverage.
SQL observations reuse those scopes. Bounded execution metadata and call-site
aggregates live in the common Session's collector; they contain no cursor,
connection, frame, SQL, parameter or result objects. Cursor reuse closes the
previous observation, while scripts preserve its existing result association.
The Session supplies the method span and method-aggregate measurement ID at SQL
execution start. Later fetches retain that captured association. SQL aggregates
remain grouped by SQL call site and mark differing method measurements as mixed,
so correlation does not multiply SQL groups or invent exclusive SQL time.
Native reexecution failure makes subsequent consumption unbound. Connection
close ends outstanding observations; scope exit discards or publishes them
under the same admission and closed-connection rules. The
[SQL design](logger-design.md#sql-measurements) owns the budgets and precise
unknown/partial timing and row semantics. It adds no database inspection.
Other diagnostic components retain their defined scope and public envelopes are unchanged.

Git subprocesses use fixed argument vectors, no shell, bounded timeout, safe
environment and disabled optional locks/lazy fetching. Ordinary operations are
read-only; the [integrated fixed-target adapter](review-completion-design.md#integrated-review-finalization)
is the sole local commit/ref-publication exception. Taskgov never creates a
branch, PR, Issue, tag or Release. Optional review waiting uses only the separately
authorized public host operations in its owner. Release operations are repository
release work performed only under their separate approvals, not new Taskgov
commands.

Read-only commands do not create SQLite sidecars, locks, directories, state,
Viewer output, Git changes, or target files, except for the separately opted-in
local diagnostic files described above. Explicit `--read-only` and `doctor`
retain their complete no-write guarantee. Atomic file publication and
last-good preservation protect generated artifacts. Apply the
[trusted-local filesystem threat model](specification.md#trusted-local-filesystem-threat-model)
at each operation's check and write boundaries. The design also accounts for
ordinary misunderstanding and over-implementation. Signing and hostile-kernel
protection remain outside its scope.

## Published Release Artifact And Compatibility Design

The v0.10.0 publication is an external projection of one reviewed repository
commit, not a product runtime subsystem. The lightweight tag `v0.10.0` points
directly to the accepted commit `a9b80ce177a6dead10d51a070b76ff01f7af0294`.
Remote `main` pointed to that commit at publication. GitHub Release `362617903`
has prerelease visibility. Runtime code does not derive current behavior from
a branch, tag, Release, local candidate directory, or historical Task evidence.

The release archive has exactly one `task-governance-tool/` root and is built
from the accepted commit with the package subtree as the sole pathspec. The
package `release-manifest.json` is the inventory and digest boundary for
packaged core files. Root and packaged `LICENSE` bytes are the same official
unmodified Apache-2.0 text, and the package license is manifest-covered.
Generated state, SQLite files and sidecars, backups, locks, Viewer output,
target configuration, source-repository tests and fixtures, root references,
caches, logs, secrets, and scratch output remain outside the artifact.

The published archive and checksum identities are fixed:

```text
archive              task-governance-tool-0.10.0.zip
archive sha256       99fc2345fd036091349c47f7379eee25b8b3b4c8873c0f74aaceac323bb82a03
checksum             task-governance-tool-0.10.0.zip.sha256
checksum sha256      9cdc99bd26cc4887bd88ef2ec638659224f0a0d8f567edb12a3800d59a8b6764
release notes        docs/releases/v0.10.0.md
notes sha256         aaa118a3fbbb261ec6a24f7a80f50f161e606a86857f99e17f957f34ba044a03
candidate CI         run 30561916953, attempt 1
remote-main CI       run 30565181070, attempt 1
```

Release staging, GitHub workflow selection, push readback, and Release upload
are orchestration outside the CLI architecture. They add no taskgov command,
schema table, runtime module, background process, network client, credential
store, or target-project mutation path. A later release may reuse the durable
principles—exact reviewed tree, manifest-complete package, deterministic local
checks, explicit authority for each external mutation, and readback after an
ambiguous write—but must define and approve its own exact identity and
evidence. Completed v0.10.0 approval objects and gate checkpoint schemas never
authorize a future operation.

The release boundary is immutable by policy. A defect creates a reviewed
forward-fix candidate and new version. Routine repair does not force-update
`main`, rewrite history, move or replace a published tag, replace an existing
asset, or delete a Release to hide disagreement.

The accepted upgrade rehearsal treated package files, database, and managed
artifacts as one compatibility point. It created legacy schema-v2 state with
the exact legacy package, preserved that state while installing v0.10.0,
allowed current `setup` to back up and migrate through schema v16, and proved
restart, identity/record preservation, quick check, foreign keys, and Viewer
publication in isolation. The paired rollback restored the matching legacy
package, database, and managed artifacts before running legacy code. Old code
against v16, reverse migration, mixed generations, arbitrary `--db` state,
and a source checkout used as state rollback remain unsupported.

The detailed M19 history switch, candidate staging, evidence schemas, remote
state machine, and just-in-time activation rules were one-time execution
design. The exact publication-commit form is indexed by
[the historical documentation index](history/README.md); no active product or
release guarantee depends on that historical copy.

<a id="current-m25-select-split-merge-register-design"></a>

## Task Decomposition And Registration Design

<a id="session-local-select-split-merge-classifier"></a>
<a id="registration-adapter-and-partial-add-recovery"></a>
<a id="review-tier-resolver"></a>
<a id="mid-task-adapter-and-state-effects"></a>
<a id="atomic-instruction-layer-synchronization-boundary"></a>
<a id="neutral-forward-test-boundary"></a>

Current detail is owned by the [Task operation design](task-operation-design.md#task-decomposition-and-registration-design).

<a id="trusted-local-runner-architecture"></a>

## Trusted-Local Runner Architecture

<a id="closed-runner-slice-module-registry"></a>
<a id="target-plan-implementation"></a>
<a id="typed-process-value-boundary"></a>
<a id="cleanup-acceptance-and-privacy"></a>

Current detail is owned by the [Runner execution design](runner-execution-design.md#trusted-local-runner-architecture).

## Runner Parent Service And Audit Graph

Current detail is owned by the [Runner execution design](runner-execution-design.md#runner-parent-service-and-audit-graph).

## Validation And Test Design

The suite is standard-library-first, offline, and isolated. It must not mutate
a real consuming project or Git state. The installed standard-entry fixture in
[`test_delegated_verification_integration.py`](../tests/test_delegated_verification_integration.py)
can observe the real Windows child creator and the registration, Git publication
and completion writers without replacing their results. It distinguishes calls
from normal returns and excludes completion readiness checks from writes.
Native Runner records, registered Receipts, completion history and actual Git
parent/tree/ref observations independently corroborate the counters. A fresh
process replay and the replay within the original service must add no effects.
The bounded Desktop peer remains controlled test input; these observations do
not certify a live Desktop connection or a different OS process boundary.
Review-finalization restore fixtures
use `tests/setup_restore_environment_support.py` to probe hard-link permission
with disposable closed files on their private filesystem before DB removal.
Only permission denial from that probe is labeled an unmet environment
prerequisite; it fails the test without skipping or substituting for real
Setup/Receipt verification. Product errors are not reclassified. See the
[restore test procedure](../README.md#setup-restore-test-environment).
Tests cover:

- all 23 parser leaves, removed commands/options, help, text/JSON/error/compact
  envelopes, and byte limits;
- missing/old/too-new/invalid state with no creation or sidecars;
- every v1-v28 migration, rollback, idempotency, required-object marker,
  realistic preservation fixture, quick check, and foreign keys;
- task validation, ordering, pause/block/current/next, done/reopen,
  completion evidence, every review tier/target/receipt/finding, Contract,
  checkpoint, handoff, and Effort route;
- the shared stored-Task fault matrix once in a focused validator
  module, plus representative public/lifecycle/doctor/Viewer route canaries,
  selected-batch query bounds, no-write failure, and last-good publication in
  a separate consumer-boundary module;
- the Contract-pointer matrix in one focused relation module and its
  selected-batch single-query, pre-v8 no-query, recovery set-fatal, valid-state,
  lifecycle, doctor/setup, and last-good Viewer canaries in one separate
  consumer-boundary module rather than duplicating every command fixture;
- Git option safety, canonical commit resolution, snapshot/index/tree binding,
  no mutation, and no lazy network;
- concurrent readers/writers, short writer ownership, stable busy/WAL errors,
  and injected rollback points;
- UUID identity, legacy identity, fixed/legacy resolver inventories,
  same-binding publication, recovery, relocation token/replay/expiry, staged
  no-clobber publication, cleanup resume, and preservation of unrelated files;
- backup publication/reconciliation/retention/recovery and every crash
  boundary;
- Viewer v4 sources 5-28, completion-history bounds, version-1 Receipt-link,
  v19-v28 Bundle-discriminator validation, and v20-v28 source-appropriate
  Runner-graph validation, 500-ID history batching,
  the accepted 500-Task performance fixture, 64-MiB artifact cap,
  generation/last-good behavior, strict config, timer/visibility, one-shot
  History state, CSP, text-only DOM, and absence of storage/network APIs;
- package self-containment, manifest integrity, project-scoped/self-host
  layouts, ignore rules, Windows Python 3.12/3.14, and junction rejection;
- Reduced-loop fresh-session behavioral fixtures plus the current manual/fallback
  six-call batch default flow and mechanically enabled seven-call flow. Receipt
  registration includes Packet preparation; Receiptless Runner-pass obtains
  it from target setting, with five/six calls and no additional Receipt; and
- release archive reproducibility, license/manifest/archive inclusion,
  legacy upgrade/paired rollback, exact workflow identity, and sanitized
  release evidence.

Ordinary Task registration, batch, selection, lifecycle, Packet, verification,
Runner service and maintenance tests, as well as context, edit and show tests,
opt into `tests/current_database_fixture_support.py` when current schema is
only a prerequisite. It generates a project-free image through real migrations
once per test process, keeps only immutable bytes, and initializes each private
copy's identity and defaults through production initialization. Setup and
migration fixtures and explicit corruption/rollback cases retain real creation.
The fixture tests compare schema, indexes, migration records and seeded rows,
exercise concurrent copy isolation, and measure preparation separately from
the feature operation, including cold image creation.
Opt-in is at the feature call site or an explicitly marked ordinary test method,
never a global replacement of `initialize_taskgov_internal`. Shared setUp and
mixed Runner/target helpers default to real creation; the selected test's opt-in
is passed explicitly through shared factories. Unmarked or new cases stay on
real creation, including inherited helpers whose caller has no ordinary marker.
Predecessor runtime pins always select real initialization; the template itself rejects a pin
before writing. Explicit initialization, Setup, legacy schema/history, identity,
corruption and rollback fixtures retain their real paths. The review fixture's
schema-28 Task creation and staged successor migrations remain deliberate,
including when its final declared schema is current. The reviewed call and
import/inheritance dispositions are retained as a point-in-time audit in
`tests/fixtures/database-fixture-inventory.json`; its read-only AST scan is
`tests/database_fixture_inventory_support.py`. Every direct and reachable indirect
function maps to its preparation policy and exact source-owned regression guards;
local import aliases retain their Python scope when following those routes.
This inventory does not select, omit or change tests. Current copies still undergo production initialization,
and all existing feature assertions and injected failures remain active.

Usage reconciliation's nested runtime fixtures expose an explicit
`prepare_fixture(real_initialization=True)` entry. Their ordinary test methods
pass the existing marker's choice through each nesting layer; unnamed helper
instances never infer it from a test invoked later. Inherited marked methods
retain that choice, while unmarked methods and predecessor runtime pins retain
real Core initialization. Numerical Usage initialization and the classification,
FIFO, publication and independent-oracle assertions remain real. Protected
restore, schema-pin, corruption and rollback cases retain their original
preparation; response-page benchmark callers opt in explicitly, while physical
Hook installs and checker-only attachments retain their existing paths. These
explicit preparation callers register nested cleanup before preparing a child
so failed preparation cannot strand that child's temporary state.

Runner service fault tests explicitly select
`RunnerServiceFixture.prepared_for_service_fault()` only when Git admission is
the prerequisite to a later injected service, runtime, cleanup or persistence
failure. Each call reads that case's current Task authority and real staged Git
observation, then reads and hashes the one fixture blob to build the typed
material input. It omits only preflight's repeated target recaptures; it shares
no mutable repository, index, database, material or cross-case cache. The normal
`prepared()` entry still performs the complete real preflight, including for
unknown callers and predecessor-schema fixtures. Initialization policy is
unchanged.

The post-T1 matrix retains all four boundaries crossed with RuntimeError,
KeyboardInterrupt and SystemExit, and proves each injected boundary is reached.
Sanitized errors, pending intent, absent observation/cleanup-event and the real
service writers remain checked. The restart fault matrix and the bounded
pre-adapter/runtime failure cases use the same explicit preparation. Dedicated
fixture regressions compare it with real preflight on different actual staged
contents, persist each case's bound intent, reject wrong blob/unsupported fixture
shape, and prove independent Git/index/DB state and cleanup after an exception.

Other Runner fixture consumers retain real preparation: admission/refresh and
physical-basis cases test freshness; lock, rollback and terminal-pass cases
retain representative real-preparation-to-service integration; public process
acceptance retains real Git, plan, runtime and lifecycle work; gate, Packet,
selection, Evidence, ownership, recovery and predecessor-schema consumers retain
their real bound graph inputs. `test_m242_runner_git` independently retains
target drift, object-loss, target-mismatch and materialization checks. The fixture
shortcut is not a product admission path and does not replace these checks.

The self-contained physical CLI cases for review results (object and array),
verification results, Finding resolution, Task batch and Task notes bypass only
their unused shared in-process database preparation. Their own physical install
and real Setup remain active. Review results, verification results, Finding
resolution and Task batch retain their subprocess and file-invariance assertions.
The Task notes case retains its in-process Setup/CLI calls and canonical-state,
body-preservation and rejection assertions. Other cases retain the default
real/explicit-current preparation above. The exact method-level branch
keeps existing test identities and discovery order, including inherited cases.
Read-only help loops reuse one physical install within that test only and compare
the complete file tree before and after each command. Mutable failure cases do
not share that install.

Physical-package tests explicitly select the named immutable current-package
basis through the `make_current_*` or `_copy_current_skill` fixture entry points.
`tests/package_fixture_support.py` creates that basis once per process with the
real filtered copy and manifest generator, then retains only immutable bytes
and file modes. Each use materializes independent regular physical files.
A bounded pool on Windows overlaps first reads of these fresh files without recalculating
digests or caching a validation result;
installed CLI and product manifest validation still inspect those actual files.
The generic `tests/m14_test_support.py` copy/install helpers retain live-source
preparation by default. `freeze_package(source)` captures a new basis for changed
or different material; a frozen basis deliberately keeps its captured contents
instead of treating a mutable directory's path, size or timestamps as identity.
Copy edits, additions, removals and historical runtime pins retain real manifest
regeneration against the modified copy. No process-independent cache, packaged
fixture binary, link-based copy or shared writable package is introduced.
The point-in-time package-call dispositions are recorded in
`tests/fixtures/package-fixture-inventory.json`.

Review-answer and continuation tests share
`tests/review_answer_fixture_support.py`: callers select the schema and optional
Contract explicitly. Its context manager owns isolated state, real predecessor
migrations and runtime cleanup; its read-only attachment helper reuses an
existing test database without creating or migrating it. Scenario helpers are
ordinary fixture methods, separate from `TestCase` lifecycle and assertions
about product behavior. Failure injection remains in the tests that own each
failure case.

The narrow `tests/review_handoff_fixture_support.py` composes that fixture for
handoff publication and continuation. Its context owns resolver patches as
well as the underlying state; shared operations accept an explicit context
registrar when the calling test owns their lifetime.

Repository release consistency uses the same offline read-only checker from
focused unit fixtures and CI. Workflow text combinations exercise its existing
pure workflow checks directly; representative file-backed cases keep each
diagnostic family and the successful route connected to the complete checker.
Missing files and invalid encoding remain real-file tests. Release fixtures
copy the source manifest verbatim, including corruption or absence, rather
than using the manifest-regenerating current-package basis. They share only
the bounded Windows fresh-file read preparation above; every fixture is an
independent physical copy and every complete checker invocation still reads
and hashes it. Current-repository and disposable Git-index tests retain real
tracked-inventory inspection without injected inventory. Negative fixtures independently cover a missing
manifest or declared file, extra packaged core, digest mismatch, license or
manifest-license mismatch, invalid Skill/agent/manifest metadata, parser-to-
document drift, missing or incorrect command-inventory references, and tracked
generated artifacts. Only the specification and standalone CLI guide carry
complete command lists; both must match the parser exactly, without duplicates.
README, design, and release/install command sections must link to both inventories
and their existing anchors. Link checks reuse the document checker's visible
Markdown scanner and local-target resolver; hidden examples cannot satisfy a
required route. The authority index keeps its closed detail routes and semantic
registry; its trigger table selects the product or structure root without
repeating the detail inventory. These checks do not replace
installed-CLI, no-write, physical-isolation, migration, upgrade/rollback, or
release-acceptance behavior tests.

Document-contract tests separate local byte/Markdown properties from the
repository graph. Every required owner's encoding mutations still exercise
real regular files through the strict reader; owner titles, live-state tokens,
inert route markup, and history-warning grammar use small inputs to the same
checker functions. Complete-checker fixtures retain dispatch to every owner,
all three encoding failures, representative marker/visibility failures, and
the file/link/anchor, current/conditional/history, registry and index relations.
Read failure and path admission remain file-backed tests; parsing does not
introduce shared mutable results, a validation cache, or a filesystem-safety
shortcut. The real repository's deterministic read-only and CLI checks remain.

The deterministic repository runner assigns every discovered test module to
exactly one base lane:

- `fast` covers parser, validation, state transitions, pure helpers, and small
  temporary repositories;
- `integration` covers setup, recovery, relocation publication, backup,
  Viewer, concurrency, consumer layouts, and normal migration; and
- `release` covers legacy migration/recovery, upgrade and paired rollback,
  deterministic performance-fixture behavior/capacity, manual timing
  qualification, package/license, active documents, workflow policy, and
  integrated release acceptance.

Every run first validates the complete manifest. A base lane is an ordered
filter of standard discovery, while `all` runs the original discovered suite
in its original order. New `test*.py` modules therefore fail closed until
classified; new methods in an owned module inherit that module's lane.
The mixed backup/Viewer performance module is the only timing allocation:
its discovered identities must exactly equal the closed functional/capacity
and manual-timing sets, or validation fails before execution. Local lane runs
without a CI event retain the complete base lane. Pull-request and push
selection remove only the two manual-timing identities; full manual dispatch
removes nothing. The separate platform selection is an ordered filter of
complete validated discovery in `tools/test_lanes.py`. `PLATFORM_SMOKE_MODULES`
selects CLI startup/help, pure Task validation, implemented artifact
operations, Runner preparation, and private POSIX process tests. OS-specific
native cases run only on their applicable host. Runner preparation covers
native fixed-image and clean-environment observation plus exact private materialization and cleanup,
without launching a POSIX Runner. The private process tests follow their
[execution owner](runner-execution-design.md#private-posix-process-execution).
The same portable selection includes state-separation record/marker
publication, canonical resolver admission and explicit setup cutover/retry
regressions. They exercise real temporary physical roots without changing a
live installation; no mocked Windows result qualifies Linux/macOS behavior.
Portable original-file and source-to-Packet review-handoff cases share this
selection; the separate Windows
PowerShell transport module remains in the exhaustive fast lane only.
The separate `test_os_runner_gate` module exercises public Runner dispatch
through completion and independent Evidence reading on Linux/macOS. Platform
selection includes it on both hosts; its native guard skips it on other hosts in the
exhaustive base suite, where it belongs to `integration`.
The same platform selection includes existing exact service/gate cases for
uncertain process proofs, cleanup-only restart, and pending/cleanup-only/stale
completion refusal. These selected Linux/macOS tests are applicable and any
SKIP makes that platform run unsuccessful. Base-lane and `all` execution retain
legitimate OS-inapplicable skips, including POSIX-only tests on Windows.
`PLATFORM_ORDINARY_TEST_IDS` adds selected physical-install, Task completion,
Evidence, Viewer, Backup, and recovery cases on Linux and macOS. Both hosts
also exercise parent substitution during Task folder creation and work-root
lookup relative to the pinned project with native descriptors. The host
selection also runs resolver admission's retained-reader subprocess locking
regression and its full-validation fallback when physical-hash reuse is unsafe.
These exercise the native host's SQLite behavior without substituting Windows.
The host
selection is repository CI policy, not a product command or LLM choice. Missing
selected identities fail before execution. This is not a fourth base lane and
does not disable or duplicate tests in the exhaustive suite.

The retired LPAC module, mandatory native fixture, and dedicated route tests are
absent from standard discovery. No such residue remains
in the standard test partition, which continues to contain only the three base
lanes `fast`, `integration`, and `release`. No replacement meta-test framework,
implementation-shape-only assertion, disabled test, or new SKIP may stand in
for a test that detects a current requirement or regression.

CI obtains one compact include matrix from this same policy. Pull requests run
all three base lanes on Python 3.12 and `fast` on 3.14; the release selection
retains deterministic performance-fixture behavior/capacity but defers the two
wall-clock qualifiers. Pushes to `main` run all three base lanes independently
on both versions with the same exact deferral. Default manual `workflow_dispatch` runs
three Windows shards on each version without that deferral. The `always()`
aggregate first checks the policy, shard, coverage and platform job results.
Using job-scoped read access to Actions, it then checks each of the eleven
required jobs by name, commit, run, attempt and successful completion. Missing,
duplicate, skipped, or unfinished jobs fail qualification. A partial rerun
cannot supply jobs from an earlier attempt. The workflow trigger remains limited to pull requests, pushes to
`main`, and manual dispatch; a candidate gate cannot be replaced by a skipped
dependency job.

The PR `fast` lane retains `test_review_handoff_preparation` and
`test_review_workspace` so their tests run on Python 3.14. In the Windows
comparison, these modules accounted for 35 minutes of Python 3.12 test time
and 33 minutes on 3.14. The Python 3.12 `integration` lane had the largest
sum of test durations. Moving the modules to that lane would increase its
load. Moving them to `release` would leave that load unchanged. These estimates
use per-test timings from the [manual comparison run](https://github.com/VAiring/task-governance-tool/actions/runs/44354562237).
Actual PR elapsed time also includes runner queues and job setup.

In both the default manual run and the opt-in shard comparison, each Python version discovers its own full
suite. The Windows shard runner assigns whole modules, including designated
Setup recovery and shared-runtime groups, to three runners. It assigns the
heaviest estimated group to the least loaded runner first, using previous
Windows timings where available and case counts for unmeasured modules.
Each runner executes one ordered filter of discovery in a single process with
full Git history. Its result artifact records the actual test IDs, outcomes
and per-test durations with the SHA, workflow run, attempt, version and shard.
A separate check using the same interpreter rediscovers the suite and compares
all three ordered results, including both manual timing qualifiers. Each
recorded skip must match an applicable, reviewed Windows exception for that
test and reason. The timing qualifiers require a pass. Manual
`serial_diagnostic=true` runs `all` in one process per interpreter to reproduce
order interactions between modules assigned to different runners.

The additional platform job uses Ubuntu 24.04 x86-64 and macOS 15
Apple Silicon with Python 3.12 and the same repository runner's
`--platform-smoke` entry. Both hosts include the ordinary-flow selection
alongside the common, artifact-operation, Runner-preparation, and private
Runner-process selection. Both hosts also select the public Runner gate module.
The async-backup runtime and real-process lifecycle modules run on both hosts.
Manual `platform_only=true` selects policy and the regular platform checks
alone. It takes precedence over `r3_only`, then serial diagnosis and shard
comparison in that order. Only the default manual run reaches the release
gate. Published support remains with the release/install contract.

Manual `r3_only=true` selects policy and a separate two-host job for the
isolated Runner. The repository runner's `--r3-platform` mode requires
Linux or macOS with Python 3.12. It uses the same complete discovery and
lane validation, then selects the pinned native Runner, POSIX process
and CI policy tests from `R3_PLATFORM_TEST_IDS` in discovery order.
Check the started and successful IDs against that nonempty selection.
Missing, repeated, skipped, interrupted or expected-failure cases prevent
a pass. Emit `r3_platform_passed` only for a complete match. Compare
both jobs and their outputs for the same verification commit, run and
attempt. After an interruption, a fresh attempt must cover both hosts.

Tier-2 changes use two independent exact-target reviews. Tests hard-fail count,
byte, subprocess, attempt, and render limits; performance budgets never justify
loosening a deterministic bound or authorize an architecture change.

The release-lane backup/Viewer performance module separates two deterministic
functional/capacity methods from two wall-clock qualification methods through
the closed test-ID allocation above. Each fixed fixture uses fresh database
copies for one warm-up round and six measured rounds. The three-mode qualifier
uses all six permutations once, while the two-mode qualifier repeats both
orders equally. One local helper classifies the same-round paired enabled-minus-
disabled overhead using the six-sample median, and the median observation at
each command position against the mode-specific budgets: 10 seconds for backup-
only and Viewer-only total overhead, 15 seconds for combined Viewer-plus-backup
total overhead, and below 5 seconds for every command-position median. The
helper emits only bounded numeric diagnostics. The warm-up is excluded from
qualification; no functional, count, byte, attempt, render, or call failure is
excluded or statistically masked. Only the manual release-candidate jobs use
the timing methods as blocking evidence.

## Current Runner Plan Authoring And Control Design

The current Runner Plan authoring/control structure is owned by the
[Runner Plan authoring design](runner-plan-authoring-design.md).
The authoring detail links directly to the Runner execution and Task operation
owners. Shared post-commit coordination remains in this document.

## Deferred Boundaries

Deferred work includes profile authoring, a public command or Skill trigger for
standalone verification-command execution, external Issue delivery, dependency
graphs, task import, pagination/search,
stale detection, parent/child/checklist execution units, manual backup/restore/
export, generic browser-state persistence, live server, browser launch,
network synchronization, and update checking.

Any extension to Select-Split-Merge-Register must preserve local-first
operation, current privacy and target-project safety, explicit authority for
mutation, narrow
repository boundaries, and concise Skill guidance. It requires synchronized
specification, design, plan, tests, and review rather than reuse of a historical
design capture.
