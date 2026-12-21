# Runner Execution Specification

This document owns trusted-local Runner eligibility, Plan values, target
materialization, execution, cleanup, and parent-service audit behavior delegated
by the [product specification](specification.md#trusted-local-verification-runner).
Implementation structure belongs in the [Runner execution design](runner-execution-design.md).
The [Runner Plan authoring/control contract](runner-plan-authoring-specification.md)
remains separate. Shared [Task Contract](task-operation-specification.md#task-contract),
[review target and completion](review-completion-specification.md),
[schema-v21/v22 Runner gate protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol),
[current persistence](database-specification.md#current-schema-v22-persistence-contract),
[maintenance](setup-state-specification.md#same-process-maintenance), and
[privacy/stable errors](specification.md#privacy-safety-and-stable-errors) retain
their existing owners, routed by the [authority index](authority.md).

<a id="trusted-local-verification-runner"></a>

## Trusted-Local Verification Runner

### Approved OS-Specific Runner Guarantees

These guarantees govern public Runner execution on Windows, Linux, and macOS
under the [eligibility boundary](#eligibility-plan-and-materialization).
Ordinary-function support or private adapter checks alone do not establish
public Runner execution acceptance.

| Platform | CPU control | Memory and simultaneous-process limits | Process management |
|---|---|---|---|
| Windows | Retain aggregate user CPU control through the existing Job. | Retain the existing Job memory and active-process limits. | Retain existing Job-based descendant management and cleanup. |
| Linux/macOS | Enforce CPU per process; bound the whole execution with wall timeout. Do not claim a tree-wide aggregate CPU limit. | Initially unsupported; their absence alone does not prevent PASS or require later implementation. | Stop and clean up the ordinary managed process group. Intentional daemon escape is outside the guarantee. |

The current [policy and accounting contract](#runner-policy-and-accounting)
defines the distinct measurement scopes and unmeasured values consumed by
process records, storage, and Evidence; selecting a policy label alone does not
activate an unsupported public dispatch.
Unavailable auxiliary measurements alone do not prevent PASS; an execution
failure or uncertain managed-process cleanup still prevents completion.

Explicit trusted-local opt-in, current Task/Contract/criterion/Plan/target
binding, private materialization, output limits and non-retention, and the
existing service-owned completion and cleanup decisions remain mandatory.
The scope is reliable execution of trusted code, not hostile-code isolation,
tracking intentional process-group escape, all-environment coverage, or
identical Windows-native guarantees on every OS. Real-OS acceptance uses the
representative platforms in the [ordinary runtime boundary](specification.md#package-runtime-and-generated-state);
an unexecuted path remains unverified.

### Eligibility, Plan, And Materialization

The optional first-position `--records-only` CLI restriction retains this
eligibility decision but rejects an eligible Runner route before target/attempt
recording, lifecycle cleanup or process launch. It returns the definite no-write
`runner_execution_requires_authorization` result under the
[Task preapproval boundary](task-operation-specification.md#optional-ordinary-task-preapproval).
It never changes the Plan, silently selects manual verification or authorizes
retry without the existing execution permission. Unrestricted calls are unchanged.

Explicit [Setup feature selection](setup-state-specification.md#optional-feature-selection)
may change only the project's `trusted_local` switch or create an empty Plan.
That ON switch is not Task eligibility: without a matching Task entry the
existing manual route remains; invalid/stale/ambiguous entries still reject.
Setup never invokes this execution boundary.

Common process values and entry points use bounded Unicode/UTF-8 values and
absolute paths without requiring a Windows path flavor, `python.exe`, Windows
environment keys, or UTF-16 units. Windows-specific runtime observation,
environment construction, quoting, native size checks, and Job/stdio
execution stay in Windows implementations behind adapter dispatch. Linux/macOS
preparation uses native fixed-runtime observation and a closed clean environment,
with the existing private target/scratch, exact Git materialization, and lifecycle
cleanup. Windows, Linux, and macOS execution are active through the existing
public target-set route; Linux/macOS dispatch to the shared private POSIX adapter.
The [private execution design](runner-execution-design.md#private-posix-process-execution)
owns that mechanism; parent-service cleanup acceptance and the existing closed
no-launch fallback remain unchanged. Runtime preparation does not change a
Python environment or authorize installation.

The Runner is explicit opt-in for repositories
the user already trusts. Untrusted, external, unsupported, or visually verified
targets remain on the manual Verification Receipt route and are never made
eligible by convenience, fallback, or a prior run. Eligibility and execution
must bind the current Task, Contract, verification criterion, and exact target;
use fixed argv with no shell or PATH lookup; exclude credentials from the child
environment; execute only an exact private materialization; and copy no working
tree or result bytes back to the target.

The no-lookup rule applies to the Runner launching its fixed Python executable
and steps. On Windows, Taskgov also looks for a physical `git.exe` in the
host's absolute local PATH directories outside the governed repository and
private attempt. Taskgov skips quoted entries and excludes remote or unknown
drives before inspecting files. When found, only its directory is placed on the
verification child's `PATH`, so existing checks can invoke Git by name. No directory supplied
by a Task or Plan is consulted. If no eligible Git is found, omit `PATH` and
allow checks that do not need Git. Linux and macOS keep their existing child
environment.

On Windows, every verification entrypoint still starts in its validated Step
working directory within the materialized target. If that directory might
exceed the native launch buffer, the Runner creates the same suspended Job
child in the verified Windows directory. Its fixed Python bootstrap changes to
the original Step directory before loading project code. This requires no
change to the Plan, project location or path spelling. Native launch failure
retains its existing outcome.

The parent observes and fixes its absolute Python executable once for the
process request without holding an execution-lifetime write/delete-denying
lease. There is no alternate selection from the Plan, environment, or PATH.
This does not guarantee successful or safe executable replacement during a run
or add Plan-driven Python or virtual-environment switching. Runtime observation
failure retains the existing no-launch classification; actual process and
cleanup uncertainty retain the existing blocking behavior.

The target-plan boundary adds no public command or normal-loop call. It performs
no durable Runner write and launches no target process.
The sole plan is the current physical
`<physical-package>/config/verification-runner.json`. `config/` is the existing
local-only package region: the file is not listed in the release manifest or
taken from the selected Git target. Setup without explicit feature selection
does not generate it; the bounded selection exception above may create an
empty Plan or toggle global trust without authoring Task entries. It is read as one
stable single-link physical regular file without following a hard-link alias,
symbolic link, or reparse. Before and
after that read, a bounded shell-free Git check must prove that no literal
case-insensitive form of the physical plan path is registered in the current
index and that the physical spelling is effectively ignored; uncertainty
blocks. A staged snapshot therefore cannot register the same Windows path
under another letter case while using it as plan authority. Its
version-one and version-two JSON have these closed member sets; an unknown, missing, duplicate,
or differently typed member is invalid:

```text
PlanV1 / PlanV2 = version, plan_id, trusted_local, entries
EntryV1 = task_id, contract_revision, verification_expectation_digest,
  verification_criterion_digest, coverage, steps
StepV1 = step_id, mode, entrypoint, argv, cwd, timeout_seconds, cpu_seconds,
  memory_mib, process_limit, output_byte_limit
StepV2 = step_id, mode, entrypoint, argv, cwd, timeout_seconds, cpu_seconds,
  windows_limits, output_byte_limit
WindowsLimits = memory_mib, process_limit
```

`version` is exactly integer `1|2` and selects StepV1 or StepV2 for every
entry; the Entry member set is unchanged. `plan_id` and every `step_id` use the bounded Runner
identifier grammar; `trusted_local` is a JSON Boolean and is the explicit
project opt-in; and `entries` contains zero through 64 distinct exact bases.
Each entry names one Task ID, Contract revision in
`1..9223372036854775807`, the exact 64-lower-hex verification-expectation
digest, the exact labeled verification-criterion
digest, `coverage = "full"`, and one through 16 ordered steps. A step uses only
`script|module`, the matching bounded entrypoint grammar, zero through 64
literal arguments, one bounded relative working directory, the already frozen
numeric process bounds, and `output_byte_limit = 1048576`. Order supplies the
one-based ordinal. `shell` and `PATH` lookup are not plan inputs and remain
fixed false.

StepV1 retains required integer `memory_mib=64..2048` and
`process_limit=1..32`, interpreted as Windows Job limits. StepV2 instead has
exactly `windows_limits`, either the closed object with those same two bounds
or JSON null. Null means no Windows settings were supplied, not unlimited
resources, a measured zero, or an applied limit. Windows requires the pair for
every step and returns the existing proved no-launch
`blocked_prelaunch/process_setup_failed` result if any pair is absent, before
admission or resource acquisition for any step. Linux/macOS do not require or
apply this Windows-only pair. CPU and wall-time bounds remain required;
public OS availability follows the eligibility boundary above.

Plan version and raw/semantic digests distinguish v2 from v1. Integer limits
normalize to the same selected-entry values and digest as before; null pairs
are distinct. Existing Plan files and stored history are never implicitly
rewritten. Current gate-eligible Runner graph and Bundle readers admit plan versions 1 and 2
without changing the schema or Evidence format.

Plan validation checks only bounds knowable from the plan: member types and byte
grammars, entry and step counts, literal-argument counts and sizes, total
timeout, and the declared resource/output values. The final quoted Windows
command line depends on the later fixed executable, bootstrap insertion, and
materialized absolute paths. Its `command_line_utf16_units <= 24576` check
therefore remains a Windows process-request admission check and is not
approximated or pre-authorized by plan validation.

An absent config directory or plan file produces no plan source. It does not
produce empty raw bytes or a digest. The exact successful resolution matrix is:

| Condition | `plan_state` | `route` | `reason` | Plan identity | Selected entry | `coverage` / `steps` |
|---|---|---|---|---|---|---|
| no plan source | `absent` | `m21_fallback` | `plan_absent` | all raw/id/version/semantic fields null; `plan_blob_object_id` null | null | `not_applicable` / empty |
| valid plan with `trusted_local = false` | `disabled` | `m21_fallback` | `trusted_local_disabled` | raw digest, plan id, version, and semantic digest present; `plan_blob_object_id` null | null | `not_applicable` / empty |
| valid opted-in plan with no entry for the current Task | `no_match` | `m21_fallback` | `plan_entry_absent` | raw digest, plan id, version, and semantic digest present; `plan_blob_object_id` null | null | `not_applicable` / empty |
| exactly one current basis | `runner` | `runner` | null | raw digest, plan id, version, and semantic digest present; `plan_blob_object_id` null | selected-entry digest present | `full` / the selected one through 16 steps |

These are the only successful plan states, routes, reasons, and nullability
relations. If an opted-in plan contains the current Task, exactly one entry
must match the current Contract revision and both current criterion digests;
stale, partial, or multiple matches block. A malformed or over-bound plan also
blocks and produces no successful resolution. The raw plan is at most 65,536
bytes;
its raw digest binds those bytes, while separately domain-separated canonical
plan and selected-entry digests bind the normalized closed semantics. The
exact review-target and target-material digest are combined with those values
only by the parent-owned resolution boundary; neither ambient plan bytes nor a
prior target can supply authority. The schema-v20 compatibility field named
`plan_blob_object_id` remains null for this physical-plan route; no selected
target object is reinterpreted as plan authority.

The target-plan boundary proves that composition through the pure
`resolution_idempotency_digest`: its closed input binds the current Task,
Contract, authority and criterion identities, review-target kind/value/base and
generation, target-material digest, and raw/semantic/selected plan digests. The
seal contains no raw plan bytes, argv, or steps and remains an in-process value.
The parent service owns orchestration, persistence, and dispatch consumption;
it does not redefine the target-plan component or seal semantics.

Only `git_snapshot` and `git_commit` are addressable by this Runner path. A
snapshot means the complete stable stage-zero index and a commit means the
complete exact commit tree. Every materialized file is read from those Git
objects, never from the ambient working tree. A same-named config file present
in target material is ordinary target data and grants no opt-in or plan
authority. Sparse entries, symlinks, submodules, unsafe or colliding Windows
paths, object loss, and target drift are rejected. An absent or unsupported
target remains on the manual fallback; stale or inconsistent material blocks.

The closed materialization bound is 10,000 regular files, 30,000 derived
directories excluding the supplied destination root, depth 64, 512 MiB total
file bytes, and the existing 240-byte portable relative-path limit. The
destination must be an already owned,
physical, empty private target directory with no reparse traversal. Creation is
exclusive, every streamed blob is verified against its Git object ID, and a
bounded post-write inventory must equal the admitted entry set exactly. No byte
is copied back. Within one materialization only, bounded retention of validated
immutable Git blob bytes may avoid repeated Git reads for different paths.
Each output remains an independent exclusive file with its own identity, size
and Git hash checks; all expanded bytes still count toward the target limit.
Retention exhaustion falls back to streaming rather than rejecting otherwise
valid material. No retained bytes or validation proof cross calls or targets;
target recapture and failure cleanup requirements remain unchanged.
Existing shell-free, no-lazy-fetch Git plumbing may be used only
for read-only target/object observation; no plan entrypoint, verification
command, hook, or target code is launched during target planning or materialization.

Each accepted execution must establish the applicable
[OS-specific process boundary and limits](#approved-os-specific-runner-guarantees)
before user code runs, bound wall time and stdout/stderr, retire its managed
processes, close handles, and remove its privately owned temporary tree.
On POSIX, a zero root exit waits for ordinary group absence within the step
deadline; stopping unfinished children does not manufacture a successful
verification. Raw output, command arguments, environment, credentials,
private paths, and exception bodies remain transient and are never durable
verification or review evidence. Only the existing closed outcome and bounded
structural evidence may be retained. Cleanup or privacy uncertainty is a
blocking failure.

### Existing Verification Application

The optional [application guide](../task-governance-tool/references/runner_application.md)
maps existing checks to this boundary without extending it. A replacement
target-owned entrypoint requires a demonstrated match in test discovery,
scope, configuration and success/failure detection under the fixed runtime and
clean environment; successful process exit alone never establishes coverage.
Unsupported prescribed checks retain manual verification until an authorized
project decision changes the mapping. Initial Setup/trust, per-Task Plan
authoring and basis updates remain distinct from prepared target execution;
neither a guide nor another Task's successful run supplies those permissions.

### Runner Policy And Accounting

The separate [reviewer workspace](review-completion-specification.md#optional-reviewer-verification-workspace)
reuses bounded fixed-target restoration only. It is not a Runner invocation,
trust grant, verification result or alternative to this execution contract.

The existing `runner_policy_digest` identifies the accounting and CPU-control
meaning without changing SQL columns, Runner contract version `1`,
implementation version `taskgov-verification-runner/1`, closed durable JSON
members, or digest domains. The two native policy identities are:

- Windows retains `verification Runner orchestration policy v1` and
  `sha256:8910c1edfd525be0def6a2c3afb65adab11e5a32e9a60ebbf898c175ffd60fa8`.
  Its existing bytes and meaning are unchanged.
- POSIX uses `verification Runner POSIX per-process CPU policy v1` and
  `sha256:37872a1957f5428b3b18014dbb447722731f91aec86e88c324354a72d7fbffa4`.

These are fixed structural labels, not security claims or digests recomputed
from a Plan, target, executable, or release manifest. Native stored Runner
graphs admit only these identities; gate-eligibility version `0` remains
Windows-only audit history. Version `1` can represent either policy under the
unchanged current-basis and completion protocol.

Windows `cpu_time_ms` retains aggregate Job user CPU time,
`peak_job_memory_bytes` retains peak Job memory, and `total_process_count`
retains the cumulative count of processes created in the per-step Jobs. The
configured process limit bounds simultaneously active processes, not that
cumulative count. Windows keeps its existing CPU, memory, and active-process
enforcement.

POSIX `cpu_time_ms` means user CPU from the root process's `wait4` resource
usage. That usage may include descendants already waited for by the root; it
is not a claim to measure every descendant or the whole process group. CPU
control is separately per-process user-plus-system `RLIMIT_CPU`, with wall
timeout bounding the whole execution. The private adapter sets the soft limit
to the step's `cpu_seconds` and the hard limit to one second more; root
termination by `SIGXCPU` maps to the existing `resource_exceeded/cpu_limit` result. An
unattributed `SIGKILL` is not inferred to be CPU exhaustion. Neither a root
observation nor a sum of step observations is compared with that per-process
CPU limit. POSIX `peak_job_memory_bytes` and `total_process_count` are unmeasured and must both
be null, even when a Plan supplies Windows limits. Zero is not an encoding of
either unmeasured value and the policy does not claim those limits were applied.

The native process-result and stored-observation accounting rules are exact:

| Policy and result | `cpu_time_ms` | Memory and cumulative-process fields |
|---|---|---|
| Either policy, no launch | null | both null |
| Windows, launched PASS | nonnegative signed-64-bit integer | both nonnegative signed-64-bit integers |
| Windows, other launched result | all three accounting fields present as nonnegative signed-64-bit integers, or all three null | the same group-wide presence rule |
| POSIX, launched PASS | nonnegative signed-64-bit integer | both null |
| POSIX, other launched result | nonnegative signed-64-bit integer or null | both null |

PASS still requires complete ordered execution and all process, handle,
output-discard, and private-tree cleanup proofs. Missing POSIX auxiliary
measurements do not weaken these gates. The
[typed process design](runner-execution-design.md#typed-process-value-boundary)
owns checked aggregation and request/result policy matching.

The parent selects the POSIX policy on Linux/macOS and the legacy Windows
policy otherwise, captures it before intent, and binds it through the request
and live freshness checks. Selection of a label never activates an unsupported
OS adapter; public dispatch executes on Windows, Linux, and macOS. Historical
reads validate the captured policy and graph without comparing them with the
current OS or rewriting old evidence. Standalone Evidence compatibility remains governed by
the [Evidence format owner](evidence-specification.md#canonical-evidence-bundle-and-index-formats).

### Parent Service And Audit Graph

The parent service consumes the existing `review target set` dispatch without
adding a public command, argument, text line, Skill trigger, or normal-loop
call. JSON success adds only `verification_route` and `blocking_code`. The
existing exact review-target transaction is called T1 in
this boundary. A fallback T1 contains only that ordinary capture. An admitted
Runner T1 atomically contains the same capture plus its resolution and attempt
intent. Process work is a later parent-service phase. After preflight and
before an admitted Runner T1, the parent acquires the zero-wait Runner lock and
retains it through pending-intent reconciliation,
T1, process/lifecycle work, and the terminal T2. Each SQLite transaction is
short and closes before filesystem or process work; no SQLite writer is held
while a target is materialized or a process runs.

Before T1, the parent resolves every definite Runner-only condition that can be
preflighted. An absent verification criterion, an
unsupported or non-addressable target, `absent`, `disabled`, or `no_match`
plan state, or another definite closed Runner-only failure before an attempt is
admitted produces no Runner resolution, attempt, event, observation,
Reference, or criterion link.
The ordinary exact target is still captured and returned normally. This fallback
does not weaken target-plan admission: malformed, ambiguous, stale, inconsistent, or
over-bound plan/target material still blocks with no T1 write.

Only an exact `runner` plan and target may add Runner state to T1. After
preflight, the parent validates the fixed lifecycle inventory and acquires its
one zero-wait Runner lock before any such writer. Lock contention fails with
`runner_busy`; lifecycle or inventory uncertainty fails with
`runner_state_invalid`; both return with no T1 write. Under the retained lock,
pending reconciliation precedes the same short writer that revalidates the
complete prepared basis and atomically records the ordinary target, one
resolution, and one attempt intent. There is no concurrent or crash window
containing a committed eligible target without its intent. Per Task target
generation the admitted cardinality is:

| Durable state | Resolution | Attempt | Cleanup event | Observation | Observation Reference/link |
|---|---:|---:|---:|---:|---:|
| no admitted attempt | 0 | 0 | 0 | 0 | 0 |
| pending intent | 1 | 1 | 0 | 0 | 0 |
| restart cleanup only | 1 | 1 | 1 | 0 | 0 |
| accepted terminal audit graph | 1 | 1 | 1 | 1 | exactly 1/1 |

Every column has a maximum of the shown value. An exact replay reuses the
matching immutable graph without another row; a conflicting digest, second
owner, duplicate, or cardinality overflow fails closed. Runner identifiers are
allocated by the parent from one caller token per record and do not encode a
path or result.

Ordinary admission validates the selected/newly written graph and its identity
closure. Pending reconciliation additionally checks the real project-wide
inventory, including orphan and foreign endpoint arms and terminal/cleanup
cardinality, without semantically revalidating every unrelated closed graph.
An older admitted generation remains eligible for required cleanup/audit after
ownership or target changes; only exact current evidence can satisfy a gate.
Explicit full audits retain complete graph validation.

After intent, a terminal observation is allowed only after all three accepted
process proofs (`process_zero`, `handles_closed`, and
`raw_output_discarded`) are true and lifecycle independently proves the exact
attempt and quarantine entries absent. An accepted process result maps its
`outcome`, nullable `reason`, `launch_state`, step summary, duration, and
bounded accounting one-to-one. A launched result uses observation
`route=runner`; a closed no-launch result uses `route=m21_fallback`.
`complete_plan=1` only for a launched `pass` with null reason, every planned
step completed in order, and no failed ordinal; every other admitted result is
zero. No new outcome or reason code is introduced.

A definite post-intent runtime admission failure is the closed
`blocked_prelaunch/runtime_unavailable/no_launch` result. A definite private-
tree, materialization, or request-construction failure is
`blocked_prelaunch/process_setup_failed/no_launch`, but only after exact tree
absence is proved. Both use `route=m21_fallback`. `cleanup_failed`, any false
process/privacy proof, or lifecycle uncertainty is not terminal evidence and
creates no observation.

The terminal transaction inserts the observation, its one Evidence Reference,
its one `runner_observation` link to the bound verification criterion, and the
one cleanup event atomically. The Reference uses only the existing sanitized
Runner observation source projection with
`machine_observed/verification_runner/1`; it stores no raw process material.
While the Runner still holds the project lock and the proven result in memory,
a native SQLite busy response before the write or after a confirmed rollback
allows it to retry saving the same four records, including when contention
prevents reading the database during terminal admission. After cleanup, the
terminal writer checks the current database binding atomically with the append.
Each retry rechecks the physical basis. Confirmed drift permits cleanup-only
closure. The terminal connection uses zero driver wait through commit so renewed
contention returns to the fresh-basis check. A captured change of Plan bytes or
Git identity establishes drift before further decoding or material checks.
Git confirming that the Plan is tracked or no longer ignored also establishes
drift, as does a verified mismatch in the installed release identity, core
inventory, or file digest.
Compare each resolved Git base, captured index fingerprint, stable Plan digest,
and decoded release identity with the admitted value as soon as that value is
available. Establishing a match still requires the complete physical checks.
An unavailable observation leaves the attempt pending. When Git is unavailable
before process entry, the service cleans the exact owned copy and leaves that
intent pending. The terminal save rules apply to ordinary and delegated
verification, including definite prelaunch outcomes.
Interruption or an uncertain commit leaves recovery to the durable attempt
record. Neither saving nor recovery launches the verification process again.
The terminal transaction itself creates no completion cycle or Bundle, never
creates a Verification Receipt, and advances no Evidence-projection generation.
For `gate_eligibility_version=0`—the only version schema v20 admits and a
permanently audit-only version when preserved under schema v21 or v22—the graph,
Reference, and link remain standalone audit history and are not published to
Evidence JSON. For a schema-v21/v22 `gate_eligibility_version=1` graph, only a later
exact-current qualifying Runner pass may become the completion basis. That
completion reuses the existing Reference and link as Bundle members and carries
the already-sanitized observation projection in Bundle v2 for Evidence JSON; it
creates no duplicate Reference or criterion link. The exact closed no-launch
fallback remains on the manual Receipt branch and contributes no Runner member;
every other terminal blocks completion.

Restart never relaunches a persisted attempt. Under the one Runner lock the
service may clean only the exact database-named known tree. When absence is
proved but the process result is unknown, it inserts only the cleanup event
with a null terminal-observation link. That cleanup-performing call creates no
new T1 and returns `runner_state_invalid` without maintenance because it cannot
claim the old result. The cleanup-only event closes only its original target
generation; it is not a permanent Runner block. A later independent target-set
call may admit a new generation after the complete cleanup-only predecessor,
zero actual pending attempts, and empty fixed inventory are proved. Here
`pending` means an attempt with neither an observation nor a cleanup event. A
foreign tree, more than one actual pending attempt, owner drift, or cleanup
uncertainty fails closed and leaves the intent pending for inspection. Target,
authority, or installed-implementation drift after intent similarly permits
only proved cleanup and a cleanup-only event; it creates no observation and
returns a tool-service error.

The fixed private root is
`<governed-project>/.taskgov/current/verification-runner`, with only the fixed
one-byte lock, `attempts`, and `quarantine` children. It is resolved by the
shared canonical state resolver and is created only for an admitted Runner
route; feature code never reconstructs it. Windows cleanup may clear only the
readonly attribute of a revalidated, singly linked owned file before retrying
its deletion. Reparse points, identity drift and failed attribute/deletion or
absence checks remain uncertain; no change to another linked object is allowed.
This mechanical cleanup establishes no unknown process result. The
[policy identity](#runner-policy-and-accounting) is separate from the
manifest-bound Runner implementation digest. Because the
process layer exposes no durable canonical runtime digest,
`runtime_digest` is always null in the resolution and sanitized Runner source
projection. The manifest-bound implementation digest and captured policy label
are the only durable execution-identity fields in this slice.

If storage, lifecycle, or terminal atomicity becomes uncertain after T1, the
already committed target and intent remain current and the command returns a
sanitized tool-service error without claiming Runner success. A separately
completed cleanup-only event also remains when exact absence was proved before
the error. This is the sole narrow Runner exception to the ordinary no-write-
on-command-failure rule: T1 is a completed existing target-set mutation with
its atomic Runner intent, cleanup-only is completed lifecycle closure, and the
failed phase is later. No automatic relaunch, fallback success, Receipt,
review, or completion claim is synthesized.
Target-set text and failure output remain byte-compatible. JSON success adds
only `verification_route` and `blocking_code` defined in this section.

Backup and recovery preserve the SQLite Runner graph and validate its exact
cardinality, ownership, digests, links, and schema-appropriate eligibility:
schema v20 admits only version `0`, while schemas v21 and v22 admit only the closed
version-`0` or version-`1` [tagged union](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol). The private attempt tree is
generated scratch state and is not copied into a managed database backup.
Viewer snapshot v4 validates the admitted tagged graph and any completed Bundle,
then discards Runner-only data; its UI and public field set do not change. A
version-`0` graph remains audit-only and cannot populate completion-cycle or
Bundle Runner pointers. A version-`1` graph follows only the shared schema-v21/v22
[completion protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol). The Runner service adds no further schema/DDL or
separate workflow action beyond the [current schema-v22 persistence contract](database-specification.md#current-schema-v22-persistence-contract).

This boundary governs trusted code; it does not claim hostile-code containment,
network isolation, LPAC/AppContainer confinement, or zero capability. Candidate
C, Candidate B-to-C comparison, Package-SID ACL qualification, ETW diagnosis,
claim-bound transfer/recovery, supervisor or trust-root layers, and diagnostic
fault matrices are not product prerequisites or completion gates and have no
active repository or OS-temporary implementation. The normal Skill workflow
uses the trusted-local opt-in branch of target setting. The explicit handoff
below uses the same target transaction, process guarantees and
[qualifying gate](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol).

### Delegated Integrated Verification

The offer reservation and native launch intent serialize with updates to
earlier effects of the same Task. A supported writer marks the affected
generation for reconciliation before it changes an effect. A mark failure
prevents that effect. Intent and outcome are recorded in short write scopes;
external processing, delivery and waits use the existing authorization and
pending operation records without holding the Task fence. Official database
restore invalidates recognition across the restored project before it
publishes the replacement. Read-only reports create no lock or marker.
Admission continues to reread its relevant source records in full.
Native history queries may be batched within one SQLite connection and one
unchanged read snapshot. Each reservation and authenticated T1 still reconciles
every relevant historical generation. Its final native check uses a fresh
snapshot, not facts retained from the earlier observation or another call.
This reduces duplicate SQL work; it does not omit settled generations or
authorize cross-call recognition from timestamps, dirty markers or prior results.

Both the standard reservation and authenticated launch intent reconcile earlier
operations for the Task and check the proposed generation for retained effects.
They observe the current Task, Plan and Git basis separately at each entry.
The same immutable offer may be presented again without a new attempt. An
explicit independent re-review keeps its separate same-snapshot authority.
For a changed-target request, advancing the base or refreshing the index is
insufficient when the staged paths, modes and objects describe the same change.
The full stage-0 paths, modes and objects also remain the same target material
when only HEAD advances, including when the new staged delta becomes empty.
This comparison also uses retained Manifests of proven manual Git snapshots.
Native manual completion and matching parent-managed preparation can prove
settlement of those snapshots. Their Runner origin retains its independent
evidence requirements.

When a failure notice was accepted for delivery and its receipt is pending,
the parent may reserve a changed target once the earlier verification has a
recorded failure, terminal cleanup, and no later effects. Parent-managed
preparation recovery also permits a changed target when its original review
answers match the native registrations, commit and completion have not
started, and all other operations are settled. Both reservation and Runner
admission check intervening generations as well as the immediately preceding
one. The check includes retained native and operational evidence for generations
without an offer. An unexplained effect prevents the exception. The historical
Runner rules below can establish an independently settled native capture for
an intervening generation with an unused offer or without an offer. The
capture must belong to the Task's authorized history and have no unexplained
later effects. Each intervening offer must have settled follow-up operations.
This includes continuation and finalization records even after its original
notice is received or rejected, or its review answers are ready for the parent.
An automatic recovery uses a separate journal for the same Runner attempt.
The intake checks the matching recovery and its issued reviewers independently
of the original notice. Each admitted Runner must have terminal cleanup, even
if delivery of its failure notice was received or rejected. After a verified
Git publication, a matching typed native completion for the same execution,
target and published commit settles the old effect even when automatic
completion never began. An issued answer
collection can have its own save or registration effect before finalization.
The intake checks the exact collection records for parent and worker review.
An uncertain publication or dispatch prevents reservation and admission until
the existing saved-original and native registration evidence settles it.
An original saved by the compatibility collector before the same reviewer's
turn completes leaves that operation unsettled. The saved original requires
confirmation that its own turn completed, even before registration starts.
An initial legacy submission can register without advancing the integrated
finalization journal. Any such registration must match the physically issued
originals and their sidecars, as well as the native registration for the same
basis. An independent Receipt does not establish an issued answer.
Retaining an initial Receipt during a later reassessment preserves its initial
origin. A retained or independently proven individual result alone does not
prove that an initial batch was registered.
A reserved output directory left by a failed publication or an issued
preparation ID still requires positive evidence of settlement. If the
preparation locator is absent, the original finalization intent, physical
Packet, historical basis and matching native and collection records can
establish the same preparation. An explicit rejected-answer replacement settles the retired dispatch when its
ready successor and registration are proven against the retained audit.
Managed wait creation, send and cleanup are checked for the retained
occurrences of the parent and Task, including ordinary waits without a
continuation. An issued direct wait can settle from its exact worker-stop,
send and timer evidence while the request still records it as started.
Successor admission also checks that the direct wait's original native
target, owner and placement match and that its generation precedes the
proposed generation, including when the parent and placement are unchanged.
An exact historical request closed by the managed timer deletion
can establish settlement before a worker was prepared. It must match the
original native capture and placement. No direct worker residue may remain.
A closed request without a controller can match its original target and
ownership generation in the same placement, including after a Task ownership
change and when no generation-specific offer was issued. After relocation,
settlement uses the retained wait record and its original native binding.
A retained controller must match that exact closed request. The direct
journal and its durable writer lease are issued before the timer can be armed
or a worker launched. Partial direct residue or an unmatched controller leaves
the effect unresolved. After explicit Setup relocation, a settled earlier
wait can use its recorded placement when the exact controller and direct record
match the old request and its native target, original ownership and placement
history agree. The current offer and Runner intent still use the current
placement and ownership. Historical wait settlement grants no host operation.
A registered continuation can retain
its prepared transition
after the Task-wide request history advances. Its original request, Packet
and settled effects establish readiness. A retired unsubmitted round can
contain unfilled slots when both original and sidecar are absent and the
transition, successor and native retirement agree. A registered continuation
can also supply the complete original inventory after an unsubmitted initial
slot. An initial original adopted into that registered continuation keeps its
proved association. For each remaining unused initial slot, the original and
sidecar must both be absent. Every saved
original, retained judgment and registration still requires its exact proof.
A retained judgment fills an issued slot only when its native Receipt
matches the physically issued original from the initial or an earlier
continuation round. The effective review judgments keep their existing gate
rules. A judgment without that original cannot fill a slot for successor
admission.
An approved legacy self-review original requires a native Receipt with the
exact approval, target, execution, reviewer and original digest. Tracking
invalidation can leave a frozen collected original available to historical
registration reconciliation. Current finalization reports retain their
existing readback rules.
When a collected original proves a recorded registration, its historical
source claim must agree with the native dispatch and Receipt for that original.
The exact native result can settle a missing source acknowledgement. A source
whose registration never started cannot establish that association.
A lost registration acknowledgement can settle from the same complete
ordered native batch and original identities without advancing the old
journal. An earlier reviewer failure can settle through a registered
continuation of that actual reviewer with an effective judgment. An
all-completed historical turn mismatch requires matching actual reviewer
judgments. Both cases use the ordinary review gate on the exact historical
basis and retain the earlier observations and blocker. An intervening
successful Git and Task completion also requires the validated native
completion cycle for that generation, execution and exact published commit,
including a verified ordinary Git publication.
A continuation fence can leave an
operation unsettled before its native round is recorded. A request for a new
changed target compares paths, modes and Git objects with the earlier staged
changes, including across different bases. An explicit same-target re-review
keeps its predecessor and historical settlement checks. The latest
native evidence is checked at the existing core write boundaries for the offer
reservation and the Runner intent. When the authenticated entry may publish a
missing Plan entry, it separately checks the same core evidence in a short write
reservation through the atomic Plan replacement. The original send and receipt
remain as recorded.
At each new effect boundary, the local Git observation is checked again
after the final native history check and before effect recording. The Git
commands that obtain the observation remain outside the short write boundary.
A confirmed change to the current Git target returns the existing target-change
response, rather than directing recovery of a settled earlier operation.
Unavailable observation and unresolved earlier effects retain their separate
existing responses.
A confirmed withdrawal of the review outputs' Git exclusion returns the
existing ignore refusal, including when detected by the final local check.
Both entries freshly observe the new output directory and exact output files,
including changes already present before authenticated intake begins. The
observation is confirmed before a claim, Plan publication or Runner intent.
It retains the first missing directory entry and its existing physical
parents, so an occupied destination or a replaced parent prevents the effect.
The reservation helper preserves that code and distinguishes confirmed
withdrawal from an unavailable Git observation in its sanitized public message.
This distinction applies from the first directory and exact-output checks,
including an abnormal Git exit or timeout, as well as the final confirmation.
A claim may already exist when an approved missing Plan is published. If the
original native Runner inspection then proves no launch intent was admitted,
the failure journal and same-parent response retain the confirmed ignore
refusal. They do not replace it with an unknown verification result. The Plan
publication and the absence of a Runner intent remain separate recorded facts.

When an unreceived review notification supplies the reason to advance, the
completed initial registration must identify the exact issued original
Receipts and a change request or blocking Finding. Its Git and Task completion
must be unstarted. A current send decision must identify those Receipt IDs.
A notification from a matched automatic recovery uses the same initial
registration and delivery checks.
When ordinary delegation or automatic recovery sends a non-repair attention
notice and delivery is accepted, the original review slots and downstream effects supply the
settlement proof even before the parent confirms receipt. Exact terminal
assignment, physical original or its confirmed absence, and native effects
still require their existing checks. The attention notice does not establish
registration or supply repair authority.
An unconfirmed attention delivery requires reconciliation until receipt or a
known rejection, an exact native completion, or a later valid decision
settles the delivery question.
The same delivery check applies to an unknown verification-result notification
even when no review preparation or finalization was issued. Recorded Runner
cleanup establishes termination independently of that notification's delivery.
An older accepted send with no proof field can use the exact initial native
registration without inferring the old message text. An explicit empty proof
or an unknown send requires matching receipt evidence if that send is relied
upon. A settled notice, a later valid notification decision, or an exact later
native completion with its required publication proof can settle the delivery
question for an earlier verification-failure or review notification. The actual registrations and subsequent continuation,
Git and completion effects still require their own proof. A later registered
PASS preserves the initial result and can settle the later round.
An unconfirmed later send alone does not supersede an earlier notification.

Historical Runner inspection preserves the original verification outcome.
Restart cleanup for the same native attempt can establish that processing
ended even when no terminal verification observation exists. A running
attempt, mismatched cleanup or an isolated integrated capture still needs
reconciliation. Inspection distinguishes an identified manual capture and an
unused generation from a missing original. A validated commit target belongs
to ordinary capture when its native Runner graph is retained. A valid manual
Packet does not erase those verified facts. Without a graph, a commit and a
snapshot both require independent proof that the capture used no Runner.
A caller attestation alone cannot distinguish pure manual capture from an
old fallback whose graph is missing. Manual Receipt and completion operations
remain available; the origin observation remains unresolved.
A normal manual preparation
has no automatic offer or outer finalization journal. Its original owner,
placement, Packet and captured target must match. The issued original roster,
initial registration and any manual continuation are reconciled by the existing
historical registration reader before either entry admits a new effect. A
completion Cycle, when present, must match its target and typed evidence; its
absence does not make independently proven manual operations unsettled. A
completed quality gate alone does not explain missing or unregistered originals.
The staged-material comparison continues to include proven manual
`git_snapshot` captures. It does not extend this comparison to all historical
manual commit targets.
If the same Task and
generation retain a native Verification Receipt with subject basis `1` or its
Verification Receipt Evidence Reference, a missing Manifest leaves the
observation unresolved. A legacy subject-basis-`0` Receipt could be recorded
without a Manifest and does not by itself establish missing capture. An earlier
Receipt in that form permits admission when the old capture and downstream
effects are independently absent. The proposed generation still requires its
own check for existing records. A recorded
`target_unavailable` or confirmed `handoff_ignore_required` refusal without an admission binding can establish that
the Runner did not start when the original ownership and placement match and
there is no native capture, dependent verification evidence, or preparation
evidence. The same checks apply to an automatic claim closed with
`runner_unavailable` after native inspection confirmed no admission.
A retained preparation or finalization intent for that generation contradicts
non-admission even if registration, commit and completion are all unstarted.
Only a later generation with changed material can proceed through the existing
reservation and launch checks. Presenting the original offer still returns its
recorded outcome. A transient availability reply alone proves nothing about
admission. Without native evidence, `target_changed` and `handoff_unavailable` remain unresolved because
the same failures can follow a lost admission acknowledgment. A parent-managed
snapshot preparation and its matching finalization intent can identify a
separate native attempt. With no Runner graph, manual capture requires the
published Packet to match either its authenticated manual preparation or the
paired preparation and finalization intent. A manual preparation has no
automatic offer or finalization journal. It must match the original owner,
placement, Manifest, Contract, criteria and physical Packet. A native
subject must also bind that preparation's execution, ownership
generation, parent and project placement to the original capture. A valid
manual Receipt or Packet issued after ownership changes remains usable for
manual review; it supplies no missing proof of the old Runner's origin.
When the original offer and native graph independently prove that origin,
a later valid manual Packet does not erase the confirmed attempt, outcome
or cleanup. The same separation applies to the other independently proved
Runner origins. Invalid Packet evidence remains a distinct refusal.
An explicit waiver must match the saved declaration and the Manifest must have
no verification criterion. Without a subject binding, that waiver establishes
ordinary manual capture rather than the original actor's identity.
A caller attestation must match a qualifying native Receipt and
Reference for the same capture. It establishes manual capture when the Task's
current native capture still points to the same subject-bound Manifest and has
Runner basis version `0`. Its original binding can be supplied by the manual
preparation or the matching parent-managed integrated preparation and
finalization intent. The older closed no-launch fallback could publish
the same caller attestation. When the retained records cannot distinguish it
from a manual capture, the observation is unresolved with reason
`historical_runner_record_missing`, independently of a manual completion Cycle.
The Cycle proves completion rather than the old Runner's origin or cleanup.
The unresolved observation preserves this reason for the admission caller and
the existing manual completion option; it authorizes no new Runner attempt.
A direct native Runner-addressable target with no verification criterion, subject or operational
preparation supplies independent evidence that no Runner was eligible for that
capture. A required-verification Runner-addressable capture without its origin evidence
remains unresolved even when it has no Preparation and has an exact completion
Cycle: a closed no-launch fallback can leave those same surviving records.
A Runner-backed Packet with a missing graph requires reconciliation for
every target kind, including a commit. An authenticated Packet's retained
Runner source is a missing-record hint, never proof of cleanup.
Native `diff_fingerprint` and `external_revision` captures are outside Runner
eligibility. Their validated kind and a genuinely unused offer can establish
ordinary capture independently of completion. A claimed offer remains
unresolved. Completion Cycle presence never changes these origin facts.
Reservation and authenticated launch withhold a new automatic attempt and
return that reason with the existing manual completion option. A historical
legacy registration that cannot establish original batch attribution returns
`legacy_batch_attribution_unproven` and the same option. Manual completion uses
current-target verification, required independent reviews, completion authority
and matching typed evidence under its existing gates.
Earlier
completed targets retain their validated typed evidence. An independently
settled, complete manual cycle from before schema 24 can have no execution
link after migration. Its historical evidence, absence of delegated effects and
exact surviving target records are required. This proves earlier settlement
only. Completion from schema 24 onward and delegated completion still require
the matching execution link. A Git completion
requires the corresponding Git proof. An automatic recovery with an exact
preparation, settled reviews, Git publication and native completion can be
settled after reopen while its completion report still awaits delivery evidence.
After a new owner formally reopens the Task, the admission reads the prior
completion execution's operational records under their historical parent and
project placement. It checks the new offer or Runner intent under the current
execution and owner.
When ownership advances, both entries also check the earlier ownership
records up to and including the proposed generation, across the same execution
or after an earlier execution ended without completion. An unchanged parent
chat can acquire a new ownership generation. Replay requires the same parent,
execution, ownership generation and project placement. They check
the Task-wide request journal even when its owner left no offer or
generation-specific journal. A matching earlier claim whose outcome is
unresolved requires reconciliation before either entry makes a new effect.
A historical wait must have evidence of the original target, owner and
placement and its effects must be settled. This read grants no access to a
different parent's host.
When a snapshot has a valid
Manifest, Reference and Runner graph without a bound subject, the graph can
establish the native attempt's Runner result and
cleanup. Older delegated writers could also save that form, so the writer's
identity and downstream effects require separate evidence. A migration marker or a subject-bound
snapshot keeps its requirement for matching original records. These captures
can use a generation reserved by a never-claimed offer whose historical owner
and placement match. If the capture has a Runner attempt, its ID must differ
from the reserved one. Claims and effects associated with the reserved attempt
still require reconciliation. Inspection starts no process, registers no
review, and makes no Git or Task completion change.
The same separation applies when a validated typed manual completion records
an independent non-snapshot target without a Runner or delegated preparation.
The unused offer retains its historical identity, and the actual target and
completion must satisfy their own native evidence checks.

Historical worker-review inspection observes each issued initial review slot
on the authenticated original placement. The issuance, actual reviewer,
first-turn assignment and terminal observation are separate from publication
and registration. A persisted terminal observation and a subsequent trusted
observation of the same assigned chat and first turn can each establish that
the turn ended. Both successor entries can obtain that subsequent observation
through the existing read-only host path before entering a Task write boundary.
When the host response is unavailable, the retained terminal evidence remains
eligible under the same assignment checks. After an authorized move, the host's recorded working
directory must still match the original binding. Missing issuance, an
unknown dispatch, an unrelated turn and a running turn leave the slot
unsettled. A target revision may invalidate active tracking while the
historical assignment and terminal facts remain available.
A dedicated reviewer may have one subsequent completed turn for a
registered supplement. Both successor entries require the original assigned
turn first, the same reviewer and preparation, and the supplement's exact
registered source turn with the original turn as its exclusive boundary.
The boundary must match even when the host is unavailable. A later round
may register an earlier supplement only through its consumed capture and
exact source Receipt. An unused earlier selection proves no supplement.
A returned history missing the registered turn, containing an unrelated,
unfinished or extra turn, or failing page validation leaves the slot
unsettled even when a terminal observation was saved.
An explicit report that the assigned reviewer has received no first message
contradicts an issued turn. An invalid returned working directory, a
truncated thread response or an active reviewer followed by a failed history
read also prevents settlement.
The registered submission must bind the direct supplement's exclusive
boundary and issued slot even before finalizer acknowledgement. A captured
supplement must match the frozen source metadata and its assigned slot
in the consuming batch, which can differ from its original slot. The
reviewers recorded for each integrated round must match the selected
reviewers in order, including a superseded source round.
This history check does not authorize an initial answer read from a chat
with multiple turns or replace an unanswered initial original.
A later confirmed contradiction or running state for the assignment leaves
the slot unsettled. A failed read for another slot or a subsequent reader
shutdown failure preserves an already confirmed observation. A slot for
which no new observation can be obtained can still use its saved terminal fact.
An accepted or received automatic recovery attention notice may retain its
original pending result after the assigned turn ends. Admission checks the
exact slot's terminal evidence and original state without updating the notice
or treating an unassigned pending slot as settled.
When an exactly assigned first turn is confirmed in progress or the matched
original Runner still awaits cleanup, reservation and authenticated admission
withhold new effects and return `reconciliation_required` with the existing
original-operation recovery direction. Contradictory or unavailable evidence
retains its existing denial or inability handling.

A validated migrated `legacy_current_done` partial Cycle is audit history.
An audit row on its own leaves an earlier generation with no operational
effect to settle. It supplies no Runner, completion or current-gate proof.
The same admission still checks any independently retained operations for
that generation. A complete Cycle keeps its existing evidence and execution
link requirements.

An ownership or execution change can leave an unclaimed offer for a generation
that is later captured, including when the same parent starts the new
execution. Admission preserves both records and checks the
unclaimed offer against its own historical ownership and placement. It does
not count that reservation as the other owner's operation. Claims, related
operational records and native effects still need independent settlement.
When more than one owner's operation remains for the generation, the shared
check withholds new effects.

Every saved slot is checked at its issued physical destination, including
siblings of a slot whose final readback failed after publication. Its bounded
bytes, digest and decoded payload must match the original saved record.
The issued Packet and all issued original paths share one Git ignore check
before reading and another after the last journal check. The bounded
directory observation covers those paths and the presence of their session
sidecar names through the last journal check. The worker issues and writes
no session sidecar. Historical inspection checks the sidecar name only for
physical presence. A present sidecar contradicts the slot's original
evidence. The reader also checks each retained file and its issued entry at
the end of the observation. A name or physical change, an interrupted observation,
or reuse of a physical file across slots requires a fresh observation
before reporting settlement. A confirmed Git ignore refusal is a separate
permission outcome.
An unpublished slot with a proven terminal turn can settle without an
answer when the original and session sidecar are both absent. A sidecar,
unexpected bytes, confirmed missing saved original, permission loss and
unavailable observation are distinct from an unpublished absence. A
publication intent or unknown publication may retain matching bytes while
its save remains unsettled. Inspection is read-only. Registration has its own
reconciliation.

If an older worker can still publish a preparation or issue an unassigned
review slot, return to the original operation before admitting a successor.
An exact completed cycle and its historical Git publication can settle the
previous execution's authority. A reopened Task uses its current ownership.
A delivery report for a completed operation does not supply repair authority.
Require the old repair notice proof only when the successor relies on it.
When the exact native completion and historical Git publication are already
confirmed, an unacknowledged completion dispatch can be settled by that proof.
An incomplete or mismatched cycle leaves the dispatch unsettled.

When the original worker reported a binding mismatch, a later terminal
observation and absent files leave that answer unsettled. A subsequently
recovered original can settle the slot when its saved record and physical
bytes match the same issued assignment and confirmed terminal turn.

Historical registration inspection checks native dispatches, their complete
entry and source inventories, and the Receipt, Evidence Reference and target
capture for each answer. Each entry must bind the dispatch's submission
digest. Inspection finds registration evidence independently of the
outer finalization phase. An ordinary Receipt is also evidence of a native
registration. It cannot establish the result of an issued slot without the
matching assignment and original. This includes an original worker answer
carried into a later continuation. A conflicting preparation, request or
target binding leaves the round unsettled and preserves independently verified
native Receipts. A historical Reference with a missing Receipt, an orphaned
dispatch entry or source, or a different slot's Receipt leaves the registration
unsettled. A confirmed inconsistency and an unavailable native read are
distinct outcomes. Either can leave individually verified Receipts visible,
including a healthy sibling of an orphaned Reference.
A native collected Receipt requires its validated handoff session binding.
An ordinary or legacy unbound Receipt can still establish its own native fact
under the original evidence rules.
For an exact completed cycle, independently validated additional standalone
positive judgments can explain individual Receipts even when the completion
gate selected other Receipts. The completed target's tier rules govern a
standalone self-review PASS and a Tier 0 not-required Receipt. Tier 2
self-review PASS still requires explicit approval. These Receipts do not
establish the provenance of an issued slot.

Parent-collected initial originals, including late and captured initial
sources, must match their issued physical original and native binding. The
initial batch must account for every issued worker or parent slot even when
only the authenticated physical issuance survives. The
same proof applies when a newer Git target invalidates tracking. A read-only
historical observation checks the saved source's registration phase, submission
and any acknowledged Receipt against the native dispatch even when tracking
has not expired. A saved dispatch with a lost acknowledgement can still match
an exact native Receipt. Current
collection and the existing finalization report still require valid tracking
for collected originals. A manual legacy initial round
can be established from its complete issued order and unique handoff
bindings, including when an integrated finalization journal still records
registration as not started. A later reassessment's typed prior Receipt
can prove that the registration preceded that round, including original
Receipts with an earlier verified insertion position. A historical legacy
fallback that required explicit approval must match the same approved native
Receipt, reviewer and original binding. If the available
evidence cannot exclude attribution to a competing continuation, the initial
round remains unresolved and the individual native Receipts remain visible.

The inspection preserves the initial registration outcome when a later
same-target continuation changes the effective judgment. It checks the
continuation identity, prior registration and reviewer selection, and follows
the native receipts at the round that registered them. The journal's original
locations must match the issued source locations in registration order. The
saved originals of selected continuation reviewers and captured reviewers from
earlier continuations must match their issued location, reviewer and digest for
either route, including when no outer finalization journal exists. A collected
dispatch containing late initial originals must follow the transport's selected,
captured and late-initial order, including the canonical reviewer order within
the latter groups. A noncaptured late initial reviewer cannot already have
been selected in the same or an earlier round, including a superseded round.
A selection after registration leaves the earlier registration intact. A
late legacy initial original must match its uniquely observed saved location,
reviewer and original digest for either registration route. An individually
registered pure legacy Receipt does not settle a manual continuation batch
whose full membership cannot be established. A confirmed missing original and an unavailable
read leave the registration unsettled for distinct reasons. This includes the
legacy initial Packet and the original bound to a rejection fence. An unreadable
directory entry or parent, an unavailable Git ignore observation, or a file
that disappears after the existence probe is an unavailable observation.
At the end of the group, the Git observation covers the Packet and every
physical original used by the historical read, including collected originals.
It also covers the physical sidecars used by that read, and the Packets and
originals read for a rejection fence. A confirmed Git exclusion failure is a
conflict.
A completed round must account for the slots of the authenticated initial
issuance even when its finalization journal is absent. Its retained Receipts
come from the effective unselected judgments at the registration boundary.
Only a distinct retained Receipt already matched to its issued original in an
earlier registration contributes to slot coverage, alongside this round's
verified originals. An unbound judgment may still be retained for the review
gate. If initial issuance or
coverage cannot be established, individually verified Receipts remain visible
and the round stays unsettled.
An initial original registered in a continuation belongs to that continuation's
batch. Its registration does not establish a separate initial registration.
Manual-review settlement consumes this complete registration observation rather
than requiring the initial batch to have registered. An initial `not_started`
round with no Receipts can coexist with a recorded continuation that proves
complete issued-slot coverage. An initial original adopted into a verified
continuation retains that registration without creating an initial registration.
The original Packet and paired absence of each remaining initial result and
session sidecar must still be confirmed. A proven replacement also settles its
retired initial round. Saved but unregistered
initial results, half pairs, unproven batch attribution and unavailable reads
remain unsettled. The observation retains the original round states and native
Receipts; it does not infer Runner origin, completion or permission for an effect.
A replacement of a rejected dispatch can settle when the immediately
succeeding fence matches the native continuation and observed originals,
the old effect remains absent and the successor's registration is established.
When both finalization rounds are present, the successor's replacement marker
must name the prior dispatching round. For a prior round that never dispatched,
the successor has no marker. Missing journal records can be recovered through
independent native and source proof.
The fence covers all unregistered sources, including every healthy native
capture. When successive replacements carry the same healthy source, its
old registration tuple is archived by the replacement that ultimately
registered it. Replaced intermediate rounds have no registered Receipt IDs.
If preparation is missing, an initial finalization journal qualifies only
with its matching historical owner, target and Manifest and with every
original validated in issued path order. The existing writers own
continuation, acknowledgement of lost registration responses, and replay.

The standard integrated entry accepts the exact staged snapshot and one commit
subject. It requires project Runner trust, an eligible exact Task Plan or a
current [approved procedure](task-operation-specification.md#approved-verification-procedure),
an attached branch at the Git root, enabled review waiting and
collection, and an admitted Desktop host connection. The shell binds the project,
Task owner and execution, proposed generation, fingerprint, base, branch, Plan
and Runner, review slots and subject. It records only a pending offer and
`parent_may_end=false`. No target or Runner intent is implied by stdout.

Both entries check that the automatic route, review waiting and answer
collection are still permitted after observing the earlier operations and
confirming their local material. Authenticated admission also confirms the
current Plan again after the final native-history and Git checks. It expects
the original Plan before a claim or publication and the published Plan at T1
if the worker added the missing entry.
Reservation checks before publishing a new offer. Authenticated admission
checks before the first new claim, Plan publication or Runner launch intent.
If permission was withdrawn, that boundary writes none of those effects.
New reservation holds the existing project Plan lock before taking the short
Task lock, confirms the observed Plan and trust after the prior effects and
local Git checks, and retains the lock through publication of the offer.

Finalization reserves subjects for target generations 1 through 9,007,199,254,740,991
inclusive, the integer range supported by the wait binding. Re-presenting an
unchanged offer at that maximum recovers its original attempt. A proposed
generation outside this range returns `finalization_generation_out_of_range`
before either the subject or the offer is written.

The entry reuses an exact existing Task Plan whose steps agree with any current
approved procedure. With an enabled local Plan and
no entry for this Task, the shell binds the current Plan source and the proposed
complete Plan bytes derived from the saved procedure without writing the file.
A pending offer to reuse an existing entry cannot recreate it after an explicit
detach. The authenticated
worker rechecks the Task authority, staged target and Plan source under its
Runner lock and the existing project state lock. Setup trust writes and explicit
Plan or verification-authority edits use the same project state lock. The
worker retains the current Plan format, publishes through the same physical
publisher, and records the Runner launch intent before releasing that project
lock. A replay uses the same entry and retained
attempt. Disabled trust, a conflicting entry, or a missing approved procedure
stops the automatic route; `verification_procedure_required` identifies the
last case. `plan_version_incompatible` identifies a procedure that the current
Plan format cannot encode. Manual verification and completion use their existing gates when
the Task lacks a Plan, with no publication of a Plan.

A native manual Git snapshot records its capture-time non-Runner origin with
the immutable [Manifest reference](database-specification.md#integrated-subject-reference).
After a verification-procedure edit invalidates the target, both reservation
and authenticated Runner admission validate that old reference and its native
capture. A bare, unissued manual capture with no verification Receipt, review,
continuation or completion effect may become the first automatic verification
of the same material. It does not require an explicit independent re-review.
Existing manual preparations and completed work retain their material and
settlement checks. Actual Runner records take precedence over manual-origin
proof; pending execution or cleanup and unknown legacy origin remain held.
No old capture is upgraded from missing Runner records or a command name.

A trusted PostToolUse hook joins a bounded call selector to the authenticated
parent and exact successful shell command in its current public turn. The hook
checks the command's execution ID, completion, zero exit status and project
working directory. It accepts evidence from the first item page or a bounded
continuation of that same turn, then confirms that the turn is still active if
it continued to an older item page. Missing, invalid or mismatched history
cannot authorize admission. Only the
worker that durably binds that turn, target and original Runner attempt confirms
`parent_may_end=true`. The parent makes no MCP call and need not transfer the
selectors. Re-presenting the unchanged entry reconciles the original attempt
without restarting it. A lost response leaves the effect unconfirmed. The old
explicit delegation command and MCP tool admit no effects. A missing Plan,
permission or host prerequisite never launches the old automatic route.
The public chat metadata may additionally contain optional `model` and
`reasoningEffort`, each a bounded string or null. These are configuration
metadata, not proof of the actual reviewer-turn model or effort. Their presence
does not relax exact parent, turn or command matching or admit other unknown
fields.

After a settled integrated review, the parent can explicitly request new
independent reviewers for the same staged snapshot. On the standard
`target` action, `--rereview-of-generation N` identifies the preceding review.
Use a fresh ignored directory. The entry and Runner intake require the same
parent, execution, project binding, contract, branch, base and fingerprint,
the prior registered originals, settled effects, and unstarted Git commit
and Task completion. An authenticated initial `resume` supplies its result
from the matched recovery journal for the original attempt and preparation.
An original failure notification with a recorded send still needs its own
known settlement. Starting recovery suppresses any as yet unissued failure
notification and preserves all recorded send and receipt evidence.
If the worker's attention notification was received and later collection
settled all original reviewers, authenticated resume of the initial
finalization may also supply the registered result. It confirms the ended
reviewer observations, original preparation and exact native batch. It uses
the existing registration and effect checks without a worker-authored
finalization outcome for that attention notification.
For a same-generation continuation, the exact latest round must be registered.
An authenticated continuation `resume` can register and report that round in
the original invocation without creating a host notification. The entry and
Runner intake confirm that no wait was issued for that round or prove closure
and settled effects of the bound wait. The wait's receipt never substitutes
for the exact registered originals. Before replacing the target, the native
Runner writer rechecks the selected continuation history, registration and
any required prior-notice core evidence in the same transaction as its
launch intent. The new offer reserves generation N+1.
Re-presenting an exact settled request after a newer generation advances
returns its original attempt without starting a worker effect. The entry
checks the original arguments, placement, authority and staged basis before
applying the generation rule for new offers. Original and authenticated
initial recovery journals keep that identity even when a continuation has
its own current result. A current staged replay checks the saved base, branch
and staged fingerprint in both the shell and authenticated hook. The same
check applies after a received attention notification and later parent
registration, with or without a continuation.
An already published revision requires the existing exact Git publication
check, including when the retained manual publication differs from the
candidate. A completed intent also checks the native completion revision and
release of the original execution. Re-presentation does not attach
the continuation result to the original attempt. It returns the original round's registered Receipt
IDs only after observing the physical originals and that exact saved batch
in core. This also applies to an older generation with no continuation.
The saved preparation and initial intent can identify an authenticated
recovery when its Packet is missing, including on the current initial round.
The Packet remains required to confirm the registered originals, qualify
that recovery for a new request, or execute a finalization effect.
The historical read may observe a saved collected original after tracking
is invalidated. It matches the exact source registration and complete native
dispatch, including a dispatch with a lost source acknowledgement.
Unconfirmed registration remains separate from the original attempt and
transport observation. Confirmed historical IDs supply the existing related
Receipt and Finding projection for that original round. Re-presentation still requires the current project
binding, Contract, parent, execution and ownership generation, or the
retained authority of the exact completed intent.
A reconciliation call that cannot continue or confirm publication must return
`parent_may_end=false`. The MCP service also returns this field on refusals
before worker admission, including when policy or project binding prevents
reconciliation. Before granting the parent permission to end, the service
checks that it is still running with the matching deployment, enabled policy
and original project binding. This check follows the parent read and any
material checks, including when presenting a saved acceptance or preparation.
If authority changes, the original attempt and preparation remain available
for recovery.
If the worker cannot establish the merge state before starting the Runner,
it withholds admission and reports `target_unavailable` so the parent can
recheck the Git target for the original offer.
This reason also survives the final external reobservation after a local
Git-input change, including when an approved missing Plan was already saved.
Only a confirmed pending merge establishes a target change on that check.
If the staged target changes before the target transaction commits, the
original offer remains reserved for that generation. Starting different work
requires explicitly selecting a new target through the existing target workflow.
Once that selection consumes the reserved generation, the never-claimed offer
cannot be re-presented as a new offer for its old directory. A subsequent
generation may use a new delegated offer in a fresh directory. An unresolved
claim still requires reconciliation of the original attempt.
The preparation helper reports `handoff_directory_reserved` when an earlier
offer for the same parent and Task reserved the requested name for a different
attempt. An explicit selector of the current generation requests a new attempt,
so it reports the reservation even when the name belongs to an older
generation. The reservation remains effective across generations without offers,
including when the review directory was never created. Alternate names for the same physical
Windows destination also collide. A case-sensitive Windows parent and POSIX
preserve case distinctions. Recovering an old offer still requires its saved
directory spelling and exact binding. An authenticated Runner admission
that observes the collision checks the original Git branch, merge state and
staged snapshot under the existing locks before reporting the collision or
claiming its offer.
The parent can reconcile the original offer or choose a different, authorized
unused directory for new work. Actual Git mismatches keep their target reason.
The worker rechecks its loaded code against the deployment at admission,
immediately before each native verification process is created, and before
delivering effects. If the launch check cannot confirm a match, the worker
does not create that process or start reviewers. The existing
no-launch observation applies when its physical verification basis is still
provable. Reconnect the matching service and reconcile the original offer and
attempt. Reconciliation does not start a replacement Runner or infer a PASS.
The [managed package publication](release-install.md#managed-package-publication)
and the final comparison through native process creation use the same
project-local lock. Each process creation uses one verified read of the release
core to establish both the loaded MCP source and schema match and the saved
Runner implementation match. An incomplete publication, unavailable lock or unknown
comparison prevents creation. A publication completed first prevents the old
service from launching. A creation admitted first uses the compared deployment
through process creation. Publication may proceed while that process runs.

An exact-current native Runner PASS publishes one bound integrated preparation
with the validated Packet, named reviewer requests and result paths. A ready
response identifies it by `preparation_id`. Before returning ready, both fresh
publication and recovery verify that the original branch and staged snapshot
still match and that no merge is pending. If the worker confirms that the
review target changed before publication starts, its failure notice directs
the parent to reconcile the original target. This includes a detached HEAD
at the same commit or a newly observed intent-to-add entry in the index.
If Git cannot be read while reconciling an accepted attempt, the worker keeps
that attempt and its publication state. This includes Git checks on the local
Runner Plan and on the ignored paths for review materials. If a destination
check times out before publication, the worker can retry the original
publication once Git confirms those paths are eligible. During recovery it
uses the original Packet and preparation ID. It retries the
comparison for ten minutes from the first unavailable observation. Temporary
journal contention preserves that deadline for the same attempt and phase.
A successful comparison can continue the original publication. If Git is
still unreadable at or after the deadline once the journal can be checked,
the worker hands recovery back to the original parent through its single
authorized notice when that parent is eligible for delivery. The parent
restores Git access and reconciles the original
Runner result and any existing publication before using the selected
preparation-recovery route. This handoff preserves the native verification
result. Unconfirmed delivery authority never permits a send. The verification
stage ends at publication. An offer that separately selects
[worker-launched initial reviews](review-completion-specification.md#worker-launched-initial-reviews)
then uses the issued preparation under that review contract. If an originally
automatic offer recovers a missing preparation through the authenticated resume
entry, its worker uses the same Runner attempt, Packet and preparation ID to
return to that review and completion route. A consumed Runner attempt is
never launched again. Registration, commit and completion retain their own
authorization and evidence gates.
An interrupted publication is reconciled
against its original intent, files and current preparation binding before it
can be called ready. A temporary lock that rolls back a journal write preserves
the Runner outcome. While authorized, the worker resumes from the recorded
phase after contention clears.

A matching native PASS and an outdated Packet preparation binding produce
`preparation_stale`. The original verification remains recorded and the parent
reconciles any published materials. Packet preparation still requires the
complete current public Task and Contract binding, including a priority edit.
The worker never substitutes a new binding or overwrites an issued Packet.

If the shared gate proves that the Runner could not launch and permits a manual
Verification Receipt, the parent receives the bounded startup reason and the
manual verification option for this target. The worker records no manual Receipt.
On verification failure, target drift or an unknown outcome the service starts
zero reviews and reports the bounded reason and needed action to the original
parent. A failure already known when the parent calls is returned directly.
The worker waits for that parent to become idle after a completed, failed or
interrupted turn. Under the parent dispatch lease it reads the turn again,
checks that the service is still active and authorized for this project, and
records its one send intent against the matching turn before delivery.
A fixed failure before preparation uses the saved failed stage, original
offer and parent. It requires no Packet, reviewer files or round that the
worker never issued. The worker rechecks shutdown and any applicable monotonic
deadline immediately before transport. Reaching the deadline or stopping
after reserving delivery leaves the intent consumed and starts no send.
Accepted
transport, rejected transport and an uncertain response are distinct. Only the matching public
structured receipt in a subsequent turn of that same parent confirms receipt.
Interruption after the send intent permits exact fixed-notice receipt
reconciliation without a second send. Variable results use the
[review notice receipt rules](review-completion-specification.md#structured-parent-notification-receipt).
An unobserved receipt remains unconfirmed. No timer, reviewer
identity or recipient is supplied by the caller.

Before dispatch, a transient parent-read failure with confirmed helper
termination leaves the worker responsible for observing that parent and
rechecking delivery eligibility. Re-presenting the offer reports its saved
transport outcome and any matching receipt separately from effects of the
current invocation. An accepted transport alone never confirms receipt.

<a id="automatic-completion-cutover-criteria"></a>

### Automatic Completion Cutover Criteria

These are conditional comparisons for the [redesign baseline](automatic-completion-redesign-plan.md#baseline).
The [current entry](#delegated-integrated-verification) and
[finalization](review-completion-specification.md#integrated-review-finalization)
remain in force through verification of the cutover candidate. The numbers
below identify the [units responsible for testing each change](automatic-completion-redesign-plan.md#sequence).

**Keep as controls.** One standard request with a single passing step and two
independent passes launches one verification process and two reviewers. It
registers one batch, publishes once and completes once. Re-presenting the
same request at its original destination adds none of those effects.
Failed verification starts no reviews. Manual operation retains its
[evidence paths](#selecting-a-new-verification). Unresolved low findings still return automatic
completion to the parent even where manual completion can proceed.
Keep current eligibility, identity, cleanup, output and privacy limits.

| Input | Current expectation | Candidate expectation and reason |
|---|---|---|
| Changed target after settled reviews | Both reservation and authenticated launch can reopen old originals and inspect previous reviewer turns. | 3, 4, 8 check current authority and conflicts at both entries. Validate reviewers and supplements where answers are collected, continued and registered. A settled reviewer's availability must not determine new verification. |
| Confirmed rollback before capture or a terminal nonzero exit before reviews | Replaying the original offer cannot restart it. A different destination alone does not establish changed material. | 2, 3 allow a fresh request for the same material once execution and cleanup are settled, with no conflict or pending answer obligation. A rolled-back capture can reuse the proposed generation. A committed launch cannot be repeated in its generation. |
| Valid answers awaiting registration | The current historical checks can release a changed successor after the saved originals are confirmed even without a registered batch. | 2, 4 retain the pending obligation until registration or [approved termination](review-completion-specification.md#disposition-of-pending-answers). Preserve known findings in either case. Unresolved effects still hold the request. |
| Independent review of unchanged work | A new independent round uses the explicit generation selector and checks prior settlement. | 3–5 apply the [same restart checks](review-completion-specification.md#reviewing-unchanged-work) before and after publication, including an unable verdict without findings. Verify and review afresh. A supplement stays in its original generation. |
| Failure or interrupted operation | A short reason can leave the failing test or the stage of a failed save unknown. Existing recovery checks can reconcile effects. | 2–6 report established facts, unknown fields and retry eligibility from the first attempt. Hold uncertain launch, cleanup, registration, publication or completion until reconciled. Do not infer a cause from a refusal code or repeat an uncertain effect. |
| Progress cannot be observed | The ten-minute Git comparison deadline concerns Packet publication. The separate review wait has its own timer. | 3, 6 return control when neither progress nor liveness can be confirmed for ten minutes. Confirmed failure is reported immediately. The handoff withdraws execution authority and reserves the original notice together. Elapsed time alone proves no failure and grants no retry. |
| Notification without a confirmed receipt | Some changed successors can proceed after a recorded send. Current repair and re-review paths can require prior settlement. | 3, 6 separate business effects from delivery. Missing acknowledgement alone cannot block a new request. Never resend an uncertain send. A late result after handoff cannot authorize the next stage or a second notice. |

**Legacy only.** Retain old reservations, reviewer observations, follow-up
notices and original answers for [migration and restore](automatic-completion-redesign-plan.md#migration),
audit and explicitly selected original work. Remove their task-wide discovery
and new legacy progress writes from normal intake at activation. Current
ownership, unresolved findings, outstanding operations and evidence for the
selected target still apply. Use the [comparison procedure](runner-execution-design.md#automatic-completion-comparison)
to distinguish removed historical work from these required checks.

## Conditional Runner Selection And Execution

Only the [R1–R4 candidate](automatic-completion-redesign-plan.md#runner-redesign)
uses this contract. The current Runner verifies the replacement through
[unit 08](automatic-completion-redesign-plan.md#activation). None of the
candidate sections enables a command, changes trust or migrates a project.

### Selecting a new verification

Use one decision for manual target setting and authenticated automatic
capture. Inputs are the [project grant](setup-state-specification.md#conditional-runner-choice),
the [Task procedure and binding](task-operation-specification.md#conditional-procedure-approval),
current execution authority, target and outstanding obligations. A caller's
request to use automation cannot stand in for any of them. Preserve the
records-only restriction, existing target kinds and trusted-local checks.

For required verification on an otherwise admissible new target, apply the
first matching row. Receipt means the existing manual full-coverage path.
Hold means no capture or launch from that request. These rules also govern
direct entry and retries. They never reclassify a recorded attempt.

Both Runner actions in the table require eligible Git material. Manual capture
accepts all [four target kinds](review-completion-specification.md#reviewing-unchanged-work).
Apply Hold first. A definite Runner-only incompatibility such as an
unsupported tree entry preserves ordinary manual capture, including
records-only capture, with no Runner rows. Uncertain, stale and over-limit
material still blocks. Automatic entry has no manual fallback.
For `external_revision` and `diff_fingerprint` preserve Hold decisions.
Otherwise use Receipt even when Selected. These opaque targets never
bind or launch Runner. Automatic entry accepts only a staged snapshot
or a [confirmed publication for this Task](review-completion-specification.md#reviewing-a-published-commit).

| Case | Condition | Manual | Automatic |
|---|---|---|---|
| Unknown | Broken or ambiguous required state, uncertain permission, [unresolved conflicting work](#restarting-verification) or missing evidence required for this decision | Hold | Hold |
| Inactive | Runner OFF or never selected, with intact state | Receipt | Hold |
| Invalidated | Enabled, previously selected procedure or basis changed without reselection or detach | Hold | Hold |
| Stale | Enabled, active binding stale or inconsistent with procedure | Hold | Hold |
| Legacy | Enabled, selected legacy procedure awaits approval under new limits | Hold | Hold |
| Absent | Enabled, unbound without a current approved procedure | Receipt | Hold |
| Initial | Enabled, unbound with current approval | Receipt | Bind and run |
| Selected | Enabled, current approval and matching binding | Run | Run |

Explicit reselection with current approval leads to Selected. Explicit
detach leads to Initial with a current approval or Absent without one.
Only a fresh authenticated request in Initial may bind automatically.
OFF leaves an invalidation intact for the next ON. A pending legacy
approval without a binding leaves manual Receipt selection intact. A
confirmed OFF does not repair damaged records or grant the right to
replace an unfinished request. A waiver and an unspecified expectation
retain their separate eligibility rules. No new manual override is available.

Reservation fixes the proposed action, approval, selection and authorization
versions without performing that action. Only fresh authenticated capture
may establish the initial binding in the same transaction as the target,
intent and attempt link. Record the resulting binding for this run. Ignore
neither a withdrawal nor a detach followed by reattachment of the same
bytes. Re-presentation of the original call can only report its disposition.
A later explicit request needs all ordinary admission and closure checks.

### Restarting verification

Apply the same [restart conditions](automatic-completion-redesign-plan.md#restart)
to manual and automatic requests. The working LLM chooses whether to
inspect, continue, withdraw or start afresh within its authority. Taskgov
checks permissions, conflicts and evidence. Withdrawal stops new issues
under the old authority. Use late results only to reconcile, preserve or
clean up the original work. A replay issues nothing. Continuation covers
only authorized, unstarted work. Use the existing reopen flow after completion.

An unknown verdict stays unknown. It supplies neither a PASS nor a
manual exception. Distinguish a valid [cleanup-only record](#parent-service-and-audit-graph)
from a missing or contradictory required record. The following cases
assume an unknown prior verdict and intact required records. Select means
that after [closure](automatic-completion-redesign-plan.md#closure) an
explicit new request proceeds to [ordinary selection](#selecting-a-new-verification),
including for unchanged material. Hold applies only to conflicting work.

| Old execution right | Process | Cleanup | Downstream effects | Fresh request |
|---|---|---|---|---|
| Expired | Never started | Unnecessary | Unissued | Select |
| Expired | Stopped | Complete | Settled | Select |
| Expired | Stopped | Complete | Only notification receipt unknown | Select |
| Unconfirmed | Never started | Unnecessary | Unissued | Hold |
| Expired | Launch unknown | Complete | Unissued | Hold |
| Expired | Exit unknown | Complete | Unissued | Hold |
| Expired | Stopped | Unconfirmed | Unissued | Hold |
| Expired | Stopped | Complete | Review send, registration, publication or completion unresolved | Hold |

Require proof that the old right has expired, the process never
started or has stopped, cleanup is unnecessary or complete, and
downstream work was never issued or is settled. Retain pending answers
and reconcile issued effects with their owners. Missing notice receipt
alone has no bearing on settlement. Never resend an uncertain notice.
Only a proved unissued, conflict-free reservation permits
[atomic replacement](automatic-completion-redesign-plan.md#request)
on explicit instruction. A new run cannot repeat a committed launch
in its original generation.

For [re-review of unchanged work](review-completion-specification.md#reviewing-unchanged-work)
check the preceding request, last captured generation, answer disposition
and any publication separately. Verify all expected registrations even
after a change of owner. At reservation and authenticated
launch require the same predecessor, material and renewed authorization
with unchanged current authority, counter and [selection](#selecting-a-new-verification).
Use those checks at manual capture and before dispatch too. The selector
can precede the counter after one or more invalidations. Earlier approval
cannot authorize a changed procedure. Verify the fresh capture according
to its kind. Only a snapshot uses the staged index. Use the exact fixed
target for the Review Packet. Automatic dispatch requires a current
Runner PASS bound to this request and its actual capture. A matching
commit or a missing subject cannot select the automatic route.

### Run limits and results

Execute the one [resolved procedure](runner-plan-authoring-specification.md#conditional-runner-input)
in order. Test the actual command after inserting private paths, bootstrap
arguments and quoting. Retain the Windows limit of 24,576 UTF-16 units and
the native argument and environment constraints on each OS. Remove the
separate 64-argument and Windows 76-element ceilings. Never drop, rewrite
or split arguments to fit. Keep the existing memory, simultaneous process,
output, containment and cleanup requirements.

Keep the [existing executable check](#eligibility-plan-and-materialization)
once per process request before launch. Use that fixed Python executable
for all its steps. If it cannot be verified before any launch, retain
`blocked_prelaunch/runtime_unavailable/no_launch` only with proof of
non-execution and cleanup. A setup failure can also precede observation.
An earlier launch or uncertainty precludes either no-launch exception.
The executable is local to this request. Subsequent requests perform
their own check. Apply the [evidence rules](evidence-specification.md#conditional-runner-provenance)
to all recorded results.

- Allow 1,800 seconds of cumulative elapsed execution per run. Charge all
  running steps to the same budget, including waits for their descendants.
  At exhaustion stop managed execution, withhold later steps and record
  verification incomplete. If exit is still unconfirmed at the deadline,
  report timeout even when the exit check fails. Preserve an earlier
  established failure. No extension or automatic restart.
- Independently enforce 1,800 CPU seconds per Windows step Job (aggregate
  user time) or per Linux/macOS process (user plus system, soft limit
  1,800 and hard limit 1,801 seconds). Parallel work can hit CPU exhaustion
  first. Keep the existing measurement scopes and nullability. A measured
  total alone cannot establish a per-process violation.
- Distinguish a confirmed CPU limit, elapsed timeout, failing test and
  uncertain termination. None qualifies for PASS. Always attempt bounded
  cleanup and preserve unresolved obligations. If cleanup is unconfirmed,
  report any already established failure with `reconcile_cleanup` and
  withhold terminal evidence. A later output drain failure preserves
  a confirmed resource limit. Never infer a test failure
  from a timeout. [Completion](review-completion-specification.md#conditional-verification-decision)
  and review consume the same decision.

Use the existing command result to expose the current project choice,
availability of verification, review and completion, the first relevant
obstruction and permitted next action. Report unavailable or unknown
dependencies without probing the host in the ordinary path. Inspection
never grants authority. A timeout report identifies the 30-minute limit,
completed, stopped and unstarted steps and cleanup to the extent proved.
Reuse the same result for the original parent notice, including unknowns.
Neither review waiting nor the ten-minute loss-of-liveness handoff resets
or replaces the execution budget.

The isolated target-set response carries `runner_guidance` in JSON and the
same facts in text. `runner` is `on`, `off`, `undecided` or `unknown`.
`verification`, `review` and `completion` describe managed availability as
`available`, `unavailable` or `unknown`. Follow `reason` and `next_action`
for the first unresolved operation. For example, a manual Receipt remains
possible when managed verification is unavailable on a Receipt route.
Only a measured timeout includes `timeout` with `limit_seconds`, one-based
`completed`, `stopped` and `unstarted` step numbers, and `cleanup`.
Unknown lists are null. An empty list confirms that no step belongs to
that group. Do not infer process termination from a missing terminal.
Report the latest observed permission, including a locked recheck,
independently of the original execution record. Use unknown if the
permission could not be established.
Include guidance for a waiver, an unspecified expectation, a refused
execution right and a failed reservation or capture without adding a
permission probe. Report the first established obstruction, including
lock contention during selection, stale material or a definite refusal
before launch. Distinguish unavailable target reads from proven drift.
If Git cannot read the target, including a changed blob, report
`target_unavailable` on both routes. This includes an incomplete Git
process observation even if parsing also failed, a missing blob and
failure to read a previously resolved commit or the implicit staged HEAD.
Keep rejection of a caller's initial revision distinct, even when the
caller explicitly names HEAD. Report malformed records from
a completed Git read as `invalid_review_evidence` on both routes,
including on recheck. This includes contradictory change records
and a successful lookup returning an invalid ID or multiple IDs.
This also applies to invalid index modes and null or wrong-width object
IDs in any index stage, sparse directory, commit, tree or parent.
An invalid header remains malformed even when the record exceeds
the path reader's buffer. Such records cannot establish drift or
justify cleanup-only closure. A valid
unmerged entry or a confirmed intent-to-add still establishes a change.
Treat a stored commit and a snapshot's selected successor as resolved
identities on every read. A verified parent or tree mismatch proves drift.
During selection and locked capture, if a settled Runner result no
longer matches the current basis, keep it on hold and report `target_stale`
with `inspect_saved_target`. Report the same reason and action if a
changed basis first blocks terminal storage after a successful run.
Pending work alone cannot prove drift.
An unreadable deployment directory prevents Runner admission.
Include guidance from the initial authority read and commit resolution. When
Packet preparation fails, report review and completion as unavailable
and retain the saved verification result and any earlier obstruction.
A denied execution right blocks manual fallback even if native setup
fails before the first step is offered. A waiver satisfies the
manual verification prerequisite only. The normal CLI continues to use
the current response until cutover.
