# task-governance-tool Current Product Specification

Status: The immutable published product remains v0.10.0/schema v16/Viewer v4
sources v5-v16/20 leaves; its identity is fixed in `docs/release-install.md`.
The current unpublished candidate is v0.13.0 with SQLite schema v40, Viewer
snapshot v4 accepting source schemas v5-v40, and 24 public command leaves.
Its supported behavior includes tool-owned Verification Receipt subjects,
versioned Review provenance, immutable Evidence References and completion
Bundles, deterministic Evidence JSON, and the explicitly opted-in trusted-local
verification Runner with a closed manual fallback. Schema v20 remains a
supported migration source and
audit-only Runner lineage; only fresh gate-eligible evidence under the unchanged
schema-v21 protocol retained by schema v40 may
satisfy the Runner branch. Select-Split-Merge-Register is active only as
Skill instruction-layer guidance. Completed execution narrative belongs only in
indexed history, and
the Task database owns live state and evidence.

This document specifies supported product behavior. The concise
[authority index](authority.md) routes implementation structure to
`docs/design.md`, durable agent behavior to root `AGENTS.md`, current decisions,
open issues, gateways, and non-delegated static contracts to root `plan.md`.
The project-local Task database, inspected
through the public CLI, owns live Task state and evidence. Indexed files under
[`docs/history/`](history/README.md) are non-authoritative lineage only.
Required current behavior never depends on historical text.

## Documentation Authority And History

`docs/authority.md` is the repository-visible registry and selective-read
router. Root `AGENTS.md` plus that index are the mandatory start set; the live
Task Contract selects the applicable current owners and sections. Conditional
execution plans are indexed there and do not replace current operational
contracts before their reviewed activation. Completed sequence detail is
indexed non-authoritative history. History is
indexed by `docs/history/README.md`.
Each captured body is immutable after its capture commit; later history work
may append a new file and index entry but never revise an archived body.

Every archive begins with a conspicuous non-authority banner, names its source
path and exact source commit, links to the active replacement, and warns that
internal words such as current/approved/implemented describe only the captured
revision. History may support lineage, migration review, rationale, and
evidence discovery, but never fills an active-contract gap, satisfies a current
gate, or revives a removed command, path, install layout, or workflow.

An authority-layout transition prepares and indexes history before reducing an
active file, then lands history, active replacements, links, and routing in one
exact reviewed commit. No intermediate commit may expose a missing target, two
plausible active authorities, or a current document that depends on history.

## Product Boundary

`task-governance-tool` is a local-first Codex Skill and deterministic Python
CLI for bounded task registration, rediscovery, selection, state transition,
local handoff, review evidence, completion evidence, and concise history. It
reduces repeated loading of large task-status documents; it does not replace a
project's `AGENTS.md`, requirements, design, tests, or decision log.

Task Skill owns:

- the Task purpose, scope, acceptance, constraints, current state, next work,
  blockers, and optional continuation checkpoint;
- the select, execute, verify, review, update, and complete loop;
- stopping at satisfied acceptance or at an existing blocker, unavailable
  dependency, required decision, or unsafe affected lane; and
- immediate durable local handoff of discoveries outside current acceptance.

It does not own Issue priority, triage, duplicate resolution, Issue lifecycle,
external ticket synchronization, resulting-Task creation, project-specific
test strategy, threat-model management, reviewer authentication, signatures,
or a general workflow/audit engine.

The tool is offline by default. It never creates or changes target-project
source, branches, tags, PRs or Issues. The sole local Git write exception is
the explicitly invoked [integrated finalization](review-completion-specification.md#integrated-review-finalization)
of an already authorized fixed snapshot on its existing branch. Ordinary
commands retain read-only Git subprocesses for the exact
[validation and review operations](review-completion-specification.md#git-snapshot-and-target-binding)
and the [work folder checks](setup-state-specification.md#task-work-folders).
Explicit setup may create the canonical ignored project-local state, the
generated Viewer and [Task work folders](setup-state-specification.md#task-work-folders).
After authorized [registration](task-operation-specification.md#registration-work-folders)
commits, Taskgov may create only the newly registered Tasks' missing directories
under the prepared work root.
Successful business mutations may perform the opted-in bounded post-commit maintenance
defined below, including one due asynchronous backup opportunity for the existing
project MCP service. One explicit
`task edit --runner-plan-action` invocation may
also create or replace only the canonical ignored package-local Runner Plan
under the current authoring contract.
Explicit [Setup optional-feature choices](setup-state-specification.md#optional-feature-selection)
may also save/apply only the closed project-local choices and feature configs,
including global Runner trust with no Task entry authoring or launch. Ordinary
Task operations do not authorize those writes or host trust changes.
The explicit [review handoff helper](review-completion-specification.md#caller-owned-review-handoff)
may additionally create the caller's named unused ignored Packet directory
and complete Packet, and named unused result JSON; it checks Git ignore
read-only and submits originals through the existing stdin
writer. Its ordinary transport operations never change source, Git state,
existing permissions or generated-state paths. Optional host review waiting
uses only its separately authorized same-parent notification operations.
Its separately invoked [reviewer workspace](review-completion-specification.md#optional-reviewer-verification-workspace)
may restore fixed Git source into an exclusive OS temporary directory and
clean that owned copy; it never executes target code or grants execution trust.

### Trusted-Local Filesystem Threat Model

Taskgov must handle ordinary local races, mistakes, crashes and accidental
path changes. Each operation retains its specific requirements for authorized
locations, physical identity, link rejection, revalidation and write limits.

Defense against deliberate time-of-check to time-of-use (TOCTOU) attacks is
outside the product requirements. This includes a local process deliberately
timing a change to redirect a checked path before use. This exclusion grants
no additional permission to write or to ignore a detected change.

When assessing a race, identify the operation, the competing action and the
required result. A failure possible during ordinary concurrent use or a
violation of an explicit safeguard remains in scope even if the same timing
could be induced deliberately.

## Package, Runtime, And Generated State

The installable folder and `SKILL.md` name are `task-governance-tool`.
Ordinary stateful use supports exactly one physical project-scoped package:

```text
<target-project>/.agents/skills/task-governance-tool/
```

User-wide, symlink, junction, reparse-point, and competing project-scoped
installations are unsupported. This repository alone has a development
self-host exception at `<repo>/task-governance-tool`: it requires explicit
`--repo`, a physical package and repository, the four fixed source-shape marker
files, a valid
manifest/package boundary, and no competing ordinary install. It reuses the
governed project's canonical state and is not install guidance for consumers.

Python 3.12 or newer is required. Ordinary functionality supports Windows,
Linux, and macOS, with representative verification on Windows x86-64,
Ubuntu 24.04 x86-64, and macOS 15 Apple Silicon. Windows retains the Python
3.12/3.14 full-suite policy; additional-OS checks use Python 3.12.
Normal functionality includes setup, the Task lifecycle through manual
verification and completion, Evidence JSON, Viewer, backup, and their applicable
recovery paths. Real-OS checks exercise the physical package; Windows-only
mocks do not establish another OS's support.

OS-dependent operations use the shared/OS responsibility boundary in
[the implementation design](design.md#os-operation-boundary). Existing Task
decisions, SQLite transactions, Evidence construction, fixed state ownership,
and no-write inspection remain with their current owners. There is no public
OS-selection command or per-Task LLM platform choice. No-replace publication
must not silently fall back to an operation that can overwrite a destination.

Public Runner execution supports Windows, Linux, and macOS under the explicit opt-in
and OS-specific guarantees in the [current Runner contract](runner-execution-specification.md).
The initial expansion does not require all Linux distributions, Intel Macs, every
filesystem, cross-OS transfer of existing state, or identical Windows-native
guarantees on every OS. The published artifact and candidate support claims
remain governed by [the release/install record](release-install.md).

The static package includes its manifest, Skill metadata and instructions,
runtime modules, one-level references, and bundled Viewer template. Generated
state and target-local presentation configuration are not release-package
content. The fixed generated targets are:

```text
<governed-project>/.taskgov/current/taskgov.sqlite
<governed-project>/.taskgov/current/taskgov-usage.sqlite
<governed-project>/.taskgov/current/backups/
<governed-project>/.taskgov/current/backups/runtime/
<governed-project>/.taskgov/current/evidence/index.json
<governed-project>/.taskgov/current/evidence/bundles/<completion-evidence-bundle-id>.json
<governed-project>/.taskgov/current/evidence/taskgov-evidence.lock
<governed-project>/.taskgov/current/viewer/task-viewer.html
<governed-project>/.taskgov/current/verification-runner/
<governed-project>/.taskgov/diagnostics/sqlite/
<governed-project>/.taskgov/diagnostics/logger/
<governed-project>/.taskgov/package-deployment/
```

The governed project's `.taskgov/` is the generated-state and Git-ignore boundary.
Managed package updates keep their operational state in
[`package-deployment/`](release-install.md#managed-package-publication).
The separate numerical store is described in the
[usage persistence contract](database-specification.md#numerical-usage-store).
It is not a Task authority or completion gate. Optional
[trusted local hooks](setup-state-specification.md#optional-lifecycle-usage-collection)
connect collection/attribution without a normal-loop command.
The recommended target-local rule is exactly:

```gitignore
/.taskgov/
```

An effective enclosing rule is also valid. Broad `*.sqlite`, `*.sqlite3`, or
`*.db` guidance is prohibited. Public alternate database, backup, Viewer,
state, export, and output paths do not exist in taskgov; the separate caller-owned
review transport helper accepts only its explicitly bounded JSON paths. Path injection is an
internal test/service seam only.

The separate `task-work/` directory holds project-owned working materials.
Its [shared checks](setup-state-specification.md#task-work-folders) protect
the fixed location independently of the state preflight. The contents stay
outside generated state, database backups and release artifacts.

The physical package and its supported local `config/` files listed in the
[installation contract](release-install.md#supported-installation) stay in
place. Package-local `state/` is retained only as migration source/retirement
material, never a second active state or automatic fallback. Keep its existing
ignore rule during migration and upgrades. Explicit offline
[state separation](setup-state-specification.md#project-state-separation)
preserves identity, binding and durable records without a schema change or a
new normal Task-loop command. Writable workspace state is not tamper-proof.

## Public CLI And Output Contract

### Command Inventory

This section owns the complete public inventory. The
[standalone CLI guide](../task-governance-tool/references/cli_contracts.md#invocation-and-public-inventory)
keeps the same complete list so the installed package needs no repository docs.
README, design, and release/install documentation refer to these sections rather
than maintaining additional lists. Repository validation compares both lists
with the parser and checks those references.

The public CLI has exactly 24 command leaves:

1. `taskgov setup`
2. `taskgov doctor`
3. `taskgov task add`
4. `taskgov task list`
5. `taskgov task next`
6. `taskgov task current`
7. `taskgov task effort`
8. `taskgov task show`
9. `taskgov task edit`
10. `taskgov task complete`
11. `taskgov task checkpoint`
12. `taskgov handoff record`
13. `taskgov handoff list`
14. `taskgov handoff show`
15. `taskgov handoff withdraw`
16. `taskgov review prepare`
17. `taskgov review target set`
18. `taskgov review receipt add`
19. `taskgov review finding add`
20. `taskgov review finding resolve`
21. `taskgov verification receipt add`
22. `taskgov task context`
23. `taskgov review result add`
24. `taskgov backup protect`

`backup protect` is explicit maintenance with a no-write preview, governed by
[DB protection](setup-state-specification.md#explicit-database-protection).
It is not an ordinary Task-loop step or permission to restore live state.

`task complete --check` is a mode of the same leaf.
`task add --from-stdin` is an input mode governed by
[structured Task registration](task-operation-specification.md#structured-task-registration).
`review finding resolve --from-stdin` is the existing leaf's
[structured resolution input](review-completion-specification.md#structured-finding-resolutions).
`verification receipt add --from-stdin` is likewise an input mode, defined by
the [structured result contract](review-completion-specification.md#structured-verification-result).
Both Receipt input forms automatically prepare the Packet after a qualifying
registration, with explicit partial-success reporting and same-Receipt readonly
retry on `review prepare --verification-receipt-id`, as defined by
[Receipt output and preparation](review-completion-specification.md#public-and-read-projection).
This changes success output, not the leaf inventory or completion gate.
Applicable commands retain
`--repo`, `--json`, and `--read-only`; root `--version` is project-free.
The optional first-position `--records-only` restriction is defined by
[ordinary-Task preapproval](task-operation-specification.md#optional-ordinary-task-preapproval);
it adds no command leaf or approval to the default invocation.
Omitted `--repo` means the current directory, including a physical non-Git
directory. Invocation from either supported package root requires explicit
`--repo`.

`setup` alone also accepts `--backup-interval-minutes` from 1 through 1,440,
`--backup-generations` from 1 through 20, and
`--confirm-relocation <token>`. The normal Skill flow supplies neither backup
option and supplies a relocation token only after the explicit approval flow.

Public `self`, `db`, `web`, `--db`, custom output, compatibility aliases, and
replacement storage, Viewer, export, repair, general maintenance, disable, or admin
commands are removed. Unknown/removed root commands fail before package,
project, Git, or SQLite resolution with exit 2 and `invalid_command`. A lexical
`--db` takes precedence and fails with `invalid_option` and exact message
`option is not available`; its following value is never echoed. Without
lexical JSON, stdout is empty and stderr is exactly
`taskgov: command is not available\n` or
`taskgov: option is not available\n`. With lexical `--json`, stderr is empty
and stdout is the normal compact envelope with `command="parse"`, null project
identity, empty data/warnings, and one sanitized error.

### JSON, Text, Limits, And Exit Status

Every JSON result is one compact object with exactly:

```text
ok, command, project_id, data, warnings, errors
```

CLI `--json` emits one UTF-8 object followed by LF, without indentation or
separator spaces and without ASCII-escaping non-ASCII characters. Values,
types, array order, and key ordering are unchanged: keys sort recursively
except `review.prepare`, which preserves packet insertion order. Existing
byte-based selection, omission, and rejection decisions retain the prior
pretty-printed, ASCII-escaped, CRLF sizing basis; shorter output does not admit
additional rows or diagnostics. This is CLI presentation only, not a change to
stored Evidence canonical bytes/digests, Viewer output, or ordinary text.

`project_id` is the safely resolved stored identity or null. Public output
never contains `db_path`, `backup_path`, `viewer_path`, another raw storage
path, a rejected token/value, raw remote URL, or credential. UTC timestamps
use canonical ISO-8601 strings. Human text remains concise and cannot replace
the JSON contract.

Exit status is 0 for success, 1 for parser/validation usage errors, and 2 for
database, migration, project-state, or tool-service errors unless a command
section fixes a narrower result. Inspection leaves are inherently read-only;
`--read-only` rejects every write before database, artifact, Git, or target
change. Separately opted-in [development diagnostics](#common-debug-logger)
may append diagnostic files for an inspection without that flag; `doctor` and
every explicit `--read-only` invocation suppress this logger entirely.

Every JSON parser rejection requested lexically before `--`, including a
supported abbreviation of `--json`, uses the bounded formatter with an
8,192-byte cap. The formatter preserves the envelope, command, data, first
safe error code, and exit status. If needed it nulls legacy diagnostic
identity fields atomically and replaces an unsafe/unbounded message with
`diagnostic details omitted to satisfy the bounded output limit`; it never
partially truncates an identity.

Supported nested-command or option parse failures use exit 1,
`invalid_argument`, and `arguments are invalid`. Incompatible supported
options use `invalid_option_combination` with a bounded fixed message.
For `task edit`, syntax messages instead distinguish unrecognized arguments,
missing values for a known option, missing `task_id`, and ambiguous options;
unclassified failures use fixed Task-edit help guidance. Only a complete match
to a registered option's missing-value diagnostic may name that option. No
rejected token/value or parser exception detail is emitted. The envelope,
`invalid_argument` code and exit 1 are unchanged; other commands retain their
existing diagnostics. Missing Contract fields and prohibited companion edits
retain their domain codes, as defined by the
[Task Contract owner](task-operation-specification.md#task-contract).
Specifically, `setup --read-only --confirm-relocation <token>` fails before
project/state resolution with exact message
`--confirm-relocation cannot be used with --read-only`.

Current success-data projections are:

| Command | Data keys |
|---|---|
| single `task.add` | `task`, `event`, `task_folders`, `context_preparation`, plus `contract_write` only when Contract input was supplied |
| `task.add --from-stdin` | `tasks`, one `task_folders` report and one `context_preparation` for the batch, with input-indexed Task/event results and optional `contract_write` |
| `task.list` | `tasks`, `count`, `limit` |
| default `task.next` | `tasks`, `count`, `limit`, `selection_rules` |
| default `task.current` | `tasks`, `count`, `limit`, `statuses` |
| `task.effort` enabled | `task_id`, `enabled`, `profile`, `measurements`, `thresholds`, `exceeded`, `basis`, `observation`, `coverage`, `attribution`, `unknown_reasons`, `warning_key`, `suggested_action` |
| `task.show` | exactly `task`, `task_folder_path`, `events`, `suggested_next_action`, `review_evidence`, `handoff_summary`, `contract`, `latest_checkpoint`, `effort_advisory_enabled`, `completion_history`, `verification_evidence` on normal success. Explicit audit also includes `usage`. The existing empty failure projection is unchanged |
| `task.context` | `selection`, `current`, `next`, `selected`; fixed composition of compact recall/selection and complete show data |
| `task.edit` | `task`, `changed_fields`, `event`, plus `task_folder_path` for an explicit `--status in_progress`, `contract_write` only for Contract input, `runner_plan_update` only when a Runner Plan action was supplied, and `usage` on successful done acknowledgement |
| `task.complete` | `task`, `changed_fields`, `event`, `usage` on write success; failure/check projections are unchanged |
| `handoff.record` | `handoff`, `local_record` |
| `handoff.list` | `handoffs`, `count`, `total_matching`, `limit`, `states` |
| `handoff.show` | `handoff` |
| `handoff.withdraw` | `handoff`, `changed_fields` |
| `review.target.set` | `task`, `changed_fields`, `event`, `verification_route`, `blocking_code`, `review_preparation` |
| `review.receipt.add` | `receipt`, `event` |
| `review.result.add` | success: compact `receipts` with nested `findings`, observed `review_gate`, `omitted_details`; failure: empty `receipts`; details in [structured review results](review-completion-specification.md#structured-review-results) |
| `review.finding.add` | `finding`, `event` |
| single `review.finding.resolve` | `finding`, `event` |
| `review.finding.resolve --from-stdin` | `findings`; input-order Finding/event results |
| `verification.receipt.add` | `receipt`, `review_preparation` |

For `task.edit`, `task.complete`, and `review.target.set`, the successful
`task` object omits `description`, `verification`, `kind`, `lane`, `lane_order`,
`priority`, `tags`, and `created_at` unless that field appears in `changed_fields`.
Every changed value, including an empty string or null after clearing, is returned
exactly as saved. Other existing Task fields remain unchanged, including identity,
title, status, ownership and target/generation; event, routes, gates, warnings and
partial-success results are preserved. Target-set preparation has the separately
defined result above. This is a JSON compatibility change: consumers
must retain unchanged fields from their working context, not replace that
context with the write acknowledgement or add a routine read. Registration retains
all observations through full bodies or the exact same-response references in
the [registration owner](task-operation-specification.md#structured-task-registration).
The [work folder report and paths](task-operation-specification.md#registration-work-folders)
are additive CLI fields. They contain only project-relative destinations
and leave stored Task fields and evidence unchanged.
Context retains its full same-response content through the exact candidate
references in the [Task read owner](task-operation-specification.md#task-selection-and-read-commands);
Packet projections retain their full content. Audit recovery and
target-set partial success follow the [Review/completion owner](review-completion-specification.md#git-snapshot-and-target-binding). Complete
stored-row validation still precedes this presentation-only omission.

`task.show` uses a fixed normal working projection; `--audit` selects the
previous bounded historical detail, including numerical `usage`. Other top-level keys are shared, while
the nested evidence/history forms belong to the
[Task read](task-operation-specification.md#task-selection-and-read-commands)
and [Review/completion](review-completion-specification.md#public-and-read-projection)
owners. `task.context.selected` always uses normal working detail. These are
fixed projections; ordinary detail performs no numerical usage acquisition or
numerical database open. Stored Evidence, Task/evidence validation and current
gates are unchanged; audit and internal numerical access retain their checks.

`task.show` failure keeps both `completion_history=null` and
`verification_evidence=null` in its bounded empty data.
`task.context` failure returns `selection="none"` and null `current`, `next`,
and `selected`, with no partial data or warning. Its success/absence selection
rules belong to the [Task read owner](task-operation-specification.md#task-selection-and-read-commands).
`review.target.set` adds its routing and preparation keys only on success. Its failure data
remains exactly `task=null`, `changed_fields=[]`, and `event=null`.
Revision-zero Contract output is exactly revision 0; empty scope, acceptance,
constraints, `authority_ref`, and `change_reason`; and null `created_at`.
`local_record` contains exactly `durable`, `created`, `replayed`, and
`handoff_id`.

### Task Selection And Read Commands

Current detail is owned by the [Task operation specification](task-operation-specification.md#task-selection-and-read-commands).

### Doctor Contract

[Setup and state operation specification](setup-state-specification.md#doctor-contract) owns this complete
section. Shared contracts retain their existing owners.

### Effective Git-Ignore Preflight

[Setup and state operation specification](setup-state-specification.md#effective-git-ignore-preflight) owns this complete
section. Shared contracts retain their existing owners.

## Task State, Scope, Review, And Completion

<a id="task-record-and-state-transitions"></a>
<a id="task-contract"></a>
<a id="handoff-outbox"></a>
<a id="effort-advisory"></a>

Current detail is owned by the [Task operation specification](task-operation-specification.md#task-state-scope-review-and-completion).

<a id="approved-post-mvp-extension-tg-m16-reduced-loop-discipline-trial"></a>

## Reduced Loop Discipline

Current detail is owned by the [Task operation specification](task-operation-specification.md#reduced-loop-discipline).

## Review And Completion

[Review, Verification, and completion detail](review-completion-specification.md)
has one owner; Evidence provenance and Task Checkpoint detail retain their
delegations below.

### Review Target, Receipt, And Finding Ledger

Current detail is owned by the [Review and completion specification](review-completion-specification.md#review-target-receipt-and-finding-ledger).

### Versioned Review Provenance And Bundle Boundary

Current detail is owned by the [Evidence specification](evidence-specification.md#versioned-review-provenance-and-bundle-boundary).

### Git Snapshot And Target Binding

Current detail is owned by the [Review and completion specification](review-completion-specification.md#git-snapshot-and-target-binding).

### Review Packet

Current detail is owned by the [Review and completion specification](review-completion-specification.md#review-packet).

### Completion Evidence And Commands

Current detail is owned by the [Review and completion specification](review-completion-specification.md#completion-evidence-and-commands).

### Typed Checkpoint

Current detail is owned by the [Task operation specification](task-operation-specification.md#typed-checkpoint).

## Completion Cycle History

Current detail is owned by the [Review and completion specification](review-completion-specification.md#completion-cycle-history).

<a id="current-m25-select-split-merge-register-contract"></a>

## Task Decomposition And Registration

<a id="candidate-first-split-and-one-global-merge"></a>
<a id="explicit-registration-and-contract-population"></a>
<a id="review-tier-and-design-first-rules"></a>
<a id="explicit-mid-task-scope-addition"></a>
<a id="active-instruction-layer-boundary"></a>

Current detail is owned by the [Task operation specification](task-operation-specification.md#task-decomposition-and-registration).

<a id="current-schema-v21-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v22-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v24-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v25-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v27-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v28-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v29-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v30-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v31-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v32-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v36-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v37-verification-ledger-and-bundle-contract"></a>

<a id="current-schema-v38-verification-ledger-and-bundle-contract"></a>

## Current Schema-v40 Verification, Ledger, And Bundle Contract

This section defines current post-publication product behavior. It does not
rewrite the immutable v0.10.0 publication record or claim a later published
artifact identity. Schema v20 retains schema-v18 capture, the 21st public
command leaf, schema-v19 completion Bundles and Evidence JSON compatibility, and
publicly activates the existing migration-20 storage foundation plus the
Bundle-v2 null-Runner writer and format-v2 Evidence index.
Schema v33 retains the schema-v21 Runner basis protocol, schema-v22 Analyzer
reservation cleanup and schema-v23 explicit verification declarations. It adds
session ownership, exact execution/cycle links and reviewer bindings. Its
[collected-answer contract](review-completion-specification.md#collected-review-answers)
adds typed source/registration/capture relations and v2 provenance. Newly sealed
completion Evidence uses [source-40 Bundle 4/index 3 and graph 2](evidence-specification.md#collected-answer-evidence).
Setup preserves the sealed bytes and source versions of existing source-19 through
source-39 Bundles under the [migration preservation rules](database-specification.md#review-migration-preservation).
Empty verification alone no longer authorizes a new completion;
the [Task declaration](task-operation-specification.md#verification-declaration)
must be specified or explicitly waived with a reason.
Receipt readiness, completion linkage, Viewer compatibility, and synchronized
Skill guidance form one supported candidate boundary.
Schema 31 provides the explicit-Setup
[criterion-link producer repair](database-specification.md#collected-answer-criterion-link-repair)
without changing those Evidence formats or completion gates.
Schema 32 adds the [combined session lookup index](database-specification.md#schema-v32-combined-session-slot-lookup),
preserving acquisition guards, legacy overlaps and all sealed source identities.
Schema 33 adds [own-review lookup indexes](database-specification.md#schema-v33-own-review-lookup)
and bounded query selection while retaining complete own-history validation.
Schema 34 adds the [Viewer tracking foundation](database-specification.md#schema-v34-viewer-tracking-foundation).
Schema 35 adds [Runner closure lookup indexes](database-specification.md#schema-v35-runner-closure-lookup)
so selected validation avoids unrelated terminal history while retaining foreign
identity rejection and the separate complete pending-inventory proof.
Schema 36 adds the [Viewer Finding lookup index](database-specification.md#schema-v36-viewer-finding-lookup)
so selected validation inspects actual domain values without a whole-DB audit.
Schema 37 adds [Evidence Reference source lookup](database-specification.md#evidence-reference-source-lookup)
so reverse ownership validation avoids enumerating unrelated Task identities.
Schema 38 binds the [integrated commit subject reference](database-specification.md#integrated-subject-reference) to the captured Git manifest so a core database restore can identify a missing reservation.
Current Viewer maintenance uses
[incremental capture/publication](viewer-specification.md#conditional-incremental-projection);
the full-capture reader remains for explicit inspection and older sources.

### Authority Snapshot, Whole-Field Criteria, And References

Current detail is owned by the [Evidence specification](evidence-specification.md#authority-snapshot-whole-field-criteria-and-references).

### Receipt Meaning And Record

Current detail is owned by the [Review and completion specification](review-completion-specification.md#receipt-meaning-and-record).

### Verification Receipt Eligibility And Manual Completion

Current detail is owned by the [Review and completion specification](review-completion-specification.md#verification-receipt-eligibility-and-manual-completion).

### Public And Read Projection

Current detail is owned by the [Review and completion specification](review-completion-specification.md#public-and-read-projection).

### Migration And Activation Boundary

Current detail is owned by the [Database persistence and migration specification](database-specification.md#migration-and-activation-boundary).

<a id="schema-v19-bundle-foundation-schema-v20v21-native-writer-and-evidence-json"></a>

### Schema-v19 Bundle Foundation, Schema-v20/v21/v22 Native Writer, And Evidence JSON

Current detail is owned by the [Evidence specification](evidence-specification.md#schema-v19-bundle-foundation-schema-v20v21-native-writer-and-evidence-json).

### Assurance, Evidence References, And Finding Snapshots

Current detail is owned by the [Evidence specification](evidence-specification.md#assurance-evidence-references-and-finding-snapshots).

### Canonical Evidence Bundle And Index Formats

Current detail is owned by the [Evidence specification](evidence-specification.md#canonical-evidence-bundle-and-index-formats).

## Recovery Candidate Validity Contract

[Setup and state operation specification](setup-state-specification.md#recovery-candidate-validity-contract) owns this complete
section. Shared contracts retain their existing owners.

## Stored Task Read And Privacy Contract

Current detail is owned by the [Task operation specification](task-operation-specification.md#stored-task-read-and-privacy-contract).

## Stored Contract Pointer Integrity Contract

Current detail is owned by the [Task operation specification](task-operation-specification.md#stored-contract-pointer-integrity-contract).

## SQLite, Migration, And Concurrency

### Initialization And Supported Schemas

Current detail is owned by the [Database persistence and migration specification](database-specification.md#initialization-and-supported-schemas).

### Schema-v20 Foundation And Admission

Current detail is owned by the [Database persistence and migration specification](database-specification.md#schema-v20-foundation-and-admission).

<a id="current-schema-v21-persistence-contract"></a>
<a id="current-schema-v22-persistence-contract"></a>

<a id="current-schema-v24-persistence-contract"></a>

<a id="current-schema-v25-persistence-contract"></a>

<a id="current-schema-v27-persistence-contract"></a>

<a id="current-schema-v28-persistence-contract"></a>

<a id="current-schema-v29-persistence-contract"></a>

<a id="current-schema-v30-persistence-contract"></a>

<a id="current-schema-v31-persistence-contract"></a>

<a id="current-schema-v32-persistence-contract"></a>

<a id="current-schema-v36-persistence-contract"></a>

<a id="current-schema-v37-persistence-contract"></a>

<a id="current-schema-v38-persistence-contract"></a>

### Current Schema-v40 Persistence Contract

Current detail is owned by the [Database persistence and migration specification](database-specification.md#current-schema-v22-persistence-contract).

<a id="schema-v21-persistence-contract"></a>

### Schema-v21 Persistence Compatibility And Shared Runner Protocol

The following retains the exact schema-v21 migration/storage contract and the
structural Runner protocol inherited by current schema v40. Source-21 Bundle
and migration statements describe that supported predecessor, not the current
setup target or a relabelling of retained evidence. The
[current delta](database-specification.md#current-schema-v22-persistence-contract) owns
current source identity, narrowed reservations, and consumer upper bounds.

Migration 21 is exactly `verification_runner_gate_basis`. It adds no table,
column, or index. It reuses `tasks.review_target_runner_basis_version`, the four
schema-v20 Runner tables and their `gate_eligibility_version` columns, the
existing completion-cycle and Bundle verification-basis columns, and the
existing Runner Evidence Reference and criterion-link relation. The Task marker
uses `0` for an ordinary/manual or shadow target and `2` for a target selected
for the schema-v21 Runner branch. A schema-v21 Runner resolution, attempt, and
observation graph uses one matching gate-eligibility version throughout: `0`
remains audit-only and `1` is the sole potentially qualifying version. The
physical discriminator widening, existing-table rebuilds, owned triggers, and
complete owned-object inventory are specified by the design; the migration
introduces no second storage model or parallel gate table.

A complete-v20 source is exactly the currently admitted schema-v20 state: its
owned schema and history are complete, every Task Runner marker is `0`, every
Runner row is gate-eligibility version `0`, every cycle and Bundle Runner
pointer is null, and any Runner rows form only an exact admitted audit-only
audit graph. Native v20 Bundles use only `caller_attestation` or `not_required`.
Any v21 marker, gate-eligibility version `1`, `runner_observation` completion
basis, partial owned object, malformed or foreign graph, duplicate, or unknown
later marker makes a declared v20 database a hybrid and blocks before any
database, backup, recovery, Viewer, or sidecar write.

The current schema-v20 extra-object policy remains the admission boundary.
Therefore an unowned index or trigger attached to
`completion_evidence_bundles` makes the v20 source incomplete and is rejected
before migration 21; version 21 does not provide a second deletion path for
that Bundle residue. An unowned index or trigger attached to one of the three
schema-v20 Runner tables is admitted as an unrelated extra object, retires with
that rebuilt table on successful migration, and returns on rollback without
arbitrary DDL replay. Unowned objects attached to the unreconstructed sandbox-
event table and unrelated standalone objects are preserved. Exact v21 reentry
rejects an unowned attachment to any of its four rebuilt tables.

The v20-to-v21 migration preserves every business row and stable ID and keeps
every existing Runner and Bundle relation unchanged. It does not set a Task
marker to `2`, change any gate-eligibility version from `0`, attach an existing
observation to a cycle or Bundle, synthesize a Reference or link, or rewrite an
existing Bundle payload, byte count, or digest. Schema-v20 Runner rows are
permanently audit-only; neither migration, reentry, recovery, nor a later target
may promote, copy, or reinterpret them as qualifying evidence. A fresh v21
database uses the same owned schema with empty Runner state. Same-version
reentry performs exact history, owned-schema, tagged-graph, integrity, and
foreign-key validation only, with no reconciliation or backfill.

Migration is one `BEGIN IMMEDIATE` transaction. Any rebuild, copy, history,
owned-object, graph, integrity, foreign-key, contention, or validation failure
rolls back to the complete logical v20 schema and rows with no migration-21
marker or partial v21 state; SQLite file-byte identity is not promised. After a
successful migration there is no in-place downgrade. Product rollback restores
one matched v20 package, database backup, and managed artifacts before v20 code
runs. Managed backup and recovery preserve and validate the complete source
schema and tagged graph, never include the private Runner attempt tree, never
upgrade an audit-only row, and apply migration only through explicit setup.
Schema v21 reuses the complete schema-v20 stored-Task, Contract-pointer,
privacy, and relationship rules, including the exact 1,000-code-point Task
`verification` capacity. Recovery applies the same candidate-local rule to
source schemas 18 through 21: only that field's privacy or capacity failure
rejects the candidate locally. Wrong storage class, another Task field, a
relationship fault, or a Runner/Bundle graph fault remains whole-set fatal.

Every native schema-v21 completion writes
`task_completion_cycles.verification_basis_version=1` and
`task_completion_cycles.evidence_basis_version=1`, plus one Bundle with
`source_schema_version=21` and `bundle_version=2`. The cycle and Bundle carry
the same basis kind and nullable Receipt/Runner-observation IDs, and the Bundle
JSON mirrors them with `verification_basis.basis_version=1`. Schema v21 admits
exactly these completion-basis branches:

| Branch | Current target and qualifying basis | Completion cycle and Bundle v2 |
|---|---|---|
| manual verification | Marker `0`, or marker `2` only after its exact-current gate-eligibility-version-`1` Runner result is a closed no-launch `m21_fallback`; the existing exact-current manual Receipt is `pass/full` | `kind=caller_attestation`, the qualifying Receipt ID, and null Runner-observation ID |
| verification not required | Trimmed-empty verification on a marker-`0` target | `kind=not_required`, and null Receipt and Runner-observation IDs |
| Runner verification | Marker `2` and one exact-current gate-eligibility-version-`1` observation for the complete selected plan, launched with `route=runner`, `outcome=pass`, null reason, every step completed in order, and all cleanup/privacy proofs satisfied | `kind=runner_observation`, null Receipt ID, and the qualifying Runner-observation ID |

For schema 23 and later, the not-required branch additionally requires the
explicit nonempty Task waiver reason. Empty/whitespace verification without
that reason is `unspecified`, not a fourth qualifying arm: target setting
returns `blocked` / `verification_requirement_unspecified`, and check and write
completion reject it. Previously done cycles retain their source-version
meaning; reopening an old blank Task does not infer a waiver. Runner selection,
pass/full manual evidence and review requirements otherwise remain unchanged.

The closed no-launch case is only the existing audit-graph terminal shape:
`route=m21_fallback`, `launch_state=no_launch`, `outcome=blocked_prelaunch`,
reason `runtime_unavailable` or `process_setup_failed`, `complete_plan=0`, and
proved process, handle, output-discard, lifecycle, and private-tree cleanup.
Either marker-`2` terminal branch requires exactly one resolution, attempt,
cleanup event, observation, Runner Evidence Reference, and
`runner_observation` verification-criterion link at the exact current target,
with their complete ownership, Contract, criterion, target, plan, material,
implementation, policy, digest, and parent bindings equal.
Their accounting must satisfy the captured
[Runner policy and measurement rules](runner-execution-specification.md#runner-policy-and-accounting).
This uses the existing policy field and nullable measurement columns; no
schema, tagged-union member, JSON member, or digest domain changes. The
version-`0` audit branch retains its original Windows policy and meaning.
Marker `2` is only a closed branch discriminator; it never proves success by
itself. A pending or inconsistent graph blocks. Once the selected exact-current
Runner branch launched, every timeout, cancellation, nonzero, incomplete-plan,
cleanup/privacy failure, or other non-pass blocks that target and cannot be
overridden by a manual Receipt. Only an admitted closed no-launch result whose
route is `m21_fallback` may take the manual branch. Every other structurally
valid terminal, whether launched or no-launch, blocks and cannot be overridden
by a Receipt. Unsupported, untrusted, external, manual, or visual work never
receives marker `2` and stays on the existing manual Receipt route.

The schema-v21 storage validator recognizes the complete tagged union. Marker
`2` and a gate-eligibility-version-`1` graph may be created only while capturing
a fresh exact target through the current Runner service; no migration or
ordinary manual writer synthesizes a Runner completion basis. The manual
Receipt remains the sole gate for marker `0`. A structurally valid marker-`2`
target is never silently downgraded, consumed by a marker-`0` writer, or
rewritten. The current service never retrofits an existing marker-`0` target or
schema-v20 observation.

Contract revision, verification criterion, review-target tuple or generation,
artifact manifest, plan/selected-entry basis, target material, implementation
identity, current-OS policy, or qualifying observation drift makes the Runner
basis non-current.
The existing invalidation and reopen paths clear the current target's Runner
marker with the target and require a fresh target generation; they do not
delete or mutate an immutable Runner graph, completion cycle, Bundle, Reference,
or link. Historical and recovered observations remain history and never
reactivate by value equality.

Schema-v21 completion retains Bundle format version 2 and digest domain
`taskgov-completion-evidence-bundle-v2\0`. The two manual branches keep their
current v2 payloads. The Runner branch uses the already reserved four-field
`verification_basis` object with `basis_version=1`,
`kind=runner_observation`, null `verification_receipt_id`, and the exact
`runner_observation_id`; its existing `runner_observation` field contains only
the already defined sanitized Runner observation source projection. Bundle v1
and existing Bundle v2 bytes and digests remain immutable. Evidence Index
format/domain v2 and `bundle_format_version=2` remain unchanged. Viewer snapshot
v4 extends source validation through schema v21, validates the complete tagged
relations, and discards Runner-only data without adding a field, panel, or UI
behavior.

The Runner Bundle allow-list is exactly the existing sanitized observation
source projection used by its Evidence Reference. Raw output, argv, environment,
credentials, exception or stack text, private paths, plan bytes, target bytes,
and arbitrary provider data remain prohibited. No caller-supplied subject,
result import, Analyzer output, older observation, or public override can
satisfy this branch. Schema-v21 support adds no public command leaf, argument,
Evidence JSON member, Viewer UI, or Skill trigger. Gate integration adds only
the two closed [target-set JSON success fields](review-completion-specification.md#git-snapshot-and-target-binding); Bundle/Evidence serialization
and projection add no normal-loop call, and no post-target `task show` is added.

The normal and audit `task show.verification_evidence` projections follow the
[Review/completion read contract](review-completion-specification.md#public-and-read-projection).
Their subject, counts, and Receipt detail remain Receipt-only; no Runner ID or
count is exposed. Display selection does not change the shared gate types. For a
nonempty schema-v21 verification expectation on a live, non-done Task, the
existing gate fields and completion failures use this closed matrix after the
existing missing-target and capture-version checks and before review-receipt
sufficiency:

| Current basis | Existing `gate` values | Receipt-add and completion behavior |
|---|---|---|
| marker `0` | unchanged manual Receipt matrix | unchanged |
| any live marker `2` read by the compatibility selector that does not admit Runner completion | `required=true`, `satisfied=false`, `blocking_code=evidence_basis_stale`, `qualifying_receipt_id=null` | Receipt-add and completion return existing `evidence_basis_stale` / `current evidence basis must be captured again` |
| marker `2` whose structurally valid graph is non-current because any named Contract, target, plan, implementation, policy, or related basis drifted | `required=true`, `satisfied=false`, `blocking_code=evidence_basis_stale`, `qualifying_receipt_id=null` | Receipt-add and completion return the same existing stale code/message before uniqueness or review sufficiency |
| marker `2` with an exact-current pending or cleanup-only graph | `required=true`, `satisfied=false`, `blocking_code=evidence_basis_stale`, `qualifying_receipt_id=null` | Receipt-add and completion return the same existing stale code/message |
| marker `2` with any exact-current structurally valid terminal other than the exact closed no-launch fallback or exact qualifying Runner pass | `required=true`, `satisfied=false`, `blocking_code=verification_receipt_blocking`, `qualifying_receipt_id=null` | Receipt-add returns `evidence_basis_stale`; completion returns existing `verification_receipt_blocking` / `current verification evidence does not satisfy the required result and coverage` |
| marker `2` with the exact-current closed no-launch fallback | the unchanged manual no-Receipt, blocking-Receipt, or qualifying-Receipt values | Receipt-add is allowed and completion uses the unchanged manual errors or qualifying Receipt ID |
| marker `2` with the exact-current qualifying Runner pass | `required=true`, `satisfied=true`, `blocking_code=null`, `qualifying_receipt_id=null` | Receipt-add returns `evidence_basis_stale`; completion proceeds to the existing review gate |

Because Runner branches cannot record a Receipt except after the exact closed
no-launch fallback, a qualifying Runner pass legitimately has zero Receipt
counts while `gate.satisfied=true`. Any exact-current Receipt on another
marker-`2` branch is inconsistent stored state rather than alternate evidence.
A valid done version-one cycle is resolved before the live matrix and replays
its validated stored branch, including when a compatibility reader inspects
later Runner-completion history. Caller attestation keeps the qualifying manual Receipt
projection, not-required keeps the existing empty-expectation projection, and
`runner_observation` revalidates its exact stored graph/Bundle identity and
projects `required=true`, `satisfied=true`, and both nullable gate fields null.
Historical replay never compares the captured implementation identity with the
currently installed package or the captured policy with the current OS, and
authorizes no new compatibility-mode Runner completion. A
cycle/Bundle mismatch fails before gate projection.

This selector does not reorder existing argument, Task lookup/status,
expectation, target-existence, expected-generation, or retained-capture checks.
For Receipt-add it runs after those checks and before Receipt uniqueness; for
completion it runs at the existing verification-gate position before review
sufficiency. Current Runner-basis evaluation checks freshness before outcome. Failure
to establish the current installed implementation identity retains the existing
`package_core_modified` or `package_status_unknown` package-inspection result;
after a successful inspection, identity mismatch maps to
`evidence_basis_stale` before outcome mapping.
A malformed Runner/Task graph fails first through existing
`project_state_unreadable`; an invalid cycle/Bundle history relation remains
`completion_history_inconsistent`; and a malformed Receipt remains
`invalid_verification_evidence`. No new public code or message is introduced.

### Operational Read/Write Boundary

Operational databases support rollback-journal mode only. Before opening, the
tool inspects the header and adjacent `-wal`/`-shm`; persistent WAL state fails
`unsupported_journal_mode` with
`task database uses unsupported WAL journal mode` before connection, sidecar,
checkpoint, deletion, or conversion. Existing rollback `-journal` is left to
SQLite locking/recovery.

Every read uses `mode=ro`, `PRAGMA query_only=ON`, and one explicit transaction
covering schema, project identity/binding, and all rows/counts in a response.
`immutable=1` is prohibited. Reads return one committed-consistent result or a
structured concurrency error.

Ordinary Task and review/verification operations use
[operation-local admission](database-specification.md#operation-local-admission);
schema and binding admission does not imply a whole-project semantic audit.
Each operation still validates its selected rows and necessary relationships.

`task next` has the documented two-read advisory boundary. Enabled
`task effort` reads Task/Contract/handoff/basis once, closes before Git, then
uses a second validated generation read only when a stored basis exists. The
generation comparison bridges phases. Post-Git busy or newly observed WAL
fails; other bounded observation uncertainty may remain an advisory.
`task context` composes its default selection and selected detail using the
retained read. Live marker-2 detail preserves the existing Task-show physical
observation/revalidation boundary rather than claiming cross-phase atomicity.

Git resolution, snapshot capture/comparison, completion validation, and Effort
observation finish before `BEGIN IMMEDIATE`. Under the short writer, services
reread schema, identity/binding, Task, lane, Contract, target generation/base,
review rows, and completion basis and reject stale state atomically. No SQLite
writer is held during Git, backup copy, Viewer rendering, cleanup, or another
subprocess.

Residual `SQLITE_BUSY`/`SQLITE_LOCKED` after the normal driver wait is exit 2
`database_busy` with
`task database is busy; run the command again later` for reads and writes. The
tool adds no retryable flag or longer timeout. Handoff recording permits one
complete retry. A live Runner holding a proven result may repeat its terminal
save after native `SQLITE_BUSY` under the
[Runner terminal transaction rules](runner-execution-specification.md#parent-service-and-audit-graph).
These exceptions keep all other operations on the normal driver wait. A failed write
transaction leaves no row/event/receipt/Git/target change. A Runner target-set command
may nevertheless return an error after its atomic T1 or proved cleanup-only
append has already committed; those completed transactions are not rolled
back. Every Runner transaction that itself fails still leaves no partial graph.

## Stable Project Identity And Relocation

<a id="identity-binding-resolver-and-source-selection"></a>
<a id="relocation-preview-and-token"></a>
<a id="setup-relocation-output-and-durable-publication"></a>

[Setup and state operation specification](setup-state-specification.md#stable-project-identity-and-relocation) owns this complete
section, including the compatibility subsection anchors above. Shared contracts retain their existing owners.

## Setup, Recovery, Evidence, Backup, And Viewer Maintenance

<a id="setup-contract"></a>
<a id="same-process-maintenance"></a>

[Setup and state operation specification](setup-state-specification.md#setup-recovery-evidence-backup-and-viewer-maintenance) owns this complete
section, including the compatibility subsection anchors above. Shared contracts retain their existing owners.

## Static Task Viewer

The current Viewer behavior, snapshot, optional reload, and one-shot UI-state
contracts are owned by the [Viewer specification](viewer-specification.md).
Shared setup, maintenance, stored-read, and completion-history contracts remain
in their respective sections of this document.

## Privacy, Safety, And Stable Errors

Taskgov's business records and public projections retain only their defined
bounded sanitized summaries, legacy command labels, exit/duration/status/time
metadata, hashes, stable IDs, and explicit structured evidence. These channels
never store or emit API keys, credential/session tokens, cookies,
authorization headers, raw provider bodies, private prompts, chat transcripts,
large/raw diffs, automatically captured or free-standing raw stdout/stderr,
full logs, stack traces, environment dumps, review reasoning/bodies,
OS/SQLite exception detail, raw paths in identity metadata, expected/actual
hash pairs, or rejected values. The sole stream-text exception is the bounded,
validated manual Task quotation defined below; it is not automatic capture or
a separate output field. These restrictions govern Task inputs/state, Receipts,
Evidence and public CLI/MCP output; separately enabled local development
diagnostics follow the [logging requirements below](#local-development-debug-and-performance-logs).

The session ownership ledger stores only canonical nonsecret thread UUIDs,
execution and Task IDs, generations, closed transitions, times and the explicit
bounded recovery reason. It never copies the surrounding environment or a
conversation. Caller-relative flags are computed for each read and are not
stored in shared projections. These IDs are coordination metadata, not
credentials or proof of reviewer independence.

The numerical adapter reads only a registered session's explicit physical log
segment, verifies its project/thread header and retains allowlisted usage
metadata. It never scans unrelated chat headers or recursively discovers child
sessions. Private bodies and unknown fields are neither stored nor hashed;
source continuity hashes cover only sanitized numerical/context metadata and
record boundaries. Fixed diagnostics never quote rejected input. The
[numerical store contract](database-specification.md#numerical-usage-store)
defines incomplete/unknown results; they do not block valid core Task work.

The explicit handoff preparation helper transiently captures only its three fixed public
CLI operations' bounded structured JSON responses to extract a complete Packet
before display. It never retains the response envelope or raw streams/logs;
only the complete bounded Packet and validated original review documents may
be saved in the caller's explicit ignored transport area. This is not a general
command-output capture, logging option or expanded Receipt-retention contract.
Separately opted-in [answer collection](review-completion-specification.md#collected-review-answers)
retains only the bound complete sanitized review answer under its explicit
transport/evidence limits, never a provider envelope or full chat transcript.
The optional reviewer workspace separately retains only fixed source/test
blobs and bounded structural cleanup ownership in its disposable OS-temp root.
Confirmed cleanup removes these; no verification command, stream or result log
is captured by that helper or copied into Task state, Packets or exports.

A native Verification Receipt stores only the fixed internal compatibility
label, closed result, duration, coverage, tool-owned identity/time and
structural subject, and exact Contract/expectation/target binding. A v17 row
retains its sanitized caller label as explicit legacy data. Neither form stores a command body or
arguments, exit code, result body, stream, log, environment, exception,
arbitrary coverage prose, or debug-retention variant.

Current schema-v40 free-form limits not narrowed above are: title 200
characters; description 4,000; stored/read/internal verification and its
derivatives 1,000; explicit public Task add/edit verification 1,000;
tags/reviewer/target/external revision/authority ref
500; note 2,000; event/receipt/finding/resolution/pause/reopen/Contract
change reason 1,000. Secret/header/private-key/password/token/api-key,
traceback, raw stream dump, and large diff patterns are rejected with
`privacy_rejected` before storage. Rejected patterns include bearer tokens,
authorization headers, private-key blocks, `password=`, `token=`, and
`api_key=`. Public read projections revalidate stored content and cross-field
matrices and Contract-pointer relationships through the shared stored-Task
validator before omission or
exposure. Invalid stored Task content returns only
`project_state_unreadable` / `project state could not be read safely`, never
the rejected value or a caller-input error. The existing `lane` and
`blocked_reason` inputs have no numeric
character limit and still use the common privacy guard and state validation.
`lane` is canonicalized by trimming outer whitespace; `blocked_reason` is
retained as supplied after string/privacy checks.

Every emitted stored Task event summary is validated for type, capacity and
privacy at its shared projection boundary, independently of whether its note
body is retained or a display mode deduplicates the summary. A rejected summary
produces the same sanitized unreadable-state error without partial output or a
read-side repair.

An explicitly supplied, privacy-validated Task note is retained in full in
`task_events.note_body`, with its existing 2,000-character input limit; its
separate event summary remains at most 1,000 characters. Detail reads revalidate
the full body before returning it. Null identifies a body not retained by older
writers, without guessing from a summary. This does not authorize automatic
capture of logs, prompts or streams, a broader Receipt record, or any other
retention exception. The [Task read owner](task-operation-specification.md#task-selection-and-read-commands)
and [schema-28 owner](database-specification.md#schema-v28-task-note-bodies)
define projection and atomic preservation.

Three nonsecret numeric metadata assignments are not credential assignments:
exact lowercase `max_tokens`, `token_count`, and `password_length`, followed by
`=` and one or more ASCII digits. Spaces or tabs may surround `=`; zero and
leading zeros are valid, with no additional numeric bound beyond the field's
existing text limit. The value ends at end-of-input, whitespace, a backtick,
comma, semicolon, or closing `)`, `]`, or `}`. For example, `max_tokens=4096`,
`token_count=1024`, and `password_length=12` are accepted unchanged by caller,
stored-text, and Evidence validation. This does not exempt prefixed/suffixed or
differently cased keys, colon assignments, quoted numeric strings, signs,
decimals, exponents, or digit-prefixed nonnumeric values. Existing JSON
nonsecret scalar handling is unchanged. All other credential and dump checks
still inspect the entire original input; recognized metadata never hides a
separate credential or makes an ambiguous token/status assignment safe.

The plain-text credential example `Authorization: Bearer <redacted>` is also
accepted unchanged. Only the complete, case-sensitive literal `<redacted>`
qualifies; the `Authorization` and `Bearer` words are case-insensitive.
Spaces/tabs may surround the colon, and at least one space/tab separates
`Bearer` from the placeholder. The header name must not be prefixed by a
letter, digit, underscore, dot or hyphen. The placeholder ends at end-of-input,
whitespace, a backtick, comma, semicolon or closing `)`, `]`, `}`; any other
immediately appended content remains part of the value and is rejected.
Other schemes, assignment forms, quoted JSON values and arbitrary placeholder
words receive no new exemption. Every other detector still checks the entire
original input, including content before and after the example. This recognizes
already-redacted text; it performs no redaction and grants no whole-input bypass.

Task `title` and `description` alone also accept one manual diagnostic
quotation in exactly one of these forms: `<context>: stderr: <quotation>` or
`<context>: stdout: <quotation>`. The delimiter, spaces, and lowercase stream
label are literal. Context and quotation each contain non-whitespace text, and
the complete value contains exactly one such delimiter. The complete value is
one physical line: `str.splitlines()` must return exactly the unchanged value,
so embedded or trailing line-boundary characters do not qualify. The existing
200- and 4,000-code-point field limits remain unchanged.

Every privacy detector still inspects the unchanged complete field. Only the
one outer stream-heading match is admitted, after which the extracted
quotation is checked again with strict raw-output handling and with this
quotation exception disabled. A credential in the context or quotation, a
stack frame visible only at the start of the extracted body, another
raw-output heading, a log or environment dump, or a raw/large diff therefore
still fails. A value with one literal delimiter but empty context or quotation,
or with an embedded or trailing line boundary, remains rejected. Bare headings,
multiple headings, and nonliteral delimiter variants receive no new exception
and retain their prior field-specific behavior, including the existing
benign-title wording allowance. Ordinary multiline descriptions and strict
rejection in all other raw-output fields are likewise unchanged.

The accepted examples are `Investigate failure: stderr: permission denied`
and `Inspect result: stdout: no matching rows`. They are retained unchanged in
Task storage and the existing completion Evidence shape. Review Packet keeps
its existing shape: its Task title may contain the accepted form, while the
validated description remains omitted. This policy adds no Runner capture,
Verification Receipt content, setting, approval step, redaction, schema,
public field, or target-project mutation.

Normal and new caller input has no release- or project-specific privacy
exception. Both the lowercase equality form
`dispatch_authorization=<value>` and a JSON
`"dispatch_authorization":<value>` key are rejected, including positive
numeric values. Future external-operation records use the neutral
`operation_sequence=<positive canonical integer>` vocabulary. That value is
only correlation or idempotency evidence: it neither contains nor grants
authority, and the exact current approval for any external operation remains
separate.

One read-only compatibility path preserves already-stored legacy counter text.
Only stored Contract constraints and stored checkpoint summary reads may
replace the bounded lowercase `dispatch_authorization` equality or numeric
JSON counter with a non-secret sentinel while running every other privacy
detector, then return the original stored text unchanged. The path performs no
rewrite, schema change, Task write, dispatch, or other external operation.
Stored Contract fields other than constraints, checkpoint fields other than
summary, completion history, and all caller input use the normal strict guard.
Prefixed, nested, differently cased, noncanonical, credential-valued, or
compound credential/token forms remain rejected in every path.

Stable domain codes include:

```text
invalid_argument invalid_option invalid_option_combination invalid_command
invalid_status invalid_kind invalid_priority invalid_review_tier
blocked_reason_required pause_reason_required initial_done_forbidden
initial_paused_forbidden invalid_status_transition
sequential_predecessor_incomplete done_task_requires_reopen
review_tier_downgrade_forbidden privacy_rejected not_found
db_not_initialized migration_required schema_too_new project_mismatch
project_relocation_required unsupported_journal_mode database_busy
project_state_unreadable
review_target_required review_target_missing review_target_mismatch
artifact_manifest_path_unsafe artifact_manifest_too_large
artifact_manifest_stale evidence_basis_stale evidence_ledger_inconsistent
evidence_bundle_too_large
review_changes_requested review_receipts_insufficient
review_finding_unresolved review_receipt_mismatch
review_receipt_already_recorded invalid_review_evidence
verification_required verification_expectation_required
verification_requirement_unspecified
verification_basis_stale verification_receipt_required
verification_receipt_blocking verification_receipt_already_recorded
invalid_verification_evidence review_required commit_required
completion_commit_conflict completion_evidence_conflict
git_commit_not_found_or_ambiguous external_revision_approval_required
completion_check_stale completion_history_inconsistent
handoff_not_persisted handoff_not_withdrawable handoff_occurrence_invalid
contract_activation_forbidden contract_authority_required
contract_write_conflict review_packet_path_unsafe review_packet_too_large
review_packet_stale invalid_backup_policy setup_restore_failed
setup_backup_failed setup_initialization_failed setup_migration_failed
setup_incomplete unsupported_python unsupported_install_layout
project_scope_required invalid_project_root project_root_uninspectable state_path_invalid
state_ignore_required package_core_modified package_status_unknown
relocation_token_invalid relocation_token_expired relocation_token_stale
relocation_token_used relocation_not_required internal_error
```

Warnings are bounded, sanitized, and non-authoritative. Required warning codes
include `paused_tasks_present`, `handoff_delivery_pending`,
`effort_advisory_profile_invalid`,
`effort_advisory_threshold_exceeded`, package/setup advisory codes, and the
four Evidence/Viewer maintenance codes and the two asynchronous-backup request
codes owned by [post-commit maintenance](setup-state-specification.md#same-process-maintenance).
Warnings never carry Task prose,
secrets, raw output,
diffs, paths, or exception text.

### Local Development Debug And Performance Logs

Local development diagnostics may record exception details, stack traces,
code locations and processing context needed to investigate failures, together
with performance measurements. Diagnostic formats are not prohibited merely
because Task records or public responses cannot contain them. Debug detail is
explicitly enabled and its verbosity is selectable; normal public output keeps
its existing contract.

Secrets must be excluded or masked before a diagnostic record reaches any log
file, console output, queue or other logging destination. This includes API
keys, passwords, private keys, credential/session tokens, cookies and
authorization values, including those embedded in exception messages, source
lines, paths or nested context. Masking uses a non-reversible replacement, not
an encoded or otherwise recoverable copy. Omit a sensitive value when it cannot
be safely sanitized; do not save an unprocessed copy for later redaction or
emit it through a logging-error fallback. Review before sharing is an additional
check, not a replacement for protection at recording time.

Performance logs may record operation/stage names, correlation IDs, timestamps,
elapsed time, counts, data sizes, retries, and relevant CPU or memory usage.
Measurements identify their units and measured scope; absent measurements are
not reported as zero or success. Labels and correlation context receive the
same secret protection as debug messages. Measuring performance does not
require retaining the contents of the measured inputs or outputs.

Collect the context needed for diagnosis rather than wholesale environment,
provider, prompt, conversation or command-stream dumps. Local diagnostics are
separate from Task state, Verification Receipts, completion Evidence and public
CLI/MCP responses; they do not establish a verification, review or completion
gate. Existing stored-input rejection and public error sanitization remain in
force, and no rejected Task-input body is automatically copied to a log.

Logging implementation must define its enablement, destination, verbosity,
capacity and retention, keep generated logs outside source commits and release
artifacts, and avoid changing the primary operation's outcome when recording
fails. Performance instrumentation must account for its own overhead. Sharing
or transmitting a log requires the authority for that operation.

These requirements govern each separately implemented diagnostic component;
they do not enable logging or broaden another component's scope by themselves.

#### Common Debug Logger

The common logger is OFF by default. Explicit local opt-in consists of the
physical `.taskgov/diagnostics/logger/` directory and `enabled` containing
exactly `taskgov-logger-v1 debug` or `taskgov-logger-v1 errors` plus one LF
(ASCII, no BOM). No command, environment option, setup default or arbitrary
output path is added. Normal commands never create that directory or marker.
Supported physical source/installed packages use the fixed state resolver and
effective Git-ignore checks. Each entry's existing identity/binding admission
must succeed before output. Doctor, explicit read-only, read-only review
material/basis/finalization checks and MCP inspection suppress both scopes.

The common API records protected method start/end and duration, explicit
exceptions and existing SQLite boundary observations. It does not instrument
every function, migrate individual backup/review diagnostics, or change public
responses, DB semantics, Task/Receipt/Evidence or error decisions. Ordinary
inspection may append these logs only after this separate opt-in.
`debug` retains successful events; `errors` retains failures and exceptions
without expanding successful arguments. Ordinary numbers, booleans and
standard Task IDs are retained; secret fields override their value retention.
Null, empty, whitespace and missing values remain distinct. Free strings,
dynamic dictionary keys and unknown objects are protected before buffering;
exception messages, source lines, locals and cause chains are omitted.
The exact bounds and simple call examples are in the
[logger design](logger-design.md#argument-policy).

Explicit integrated recovery can record `review.resume` under the same
opt-in and privacy rules. It distinguishes parent command, reviewer,
authority, Task, original material, registration and report processing.
Only the validated Task ID, generation, derived call digest, closed stage,
outcome, reason and elapsed milliseconds accompany common logger fields.
Record the first entry to each stage per invocation and keep tracking
the current stage for failures even on repeated checks.
Unknown reasons are reduced to `unknown`. Capture the first failure before
slow result projection when the logger can safely checkpoint. Missing
diagnostics cannot establish the cause of an interruption.

Numerical processing also records closed admission, recovery and collection
outcomes through `usage.outcome` under the same enablement, admission, capacity
and secret-protection rules. Fixed failure reasons distinguish required crash
rollback, contention, permissions, budgets, physical replacement, journal,
schema, binding and missing intent. Successful method return or neutral Hook
output is not numerical collection success. These diagnostic events contain no
source data or exception text and never alter the primary result.
Collection can also report the closed outcome `available_complete` with reason
`missing_input`: obtainable work is processed but absent-source coverage remains
unknown. It is neither `succeeded` nor proof that missing records were collected.

Repeated processing may use an explicit, bounded aggregate API that emits
call counts, cumulative/maximum elapsed time and already-known item counts
at operation exit, without per-iteration detail. Ordinary method ends may
also report counts. An unspecified count or missing timing remains unknown;
an explicitly known zero remains zero. Counting adds no SQL or result rescan.
Code-owned method identity and generated operation-local measurement IDs
associate ordinary processing with SQL. Coarse measurement sites cover state
resolution, validation, command work, maintenance and response generation.
Already-known byte counts and closed decision states distinguish data volume,
reuse, full processing, contention and work limits without retaining input text.
Bounds, partial coverage, the small API and the selected processing inventory
are owned by the [performance design](logger-design.md#performance) and
[measurement inventory](logger-design.md#processing-inventory).

Protected events are normally buffered until operation exit and all tracked
connections close, with at most 256 events, 512 KiB per buffer and 16 KiB per event.
Long review waits may publish bounded intermediate batches at existing safe
boundaries after every tracked connection closes. Important typed transitions
and caught failures have a separate finite reservation within these same limits,
so SQL detail pressure cannot evict them. Unchanged polls produce bounded counts,
not per-poll output. Admitted pre-worker request failures preserve already-known
request identity and closed effect diagnostics. Waiting retains the latest
observed host termination and answer readiness separately from expiry,
notification and actual exit. Failed SQLite connections may retain their bounded
already-observed opening/transaction/closing context within the same important reservation;
later transactions cannot replace the first failure's boundaries or identity;
missing boundaries and unknown contenders remain explicit, also in errors mode.
The [wait checkpoint contract](logger-design.md#wait-checkpoints)
owns cadence, independent budgets, correlation and explicit incomplete coverage.
Unknown connection cleanup suppresses output. Only the owning thread may
publish. Cross-thread use of a common logger
scope or its span/aggregate handles invalidates its unsaved observations, even
after execution returns to the owner; already published checkpoints are not
retracted. Same-thread nesting and independent per-thread scopes remain valid.
Ended handles/scopes cannot resume collection. Final summaries and checkpoints
remain eligible after context restoration and SQLite collector sealing under
the same ownership, admission and suppression guards. Rejected scope entry still
suppresses its borrowing context without consuming the owner's cleanup. Recheck
publication after aggregate finalization and before each remaining daily batch
or final summary; detected invalidation discards the unsaved remainder.
Events are appended to
UTF-8 JSONL `taskgov-debug.log.YYYY-MM-DD`, using each event's local occurrence
date, UTC timestamp and offset, including delayed events across midnight.
One zero-wait thread/OS lock protects each daily batch, including bounded old-log
cleanup. Incomplete trailing lines are separated, never truncated, with their
actual LF cost included in capacity. The latest three date generations,
including today, have limits of 100 MiB per file and 300 MiB total; reaching
the daily limit never creates another same-day generation. A complete inventory
of at most 128 directory entries validates strictly named physical single-link
logs before deleting expired dates oldest first, including when more than three
generations already exist. Existing dates, the event date and today's local
date determine the newest three; known newer dates prevail after clock rollback.
Late events outside retention never recreate an expired generation or displace
newer logs. Markers, locks, links, unrelated files and archived subdirectories
are not deleted. OFF, read-only and failed admission perform no cleanup.
No whole-log scan, added DB connection, waiting or retry is introduced.
Capacity guarantees cover manageable known logs, without force-shrinking
external or undeletable files. The exact rules are in the
[daily-file design](logger-design.md#daily-files).
Logging failures, deletion failure, capacity or contention drop diagnostics and
preserve the primary outcome. Missing logs do not prove absence or success;
crashes may lose unsaved records, including termination; already published wait
batches remain diagnostic observations, never proof of a successful exit.
Logs are excluded from source/release
and core backup/recovery inventories. Neither logs nor summary counters prove
a verification, review or completion gate.

When common logging is active, its SQLite adapter uses the existing collector
and observer with the same operation identity, and the dedicated SQLite sink
is suppressed. SQLite-only opt-in keeps the dedicated behavior below. Usage
lifecycle, write Setup, review handoff, MCP requests and finite worker operations
share this foundation. Existing component-specific diagnostics are not replaced.
Setup uses matching-state admission, or the successful publication outcome for
fresh/relocated state; unconfirmed destinations never receive diagnostic output.
See the [connection and entry inventory](logger-design.md#connection-inventory)
for ownership, admission, finite scopes and no-write exceptions.

Common `debug` logging also observes application SQL execution and result
consumption through the shared connection/default cursor layer. Each execution
has a generated ID, connection/transaction association and a code-owned call-site
SQL ID; SQL text, its hash, parameters and row values are never identifiers or
log content. `execute`, `executemany`, `executescript`, `fetchone`, `fetchmany`,
`fetchall` and iteration are measured once at their native API boundary.
Shortcut-returned default cursors retain observation when reused. Explicit
custom cursor factories are preserved and reported as unmeasured.
Execution-start method-span and ordinary-processing measurement associations
remain fixed during later fetches. A SQL aggregate spanning different ordinary
measurements reports mixed association instead of assigning one guessed ID.

Native API time includes conversion, row factories and user functions; it is
not SQLite CPU time. Execution time, fetch time, result lifetime and observer
overhead have separate meanings. Inclusive nested times must not be summed.
Only rows actually returned are counted, with unknown/partial consumption
explicit; no prefetch, COUNT, added SQL, schema or per-call file I/O is allowed.
Scripts, parameter batches and triggers remain aggregate-only: internal
statement counts/durations are unknown. Failed reexecution cannot bind old
remaining rows to the failed SQL. Code location is revision-local, not a durable
cross-version query identity.

Invariant lexical location metadata may be reused in a finite operation-local
cache without retaining code, constants, frames or locals. Dynamic call-site and
execution associations remain freshly observed. Once the existing detail budget
is full, successful executions still finish and update aggregates and omission
counts, but need not construct details that cannot be retained. Failures,
cancellations and unknown outcomes keep their existing retention priority.

Per-operation bounded aggregates retain call counts, totals and maxima even
when individual details overflow. Omitted groups/details, unknown binding,
unmeasured factories and observation failures explicitly indicate partial
coverage. Iterator exceptions that cannot be distinguished from converter or
factory failures are explicitly unknown and retained in `errors`; ordinary
native EOF remains successful. `errors` otherwise keeps failed SQL/fetch
observations, not successful SQL details or aggregates. Existing OFF, read-only,
admission, output and primary exception guarantees remain unchanged. The exact budgets, correlation and
consumption rules are in [SQL measurements](logger-design.md#sql-measurements).

#### SQLite Transaction Diagnostics

The reusable SQLite logger is disabled by default. Explicit local opt-in
consists of preparing the physical directory `.taskgov/diagnostics/sqlite/`
under the governed project and its `enabled` file containing exactly either
`taskgov-sqlite-diagnostics-v1 transactions` or
`taskgov-sqlite-diagnostics-v1 failures`, followed by one LF (ASCII, no BOM).
`transactions` retains successful boundaries as well as failures to help
identify readers competing with a writer. `failures` retains only operations
with an observed failure, including their successful boundary context.
Removing the marker disables subsequent invocations. There is no new
command, environment setting, setup default, arbitrary output path, or host
configuration. Source and physical project-installed packages are supported.

The CLI, usage collection, write Setup, review handoff and admitted MCP/worker
operations scope core, numerical, operational and private-copy connections,
including resolver reads and synchronous maintenance. Publication requires the entry's existing admission
to succeed; rejected relocation or invalid state never writes diagnostic files.
No additional database inspection is performed for logging.
`doctor` and any explicit `--read-only` call remain entirely
no-write and do not enable this logger. Direct library calls without an admitted
entry scope and statements inside `executescript` are not individually traced.
Scripts and the backup API have aggregate boundaries only. This is not a process-wide
SQLite audit or evidence that unobserved transactions did not occur.

Records identify the invocation, process, thread, connection and transaction,
fixed operation/database/access labels, code origin, UTC and monotonic times,
boundary result, attempt duration and transaction lifetime in nanoseconds.
BEGIN and COMMIT failures are distinguishable, including the COMMIT executed
by a connection context manager. Rollback, close, implicit transaction starts
and statement failures are identified separately. A COMMIT failure followed
by the driver's implicit rollback is reported as an observed ended state,
not as a separately measured rollback. Lifetime starts when a successful
BEGIN is observed (or an implicit transaction is first observed) and ends at
COMMIT, rollback or close; it is not the exact SQLite lock-holding interval.
Deferred BEGIN may precede the first acquired read lock. Failed BEGIN does
not create a successful transaction duration. SAVEPOINT, RELEASE and ROLLBACK TO
are separate phases, with names omitted; partial rollback does not end a
transaction. Internal script boundaries make its lifetime unknown, including
newly observed transactions and failures. Unknown lifetime is explicit and has
no duration, rather than zero. Cancellation remains distinct from success.
Successful no-op commit/rollback/context-exit calls under native autocommit=True
do not end or rename an explicit transaction. Only native transaction methods
under autocommit=False infer an immediate reopening; SQL execution does not.
Control-token comments are treated as whitespace within a bounded prefix;
an incomplete prefix does not justify a guessed transaction boundary.

Only closed labels, code-owned origins, generated correlation identifiers and
bounded numerical measurements/error codes reach the buffer. SQL, bindings,
row values, Task/Contract text, command arguments, paths, environment values,
exception messages and stack contents are never logged. Diagnostic logging
installs no SQLite SQL trace callback. The separate transient callback for
[structural read lifetime](design.md#structural-read-lifetime) is not a logger
and retains no SQL or values. Diagnostics do not change busy timeouts, transactions,
retries, schema, public errors or command output.

The sink requires physical non-link directories and marker, and effective
Git ignore when enclosed by a Git repository. It never creates directories.
Each operation buffers at most 256 events and reports dropped events and
instrumentation/admission overhead. It writes at most one exclusively created
file of at most 64 KiB after its connections have closed; an unclosed tracked
connection suppresses publication. There are 128 fixed file slots (at most
8 MiB); full capacity drops subsequent files without overwriting, deleting or
rotating older files. Users retain and remove logs explicitly. Logs are outside
the core backup/recovery inventory, source commits and release artifacts.
Malformed configuration, unsafe paths, full capacity and logging failures are
silent and cannot replace the primary result or exception. A process crash or
unfinished invocation can leave no diagnostic file; absence is not success.

## Published v0.10.0 Release Record

Version 0.10.0 is published from the exact accepted commit
`a9b80ce177a6dead10d51a070b76ff01f7af0294`. Remote `main` pointed there
at publication. The lightweight tag `v0.10.0` points directly to that commit. GitHub Release
`362617903` is the canonical publication record and has prerelease
visibility. A mutable branch name, remote-tracking reference, generated state,
or an older completion cycle is not release authority.

The published identity is:

| Item | Published value |
|---|---|
| Package | `0.10.0` |
| SQLite | v16 |
| Viewer | snapshot v4, source schemas v5-v16 |
| Public command leaves | 20 |
| Runtime/CI | Windows Python 3.12+, CI 3.12 and 3.14 |
| Published commit | `a9b80ce177a6dead10d51a070b76ff01f7af0294` |
| Tag | lightweight `v0.10.0` |
| Remote/repository | `origin`, `VAiring/task-governance-tool` |
| GitHub Release | `362617903`, prerelease |
| Archive | `task-governance-tool-0.10.0.zip` |
| Archive SHA-256 | `99fc2345fd036091349c47f7379eee25b8b3b4c8873c0f74aaceac323bb82a03` |
| Checksum file | `task-governance-tool-0.10.0.zip.sha256` |
| Checksum-file SHA-256 | `9cdc99bd26cc4887bd88ef2ec638659224f0a0d8f567edb12a3800d59a8b6764` |
| Release notes | `docs/releases/v0.10.0.md` |
| Release-notes SHA-256 | `aaa118a3fbbb261ec6a24f7a80f50f161e606a86857f99e17f957f34ba044a03` |
| Candidate CI | run `30561916953`, attempt 1, Python 3.12/3.14 success |
| Remote-main CI | run `30565181070`, attempt 1, Python 3.12/3.14 success |

The archive contains exactly the committed installable package subtree under
one `task-governance-tool/` root. The package release manifest owns its
packaged-core inventory and digests. Generated state, SQLite files and
sidecars, backups, locks, Viewer output, target configuration, root
`references/`, tests, fixtures, caches, logs, secrets, and scratch files are
not artifact content. The canonical recipe and checksum format remain defined
by [the release and install record](release-install.md).

Original copyrightable material owned by Omoronine in the reviewed tracked and
shipped scope is licensed under Apache-2.0. Root and package `LICENSE` files
contain byte-identical official unmodified text, the package copy is
manifest-covered, and no concrete `NOTICE` duty was identified. Root
`references/`, `research.md`, untracked or ignored material, generated
state, and separately licensed or unowned third-party material remain outside
that grant.

The accepted tag, Release metadata, notes, archive, and checksum are immutable
by project policy. A defect is handled by a reviewed forward-fix candidate and
new version; routine recovery never force-updates `main`, rewrites history,
moves or replaces the tag, replaces published assets, or deletes the Release
to hide a mismatch. Any future Git or network mutation still requires exact
current user authority for that operation. Product inspection and normal Task
commands grant no release authority.

The v0.10.0 acceptance rehearsed an isolated transition from the exact legacy
v0.1.0/schema-v2 package and state to the unchanged v0.10.0/schema-v16
package. Supported rollback restores a matched legacy package, database, and
managed artifacts as one compatibility point before legacy code runs. Running
old code against schema v16, in-place downgrade, mixed generations, and Git
checkout alone are unsupported.

Completed release-gate Contracts, checkpoint schemas, approval objects,
candidate staging mechanics, and ordered mutation evidence are one-time
execution lineage, not active normal-loop product behavior. Their exact
publication-commit forms are indexed by
[the historical documentation index](history/README.md). Final completion
state and evidence remain solely in the project-local Task database and are
inspected through the public CLI. Current product, privacy, review, migration,
and artifact requirements above do not depend on historical text.

## Evidence Interpretation And Retired Analyzer Boundary

Current detail is owned by the [Evidence specification](evidence-specification.md#evidence-interpretation-and-retired-analyzer-boundary).

## Trusted-Local Verification Runner

<a id="eligibility-plan-and-materialization"></a>
<a id="parent-service-and-audit-graph"></a>

Current detail is owned by the [Runner execution specification](runner-execution-specification.md#trusted-local-verification-runner).

## Current Runner Plan Authoring And Control Contract

The current Runner Plan authoring/control behavior is owned by the
[Runner Plan authoring specification](runner-plan-authoring-specification.md).
The authoring detail links directly to the Runner execution and Task operation
owners. Shared maintenance rules remain in this document.

## Deferred Boundaries

The current product deliberately excludes pagination/search in CLI history,
parent/child Tasks, acceptance checklists, a public command or Skill trigger for
standalone verification-command execution, generic
result/receipt-file import, action aliases, general/manual backup or restore,
custom export, browser launch/server, durable/general browser persistence
beyond the one-shot envelope, external Issue lifecycle/sync until its intake
contract, cross-project profiles, daily network update checks, reviewer
identity/signatures/attestation, and a generic workflow engine.

Deferred features and retired study results never change current
acceptance, add a normal-loop command, or authorize target/external mutation
until their separately approved implementation and synchronization gates
complete. Active Task decomposition guidance adds none of those capabilities.
