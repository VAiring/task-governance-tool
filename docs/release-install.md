# Release Candidate And Published Install Record

This note owns both the current local package candidate and the immutable
published artifact identity. Version 0.13.0 is an unpublished local candidate:
no exact final candidate commit, tag, archive, checksum, or GitHub Release
identity is fixed. An ordinary push to `main` is CI input, not release
publication, and this record authorizes no external release operation. The
published v0.10.0 artifact and its exact commit, tag, Release, archive,
checksum, and Release body remain unchanged. This record also does not
authorize installing or overwriting a Skill in any project.

The current v0.13.0 candidate uses schema-v40 Evidence storage with the unchanged
schema-v21 Runner gate protocol while preserving the published v0.10.0 identity and the fixed v0.13.0
package boundary described below. Explicit `task edit --runner-plan-action`
supports `replace`, `rebind`, `detach`, and `disable`; the first absent-Plan
`replace` opts in with `trusted_local=true`, while `disable` sets the global
flag false without deleting entries. An action-bearing success adds the closed
`runner_plan_update` (`action` plus `updated`, `unchanged`, or `unconfirmed`
status); task edit never dispatches the Runner. `review target set` remains the
sole Runner dispatch and adds the closed `verification_route` and nullable
`blocking_code` fields. For an explicitly opted-in trusted-local
target, an exact-current complete-plan pass supplies the Runner-observation
completion basis without a Verification Receipt, while the exact closed
no-launch fallback alone returns to the manual Receipt path. Pending, stale,
cleanup-only, and other terminal Runner branches remain blocking. No Runner
command or Skill trigger is added. Untrusted or external targets remain on the
manual verification path.

## Current Candidate Identity

Session ownership is automatic from validated `CODEX_THREAD_ID`; in-progress and
review-pending work share one caller/project slot. Review-pending retains that slot,
completion authority and the continuous usage interval; another Task may start only
after the holding is released. Schema 26 introduced this combined slot, and schema 27
repairs legacy pending-to-active reacquisition without changing existing holdings.
Explicit Setup preserves old business records and sealed Evidence. Its predecessor
v23→v24 migration marks existing active owners unknown until explicit pause/recovery
and resume. Task outputs include ownership IDs and per-caller flags; unknown identity
cannot acquire or complete work. This adds no normal-loop command.
Schema v25 adds automatic actual-reviewer binding through existing read/save and
submission, including direct reviewers without acquiring Task ownership. Its
separate numerical schema 11 adds integer dictionary references to the selected
reconciliation introduced by schema 10, retaining transaction-bound change tracking,
indexed attempt ordering, source locators, resumable history validation/publication and response-boundary attribution, incremental collection and deferred prefix
audits, inclusive-turn attribution, the supervisor's
all-ended decision turn, and immutable cycle-linked snapshots. Explicit Task audit
adds a non-gating `usage` summary; normal show/context do not acquire it, and done
acknowledgements report pending usage without opening the numerical store.
Explicit setup alone migrates the numerical store; existing core schema and
sealed Bundles are unchanged. Optional [trusted project-local lifecycle hooks](setup-state-specification.md#optional-lifecycle-usage-collection)
collect registered sessions and publish late usage. Selected-ON or existing-hook setup prepares their
project-local definitions, preserving unrelated hooks and avoiding duplicates;
the user still reviews/trusts them in Codex. Preparation is not enabled collection.
Host delivery must be independently observed; ordinary OS support is not an
all-host hook/flush guarantee.

Verification declaration is now explicit: omitted/blank verification is
unspecified and blocks a new completion. Add/edit accept
`--verification-not-required <reason>` for an authorized waiver. A reason-only
edit invalidates the target and old evidence; prior done history is preserved,
but a reopened blank Task must declare its requirement. Setup alone migrates
v22 to v23, preserving old Bundle bytes/digests. Task JSON adds the reason and
derived `verification_requirement`; Review Packet adds the reason. Bundle v2,
Viewer v4, public leaves and normal-loop call count are unchanged.

Receiptless target-set routes (`not_required`/`runner_pass`) now return a
bound Review Packet directly, removing their separate prepare call. Preparation
failure preserves the successful target save and supports read-only recovery;
manual Receipt and blocked routes are unchanged. Audit-only binding output is
for uncertain-response recovery, not new evidence or a normal-loop read.

The candidate's edit, completion, and target-set JSON acknowledgements omit
the unchanged context fields listed in the [JSON output contract](specification.md#json-text-limits-and-exit-status).
Changed values remain present; full read and registration forms, storage, and
gates are unchanged. Generated reviewer requests embed their commands without
separate duplicate keys, and material inventories share their enclosing
dependency revision, as defined by the [handoff contract](review-completion-specification.md#caller-owned-review-handoff).
Consumers must retain their working context rather than replace it with a
write acknowledgement. This reduces returned bytes, not a measured claim of
total LLM token or elapsed-time savings.

| Item | Value |
|---|---|
| Package version | `0.13.0` |
| SQLite schema | v40 |
| Viewer snapshot | v4, accepting source schemas v5-v40 (v5 through v40) |
| Public command leaves | 24 |
| Supported runtime | Python 3.12 or newer on Windows, Linux, and macOS (ordinary functions) |
| Verified platform | Windows x86-64; Ubuntu 24.04 x86-64; macOS 15 Apple Silicon |
| Candidate commit / `main` | not fixed; unpublished local candidate |
| Tag | none; unpublished local candidate |
| GitHub Release | none; unpublished local candidate |
| Remote/repository | `origin`, `VAiring/task-governance-tool` |
| Archive | not produced |
| Checksum | not produced |
| Archive root | `task-governance-tool/` |
| Release title | not assigned |
| Release notes | `docs/releases/v0.13.0.md` candidate note |
| Candidate CI workflow / qualifying job | `CI` (`.github/workflows/ci.yml`) / `Full release-candidate gate` (job ID `release-candidate`) |
| CI Python matrix | 3.12 and 3.14 |

Ordinary support covers physical installation, setup/read-only use, the Task
lifecycle through manual verification and completion, Evidence JSON, Viewer,
backup, and representative recovery. Windows retains the Python 3.12/3.14
full-suite policy; the representative Linux/macOS platform checks use Python
3.12. This is not a claim for every distribution, Intel Mac, filesystem, or
cross-OS transfer of existing state.

Public Runner execution supports Windows, Linux, and macOS under explicit opt-in and the
[OS-specific Runner contract](runner-execution-specification.md#approved-os-specific-runner-guarantees).
This candidate support boundary does not change the immutable published v0.10.0 artifact or
its Windows-only support.

## Immutable Published v0.10.0 Identity

Version 0.10.0 remains published from exact accepted commit
`a9b80ce177a6dead10d51a070b76ff01f7af0294`. At publication, remote `main`
pointed to this commit. The lightweight tag `v0.10.0` identifies it.
GitHub Release `362617903` has prerelease
visibility. Its archive is `task-governance-tool-0.10.0.zip`, its checksum is
`task-governance-tool-0.10.0.zip.sha256`, its title is
`task-governance-tool v0.10.0`, and its exact canonical body remains
`docs/releases/v0.10.0.md`. The accepted archive root is
`task-governance-tool/`. Neither the v0.12.0 candidate-lineage work nor the
current v0.13.0 candidate work changes or supersedes these facts.

## License Boundary

Original copyrightable material owned by Omoronine in Git-tracked files is
licensed under the Apache License, Version 2.0 (`Apache-2.0`). Copyright
holder: Omoronine.
The repository root and installable package carry byte-identical official
unmodified `LICENSE` files, and the package copy is release-required and
manifest-covered.

Root `references/`, `research.md`, untracked or ignored files, generated state
and Viewer output, target configuration, caches, logs, secrets, scratch files,
and separately licensed or unowned third-party material are outside this
boundary. The current audit found no concrete attribution duty, so neither the
repository nor the package contains a `NOTICE`.

## Published Artifact

The reviewed source repository is published under lightweight tag `v0.10.0`
with a separate installable archive whose root is the repository's
`task-governance-tool/` directory.

The installable package contains its `LICENSE`, the co-located release
manifest, `SKILL.md`, display metadata, bundled Viewer template, CLI entry point
and runtime modules, and the three one-level Skill references. The manifest is
the exact inventory and digest authority for packaged core files.

The archive must exclude:

- generated `state/`, Viewer HTML, managed backups, SQLite databases, and
  SQLite sidecars;
- root `references/`, `research.md`, tests, fixtures, development-only
  documents, and local scratch output;
- caches, logs, temporary files, environment files, secrets, and editor files.

For the current v0.13.0 candidate, archive-inventory acceptance means proving
that the standalone `scripts/read_reference.py` document reader is included
alongside the runtime and references, and proving
that this packaged-core inventory, manifest coverage, and exclusion boundary
are exact without producing or publishing an archive. The accepted retired
Candidate/LPAC/native assets remain physically absent from tracked repository
and package material, with no tracked archive or dormant package copy.

The canonical accepted archive recipe identifier is `git-archive-v1`:

```text
git archive --format=zip --output=<staging-file> <RC_SHA> -- task-governance-tool
```

The checksum bytes are the lowercase 64-hex archive SHA-256, two ASCII spaces,
the archive basename, and one LF. M19.6 executed this exact recipe twice with
one recorded Git executable and version and produced byte-identical output.
The accepted archive SHA-256 is
`99fc2345fd036091349c47f7379eee25b8b3b4c8873c0f74aaceac323bb82a03`;
the checksum-file SHA-256 is
`9cdc99bd26cc4887bd88ef2ec638659224f0a0d8f567edb12a3800d59a8b6764`.
No tracked archive builder or product command was added.

Creating an archive is side-effect free. It does not initialize, migrate, copy,
or inspect a target project's local state.

## Supported Installation

Install one physical package copy per governed project at exactly:

```text
<target-project>/.agents/skills/task-governance-tool
```

No other ordinary stateful layout is supported. Before installation or update,
show the complete destination and obtain explicit user approval. Do not
overwrite an existing package without a separate update decision. During an
approved update, preserve project-root `.taskgov/` and all package-local
retirement/migration material under `state/`, and leave each
existing supported project-local configuration file byte-for-byte unchanged
while replacing packaged core files:

- `config/verification-runner.json`
- `config/viewer.json`
- `config/effort-advisory.json`
- `config/setup-features.json`

This preservation guarantee is limited to those four named paths. Release
artifacts remain free of all `config/` content; that artifact exclusion does
not extend byte preservation to unrecognized configuration files.

For a Git-managed target project, use these narrow target-local rules for
generated project state, retained old state and the canonical Runner Plan:

```gitignore
/.taskgov/
/.agents/skills/task-governance-tool/state/
/.agents/skills/task-governance-tool/config/verification-runner.json
```

Equivalent enclosing-worktree rules for those same paths are also accepted.
Do not recommend repository-wide extension globs. The state-directory rule
contains this Skill's database, sidecars, backups, locks, generated Evidence
JSON, and generated Viewer without hiding unrelated project fixtures or
assets. The Runner Plan rule ignores only its one canonical file. Upgrade
preservation and Git ignore are independent: taskgov adds no ignore requirement
for `config/viewer.json`, `config/effort-advisory.json`, or
`config/setup-features.json`. Non-Git governed
directories are valid and do not require an ignore file.

To prepare [Task work folders](setup-state-specification.md#task-work-folders)
under Git, also exclude `/task-work/` or use an equivalent enclosing rule.
Keep that directory and its contents untracked. Setup leaves Git configuration
and ignore rules unchanged. Back up working materials separately and preserve
them during upgrades.

From the target-project root, preview setup before the explicit write:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --read-only --json
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --json
```

On Linux/macOS, use the same physical package with `python3`:

```sh
python3 .agents/skills/task-governance-tool/scripts/taskgov.py setup --read-only --json
python3 .agents/skills/task-governance-tool/scripts/taskgov.py setup --json
```

When running from inside the installed Skill directory, supply the target
project explicitly:

```powershell
python scripts/taskgov.py --repo <target-project> setup --json
```

Omitting `--repo` selects the current directory and never re-roots it to an
enclosing Git worktree. The target directory must exist, but it need not be a
Git repository.

### Managed Package Publication

For an existing physical installation with activated `.taskgov/current/`
state and a service that already supports the Runner launch guard, publish an
approved update from a separately unpacked, verified release package:

```powershell
python -I -S -B <unpacked-release>/task-governance-tool/scripts/publish_deployment.py --repo <target-project>
```

Use `python3` on Linux/macOS. The command uses only that release's verified core
and the one physical installation derived from the approved project. It leaves
local configuration, adapters, retained package state, and the project
database in place. It performs no Setup, migration, host trust change, or
reconnection. Continue with the existing release Setup and service
reconnection procedure.

Each publisher verifies and copies the approved release into its own private
workspace before acquiring the project transition lock. A publication becomes
pending when that prepared directory reaches the fixed pending path. Under the
lock, the publisher confirms the canonical
project binding, installed core and free destinations, then replaces the core and
verifies the installed result. It detaches the completed publication from the
pending path under the lock and cleans its own workspace after releasing it.
Concurrent publishers have separate workspaces and cannot remove each other's
prepared or detached material. The delegated Runner uses that lock for its final
comparison through native process creation. If publication wins, the old
service cannot create a process. If creation wins, publication cannot change
its compared package until native creation returns. A busy command reports
`database_busy` without publishing. Retry it after the current holder releases
the lock. An interrupted publication leaves a local pending marker that blocks
delegated creation. Re-run the same command from the same release to resume or
confirm the installed core. Preserve the pending material if it cannot be
validated. An already-current release requires no replacement.
Before opening a fresh publication, the command checks all incoming core file
paths and their directory ancestors against the installed manifest's files
and their ancestors after verifying both cores. An occupied unmanaged
destination or an incoming file that would displace a retained directory
reports `deployment_destination_occupied`. A failed core verification, such
as an unlisted ordinary file, reports `deployment_unavailable`. Both preserve
the existing entry and installed release. If publication resumes before moving
any old core root, it restores the old manifest when needed and verifies the
retained incoming core again before repeating the destination check under the
same lock. The existing pending publication remains available
for retry after an obstruction is resolved.
If old or new roots have already moved, recovery verifies the retained manifest
against its recorded identity and checks the retained core
and all parts of the approved incoming core at their current physical locations
before moving anything else. It rechecks remaining publication and local-data
destinations and the combined post-publication entry count. Unknown entries in
the retained publication workspace prevent automatic cleanup. A corrupt or obstructed publication retains its marker,
the verified material still present, and any unrecognized entries.

Publication carries forward unmanaged physical entries under the replaced
core roots, including directories named with a `.pyc` suffix. Directory
contents move with the directory. The publisher isolates an ordinary
timestamp cache only when its complete bytes reproduce the current Python
interpreter's standard unoptimized timestamp output from a verified Python
source in the old manifest. The standard Python compiler reproduces the cache in
the publisher's private workspace using the old canonical path and timestamp.
Cache ownership is established from the old manifest and reproduced bytes.
Other cache formats and unrecognized contents are preserved with the other
local entries. Retired bytecode is part of transaction
cleanup after the installed core is verified. Cleanup preserves file
attributes shared by hard links. Entries the operating system declines to
remove remain inside the ignored deployment workspace. Publication restores
necessary parents before exposing the new manifest and resumes interrupted
moves from the same publication. Release verification checks the exact managed
core inventory and content. The separate preservation check determines which
physical entries can be retained, where they can be restored without replacing
another entry, and whether the resulting inventory fits. The combined core and retained entries must
fit the package inventory limit. A case-only rename counts once when both names
resolve to the same physical path. Publication checks the limit before moving the installed core and
reports `deployment_unavailable` if the resulting inventory is too large.

This guarantee covers this managed publication command for the same project.
First installation, replacing a service without the launch guard, legacy state
separation, paired rollback, source-tree updates, and direct file copies require
quiescence of the affected service before changing its core. Follow the
existing offline procedure for state separation and paired rollback.

## Setup And Upgrade Contract

`setup` is the only public initializer and migrator. It also performs the
one-way opt-in to bounded local maintenance and directly publishes or repairs
canonical Evidence JSON and Viewer. It is explicit, noninteractive, idempotent, and limited
to the supported physical project-scoped package. Explicit optional-feature
Setup choices may save/apply project switches; Runner Task-entry authoring
still requires explicit `task edit --runner-plan-action`. See the
[selection contract](setup-state-specification.md#optional-feature-selection).
Preserve the local `config/setup-features.json` along with existing feature
configs on upgrade; it records both ON and OFF and is excluded from artifacts.

An already connected review-wait MCP service retains its imported runtime and
schema ceiling. Before replacing that runtime or migrating, settle or stop
known running waits through the compatible service's existing recovery controls;
preserve all associations and never retry an unknown timer/send effect. After
replacement and successful Setup, restart/reconnect the existing reviewed service
so it loads the matching package. Preserve its configuration, trust and saved
state. A fresh CLI's success does not prove that the resident service reloaded.
Restart and inspection never replay an old worker or authorize a replacement
reservation. Inspect retained associations through the reloaded service and
follow only the applicable known-state recovery. If Setup already succeeded but
the known stale service returns `review_wait_unavailable`, reload that same
reviewed service before inspecting retained waits; do not repeat Setup or infer
that the old wait never ran. That general error or `schema_too_new` alone does
not prove stale runtime: a deployed old package can also be incompatible.
Optional review-wait inspection reports loaded source identity, loaded/deployed
schema ceilings and `matching|different|unknown` comparison without migrations or
worker restart. A lower deployed ceiling requires package-consistency diagnosis,
not a blind reload. When the service is unavailable, its own inspection is not a
prerequisite to reporting the limitation and ordinary turn end. Follow the
[failure and recovery contract](review-completion-specification.md#review-wait-failure-diagnosis-and-recovery);
no automatic restart, configuration/trust change or additional normal-loop
diagnostic is authorized.

Setup reports `schema_to=40` and `evidence_status` as `not_present`, `current`,
`published`, or `repair_required`. Its ordered write vocabulary includes
`evidence_projection_publish` after maintenance/binding and before
`viewer_publish`; read-only preview plans it without writing.

Check `task_folders` separately, including on upgrades. Explicit Setup can
create the project's `task-work/` root and missing Task directories even
when core state is current. If preparation is incomplete, retain the core
result, address the reported cause and rerun Setup to fill the gaps.

After [registration](task-operation-specification.md#registration-work-folders),
check the same report for the newly registered Tasks. Use Setup to repair
gaps without registering the Tasks again. Use the path from the selected
Task's context for working materials. A displayed path alone does not
confirm that the folder exists or grant permission to write.

If using [ordinary Task preapproval](task-operation-specification.md#optional-ordinary-task-preapproval),
review the new package's proposal before enabling it. Single and batch
registration now include creating missing folders for those Tasks under an
existing eligible work root. Existing hook pins do not authorize the new
package. Installation does not update them or grant host trust.

The current candidate uses governed-root `.taskgov/current/` state. Upgrading
from package-local `state/` requires the explicit offline
[separation procedure](setup-state-specification.md#project-state-separation):
stop writers and Runner processes, finish any recognized unfinished
predecessor migration using the compatible installed version's setup, update
the package, preview, then run setup. Healthy old layouts need no extra setup;
the new version preserves and refuses pending predecessor cleanup or owned
stage residue instead of taking over its deletion/retry work.
It preserves a recoverable source, installs the old fixed-primary retirement
marker and activates only the validated new candidate. Keep that marker and
retained source during subsequent package replacement; they are not a second
active DB. Ordinary operations add no path choice or loop command. Fresh
write-mode setup creates one UUIDv4-backed immutable project identity and
stores the mutable governed-directory binding separately. Explicit setup
publishes supported schema-v1-through-v13 legacy state into the fixed layout
without changing any existing project, Task, event, Contract, handoff, review,
completion, or maintenance identity. Same-binding migration is mechanical and
adds no user choice.

Within the package-local source before activation, if the fixed canonical DB
is missing, setup first validates fixed-layout
managed generations. If no fixed source exists, the shared resolver may select
exactly one eligible legacy-layout source. A same-binding legacy primary or
legacy backup-only source is staged and published into the fixed layout;
backup-only recovery runs inside the private candidate and never recreates
the old legacy primary. The separation output reports its durable
`state_layout_retire`, `state_layout_publish`, `state_layout_activate` prefix;
private preparation is not reported as a live-source change.
Migration/configuration/Viewer repair occurs inside the private candidate
before publication/activation. Later activated-state setup uses only new-root
managed recovery and never falls back to the old source. Recovery does not
overwrite an existing canonical DB. Invalid, foreign, linked, unrecognized, and ambiguous artifacts
are unchanged. If no valid matching managed candidate exists, setup fails
instead of creating empty task state. An orphan rollback journal for a missing
fixed primary also fails closed and remains untouched. A moved legacy
backup-only source is not a relocation candidate and fails no-write as
`project_state_unreadable`. There is no public recovery command or recovery
path option.

If the stored binding differs from the current governed directory, neither a
normal command nor `doctor` rebinding state is permitted. A write setup without
confirmation fails no-write with `project_relocation_required`. Run the
read-only preview:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --read-only --json
```

A successful `relocation_preview` reports the ordered future writes and a
bounded, expiring confirmation token without changing either source or
destination. Token issuance is not approval. Present that plan and wait for
explicit approval from the current user; only then submit the exact token:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --confirm-relocation <exact-token> --json
```

Never infer that a mismatch proves a move rather than a copy or fork, and
never auto-confirm. Invalid, expired, stale, or already-used tokens fail
closed; expired or stale context requires a fresh preview and fresh user
approval.
Successful relocation preserves the immutable project identity while updating
the mutable binding and its history, together with the applicable ordered
fixed-layout, migration, maintenance, and Viewer stages. A token-free replay
after completion is `already_setup`; replaying the consumed token is rejected.

Fresh setup and migration default to:

- backup interval: 30 minutes after the last successful managed backup;
- retained managed generations: 3.

The policy is stored with project state in SQLite; no JSON, TOML, or other
second configuration file is created. Explicit setup options may select
1-1,440 minutes and 1-20 generations:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py setup --backup-interval-minutes 60 --backup-generations 5 --json
```

Omitted options and values equal to the stored policy leave that policy
unchanged. Explicit Setup can still create missing Task work folders when
the core status is `already_setup`. Once enabled, maintenance has no public
disable surface.

Before migration, setup creates one validated managed backup while holding the
shared fail-fast artifact lock. Migration from supported older schemas is
transactional, ordered, idempotent, and never a downgrade. It preserves task
and event identity, current completion/review records, completion-cycle
history, handoffs, Contracts, effort metadata, and checkpoints from every
supported source. An older runtime rejects a newer schema. Schema v14 adds
stable identity, binding, relocation history, and bounded legacy-cleanup
metadata. Schema v15 adds append-only completion-cycle storage and conservative
partial rows only for then-current done Tasks; schema v16 is the marker-only
activation boundary for atomic native capture. Schema v17 adds immutable
Verification Receipts and an explicit completion-cycle verification basis.
Schema v18 adds capture-versioned authority snapshots, whole-field criteria,
evidence references, Git artifact manifests, tool-owned verification subjects,
and versioned Review provenance. It raises durable/read verification capacity
to 1,000 characters; explicit public Task add/edit admission is also 1,000.
Schema v19 adds immutable completion Bundles, criterion links/Finding snapshots,
cycle evidence-basis linkage, and fixed Evidence JSON projection state.
Schema v20 adds the dormant Runner storage foundation and completion-cycle
verification-basis discriminator, writes Bundle v2 with a null Runner
observation for new native completions, and publishes Evidence index v2. It
creates no Runner row, Reference, link, member, projection, process launch, or
gate authority. Schema v21 widens only the frozen gate-basis discriminators,
preserves schema-v20 audit history as ineligible, and admits only a fresh
eligibility-version-1 exact-current Runner graph to the completion selector.
A qualifying complete-plan pass supplies the Runner-observation branch; the
exact closed no-launch fallback alone delegates to the existing manual Receipt
branch, and every other selected Runner state blocks. Migration 21 never
promotes old audit rows. Schema v22 removes the retired Analyzer
reservations from the shared Evidence tables and current enums without
changing that Runner protocol. Setup reaches v22 from complete v1-v21 sources;
complete v20 continues through migration 21 and then 22, and exact-v22 reentry
is validation-only. Migration 22 rejects unexpected retired-value rows and
unowned attachments to its three rebuilt tables rather than deleting or
converting them. It preserves valid business rows, IDs, and retained
source-19/20/21 Bundle payloads/bytes/digests. At that boundary, native Bundles use source
22/format 2; a refreshed index reports source 22 with those unchanged old
Bundle references. A migrated capture-version-0 target remains read-only lineage and
must be replaced with a fresh capture-version-1 target before a new Receipt,
Finding, or completion source can be recorded.

Installation alone and ordinary task commands never migrate. After replacing
packaged core files while preserving local state, run `setup`; it performs any
required migration and Evidence/Viewer repair. Reload any connected review-wait
service under the procedure above before using it against the upgraded state.
A failed migration backup prevents the migration.

## Release Upgrade And Paired Rollback

The immutable v0.10.0 release acceptance rehearsed the transition from the
exact legacy v0.1.0/schema-v2 baseline to v0.10.0/schema v16. The current
v0.13.0 candidate must separately rehearse that isolated baseline through
schema v40, including schema-v17 Receipt/completion preservation, subject and
provenance migration, capture-v0/fresh retargeting, 500/1,000 capacity,
preserved Bundle-v1 and native Bundle-v2 projection recovery, backup recovery,
and no-partial-write behavior before it can become a release.
The v0.11.0 and v0.12.0 candidate notes remain immutable lineage, and their
rehearsals cannot satisfy this current gate. No candidate rehearsal selects or
mutates user-wide, linked, junction, or custom-`--db` state.

The same rehearsal must seed `config/verification-runner.json`,
`config/viewer.json`, `config/effort-advisory.json`, and
`config/setup-features.json` (including an explicit OFF choice) before candidate
packaged-core replacement and prove that each remains byte-identical through
replacement, subsequent `setup` and migration, and paired rollback. Those
files remain project-local and are not added to rollback's managed artifact
set. Existing package-inventory and artifact-exclusion assertions must
continue to prove that release artifacts contain no `config/` content.

Rollback restores one matched pre-migration package, database, and managed
artifact set as a single compatibility point, then proves that the legacy
package can read that restored state. Running old code against schema v40,
reverse-migrating in place, mixing generations, or treating a Git checkout
alone as rollback is unsupported. After cutover, a defect is handled by a
forward fix and new candidate/version, not a force update, history rewrite,
retag, or asset replacement.

A layout rollback must also remove the activated new location from service as
part of that explicitly selected compatibility point and restore the matching
old primary in place of its marker. Never leave two active locations. After
new business writes, the retained pre-cutover source is stale; selecting it
can lose later work and is not automatic failure recovery. There is no
automatic deletion/pruning of retained separation material.

## Doctor Contract

`doctor` is the sole diagnostic:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py doctor --json
```

It is inherently read-only and always reports
`suggested_action="continue"` for recognized advisory conditions. It observes
package integrity separately, then—when state is readable—uses one
lock-respecting SQLite read transaction for project, task, handoff, backup,
Evidence, and Viewer status. The fixed Evidence object reports only `code`,
`due`, source/published generations, last success, and last outcome.

Doctor never initializes, migrates, backs up, renders, repairs, acquires a
maintenance lock, runs project verification, or changes the target project.
For a Git-candidate target, only its single bounded effective-ignore preflight
may inspect Git. Doctor is optional and is not a setup or normal-loop
prerequisite.

## Runtime Maintenance

After setup opt-in, every eligible successful state mutation closes its SQLite
write before the fixed post-commit maintenance coordinator runs:

1. refresh fixed Evidence JSON when its source generation is ahead;
2. refresh the canonical Viewer when its source generation is ahead;
3. publish one due/recovery backup opportunity for the existing compatible
   project MCP service when no worker already owns the project.

Evidence and Viewer publication each permit one initial capture/render and at
most one follow-up. Both use zero-wait OS advisory locks and bounded sanitized
outcomes. Contention or failure preserves the primary command result and leaves
the affected projection due for the next eligible mutation. Backup eligibility
uses the configured interval, with the first uncaptured state due. The caller
waits only for bounded request-file publication, not service acceptance,
worker startup or backup completion. The service starts a worker that captures a
consistent copy, validates it privately, and publishes it while ordinary Task
updates can continue. Updates after capture belong to a later due attempt.
Explicit Setup and recovery retain their synchronous protection and applied
generation-retention rules.

The already configured MCP service observes the fixed opportunity file every
ten seconds independently of review-wait policy and reviewer activity. Idle
observation opens no database and hashes no package contents. When the CLI
detects an absent or incompatible service at request time, it defers the
request and the mutation succeeds. After publication, the service checks that
its loaded runtime matches the deployed runtime before starting a worker.
Ordinary commands do not start a service, alter configuration, launch a backup
themselves or fall back to a synchronous copy. Service startup/takeover baselines
old requests instead of replaying them. No extra LLM command or host timer is
needed, and clock ticks alone do not schedule backups.

The service-owned backup child performs one attempt and exits. It can continue
after CLI exit. Startup failure or process termination can be recovered by a later eligible
mutation; neither failure reverses Task success or erases the last confirmed
backup. Doctor reports stored backup facts and a separate runtime observation
without launching or recovering anything. There is no browser,
custom-destination operation, public maintenance command or extra model
decision. Every changed mutation may retry due Evidence work,
but only cycle insertion advances its source generation; Handoff-only writes
do not change either projection generation. Setup publishes Evidence then Viewer directly.

Evidence JSON is generated only at fixed `.taskgov/current/evidence/index.json`
and `.taskgov/current/evidence/bundles/<completion-evidence-bundle-id>.json`, with
the zero-wait lock at `.taskgov/current/evidence/taskgov-evidence.lock`. A
schema-v20-through-v23 publication uses index format 2 and adds `bundle_format_version`:
null for `legacy_unknown`, 1 for a preserved Bundle v1, and 2 for a native
Bundle v2. Retained source-19/20/21 Bundle bytes and digests remain unchanged.
The index reports its actual container schema, not a relabelled Bundle source. The index is
published last, SQLite remains canonical, and JSON is never imported. Failure
preserves the committed mutation and last-good index with one fixed warning.

The Viewer is a self-contained, read-only `file://` projection under the
ignored project state. Snapshot v4 accepts source schemas v5-v40 and includes
the same bounded newest-first completion history as `task show --audit`; sources v5-v14
receive an empty, legacy-incomplete history and sources v15-v22 use stored
cycles. It omits internal event links,
storage paths, maintenance internals, checkpoint content, handoffs,
Verification Receipt data, Review provenance, raw evidence, environment data,
and secrets. For sources v18+ it validates subject/provenance/capture bindings;
v19-v22 also validate and discard Bundle linkage, and v20-v22 additionally
validate the source-appropriate Bundle-v2 verification basis and Runner graph.
Sources v21 and v22 validate the complete tagged union. It
performs no network request and provides no database or task write control.

An optional browser-only refresh profile may exist at the physical installed
package's `config/viewer.json`. Only explicit optional-feature Setup may create
or toggle it, and the file
must not be shipped in a release artifact or listed in the core manifest.
Absence is valid and leaves automatic refresh disabled
with no timer. A present file must be no larger than 16,384 bytes and contain
only strict UTF-8 JSON schema 1, profile `visibility-refresh-v1`, and an integer
`refresh_interval_seconds` from 5 through 3,600, plus optional Boolean `enabled`
(absent means true; false disables reload without discarding the interval). Links, reparse points,
non-regular objects, replacement races, invalid encoding/JSON, and non-exact
fields fail closed without exposing path or OS details.

The resolved setting is embedded on the next Viewer-relevant publication or
explicit setup. A valid setting schedules at most one timeout only in an
already opened visible `file://` page and requests at most one same-document
reload per loaded page. It does not launch a browser, watch SQLite, use a
network, or use Web Storage. Only immediately before that automatic reload, a
fixed at-most-4,096-byte, five-minute envelope in the current History entry may
preserve search and other filters, optional selected Task, fixed-control focus,
and document scroll. Search focus or IME composition defers the automatic
reload until both clear, using the original deadline. The exact envelope and
fallback rules belong to the [Viewer specification](viewer-specification.md#one-shot-automatic-reload-ui-state).
The reloaded page clears owned state before validation, leaves
an unrelated `history.state` payload untouched, and changes neither URL nor
history length. Five minutes is the restore acceptance limit rather than a
physical-erasure guarantee; browser-managed state may survive session restore
but an owned envelope is consumed before validation. Invalid profile preview is
no-write `repair_required`; actual setup uses
`setup_incomplete`, while routine mutations preserve their primary success and
last-good Viewer and append `viewer_refresh_failed` for this Viewer/config
failure. Backup eligibility is independent of the Viewer result: an eligible
mutation still offers its one bounded backup opportunity. Explicit Setup and recovery
backup protection remain available.

## Public CLI Surface

The [formal command inventory](specification.md#command-inventory) defines
the complete public surface. The packaged
[standalone CLI guide](../task-governance-tool/references/cli_contracts.md#invocation-and-public-inventory)
retains the complete list and invocation details for use without repository docs.

The schema-v18+ individual Receipt writes remain available. Verification has
no caller label or replacement subject input; Taskgov derives the subject from
the locked capture-version-1 target. The following Verification Receipt call is
used only when target set returns `verification_route=receipt_required`, which
can occur on the marker-0 manual path or the exact closed no-launch fallback.
The `not_required` and `runner_pass` routes record no Verification Receipt:

```powershell
python .agents/skills/task-governance-tool/scripts/taskgov.py verification receipt add <task-id> --result pass --duration-ms <milliseconds> --scope-coverage full --expected-target-generation <generation> --json
python .agents/skills/task-governance-tool/scripts/taskgov.py review receipt add <task-id> --reviewer <reviewer-key> --kind independent --verdict pass --summary "No blocking findings" --reviewer-class llm --model-state declared --declared-model-id <model-id> --skill-state not_used --context-relation fresh_context --review-profile general --review-lens correctness --review-method review_packet_inspection --json
```

For independent/self-review Receipts, reviewer class, model state, Skill state,
and context relation are conditionally required; declared identifiers are
optional only when their states require them, while profile, lens, and method
flags are repeatable bounded sets. These manually declared Review Receipts
project v1 provenance. Collected independent answers use
[v2 provenance](evidence-specification.md#collected-answer-evidence).
Migrated pre-v18 Receipts project v0 absence, and `not_required` projects null.
These attestations never authenticate reviewer identity or prove actual
model/Skill execution, competence, independence, diversity, quality, or truth.

The normal review flow submits versioned structured results with
`review result add <task-id>`, reading a complete version-1 document or an array
of complete documents from UTF-8 stdin. The caller can frame original documents
without parent-LLM regeneration. The whole input retains its 256 KiB cap and
combined 8-Receipt/64-Finding limits; no file-input API is added. It validates one
Task, Contract revision, and complete review target and atomically records the
new Receipts and their Findings under the existing evidence constraints.
The shipped `scripts/review_handoff.py prepare` invokes the explicitly selected
target, Receipt or bound recovery command once and captures its complete
structured response before LLM display. It saves a ready complete Packet in the
named unused ignored directory and supplies exact reviewer save instructions
and a parent submit command. `save` validates, confirms original bytes and
acknowledges briefly; `submit` passes unchanged originals to the existing stdin
writer. Source success and preparation/file failure remain separate; uncertain
residue is retained, without replay or a raw-response file. This removes LLM
Packet extraction and command assembly, not required review work, and claims
no measured reduction in total LLM tokens. See the
[handoff contract](review-completion-specification.md#caller-owned-review-handoff).
Review Packets now include `result_template` and `result_instructions`: known
Task/Contract/target values are filled, but all review claims remain unfinished.
The added output fields use the existing Packet cap and registration validator;
they neither attest a review nor change the normal-loop call count. Their
effect on total LLM tokens is not yet measured.
Invalid, stale, duplicate, or incompletely bound results save nothing; missing
provenance and user approval are never inferred from the input. See the
[package CLI reference](../task-governance-tool/references/cli_contracts.md),
under Structured Review Results,
for the exact input and submission example. Individual registration remains an
explicit option; batching does not change the schema or the review gate.

Applicable leaves retain `--repo`, `--json`, and `--read-only`; the root retains
`--version`. Storage and generated-artifact paths are internal implementation
details, not public CLI choices. Unknown or removed commands/options fail at
the parser boundary before package, project, Git, or SQLite resolution.
There is no separate history command or pagination. `task context` and default
`task show` supply the complete fixed working projection; explicit `task show
--audit` and the automatically maintained Viewer supply bounded history detail.

Review-pending detail now replaces the generic hint only when required current
verification is satisfied and independent PASS receipts alone are missing. It
shows the remaining count and existing review-result input route from already-read
gate evaluations. Other states and compact current/next stay unchanged; no extra
CLI call, evidence/Git read, permission, or completion-gate change is introduced.

The normal no-finding Tier 2 manual/fallback Task flow uses one batch result
registration and at most six governance subprocess calls with the default-off
Effort Advisory, or seven when
an enabled valid profile mechanically adds `task effort`. Doctor, checkpoint,
and completion check are optional and absent from the standard success path. A
qualifying Runner pass reuses the Packet from target setting and skips the
Receipt-registration call. Individual Review Receipt registration adds one
call for two Receipts; see the [normal-flow counts](task-operation-specification.md#task-selection-and-read-commands)
for each route. Receipt registration success now also reports preparation status,
Packet or sanitized errors; a preparation failure preserves the committed
Receipt and supports same-Receipt readonly retry without a second write.
These operation counts do
not establish a measured reduction in total LLM tokens.

An enabled `task effort` result returns `suggested_action=continue` or the
single `suggested_action=reconcile_scope` route. The latter loads
`references/reconciliation.md` for one non-blocking episode covering the whole
result. Initial failure
handling remains in the Skill itself:
failed verification or blocking review prevents affected completion but not
safe authorized repair or unrelated ready work, and tests are never weakened
merely to obtain PASS. Without new evidence, two materially equivalent failed
repairs or review-remediation cycles prohibit a third equivalent cycle. The
comparison is session-local, creates no SQLite counter or new command, and
resets in a fresh session; durable Task, handoff, finding, and receipt state
remains available through normal rediscovery.

For review before the completion commit, stage exactly the intended files and
set the target with `review target set <task-id> --kind git_snapshot`. Apply the
returned `verification_route` and `blocking_code` directly. Only
`receipt_required`, on the manual marker-0 path or the exact closed no-launch
fallback, runs the project's exact verification outside Taskgov and records one
bounded `verification receipt add` attestation for that target generation.
`not_required` and `runner_pass` proceed without that run or Receipt; `blocked`
and every unexpected route/code pair stop instead of being overridden by a
Receipt. Use the ready Packet returned by qualifying Receipt registration or
Receiptless target setting; `review prepare` remains preparation-only recovery,
not another normal call. Unstaged and untracked files remain
outside that target. A Verification Receipt excludes the verification command
and its arguments. The packet adds one deterministic target-kind instruction so
reviewers inspect the exact stored index, commit, fingerprint-bound material,
or external revision rather than ambient content. The independent reviewer
returns the versioned structured result; the trusted parent/orchestrator submits
the bounded results through `review result add` for one atomic registration.
Taskgov deterministically evaluates
qualifying PASS receipts and changes-requested receipts only for the current
review target and generation. Any unresolved high or medium finding from any
recorded generation of that Task continues to block the gate. Distinct
reviewer keys prove distinct stored strings only; they do not prove distinct
people, LLMs, machines, independent processes, independence, or authenticated
provenance.

## Safety And Privacy

After setup, ordinary Task operations record the requested changes in canonical
project state. Registration may additionally prepare the new Tasks' work
directories under the [fixed work root](setup-state-specification.md#task-work-folders).
Explicit `task edit --runner-plan-action` may also write the
canonical ignored Runner Plan for Task entry authoring. Explicit Setup
optional-feature selection may separately save/apply its closed local choices
and feature configs, including Runner
global trust or an empty Plan, under the
[Setup contract](setup-state-specification.md#optional-feature-selection).
Setup may also prepare the bounded project `.codex/hooks.json` definition,
preserving unrelated hooks; user-operated host trust remains separate.

The sole Git write is [integrated review finalization](review-completion-specification.md#integrated-review-finalization).
When explicitly invoked for an already authorized, reviewed snapshot, it can
create one local commit and advance the existing branch only if its tip still
matches the reviewed base. It never stages files, edits target-project source,
or pushes. Taskgov does not open a browser, create an Issue or PR, or use the network.

Default retention excludes raw stdout/stderr, stack traces, environment dumps,
full prompts or conversations, authorization material, raw provider bodies,
large diffs, raw review transcripts, and secrets. A Verification Receipt stores
only its result, duration, full/partial scope coverage, ownership, tool-owned
verification subject, current Contract/target basis, and recording time. A
migrated subject-v0 Receipt preserves its old caller label only as legacy
read-only lineage; a new subject-v1 Receipt accepts none. It
never stores the verification command body or arguments, exit code, output,
logs, exception, prompt, diff, credential, arbitrary coverage prose, or debug
variant. An explicitly configured [Runner Plan](runner-plan-authoring-specification.md#closed-draft-and-actions)
stores its entrypoint and arguments. Enabled [local diagnostic logs](specification.md#local-development-debug-and-performance-logs)
can record exception types and bounded stack frames.

[Version-one Review provenance](evidence-specification.md#versioned-review-provenance-and-bundle-boundary)
retains bounded declarations, identifiers, binding metadata, assurance and
producer values, and a digest. With review answer collection enabled,
[version two](evidence-specification.md#collected-answer-evidence) stores the
sanitized verdict, summary, findings, checks and limitations in SQLite and
includes them in sealed completion Evidence. Both versions preserve the parent
Receipt's assurance. The Viewer and diagnostic envelopes expose bounded
allow-listed projections only. Completion cycles copy only already accepted bounded fields
and the selected Receipt ID or Runner-observation pointer and never satisfy a
current gate by historical projection alone.

Normal and new input rejects both `dispatch_authorization=<value>` and the JSON
key `"dispatch_authorization":<value>`. The only compatibility is a read-only,
original-text projection for already-stored Contract constraints and checkpoint
summaries containing the [bounded legacy counter forms](specification.md#privacy-safety-and-stable-errors).
Omitted Contract constraints may retain those
already-validated bytes under the existing carry-forward contract; explicit
input cannot use the compatibility reader. Completion-history public text has
no exception and is strictly revalidated before `task show` or Viewer output.
None of these read boundaries changes SQLite schema or authorizes a write.

SQLite is helper state, not authority over project decisions. The target
project's governing documents and current user decisions remain authoritative.

## Published Acceptance And Candidate Checks

The v0.10.0 acceptance boundary is complete:

- M14 through M19.10 acceptance and required reviews passed on their recorded
  exact targets, including the M19.6A and M19.6B corrections.
- Candidate CI run `30561916953`, attempt 1, and remote-main CI run
  `30565181070`, attempt 1, succeeded for Python 3.12 and 3.14 at
  `a9b80ce177a6dead10d51a070b76ff01f7af0294`.
- Root/package `LICENSE` files match the official Apache-2.0 bytes; package
  `LICENSE` is manifest-covered and no unsupported `NOTICE` exists.
- The accepted archive is manifest-complete and excludes generated state,
  SQLite files and sidecars, Viewer output, backups, locks, root references,
  logs, caches, configuration, and scratch output.
- Default-branch, tag, and archive isolated-install smokes passed. The Release
  body is the exact bytes of `docs/releases/v0.10.0.md`, SHA-256
  `aaa118a3fbbb261ec6a24f7a80f50f161e606a86857f99e17f957f34ba044a03`.

For the current 0.13.0 candidate, first run the repository-only, offline,
read-only checker with `python tools/release_contract.py --repo .`. It derives
the parser leaves and package/schema/Viewer versions from owning Python code,
uses the release manifest as the exact packaged-core inventory, and checks
license, metadata, active command inventories, CI wiring, and tracked
generated-artifact exclusions. Validate the exact test partition with
`python tools/test_lanes.py --repo . --check`, then run
`python tools/test_lanes.py --repo . --lane all`, isolated physical install
and upgrade/rollback acceptance, and `git diff --check` against that
candidate's own exact identity.

The current CI policy parallelizes all three base-lane jobs on pushes to
`main` for Python 3.12 and 3.14. Pull requests run all three jobs on 3.12 plus
`fast` on 3.14. After complete discovery and ownership validation, pull-request
and push `release` selections defer only the two closed wall-clock qualifier
identities; their deterministic functional and capacity coverage remains.
A release candidate requires an exact-ref manual `workflow_dispatch` with
`platform_only`, `r3_only`, `compare_shards` and `serial_diagnostic` omitted or false.
Each Python version runs three Windows shards, including both timing qualifiers.
Its coverage job checks actual outcomes and ordered IDs against that version's
discovery. The `Full release-candidate gate` requires all six shards, both
coverage checks, policy, Ubuntu and macOS to finish successfully at the same
SHA in the same run and attempt. If an attempt is incomplete, rerun all jobs
to obtain release evidence. The checker and
lane runner are repository tooling, not installable `taskgov` commands or
target-project writes. A prior v0.10.0 result, Task receipt, approval object,
or historical gate never satisfies a future candidate.

The separate platform job checks CLI startup, common processing, and
applicable artifact operations on Ubuntu 24.04 x86-64 and macOS 15 Apple Silicon
with Python 3.12. Both hosts additionally run selected integration tests for
physical installation, Task folder parent substitution, ordinary Task
completion, Evidence, Viewer, Backup, and recovery.
The asynchronous-backup runtime and real-process lifecycle suites are included.
Both hosts additionally select the public Runner-to-completion/Evidence tests
and existing Runner cleanup/pending/stale gate cases. Every test selected for
these Linux/macOS platform runs must execute; a SKIP is not platform acceptance.
Legitimate OS-inapplicable skips remain allowed in the exhaustive Windows suite.
An explicit manual `platform_only=true` runs only policy and platform checks; it skips the
Windows full matrix and candidate gate and is not release qualification or a
change to the published platform or Runner support boundary.
Manual `r3_only=true` runs policy and only the isolated Runner and related
CI checks on the same two hosts. Its jobs cannot supply the regular
platform results required for a release.

To reproduce discovery-order interactions between shards, select
`serial_diagnostic=true`. Each Windows version executes the original `all`
suite in one process. To compare elapsed and runner time, also run the same
commit with `compare_shards=true` alone. Both diagnostic modes skip the
candidate gate. Platform-only takes precedence over the focused Runner
checks, followed by serial diagnosis and then shard comparison.

Candidate validation checks this CI policy and wiring locally only. It does not invoke
`workflow_dispatch`, contact GitHub, or satisfy a later externally authorized
release operation.

Pushing, dispatching external CI, changing `main`, creating or changing a tag,
or publishing a Release always requires separate exact current authorization.
The completed v0.10.0 approvals authorize no later operation.
Future intent/evidence may use
`operation_sequence=<positive canonical integer>` as neutral correlation or
idempotency metadata, but the sequence is not an approval token and never
supplies that authorization.

## Current Candidate Summary

The Analyzer runtime is retired from the candidate package. Independent
Evidence reading/validation remains test-only. Existing ignored analysis
artifacts stay inert and untouched; packaged-core replacement preserves state
and the supported configuration files listed above.

Version 0.13.0 is an unpublished local candidate. Schema v19 retains the
schema-v18 capture ledger, subjects/provenance, retargeting, and 1,000-character
capacity, then activates Bundle v1 and fixed Evidence JSON v1. Schema v20
preserves those Bundle bytes and digests, writes Bundle v2 with a null Runner
observation for new native completions, and publishes Evidence index v2.
Pre-v19 cycles remain `legacy_unknown`; setup repairs, doctor observes, and
post-commit order at that candidate stage was Evidence, Viewer, then backup;
current ordinary writes run Evidence and Viewer, then publish one asynchronous
backup opportunity without waiting for service consumption or backup completion.
Schema v21 preserves audit
history as gate-ineligible. A fresh exact-current eligibility-version-1 Runner
pass supplies the Runner-observation completion branch; only the exact closed
no-launch result falls back to the manual Receipt branch, while all other
selected Runner states block. Schema v22 removes only the retired
Analyzer reservations, preserves source-19/20/21 Bundle bytes/digests, and writes
source-22/v2 Bundles under the same protocol. Schema v23 adds the explicit
verification declaration and uses source-23/v2 Bundles without resealing history.
Schema v24 adds session ownership and separate immutable execution-cycle links.
Schema v25 adds immutable actual-reviewer bindings. Schema v28 retains combined
executing/review-pending slots and versions interval semantics; it uses source-28/v2
Bundles without changing the quality gates or old history. Schema v29 adds
same-basis review continuations and explicit successor judgments, preserving old
Receipts and Bundle bytes; source-29 continuation completions retain validated
Bundle v3. Schema v30 adds the
[collected-answer boundary](review-completion-specification.md#collected-review-answers)
and seals [Bundle 4/index 3 with graph 2](evidence-specification.md#collected-answer-evidence)
for new completion Evidence without rewriting previous sealed history.
Schema v31 adds the explicit-Setup
[criterion-link producer repair](database-specification.md#collected-answer-criterion-link-repair)
and identifies new Bundles as source 31 with the same formats and digest domains.
Schema v32 added the non-unique combined-session lookup index. Schema v33 added
own-review history and reverse-reference indexes. The current core schema is
v40. Newly sealed Bundles record source 40 and retain Bundle format 4, index
format 3, and the existing digest domains.
The [storage contract](database-specification.md#collected-answer-persistence)
preserves v0/v1 provenance and all older original/sidecar readers. Dedicated
answer collection remains separately opted in; host trust, observed initial
binding/completeness and unavailable correction/follow-up capabilities retain
their activation boundaries. No candidate note certifies unverified host support.
Explicit setup advances
the independent numerical store to schema 11 for integer-key reconciliation,
indexed attempt ordering, retained source locators, resumable history validation/publication, response-boundary attribution, incremental collection and
deferred prefix audits, inclusive-turn and review-wait
decision attribution and immutable usage publication. Lifecycle hooks require separate local approval
and host trust; no setup side effect enables them.
Viewer snapshot v4 accepts source schemas v5-v40 while exposing no
Evidence UI. That schema activation adds no Analyzer, network/model invocation,
command leaf, or Skill trigger. The separate read-only `task context` leaf now
combines ordinary selection and full detail without changing those gates.
Action-bearing `task edit` adds only the closed
`runner_plan_update` (`action` and status); `review target set` remains the sole
Runner dispatch and retains its two closed route fields. With no post-target `task show`, the
manual/fallback no-finding Tier 2 flow with batch review-result registration is
bounded to six calls, or seven with
the enabled Effort Advisory, using automatic Packet preparation after a
qualifying Receipt. On `runner_pass`, target setting returns the bound Review
Packet directly. Standalone `review prepare` is for recovery if Packet
preparation fails after the target is saved. The public inventory is exactly 24 leaves.
No exact final candidate commit, tag, archive, checksum, or GitHub Release identity is fixed. An ordinary
push to `main` is CI input, not release publication; nothing here dispatches CI
or publishes a Release.

## Immutable Published v0.10.0 Summary

Version 0.10.0 is published as GitHub prerelease `362617903` at exact commit
and lightweight tag target
`a9b80ce177a6dead10d51a070b76ff01f7af0294`. It builds on the stable identity,
mutable binding, explicit relocation, and fixed `state/current/` layout from
0.9.0. Schema v16 preserves each accepted completion as append-only audit
history across reopen while requiring fresh current verification, target,
review, and completion evidence. Viewer snapshot v4 accepts source schemas
v5-v16 and displays the same bounded history already returned by `task show`.
The public inventory remains exactly 20 leaves with no history command or
option; the nine/ten-call normal flow, privacy boundaries, offline operation,
and target-project/Git no-mutation remain unchanged.
