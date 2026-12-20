# Evidence Specification

This document owns Review provenance, authority snapshots, whole-field criteria,
Evidence References, sealed Bundle/Finding snapshots, canonical Evidence JSON,
and the retained interpretation boundary delegated by the
[product specification](specification.md#current-schema-v22-verification-ledger-and-bundle-contract).
Implementation structure belongs in the [Evidence design](evidence-design.md).
[Review operations](review-completion-specification.md),
[Verification Receipt eligibility](review-completion-specification.md#verification-receipt-eligibility-and-manual-completion),
[completion history](review-completion-specification.md#completion-cycle-history), and
[Task operations](task-operation-specification.md) retain their own contracts.
The shared [schema-v21 Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol),
[current persistence](database-specification.md#current-schema-v22-persistence-contract),
[Runner execution](runner-execution-specification.md),
[maintenance](setup-state-specification.md#same-process-maintenance), and
[privacy/stable errors](specification.md#privacy-safety-and-stable-errors) remain
with their existing owners, routed by the [authority index](authority.md).

<a id="versioned-review-provenance-and-bundle-boundary"></a>

## Versioned Review Provenance And Bundle Boundary

New `independent` and `self_review_fallback` Receipts use `review receipt add`
or [structured result registration](review-completion-specification.md#structured-review-results).
Both retain the same individual evidence and provenance. Every public Review Receipt has exactly one
`review_provenance` union. A native independent/fallback Receipt exposes one v1
object with exactly these keys. These are the unchanged legacy-protocol ingress
and version-one arm; collected answers use the explicit version-two arm below:

```text
review_provenance_id provenance_version reviewer_class model_state
declared_model_id skill_state declared_skill_id declared_skill_version
review_profiles review_lenses context_relation method_codes assurance_class
producer_class producer_version digest
```

The ID is `tg_review_provenance_` plus 16 lowercase hexadecimal characters;
`provenance_version` is integer `1`; assurance and producer are exactly
`bound_attestation/trusted_caller/1`; and `digest` is
`sha256:<64-lowercase-hex>`. The digest is SHA-256 over
`taskgov-review-provenance-v1\0` plus canonical sorted-key compact UTF-8 JSON
containing exactly `project_id`, `task_id`, `review_receipt_id`, `receipt_kind`,
`target`, and every v1 public field from `provenance_version` through
`producer_version`. `target` is exactly
`{kind,value,base_revision,generation,capture_version}`. The random provenance
ID and digest are excluded from that input.

A pre-v18 independent/fallback Receipt has no native row and projects the same
keys with `provenance_version=0`, null ID/digest and null v1 semantic fields and
collections, plus exactly `legacy_unknown/legacy_migration/1`. A Tier-0
`not_required` Receipt projects `review_provenance=null` and owns no provenance
row. Legacy absence, explicit v1 unknown, empty v1 code sets, and not-required
are distinct states; no migration or reader infers one from reviewer key,
summary, kind, or verdict.

The exact scalar vocabularies and fixed collection orders are:

```text
reviewer_class   human llm deterministic_tool hybrid unknown
model_state      declared not_applicable unknown
skill_state      declared not_applicable not_used unknown
context_relation same_context forked_context fresh_context external_context
                 not_applicable unknown
review_profiles  general authority_contract implementation verification
                 migration_compatibility privacy_safety release_acceptance
review_lenses    correctness contract_compliance state_completion_integrity
                 privacy target_safety verification_regression
                 migration_compatibility maintainability accessibility
                 performance release_integrity
method_codes     review_packet_inspection authority_cross_check diff_inspection
                 source_inspection test_inspection
                 verification_evidence_inspection artifact_inspection
                 runtime_observation deterministic_rule_check
```

At most four profiles, eight lenses, and eight methods are accepted. Each is a
set: duplicates are invalid, empty is valid, and storage/public projection uses
the fixed enum order regardless of option order. `context_relation` is one
required code. Declared model and Skill IDs are 1-128 ASCII bytes matching
`[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}`; declared Skill version is 1-64 ASCII
bytes matching `[A-Za-z0-9][A-Za-z0-9._+-]{0,63}`. Values are preserved
byte-for-byte after the common privacy check and are identifiers, not
free-form capability claims.

The existing leaf requires `--reviewer-class`, `--model-state`,
`--skill-state`, and `--context-relation`; permits optional
`--declared-model-id`, `--declared-skill-id`, and
`--declared-skill-version`; and permits repeatable `--review-profile`,
`--review-lens`, and `--review-method` only for independent/fallback Receipts.
No value is defaulted or inferred. Every provenance option is forbidden for
`not_required`. Type, enum, bound, duplicate, grammar, or cross-field failure
uses `invalid_review_evidence`; privacy rejection retains precedence and emits
no rejected value.

| Case | `reviewer_class` | Model state and ID | Skill state and ID/version |
|---|---|---|---|
| Human | `human` | `not_applicable`, no ID | `not_applicable`, no ID/version |
| LLM without Skill | `llm` | `declared` with ID, or `unknown` without ID | `not_used`, no ID/version |
| LLM with Skill | `llm` | `declared` with ID, or `unknown` without ID | `declared` with ID/version, or `unknown` with neither |
| Deterministic tool | `deterministic_tool` | `not_applicable`, no ID | `not_applicable`, no ID/version |
| Hybrid | `hybrid` | `declared` with ID, or `unknown` without ID | `declared` with ID/version, `not_used`, or `unknown` |
| Applicable data unavailable | `unknown` | `unknown`, no ID | `unknown`, no ID/version |
| Review not required | no provenance object | no model state | no Skill state |
| Legacy independent/fallback | v0 absence | `legacy_unknown` | `legacy_unknown` |

The matrix is exact. Human and deterministic-tool require both states
`not_applicable`; LLM and hybrid require model `declared` with its ID or
`unknown` without one; declared Skill use requires both ID and version;
`not_used` and `unknown` require both absent; reviewer class `unknown` requires
both states `unknown`. Verdict does not alter this matrix. Profile/lens/method
sets and context add no capability, applicability, or further inference.

Schema v18 stores the version discriminator and nullable provenance ID on the
Receipt plus normalized immutable `review_receipt_provenance` and
`review_receipt_provenance_codes` rows. Code rows contain only
`profile|lens|method`, a zero-based contiguous ordinal within kind, and an
allowed code; duplicate code or ordinal is invalid. Migrated
independent/fallback is `0/null`, native independent/fallback is `1/non-null`
with exactly one v1 row, and `not_required` is `0/null`. The Receipt,
provenance, and code rows commit atomically. Migration creates no provenance,
ID, digest, declaration, or Evidence Reference, and every reentry/read path
validates the exact version/kind/null/code/digest matrix.

Native v1/null provenance is included in the Review Receipt Evidence Reference
and native Bundle. Migrated v0 Receipts have neither and cannot enter a native
Bundle. Viewer snapshot v4 validates and discards provenance with no field,
panel, filter, or UI. The original Receipt assertion remains caller-attested;
neither it nor provenance proves identity, execution, competence,
independence, quality, diversity, or truth, changes a gate, or stores a person,
session, prompt, chat, reasoning, raw output, command, log, environment,
credential, or provider body.

<a id="authority-snapshot-whole-field-criteria-and-references"></a>

## Authority Snapshot, Whole-Field Criteria, And References

Each Task owns a positive-generation immutable authority snapshot of exactly
its title, description, review tier, exact verification bytes, Contract
revision/state/scope/acceptance/constraints/authority reference, producer, and
domain-separated canonical digest. Task add creates generation 1. A semantic
title, description, tier, verification, or Contract change creates the next
snapshot in the same transaction; unrelated status or metadata changes do
not. Migration creates one `legacy_migration` snapshot of the exact current
stored basis and never reconstructs earlier authority. Acceptance and
verification criteria are immutable exact whole fields with
kind-specific domain-separated digests. Taskgov never splits, rewrites,
judges, or infers subcriteria. Revision-zero acceptance and trimmed-empty
verification have no criterion, while the snapshot still preserves exact
verification whitespace. Target capture binds the current snapshot and
nullable criterion IDs. Every native schema-v18 manifest, Verification Receipt, Review Receipt, Review Finding, and completion-evidence source receives one immutable Evidence
Reference in the same transaction. Its digest covers the exact source
projection, ownership, Contract/snapshot/criteria, four-field target, optional
completion cycle, and closed assurance/producer/version. Git observation is
`machine_observed/taskgov_git/1`; caller assertions are
`bound_attestation/trusted_caller/1`; external revisions are
`external_reference/external_system/1`. Callers cannot select or upgrade those
classes. Migration synthesizes no historical Reference. Schema-v19 and
schema-v20 criterion links, native Bundles, and Evidence JSON are active;
the retired `derived_analysis` source is not admitted by schema v22 and later.
The schema-v20 Runner writer
is active only for the [Runner audit graph](runner-execution-specification.md#parent-service-and-audit-graph) and remains
ineligible for every verification and completion gate.

<a id="schema-v19-bundle-foundation-schema-v20v21-native-writer-and-evidence-json"></a>

## Schema-v19 Bundle Foundation, Schema-v20/v21/v22 Native Writer, And Evidence JSON

Migration 19 `completion_evidence_bundles` adds immutable criterion links, Bundle membership and Finding snapshots, completion Bundles, cycle `evidence_basis_version`/bundle linkage, and Evidence projection state. Every existing cycle becomes version 0 with null bundle ID; migration creates no historical Bundle or link and projects that absence only as `legacy_unknown`.
Every native schema-v19 completion atomically inserts one version-1 Bundle with
its cycle, Task update, event, links, selected gate evidence, Finding snapshots,
and projection-generation advance. Schema v20 and the marker-zero schema-v21
baseline instead insert one version-2 Bundle whose basis is
`caller_attestation` with the qualifying Receipt for nonempty verification or
`not_required` with no Receipt for trimmed-empty verification, and its Runner
observation is null. Schema-v29 and later writers, including current schema v40, require an explicit Task
waiver reason for the not-required branch and additionally
admits the exact qualifying schema-v21-protocol `runner_observation` branch, reusing its
existing Runner Reference and criterion link as Bundle members. The sole partial
legacy reopen bridge stays version 0/null and advances only that generation. A
Bundle is complete or the completion fails before write; its canonical payload
is capped at 16 MiB. Schemas 23 through 28 change only the source discriminator, not the
Bundle-v2 member set or digest domain. The waiver reason is available in Task,
Review Packet and immutable cycle storage, not in the standalone Bundle.
Schema 24 links each new native completion cycle to its Task execution in a
separate immutable table. Ownership and caller-relative flags are not added to
the sealed Bundle; historical payloads and links are not reconstructed.

Bundle v2 adds exactly the root `verification_basis` object and
`runner_observation` field to the v1 payload. For the caller-attestation and
not-required branches,
`verification_basis` has exactly `basis_version=1`, the derived `kind`, the
matching nullable `verification_receipt_id`, and
`runner_observation_id=null`; `runner_observation` is null. Its envelope uses
`format_version=2` and digest domain
`taskgov-completion-evidence-bundle-v2\0`. The preserved v1 envelope, payload,
domain, bytes, and digest are unchanged.

Evidence JSON is a deterministic one-way SQLite projection. Canonical sorted-key compact UTF-8 JSON uses integer-only JSON values where numeric, preserves valid Unicode without normalization, and ends each file with one LF. A schema-v20-through-v29 index uses envelope `format_version=2`, digest domain `taskgov-evidence-index-v2\0`, and adds exactly nullable `bundle_format_version` to each entry: null for `legacy_unknown`, 1 for a preserved v1 Bundle, 2 for a native v2 Bundle, and 3 for a validated continuation Bundle. Native entries reference `bundles/<completion-evidence-bundle-id>.json`; the projection may therefore reference preserved source-19/v1 and source-20/21/22/23/24/25/26/27/28/v2 Bundles alongside new source-29/v2 or v3 Bundles without rewriting existing payload bytes or digests. The index reports its actual database source schema. Pre-v19 entries are `legacy_unknown` with null Bundle/file fields.
The index includes every cycle, is ordered by Task ID, ordinal, and cycle ID, and is capped at 100,000 entries and 64 MiB without truncation. Publication flushes immutable Bundle files and atomically replaces `index.json` last; SQLite remains canonical, unreferenced files are ignored, and JSON is never imported or used to repair the database.
Contention or failure preserves the last-good index and committed Task result, leaves projection due, and adds only `evidence_projection_deferred` or `evidence_projection_failed`. Setup is the sole explicit repair; doctor only reports stored projection facts. Evidence JSON exposes no Evidence command, custom path, Viewer field/UI, browser launch, server, watcher, or network action and invokes neither Analyzer nor Runner. A current schema-v40 Runner-backed Bundle, like its schema-v29/v30/v31 predecessors, projects only the already-sanitized stored observation under the [shared Runner protocol](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol); publication adds no normal-loop call.

<a id="assurance-evidence-references-and-finding-snapshots"></a>

## Assurance, Evidence References, And Finding Snapshots

Every Evidence Reference has exactly one assurance class and an independent
versioned producer:

```text
assurance_class = machine_observed | bound_attestation |
  deterministically_derived | external_reference | legacy_unknown
producer_class = taskgov_core | taskgov_git | trusted_caller |
  legacy_migration | external_system | verification_runner | taskgov_answer_collector
producer_version = positive integer
```

`machine_observed` means a bounded deterministic component directly observed
the stated local process or Git-object fact, not that taskgov authenticated the
machine, environment, user, or external meaning. `bound_attestation` is a
trusted caller assertion bound to the exact Task, Contract, target, and
generation. `deterministically_derived` is a pure versioned derivation that
cannot be stronger than its sources. `external_reference` retains an external
identity without claiming its content, existence, authority, or semantics.
`legacy_unknown` is irrecoverable absent origin; migration and projection must
not fill or strengthen it. Retired `llm_derived` and `batch_analyzer` occur only
in old-schema compatibility/rejection vocabulary, not the current allow-lists.
Inference never satisfies a verification, review, completion, or release gate.
Producer values are labels, not authentication, signatures, process identity,
independence, or authority.

The v1 source dispatch is exact and uses producer version 1:

| Source kind/state | Assurance / producer | Immutable source projection | Current criterion relation |
|---|---|---|---|
| `artifact_manifest/complete_git` | `machine_observed/taskgov_git` | manifest ID/state/object format/comparison base/entry count/digest/null omission | acceptance `completion_basis`, when present |
| `artifact_manifest/opaque_target/diff_fingerprint` | `bound_attestation/trusted_caller` | manifest ID/state/target kind/digest/`artifact_content_not_observed` | acceptance `completion_basis`, when present |
| `artifact_manifest/opaque_target/external_revision` | `external_reference/external_system` | the same closed opaque projection | acceptance `completion_basis`, when present |
| `verification_receipt/recorded` | `bound_attestation/trusted_caller` | Receipt ID, subject basis and IDs, result, duration, coverage, creation time; no legacy label or compatibility value | verification `verification_attestation`, exactly once |
| `review_receipt/recorded` | `bound_attestation/trusted_caller` | Receipt ID, reviewer key, kind, verdict, summary, approval, creation time, and native v1/null provenance | acceptance `review_assessment` for each selected qualifying Receipt, when present |
| `review_receipt/recorded` with v2 provenance | `bound_attestation/taskgov_answer_collector` | the same Receipt assertion with complete native v2 provenance | acceptance `review_assessment` for each selected qualifying Receipt, when present |
| `review_finding/recorded` | `bound_attestation/trusted_caller` | Finding ID, Receipt ID, severity, original summary, creation time | acceptance `review_finding` for current-generation Findings, when present |
| `completion_evidence/git_commit` | `machine_observed/taskgov_git` | cycle ID/time and exact six-field completion evidence | acceptance `completion_basis`, when present |
| `completion_evidence/external_revision` | `external_reference/external_system` | the same closed completion projection | acceptance `completion_basis`, when present |
| `completion_evidence/commit_not_required` | `bound_attestation/trusted_caller` | the same closed completion projection | acceptance `completion_basis`, when present |
| `runner_observation/recorded` | `machine_observed/verification_runner` | the closed sanitized Runner observation projection | verification `runner_observation` only for the active gate-eligible branch |

Each `evidence_reference` stores exact project/Task/Contract ownership,
authority snapshot, nullable criteria, complete target tuple, source ID/state,
assurance/producer/version, nullable completion-cycle ID, and digest. Criteria
must equal the snapshot links; Verification Receipt references require
subject-basis one and its matching verification criterion; only completion
evidence has a cycle ID; and a Finding copies its Receipt binding. Callers
supply none of the dispatch, assurance, producer, binding, or relation.
Evidence Reference IDs are
`tg_evidence_reference_<16-lowercase-hex>`.

The reference digest is SHA-256 over
`taskgov-evidence-reference-v1\0` plus canonical JSON containing the exact
source kind/state and projection, every required/nullable binding,
assurance/producer/version, and no random reference ID or creation time. A
Finding reference excludes `status`, `resolution_summary`, and `resolved_at`;
resolution does not mutate or supersede it. A criterion link copies its source
class and producer exactly; no link, Bundle, projection, analysis, or Runner
operation transitively upgrades assurance.

Criterion links use IDs `tg_criterion_evidence_link_<16-lower-hex>` and exactly
`verification_attestation|review_assessment|review_finding|completion_basis|
runner_observation`. Construction is mechanical: when
acceptance exists, the current manifest and completion evidence receive
`completion_basis`, selected qualifying Review Receipts receive
`review_assessment`, and current-generation Findings receive `review_finding`;
when verification exists, its selected manual Receipt receives
`verification_attestation`, or the gate-eligible Runner Reference receives
`runner_observation`. Absent criteria omit their links without removing valid
Bundle members. Current schema v22 has no `derived_analysis` Reference/link
reservation or writer; old-schema DDL remains available for compatibility.

A Bundle Finding snapshot contains all current-target-generation Findings and
all earlier high/medium Findings, excludes earlier low Findings, and orders by
target generation, creation time, then Finding ID. It has exactly
`review_finding_id`, `review_receipt_id`, `target_generation`, `severity`,
`summary`, `status`, `resolution_summary`, `created_at`, `resolved_at`,
`evidence_reference_id`, `assurance_class`, `producer_class`,
`producer_version`, and `digest`. Native Findings carry their Reference and
`bound_attestation/trusted_caller/1`; pre-v18 Findings have a null Reference and
`legacy_unknown/legacy_migration/1`, create no link, and add
`historical_finding_reference_absent` once. The snapshot digest is SHA-256 over
`taskgov-completion-bundle-finding-snapshot-v1\0` plus canonical JSON of every
preceding field except `digest`.

Every native completion inserts exactly one immutable Bundle with ID
`tg_completion_evidence_bundle_<16-lowercase-hex>` in the same transaction as
its cycle, Task update, event, and source-generation advance. The complete
Bundle-v1 omission vocabulary, in order, is exactly
`acceptance_criterion_absent`, `verification_criterion_absent`,
`artifact_content_not_observed`, and
`historical_finding_reference_absent`. They respectively mean revision-zero
Contract acceptance, trimmed-empty Task verification, an opaque target, and at
least one selected pre-v18 Finding with unknown Reference provenance. Empty
Finding arrays and tier-derived Receipt counts are represented directly, not as
omissions. Pre-v19 cycle absence is represented only by an index
`legacy_unknown` entry and never by a native Bundle. Reopen validates but never
edits a prior cycle or Bundle; later completion creates a new one and historical
Bundles never satisfy a current gate.

For continuation-based completion, these same immutable assertions and
References also participate in the
[complete continuation graph](#conditional-continuation-evidence). Validation
checks the full history and resolution relations; splitting the implementation
into [responsibility checks](evidence-design.md#continuation-graph-validation)
does not permit a partial graph or change its canonical bytes or rejection rules.

<a id="canonical-evidence-bundle-and-index-formats"></a>

## Canonical Evidence Bundle And Index Formats

The published Evidence paths are
`.taskgov/current/evidence/index.json` and
`.taskgov/current/evidence/bundles/<completion-evidence-bundle-id>.json` beneath
the governed project. The fixed publication baseline described below is
separate disposable control metadata. There is no public command, custom path,
import, endpoint, watcher, background worker, or Viewer Evidence UI.

Canonical JSON accepts only null, Boolean, string, integer, array, and object;
rejects floats, nonfinite values, lone surrogates, duplicate keys, and invalid
Unicode; emits shortest-decimal integers and lowercase literals; uses the short
escape for quote, backslash, and supported controls and lowercase `\u00xx` for
other JSON controls; does not escape slash or valid non-ASCII scalars; orders
object keys by Unicode code point; emits no insignificant whitespace; and never
normalizes text. Durable files are BOM-free UTF-8 with one terminal LF.

A preserved Bundle-v1 file is exactly this no-extra-key envelope plus LF:

```text
{"bundle_digest":"sha256:<64-lowercase-hex>","format_version":1,"payload":<bundle-payload>}
```

Its payload has exactly these keys and values:

| Key | Exact value |
|---|---|
| `artifact_manifest` | `{artifact_manifest_id,state,object_format,comparison_base,digest,omission_code,entries}`; nullable fields are null and entries are exact ordinal rows `{ordinal,kind,old_path,new_path,before_mode,before_object_id,after_mode,after_object_id}` |
| `authority_snapshot` | `{authority_snapshot_id,generation,digest}` |
| `bundle_id` / `bundle_version` | Bundle ID / integer `1` |
| `completion_cycle_id` / `cycle_ordinal` / `sealed_at` | cycle ID / positive integer / canonical UTC string |
| `completion_evidence` | `{kind,revision,reason,external_revision_approved,completion_commit_required,completion_commit_hash}` with flags as `0|1` |
| `contract` | `{revision,specified,scope,acceptance,constraints,authority_ref}` with Boolean `specified` |
| `criteria` | `{criterion_id,kind,text,digest}` rows ordered acceptance then verification; absent criteria have no row |
| `criterion_links` | objects `{criterion_evidence_link_id,criterion_id,evidence_reference_id,relation,assurance_class,producer_class,producer_version}` ordered by criterion kind, criterion ID, fixed relation order, Reference ID, then link ID |
| `evidence_references` | objects `{evidence_reference_id,source_kind,source_state,source_id,assurance_class,producer_class,producer_version,contract_revision,authority_snapshot_id,acceptance_criterion_id,verification_criterion_id,target_kind,target_value,target_base_revision,target_generation,completion_cycle_id,digest}` ordered by fixed source-kind order, source ID, then Reference ID; nullable bindings are null |
| `finding_snapshots` | exact snapshot rows in the [Finding order](#assurance-evidence-references-and-finding-snapshots) |
| `omissions` | unique strings in fixed omission order |
| `project_id` | project ID |
| `review_receipts` | selected objects `{review_receipt_id,reviewer_key,receipt_kind,verdict,summary,user_approved,created_at,review_provenance}` in qualifying gate-basis order; `user_approved` is `0|1` and provenance is v1 or null |
| `source_schema_version` | integer `19` |
| `target` | `{kind,value,base_revision,generation,capture_version}` |
| `task` | `{task_id,title,description,review_tier,verification}` |
| `verification_receipt` | null without a verification criterion; otherwise `{verification_receipt_id,verification_subject,result,duration_ms,scope_coverage,created_at}` with subject exactly `{basis_version,kind,authority_snapshot_id,verification_criterion_id}`, basis 1/kind `task_verification_criterion`, and no legacy-label key |

The fixed relation order is
`verification_attestation,review_assessment,review_finding,completion_basis,
runner_observation`; the fixed Reference source-kind order is
`artifact_manifest,verification_receipt,review_receipt,review_finding,
completion_evidence,runner_observation`. Text tie-breakers use
unsigned UTF-8 order; generations and ordinals compare numerically. The v1
Bundle digest is SHA-256 over
`taskgov-completion-evidence-bundle-v1\0` plus canonical payload bytes without
LF. The file digest hashes the complete envelope and LF.

A preserved v1 index is the exact no-extra-key envelope
`{"format_version":1,"index_digest":"sha256:<64-lowercase-hex>","payload":<index-payload>}`
plus LF. Its payload has exactly `source_schema_version=19`, `project_id`,
nonnegative `projection_generation`, `bundle_count`, `legacy_count`, and
`entries`. Each entry has exactly `task_id`, `completion_cycle_id`,
`cycle_ordinal`, `bundle_state`, `bundle_id`, `bundle_file`, `bundle_digest`,
`file_digest`, and `sealed_at`. Native entries have state `native` and five
non-null Bundle/file/seal fields; `legacy_unknown` entries have all five null.
Entries order by Task ID, cycle ordinal, then cycle ID and counts equal their
states. The index digest is SHA-256 over `taskgov-evidence-index-v1\0` plus
canonical payload bytes without LF.

Current index format v2 preserves that payload and ordering and adds exactly
nullable `bundle_format_version` to each entry: null for `legacy_unknown`, 1
for preserved Bundle v1, and 2 for Bundle v2. It uses domain
`taskgov-evidence-index-v2\0`. Bundle v2 preserves every v1 member and adds only
the closed `verification_basis` and nullable `runner_observation` roots defined
by the [shared schema-v21/v22 verification-basis contract](specification.md#schema-v21-persistence-compatibility-and-shared-runner-protocol). Existing v1/v2 bytes and
digests are immutable.

Runner References and Bundle v2 retain the captured `runner_policy_digest`
and the existing measurement members under the
[Runner policy and accounting contract](runner-execution-specification.md#runner-policy-and-accounting).
No producer or reader substitutes zero for an unmeasured value or reinterprets
captured measurements using the current OS. The exact POSIX policy identity
selects its explicit unmeasured-auxiliary shape; this changes no envelope,
member set, domain, assurance, or previously sealed bytes.

Numerical Task usage is separate from qualifying Evidence. The
[immutable usage store](database-specification.md#immutable-usage-evidence)
owns usage snapshots and exact-cycle links; neither late observations nor
shared-component merges rewrite a sealed Bundle or insert a qualifying
Reference into it. Separate resolver-owned `usage/snapshots/<snapshot-id>.json`
files preserve snapshot bytes; `usage/index.json` format
`taskgov-usage-index-v1` contains project ID, structural core digest, all snapshot
IDs, current non-superseded IDs, and currently revalidated immutable cycle links.
Restored-away references remain stored history but are omitted from active
associations, never rebound to another cycle. The publisher writes
snapshots first and replaces index last under its own zero-wait lock. Failure
keeps the last-good index and pending publication. Index files are a projection,
not core state, authorization, current review evidence or a completeness proof.

Standalone Evidence validation preserves the earlier admission of any
well-formed SHA-256 policy label with the legacy accounting shape. In
particular, a legacy qualifying PASS still has all three measured values;
accepting its opaque label does not identify it as the native Windows policy
or admit that label to a canonical Runner graph. Only the exact POSIX label
selects the new measurement shape. Native graph admission remains with the
Runner owner, and standalone file consistency never establishes current
execution or completion authority.

Publication captures one coherent DB generation. Routine publication uses
structural project/schema/binding admission, the complete thin cycle/Bundle
identity-and-digest inventory, and semantic validation of only unpublished
Bundles and their necessary references. It performs no global Task, review,
ownership or Runner-history audit and reconstructs no published Bundle body.
Selected validation retains structure, provenance, digest and size checks;
published membership comes from the exact acknowledged index, never a row
offset inferred from a count. Fresh effect guards recheck project, binding,
physical DB instance, enabled policy and captured generation. Publication
writes and flushes immutable Bundle files first, and atomically replaces the
index last. The index is the filesystem commit point. Consumers ignore
unreferenced files and reject wrong identity/version/project/digest. Taskgov
also compares index generation with canonical SQLite; a standalone consumer
can prove only file self-consistency and declared generation. The index covers
every cycle, has at most 100,000 entries and 67,108,864 UTF-8 bytes, and is
never truncated. A Bundle is capped at 16,777,216 bytes.

The fixed local `publication-baseline.json` retains the acknowledged index and
its project/binding, DB file identity, schema and baseline format. This is
disposable publication control, not an integrity certificate, qualifying
Evidence or backup authority. Ordinary DB updates do not invalidate it; DB
replacement, restore, relocation, schema/format change, missing or invalid
baseline requires the existing explicit Setup repair. No routine fallback
audits all history. First initialization and explicit repair establish the
baseline only after complete source validation and successful publication.
Existing installations without it use that same repair boundary; no CLI or
normal LLM step is added. Unknown and unsafe files retain existing rejection.

Under the Evidence lock, Bundle files precede index replacement, the conditional
SQLite outcome follows, and the baseline is saved last. An index ahead of the
SQLite acknowledgement is not adopted: its unacknowledged Bundle IDs are
revalidated and publication resumes. If only baseline saving was interrupted,
the exact index acknowledged by SQLite can restore it. Baselines ahead of
SQLite, inconsistent membership, foreign identities or unsafe files fail closed.
The existing two-capture limit, immutable bytes, last-good index and separation
between Task success and maintenance outcome remain. Routine success does not
assert that previously published bodies or unrelated database history were
reaudited. Explicit Setup/physical inspection and independent Reader validation
retain their full applicable checks.

<a id="evidence-interpretation-and-retired-analyzer-boundary"></a>

## Conditional Continuation Evidence

This candidate activates only with the complete
[review continuation plan](review-continuation-plan.md#sequential-phases-and-verification).
Bundle format three applies only when the completion basis contains a
continuation. It preserves every version-two payload member and adds exactly
`review_continuation_basis`. The Bundle has `bundle_version=3`, source schema 29
and domain `taskgov-completion-evidence-bundle-v3\0`. Index format two additionally
admits `bundle_format_version=3`; its existing digest domain is unchanged.
All previously sealed files and payload bytes remain unchanged.

The new root has exactly `version=1`, `continuations`, `reviewers`,
`retained_originals`, `judgments`, `resolutions`, `receipts`, `session_bindings`,
`references`, `findings` and `effective_receipt_ids`. It contains the complete graph relevant to this
Task/Contract/target, not a display prefix. Core relation rows use the closed
columns in the
[storage design](database-design.md#conditional-review-continuation-storage).
Receipts retain their existing assertion projection plus judgment revision;
session bindings retain their existing closed projection; References and
Findings use their existing validated source projections. Lists order by their
primary keys using unsigned UTF-8 order; effective IDs order by reviewer key
then Receipt ID. Digests and source assertions retain their original domains.
Superseded unjudged slots retain null results and never become invented
Receipts. A superseded round has its retirement fields and explicit successor.
Every published old-context Receipt has an exact consumed original capture in
a registered descendant. The independent reader recomputes the full sidecar
metadata seal, ancestor relation and consumption; unused captures in superseded
rounds remain null historical facts. Pending rounds never enter a sealed graph.

The locked completion gate freezes this graph in the same transaction as the
cycle and Bundle. Gate basis version two retains all version-one counts and
qualifying links, computed from validated effective heads instead of counting
historical verdicts. No pending continuation or unresolved Finding may qualify.
The independent reader validates all relation ownership, immutable assertion
and Reference digests, actual session equality, complete predecessor chains,
typed resolution links, and the deterministic effective selection. It recomputes
counts and compares the selected qualifying Receipts with the existing Bundle
root; a caller-provided head list or later PASS is not proof. Historical NG and
its Findings stay in the graph. Format three neither upgrades assurance nor
introduces raw result bodies, reasons outside the existing sanitized fields,
current runtime observations or numerical usage into completion evidence.

The graph is retained in the immutable Bundle's nullable
`continuation_basis_json`, not recomputed from later live state. Historical
projection and reentry validate its canonical form and source relations while
preserving its exact selected/resolution snapshot. Graph receipts have the
existing eight-member Bundle Receipt assertion plus `judgment_revision`;
Findings have exactly `review_finding_id`, `review_receipt_id`, `severity`,
`summary`, `status`, `resolution_summary`, `created_at`, `resolved_at`.
Graph References are only recorded Receipt/Finding References, using their
existing closed fields; session rows keep their five existing binding fields.
Every graph item binds the Bundle's same project/Task, Contract/criteria and
four-part target. Extra current or historical relations are not silently
added to a sealed graph. A re-opened Task's later links cannot alter old bytes.

In both graph versions, continuation `target_generation` and judgment
`judgment_revision` are strict positive integers within the existing signed
64-bit range. Boolean values are not integers for this contract, even when
they compare equal to the corresponding validated basis or Receipt value.
Type-invalid graph values fail with `evidence_ledger_inconsistent`; this does
not regenerate or reinterpret previously sealed Evidence.

<a id="collected-answer-evidence"></a>

## Collected Answer Evidence

Schema 30 adds the closed collected-answer provenance arm below, using the
[current collection value schemas](database-design.md#collected-answer-value-schemas)
and [five-field answer contract](review-completion-specification.md#collected-review-answers).
Its exact fields are `review_provenance_id`, integer `provenance_version=2`,
`answer_attestation`, `assignment`, `host_observation`,
`assurance_class="bound_attestation"`,
`producer_class="taskgov_answer_collector"`, integer `producer_version=1`,
and `digest`. This arm applies only to independent Receipts, including a valid
`unable_to_review`; unable makes no completed-review assertion and blocks the
shared completion gate independently of other PASS results.

`answer_attestation` is exactly `{protocol,attestation,request_digest,original,
payload}`. Protocol is `review-answer-v1`; attestation is
`assigned-independent-review-v1`; request digest matches the saved immutable
request, `original` is the current OriginalRef without path, and `payload` is
exactly the five-field answer. `assignment` is exactly the current SlotBinding
assignment. `host_observation` is exactly `{basis_digest,preparation_id,slot,
attempt,parent_session_id,reviewer_session_id,turn_id,message_id,binding_source,
answer_source,terminal_source,model,skill,methods}`. Its identities, source
operations and digests match validated Metadata; no mandatory fact is nullable.
Each of model/skill/methods has the exact unknown object specified below.
No other keys are admitted. The entire canonical provenance object is capped
at 262,144 UTF-8 bytes, separately from the whole-Bundle bound.

Attestation retains the exact protocol/attestation/request digest, path-free
original/payload byte metadata and all five sanitized answer fields, with every
Finding/check/limitation in original order. Normalized Receipt/Finding strings
must equal the corresponding retained payload strings after current
normalization; no Finding is dropped. Assignment records requested profile,
lens, model/effort/Skill/context only. Host observation binds the actual
preparation/slot/attempt, parent/reviewer/turn/message, basis digest and admitted
dispatch/answer/terminal source. For a version-two collection basis, the
binding source is instead adapter version two `reviewer_tracking`: it attests
to the dedicated reviewer and admitted observation boundary, not an exact
additional-request dispatch-to-turn relation. Its answer/terminal sources also
use adapter version two and identify the frozen first successfully observed
valid completed answer. The existing producer version remains one; the
explicit basis/source versions distinguish these guarantees without relabelling
older provenance or changing Reference attribution. Actual model, Skill and methods remain exactly
`{state:"unknown",value:null,source:null}` for both adapter versions. Requested
values and free-text checks cannot fill these unknowns. Assurance remains an
attestation; observation does not authenticate identity, review quality or truth.

For a worker-launched initial review, all three host observation sources name
`codex-app-server-worker-review` version two. The verified reviewer and first
turn correspond to the slot's durable launch intent under the attempt selected
by the published preparation. Registration verifies this relation before
recording the Receipt. The answer and terminal
observations identify that reviewer's response to the issued request. The
original, Receipt and any retained capture preserve this source when read from
a later continuation. The parent session identifies the Task owner, while
the adapter identifies who launched the reviewer. Existing source labels,
producer version and digest domains retain their meaning.

A legacy reviewer's new collected continuation may derive future dedication
from an explicit saved migration declaration rather than native initial-child
proof. Its tracking observation still makes no historical dispatch claim.
New requested launch attributes stay unknown where no request fact was retained;
old review provenance is not converted into new launch evidence. This adds no
Evidence arm and rewrites no original, predecessor Receipt or sealed Bundle.

The v2 provenance digest is SHA-256 over `taskgov-review-provenance-v2\0` plus
canonical JSON of `{project_id,task_id,review_receipt_id,receipt_kind,target,
provenance}`. Target contains the existing five fields; provenance excludes only
its random ID and digest. Old v0 absence, v1 assertion bytes/domains, null
not-required provenance, and already sealed Bundles retain their exact meaning.

Source-30, source-31, source-32, source-33, source-34, source-35, source-36, source-37, source-38, source-39 and source-40 Bundles use integer format/version four and domain
`taskgov-completion-evidence-bundle-v4\0`. They retain format-three root members,
including mandatory `review_continuation_basis`, which is null without a
continuation. A non-null value is graph version two: exactly graph-one fields
plus `collected_captures`. Each collected capture is the closed path-free
`{capture_identity,source_metadata,evidence_digest,result_receipt_id}` row.
Its digest uses `taskgov-collected-review-capture-evidence-v1\0` over exactly
`{capture_identity,source_metadata}`, excluding the separately validated
one-time Receipt link. The Reader does not access private original paths or
claim to recompute their native physical metadata seal.

Graph validation checks source/consumer ancestry and root preparation, the
source continuation's exact ID, sequence and selection digest, complete
execution basis/route, slot/session uniqueness, unchanged source metadata across
transfers, correction and completed-turn facts, session/original binding and
every overlapping linked v2 provenance field. A consumed capture's source
binding reviewer key must equal its linked Receipt's reviewer key; matching
session IDs and recomputed seals do not replace that comparison. Superseded
source continuation results require exactly one consumed capture in a registered descendant;
superseded unused consumers may retain null links. Pending consumers never enter
a sealed graph. A retained, already registered initial Receipt remains usable
by its existing ID; an initial null source context is not evidence of whether
registration previously occurred. Native registration/capture admission owns
that distinction. Recomputed hashes never excuse inconsistent declared graphs.

Late, never-selected initial originals admitted by the version-two submission
retain null source-continuation judgments and their original provenance. They
are not added to the frozen preparation-capture subset. Existing capture slots
still identify their actual dispatch positions; late initial entries follow
that subset. Their Receipt/source/dispatch registration is atomic with the
consumer registration. Sealed graph and Bundle versions, old projection bytes
and all existing graph validators retain their meaning.

Native sealing, reentry and projection compare the complete ordered capture
inventory for every consumer continuation in the frozen graph, including
historical and registered consumers. A missing capture or an empty replacement
list fails even when Bundle digests are recomputed. The comparison excludes
consumers created after that frozen snapshot; later Task history cannot rewrite
or invalidate an otherwise unchanged sealed Bundle. This native completeness
check does not give the independent public Reader unavailable initial-source
registration history.

Source-30, source-31, source-32, source-33, source-34, source-35, source-36, source-37, source-38, source-39 and source-40 Evidence indexes use envelope format three and digest domain
`taskgov-evidence-index-v3\0`; entry fields remain those of index two, with
`bundle_format_version` additionally admitting four. Indexes may reference
preserved Bundle versions one through three without rewriting them. Old index
formats, Bundle formats and graph versions are not broadened in place. Existing
whole-Bundle/index size bounds, publication and last-good behavior remain.

Source 31 retains those same formats and domains after the
[criterion-link migration](database-specification.md#collected-answer-criterion-link-repair).
Its collected review-assessment links copy the exact Reference assurance,
producer and producer version under the existing link contract. The physical
repair neither relabels source-30 Bundles nor reseals any retained evidence.
Source 33 retains those contracts after the
[own-review index migration](database-specification.md#schema-v33-own-review-lookup),
without changing a prior source's format or digest domain.
Source 34 retains them after the
[Viewer tracking migration](database-specification.md#schema-v34-viewer-tracking-foundation).
The tracking metadata does not enter sealed Evidence or affect its gates.
Source 35 retains the same formats and domains after the
[Runner lookup migration](database-specification.md#schema-v35-runner-closure-lookup).
Neither lookup indexes nor disposable Viewer cache metadata enter sealed Evidence.
Source 36 retains the same formats and domains after the
[Viewer Finding lookup migration](database-specification.md#schema-v36-viewer-finding-lookup).
Source 37 also retains those formats and domains after the
[Evidence Reference lookup migration](database-specification.md#evidence-reference-source-lookup).
Source 38 keeps the same Bundle and index formats. Its [commit subject reference](database-specification.md#integrated-subject-reference) stays in the private artifact manifest.

## Evidence Interpretation And Retired Analyzer Boundary

Facts, caller declarations, LLM inference, and uncertainty are not
interchangeable. Derived explanations do not satisfy verification, review,
completion, or release gates and cannot upgrade the assurance of their sources.

The Analyzer runtime is retired. `derived_analysis`, `llm_derived`, and
`batch_analyzer` remain only in old-schema compatibility/rejection vocabulary;
current schema v22 removes their unused reservations. Unrelated
`deterministically_derived` uses remain supported. Reservation cleanup preserves
valid durable rows, Evidence formats, canonical byte/digest rules, and Runner gates.
Existing ignored `state/current/analysis/` artifacts remain untouched and inert;
there is no cleanup, import, relocation, or repair path for them.

Independent Evidence reading/validation is retained only in repository tests.
It checks file self-consistency, declared generation, versions, identities,
canonical bytes/digests, relations, and existing bounded semantics/privacy
rules. It does not authenticate authors, prove source-code correctness, or
establish freshness against SQLite. No runtime reader, report schema, renderer,
citation-generation subsystem, or future Reporting adapter is retained. Any
later non-test reader path requires a separate product decision.

## Conditional Runner Provenance

For [R3 and the integrated cutover](automatic-completion-redesign-plan.md#runner-redesign)
bind the new Runner observation to its exact target and captured verification
basis with a versioned reference to the resolved procedure digest, captured
execution policy and manifest-bound Runner implementation. Preserve the
launch state, outcome, reason and step accounting. The reference must remain
verifiable after the current procedure changes. Exclude command bodies,
arguments, output and private paths. No unrelated project Plan digest
participates in new evidence.

For the isolated candidate replace the five physical Plan fields in the
Runner source projection with `procedure_version` (integer 3),
`procedure_digest` (canonical approved steps), `binding_digest` (the
captured Task selection) and `grant_revision` (the project choice at
capture). Use the same four values in the resolution. Each digest has
the existing labeled SHA-256 form. The revision is the Setup-issued
32-character lowercase hexadecimal value. Reject a mixed projection,
a legacy policy with these fields or a procedure policy without them.
The two captured change identifiers establish what authorized the run.
Apply the [current completion decision](review-completion-specification.md#conditional-verification-decision)
separately when using the result.

The [fixed Python executable](runner-execution-specification.md#run-limits-and-results)
is transient. Store no interpreter identity for any outcome. Keep
`runtime_digest` null in the resolution and in every projection that
defines the field. Writers and readers reject a non-null value or omission
of a required field. Null conveys no launch or success information.

Preserve previous reference and Bundle bytes, domains, accounting scopes
and readers. Distinguish new CPU policies from old identities. Reject
unknown versions, missing binding data and cross-policy substitution.
Require matching writer and independent-reader fixtures for old and new
formats before activation. Existing Verification Receipt retention stays
unchanged.
