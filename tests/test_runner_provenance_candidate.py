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


def resolution_values(policy):
    return dict(
        model.resolution_values(), runner_policy_digest=policy, plan_state="procedure",
        target_material_digest="sha256:" + "0" * 64,
        procedure_version=3, procedure_digest="sha256:" + "1" * 64, binding_digest="sha256:" + "2" * 64,
        grant_revision="3" * 32, gate_eligibility_version=1, step_count=1,
        coverage="full", route="runner", reason=None,
    )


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
            resolution = resolution_values(policy)
            auxiliary = None if policy == runner.RUNNER_CANDIDATE_POSIX_POLICY_DIGEST else 1
            observation = dict(
                model.projection_observation(resolution), route="runner", outcome="pass",
                reason=None, launch_state="launched", complete_plan=1, completed_step_count=1,
                total_step_count=1, gate_eligibility_version=1, cpu_time_ms=1,
                total_process_count=auxiliary, peak_job_memory_bytes=auxiliary,
            )
            source = runner.runner_observation_source_projection(
                resolution=resolution, observation=observation,
            )
            self.assertFalse(any(key.startswith("plan_") for key in source))
            self.assertIsNone(source["runtime_digest"])
            self.assertEqual(independent._validate_runner_observation(source), source)
            self.assertEqual(evidence_projection._runner_observation(source), source)
            legacy = {key: value for key, value in source.items() if key not in runner.PROCEDURE_FIELDS}
            legacy.update(plan_blob_object_id=None, plan_version=1, plan_id="legacy",
                          plan_raw_digest=source["procedure_digest"], plan_semantic_digest=source["binding_digest"])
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

    @ordinary_current_database
    def test_current_approval_and_sealed_history_are_distinct(self):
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
        with writer(db):
            self.assertFalse(repository.insert_verification_runner_resolution_locked(
                db, resolution=intent.resolution, attempt=intent.attempt,
            ))
        observation = controls._persist_terminal(fixture, intent, branch="pass")

        def snapshot():
            return repository.read_current_verification_runner_gate_snapshot(db, project_id=key[0], task_id=key[1])

        original = snapshot()
        self.assertGreater(original["target_generation"], legacy.resolution.target_generation)
        self.assertEqual(fixture.generation(legacy.resolution.target_generation), previous)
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
