from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS_ROOT = Path(__file__).resolve().parents[1] / "task-governance-tool" / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from task_governance_tool.evidence_ledger import contract_criterion_digest
from task_governance_tool.reviews import read_review_target_authority_basis
from task_governance_tool.schema_collection_task_indexes import validate_storage
from task_governance_tool.storage import (
    DatabaseTarget, StorageError, StoredTaskVerificationError, connect_initialized, initialize_database,
    project_identity,
)
from task_governance_tool.task_values import TaskValidationError
from task_governance_tool.tasks import add_task, edit_task
from task_governance_tool.verification_runner import RUNNER_MAX_OUTPUT_BYTES
from task_governance_tool.verification_procedure import (
    approve_verification_procedure,
    decode_verification_procedure_input,
)
from task_governance_tool.verification_procedure_repository import read_approved_procedure
from task_governance_tool.setup_features import _runner as setup_runner
from task_governance_tool.verification_runner_plan import (
    VerificationRunnerPlan, VerificationRunnerPlanBasis, VerificationRunnerPlanError,
    decode_verification_runner_plan,
)
from task_governance_tool.verification_runner_plan_authoring import append_approved_task_entry, decode_runner_plan_draft
from task_governance_tool.verification_runner_plan_publisher import runner_plan_mutation_lock


VERIFICATION = "Run the explicitly approved fixture check."
DRAFT = {
    "version": 2,
    "steps": [{
        "step_id": "fixture", "mode": "script", "entrypoint": "verify_fixture.py",
        "argv": [], "cwd": ".", "timeout_seconds": 30, "cpu_seconds": 20,
        "output_byte_limit": RUNNER_MAX_OUTPUT_BYTES,
        "windows_limits": {"memory_mib": 128, "process_limit": 4},
    }],
}


class ApprovedVerificationProcedureTests(unittest.TestCase):
    def test_automatic_append_preserves_existing_plan_version(self):
        existing = VerificationRunnerPlan(1, "taskgov-local-plan", True, ())
        expectation = "a" * 64
        criterion = "sha256:" + "b" * 64
        basis = VerificationRunnerPlanBasis("tg_task_" + "1" * 16, 1, expectation, criterion)
        draft = decode_runner_plan_draft(json.dumps(DRAFT).encode())
        raw = append_approved_task_entry(existing, basis=basis, draft=draft)
        self.assertEqual(decode_verification_runner_plan(raw).version, 1)
        self.assertEqual(decode_verification_runner_plan(raw).entries[0].steps, draft.steps)
        other_steps = [{**DRAFT["steps"][0], "windows_limits": None}]
        incompatible = decode_runner_plan_draft(json.dumps({**DRAFT, "steps": other_steps}).encode())
        with self.assertRaises(VerificationRunnerPlanError) as error:
            append_approved_task_entry(existing, basis=basis, draft=incompatible)
        self.assertEqual(error.exception.code, "plan_version_incompatible")

    def test_setup_runner_selection_shares_the_project_mutation_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary).resolve()
            package = repo / "skill"
            package.mkdir()
            (repo / ".taskgov").mkdir()
            with runner_plan_mutation_lock(repo, package), self.assertRaises(VerificationRunnerPlanError) as error:
                setup_runner(repo, package, False, False)
            self.assertEqual(error.exception.code, "plan_update_busy")
            self.assertFalse((package / "config" / "verification-runner.json").exists())
            self.assertEqual(setup_runner(repo, package, False, False), (False, False, False))

    def test_registration_and_edit_are_durable_and_a_changed_criterion_does_not_revive_old_approval(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = project_identity(root)
            target = DatabaseTarget(project, root / "fixture.sqlite3", True)
            initialize_database(target)
            procedure = {"kind": "inline", "draft": DRAFT}
            with closing(connect_initialized(target)) as connection, connection:
                result = add_task(
                    connection, project, database_target=target, title="Fixture",
                    verification=VERIFICATION, contract_scope="Run the fixture",
                    contract_acceptance="Fixture passes", verification_procedure=procedure,
                )
                task = result.task["task_id"]

            def load(connection):
                authority = read_review_target_authority_basis(connection, project, task)
                return read_approved_procedure(
                    connection, project_id=project.project_id, task_id=task,
                    contract_revision=authority.task["current_contract_revision"],
                    criterion_id=authority.verification_criterion_id,
                )

            with closing(connect_initialized(target)) as connection:
                self.assertEqual(json.loads(load(connection).draft_bytes()), DRAFT)
                for verification in ("Run a different defined check", VERIFICATION):
                    with connection:
                        edit_task(connection, project, task, database_target=target, verification=verification)
                    self.assertIsNone(load(connection))
                with connection:
                    edit_task(connection, project, task, database_target=target, verification_procedure=procedure)
            with closing(connect_initialized(target)) as connection:
                self.assertEqual(json.loads(load(connection).draft_bytes()), DRAFT)

    def test_inline_uses_plan_draft_shape_and_requires_a_declared_criterion(self):
        supplied = {"kind": "inline", "draft": DRAFT}
        exact = approve_verification_procedure(supplied, repo=Path.cwd(), verification=VERIFICATION)
        self.assertEqual(json.loads(exact.draft_bytes()), DRAFT)
        self.assertEqual(exact.shared_digest, None)
        for value, verification in (({**supplied, "command": "arbitrary"}, VERIFICATION), (supplied, "")):
            with self.subTest(value=value, verification=verification), self.assertRaises(TaskValidationError):
                approve_verification_procedure(value, repo=Path.cwd(), verification=verification)

    def test_recovery_validates_procedures_before_report_of_invalid_task_verification(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            project = project_identity(root)
            target = DatabaseTarget(project, root / "fixture.sqlite3", True)
            initialize_database(target)
            with closing(connect_initialized(target)) as connection, connection:
                add_task(
                    connection, project, database_target=target, title="Procedure fixture",
                    verification=VERIFICATION, contract_scope="Run the fixture", contract_acceptance="Fixture passes",
                    verification_procedure={"kind": "inline", "draft": DRAFT},
                )
                add_task(connection, project, database_target=target, title="Separate fixture", verification=VERIFICATION)
                validate_storage(connection, recovery=True)
                connection.execute("UPDATE tasks SET verification=? WHERE title=?", ("x" * 1001, "Separate fixture"))
                with self.assertRaises(StoredTaskVerificationError):
                    validate_storage(connection, recovery=True)
                connection.execute("UPDATE task_verification_procedures SET draft_digest=?", ("sha256:" + "0" * 64,))
                with self.assertRaises(StorageError) as rejected:
                    validate_storage(connection, recovery=True)
                self.assertNotIsInstance(rejected.exception, StoredTaskVerificationError)
                self.assertEqual(rejected.exception.code, "state_unreadable")

    def test_cli_input_rejects_duplicate_fields(self):
        with self.assertRaises(TaskValidationError):
            decode_verification_procedure_input(b'{"kind":"inline","kind":"shared"}')

    def test_shared_reads_only_pinned_committed_document_with_exact_criterion(self):
        with tempfile.TemporaryDirectory() as temporary:
            repo = Path(temporary)
            path = "docs/検証.json"
            blob = json.dumps({
                "version": 1,
                "criteria": [contract_criterion_digest("verification", VERIFICATION)],
                "draft": DRAFT,
            }).encode()
            document = repo / path
            document.parent.mkdir()
            document.write_bytes(blob)
            for command in (
                ["init", "-q"], ["add", "--", path],
                ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "Register fixture verification"],
            ):
                subprocess.run(["git", *command], cwd=repo, check=True, capture_output=True)
            document.write_text("not committed", encoding="utf-8")
            reference = {"kind": "shared", "path": path, "digest": "sha256:" + sha256(blob).hexdigest()}
            exact = approve_verification_procedure(reference, repo=repo, verification=VERIFICATION)
            self.assertEqual(exact.shared_path, path)
            self.assertEqual(exact.shared_digest, reference["digest"])
            self.assertEqual(json.loads(exact.draft_bytes()), DRAFT)
            for value, criterion, code in (
                (reference, "A different check", "verification_procedure_scope_mismatch"),
                ({**reference, "digest": "sha256:" + "0" * 64}, VERIFICATION, "verification_procedure_changed"),
                ({**reference, "path": "../outside.json"}, VERIFICATION, "invalid_argument"),
            ):
                with self.subTest(code=code), self.assertRaises(TaskValidationError) as raised:
                    approve_verification_procedure(value, repo=repo, verification=criterion)
                self.assertEqual(raised.exception.code, code)
