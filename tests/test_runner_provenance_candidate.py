"""Versioned Runner records and Evidence on a disposable candidate database."""

from contextlib import closing
from dataclasses import asdict, replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tests import evidence_reader_oracle as independent
from tests.runner_execution_support import install_candidate_provenance
from tests import test_m242_runner_model as model
from tests import test_m243c_runner_gate as controls
from tests.current_database_fixture_support import ordinary_current_database, uses_current_database_fixture
from tests.test_runner_procedure_edit import validate_candidate_rows
from tests.test_runner_procedure_store import install, procedure, writer
from task_governance_tool import evidence_ledger, evidence_projection, runner_execution_choice as execution
from task_governance_tool import runner_procedure_store as store, verification_runner as runner
from task_governance_tool import verification_runner_repository as repository
from task_governance_tool import verification_runner_service as service
from task_governance_tool import schema_collection_task_indexes as schema
from task_governance_tool.evidence_validation_repository import capture_evidence_projection
from task_governance_tool.schema_review_continuation import _owned_fingerprint
from task_governance_tool.session_identity import capture_caller_identity
from task_governance_tool.setup_runner_choice import RunnerChoice
from task_governance_tool.sqlite_connection import connect_existing, StorageError
from task_governance_tool.task_values import TaskValidationError


def resolution_values(policy):
    return dict(
        model.resolution_values(), runner_policy_digest=policy, plan_state="procedure",
        target_material_digest="sha256:" + "0" * 64,
        procedure_version=3, procedure_digest="sha256:" + "1" * 64, binding_digest="sha256:" + "2" * 64,
        grant_revision="3" * 32, gate_eligibility_version=1, step_count=1,
        coverage="full", route="runner", reason=None,
    )


def passing_sources(policy):
    resolution = resolution_values(policy)
    auxiliary = None if policy == runner.RUNNER_CANDIDATE_POSIX_POLICY_DIGEST else 1
    observation = dict(
        model.projection_observation(resolution), route="runner", outcome="pass",
        reason=None, launch_state="launched", complete_plan=1, completed_step_count=1,
        total_step_count=1, gate_eligibility_version=1, cpu_time_ms=1,
        total_process_count=auxiliary, peak_job_memory_bytes=auxiliary,
    )
    source = runner.runner_observation_source_projection(resolution=resolution, observation=observation)
    legacy = {key: value for key, value in source.items() if key not in runner.PROCEDURE_FIELDS}
    legacy.update(plan_blob_object_id=None, plan_version=1, plan_id="legacy",
                  plan_raw_digest=source["procedure_digest"], plan_semantic_digest=source["binding_digest"])
    return source, legacy


class RunnerProvenanceTests(unittest.TestCase):
    def test_resolution_identifies_only_the_captured_procedure_and_policy(self):
        values = resolution_values(runner.RUNNER_CANDIDATE_POLICY_DIGEST)
        sealed = runner.resolution_idempotency_digest(values)
        self.assertEqual(sealed, model.expected_digest(b"taskgov-verification-runner-resolution-v2\0", values))
        for field in ("procedure_digest", "binding_digest", "grant_revision", "runner_policy_digest"):
            changed = dict(values)
            changed[field] = (runner.RUNNER_CANDIDATE_POSIX_POLICY_DIGEST if field == "runner_policy_digest"
                              else "6" * 32 if field == "grant_revision" else "sha256:" + "6" * 64)
            self.assertNotEqual(runner.resolution_idempotency_digest(changed), sealed)
        for key, bad in (
            ("procedure_version", 4), ("procedure_digest", None), ("grant_revision", "unapproved"),
            ("binding_digest", None), ("runner_policy_digest", runner.RUNNER_POLICY_DIGEST),
            ("gate_eligibility_version", 0), ("runtime_digest", values["binding_digest"]),
            ("selected_entry_digest", values["procedure_digest"]), ("plan_id", "legacy"),
        ):
            with self.subTest(key=key):
                malformed = dict(values, **{key: bad})
                with self.assertRaises(runner.VerificationRunnerModelError):
                    runner.resolution_idempotency_digest(malformed)
                with self.assertRaises(runner.VerificationRunnerModelError):
                    runner.runner_observation_source_projection(
                        resolution=malformed, observation=model.projection_observation(values),
                    )

    def test_both_readers_agree_on_the_new_reference_and_reject_mixed_encodings(self):
        for policy in runner.RUNNER_CANDIDATE_POLICY_DIGESTS:
            source, legacy = passing_sources(policy)
            self.assertFalse(any(key.startswith("plan_") for key in source))
            self.assertIsNone(source["runtime_digest"])
            self.assertEqual(independent._validate_runner_observation(source), source)
            self.assertEqual(evidence_projection._runner_observation(source), source)
            invalid = [
                legacy,
                dict(source, procedure_version=2), dict(source, plan_id="legacy"),
                dict(source, runtime_digest=source["procedure_digest"]),
                dict(source, runner_policy_digest=runner.RUNNER_POLICY_DIGEST),
                dict(source, runner_policy_digest="sha256:" + "3" * 64),
                dict(source, cpu_time_ms=None), dict(source, private_path="private"),
                dict(source, runner_policy_digest=next(iter(runner.RUNNER_CANDIDATE_POLICY_DIGESTS - {policy}))),
            ]
            for field in ("procedure_version", "procedure_digest", "binding_digest", "grant_revision", "runtime_digest"):
                missing = dict(source)
                del missing[field]
                invalid.append(missing)
            for case, value in enumerate(invalid):
                with self.subTest(policy=policy, case=case):
                    with self.assertRaises(independent.EvidenceConsumerError):
                        independent._validate_runner_observation(value)
                    with self.assertRaises(evidence_projection.EvidenceProjectionError):
                        evidence_projection._runner_observation(value)

    def test_both_readers_bound_native_measurements_without_reinterpreting_opaque_evidence(self):
        windows, plan_windows = passing_sources(runner.RUNNER_CANDIDATE_POLICY_DIGEST)
        posix, plan_posix = passing_sources(runner.RUNNER_CANDIDATE_POSIX_POLICY_DIGEST)
        opaque = dict(plan_windows, runner_policy_digest="sha256:" + "3" * 64)
        for source in (windows, posix, dict(plan_windows, runner_policy_digest=runner.RUNNER_POLICY_DIGEST),
                       dict(plan_posix, runner_policy_digest=runner.RUNNER_POSIX_POLICY_DIGEST), opaque):
            for field in ("cpu_time_ms", "peak_job_memory_bytes", "total_process_count"):
                if source[field] is None:
                    continue
                with self.subTest(policy=source["runner_policy_digest"], field=field):
                    for measured in (0, (1 << 63) - 1):
                        valid = dict(source, **{field: measured})
                        self.assertEqual(evidence_projection._runner_observation(valid), valid)
                        self.assertEqual(independent._validate_runner_observation(valid), valid)
                    overflow = dict(source, **{field: 1 << 63})
                    if source is opaque:
                        self.assertEqual(evidence_projection._runner_observation(overflow), overflow)
                        self.assertEqual(independent._validate_runner_observation(overflow), overflow)
                    else:
                        with self.assertRaises(evidence_projection.EvidenceProjectionError):
                            evidence_projection._runner_observation(overflow)
                        with self.assertRaises(independent.EvidenceConsumerError):
                            independent._validate_runner_observation(overflow)

    def test_nonqualifying_results_retain_null_runtime_and_never_become_pass_evidence(self):
        for outcome, reason, launched in (
            ("blocked_prelaunch", "runtime_unavailable", False),
            ("fail", "step_nonzero", True), ("timeout", "timeout", True),
            ("resource_exceeded", "cpu_limit", True), ("cancelled", "cancelled", True),
        ):
            with self.subTest(outcome=outcome):
                resolution = resolution_values(runner.RUNNER_CANDIDATE_POLICY_DIGEST)
                observation = dict(model.projection_observation(resolution), outcome=outcome, reason=reason,
                                   launch_state="launched" if launched else "no_launch", total_step_count=1,
                                   route="runner" if launched else "m21_fallback", gate_eligibility_version=1)
                source = runner.runner_observation_source_projection(observation=observation, resolution=resolution)
                fields = dict(source_kind="runner_observation", source_state="recorded",
                              source_id=source["observation_id"], _validated_runner_eligibility_version=1)
                self.assertIsNone(evidence_ledger.EvidenceSource(
                    source_projection=source, **fields).source_projection["runtime_digest"])
                with self.assertRaises(evidence_ledger.EvidenceLedgerError):
                    evidence_ledger.EvidenceSource(source_projection=dict(
                        source, runtime_digest=source["procedure_digest"]), **fields)
                with self.assertRaises(independent.EvidenceConsumerError):
                    independent._validate_runner_observation(source)
                with self.assertRaises(evidence_projection.EvidenceProjectionError):
                    evidence_projection._runner_observation(source)

    def _pending_candidate(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        fixture = controls.RunnerServiceFixture(root, real_initialization=not uses_current_database_fixture(self))
        _, legacy = controls._launch(fixture)
        controls._persist_terminal(fixture, legacy, branch="pass")
        previous = fixture.generation(legacy.resolution.target_generation)
        initial = fixture.prepared()
        db = self.enterContext(closing(connect_existing(fixture.db)))
        key = fixture.target.project.project_id, fixture.task_id
        with writer(db):
            install(db)
            install_candidate_provenance(db)
            state = store.update(db, *key, expected=None, approved=procedure("private-argument"), action="replace")
        self.enterContext(patch.object(schema, "OWNED_FINGERPRINT", _owned_fingerprint(db, schema._owned_names())))
        self.enterContext(patch.object(schema, "validate_procedure_rows", validate_candidate_rows))
        self.assertEqual(fixture.generation(legacy.resolution.target_generation), previous)
        grant = RunnerChoice(True, "f" * 32)
        choice = execution.ExecutionChoice(*key, "git_snapshot", False, "selected", "run", None, grant, state, state.basis)
        prepared = replace(initial, plan=state.procedure, choice=choice,
                           runner_policy_digest=runner.RUNNER_CANDIDATE_POLICY_DIGEST)
        with patch.object(execution, "_locked_grant", return_value=grant):
            intent = service._persist_launch_intent(
                fixture.target, prepared, caller=capture_caller_identity(), admission=Mock(),
            )
        return fixture, db, intent, previous

    @ordinary_current_database
    def test_capture_requires_the_current_graph_even_for_manual_receipts(self):
        fixture, db, intent, _ = self._pending_candidate()
        key = intent.resolution.project_id, intent.resolution.task_id
        paths = dict(repo=fixture.repo, skill_root=fixture.target.skill_root)
        generation = intent.resolution.target_generation
        grant = self.enterContext(patch.object(execution.setup, "read_runner_choice", return_value=intent.choice.grant))

        def choose(automatic=False):
            snapshot = execution.read_selection(db, *key)
            return execution.select_execution(snapshot, **paths, target_kind="git_snapshot", automatic=automatic)

        self.assertEqual(choose().action, "hold")
        service._persist_cleanup_only(fixture.target, intent.attempt)
        self.assertEqual(choose(True).action, "run")
        grant.return_value = RunnerChoice(False, "a" * 32)
        receipt = choose()
        self.assertEqual(receipt.action, "receipt")

        def assert_blocked():
            before = db.total_changes
            grant.return_value = receipt.grant
            self.assertEqual(choose().action, "hold")
            with patch.object(execution, "_locked_grant", return_value=receipt.grant), self.assertRaises(StorageError):
                execution.recheck_execution(db, receipt, **paths)
            grant.return_value = intent.choice.grant
            self.assertEqual(choose(True).action, "hold")
            self.assertEqual(choose().action, "hold")
            with patch.object(execution, "_locked_grant", return_value=intent.choice.grant), self.assertRaises(StorageError):
                execution.recheck_execution(db, intent.choice, **paths)
            self.assertEqual(db.total_changes, before)

        with writer(db):
            # Marker zero cannot hide the current eligibility-one graph.
            db.execute("UPDATE tasks SET review_target_runner_basis_version=0 WHERE project_id=? AND task_id=?", key)
            assert_blocked()
            db.rollback()
        with writer(db):
            # Leave the marker and older complete graph intact, but remove
            # every row of the current graph from this disposable transaction.
            for table in ("sandbox_events", "attempts", "resolutions"):
                db.execute(f"DROP TRIGGER trg_verification_runner_{table}_no_delete")
                db.execute(f"DELETE FROM verification_runner_{table} WHERE target_generation=?", (generation,))
            assert_blocked()
            db.rollback()
        self.assertEqual(choose().action, "run")

    @ordinary_current_database
    def test_launch_and_handoff_reuse_only_their_own_validated_procedure(self):
        fixture, db, intent, _ = self._pending_candidate()
        key = intent.resolution.project_id, intent.resolution.task_id
        owner = fixture.authority().ownership
        self.enterContext(patch.object(execution, "_locked_grant", return_value=intent.choice.grant))

        def check(*, terminal):
            with patch.object(store, "_decode", wraps=store._decode) as decode:
                result = service.require_current_attempt(fixture.target, intent, owner, terminal=terminal)
                self.assertEqual(decode.call_count, 1)
                return result

        self.assertIsNone(check(terminal=False))
        observation = controls._persist_terminal(fixture, intent, branch="pass")
        self.assertEqual(check(terminal=True), observation)
        with writer(db):
            store.update(db, *key, expected=intent.choice.state, action="detach")
        with self.assertRaises(TaskValidationError):
            check(terminal=True)

    @ordinary_current_database
    def test_current_approval_and_sealed_history_are_distinct(self):
        fixture, db, intent, previous = self._pending_candidate()
        key = intent.resolution.project_id, intent.resolution.task_id
        state = intent.choice.state
        with writer(db):
            self.assertFalse(repository.insert_verification_runner_resolution_locked(
                db, resolution=intent.resolution, attempt=intent.attempt,
            ))
        observation = controls._persist_terminal(fixture, intent, branch="pass")

        with self.assertRaises(StorageError), writer(db):
            db.execute("DROP TRIGGER trg_verification_runner_sandbox_events_no_delete")
            db.execute("DELETE FROM verification_runner_sandbox_events WHERE target_generation=?",
                       (intent.resolution.target_generation,))
            execution.require_capture_graph(db, *key)

        def snapshot():
            return repository.read_current_verification_runner_gate_snapshot(db, project_id=key[0], task_id=key[1])

        original = snapshot()
        previous_generation = previous["resolution"].target_generation
        self.assertGreater(original["target_generation"], previous_generation)
        self.assertEqual(fixture.generation(previous_generation), previous)
        self.assertTrue(original["basis_matches"])
        self.assertEqual(original["observation"], observation)
        self.assertEqual(original["resolution"].binding_digest, state.binding_digest())
        self.assertNotIn("private-argument", repr(original))
        for field, value in (
            ("procedure_digest", "sha256:" + "0" * 64), ("runtime_digest", state.digest),
            ("runner_policy_digest", runner.RUNNER_POLICY_DIGEST), ("plan_version", 1),
        ):
            with self.subTest(field=field), self.assertRaises(StorageError), writer(db):
                db.execute("DROP TRIGGER trg_verification_runner_resolutions_no_update")
                db.execute(f"UPDATE verification_runner_resolutions SET {field}=? WHERE target_generation=?",
                           (value, original["target_generation"]))
                snapshot()
        with writer(db):
            state = store.update(db, *key, expected=state, action="detach")
        self.assertEqual(snapshot(), original)
        with writer(db):
            state = store.update(db, *key, expected=state, action="rebind")
        self.assertEqual(snapshot(), original)
        with writer(db):
            store.update(db, *key, expected=state, approved=procedure("changed"))
            changed = snapshot()
            db.rollback()  # Complete the approved version after checking the proposed replacement.
        self.assertFalse(changed["basis_matches"])
        for name in ("resolution", "attempt", "observation", "reference", "criterion_link"):
            self.assertEqual(changed[name], original[name])
        self.assertEqual(original["resolution"].procedure_digest, state.digest)
        source = runner.runner_observation_source_projection(
            observation=asdict(observation), resolution=asdict(changed["resolution"]),
        )
        self.assertEqual(independent._validate_runner_observation(source), source)
        with patch.object(controls.selection, "_stored_runner_physical_basis_matches", return_value=True):
            controls._seed_review_receipts(fixture)
            completed = controls._complete_with_matching_commit(fixture)
        self.assertEqual(completed.returncode, 0, completed.stdout)
        rendered = capture_evidence_projection(db, project_id=key[0])
        index = independent._validate_index_envelope(json.loads(rendered.index.document))
        entry, = index["payload"]["entries"]
        document = dict(rendered.bundles)[entry["bundle_id"]].document
        self.assertNotIn(b"private-argument", document)
        envelope = json.loads(document)
        options = dict(entry=entry, project_id=key[0], bundle_format_version=envelope["format_version"])
        verified = independent._validate_bundle_payload(envelope["payload"], **options)
        self.assertEqual(verified["runner_observation"], source)
        wrong_version = dict(verified, source_schema_version=39)
        with self.assertRaises(independent.EvidenceConsumerError):
            independent._validate_bundle_payload(wrong_version, **options)
        with self.assertRaises(evidence_projection.EvidenceProjectionError):
            evidence_projection.build_bundle_artifact(wrong_version)
