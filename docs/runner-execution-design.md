# Runner Execution Implementation Design

This document owns the trusted-local Runner module registry, target/Plan,
process, cleanup, and parent-service structure delegated by the
[implementation design](design.md#trusted-local-runner-architecture), for the
behavior in the [Runner execution specification](runner-execution-specification.md).
The [Runner Plan authoring/control design](runner-plan-authoring-design.md)
remains separate. Shared [runtime ownership](design.md#runtime-module-boundaries),
[CLI/serialization](design.md#public-cli-and-serialization),
[connection/transaction](design.md#journal-and-connection-rules),
[schema-v21 Runner gate basis](database-design.md#schema-v21-runner-gate-basis-design),
[current schema-v22 integration](review-completion-design.md#current-schema-v22-manual-receipt-arm-and-bundle-integration),
[post-commit coordination](setup-state-design.md#post-commit-coordinator),
[privacy/failure](design.md#privacy-safety-and-failure-boundaries), and
[global validation/test design](design.md#validation-and-test-design) retain
their existing owners, routed by the [authority index](authority.md).

<a id="trusted-local-runner-architecture"></a>

## Trusted-Local Runner Architecture

This is the current explicit-opt-in adapter architecture for a repository the
user already trusts. Eligibility remains deny-by-default and
binds the current Task, Contract, verification criterion, exact target, and a
project-owned fixed plan. Untrusted, external, unsupported, or visual-only
targets route to manual Verification Receipt handling without starting a process.
A launch uses an absolute executable, literal argv, `shell=false`, no
PATH lookup, a closed credential-excluding environment, and an exact private
materialization. The target working tree is never the execution root and
receives no copy-back.

The `value_model` is dependency-pure and legacy-stable. It preserves the opaque
Runner-policy seal and closed compatible record shapes and uses caller-token
identifiers. No legacy storage, Evidence provider/policy, or fixed-policy shim
remains an active consumer.

### Closed Runner-Slice Module Registry

The table is the complete Runner-slice layer registry. `Allowed Runner-layer
imports` names the only forward edges between these layer identifiers;
imports within one row are same-layer. Standard-library imports and existing
shared primitives outside this exact module set transfer no listed ownership
and may not import back into a higher Runner layer. Because `cli.py` is shared
by all public leaves, its unrelated pre-existing imports are outside the
Runner route; its Runner dispatch has only the `cli -> service` edge.

| Layer id | Exact owned modules | Sole Runner responsibility | Allowed Runner-layer imports | Forbidden responsibility or reverse edge | Current boundary |
|---|---|---|---|---|---|
| `cli` | `cli.py` | Parse and format the existing public surface and dispatch the Runner route to the parent service. | `service` | No Runner eligibility, authority, persistence, process, native, or cleanup decision; no Runner dispatch to `process_adapter` or `os_adapter`. | Direct process/native CLI branches are physically absent. |
| `service` | `verification_runner_service.py`, `verification_runner_selection.py` | Parent orchestration; sole ownership of opt-in and eligibility, Task/Contract/criterion freshness, canonical repository coordination, target/plan selection, Evidence and terminal persistence, maintenance/recovery coordination, and final cleanup acceptance. | `repository`, `target_plan`, `value_model`, `runtime_identity`, `lifecycle`, `process_adapter` | No OS mechanics and no delegation of authority, business gates, terminal persistence, or cleanup acceptance to a child layer. | It is the sole business and cleanup-acceptance owner. |
| `repository` | `storage.py`, `sqlite_connection.py`, `project_binding_repository.py`, `backup_metadata_repository.py`, `viewer_metadata_repository.py`, `evidence_projection_metadata_repository.py`, `evidence_repository.py`, `evidence_validation_repository.py`, `completion_bundle_repository.py`, `verification_runner_repository.py`, `review_repository.py`, `verification_receipt_repository.py`, `schema_verification_runner.py`, `tasks.py`, `stored_task_validation.py`, `task_values.py`, `contracts.py`, `contract_content.py`, `reviews.py`, `verification_receipts.py`, `completion.py`, `evidence_ledger.py`, `evidence_projection.py`, `evidence_publication.py`, `maintenance.py` | Canonical SQLite, Task/Contract/review/completion state, Evidence, and maintenance repositories and business gates invoked only by the parent service. | `value_model` | No process launch; no import of `process_adapter` or `os_adapter`; no filesystem cleanup ownership. | Schema/Evidence compatibility stays repository-owned with no reverse edge. |
| `target_plan` | `artifact_manifest.py`, `verification_runner_git.py`, `verification_runner_plan.py` | Parent-invoked exact target observation/materialization and fixed-plan decode/validation. | `repository`, `value_model` | No CLI policy, canonical database ownership, completion decision, trusted-code or verification-command launch, terminal publication, or cleanup acceptance. | Target/plan code is read-only until parent-owned materialization. |
| `value_model` | `verification_runner.py` | Pure closed Runner identifiers, bounded codes, value validation, and domain encoding used across the boundary. | none | No I/O and no import of CLI, service, repository, persistence, target, runtime, lifecycle, process, native, or business-gate modules. | The module is dependency-pure and has no compatibility shim consumer. |
| `runtime_identity` | `verification_runner_runtime.py`, `_verification_runner_executable_win32.py`, `_verification_runner_executable_posix.py`, `self_status.py` | Parent-invoked fixed executable and package-integrity observation. | `repository`, `value_model` | No process launch, canonical database ownership, business gate, terminal publication, or cleanup acceptance. | Windows and POSIX observation are stateless; Candidate-only runtime material is physically absent. |
| `lifecycle` | `verification_runner_lifecycle.py` | Parent-requested creation, inventory, quarantine, removal, and absence proof for the one owned private attempt tree. | none | No process start, Job/stdio/handle ownership, SQLite, Evidence, business gate, terminal publication, or final cleanup acceptance. | Profile/recovery alternatives are physically absent. |
| `process_adapter` | `verification_runner_process.py`, `_verification_runner_process_win32.py`, `_verification_runner_process_posix.py` | Own the closed common request/result and OS dispatch, native admission and applicable limits, process-group management, output discard, process-zero and handle-closure proofs. | `value_model`, `os_adapter` | No canonical state or target-tree cleanup; no import of CLI, service, repository, storage, Task, Contract, review, Evidence, completion, setup, backup, maintenance, or another business gate. | Common dispatch executes Windows Job and Linux/macOS POSIX requests. |
| `os_adapter` | `_verification_runner_win32.py` | Thin Windows Job, process, stdio, accounting, termination, wait, and handle primitives. | `value_model` | No parent policy, repository, persistence, gate, cleanup acceptance, LPAC/AppContainer/profile/ACL/ETW/registry-recovery module, or reverse import. | Only thin native primitives remain. |

The complete inter-layer edge set is therefore exactly:

```text
cli -> service
service -> repository
service -> target_plan
service -> value_model
service -> runtime_identity
service -> lifecycle
service -> process_adapter
repository -> value_model
target_plan -> repository
target_plan -> value_model
runtime_identity -> repository
runtime_identity -> value_model
process_adapter -> value_model
process_adapter -> os_adapter
os_adapter -> value_model
```

An unlisted edge is forbidden, and the graph has no cycle. In particular,
repository/persistence code never imports or launches the process or OS
adapter; the process and OS adapters never open the canonical database or
state resolver and never import a parent or business-gate module. `basis_is_current`
or an equivalent Task/Contract/criterion/target freshness callback is a
business-gate reverse edge; the service performs those checks before launch,
between bounded adapter calls where applicable, and after the returned result.

### Target-Plan Implementation

`tests/test_runner_application.py` exercises the conditional application guide
through a physical temporary install and public CLI: identical six-test manual
module/script discovery, real Runner success/failure, fixed-target exclusion of
ambient files, Setup/no-entry and Plan update/rejection routes, and Packet and
sealed Evidence bindings. It adds no production execution adapter. Fixtures
declare test-only review provenance; they do not claim independent review of
the host project or measured response/token savings.

The `target_plan` registry row owns
`verification_runner_git.py` and `verification_runner_plan.py`; it does not add
or change CLI dispatch, the parent service, SQLite, Evidence, completion,
runtime identity, lifecycle, process, or native behavior. The modules may use
the existing read-only Git/artifact primitives, pure Evidence canonical JSON,
shared physical-path primitives, and `verification_runner.py` constants. They
must not import a higher Runner layer or any process or OS adapter.

`verification_runner_git.py` owns these immutable in-process values and calls:

```
RunnerTargetEntry = relative_posix_path, mode, object_id
RunnerTargetObservation = artifact, object_format, entries,
  target_material_digest
RunnerMaterialization = target, object_sizes, total_bytes,
  target_material_digest
MaterializedRunnerTarget = target_material_digest, entry_count,
  directory_count, total_bytes

observe_staged_runner_target(repo)
observe_commit_runner_target(repo, revision)
preflight_runner_material(repo, observation)
materialize_runner_target(repo, material, destination)
```

Observation reuses the established stable stage-zero index or exact commit
capture, then captures the complete ordered leaf set twice around a repeated
artifact observation. It admits only modes `100644` and `100755`, validates the
portable path and case/normalization collision set, derives all directories,
and never selects a plan from target material. The target digest is
`sha256(TARGET_MATERIAL_DOMAIN || canonical_json(target kind/value/base,
object format, ordered entries))`, where
`TARGET_MATERIAL_DOMAIN` is
`taskgov-verification-runner-target-material-v1\0`.

Manifest capture and preflight share the bounded Git blob query and
response validation. Each caller retains its own limits. Preserve the
cause through the manifest error on both initial and repeated reads.
An incomplete observation or missing object leaves the read unavailable.
A completed commit lookup must return one canonical ID. Validate each
resolved ID against the repository format before comparing identities.
Selection passes the resolved identity for both a saved commit and a
snapshot successor. The successor comparison preserves a confirmed
parent or fingerprint mismatch through the Git error translation.
The shared index parser checks the mode, object width and nonzero ID
before classifying a conflict or sparse directory. On index or tree
record overflow, validate the header within the existing buffer before
attributing the excess to the path. Never deliver a partial entry or
infer a path suffix from it. The two validated diff-index views establish
intent-to-add independently.
The shared commit parser checks the tree and every parent, including
parents outside the first-parent comparison. Require nonzero IDs of
the same width for these fields and the root comparison tree. Retain
parser errors for malformed IDs, object sizes and raw differences. Validate
each difference before constructing leaves. A modification changes
the object or mode within a file type, including an executable-bit
change. A type change requires distinct file types. A failed wait or
incomplete cleanup prevents a concurrent parser rejection from proving drift.
Preflight batch-checks every distinct target object as a blob, binds its exact
size, enforces the 10,000-file, 30,000-derived-directory (excluding the supplied
destination root), depth-64, and 512-MiB target bounds, and repeats target
capture before returning. It never reads or identifies a plan.
Materialization accepts only that preflight value and an existing
empty physical destination. It creates derived directories and regular files
exclusively, reads each blob with the established bounded Git reader,
recomputes the Git object ID including its blob header, and performs a bounded
no-follow inventory/hash comparison against the complete admitted set. A final
target recapture must still match. It never reads working-tree file content,
extracts an archive, follows a link/reparse, replaces an entry, copies back, or
launches target code. Failure leaves cleanup acceptance to the separate
`lifecycle` owner.

One materialization may retain validated immutable blob bytes for later paths
with the same object ID. The local cache retains at most 8 MiB of payload and
256 entries, only for objects still needed again; each entry expires after its
last use and the cache never crosses a call or target boundary. Capture is
admitted against the remaining byte and entry budgets before reading. Its
bounded chunk list is joined once after source and output verification; that
conversion can transiently hold one additional captured blob (at most 8 MiB),
in addition to the retained payload and bounded stream/write buffers. Exhausted
budgets or oversized blobs use ordinary streaming without changing admission.
Every reused byte sequence is written into a separately exclusively created
file in bounded chunks, with the same per-file size, Git hash and identity
checks and complete post-write inventory. There are no hardlinks or shared
mutable outputs. Final target recapture and caller-owned failure cleanup remain
mandatory, including for the optional reviewer workspace consumer.

The parent-created canonical attempt target may be beneath the governed
repository because both the ordinary project-scoped package and the self-host
package keep their ignored generated state there. That lexical relationship
does not make the repository root the execution destination or authorize an
arbitrary repository write: materialization still accepts only the supplied
already-owned empty physical directory, rejects a destination equal to or
containing the repository, and confines every exclusive write and inventory
check to that destination. The `lifecycle` owner remains responsible for its
creation and cleanup.

The optional [reviewer workspace](review-completion-design.md#optional-reviewer-verification-workspace)
also reuses this target-material boundary in its own exclusively created
OS-temp destination. That caller owns preparation and cleanup; it invokes no
Runner Plan, process/lifecycle, trust admission, intent or Receipt machinery.

`verification_runner_plan.py` owns:

```
VerificationRunnerPlanSource = raw_blob, raw_digest
VerificationRunnerPlanStep = ordinal plus normalized StepV1/StepV2,
  with shell=false and path_lookup=false
VerificationRunnerPlanResolution = plan_state, route, reason,
  plan_blob_object_id, plan_raw_digest, plan_id, plan_version,
  plan_semantic_digest, selected_entry_digest, coverage, steps

capture_verification_runner_plan(repo, physical_package_root)
  -> VerificationRunnerPlanSource | None
resolve_verification_runner_plan(source,
  task_id, contract_revision, verification_expectation_digest,
  verification_criterion_digest)
```

Capture reads only `config/verification-runner.json` beneath the already
resolved physical package. An absent config directory or absent file returns
`None`, not an empty source; an alias, reparse, non-regular file, over-bound
file, link count other than one, identity change, or read uncertainty blocks.
Before and after the stable
read, one fixed shell-free Git check requires the exact repo-relative plan path
to have no literal case-insensitive current-index match and the physical
spelling to match effective ignore policy. A Git failure, timeout, unexpected
output, non-ignored result, or registered case variant blocks; the check never
writes Git state.
The file is independent of the selected Git target and stays excluded from the
release manifest. A same-named target entry is not consulted. The resolver
decodes strict UTF-8 JSON with duplicate-member, float, non-finite,
unknown-member, and type rejection. It validates the exact [Runner Plan shape](runner-execution-specification.md#eligibility-plan-and-materialization)
and only the plan-known scalar/collection bounds before selection. Final
Windows quoting, fixed executable/bootstrap insertion, materialized absolute
paths, and the `command_line_utf16_units` bound remain Windows process-request
admission and are not evaluated by this module. Raw bytes use ordinary
labeled SHA-256. Canonical normalized plan and selected-entry values use the
domains `taskgov-verification-runner-plan-v1\0` and
`taskgov-verification-runner-plan-entry-v1\0`. Both physical versions normalize
steps to the existing flat `memory_mib`/`process_limit` pair, either the two
bounded integers or both null. Integer selected-entry values/digests remain
byte-compatible; null pairs differ. The normalized whole Plan retains its
actual version, so explicit v2 publication changes the whole-Plan digest and
resolution seal. Physical encoding uses that owning Plan version. The pure
value model owns `RUNNER_PLAN_VERSIONS={1,2}` for repository and Evidence
consumers; they do not import the Plan reader or rewrite old rows.
`trusted_local = true` plus one
exact basis selects `plan_state=runner`, `route=runner`; false opt-in, absence,
or no current-Task entry is a closed manual fallback; a current-Task mismatch,
duplicate basis, ambiguity, or malformed input raises one sanitized bounded
plan error. Successful resolutions use exactly the [plan resolution matrix](runner-execution-specification.md#eligibility-plan-and-materialization):
`absent/m21_fallback/plan_absent`,
`disabled/m21_fallback/trusted_local_disabled`,
`no_match/m21_fallback/plan_entry_absent`, or
`runner/runner/null`. The absent case has no raw, id, version, semantic, or
selected-entry value. The two present-plan fallbacks retain raw/id/version/
semantic identity but no selected entry; every fallback has
`coverage=not_applicable` and empty steps. The runner case has those plan
identities plus a selected-entry digest, `coverage=full`, and one through 16
steps. The existing nullable `plan_blob_object_id` stays null in every case;
raw and semantic digests provide the physical-plan binding. Arguments and
private values remain in-process only and are not members of the resolution
digest or any durable projection.

The integration boundary assembles actual plan-resolution and target-
materialization outputs into the existing pure
`resolution_idempotency_digest`. That seal already binds Task/Contract,
authority/criterion, review-target kind/value/base/generation, target material,
and plan raw/semantic/selected-entry identities without including plan bytes,
argv, or steps. `target_plan` does not import or invoke the parent service;
the parent service remains the owner of orchestration, persistence, and
dispatch consumption.

### Typed Process Value Boundary

The process/OS adapters own
native environment, limits, launch, accounting,
and managed-group termination. The current
[policy and accounting contract](runner-execution-specification.md#runner-policy-and-accounting)
defines the OS-specific value meanings shared by typed-result validation,
parent result mapping, and Evidence consumers. These boundaries do not move
Task policy, SQLite, or Evidence assembly into native adapters.
The service remains the sole [cleanup-acceptance owner](#cleanup-acceptance-and-privacy).
Common values and dispatch no longer impose Windows path flavor, environment
membership, or UTF-16 bounds. Windows admission and execution retain those
native requirements in `_verification_runner_process_win32.py`. POSIX policy
values and accounting are admitted by the common records and readers. The
[private POSIX adapter](#private-posix-process-execution) implements execution;
the common entry dispatches to it on Linux and macOS.

The following are logical immutable in-process records, not a public schema or
implemented transport. Their member sets are closed:

```text
RunnerProcessRequestV1 = version, attempt_id, executable,
  materialized_root, scratch_root, clean_environment, steps, cancel_signal,
  runner_policy_digest
RunnerProcessStepV1 = ordinal, step_id, mode, entrypoint, argv, cwd,
  shell, path_lookup, timeout_seconds, cpu_seconds, memory_mib,
  process_limit, output_byte_limit
RunnerProcessResultV1 = version, attempt_id, outcome, reason, launch_state,
  failed_step_ordinal, duration_ms, cpu_time_ms, peak_job_memory_bytes,
  total_process_count, process_zero, handles_closed, raw_output_discarded,
  steps, runner_policy_digest
RunnerProcessStepResultV1 = ordinal, outcome, reason, launch_state,
  cpu_time_ms, peak_job_memory_bytes, total_process_count, runner_policy_digest
RunnerPrivateTreeResultV1 = attempt_id, state
```

The three policy-bearing records default `runner_policy_digest` to the
unchanged Windows identity for existing in-process callers. They admit only
the two [native policy identities](runner-execution-specification.md#runner-policy-and-accounting).
A request's policy governs its input steps; every returned step and the
request-level result must carry that same policy. These private member additions
create no durable column, JSON member, transport, or version change.

The closed scalar, path, and collection bounds are exactly:

```text
RunnerProcessBoundsV1:
  request_version = 1
  accepted_plan_blob_utf8_bytes <= 65536
  attempt_id = ASCII /tg_verification_runner_attempt_[0-9a-f]{16}/ (47 bytes)
  identifier = ASCII /[a-z0-9][a-z0-9._-]{0,63}/ (1..64 bytes)
  result_code = ASCII /[a-z][a-z0-9_]{0,63}/ (1..64 bytes)
  absolute_path = well-formed Unicode, absolute PurePath in its own path flavor, no NUL or Unicode Cc, no "." or ".." segment, 1..4096 UTF-8 bytes
  relative_path = "." or 1..32 "/"-separated ASCII /[A-Za-z0-9_][A-Za-z0-9._-]{0,127}/ components, no "." or ".." component, total 1..512 bytes
  script_entrypoint = non-dot relative_path ending in ".py"
  module_entrypoint = 1..16 "."-separated ASCII /[A-Za-z_][A-Za-z0-9_]{0,63}/ components, total 1..512 bytes
  literal_arg = well-formed Unicode with no Unicode Cc, 0..4096 UTF-8 bytes
  path_ownership = executable is a parent-verified fixed absolute package-runtime identity outside materialized_root and scratch_root with no PATH lookup; materialized_root and scratch_root are distinct target and scratch children of one owned attempt root; no symlink or reparse traversal
  resolved_relative_path = every entrypoint and cwd resolves beneath materialized_root
  step_count = 1..16; argv_count_per_step = 0..64
  timeout_seconds = 1..900; total_timeout_seconds = 1..1800
  cpu_seconds = 1..900; windows_limits = (memory_mib 64..2048, process_limit 1..32) or (null, null)
  output_byte_limit = 1048576
  clean_environment_entry_count = 0..12; clean_environment_key_and_value_utf8_bytes = 1..4096
  clean_environment_keys = unique nonempty strings with no "=" or Unicode Cc; values have no Unicode Cc
  result_version = 1; result_attempt_id = request.attempt_id
  result_runner_policy_digest = request.runner_policy_digest
  step_result_runner_policy_digest = request.runner_policy_digest
  result_outcome = result_code; result_reason = null or result_code
  step_result_outcome = result_code; step_result_reason = null or result_code
  launch_state = no_launch|launched; private_tree_state = absent|uncertain
  result_step_count = 0..request.step_count and 0..16; result_step_ordinals = unique, request-ordered values in 1..request.step_count
  failed_step_ordinal = null or a value in 1..request.step_count
```

The service constructs the request only after parent-owned eligibility,
freshness, target, plan, executable, materialization, and credential-exclusion
checks. No variable-length request member inherits a bound from an inactive
execution unit. `executable`, `materialized_root`, and `scratch_root` are
`absolute_path` values observed by the parent without a symlink or reparse
traversal. `executable` is the parent-verified fixed absolute package-runtime
identity, uses no `PATH` lookup, and is outside `materialized_root` and
`scratch_root`. `materialized_root` and `scratch_root` belong to exactly one
private attempt root as its distinct `target` and `scratch` children. Every
resolved `entrypoint` and `cwd` remains under `materialized_root`.

`verification_runner_process.py` owns the immutable records, cancellation
signal, OS-neutral bounded value checks, pure result relations, and the common
`build_clean_environment(scratch_root, repo=...)` and `run_process_request(request)`
dispatchers. Environment preparation selects the Windows implementation or
the Linux/macOS builder. Process dispatch executes the Windows implementation
on `win32` and the shared POSIX implementation on `linux` and `darwin`.
The service retains final cleanup acceptance and the existing closed no-launch
fallback; native launch or uncertain process failure is not represented as a
known no-launch result. Other OS values retain
the `runtime_unavailable` admission error. Common values accept POSIX path flavor
without admitting a foreign path to a native process operation.

The Windows implementation owns physical native `Path` admission, the
`python.exe` name requirement, quoting, environment construction, Job/stdio
operations, and the execution loop. Windows paths and literal arguments retain
their 4096 UTF-16-unit bound; the exact quoted command line including fixed
bootstrap stays within 24576 UTF-16 units. It enforces these and the following
environment requirements before acquiring process resources. Native Windows
admission also requires the Windows policy before any resource acquisition;
a POSIX-tagged request cannot enter Windows Job execution.
Windows uses the verified Step directory for native creation when its UTF-16
length, a trailing separator and a terminator fit the legacy 260-unit buffer.
Otherwise native creation uses the already verified and rechecked `SystemRoot`
directory. This condition selects the initial directory and does not restrict
the admitted Step path. The command line still binds the original verified Step
path to the same fixed bootstrap, which changes directory before importing or
running the Step. Creation remains suspended under the existing Job, deployment
guard and before/after physical observations, with a single creation call per
Step. A creation failure uses the existing process error mapping.
At the Windows process entry, a missing limit pair in any step returns the
closed `blocked_prelaunch/process_setup_failed/no_launch` result before native
admission or acquisition for any step: zero duration, no step results, and all
three cleanup proofs true. This known-input case does not catch or reclassify
other admission errors. The service copies normalized limit pairs unchanged;
after proving private-tree cleanup it uses the existing manual-fallback rule.
Configured Windows limits continue into the same Job setup. Common result
validation applies CPU and configured memory comparisons only under the
Windows policy. The POSIX policy uses its own accounting rules below.

On Windows, `clean_environment` is an ordered tuple containing the 11 required
case-insensitively unique keys `APPDATA`, `HOME`, `LOCALAPPDATA`,
`PYTHONDONTWRITEBYTECODE`, `PYTHONNOUSERSITE`, `PYTHONUTF8`, `SystemRoot`,
`TEMP`, `TMP`, `USERPROFILE`, and `WINDIR`, in that order. An optional
`PATH` entry follows `LOCALAPPDATA`. `APPDATA` is
`scratch_root/roaming`; `HOME` and `USERPROFILE` are `scratch_root/home`;
`LOCALAPPDATA` is `scratch_root/local`; `TEMP` and `TMP` are
`scratch_root/tmp`; `SystemRoot` and `WINDIR` are the same parent-verified
Windows directory; and the three `PYTHON*` values are exactly `"1"`. It has no
additional key, and all path values satisfy `absolute_path`.
The environment block stays within 24576 UTF-16 units including the terminal
double NUL. The Windows builder reads `SystemRoot` and corroborates it against
the native Windows directory. Using the parent-supplied governed repository
boundary, it scans host PATH entries in order for a physical regular `git.exe`
in an absolute local directory outside that repository and the private attempt.
It skips quoted entries without rewriting them, relative paths, UNC paths,
reparse points, and unavailable entries. The native drive type must identify
local storage before any candidate file is inspected. The builder supplies
just that one directory and leaves `PATH` absent when none qualifies. Native
admission checks the drive again and observes its Git executable with the other
paths rechecked before launch. The service does not read OS environment keys.

On Linux/macOS, `_verification_runner_process_posix.py` owns the clean
environment builder and [private execution](#private-posix-process-execution).
Its exact ordered keys are `HOME`,
`PYTHONDONTWRITEBYTECODE`, `PYTHONNOUSERSITE`, `PYTHONUTF8`, `TEMP`, `TMP`, and
`TMPDIR`. `HOME` is `scratch_root/home`; all three temporary-directory values
are `scratch_root/tmp`; the three `PYTHON*` values are exactly `"1"`. The
builder validates the physical scratch directories and common bounded values,
reads no ambient environment, and adds no other key. The lifecycle layer keeps
the same four physical scratch children `tmp`, `home`, `local`, and `roaming`;
POSIX preparation needs no alternate tree, cleanup operation, or copy-back.

Within `runtime_identity`, `verification_runner_runtime.py` owns manifest
validation, `RunnerImplementationIdentity`, implementation digest, and the
shared runtime error and `observe_fixed_package_runtime()` dispatch to
`_verification_runner_executable_win32.py` or
`_verification_runner_executable_posix.py`. Each native observer consumes the
existing materialized/scratch roots and returns only the verified absolute
executable path, with no execution-lifetime handle, lease, or cleanup state.
The service observes that path once per invocation and passes it into the
closed process request; no process-adapter edge changes.

The sole executable selector is the operating-system image path of the current
parent process. Windows uses its native image observation and corroborates
`sys.executable` as the same physical file. Linux reads the fixed
`/proc/self/exe` link; macOS calls `proc_pidpath` for the current process through
the fixed `/usr/lib/libproc.dylib`. This OS observation is not a target-path
alias allowance. POSIX does not select or corroborate through `sys.executable`:
ordinary macOS Framework Python can expose a distinct launcher there.
Neither OS implementation selects an executable from `PATH`, environment,
configuration, a Plan, or target material.

The returned image is a bounded normalized absolute physical regular executable
outside the owned target and scratch trees. Windows additionally requires the
`python.exe` name. The observers validate every component of the returned path
and both physical roots without symlink or reparse traversal; POSIX's fixed OS
image query does not relax these checks. A definite observation failure is a
sanitized admission failure with no alternate executable or installation.
No file-sharing restriction is retained across execution. This neither
guarantees successful or safe executable replacement during a run nor adds
Plan-driven Python or virtual-environment switching. The process adapter
consumes only the fixed absolute path in the closed request and does not
import the runtime-identity layer.
Every Windows process-adapter path observation separately rejects a symlink or
reparse point and a resolved-path or file-type mismatch. Repeated-observation equality
then compares only normalized path spelling, device ID, file ID, and full mode
(including file type); non-reparse `st_file_attributes` bits are mutable
metadata rather than physical identity and do not by themselves invalidate an
otherwise unchanged path. This exclusion never masks the separately repeated
reparse check.

`steps` is a tuple whose ordinal is its one-based position. `step_id` satisfies
`identifier`; `mode` is exactly `script|module`; `entrypoint` satisfies the
matching entrypoint grammar; `argv` is a tuple of `literal_arg`; and `cwd`
satisfies `relative_path`. These counts, per-member sizes, and aggregate
command-line/environment-block limits are enforced by common value validation
or Windows admission before native resource acquisition. The request admits
no other scalar or collection shape. Resource,
timeout, and output values use the exact [numeric bounds](#typed-process-value-boundary); `shell` and
`path_lookup` are exactly false. Request paths, argv, and environment are
transient and never copied into a result or durable row.
`cancel_signal` is a local in-process typed signal whose observable payload is
one Boolean; it contains no callback to SQLite, CLI policy, or a business gate,
is never persisted, and creates no transport.

For both result records, `outcome` is an adapter-local `result_code` and
`reason` is either null or an adapter-local `result_code`; `launch_state` uses
the exact [closed set](#typed-process-value-boundary). These codes are bounded sanitized structural
values, not arbitrary text. The value-model boundary owns only the closed
record-member sets, `result_code` grammar, nullability, and those member-to-
grammar bindings. The process adapter owns concrete local membership and
pairing, while the parent service owns the closed
durable/public mapping and projection. The parent service accepts no arbitrary
adapter text, remains the sole business-interpretation and persistence owner,
and persists only the mapped existing durable outcome. This freeze does not
alter the [Runner specification's existing closed durable outcome](runner-execution-specification.md#parent-service-and-audit-graph). Accounting follows the
[policy-specific presence and measurement rules](runner-execution-specification.md#runner-policy-and-accounting).
Result `steps` satisfies the exact
[count, uniqueness, range, and order relation](#typed-process-value-boundary), so it has at most one
sanitized result per request step. A result contains no exit code, output byte,
argv, environment value, credential, path, exception body, or arbitrary text.

The adapter-local pairings are exactly as follows; a slash joins
`outcome / reason / launch_state`, and `null` is the only absent reason:

`RunnerProcessStepPairingsV1`:

  blocked_prelaunch / runtime_unavailable|process_setup_failed|process_boundary_unproved|process_create_failed / no_launch
  pass / null / launched
  fail / step_nonzero / launched
  timeout / timeout / launched
  cancelled / cancelled / launched
  resource_exceeded / cpu_limit|memory_limit / launched
  output_rejected / output_limit / launched
  process_error / process_boundary_unproved|process_resume_failed|process_wait_failed|pipe_drain_failed|process_tree_unproved / launched
  process_error / process_create_failed / no_launch
  controller_interrupted / controller_interrupted / no_launch|launched
  cleanup_failed / process_cleanup_failed / no_launch|launched

`RunnerProcessResultPairingsV1`:

  blocked_prelaunch / runtime_unavailable|process_setup_failed|process_boundary_unproved|process_create_failed|cancelled|controller_interrupted / no_launch
  pass / null / launched
  fail / step_nonzero / launched
  timeout / timeout / launched
  cancelled / cancelled / launched
  resource_exceeded / cpu_limit|memory_limit / launched
  output_rejected / output_limit / launched
  process_error / runtime_unavailable|process_setup_failed|process_boundary_unproved|process_create_failed|process_resume_failed|process_wait_failed|pipe_drain_failed|process_tree_unproved / launched
  controller_interrupted / controller_interrupted / no_launch|launched
  cleanup_failed / process_cleanup_failed / no_launch|launched

The pure value model owns the two policy constants and shared accounting-shape
predicate. Each consumer retains its own policy-admission boundary: process
records and native graph validation use the closed native set, while standalone
Evidence preserves its [legacy policy-label compatibility](evidence-specification.md#canonical-evidence-bundle-and-index-formats).
The process record validators additionally bound every measured integer to
signed 64-bit range and retain the complete result-code and cleanup-proof rules.

Windows request-level CPU and cumulative process counts remain checked sums;
memory remains the maximum per-step Job observation. Missing step accounting
or overflow leaves all three aggregate values null, preserving the existing
group-wide aggregation. Windows request/result validation retains the step CPU
and configured memory comparisons and does not compare cumulative process count
with the active-process limit.

POSIX aggregation separately sums measured per-step user CPU values with a
signed-64-bit overflow check; missing CPU or overflow produces null CPU. Both
auxiliary fields stay null. A PASS cannot be constructed from unmeasured CPU.
Request/result validation checks policy equality for the result and every step,
attempt identity, the ordered ordinal prefix, and failed-ordinal membership;
it never compares POSIX observed CPU with the per-process request limit. The
service reuses that closed request/result check before terminal mapping.
No missing value becomes zero or weakens the three mandatory cleanup proofs.

Windows rejects creation beyond the
active-process limit, while the child may surface that rejection only as the
ordinary sanitized `step_nonzero`; the adapter adds no completion-port or notification
infrastructure solely to reclassify it as a resource result.

process_zero, handles_closed, and raw_output_discarded must all be true before
the service can accept process cleanup. The lifecycle layer separately returns
only the same safe `attempt_id` and the exact [`private_tree_state` set](#typed-process-value-boundary);
it returns no path or filesystem detail.

The lifecycle cleanup call accepts only its fixed parent-owned Runner paths
and one valid `attempt_id`. It returns `state=absent` only after a bounded
no-follow removal and a fresh proof that both the exact attempt and quarantine
entries are absent while their owning parent-directory identities remain
unchanged. Already-absent is an idempotent `absent` result. Simultaneous
attempt/quarantine entries, a foreign entry, reparse or identity change,
traversal bound or timeout, partial deletion, reappearance, or any observation
or deletion failure returns `state=uncertain`; it never authorizes an
out-of-root deletion, copy-back, alternate cleanup root, or diagnostic detail.
An invalid attempt identifier is rejected before cleanup rather than converted
to either result state.

On Windows, a validated file whose unlink is denied may have only its readonly
attribute cleared before one further identity-checked unlink. The lifecycle
opens the object without following a reparse point and without write/delete
sharing, verifies the captured file identity, named entry and single link, and
changes only that handle's readonly bit. Other attributes and file contents
are preserved. A linked object, identity mismatch, attribute update failure or
retry failure remains `uncertain`; this is neither a recursive force-delete
fallback nor evidence of the unknown verification result. Restart recovery
still records only cleanup when no terminal observation was saved.

<a id="private-posix-process-execution"></a>

### Private POSIX Process Execution

The private POSIX `run_process_request()` consumes the same closed request and
returns the same closed result. Native admission requires the POSIX policy,
physical no-follow executable/target/scratch paths, contained entrypoint/cwd,
and the exact clean environment before resources are acquired. Common dispatch
selects it for Linux and macOS. Parent-service policy
and lifecycle ownership do not move into the adapter.

Each step uses `subprocess.Popen` with the fixed executable and literal argv,
admitted cwd, closed environment, `shell=False`, `start_new_session=True`,
`close_fds=True`, null stdin, and unbuffered stdout/stderr pipes. No
`preexec_fn` callback is used. The fixed `-I -S -B -X utf8` Python
bootstrap establishes the [per-process CPU limits](runner-execution-specification.md#runner-policy-and-accounting)
before importing or running target code. Its child-local `RLIMIT_CORE=(0,0)`
suppresses ordinary core files; it does not claim to control host crash
collectors or change host configuration.

The adapter exclusively reaps the root with `wait4`, retains its user CPU
under the existing policy, and updates the held `Popen.returncode` after that
observation. It does not call the competing `Popen` wait/poll/communicate or
signal methods. Nonblocking pipe reads count combined output bytes and discard
each chunk without retained output, reader workers, or another transport.

A zero root exit waits for ordinary group absence within the step wall
deadline; it does not authorize killing still-working children and returning
PASS. Nonzero root exit, root `SIGXCPU`, cancel, output overflow, or wall timeout
selects the existing failure outcome and stops the group with `SIGTERM`, a
0.25-second grace, then `SIGKILL` if needed with up to five seconds to prove
group absence. The final pipe drain has a separate five-second bound.
Root exit or pipe EOF alone is not process-zero proof. Root reaping and a fresh
group-absence observation are required. A permission-denied or interrupted
signal-zero probe is still unproved and is polled within the existing deadline;
only a fresh no-such-process result proves absence. This also permits macOS's
transient permission-denied result while an exiting group's zombies are reaped.
An unproved group, FD closure, or
output discard leaves its corresponding proof false. Cleanup success never
turns the selected failure into PASS. No daemon inventory, subreaper, or
supervisor is introduced.

`test_os_runner_process` exercises this private boundary with applicable real
Linux/macOS processes; `test_os_runner_process_failures` covers cross-host
mocked failures. `test_os_runner_gate` separately exercises Linux/macOS public
target-set dispatch through completion and the independently read Evidence
Bundle. Private process checks do not replace public execution and
completion acceptance.

### Cleanup Acceptance And Privacy

The process adapter is the sole owner of its Job, descendants, drains, and
handles. The lifecycle layer is the sole mechanic allowed to remove and prove
absence of the parent-owned private attempt tree. Neither is a business
acceptance owner. `verification_runner_service.py` is the single cleanup-
acceptance owner: it alone combines process-tree zero, handle closure, output
discard, and private-tree absence, blocks on any false or uncertain proof, and
alone authorizes cleanup success or terminal persistence. No recovery path,
maintenance module, repository, CLI branch, or later adapter may synthesize a
second acceptance decision.

Raw output, argv, environment, credentials, private paths, exit codes, and
exception bodies remain transient and are never stored. Cleanup or privacy
uncertainty fails closed. The [process and lifecycle records](#typed-process-value-boundary) define no serializer, file spool,
queue, pipe, socket, RPC, worker, daemon, subprocess wrapper, supervisor,
heartbeat, retry protocol, secondary state store, or second database
connection. Any later process separation requires explicit authority; this
boundary adds no IPC, schema, public CLI, Skill trigger, or second completion
gate.

This remains a reliability and privacy boundary for trusted code, not a
hostile-code sandbox or a claim of network isolation. Candidate C, B-to-C,
LPAC/AppContainer, Package-SID ACLs, ETW, registry/profile recovery, transfer
state machines, supervisors, trust-root hardening, and diagnostic fault
matrices are not qualification gates. Their code, tests, fixtures, manifests,
Candidate runtime material, and direct native seams are physically absent and
are not architecture nodes.

<a id="runner-parent-service-and-audit-graph"></a>

## Runner Parent Service And Audit Graph

`cli.py` keeps the existing `review target set` parser and formatters and calls
only `verification_runner_service.py` for that dispatch. The service consumes
one internal prepared-capture seam from `reviews.py`; the ordinary review
service delegates to the same seam, so target normalization, Git observation,
manifest construction, authority capture, event bytes, output, and maintenance
classification have one owner.

These review-service core snapshots use
[operation-local admission](database-specification.md#operation-local-admission).
Target capture validates its own review storage. Terminal/cleanup and current-basis
observations validate the Runner rows they consume; pending-attempt reconciliation
retains its required project-wide pending inventory and shared Runner lock.
No unrelated Task's review history is an entry gate. This changes neither T1/T2
ownership nor mandatory cleanup after an admitted launch.

`verification_runner_selection.py` owns the non-execution current-basis and
snapshot selectors, stored physical-basis checks, and shared terminal
classification in the same service layer. CLI selection consumers call it
directly, and the launch service reuses its terminal classifier. Selection keeps
its existing snapshot/physical-check/reread order and exact successor-commit
basis; T1/T2, process execution, locking, and cleanup stay in
`verification_runner_service.py`.

The service returns the stored target result with exactly
`verification_route` and `blocking_code` for JSON success. The text formatter
ignores those keys and remains byte-compatible; failure data remains the prior
three-key empty shape. The ordinary path derives `not_required` or
`receipt_required` from the captured verification expectation before its write.
The Runner path classifies the terminal observation after successful T2 with
one helper shared by the exact-current selector: closed no-launch fallback maps
to `receipt_required`, qualifying pass to `runner_pass`, and every other stored
terminal to `blocked` plus `verification_receipt_blocking`. No post-commit DB
reread, Runner reselection, or second public command is introduced.

The service performs target/plan/package/runtime and every deterministic
Runner-only preflight before a writer. A fallback or definite closed
pre-attempt Runner-only failure invokes one target-only T1 transaction. An
eligible Runner next validates the fixed lifecycle inventory and acquires the
zero-wait Runner lock before any T1 writer. Lock contention returns
`runner_busy`; lifecycle or inventory uncertainty returns
`runner_state_invalid`; both leave the target and Runner tables unchanged.
For an optional records-only invocation, `allow_runner=False` instead rejects
that eligible route before ownership-writer, lock, cleanup or T1 effects with
`runner_execution_requires_authorization`. It does not affect unrestricted
calls, invent deferred execution, or change the existing manual fallback.
Under that retained lock, the service reconciles any pending intent before it
may invoke one short T1 transaction that revalidates the prepared Task,
Contract, criteria, target generation, manifest, plan, implementation, and
policy identities and atomically inserts:

```text
ordinary exact review target + artifact manifest/Reference + event
one verification_runner_resolution
one verification_runner_attempt intent
```

There is no eligible target-without-intent commit window. Conversely, no
Runner row is inserted for the fallback T1. A T1 failure rolls back every
member. The service retains the same Runner lock from pending reconciliation
through T1, materialization, process/lifecycle work, and terminal T2, but
closes each SQLite transaction before creating attempt directories,
materializing Git objects, observing the executable, or calling the process
adapter. No SQLite writer spans filesystem or process work.

`verification_runner_repository.py` owns stored Runner types, graph validation,
exact-generation/current snapshot reads, the atomic T1 insert, cleanup-only
append, and atomic terminal append. Ordinary generation reads and T1/T2/cleanup
validate the exact selected or newly written graph. Selection includes rows
reached through either endpoint identity, including foreign aliases, before
cardinality and domain checks. A past admitted generation can finish mandatory
cleanup after an owner/target change without becoming current gate evidence.
Explicit full-audit consumers retain the complete graph validator.
Selected searches use the [Runner closure indexes](database-design.md#runner-closure-index-migration)
and a union of indexed row identities before ordering. Both owner-generation
and reverse endpoint arms remain visible; source-ID and Reference-ID probes
cannot filter out foreign owners. Their work is bounded by the selected closure,
including when unrelated Tasks or the same Task's older terminal generations,
References and criterion links grow. This is separate from pending inventory.
Schema admission remains in `storage.py`, and the parent owns transactions. The
repository enforces at most one resolution, attempt, cleanup event, and
observation per project/Task/target generation despite the deliberately more
permissive physical indexes. Exact idempotency-digest replay returns the
existing row set; a different digest, extra row, ownership mismatch, or second
pending owner fails closed. `BEGIN IMMEDIATE` makes each same-generation
repository transaction atomic, while the retained Runner OS lock serializes
the complete reconciliation/T1/process/T2 route. A caller that cannot take
that lock performs no T1 and cannot launch a process.

Pending reconciliation proves the project-wide inventory using cardinality,
identity-type and anti-join predicates over resolutions, attempts, observations
and cleanup events. Orphans, foreign endpoints and missing/conflicting terminal
links cannot disappear from the absence proof. Only the resulting pending
generation receives full payload/authority validation; closed unrelated graphs
do not. Inventory enumeration remains necessary work that can grow with stored
rows. It is distinct from the removed whole-history semantic decoding and
digest checks. A second pending owner fails closed before T1.

The parent supplies one fresh 16-lowercase-hex token to each pure
`generate_runner_id` call. A resolution uses the target-plan seal and the
manifest-bound `RunnerImplementationIdentity`. At preparation, the service
captures `current_runner_policy_digest()` from `verification_runner_runtime.py`:
`sys.platform` values `linux|darwin` select POSIX and all other values select
the legacy Windows label. This observation admits no runtime launch.
The captured [policy identity](runner-execution-specification.md#runner-policy-and-accounting)
is persisted in the existing resolution field and passed unchanged from intent
to the process request. Prepared-basis revalidation, pre/post-process freshness,
terminal mapping, and live current-basis selection require policy equality.
Stored-history reads validate the captured graph without current-OS selection.
`runner_implementation_digest` separately binds the strict current
release-manifest identity. The process layer has
no durable canonical runtime digest, so `runtime_digest` is always null in the
resolution and Runner source projection; the implementation digest and fixed
policy label are the only durable execution identities.

For an admitted attempt, the service alone owns this sequence under the one
zero-wait Runner lock already acquired before T1:

```text
reconcile pending DB state and the fixed filesystem inventory
commit atomic T1 and close its SQLite writer
create the exact attempt target/scratch tree
materialize the admitted target and build the closed process request
call the process adapter with the once-observed fixed executable
consume one accepted RunnerProcessResultV1
prove process_zero + handles_closed + raw_output_discarded
prove exact attempt/quarantine absence through lifecycle cleanup
append one terminal graph, or fail closed without an observation
```

The terminal mapper copies `outcome`, `reason`, `launch_state`, ordered step
summary, duration, and optional accounting from the accepted process result without
adding a code. `launch_state=launched` maps to `route=runner`; `no_launch` maps
to `route=m21_fallback`. `complete_plan` is one only for a launched pass with
null reason, the complete planned ordinal set, every step passing, and no
failed ordinal. A definite post-intent runtime admission failure maps to
`blocked_prelaunch/runtime_unavailable/no_launch`; a definite tree,
materialization, or request-setup failure maps to
`blocked_prelaunch/process_setup_failed/no_launch` only after tree absence is
proved. `cleanup_failed` and any incomplete process/privacy/lifecycle proof
are not persistable observations.

One terminal repository transaction inserts exactly the observation, its
`attempt_cleanup_succeeded` event pointing to that observation, one
`runner_observation` Evidence Reference, and one verification-criterion link.
`evidence_ledger.py` admits this source only from the internal Runner dispatch,
derives `machine_observed/verification_runner/1`, recomputes the existing
sanitized source projection and digest, and rejects a caller-selected
assurance, producer, source, or criterion. The terminal transaction itself
creates no completion cycle or Bundle, advances neither Evidence nor Viewer
generation, and never creates a Verification Receipt. For
`gate_eligibility_version=0`, the Reference and link remain standalone audit
history and are never a Bundle member, completion basis, or Evidence JSON
source. For a schema-v21/v22 `gate_eligibility_version=1` qualifying pass, later
completion capture selects that exact stored observation, Reference, and link;
`evidence_projection.py` reuses the existing Reference and link as Bundle
members and emits only the sanitized projection in Bundle v2. The closed
no-launch fallback adds no Runner member, and every other terminal blocks
completion.

The service constructs the four T2 records once. Its writable connection opens
with zero SQLite timeout for connection validation, writer admission and commit.
A native `SQLITE_BUSY`
before the terminal append has started, or one inside a still-active append
transaction whose rollback succeeds, permits another save. Between attempts it
closes the connection and waits under the existing Runner lock. The delay
doubles from one second up to eight seconds. Each retry rechecks the physical
basis, comparing each stable identity as soon as it is captured. An unavailable
capture leaves the intent pending. If Git observation fails during copying or
prelaunch revalidation, lifecycle cleans the owned tree before returning the
pending intent. The writer validates
the project and target, including the first database comparison after process
exit. This keeps an exclusive database lock from stranding the result before
terminal admission. The standard interruption path or delegated shutdown ends
the wait. Delegated backoff waits on the shutdown event. The service checks
shutdown after the physical observation, after writer admission and before
commit for both terminal and cleanup-only writes reached by a retry. The
process result, timestamps and evidence IDs stay with that live call. An
ambiguous commit or any other storage failure takes the existing error path.

Restart reads immutable DB state before filesystem mutation. An attempt intent
without an observation is never relaunched. The service asks lifecycle to
remove only its exact known tree and, when absence is proved but the prior
process result is unknowable, appends only one cleanup event with null
`terminal_observation_id`. The cleanup-performing call then returns
`runner_state_invalid`, performs no new T1 or maintenance, and does not launch.
Storage classifies that old generation as complete `restart_cleaned`, not
pending. A later independent target-set call may create a new generation only
after the validator admits that exact cleanup-only predecessor, the pending
query returns zero attempts with neither observation nor cleanup event, and
the fixed inventory is empty. Target, authority, or installed-implementation
drift after intent takes the same cleanup-only route and then errors. A foreign
tree, simultaneous attempt/quarantine entries, more than one actual pending
attempt, unknown DB owner, root identity drift, or uncertain cleanup leaves
the attempt pending and fails closed.

Post-intent pending, basis drift, incomplete process proof, and cleanup or
terminal-state uncertainty use the existing sanitized `runner_state_invalid`
service failure; zero-wait lock contention uses `runner_busy`; a storage error
retains its existing code. These post-intent failures add no error code or
envelope member. The committed T1 target and intent survive a later service error.
Success and fallback perform exactly the existing one target-set post-commit
maintenance opportunity; a post-T1 error performs none and relies on the
already-advanced due state. Internal Runner writes add no maintenance call and
advance neither Evidence nor Viewer generation.

The shared Runner graph validator admits only the four states in the
[specification cardinality table](runner-execution-specification.md#parent-service-and-audit-graph). Every observation has exactly one matching
Reference/link and cleanup event; a cleanup-only event has a null terminal
observation; every pending intent has neither; all other combinations fail.
Schema v20 admits only `gate_eligibility_version=0`, Task marker `0`, and null
completion-cycle/Bundle Runner pointers. Schemas v21 and v22 retain that audit-only
shape and additionally admit the closed version-`1`/marker-`2` shape; only an
exact qualifying pass may bind its observation and the two pre-existing
evidence identities into completion, while fallback keeps the manual Receipt
basis and null Runner pointers. Viewer validates and discards Runner-only data.
Managed backup copies the SQLite rows but not the private Runner tree; recovery
therefore treats a restored pending intent as an unknown-result cleanup-only
case after proving physical absence. The service path adds no further schema
object, migration, public projection, Bundle format, Skill text, or manual
Receipt-gate behavior.

### Delegated Verification Worker

Reservation and T1 use the same fail-fast project/Task fence as the writers
of earlier effects. The existing project Runner inventory owner and Plan
transition lock, when required, precede that fence. Per-source or per-generation
effect leases and the non-waiting native transaction follow it. A fence
protects an actual reservation or native T1 through commit, with historical
records reread and individual historical handles closed as they are consumed.
Before a new reservation writes its subject or offer, a short native write
reservation compares the current local Task, Contract and execution authority
with the observation used to build that proposal. It also retains the existing
final native check for earlier effects when applicable. This local comparison
does not repeat external Git or Plan preparation under the native reservation.
It does not hold all earlier generation leases. Runner execution uses its
existing process and inventory ownership after the Task fence closes. The
terminal write acquires the fence independently before storing its observation,
cleanup event and native Evidence Reference. Contention releases the short
scope before the existing retry rules run. The operational markers and their
recovery behavior are defined by the [fixed state resolver](setup-state-design.md#fixed-state-resolver).

Historical admission wraps each native observation in
`verification_runner_repository.runner_history_snapshot`. This domain-owned
lexical scope batches the selected Task's Manifest/Reference validation,
Runner graphs and historical ownership/placement lookups on the caller's
connection. It preserves the independent Manifest/Reference starts and reverse
identity checks. Bounded chunks retain the existing domain validators; a failed
chunk supplies no cached facts and falls back to the original generation reader
so its failure order and reason remain authoritative.

The scope borrows the native read epoch observer without expanding structural
`same_read_fact` into domain caching. Connection identity, project/Task, generation
range, active transaction, write count, factories, schema/control state and
observer identity must still match. Bounded read-only CTEs may advance only the
domain scope's expected trace epoch. Writes, transaction controls, factory or
native callback/control changes revoke reuse; unknown connections fall back.
Exit releases the observer listener and all batched facts. Returned mutable
container projections are copied. Every historical generation still passes its
original semantic admission and operational proof checks. The final reservation
or T1 native transaction creates a separate scope and revalidates the history;
neither a prior scope nor a previous call supplies its proof. This schema40
optimization adds no persistent cache, native feed or OS continuity provider.

`delegated_runner_history` observes a predecessor occurrence in an already
admitted core snapshot. The native range reader and known operational
generations provide independent starts. For each generation the repository
validates the Artifact Manifest and its source Reference separately from the
Runner graph. If there is no Manifest, the observer also checks the selected
project, Task, and generation for a native Verification Receipt or its typed
Evidence Reference. Either can survive alone and indicates a missing capture.
The check uses the existing Receipt and Reference generation indexes. An
orphaned Reference can make the broader Task and graph validation unavailable.
The observer resolves this condition to `unresolved / missing_capture` before
using the graph or a prelaunch refusal. The observer matches any retained
offer or preparation to the historical owner, placement, target and subject.
A parent-managed preparation with a
matching intent and native Runner graph proves a snapshot attempt without a
worker attempt binding. With no Runner graph, the observer reads the physical
Packet under the admitted repository root and checks its bounded byte digest
against both operational records. It matches the Packet's Task, Contract,
target, execution and verification declaration, and the preparation's authority
and criteria IDs against the Manifest. An explicit waiver needs no native
verification criterion. A caller-attested pass needs the matching historical
Receipt and Reference, validated by Receipt ID in the same core snapshot. To
establish manual capture from that attestation, the repository's validated Task
read must match the Manifest ID and all target fields and show Runner basis
version `0`. The Manifest must carry a native subject binding. A migrated
capture can have version `0` alongside an older audit-only Runner graph. The
current Task's version describes its own target generation. For an attested
capture without that positive proof, the observer returns
`unresolved / historical_runner_record_missing` and leaves the Runner attempt
and outcome unset. The reason identifies a missing record to the later
admission check. Unavailable, unbound or Runner-backed Packet evidence also
leaves the capture unresolved. An unbound snapshot with a validated native graph and
no operational preparation supplies Runner facts and deliberately leaves its
origin ambiguous. The observation records the proof as `origin_evidence` so
later admission checks can distinguish `unbound_runner_graph` from a matched
offer, a bound preparation, and ordinary commit-target capture. A never-claimed
offer with a matching historical binding may coexist with those captures when
its attempt is distinct or the capture has independently bound verification
evidence. The unused offer supplies no proof of the capture's Runner origin. A cleanup linked to
the original attempt can settle the execution while its verification result
remains unknown. Review, registration, Git publication and Task completion
each require their own evidence. The observation writes no effects.
The bound Packet's `runner_observation` source is checked before the ordinary
graphless-target branch. It supplies only an unresolved missing-graph hint,
without treating its saved verdict as native cleanup evidence. This applies
to commits as well as snapshots. For opaque native targets the validated
Manifest kind independently excludes Runner eligibility; an unused offer is
then checked by its existing historical binding and phase. A claimed offer
does not qualify. The compatibility `completed_manual_capture` argument is
accepted but is not used to infer any Runner fact or unresolved reason.

The same observer authenticates a manual preparation against its historical
owner, placement, native Manifest and physical Packet. Its absence of an
automatic finalization intent is normal.
The native subject's capture-binding digest must match the preparation's
closed `FinalizationBasis` fields excluding the Manifest ID, with the parent
session mapped to the capture's parent thread. This reuses the original
`binding_digest` encoding without needing the commit subject. A later valid
preparation with a different original binding cannot prove Runner origin.
The observer separates a supplied preparation's validity from proof of Runner
origin. It selects that independent origin before requiring the preparation
to supply the original binding. A later authenticated
manual Packet need not supply an origin already proved by the original offer,
and cannot cancel those facts. Without an independent origin it still cannot
borrow the original capture's binding. Packet validity remains required.
For a parent-managed integrated preparation, the already authenticated
preparation/intent pair supplies that binding instead. Both attested routes
still require the current native subject-bound marker-zero capture.
An ordinary commit target with its native graph keeps `ordinary_capture` when
a valid manual Packet accompanies it. Without a graph, both Runner-addressable
target kinds require independent no-Runner evidence. A caller-attested commit
does not gain that evidence from its kind or a completed Cycle; pure manual
capture and a fallback with lost records remain indistinguishable.
An unbound graph remains `unbound_runner_graph` even when a valid manual
preparation exists; that preparation supplies no missing original owner.
An authenticated manual waiver without a subject binding still independently
excludes Runner eligibility; its origin evidence is `ordinary_capture`.
The caller can supply the previously
observed Packet so a short native recheck performs no filesystem or Git read.
Without a graph, a caller attestation still requires the existing positive
manual-capture proof. Neither the manual route nor a matching completion Cycle
supplies that proof. For a direct Runner-addressable capture without a subject or operational
preparation, the absence of a verification criterion independently excludes
Runner eligibility. A required-verification capture does not gain that proof
from a completion Cycle or the absence of a Preparation. Completion proves no
Runner origin or cleanup. The existing result
fields keep the verified Runner outcome, origin evidence and unresolved reason
separate for the later common admission caller; this read starts no process.

A `manual` preparation binds its physical Packet, original ownership and
placement to the same native Manifest and criteria. Its route does not require
an automatic offer or finalization intent. Typed non-snapshot capture and
independently proven manual snapshots retain their original meaning; the
snapshot's missing-Runner ambiguity still requires the existing proof or hold.
The common predecessor reader checks manual request rounds and issued originals
through the same historical handoff readers, and uses
`observe_original_registrations` for complete initial and continued registration
facts. It rechecks those native facts in the short writer. It does not construct
automatic finalization rounds for a manual source or infer a complete original
batch from a completion Cycle. For an unsubmitted initial round, the adapter
uses the reader's complete-continuation proof together with the existing
paired-absence check on every initial original and sidecar. Those entry
observations remain in the enclosing local confirmation; saved unregistered
material and partial pairs do not qualify. The existing common material and unsettled-effect
decisions consume these facts at both entries.

`delegated_review_history` takes the original worker progress after the
caller has authenticated historical ownership and placement. Its read-only
repositories select the original preparation by ID and match the launch
inventory to the preparation, Packet digest and each issued request digest.
The reader checks collected records against the issued basis and binds each
tracked record to its launch slot. It checks the original Packet and uses the
bounded original decoder on every recorded publication. The reader observes
the issued directory across the Packet and original reads, sidecar entry
checks, and the final preparation, launch and collection journal reads. Windows retains
the physical directory path and observes its native change handle. Linux
uses inotify on the opened directory, and macOS observes the opened
directory with kqueue. POSIX entry and file reads use that directory
descriptor. All platforms retain the guarded files through the closing
namespace check and compare their physical identities across slots.
The shared Git ignore checker checks the issued Packet and every issued
original path together at entry and after the last journal read. The reader then
rechecks the physical conditions and identity of each retained descriptor
and its issued directory entry, comparing before and after with the same
stat API.
Namespace changes or an unavailable observation discard that batch of
facts. The file-content protection used by Git recovery also protects
these reads for the duration of the batch. The worker writes only the
original. The derived sidecar name is checked for physical presence within
the same window. An entry there is residue and its contents are never read.
Matching bytes leave an unknown publication unsettled.

The host reader takes the issued reviewer, first turn and historical path
hash. It reads only the chat and turn metadata. The caller performs that
lookup outside DB transactions and supplies its result with the attempt,
preparation, dispatch, request digest, reviewer, turn and historical path binding. The next
local observation applies it only to the matching assignment. A saved
terminal observation remains available if the lookup is unavailable. A
confirmed conflicting lookup leaves the observed terminal unresolved.
Both entries partition host observations once by preparation, retaining
duplicates for exact assignment checks. Transport failure preserves saved
terminal evidence. Both adapters classify a malformed returned page,
including a non-object result in a matching success, as a conflict. The bounded
history reader keeps the later completed turn ID separate from the first
turn's status. Initial answer collection still requires a sole turn.
For each registered supplement, the slot reader checks the exclusive
boundary against the issued assignment independently of host availability.
Each confirmed history must contain exactly the expected turns.
The validated continuation graph includes a superseded source result only
when a registered descendant consumed its capture. Match the ordered
reviewers of every integrated round to the native selection before
following captures. Check the source identity and digest and pin the source
Receipt in the existing dispatch check repeated under the admission lock.
Both host adapters recognize the exact before-first-message error for the
assigned thread. An absent or null error data field contradicts an issued
turn. Only the form with no data field can prove emptiness before dispatch.
Validate returned directory metadata against the historical path hash
before reading turns. An encoding failure here is a conflict. Retain
active status across a failed page read.
For registered worker supplements, recompose the submitted batch from the
issued originals and compare its digest and ordered dispatch entries.
Before finalizer acknowledgement, locate sources by native Receipt and
source slot and recover retained heads at the original insertion boundary.
Inspection leaves the journal unchanged. Pin the batch through the locked
read. For captured answers also compare the frozen source projection and
consumer slot by Receipt in both reads.
The per-slot result preserves worker readback status, save phase, physical
original status and the verdict of a validated saved answer. It uses the
historical collection basis. An earlier worker binding mismatch stays as a
separate fact. Later metadata alone leaves an unanswered slot unsettled,
while authentic publication and readback on the same assignment can
establish recovery. The existing native writer owns registration.

`delegated_registration_history` consumes the authenticated historical
preparation, available request and finalization rounds, and already observed
originals. It shares the exact native dispatch reader and existing
Evidence and continuation validators. The registration repository starts
from Task-scoped Receipts and References, indexed dispatch headers, and
independently indexed entries and sources. It groups candidates by generation
and validates a selected generation in the caller's core read. A reverse
Receipt link also exposes a wrongly owned or orphaned dispatch. Presence in
only part of this inventory supplies no proof of settlement. The shared
dispatch validator binds every entry to the same header and submission
digest, including legacy entries that have no collected source row. The
observer validates Task and generation Receipt ownership before checking
round, preparation, request and Manifest bindings. Those later checks can
leave a round unresolved while preserving the independently validated Receipts.

The observer binds an initial worker registration to its observed slot,
reviewer, first turn, message, request and original digest even when a
continuation captured that answer. The captured source also supplies its
issued dispatch identity. An initial batch accounts for the same number of
entries as the authenticated issued worker slots or parent original locations
when neither preparation nor a finalization journal remains. Parent-collected initial and continuation sources
share the existing handoff reader's physical projection. The initial source
uses the issued preparation and packet with the physical binding, and a capture
also matches its historical metadata. Saved collected originals use the
retained, noncurrent admission for historical readback. When tracking is
invalidated, the observer also checks the retained submission digest and any
local Receipt claim against the exact native dispatch. A native Receipt can
confirm a dispatched or unknown local acknowledgement. Current collection and
registration admission still reject invalidated tracking. Looking up a past
Packet for an ordinary finalization report uses the original locators and
regular tracking eligibility. Only historical consumers can opt into deeper
readback and must check the native registration before using those originals.
A Git ignore lookup timeout in the
historical original or rejection-fence reader is an unavailable observation,
distinct from a confirmed missing original. Original and legacy Packet
absence use the existing parent and entry observations. A loss detected after
an entry was seen remains unavailable. Native source
basis and retained captures preserve their source when a continuation changes
the consumer slot. Native judgments supply the effective heads separately from
the original batch's Receipt IDs and verdicts. The selected and captured
Receipts' native insertion boundary identifies the preceding graph. The
observer shares the writer's retained-head selection and removes Receipts
supplied by the batch, including an initial revision inserted earlier in the
same legacy registration. Judgment links select the heads, including when
Receipts share a timestamp.
Legacy-only batches also match bound Receipts to the retained and selected
original locations in transport order. For a collected dispatch, each journal
location must match its entry's source Packet and original slot in dispatch
order. The observer consumes the existing handoff reader's historical source
projection for the selected continuations and retained originals from prior
continuations. It checks issued path, original digest and reviewer binding and
preserves the native Receipt inventory on an unavailable or conflicting read.
The core reader validates Receipt candidates in bounded groups. On a confirmed
inconsistency it checks smaller groups in the same admitted snapshot to retain
provable Receipts. An orphaned entry or Reference cannot create a Receipt.
An unavailable query leaves the round unsettled and any already validated
Receipts remain available to the caller.
Each collected Receipt in the historical projection must have its native
session row. The writer's earlier provenance validation can run before that
row is inserted in the same write transaction. A history read only uses the
final Receipt with its binding. The admitted read selects continuation rows
once for the requested span and validates each generation's partition with the
existing continuation validator. One invalid generation does not invalidate an
independently read generation. The inventory belongs to that read snapshot.
The historical original reader also lends the registration tuple from the
same before-and-after source read. The observer compares it to the exact
native dispatch. This observation stays outside the submission frame and
saved-original digest and carries no current collection or report authority.
Continuation coverage uses the authenticated initial publication's slot count
and reconstructs retained heads with the registration writer's judgment
selection. The observer first separates a native initial batch from
continuation dispatches. It checks the initial originals independently and
adds each later continuation's verified originals only after that round has
settled. Coverage counts only distinct reviewers with this round's verified
original or a retained original already proved by those earlier checks. The
full retained head set is still used to verify the writer's journal, including
heads that contribute no slot proof. A collected round must cover the issuance exactly. The legacy
writer permits at least the issued count when batch membership is proven.
These checks do not require a continuation finalization journal.
Past-material checks preserve the Git ignore lookup result from the Packet,
original and sidecar through the historical observation boundary. The worker
slot observation carries confirmed Git refusal alongside its permission status.
The shared initial-source check treats that refusal as a conflict in both
initial and continuation registration. Physical access denial and unavailable
Git observations remain unavailable to that check. Initial and
continuation observations collect the actual Packet and result paths from
each successfully read original. The legacy reader also records the physical
sidecar it consumed. The shared closing Git query uses those paths together
after reading the group. The historical rejection fence submits the actual
Packet and original paths returned by all its source checks to the same
closing query. A confirmed refusal cannot grant authority. An inconclusive
lookup may be observed again.
The collected-history observer shares the extended transport order predicate
to check the same batch even without journal locations. It checks a noncaptured
late initial actor against all native selections through the registration
round, including superseded selections. A legacy initial Packet
leaves the exact output to the reviewer. The
historical original reader verifies its Packet digest and uses the handoff's
bounded original and session sidecar validation to observe the result path,
reviewer and original digest. Both continuation formats use this observation
to identify a unique saved location for each late legacy initial original
against its native Receipt. This check also applies to manual continuation
registration. A collected dispatch records its complete batch. A pure
legacy writer records selected and captured origins, while initial Receipts
carry no continuation membership. When a missing journal prevents proof of
the whole batch, the observer retains the individually observed native
Receipts and reports unproven attribution. Insertion order alone supplies
no membership proof. A late initial collected original's source registration
is accounted for by its exact continuation dispatch.
If a legacy manual initial round has no finalization journal or has an
integrated journal whose registration is not started and has no originals,
the observer matches an authenticated preparation and all issued originals
in path order to unique native handoff bindings. The initial and continuation
checks exclude a Receipt whose session is outside a complete set of issued
originals. The excluded Receipt remains an individual registration and can
remain an effective judgment without supplying an issued slot. A Receipt
that could belong to an unread or conflicting slot leaves its batch unsettled.
Native dispatch entries
establish which initial-origin Receipts belong to a continuation. A typed
reassessment prior and its native judgment link can establish that an
initial Receipt preceded a competing round. Only a native prior explicitly
linked by the round supplies this temporal boundary. Within the same read
snapshot the ordinary Receipt insert order also places earlier Receipts before
that boundary. Binding-aware Setup migrations preserve those row identities
and the managed backup/restore path copies them in the SQLite image. The
observer checks earlier competing rounds before considering later priors.
Neither an insertion position by itself nor a shared timestamp establishes
legacy batch membership. A physical legacy original can carry a conditional
approval requirement. The observer accepts it only with a native fallback
PASS whose user approval, reviewer key, session and original digest match the
same target and execution. When a pure legacy continuation
leaves membership ambiguous, the original registrations remain individually
visible and the round remains unresolved.
`observe_manual_registrations` supplies the same complete registration facts to
manual-review settlement callers. It consumes the authenticated Preparation,
initial and continuation original observations, and the existing registration
reader's aggregate result. A recorded continuation already proves its issued
coverage; the adapter does not count or reconstruct that coverage again. It
preserves the initial paths whose originals the shared reader matched to a native
initial or continuation batch. It does not turn those continuation sources into
an initial registration. For unadopted initial paths it requires the matched
Packet and the shared physical presence observation's paired result/sidecar
absence. Registered collected originals use their actual protocol and need no
legacy sidecar. A proven retired initial round keeps its replacement settlement.
The shared registration result's `registered_initial_paths` contains only paths
already attributed by the verified initial batch or a successful continuation.
`observe_initial_result_presence` separately observes unused result/sidecar
locations without decoding a registered collected answer as legacy data.
Its Git observation retains the existing Packet/result exclusion requirements.
A sidecar's physical absence does not add a new Git exclusion requirement for
that unused name; no sidecar bytes are read or written by this observation.
A saved unregistered pair, half pair or unproven attribution cannot establish
settlement. The caller can retain these physical observations for a short native
recheck. This adapter performs no filesystem, Git, Runner or completion effect
and preserves individually verified Receipts on unresolved or unavailable reads.
The shared admission caller retains the initial physical presence observation
alongside its original observations and passes them to this adapter at both
reservation and T1. It does not repeat the adapter's round-state rules. An
authenticated manual Preparation can coexist with independently established
ordinary or unbound Runner origin; its manual registration is checked without
changing that separate origin result. An unresolved Runner origin still stops
admission before manual registration can authorize a new effect.

An explicit rejection fence consumes the shared source reader's observation
of the old identities, saved bytes and registration phases. Retirement also
requires native absence of the old effects and a matching successor.
When both finalization records remain available, the successor carries the
exact prior dispatching sequence or an absent marker for an undispatched round,
matching the finalization journal writer.
The rejected actors, the complete healthy capture set and verified earlier
registrations account for every originally issued slot. Across consecutive
replacements, each link preserves the healthy original and old registration
tuple. The latest replacement owns the archived tuple and terminal Receipt.
Earlier replaced rounds keep their own empty registration projections.
If the initial preparation was lost, the legacy initial journal must match
its retained target, Manifest, and historical owner and path binding. The
reader compares the complete original inventory in issued path order before
assigning Receipt IDs to that initial round. Issuance and registration keep
their existing writers.

`review_capture_origin` encodes and verifies the native manual-capture reference
in the existing immutable Manifest column. `reviews._persist_review_target_capture`
writes it only for a complete Git snapshot with Runner basis zero and no
reserved integrated subject. Its canonical header is checked independently of
the current Task target, so procedure invalidation cannot erase that observation.
`delegated_runner_history.observe_original_runner` recognizes it only after
validating the native Manifest/Reference and reading the Runner graph. A graph
or a bound Packet identifying a Runner never becomes manual absence. NULL,
migrated and mismatched references retain their previous unresolved treatment.
The common independent-capture reader distinguishes a bare, unissued manual
capture from work with verification, review, continuation, preparation or
completion effects. Only the bare capture is excluded from the duplicate
material restriction for its first automatic verification. Reservation and T1
use this same reader and retain their separate locked native rechecks.

`prior_notice_admission` checks historical failure notices for the same
parent and Task at offer reservation and again before native Runner admission.
It uses the canonical prior-offer discovery and also checks orphaned journal
sidecars and independently discovered operational generations. Native generation
discovery starts with the existing Runner history and also checks native
continuations, collection and completion. Prior offer state uses the same
settlement predicate as reservation. The historical Runner reader establishes
an independently settled native capture even when no offer was retained.
For an unused offer it checks that the capture used a separate attempt.
Without an offer the identified capture still needs matching ownership and
placement history and proof of any surviving downstream operation. The native
completion reader validates the old target and its typed evidence. A native
manual completion matching a direct snapshot Manifest with no integrated
subject can settle the snapshot when no preparation, Runner graph or other
unexplained effect survives. The completion repository classifies a validated
unlinked Cycle by its immutable pre-ownership source. Only the independently
settled manual path can use that evidence without an execution link. It reads
the surviving target and native effects without deriving current ownership.
Additional standalone positive judgments use the existing Receipt shape and
tier validators on that exact completed target. This includes a valid fallback
or Tier 0 waiver outside the selected gate Receipts. Issued-slot attribution
still uses the original assignment and source evidence.
Git completions separately prove the old
publication. For every settled
offer the admission reads any associated finalization journal and rejects
an unsettled registration, Git publication or completion. A separate
automatic recovery journal must match the original offer, its bound
preparation and the existing historical reviewer-slot observation. Its
notification state is independent of an exact Git publication and native
completion that settle the recovered work after a formal reopen. If the old
publication succeeded, exact typed completion of that commit through the
manual path is sufficient even when the automatic completion phase never
began. The historical Git check and the locked native proof still apply.
For ordinary delegation and automatic recovery, an accepted attention notice
awaiting receipt needs independent proof of the old slots and subsequent
effects. An unconfirmed delivery remains unresolved while no exact completion
or valid later decision settles it.
When a changed-target request has a different base,
validated historical Manifest entries are compared with the current staged
Artifact entries, independently of the snapshot fingerprint. If a refused
offer never captured a Manifest, compare the candidate delta on the immutable
original base against the offer's staged fingerprint. An independently
discovered Runner snapshot or a proven manual Git snapshot participates in the
same material comparison. For manual capture, the existing source validator
proves the Manifest through exact completion or matching parent-managed preparation.
Explicit same-target re-review uses the exact predecessor binding and still
checks the settlement and attribution of every relevant historical effect.
The shared name inventory selects prior operational paths for the current
parent and for historical parents identified by the Task's native execution
ownership history. Each selected operation still verifies
its original owner and placement. Historical parents' saved reviewer evidence
contributes to settlement without granting a host observation to the new owner.
An earlier version-zero Verification Receipt alongside a confirmed absence of
its capture, References and other effects leaves no earlier Runner effect to
reconcile. An issued recovery's effective notification supplies the same
initial registration proof as an original notification when admission relies on it.
`prior_notice_repository` checks the matching terminal Runner observation,
cleanup, and native collection and review records. For parent-managed recovery,
the admission check also opens the preparation and finalization records and
compares the saved original answers with native registration identities.
The same continuation reader checks parent-managed recovery and intervening
settled offer records, including a notice received or rejected before parent
recovery. A continuation transition must match the native continuation and
finalization round. A settled round uses its exact entry in the Task-wide
request history, Packet and bound cleanup. Both the current request read and
the retained-history read pass the actual attempt number to the same cleanup
observer. Each retained managed wait occurrence uses the existing worker stop,
timer and send observations, including an exact direct record that proves
settlement before the request phase changes to closed. A settled direct record
supplies its original binding for the Manifest, ownership, placement and
strictly earlier generation checks, even in the current placement. The same
native binding is verified again at the short core write boundary. For a
closed request before worker preparation, the reader reconstructs the wait
identity against the historical Manifest and ownership in the same placement
and checks the absence of direct database, writer lease and SQLite sidecars.
Without a controller, the request digest can match a strictly earlier
Manifest and its original recorded Task execution and ownership generation in
the current placement. The same match is recomputed inside the short core write
boundary. An existing controller must match the request. When the placement
differs, exact bound controller/direct readback
identifies the historical target and placement to recheck through the existing
Manifest and ownership history, including inside the short core write boundary.
Its earlier publication never implies direct issuance, which
persists the worker record and writer lease before arming or starting the
thread. Partial direct residue keeps the occurrence unresolved.
The managed stop writer
records that closure after verified deletion of the timer. The latest request
phase does not stand in for a previous occurrence. A durable fence is visible
before the native round exists.
The original Runner reader also observes admitted intervening offers, regardless
of delivery state, through terminal or restart cleanup. The canonical source
journal inventory is reconciled with the issued preparation and continuation
slots for the old generation. Proven pending cleanup or a still-running assigned
initial turn retains the existing reconciliation result through both entrypoints.
The Runner's earlier inventory guard can establish the same outcome for the
known earlier pending attempt of this Task before calling shared admission.
The guard keeps unknown or other-Task inventory under its existing rejection.
A failed publication with its reserved output
directory still present needs the original intent and full Packet identity.
Absence of that directory retains the first missing entry and its physical
parent identities for the short local recheck.
An issued preparation still needs a matching locator or historical source
records that bind its exact ID to the intent, Packet and native capture. An
interrupted preparation may retain only a
matching unissued collection with the canonical initial slot values. Saved
originals are checked at their frozen destinations and against the same
attempt's completed-turn observation, including compatibility collection
before registration starts. An outstanding collection dispatch needs its exact native
inventory and Receipt. A retired dispatch needs the existing replacement
audit, the linked local round, a ready successor with native results and
continued absence of the retired dispatch inventory. Every replacement in a
chain checks its complete native capture and earlier dispatches. The original
source can retain the old registration tuple against the final consumer only.
This uses the same
historical source reader for parent-managed recovery and intervening offers.
The same legacy and collected original readers check successful finalization
rounds against their ordered native Receipt identities. For a manually
submitted legacy initial round, the shared historical registration reader
matches the issued physical originals even when the finalization journal
remains `not_started`. The core callback rechecks the same native registration
and judgment bindings using the retained physical observation. Its selection
distinguishes earlier Receipts retained by a continuation from new Receipts
registered in that continuation. A retained Receipt with a verified original
can participate in proving an initial batch when its other initial
registrations require attribution. When successful
finalization or parent recovery uses a collected Receipt to establish
settlement, the explicit historical read carries the source registration tuple.
The native entry must match that source and its dispatch digest. The recheck
also binds the exact Receipt when the source has no acknowledgement yet.
No registration tuple is required to read an ordinary original inventory.
For a lost registration
acknowledgement the reader observes those bindings and recomposes a collected
batch from the exact retained originals, continuation and source records.
The native batch has to match the complete ordered inventory. It leaves the
operational phase intact. The original reader explicitly admits historical
readback for this reconciliation. An issued legacy original that requires
approval uses the shared native Receipt projection and its exact target,
execution, reviewer and digest binding. The reader confirms the same original
again with that approval, and the short core recheck verifies the same Receipt.
The historical preparation uses the Finalizer's
reviewer history rule and the shared effective judgment and Finding gate.
An earlier failure requires a matching registered successor of the same actor.
An all-completed turn mismatch requires that actor's exact effective judgment.
A successful finalization completion stage needs the validated native
completion cycle, including the exact target, execution and published commit.
The cycle's revision and hash must both match the effect root's published
commit, including the saved revision of an ordinary Git publication.
The historical original branch may have advanced beyond that exact commit;
its verified ancestry, immutable commit material and native completion cycle
establish publication. Current-result replay retains its own exact-tip check.
The gate, registration and completion evidence are part of the core recheck.
Retired unsubmitted slots and unsubmitted initial slots covered by a complete
registered continuation use the same paired original and sidecar absence
observation used by continuation. A later judgment can have the same original
bytes and actor as an earlier round while using its own Receipt. Saved or
uncertain publication still requires its own proof.
Parent recovery and intervening-offer admission use the same retained-original
check. The historical reader follows each retained Receipt to its initial or
earlier continuation issuance and checks the saved original and its metadata.
The corresponding native judgment, origin and binding survive into the short
core recheck. A head considered by the review gate fills an issued slot only
when this read confirms the original.
Operational reads and Plan, Git and preparation checks precede the short core
writer boundaries. The reservation and T1 use the same independent history
reader, each with a fresh inventory of operational names. The operational
reader opens only the records selected for the parent, Task and relevant
generations. Native discovery includes the proposed generation. The same core
facts are rechecked during reservation and in the transaction recording T1,
before a new claim or launch intent. Prior notification and current operation
settlement use separate observations. Compare the native Receipt set, including
receipts without a dispatch, with the originals, retained registrations or exact
completion evidence that explain it. Whether the old parent received a notice
does not alter this comparison. A later native completion that passes its
target, registration and publication checks also settles the earlier delivery
question before the repair-notice check selects a notification to rely on.
An unresolved original send is checked before the no-finalization branch can
return settled; Runner cleanup alone does not settle its delivery.
Cross-base material comparison checks both the staged delta and the full
stage-0 material. One index stream recomputes the existing fingerprints for
the distinct earlier bases, and must still match the observed current target.
The shared reader preserves a confirmed current-target mismatch as a typed
cause, including a mismatch wrapped by the manifest's repeated-read check.
Reservation keeps its target-mismatch code; authenticated intake maps
that cause to its existing target-changed response. Other Git read errors and
unresolved historical effects keep their existing classifications.
The Runner's local Git confirmation preserves a typed Git-input change or
unavailable cause without changing its public stale code. Prior admission
uses one classification boundary around the external read and the short
writer for each entry. When a Git-input observation fails, that boundary
first releases the Task fence and native transaction, then reobserves the
offered Git snapshot, missing output directories and exact review-output ignore permissions. Only
a confirmed target mismatch supplies the typed target-change cause. A
confirmed output exclusion withdrawal returns the existing ignore refusal;
an inconclusive observation remains unavailable. This read never renews
admission or retries the failed effect. Other Runner stale causes retain
their existing handling. The short confirmation callback runs no Git
subprocess or recovery read.
The shared response classifier retains the reserved-directory refusal and
its existing recovery guidance. The reservation CLI preserves the ignore
failure's observed/unavailable distinction in fixed public message text;
it keeps the existing error code and JSON fields.
Initial reservation checks opt into the transport's typed Git observation
for both missing directory names and every exact output file. An abnormal
exit or timeout cannot become a confirmed ignore refusal at that first read.
Authenticated intake supplies that same output-placement check to the common
external observation before each new effect boundary. Its retained physical
inputs are confirmed under the short writer; an already changed ignore rule
cannot bypass the check by becoming the initial observation's baseline.
The placement check also uses the shared handoff directory observer to retain
the first missing entry and existing parent identities. The existing local
confirmation rejects a newly present entry or changed parent without Git I/O.
The external classifier keeps a failed merge-status read separately typed
from other unavailable Git observations. Authenticated intake retains its
existing `target_unavailable` reason; a present marker retains target change.
The claim's existing failed transition accepts the confirmed ignore reason
after the native inspector establishes `not_admitted`. The repository's
closed reason set, fixed notification action and standard-entry rendering
preserve it through later reads, including after approved Plan publication.
Historical Runner inspection applies the `target_unavailable` checks to this
refusal and to a recorded automatic `runner_unavailable` failure. The worker
records the latter on reconciliation of a claimed offer with a native
`not_admitted` observation. An availability reply before claim creates no
such event. Both admission checks require the original ownership and placement,
no admission binding and no capture or dependent evidence. The shared admission
check cross-checks each unadmitted generation against the existing operation
and native evidence inventories, including preparation and finalization intents
whose registration has yet to start. Notification and follow-up checks still
apply independently. `target_changed` and
`handoff_unavailable` remain ambiguous after a lost acknowledgement.
When the same reason occupies issued review slots, the existing compact event
encoding preserves its logical value within the unchanged eight-slot byte bound.
Earlier publication history uses the observed
terminal ref and tip, with the same symbolic chain protected by the final local
recheck. The ordinary replay of an existing publication still checks its exact tip.
An accepted or received attention notice can retain an earlier
pending review result. The shared reader uses the exact assigned slot's
terminal and original evidence to settle that result. It preserves the
recorded notice and requires proof for every pending slot.
The canonical Cycle reader also identifies migrated partial audit rows. Those
rows establish no old operational effect and do not explain separate Runner,
preparation, continuation or registration records.
The operational reader first reads each parent's original record. It preserves
never-claimed offers with no related operational records separately from
later work on the same generation, including across executions of the same
parent. The authenticated intake validates its exact current offer before
adding historical physical observations. Its own journal is checked by the
intake and claim writer and may advance before T1 during Plan publication;
that authorized change is not a change to historical evidence. Other offers
and related operations retain their physical and native checks.
The offers' original ownership,
placement and distinct attempt IDs are checked in both native observations.
The other owner's operation, historical waits and the native generation keep
their existing settlement checks.
The native historical-parent selection checks earlier owners of the Task,
including executions that ended without completing it. The operation
inventory extends through the proposed generation. An earlier owner's records
on that boundary must match their old execution, ownership generation and
physical placement, including when the parent chat is unchanged. The replay
branch requires the offer's exact current execution, owner and placement.
The Task-wide request journal has its own discovery
route and can be present without a generation-specific journal.
A closed request can use its matching controller as historical binding proof
when direct records and their residues are absent. The native history check
then verifies that controller's original target, owner and placement.
A never-claimed proposal can remain there, but a matched unresolved claim
returns the existing original-operation reconciliation result.
When the canonical completion reader already proved a typed manual target
with no Runner or delegated preparation, the capture reader keeps that target
separate from a matching never-claimed offer.
The historical Packet reader retains confirmed verification input before the
short writer transaction. The transaction rechecks its native binding using
the observed Packet and the existing recent physical comparison. A busy
finalization read and unavailable registration inventory remain retryable
observations and cannot establish a mismatch.
If the standard entry has authority to add a missing Plan entry, it also checks
those facts in a separate short reservation that covers the atomic replacement.
Under the existing Runner and Plan locks, the service observes Git and Runner
material before acquiring the Task fence. Each attempt freshly observes its
applicable earlier effects. The short Task boundary checks the observed local
Git inputs, Plan and package identities and the current native authority. It
compares that observation's effect markers and rechecks native facts before
the reservation and T1. Markers do not qualify earlier effects by themselves.
The existing local Git observations are confirmed after the final native
history check at each of these boundaries. Authenticated admission follows
that Git check with the local Plan identity and digest check. Before an
optional publication it checks the observed source, then uses the expected
published digest at T1. The final Plan check does not repeat the wider
package inventory or run Git commands.
The shell takes the existing project Plan lock before the Task lock for a
new reservation. It confirms the observed Plan and package after the native
history and local Git checks and holds the Plan lock through the offer write.
Each new automatic write boundary reads the same three bounded Setup choices
after the local material confirmations and before marking or writing an
effect. This applies to offer reservation, optional Plan publication and T1.
For an authorized Plan update, its publisher completes its source and Git
checks before entering the short guard. The guard claims the attempt before
atomic replacement and retains the same Task fence through local Plan readback
and T1. Runner execution starts after the fence closes.
The replacement and T1 retain separate boundaries under the existing locks.
These observations leave the earlier transport and receipt facts intact.

The [successor admission design investigation](investigations/delegated-verification-redesign-2026-12-05/design.md)
records the design rationale and proposed later reuse of proven settlement.
The current admission reads the relevant history at both boundaries.

For an absent Task entry, `delegated_runner_plan.py` builds the exact candidate
from the approved procedure and the enabled Plan source. The shell binds the
candidate's raw and selected-entry digests with the current offer and, when
it would publish, the digest of the source before publication. An existing
entry's offer carries no publication authority and refuses if it is detached
before admission. In the
authenticated worker, `verification_runner_service.py` compares the current
Task, criterion, target and candidate under the Runner and project state
locks, calls the same physical Plan publisher, then reopens and revalidates
the saved Plan before recording the first launch intent. Starting the native
Runner with an existing Plan checks it against any current approved Task
procedure. Ordinary/manual target capture does not publish a Plan.

`review_handoff_preparation` dispatches the explicit integrated offer to
`delegated_verification`. Its call to `capture_delegated_runner_preflight`
returns the current native authority and the candidate's next generation and
eligible staged Runner material. The
offer reserves an attempt ID and binds the supplied commit subject before
any worker runs. Packet publication passes that subject to the finalization
intent. Re-presentation checks the stored offer against the reservation for
its exact binding. The worker checks again before claiming or running it.
Both ordinary and delegated subject reservation check the proposed target
generation against the wait binding's maximum before encoding the finalization
record. This gives an out-of-range proposal its own diagnostic and preserves
the original reservation on retry.
An older subjectless offer can proceed under its original admission checks
only when there is no conflicting reservation for that binding.
`project_server` consumes
the offer through its configured MCP session, validates executor metadata and
enabled policy, and binds the original parent and active caller turn.

`delegated_verification_repository` publishes the fully initialized immutable
offer without replacing an existing journal and stores bounded one-way
transitions under the canonical review-wait operational root. The
per-offer worker lease, conditional transitions and the existing Runner lock
serialize dispatch. The standard entry records the claim under the project
state lock before Plan publication or Runner intent. If the lock is busy,
the offer stays unclaimed and the parent receives a retryable refusal. A
Task fence conflict before claim likewise reports `busy` with `database_busy`
and keeps the original Offer available for re-presentation. A
new authenticated presentation of the same request uses the original
attempt ID. When the core has advanced past a never-claimed offer,
its `offered` journal has no effects to reconcile before preparing the next
generation in a fresh directory. A `claiming` journal can span a committed
Runner intent and retains the original reconciliation path. If the later
generation already has an offer, re-presentation checks that immutable offer
and returns its original attempt ID only on an exact match.
Preparation and the pre-claim worker check discover earlier original offer
names for this parent and Task through the fixed resolver. Directory conflict
checks validate the immutable offer with a query-only read and do not traverse
its transition history. The preceding generation's existing reconciliation
checks still read its full state. A confirmed directory reservation does not
depend on the physical path existing. The authenticated standard claim repeats
its existing Git target checks under the Runner and project locks before
reporting a collision. Recovery text is shared by the helper, authenticated
response and hook.
The two checks share the physical directory comparison. Windows compares
existing components by physical identity without traversing reparse points, and
compares missing components using the existing parent's case-sensitivity and
Windows ordinal name rules. POSIX compares the exact spelling. The offer keeps
its original directory string for strict replay and subsequent writes.
An explicitly requested independent re-review saves the selected predecessor
generation in the immutable offer. The predecessor must directly precede the
new target. At reservation and under the Runner admission lock the worker
checks the earlier journal and finalization record, matches the current Task
and registered physical originals, and requires settled effects. An existing
recovery journal supplies the review outcome only after its derived offer,
original Runner binding and turn, and published preparation match the
authenticated recovery. The physical originals and current registration are
checked through the same finalizer in both cases. Any issued original failure
notification has its own settlement check. When an attention notification
was received, the complete later collection and authenticated initial
registration supply the result. The finalizer confirms every original
reviewer's terminal observation and exact registered batch without writing a
delegated worker outcome. For a continuation, an exact native
registration, matching finalizer round and matching transition and request
records establish a result with no issued wait or an issued wait with proved
closure and settled effects. The existing authenticated continuation `resume`
can use the first route without issuing a host notification. The last
admission observation carries the preceding native continuation history and
registration to T1, including the initial batch if it separately justified
the late-answer path. The Runner compares those bindings and any required
prior-notice core proof on the same T1 connection before recording the review
target, resolution or attempt. The prior-notice Plan publication guard keeps
its existing boundary. Other operational writers retain their existing
locking rules. The original directory
identifies the earlier request. Before applying the next-generation selector
check, the standard entry matches a historical reservation to its original
arguments and capture basis and confirms the saved review result is settled.
An explicit selector for the next generation's predecessor with a previously
reserved directory produces the standard reserved-directory response.
For a recovered original, the immutable initial round identifies its published
preparation even after a continuation advances the journal pointer. The shell
identifies the original offer before checking replay authority. The shell and
hook share the current Task ownership, original Contract, execution, binding
and parent check. On the current staged basis, the same check compares Git
base, branch and staged fingerprint, including after collection attention and
late parent registration. It observes the saved candidate through the
existing Git publication check. An exact completed intent also matches that
publication to the recorded native completion and original ownership release.
The hook returns the original attempt
and transport. It binds the saved Packet path and digest to preparation and
initial intent before reading physical material. Missing Packet bytes on
that bound round leave registration unknown on either a current or a later
generation. The write-free replay pins its original record for the current
Task and Git projection. If the normal view cannot confirm a previously
registered batch, or a continuation advances before the projection closes,
the original readback checks the physical originals and exact source and
native registration for the pinned round. It can establish that report after
tracking is invalidated. The history reader retains the originals it
individually verifies before comparing source and native registration. An
unconfirmed report may supplement the normal read with those originals by
their saved paths. It keeps available summaries inline and separates the
registration result from the attempt and transport. A combination of partial
views does not establish a registered batch. New admission, effect execution
and confirmed registration still require physical material. The
related-evidence projection reads only the original round's confirmed IDs and
preserves the saved Finding states.
An authenticated continuation resume uses its own saved round even when the
same generation retains a recovered initial worker. The finalizer checks the
exact resume basis before registering originals or returning the round's report.
`run_delegated_verification` rechecks the fixed basis,
uses the reserved ID in T1, and signals durable worker acceptance after that
transaction commits. Intake checks the branch, index and pending merge again.
The admission check distinguishes a present merge marker from failure to
read its status. Both prevent a launch. The journal retains `target_changed`
for the present marker or `target_unavailable` for the failed read, so a
repeat presentation can report the same reason.
Process execution and T2 remain with the Runner service. A successful changed
target gets the ordinary target-set maintenance opportunity once on the fresh
execution path. Reconciliation reads the retained attempt without repeating
maintenance.
For delegation, the Runner service binds a launch guard to the current execution
context while calling the existing single process entry. The closed request and
its entry signature stay unchanged. After its native preparation, each step
enters the guard before `CreateProcessW` or `Popen`. The guard takes the
canonical project transition lock, disallows a pending package publication,
and verifies the worker's loaded deployment and the saved Runner implementation
against the physical package. Each step reads and verifies the release core
once. The verified file digests are used both for the saved Runner implementation
comparison and for the MCP startup source comparison. The latter checks the
observed physical Python inventory, captured imports and loaded schema separately.
The inventory rejects reparse entries without reading their bodies again.
The verified storage source digest binds the bytes from which the startup schema
was parsed. Each native step makes its own observation. Only a confirmed match
permits creation. The guard releases the lock when the native creation call returns, before waiting
for the process. The comparison time does not consume the step's execution
timeout. The [managed deployment update](release-install.md#managed-package-publication)
takes the same lock from the installed-core and destination checks through
publication and final manifest verification. The private incoming copy and
detached cleanup stay outside that lock.
A difference or failed comparison follows the existing prelaunch cleanup and
terminal observation rules using `runtime_unavailable` when the physical
basis can be confirmed. The original T1 is retained in either case. The
check does not interrupt a process already created. Ordinary local Runner
calls use their existing runtime checks.
`inspect_delegated_verification` reads only the matching attempt and current
basis for reconciliation. Claim, admission, publication and receipt are
separate facts. Restart never infers a PASS from an intent or cleanup event.
Concurrent presentations share the decision for the worker's current phase.
At the acknowledgement boundary the worker checks deployment once, as part
of the authority check following its active-parent read and immediately before
persisting acceptance. Before returning a positive decision, the service checks shutdown, deployment,
policy and project binding after the parent read and any preparation checks.
This also applies when a concurrent caller receives a shared worker decision.
On return from the Runner, the worker switches new callers to the reconciliation
decision before starting post-commit maintenance. When a journal observation
reports `SQLITE_BUSY`, the worker backs off and continues observing the same
attempt while authorized, even across consecutive busy reads. The delegated
journal also distinguishes a write blocked before its transaction begins or
rolled back after `SQLITE_BUSY`. The worker rereads the durable phase after
backoff. Only an unused intent permits publication or dispatch. A saved send
intent permits transport bookkeeping and receipt checks without another send.
Invalid journal contents, opt-out and a changed project binding have separate
outcomes. If recovery stops before publication, its reply cannot authorize the
parent to end.

`publish_pass_handoff` validates the current native observation and its
preparation binding, then reuses integrated Packet and finalization publication.
The offer's original branch, owner, execution, target and file slots constrain
both publication and recovery. After publication, the worker checks the
offer's branch, merge state, staged snapshot, original Runner attempt and
current preparation binding before marking the
preparation ready. Recovery also verifies the saved artifacts when the
publication result is unavailable. Publication checks the current project
binding and enabled policy before writing the Packet. This service never runs
a second source command. A confirmed target mismatch before publication begins
produces `target_changed`. The Git adapter distinguishes a confirmed
detached HEAD from an unavailable ref read at each bound branch check.
The staged snapshot reader also preserves confirmed index drift, including
intent-to-add. When a physical Git observation is unavailable during
reconciliation of an admitted Runner attempt, the existing backoff uses a
monotonic ten-minute deadline for the same journal phase. The Plan reader
preserves unavailable Git index and ignore observations for this comparison.
The shared handoff path check also distinguishes an unavailable Git response
from a confirmed ineligible destination. The worker uses this distinction
before publication and when reading back the original Packet after an interruption.
Temporary contention reading or updating the journal retains the deadline.
Once the worker can confirm the original phase and delivery authority, it
checks Git again. If Git remains unavailable at or after the deadline, the normal failure
transition records `git_reconciliation_required` after a fresh authority
and journal check. The original offer's send and receipt transitions deliver
the recovery instructions once. The worker does not count time during Runner
execution or infer an uninterrupted outage across a service restart.
Once publication has begun, the saved intent and
artifacts determine which effects require reconciliation.
The shared Runner gate owns the verification outcome and target comparison.
Packet preparation owns its public Task and Contract binding. The worker uses
the same distinction for fresh publication, recovery and ready re-presentation.
A change only to that binding explains stale review materials and preserves
the recorded PASS. A confirmed target change and an unavailable Git read keep
their respective recovery paths.
The shared gate distinguishes a confirmed no-launch fallback from a launched
failure or a missing terminal observation. The worker uses this distinction to
select the reason and next action in its parent notice.
An offer may record a separate grant for
[worker-launched initial review collection](review-completion-design.md#collected-answer-collection).
The grant follows that offer on replay. A ready preparation supplies the
review stage's input; the recorded Runner attempt remains the verification
basis throughout review collection.
The immutable `auto_finalize` selection additionally authorizes the worker
to continue from the confirmed originals into the existing initial-round
finalization intent. Older offers omit the selection. A completed Runner
attempt and a reviewer launch alone carry their original stopping points.
For a failure, `DelegatedVerificationHost` shares the managed host's bounded
parent observation and structured receipt reader. It admits only public reads
of the original parent and its single fixed failure message. A persisted
pre-send turn and the existing parent dispatch lease protect that one send.
Transient parent reads before the send retain the worker and use capped
backoff. While the parent is active, the worker checks deployment, policy and
project binding at the start and periodically during polling. The worker uses
the managed host's terminal-turn rule for the idle parent. Under the parent
dispatch lease it confirms that the turn still matches the initial read before
taking the Task fence. The short Task fence protects the local authority and
material checks and the send intent. The parent lease remains held at transport
after the Task fence is released.
For a fixed failure before preparation it uses the admitted offer and saved
failure phase directly. For an issued review result, the
[review delivery boundary](review-completion-design.md#collected-answer-collection)
checks the actual report materials. After intent commit the worker checks
shutdown and the monotonic deadline again before invoking the host.
The journal retains bounded identifiers, reason, transport outcome and observed
turn. A transport or receipt write can be recovered separately from dispatch.
Raw host responses, command output and chat bodies stay transient.

<a id="automatic-completion-comparison"></a>

### Automatic Completion Comparison

Use the [cutover criteria](runner-execution-specification.md#automatic-completion-cutover-criteria)
only for the isolated comparison. Keep the baseline revision and the candidate
separate. For each input below, replay the request before changing one input.
Observe calls **and** successful returns at process creation, batch registration,
Git publication and native completion. Compare those counts with actual attempts,
registered slots, refs and completion history. Count reviewer starts, sends and
receipts separately. A lost return is not proof that an operation failed.

#### Inputs and observations

The following are test methods in `test_delegated_verification_integration`
unless a different module is named. Preserve the inputs when replacing a
legacy assertion. Change its expectation only at the responsible unit's
isolated boundary, then at the standard entry on activation.

| Baseline test or fixture | What to compare |
|---|---|
| `test_standard_pipeline_counts_success_and_completed_replay`, `test_standard_pipeline_counts_failure_without_review_or_publication` | Compare success and exit 17, including replay. After the failure and confirmed receipt, change only the call and unused destination. Check refusal today, then one distinct attempt after cutover and no increment for its replay. |
| `test_delegated_verification_runner` rollback pair and `test_unknown_original_delivery_holds_reservation_and_authenticated_t1` | Separate confirmed absence of a launch from missing proof. Inject a conflicting intent after reservation as well as before it. Vary transport outcome independently of cleanup and outstanding business effects. |
| `test_standard_pipeline_counts_changed_target_after_unreceived_repair`, `test_standard_pipeline_rechecks_saved_sibling_at_reservation_and_t1` | Count prior reviewer reads with a registered pair. Separately interrupt readback, restore the exact sibling, then register. Test before and after registration. Exercise conflicting supplemental identity in collection and continuation even when intake stops reading old answers. |
| `test_standard_explicit_rereview_launches_new_reviewers_once_for_unchanged_snapshot`, `test_unknown_final_delivery_reconciles_completion_without_repeating_effects` | Compare a selected new round with inspection or continuation of the existing round. Lose the response after each recorded effect. Check the actual batch, published revision, completion and original notice before allowing remaining work. |
| `test_manual_verification_and_completion_do_not_write_a_missing_plan`, `test_review_finalization` manual and automatic low-finding control | Keep the same manual inputs. Compare Plan bytes, gate decisions, writes and the effect of a finding added immediately before completion. |
| `test_m244a_runner_acceptance` output-cap control, `test_delegated_verification_host` transport controls | Compare retained fields and allowed recipient. Inject private text in failed tests, compare selection and exit with standard unittest, and inspect both public projections without launching another verification. |
| `test_delegated_verification` Git outage deadline and `test_review_wait_managed` ten-minute check | Keep these clocks distinct. For the new handoff clock vary progress and liveness independently just before and at expiry. Race completion with expiry and deliver a late pass after restart. Count new issues and original notice slots. |

#### Measuring maintenance cost

Use the revision containing these controls and the fixed activation candidate.
Hold current owner, target, Plan, active operations and outstanding judgments
constant. In disposable projects vary only the number of settled generations
as specified in the [maintenance checks](automatic-completion-redesign-plan.md#maintainability).
Measure reservation and authenticated launch separately, including their
locked checks. Instrument the storage and host boundaries for listings,
original reads, reviewer lookups and writes. Count items as well as calls
so one batched scan cannot hide growth. Separate current checks from legacy
work. Inspect query plans for the actual lookup predicates. Compare cold
processes without relying on elapsed time or a warm cache.

For both revisions list the Python modules owning automatic admission,
progress, review dispatch, finalization and notification, including the
repositories they introduce. Count each file once using physical lines,
list direct imports between owners and locate every decision site for
retry, answer identity and notification eligibility. Report shared modules
separately and account for moved code. Trace the three example changes in
the maintenance checks to their affected owners. Explain retained dependencies
by the condition they enforce. Keep measurements with the Task evidence.

#### Self-host rehearsal

`test_self_host_verifies_and_publishes_candidate_without_replacing_running_package`
uses a disposable source installation, its own Git repository and initialized
project state. Stage a changed package module and corresponding manifest via
Git objects only. A private Runner step imports the candidate and checks its
digest. Each simulated reviewer reads the issued Packet and checks the changed
object identities. Compare the resulting commit tree with the preflight index,
the reported revision with HEAD and Task completion, and the physical module
and manifest with their original bytes after replay.

This exercises the deployed CLI, server, Runner and business database with
a simulated Desktop peer. It proves separation for a compatible staged
candidate. It does not exercise a live reviewer, schema upgrade or service
reload. A mixed deployment must still refuse launch. Repeat with the actual
candidate and follow the [operational cutover](automatic-completion-redesign-plan.md#cutover)
only after the old service has completed and reported the candidate.

## Conditional Runner Execution Design

For [R3](automatic-completion-redesign-plan.md#runner-execution), replace
whole-file capture at execution with a lookup through the [procedure repository](database-design.md#conditional-runner-storage).
Use one selector for preview, reservation, manual dispatch, authenticated
capture and the completion reader. Preview and replay have no write branch.
Validate the current marker and its required graph before selection and
again in the capture transaction, including ordinary capture. Both
checks retain the distinction between pending work and a settled
result whose basis no longer matches. At the
addressed generation marker 0 admits an absent graph or an audit-only
graph. Marker 2 requires an intact gate-eligible graph. A scan for
pending attempts cannot establish either condition. Reuse the
procedure validated with the graph only within that database snapshot.
Check the reservation right and read the graph and procedure together.
Close the SQLite reader before checking the physical grant and its Git
prerequisites. Use the selected values as expectations for the locked
capture comparison. A concurrent change cannot grant execution.
The initial bind is the sole expected selection change at first capture.

For a selected manual Git target, defer the unsupported-entry decision
until the identified stream satisfies the structural limits and the
local blobs fit the material budget. Count repeated blobs at every path.
Gitlinks refer to external commits and supply no local blob. Reuse the
ordinary material preflight on supported trees. Preserve the Git input
observation through a records-only capture as well.

Build one immutable execution request from the validated steps. Reuse
the [native executable observer](#typed-process-value-boundary) when
building that request. Keep its path in memory only. Carry the binding,
target, Runner implementation and policy through the worker.
Immediately before **each** native creation, revalidate that binding,
procedure, effective grant, ownership, execution rights, implementation,
policy and material. At capture, launch and review handoff, observe Git
inputs before checking effective permission. Verify the package and Git
material outside the project and Task locks. Under both locks, confirm
the retained inputs and check for a pending deployment. After the
database check, compare the retained manifest, core file identities and
inventory again together with the Plan and Git inputs before each
creation and automatic review handoff. Serialize the final comparison
through creation with the withdrawal writers. Release
the locks before waiting. Keep SQLite writers outside native calls.
Reconcile uncertain creation, persistence and cleanup against the
original operation. A partial run
can never qualify as unlaunched.

For [restart](runner-execution-specification.md#restarting-verification),
Runner reuses its existing stop, termination checks and cleanup records.
It reports those facts separately from the verdict, including when a
terminal save failed. Common admission fences the old authority. The
closure check combines Runner's facts with reconciliation by the owners
of downstream operations. It never repeats process inspection or requires
reconstructing a lost verdict after all effects are settled. Report the
remaining conflict and eligible actions in the existing response. Do
not add a recovery command, automatic retry or polling loop.

For [unchanged work](review-completion-specification.md#reviewing-unchanged-work)
use one predecessor check in common admission for all target kinds.
Check closure of the preceding request by ID. Independently
select the latest capture from the manifest index by project, Task and
descending generation. Match it to its own request and any required
selector. Never filter by old Contract, matching commit or registration
status. A later reservation without capture or a validated invalidation
leaves the last capture intact. Missing or contradictory records cannot
establish invalidation.

Carry forward direct references to the [answer disposition](review-completion-specification.md#disposition-of-pending-answers)
and any registrations for the same work, including across a capture
with zero registrations. Check their original bindings by key. No traversal
of intervening requests, old answer files or reviewer conversations.
At reservation bind those references, the selected capture and current
counter separately. Recheck them under the writer at reservation and
authenticated launch with the current permissions, approval, selection
and material. Manual capture uses the same check. Before dispatch verify
the bound decision against the new capture and recheck current authority.
Allocate from the counter, never from the selected predecessor. Replace
the adjacency tests in offer validation, intake and the locked launch
check together. Retain exact offer identity for replay.

Use the registration owner's existing readback and writer exclusion
to settle each submission at closure. Match the assigned originals,
source records, operation and native effects together. For collected
answers reuse the dispatch and source checks, including the locked
absence check when applicable. An empty native inventory cannot settle
an outstanding operation or disprove an earlier write across restore.
Check permanent ineligibility against the original writer's required
basis. Keep historical ownership for comparison and require current
authority for closure. Record the disposition with preservation and
release of the pending obligation. Admission consumes this result
without another registration attempt or a new recovery service.

Separate target capture from publication. Retain the snapshot's base,
references and index through the capture transaction even without a saved
grant or a verification requirement. For a commit, resolve the manual
revision once or take the exact ID from the authorized publication.
Verify that ID on subsequent reads. External revisions and diff fingerprints
keep their opaque manifests and manual verification rules.
Independently protect the tracking and ignore inputs of a saved grant.
This check does not bind a fixed or opaque target to the current branch
tip or merge state. Preserve the [snapshot subject checks](review-completion-design.md#integrated-review-finalization)
for integrated snapshots.

For [published work](review-completion-specification.md#reviewing-a-published-commit)
reuse the publication validator at both entries and before completion.
Keep the original branch, parent and tree proof separate from the new
commit target, whose base field is empty. Use the [request record](database-specification.md#conditional-runner-persistence)
as the single source of the preparation route. For automatic reassessment:

1. Reserve the original publication and disposition references and
   exact commit with no new Git write. Authenticate the offer and recheck
   these facts at capture. Use the existing Runner commit reader. Bind the request,
   attempt, new manifest and Runner evidence to the actual kind, value,
   generation and current authority. Keep project, binding, owner, execution,
   parent, procedure and policy checks. No subject record is allocated.
2. Carry this identity through history validation, Packet preparation,
   ready selection, registration, finalization and notification. Check
   the actual manifest and Runner PASS under the existing restore exclusion
   before publishing the Packet, saving the intent and selecting the ready
   preparation. Retain the Packet digest,
   assignments and original paths as for snapshots. Use the commit reader
   for reviewer material. Never redirect to the index on failure.
3. After qualifying reviews proceed directly to completion. Record and
   report the original publication separately from actions in this attempt.
   Never require or synthesize a successful commit step for the new request.
   A replay reports only. Resume only authorized, unstarted work on the
   same binding. After restore reconcile authority and external effects
   before any continuation. Missing or mismatched proof stops the operation
   even if another capture has the same generation and commit.

Use a monotonic clock shared by the ordered step loop. Start each charged
interval at the last point before the child can run (before resuming
Windows execution or calling POSIX Popen after authorization). End it at
observed managed process absence or the decision to stop. Deduct elapsed
time without rounding down at each step. Never start a step with zero
remaining time. Check the deadline on wake, on a failed root or
descendant observation and before accepting success.
If timeout and an unconfirmed exit race, timeout wins. Preserve an already
established failure and record cleanup uncertainty separately. Admission,
materialization, prelaunch checks, forced cleanup, persistence and review
waits consume no execution budget. Their own bounds remain in force.

Set the [CPU limits](runner-execution-specification.md#run-limits-and-results)
inside the native adapters before target code runs. Use the Job limit
and POSIX bootstrap respectively. Preserve the distinction between
SIGXCPU and an unattributed kill. A new policy identity distinguishes
these semantics from each legacy policy. The service owns qualification
and cleanup. Only the command response and notification layer render
its result. No timer thread or new observation command is needed.

In the isolated candidate the service layer includes `runner_execution_choice.py`
and `runner_execution.py`. The former selects the route, rechecks the saved
choice and projects known availability. The latter coordinates one attempt
with the request owner. `ExecutionAdmission` supplies the checks of the
current execution right, the cancellation signal and the two transaction
participants. The owner authenticates its own request and binds the exact
publication for automatic commit verification. Replays stay outside the
execution call. The CLI cannot construct authority from a switch.

The service maps each resolved step to `RunnerProcessStepV2` with ordinal,
step ID, mode, entrypoint, argv, cwd, memory, process and output limits.
The OS-specific policy selects this shape and its fixed CPU limits.
`iter_process_request` yields the next ordinal. The service checks the
current attempt under the project and Task locks and closes its database
read. On refusal it sends `False` at that ordinal before the adapter
allocates native step resources. The adapter retains earlier steps and
returns the blocking process result. The service retains the first
known obstruction independently of native accounting. At both native
creation and automatic handoff check cancellation immediately before
and after final input confirmation under the same locks. On admission
the launch guard permits a single native creation and releases both
locks before the wait. If authorization is interrupted, retire the
offered ordinal through the same adapter and preserve earlier launches.
Only enter creation after final confirmation succeeds. An interruption
during confirmation proves that this ordinal did not launch. Apply the
usual process and private-tree cleanup checks and leave the intent
pending without a verdict. The adapter receives no database
or business decision callback. Keep the existing V1 dispatch for legacy
steps. Reject mixing either step shape with the other policy.

Serialize changes to Task selection and execution ownership with the
same Task lock, including detach and status-only edits. A terminal
write records the outcome even if the grant changes. Before handing a
PASS to automatic review, recheck the captured attempt, selection,
permission, material and current execution right. If the check fails,
preserve the recorded evidence for the separate manual decision.

Windows measures the final quoted command. POSIX checks the encoded
arguments and environment including terminators and pointer slots against
the host limit. An OS refusal cannot prove test success. An unconfirmed
cleanup blocks terminal qualification. Preserve the first validated
step failure even when incomplete retirement changes the aggregate
result to `cleanup_failed`. On Windows, classify CPU and memory limits
from the final confirmed Job accounting before draining the remaining
output. Report the known reason and direct the caller to reconcile
cleanup. If terminal
storage fails, return only known launch, stop and cleanup facts with
the original attempt ID for reconciliation.

Until the service releases the first authorized ordinal, an interruption
proves no launch, including during adapter admission. Clean up the owned
tree and leave the intent pending. After release, require the adapter's
retirement proofs before removing the tree. Retain the first known
obstruction before cleanup can fail. Through final authorization,
distinguish a completed refusal
from a check that could not finish. Unavailable Git, database, permission
or release identity observations leave the intent pending. Retire the
adapter and clean up the private tree when safe. A later successful
read cannot settle the interrupted attempt. Keep a verified deployment
mismatch distinct from an unavailable release inspection.
Only confirmed drift permits cleanup-only closure on this path.
If the terminal writer confirms a changed database basis, release the
transaction and use the same refusal and cleanup path as for physical
drift. A failed request update or unavailable check cannot prove drift.
When interruption inside the first creation leaves its outcome uncertain,
the adapter still accounts for a possible child. The service reports
launch as unknown and withholds terminal evidence. A confirmed earlier
launch remains known. Use the final cleanup observation in both the
attempt facts and any timeout report.

A setup failure can precede the first ordinal. Before saving either
eligible no-launch exception, check the execution right in the terminal
writer under the existing Task fence. A denial selects a blocking
no-launch result. Keep that decision and its four records across
confirmed rollbacks. Recheck a still-eligible exception on retry.
If cancellation arrives during resolution, roll back the provisional
exception and report the known cleanup facts with the pending intent.
Keep the ordinary terminal path for a result that already blocks fallback.

### Runner comparison cases

Keep the [selection table](runner-execution-specification.md#selecting-a-new-verification)
as the shared set of cases. `tests/test_runner_redesign_contract.py` pairs
its expectations with current physical Plan controls. A physical match
alone cannot distinguish Legacy from Selected, or absence distinguish
Initial from Absent. At R3 supply the real approval and binding state
to the isolated selector. At 03 and 08 exercise both actual entries.
For each case compare the following outcomes and replay the request.
Replay must add zero bindings, targets, launches, reviews and completions.

| Cases | Control and required observations |
|---|---|
| Unknown, Stale | Corrupt a required record, remove the entire required current graph, change the basis or revoke authority between checks. Refuse the affected operation with zero further launches. An intact OFF with a historical inactive selection remains Inactive. |
| Inactive, Absent | Vary OFF, omitted initial choice and empty selection. Manual capture requires the current Receipt. No automatic target, setting, process or review. |
| Invalidated | Starting from Selected, edit only the procedure, then separately vary the criterion and Contract revision. Without a selection action both fresh routes hold, including after reload or OFF then ON. Explicit reselection with approval restores Selected. Explicit detach yields Initial or Absent according to approval. Compare an edit to an unbound Task, which stays unbound. |
| Initial | Compare manual capture, authenticated capture, concurrent capture and rollback. Manual capture leaves selection absent. A successful automatic transaction creates one selection and one intent. Losing calls cannot retire the winner. |
| Selected | Compare both routes with the same verified basis. Detach, change the fifth step or restore identical bytes between reservation and launch. Reject old authority. Repeat between processes. Editing another Task leaves this selection and evidence intact. |
| Legacy | At R4 compare matched, DB-only and Plan-only inputs. Check refusal, deferral, changed basis and explicit reuse. Preserve the original proof. On successful approval validate the unchanged ordered steps under the new policy and reselect only with authority. Test manual Receipt eligibility separately for unbound imports. |

For initial automatic dispatch use a fresh staged Tier 2 target with zero
judgments and otherwise valid preparation. A current Runner PASS starts
two reviewers once. Verify zero Git publications and completions with
zero or one qualifying judgment. Registering two independent passes
allows one publication and one completion when all other gates hold.
Check replay at both stages and zero dispatch on failed verification.

In `ReviewGateComparisonTests` check the registered counts on one
snapshot and again on its exact commit, with and without an intervening
generation on that commit with zero registrations. Use
the Git controls in `test_review_finalization_git` for branch membership,
ref drift and unavailable history. At closure, 05 and 08 compare the
original request without withdrawal, its withdrawn replay and an approved
fresh review. Check both completion entries and the automatic path.
Vary approval, generation, outstanding effects and the recorded revision.
Withhold completion on missing proof, a failed new verification or too
few new judgments. With all gates met require one completion referencing
the original commit, zero new publications and no extra work on replay.
Repeat after interruption and restore. For registered publication in N, close N+1
with zero registrations after a failed verification or a second withdrawal.
With renewed approval require N+1 as selector for N+2 and verify the
publication and registration from N. Reject a stale N selector, pending
answers or missing original evidence at both entries. Repeat with a
rolled-back capture to check that it consumes no generation.

Repeat the generation comparisons on an unpublished snapshot and on
its published commit. Compare a procedure edit after registered N,
repeated edits and a Contract revision after a capture with no judgments.
The counter advances without a manifest for each invalidation. Check the
last capture and any original registration separately. The next manifest
binds current authority. At common admission, 03 and 08 accept the last
capture at both entries, including after restore. Reject an empty number,
an older capture, missing registration proof, stale approval or changed
inputs between checks. A bare manual capture without effects can still
proceed to first verification. Only an integrated snapshot can publish.

Compare direct capture and recapture of a commit, external revision and
diff fingerprint with unrelated staged changes in `ReviewGateComparisonTests`.
Check fresh manifests, exact identities and zero inherited judgments.
Pair these with the positive and negative completion bindings in
`test_review_evidence`. At R3, common admission and 08 vary verification
selection including Selected, invalidation and waiver. No opaque target
may bind or launch Runner. No direct target may start integrated review.

At 03, 04, 05 and 08 exercise automatic preparation of the confirmed
commit with no subject and unrelated index contents. From a fresh PASS
and zero judgments require one Packet, one group and, after two independent
passes, one completion on that commit. Require zero subject reservations,
Git candidates and ref updates. At 06 check the actual target and absence
of a new publication in both reports. At 07 and 08 repeat the restore and
replay controls from `test_review_finalization` with the same commit.
Replace the request by a manual capture or change the attempt, manifest,
publication proof or Packet. Require zero new effects on mismatch, lost
proof, supplied revision or commit subject. Compare an intact authorized
continuation with withdrawn and completed replays.

At 04, closure and 08 compare registration before and after invalidation
with the [pending answer cases](review-completion-specification.md#disposition-of-pending-answers).
Exercise direct, file and collected answers, including continuation.
Use the aggregate and stale-target controls in `test_review_results`,
`test_review_answer_failures` and `test_runner_redesign_contract`.
Check count and byte overflow independently, an intact registrable batch,
lost acknowledgement, partial reconciliation and transient failure.
At both admission boundaries hold pending effects and unauthorized new
groups. After approved termination allow a fresh authorized request with
all findings retained. Verify the completion gates at both manual entries
and automatic completion. Replay or restore must neither lose an answer
nor register it twice.

Pair the ownership and publication cases in `ReviewGateComparisonTests`
with the stale writer, lost acknowledgement and manual publication
controls in `test_review_answer_registration` and `test_review_finalization`.
Vary block and resume, pause and reacquisition by the same parent, and
transfer to another parent. Compare a still eligible submission with one
bound to the old owner. Registration first retains the exact IDs. For a
permanently ineligible batch with confirmed absence, require authorized
termination, retained findings and fresh verification and judgments.

At common admission, 03, 05 and 08 repeat with verified manual publication
before any registration. With closure and approval, verify the same commit
at both entries. Omit the generation argument through repeated attempts
with no registrations. Require it once a slot has been registered for
that work. Compare no answers, retained
answers and an earlier individual registration. With missing proof,
partial batch effects or unresolved publication block conflicting dispatch.
With fresh qualifying evidence complete once without a second publication.

For each running arm use the existing delegated success and failure
controls and `test_m243c_runner_gate`. Compare complete PASS, failed step,
each allowed no-launch reason, partial launch and uncertain terminal or
cleanup. Only the complete PASS can release automatic review. A manual
Receipt must never turn failed execution into a qualifying result.

Use the [restart cases](runner-execution-specification.md#restarting-verification)
with the existing pending and cleanup-only controls in `test_m243c_runner_gate`
and `test_m242_runner_service`. At R3 interrupt execution and lose a
terminal save. Check the separate termination, cleanup and verdict facts.
At common admission, 03 and closure, vary one unresolved effect at a time,
including after reservation. Compare with the [original delivery controls](#automatic-completion-comparison)
and vary notice receipt alone. At 08 run the [integrated cases](automatic-completion-redesign-plan.md#restart-tests)
through both routes with an otherwise valid Selected binding. Require
zero extra launches on hold or replay, one on a fresh eligible request,
and no review or completion from a late result for the withdrawn run.

At R3 vary only the Python executable after a PASS and after proved
non-execution. Neither the staged nor the committed target reader may
require that executable again. Compare changes to the Runner package
or policy, which must still block use of stale evidence. Cover failure
before executable observation, a failed observation, a later step
after launch and uncertain cleanup. Check null `runtime_digest` on
write and read, and reject a substituted digest in both repository
and independent Evidence validation. Repeat with legacy evidence at R4.

At R2 exercise both [input forms](runner-plan-authoring-design.md#conditional-procedure-authoring),
[approval and selection](task-operation-design.md#conditional-procedure-update)
and [Setup](setup-state-design.md#conditional-runner-configuration) with
the [storage boundary](database-design.md#conditional-runner-storage).
Check the five-step edit with one input and no publication. Through
both registration and edit, compare 65,535, 65,536 and 65,537 canonical
bytes inline and shared (one and 64 criteria). Accept the first two
sizes and reject the third. Independently vary raw bytes with legal
whitespace around 262,144, including a batch. Reject overflow before
mutation. Check the Git byte reader and decoder as well as stdin.
At R3 repeat with final OS arguments. Test elapsed time with a fake
monotonic clock across steps and separately exhaust CPU in the existing
Windows Job and POSIX tests. Check both boundaries independently of
the reported usage.

At R4 compare old and new evidence before and after restore. Include
the synthetic literal from `test_existing_plan_reader_does_not_apply_draft_privacy_guard`
in a Plan-only entry after a valid entry. Verify privacy rejection on
import, retry and restore before any durable copy, no partial changes,
unchanged originals and no rejected text in state, backup, response
or diagnostics. Compare a permitted Plan-only entry awaiting approval.
Run these comparisons before removing the corresponding controls.
