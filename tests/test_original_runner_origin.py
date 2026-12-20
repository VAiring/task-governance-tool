"""Runner-origin facts from public manual captures, independent of completion."""

from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest import mock

from tests import test_delegated_verification_integration as installed
from tests.test_m242_runner_service import git, row_counts
from tests.test_review_continuation import A, B
from tests.test_review_results import receipt
from task_governance_tool import delegated_runner_history as history
from task_governance_tool.completion_history_repository import read_completion_cycle_for_target
from task_governance_tool.delegated_verification_repository import DelegationRepository
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.state_resolver import resolve_project_state
from task_governance_tool.storage import StorageError, connect_initialized_readonly
from task_governance_tool.verification_runner_repository import read_generation_manifest


class OriginalRunnerOriginTests(unittest.TestCase):
    prepared_case = installed.InstalledDelegatedVerificationTests.prepared_case

    def erase_runner(self, connection, key, tables):
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
        connection.execute("DELETE FROM criterion_evidence_links WHERE evidence_reference_id IN ("
            "SELECT evidence_reference_id FROM evidence_references WHERE project_id=? AND task_id=? "
            "AND target_generation=? AND source_kind='runner_observation')", key)
        connection.execute("DELETE FROM evidence_references WHERE project_id=? AND task_id=? "
            "AND target_generation=? AND source_kind='runner_observation'", key)
        for table in reversed(tuple(tables)):
            connection.execute(f"DELETE FROM {table} WHERE project_id=? AND task_id=? AND target_generation=?", key)
        self.assertEqual(connection.execute("PRAGMA foreign_key_check").fetchall(), [])

    def register_manual_originals(self, repo, execute, helper, handoff):
        paths = [row["result_path"] for row in handoff["review_requests"]]
        for actor, name, output in zip((A, B), ("origin-a", "origin-b"), paths, strict=True):
            document = json.loads((repo / handoff["packet_path"]).read_bytes())["result_template"]
            document["receipts"] = [receipt(name)]
            saved = execute(helper, "--records-only", "save", "--repo", str(repo), "--packet", handoff["packet_path"],
                "--output", output, data=document, env={**os.environ, "CODEX_THREAD_ID": actor})
            self.assertEqual(saved["status"], "saved")
        registered = execute(helper, "--records-only", "submit", "--repo", str(repo),
                             "--packet", handoff["packet_path"], "--", *paths)["data"]
        self.assertTrue(registered["review_gate"]["satisfied"])

    def observe(self, connection, key, *, preparation=None, packet=None, progress=None):
        completed = read_completion_cycle_for_target(connection, project_id=key[0], task_id=key[1], target_generation=key[2])
        if completed is not None:
            cycle, execution, _ = completed
            manifest = read_generation_manifest(connection, *key)
            self.assertEqual((cycle.contract_revision, cycle.review_target_kind, cycle.review_target_value,
                cycle.review_target_base_revision), (manifest.contract_revision, manifest.row["target_kind"],
                manifest.row["target_value"], manifest.row["target_base_revision"]))
            if preparation is not None:
                self.assertEqual(execution, preparation.basis["execution_id"])
        changes = connection.total_changes
        with mock.patch.object(history, "read_bound_verification_packet", side_effect=AssertionError("cached native recheck read a file")):
            result = history.observe_original_runner(connection, *key, preparation=preparation,
                progress=progress, read_packet=lambda _: packet, completed_manual_capture=completed is not None)
        self.assertEqual(connection.total_changes, changes)
        return result

    def manual_case(self, *, fallback=False):
        verification = (lambda _: {"windows_limits": None}) if fallback else None
        return self.prepared_case(0, standard=True, prepare_offer=False, verification=verification)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_manual_completion_never_proves_missing_prelaunch_runner_origin(self):
        with self.manual_case(fallback=True) as (repo, scripts, cli, execute, task):
            cli("setup", "--review-answer-collection", "off")
            helper = scripts / "review_handoff.py"
            args = ("prepare", "--repo", str(repo), "--directory", "reviews/manual-origin")
            target = execute(helper, *args, "target", task, "--kind", "git_snapshot")
            self.assertEqual(target["source"]["verification_route"], "receipt_required")
            generation = target["source"]["review_target"]["generation"]
            prepared = execute(helper, *args, "receipt", task, "--result=pass", "--duration-ms=1",
                "--scope-coverage=full", f"--expected-target-generation={generation}")["handoff"]
            self.assertEqual(prepared["preparation"]["route"], "manual")
            self.register_manual_originals(repo, execute, helper, prepared)
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            root = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current()
            self.assertIsNone(root.finalization_store)
            packet_raw = (repo / root.packet_path).read_bytes()
            packet = json.loads(packet_raw)
            self.assertEqual(packet["verification_evidence"]["source_kind"], "caller_attestation")

            def compare(*, historical=False):
                counts, refs = row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout
                with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                    original = self.observe(reader, key, preparation=root, packet=packet)
                    self.assertEqual((original.state, original.reason, original.outcome), ("settled", "terminal", "blocked_prelaunch"))
                    self.assertIsNotNone(original.attempt_id)
                    # One malformed historical binding cannot borrow the valid
                    # Packet or completion from this original preparation.
                    bad = replace(root, basis={**root.basis, "parent_session_id": A})
                    self.assertEqual(self.observe(reader, key, preparation=bad, packet=packet).reason, "preparation_mismatch")
                    with closing(sqlite3.connect(":memory:")) as restored:
                        reader.backup(restored)
                        restored.row_factory = sqlite3.Row
                        self.erase_runner(restored, key, counts)
                        if historical:
                            missing = self.observe(restored, key, preparation=root, packet=packet)
                            self.assertEqual((missing.state, missing.reason, missing.attempt_id, missing.outcome),
                                ("unresolved", "historical_runner_record_missing", None, None))
                        else:
                            # The current marker-two target requires its graph.
                            # Keep the native integrity refusal rather than
                            # treating an inconsistent current state as history.
                            changes = restored.total_changes
                            with self.assertRaises(StorageError):
                                self.observe(restored, key, preparation=root, packet=packet)
                            self.assertEqual(restored.total_changes, changes)
                self.assertEqual((row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout), (counts, refs))
                self.assertEqual((repo / root.packet_path).read_bytes(), packet_raw)

            compare()  # No completion Cycle.
            git(repo, "commit", "--quiet", "-m", "Publish manual origin fixture")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            done = cli("task", "complete", task, "--verification-complete", "--review-complete",
                       "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
            self.assertEqual(done["task"]["status"], "done")
            compare()  # Same-target Cycle is not Runner-origin or cleanup proof.
            cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Inspect original Runner independently")
            compare(historical=True)  # The current marker cannot describe this history.

    def test_explicit_manual_waiver_is_positive_origin_evidence_without_a_graph(self):
        with self.manual_case() as (repo, scripts, cli, execute, task):
            cli("task", "edit", task, "--runner-plan-action", "detach")
            cli("task", "edit", task, "--verification-not-required", "No executable verification for this fixture")
            helper = scripts / "review_handoff.py"
            prepared = execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/manual-waiver",
                               "target", task, "--kind", "git_snapshot")
            self.assertEqual(prepared["source"]["verification_route"], "not_required")
            generation = prepared["source"]["review_target"]["generation"]
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            root = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current()
            packet = json.loads((repo / root.packet_path).read_bytes())
            key = scope.target.project.project_id, task, generation
            self.assertEqual(packet["verification_evidence"]["source_kind"], "not_required")
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                observed = self.observe(reader, key, preparation=root, packet=packet)
                self.assertEqual((observed.state, observed.reason, observed.origin_evidence),
                                 ("manual_capture", "matched_preparation", "ordinary_capture"))
            self.assertEqual(row_counts(scope.paths.database)["verification_runner_attempts"], 0)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_later_manual_preparation_cannot_borrow_original_subject_binding(self):
        self.check_transferred_capture(previously_prepared=False)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_original_manual_preparation_remains_valid_after_owner_transfer(self):
        self.check_transferred_capture(previously_prepared=True)

    def check_transferred_capture(self, *, previously_prepared):
        with self.manual_case(fallback=True) as (repo, scripts, cli, execute, task):
            helper = scripts / "review_handoff.py"
            captured = execute(helper, "prepare-finalization", "--repo", str(repo),
                "--directory", "reviews/original-subject", "--commit-message", "Keep the original capture owner",
                "target", task, "--kind", "git_snapshot", emulate_legacy=True)
            self.assertEqual(captured["source"]["verification_route"], "receipt_required")
            generation = captured["source"]["review_target"]["generation"]

            def prepare(parent, directory, *, receipt_id=None):
                action = ("receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
                          f"--expected-target-generation={generation}") if receipt_id is None else (
                          "recover", task, "--verification-receipt-id", receipt_id)
                result = execute(helper, "prepare", "--repo", str(repo), "--directory", directory,
                    *action, env={**os.environ, "CODEX_THREAD_ID": parent})
                self.assertEqual(result["handoff"]["preparation"]["route"], "manual")
                scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
                prep = PreparationRepository(scope.paths.review_preparation_store(parent, task, generation)).read_current()
                return scope, prep, (repo / prep.packet_path).read_bytes(), result["source"].get("verification_receipt_id", receipt_id)

            original, original_raw, receipt_id = None, None, None
            if previously_prepared:
                scope, original, original_raw, receipt_id = prepare(installed.PARENT, "reviews/original-manual")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                manifest = read_generation_manifest(reader, *key)
                self.assertNotIn(manifest.row["integrated_subject_reference"], (None, "migrated_schema_37"))
                if original is not None:
                    settled = self.observe(reader, key, preparation=original, packet=json.loads(original_raw))
                    self.assertEqual((settled.state, settled.outcome, settled.origin_evidence),
                                     ("settled", "blocked_prelaunch", "bound_preparation"))
                else:
                    self.assertEqual(self.observe(reader, key).reason, "original_attempt_unproven")
            cli("task", "edit", task, "--status", "paused", "--pause-reason", "Transfer the fixture owner")
            moved_env = {**os.environ, "CODEX_THREAD_ID": A}
            execute(scripts / "taskgov.py", "task", "edit", task, "--status", "in_progress", "--json", env=moved_env)
            resumed = execute(scripts / "taskgov.py", "task", "show", task, "--read-only", "--json",
                env=moved_env)["data"]["task"]
            self.assertEqual(resumed["review_target_generation"], generation)
            self.assertEqual(resumed["ownership"]["generation"], 3)
            scope, later, later_raw, _ = prepare(A, "reviews/later-manual", receipt_id=receipt_id)
            if original is not None:
                self.assertEqual(later.basis["execution_id"], original.basis["execution_id"])
                self.assertNotEqual(later.basis["ownership_generation"], original.basis["ownership_generation"])
            counts = row_counts(scope.paths.database)
            self.assertEqual(counts["verification_runner_attempts"], 1)
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                unknown = self.observe(reader, key, preparation=later, packet=json.loads(later_raw))
                self.assertEqual((unknown.state, unknown.reason, unknown.origin_evidence),
                                 ("unresolved", "original_attempt_unproven", None))
                self.assertEqual(self.observe(reader, key).reason, "original_attempt_unproven")
                if original is not None:
                    old = self.observe(reader, key, preparation=original, packet=json.loads(original_raw))
                    self.assertEqual((old.state, old.outcome, old.origin_evidence),
                                     ("settled", "blocked_prelaunch", "bound_preparation"))
            self.assertEqual(row_counts(scope.paths.database), counts)
            if original is not None:
                self.assertEqual((repo / original.packet_path).read_bytes(), original_raw)
            self.assertEqual((repo / later.packet_path).read_bytes(), later_raw)

    def test_direct_required_capture_retains_native_manual_origin_without_completion(self):
        self.check_direct_capture()

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_original_offer_keeps_runner_facts_with_a_later_manual_preparation(self):
        with self.prepared_case(0, verification=lambda _: {"windows_limits": None}) as (
                repo, scripts, cli, execute, helper, _offer_args, offer, worker_env):
            task, generation = offer["task_id"], offer["target_generation"]
            observed = execute(Path(installed.__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": False}, env=worker_env)
            self.assertEqual(observed["phase"], "received")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            journal = scope.paths.delegated_verification_store(installed.PARENT, task, generation)
            progress = DelegationRepository(journal).read()
            self.assertEqual((progress.phase, progress.reason, progress.receipt),
                             ("received", "process_setup_failed", installed.RECEIPT))
            original_journal = journal.read_bytes()
            key = scope.target.project.project_id, task, generation
            expected = ("settled", "terminal", offer["attempt_id"], "blocked_prelaunch", "delegated_offer")
            facts = lambda value: (value.state, value.reason, value.attempt_id, value.outcome, value.origin_evidence)
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                self.assertEqual(facts(self.observe(reader, key, progress=progress)), expected)
            cli("task", "edit", task, "--status", "paused", "--pause-reason", "Transfer after the old Runner settled")
            environment = {**os.environ, "CODEX_THREAD_ID": A}
            execute(scripts / "taskgov.py", "task", "edit", task, "--status", "in_progress", "--json", env=environment)
            result = execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/later-offer-manual",
                "receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
                f"--expected-target-generation={generation}", env=environment)
            self.assertEqual(result["handoff"]["preparation"]["route"], "manual")
            preparation = PreparationRepository(scope.paths.review_preparation_store(A, task, generation)).read_current()
            raw = (repo / preparation.packet_path).read_bytes()
            packet = json.loads(raw)
            counts, refs = row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout
            self.assertEqual(counts["verification_runner_attempts"], 1)
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                self.assertEqual(facts(self.observe(reader, key, progress=progress)), expected)
                self.assertEqual(facts(self.observe(reader, key, progress=progress, preparation=preparation, packet=packet)), expected)
                physical = history.observe_original_runner(reader, *key, progress=progress, preparation=preparation, repo=repo)
                self.assertEqual(facts(physical), expected)
                missing = self.observe(reader, key, preparation=preparation, packet=packet)
                self.assertEqual((missing.state, missing.reason, missing.attempt_id, missing.outcome),
                                 ("unresolved", "original_attempt_unproven", None, None))
                bad_offer = replace(progress, offer=replace(progress.offer, project_path_hash="0" * 64))
                self.assertEqual(self.observe(reader, key, progress=bad_offer, preparation=preparation, packet=packet).reason,
                                 "offer_binding_mismatch")
            self.assertEqual((row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout), (counts, refs))
            self.assertEqual(journal.read_bytes(), original_journal)
            self.assertEqual((repo / preparation.packet_path).read_bytes(), raw)

    def test_required_manual_commit_without_origin_stays_unresolved(self):
        self.check_commit_capture(fallback=False)

    def test_commit_waiver_is_independent_no_runner_evidence(self):
        self.check_commit_capture(fallback=False, waiver=True)

    def test_runner_backed_commit_packet_never_proves_a_missing_graph_settled(self):
        with self.manual_case() as (repo, scripts, cli, execute, task):
            git(repo, "commit", "--quiet", "-m", "Publish a Runner-backed commit")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            captured = execute(scripts / "review_handoff.py", "prepare", "--repo", str(repo),
                "--directory", "reviews/runner-backed-commit", "target", task, "--kind", "git_commit", "--revision", revision)
            self.assertEqual(captured["source"]["verification_route"], "runner_pass")
            generation = captured["source"]["review_target"]["generation"]
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            preparation = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current()
            raw = (repo / preparation.packet_path).read_bytes()
            packet = json.loads(raw)
            self.assertEqual(packet["verification_evidence"]["source_kind"], "runner_observation")
            cli("task", "edit", task, "--runner-plan-action", "detach")
            later = cli("review", "target", "set", task, "--kind", "external_revision", "--revision", "later-origin-target")
            self.assertGreater(later["task"]["review_target_generation"], generation)
            counts, refs = row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                full = self.observe(reader, key, preparation=preparation, packet=packet)
                self.assertEqual((full.state, full.reason, full.outcome), ("settled", "terminal", "pass"))
                with closing(sqlite3.connect(":memory:")) as restored:
                    reader.backup(restored)
                    restored.row_factory = sqlite3.Row
                    self.erase_runner(restored, key, counts)
                    missing = self.observe(restored, key, preparation=preparation, packet=packet)
                    self.assertEqual((missing.state, missing.reason, missing.attempt_id, missing.outcome),
                                     ("unresolved", "historical_runner_record_missing", None, None))
                    physical = history.observe_original_runner(restored, *key, preparation=preparation, repo=repo)
                    self.assertEqual(physical, missing)
            self.assertEqual((row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout), (counts, refs))
            self.assertEqual((repo / preparation.packet_path).read_bytes(), raw)

    def test_opaque_capture_with_unused_offer_is_independent_of_completion(self):
        with self.prepared_case(0, standard=True) as (
                repo, scripts, cli, _execute, _helper, _args, offer, _worker_env):
            task, generation = offer["task_id"], offer["target_generation"]
            captured = cli("review", "target", "set", task, "--kind", "external_revision", "--revision", "approved-origin-target")
            self.assertEqual(captured["task"]["review_target_generation"], generation)
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(generation))
            for reviewer in ("opaque-origin-a", "opaque-origin-b"):
                cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent",
                    "--verdict", "pass", "--summary", "Controlled opaque target review fixture", "--reviewer-class", "human",
                    "--model-state", "not_applicable", "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness", "--review-method", "review_packet_inspection")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            journal = scope.paths.delegated_verification_store(installed.PARENT, task, generation)
            progress = DelegationRepository(journal).read()
            self.assertEqual(progress.phase, "offered")
            original_journal = journal.read_bytes()
            claimed = progress.advance("claim", installed.DISPATCH)

            def compare():
                counts = row_counts(scope.paths.database)
                self.assertEqual(counts["verification_runner_attempts"], 0)
                with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                    for state in (None, progress):
                        result = self.observe(reader, key, progress=state)
                        self.assertEqual((result.state, result.reason, result.origin_evidence),
                                         ("manual_capture", "non_runner_target", "ordinary_capture"))
                    result = self.observe(reader, key, progress=claimed)
                    self.assertEqual((result.state, result.reason), ("unresolved", "target_kind_mismatch"))
                self.assertEqual(row_counts(scope.paths.database), counts)
                self.assertEqual(journal.read_bytes(), original_journal)

            compare()
            cli("task", "complete", task, "--verification-complete", "--review-complete",
                "--completion-evidence-kind", "external_revision", "--completion-revision", "approved-origin-target",
                "--completion-evidence-reason", "Explicit approved opaque fixture revision", "--external-revision-approved")
            compare()

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_manual_preparation_preserves_ordinary_commit_runner_facts(self):
        self.check_commit_capture(fallback=True)

    def check_commit_capture(self, *, fallback, waiver=False):
        with self.manual_case(fallback=fallback) as (repo, scripts, cli, execute, task):
            if not fallback:
                cli("task", "edit", task, "--runner-plan-action", "detach")
            if waiver:
                cli("task", "edit", task, "--verification-not-required", "No executable verification for this commit fixture")
            git(repo, "commit", "--quiet", "-m", "Publish the ordinary commit target")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            helper = scripts / "review_handoff.py"
            captured = execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/ordinary-commit-target",
                "target", task, "--kind", "git_commit", "--revision", revision)
            self.assertEqual(captured["source"]["verification_route"], "not_required" if waiver else "receipt_required")
            generation = captured["source"]["review_target"]["generation"]
            prepared = captured["handoff"] if waiver else execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/ordinary-commit-receipt",
                "receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
                f"--expected-target-generation={generation}")["handoff"]
            self.assertEqual(prepared["preparation"]["route"], "manual")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            preparation = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current()
            raw = (repo / preparation.packet_path).read_bytes()
            packet = json.loads(raw)
            counts = row_counts(scope.paths.database)
            refs = git(repo, "show-ref", "--head").stdout
            self.assertEqual(counts["verification_runner_attempts"], int(fallback))
            expected = (("settled", "terminal", "blocked_prelaunch", "ordinary_capture") if fallback else
                        ("unresolved", "historical_runner_record_missing", None, None))
            with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                manifest = read_generation_manifest(reader, *key)
                self.assertIsNone(manifest.row["integrated_subject_reference"])
                for has_preparation, observed in enumerate((self.observe(reader, key), self.observe(reader, key, preparation=preparation, packet=packet))):
                    wanted = ("manual_capture", "matched_preparation" if has_preparation else "direct_verification_not_required",
                              None, "ordinary_capture") if waiver else expected
                    self.assertEqual((observed.state, observed.reason, observed.outcome, observed.origin_evidence), wanted)
            self.assertEqual(row_counts(scope.paths.database), counts)
            self.assertEqual(git(repo, "show-ref", "--head").stdout, refs)
            self.assertEqual((repo / preparation.packet_path).read_bytes(), raw)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_direct_prelaunch_fallback_without_preparation_stays_unresolved_after_graph_loss(self):
        self.check_direct_capture(fallback=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_commit_fallback_manual_completion_never_proves_missing_runner_origin(self):
        with self.manual_case(fallback=True) as (repo, scripts, cli, execute, task):
            cli("setup", "--review-answer-collection", "off")
            git(repo, "commit", "--quiet", "-m", "Publish the fallback commit fixture")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            helper = scripts / "review_handoff.py"
            captured = execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/fallback-commit-target",
                "target", task, "--kind", "git_commit", "--revision", revision)
            self.assertEqual(captured["source"]["verification_route"], "receipt_required")
            generation = captured["source"]["review_target"]["generation"]
            prepared = execute(helper, "prepare", "--repo", str(repo), "--directory", "reviews/fallback-commit-receipt",
                "receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
                f"--expected-target-generation={generation}")["handoff"]
            self.register_manual_originals(repo, execute, helper, prepared)
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            preparation = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current()
            raw = (repo / preparation.packet_path).read_bytes()
            packet = json.loads(raw)
            self.assertEqual(packet["verification_evidence"]["source_kind"], "caller_attestation")

            def compare(*, historical=False):
                counts, refs = row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout
                with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                    present = self.observe(reader, key, preparation=preparation, packet=packet)
                    self.assertEqual((present.state, present.reason, present.outcome), ("settled", "terminal", "blocked_prelaunch"))
                    if historical:
                        with closing(sqlite3.connect(":memory:")) as restored:
                            reader.backup(restored)
                            restored.row_factory = sqlite3.Row
                            self.erase_runner(restored, key, counts)
                            missing = self.observe(restored, key, preparation=preparation, packet=packet)
                            self.assertEqual((missing.state, missing.reason, missing.attempt_id, missing.outcome),
                                             ("unresolved", "historical_runner_record_missing", None, None))
                            self.assertEqual(history.observe_original_runner(restored, *key, preparation=preparation, repo=repo), missing)
                            self.assertEqual(self.observe(restored, key).state, "unresolved")
                self.assertEqual((row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout), (counts, refs))
                self.assertEqual((repo / preparation.packet_path).read_bytes(), raw)

            compare()
            done = cli("task", "complete", task, "--verification-complete", "--review-complete",
                "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
            self.assertEqual(done["task"]["status"], "done")
            compare()
            cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Inspect the original commit Runner")
            compare(historical=True)

    def test_direct_native_waiver_is_independent_of_completion(self):
        self.check_direct_capture(waiver=True)

    def check_direct_capture(self, *, fallback=False, waiver=False):
        with self.manual_case(fallback=fallback) as (repo, scripts, cli, execute, task):
            if not fallback:
                cli("task", "edit", task, "--runner-plan-action", "detach")
            if waiver:
                cli("task", "edit", task, "--verification-not-required", "No executable verification for direct capture")
            captured = cli("review", "target", "set", task, "--kind", "git_snapshot")
            generation = captured["task"]["review_target_generation"]
            if not waiver:
                cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                    "--scope-coverage", "full", "--expected-target-generation", str(generation))
            for reviewer in ("direct-origin-a", "direct-origin-b"):
                cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent",
                    "--verdict", "pass", "--summary", "Controlled direct manual review fixture", "--reviewer-class", "human",
                    "--model-state", "not_applicable", "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness", "--review-method", "review_packet_inspection")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            self.assertFalse(scope.paths.review_preparation_store(installed.PARENT, task, generation).exists())
            self.assertFalse(scope.paths.review_finalization_store(installed.PARENT, task, generation).exists())
            expected = (("manual_capture", "direct_verification_not_required", "ordinary_capture") if waiver else
                        ("unresolved", "historical_runner_record_missing", None) if fallback else
                        ("manual_capture", "native_unstarted_capture", "ordinary_capture"))

            def compare(*, historical=False):
                counts = row_counts(scope.paths.database)
                with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=task)) as reader:
                    observed = self.observe(reader, key)
                    if fallback:
                        self.assertEqual((observed.state, observed.reason, observed.outcome), ("settled", "terminal", "blocked_prelaunch"))
                        self.assertEqual(counts["verification_runner_attempts"], 1)
                        if historical:
                            with closing(sqlite3.connect(":memory:")) as restored:
                                reader.backup(restored)
                                restored.row_factory = sqlite3.Row
                                self.erase_runner(restored, key, counts)
                                missing = self.observe(restored, key)
                                self.assertEqual((missing.state, missing.reason, missing.origin_evidence), expected)
                    else:
                        self.assertEqual((observed.state, observed.reason, observed.origin_evidence), expected)
                        self.assertEqual(counts["verification_runner_attempts"], 0)
                self.assertEqual(row_counts(scope.paths.database), counts)

            compare()
            git(repo, "commit", "--quiet", "-m", "Publish direct manual origin fixture")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            cli("task", "complete", task, "--verification-complete", "--review-complete",
                "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
            for reopen in (False, True):
                if reopen:
                    cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Retain verified direct capture")
                compare(historical=reopen)


if __name__ == "__main__":
    unittest.main()
