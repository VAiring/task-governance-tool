"""Existing finalizer consumes the same exact inventory as manual continuation.

All native records, originals and Git objects belong to isolated fixtures.
"""

from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
import subprocess
from types import SimpleNamespace
import unittest
from unittest import mock

from tests import test_review_handoff_continuation as fixtures
from tests.review_answer_fixture_support import review_fixture
from tests.test_review_continuation import A, B
from tests.test_review_session_migration import candidate_runtime
from tests.verification_receipt_test_support import run_taskgov
from task_governance_tool import storage, review_finalization as finalization
from task_governance_tool import schema_integrated_subject
from task_governance_tool.review_wait_basis_repository import read_preparation_basis, read_wait_basis
from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.review_results import review_result_template


class FinalizationContinuationTests(unittest.TestCase):
    def setUp(self):
        fixture = self.enterContext(review_fixture(schema_version=37, contract=None))
        self.repo, self.db, self.task_id = fixture.repo, fixture.db, fixture.task_id
        self.target, self.basis = fixture.target, fixture.basis
        self.caller, self.packet = fixture.caller, fixture.packet

    physical = fixtures.HandoffContinuationTests.physical
    publish = fixtures.HandoffContinuationTests.publish
    call = fixtures.HandoffContinuationTests.call

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, check=True)
        return result.stdout

    def save_actor(self, actor, packet_path, output, *, reviewer=None, kind="independent", verdict="pass", findings=(), approvals=()):
        from tests.test_review_results import receipt, encode
        from task_governance_tool import review_handoff as files
        from task_governance_tool.session_identity import CallerIdentity
        payload = json.loads((self.repo / packet_path).read_bytes())["result_template"]
        if reviewer is None:
            reviewer = "a" if actor == A else "b"
        payload["receipts"] = [receipt(reviewer, kind=kind, verdict=verdict, findings=findings)]
        raw = encode(payload)
        with mock.patch("task_governance_tool.session_identity.capture_caller_identity", return_value=CallerIdentity(actor)), \
             mock.patch("task_governance_tool.usage_lifecycle.register_reviewer"):
            self.assertEqual(files.save(self.repo, packet_path, output, raw, approvals=approvals)["status"], "saved")
        return raw

    def ready(self, *, initial_results=("reviews/a.json", "reviews/b.json")):
        from task_governance_tool.review_preparation import publish_ready

        self.physical()
        self.git("config", "user.name", "Isolated fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "source.py").write_text("value = 1\n", encoding="utf-8")
        self.git("add", ".gitignore", "source.py")
        self.git("commit", "--quiet", "-m", "Fixture base")
        (self.repo / "source.py").write_text("value = 2\n", encoding="utf-8")
        self.git("add", "source.py")
        # Model the schema-37 capture that predates integrated_subject_reference.
        # Keep the real Git, manifest writer and subsequent migration.
        with mock.patch("task_governance_tool.review_capture_origin.manual_capture_reference", return_value=None):
            outcome = run_taskgov("review", "target", "set", "--repo", str(self.repo), "--db", str(self.db),
                self.task_id, "--kind", "git_snapshot", "--json")
        self.assertEqual(outcome.returncode, 0, outcome.stdout or outcome.stderr)
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            self.basis = read_preparation_basis(connection, project_id=self.target.project.project_id,
                task_id=self.task_id, caller=self.caller)
            wait = read_wait_basis(connection, project_id=self.target.project.project_id, task_id=self.task_id)
        self.packet["review_target"] = {key: self.basis["target_" + key] for key in ("kind", "value", "base_revision", "generation")}
        self.packet["result_template"] = review_result_template(self.task_id, self.basis["contract_revision"], self.packet["review_target"])
        self.path.write_text(json.dumps(self.packet), encoding="utf-8")
        intent = FinalizationRecord(wait, "reviews/packet.json", sha256(self.path.read_bytes()).hexdigest(),
            initial_results, self.git("symbolic-ref", "HEAD").decode().strip())
        identity = sha256((self.caller.require() + ":" + self.task_id).encode("ascii")).hexdigest()
        journal_path = self.root / f"finalize-{identity}-{self.basis['target_generation']}.sqlite"
        self.resolution.paths.review_finalization_store = lambda *_: journal_path
        self.resolution.paths.review_finalization_driver_lock = lambda *_: journal_path.with_suffix(".driver.lock")
        self.journal = FinalizationRepository(journal_path)
        with self.journal.serial(initial=intent):
            pass
        publish_ready(self.repo, "reviews/packet.json", list(initial_results), self.caller, route="integrated")
        # Migrate the already-captured target and keep its original subjectless intent.
        self.enterContext(candidate_runtime(schema_integrated_subject.VERSION))
        with closing(storage.connect(self.db)) as connection:
            self.assertTrue(schema_integrated_subject.migrate(connection))
        paths = self.resolution.paths
        paths.review_commit_subject = lambda digest: self.root / ("subject-" + digest + ".json")
        paths.review_wait_request_store = lambda *_: self.root / "request.sqlite"
        paths.review_wait_dispatch_store = lambda *_: self.root / "dispatch.sqlite"
        paths.review_continuation_store = lambda *_: self.root / "transition.sqlite"
        self.enterContext(mock.patch.object(fixtures.continuation, "resolve", return_value=self.resolution))
        self.enterContext(mock.patch.object(finalization, "resolve", return_value=self.resolution))
        # Initial-round submission discovers the saved protocol independently.
        # Give that boundary the same real internal-path DB; keep locate and
        # its schema/preparation checks intact.
        from task_governance_tool import review_answer_preparation
        self.enterContext(mock.patch.object(review_answer_preparation, "resolve", return_value=self.resolution))
        self.resolution.stored_project = SimpleNamespace(canonical_path_hash=self.basis["project_path_hash"],
            binding_generation=self.basis["project_binding_generation"])
        # Internal-path fixture: the subprocess provider has no public alternate
        # DB. Read the same genuine query-only native basis at each boundary.
        def current_basis(*_, **__):
            with closing(storage.connect_initialized_readonly(self.target)) as connection:
                return {"ok": True, "status": "review_wait_basis", "basis": read_wait_basis(connection,
                    project_id=self.target.project.project_id, task_id=self.task_id)}
        self.enterContext(mock.patch.object(finalization, "wait_basis", side_effect=current_basis))
        self.args = SimpleNamespace(task_id=self.task_id, target_generation=self.basis["target_generation"],
            directory="reviews/continue-1", records_only=False)
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="supplement",
            prior_receipt_id=None, reason="Continue the missing original")])).encode()

    def test_missing_sibling_keeps_current_unregistered_change_request_in_both_notices(self):
        from tests.test_delegated_verification_host import make_host, open_parent
        from tests.test_review_wait_managed import ManagedHostTests, OTHER, REPAIR_GUIDANCE

        self.ready()
        raw = self.save_actor(A, "reviews/packet.json", "reviews/a.json", reviewer="　a\t",
                              kind=" independent\t", verdict="　changes_requested ",
                              findings=[dict(severity="medium", summary="Correct the result handling")])
        original = json.loads(raw)["receipts"][0]
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
                                        generation=self.basis["target_generation"])
        partial = service.execute()
        self.assertEqual(partial["blocking_code"], "finalization_originals_unavailable", partial)
        self.assertEqual(partial["stages"]["registration"], "not_started")
        self.assertEqual([row["status"] for row in partial["originals"]], ["available", "unavailable"])
        self.assertEqual(partial["reviews"]["counts"]["changes_requested_current_generation"], 0)

        self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        registered = service.execute()
        self.assertEqual(registered["stages"]["registration"], "succeeded", registered)
        self.assertEqual(registered["reviews"]["counts"]["changes_requested_current_generation"], 1)
        judgment = next(row for row in registered["reviews"]["current_receipts"] if row["reviewer_key"] == "a")
        self.assertEqual((judgment["receipt_kind"], judgment["verdict"]), ("independent", "changes_requested"))
        self.assertEqual((self.repo / "reviews/a.json").read_bytes(), raw)

        (self.repo / "source.py").write_text("value = 3\n", encoding="utf-8")
        self.git("add", "source.py")
        changed = run_taskgov("review", "target", "set", "--repo", str(self.repo), "--db", str(self.db),
                              self.task_id, "--kind", "git_snapshot", "--json")
        self.assertEqual(changed.returncode, 0, changed.stdout or changed.stderr)
        stale = service.execute(check=True)
        self.assertIsNone(stale["reviews"], stale)

        managed = ManagedHostTests().host()
        managed.task_id = self.task_id
        delegated = make_host()
        open_parent(delegated)
        offer = SimpleNamespace(basis=SimpleNamespace(task_id=self.task_id, **partial["target"]),
                                parent_id=delegated.parent_thread_id, auto_finalize=True, notification_id=OTHER,
                                reviewers=len(self.journal.read_rounds()[0].result_paths))
        for report, expected in ((partial, 1), (registered, 1), (stale, 0)):
            self.assertEqual(report["originals"][0]["review"], original)
            managed.set_finalization_result(OTHER, report)
            delegated.prepare_finalization(offer, report, issued_reviewers=("a",))
            for host in (managed, delegated):
                with self.subTest(report=report["blocking_code"], host=type(host).__name__):
                    prompt = host._direct_prompt(OTHER)
                    self.assertEqual(prompt.count(REPAIR_GUIDANCE), expected)
                    body = json.loads(prompt.splitlines()[2])
                    self.assertEqual({key: body[key] for key in report}, report)

    def prepared_sources(self, *, failed_actor=None, incidental_actor=None, unknown_actor=None,
                         conflicting_actor=None):
        self.ready()
        if conflicting_actor is not None:
            with self.journal.serial() as lease:
                self.journal.observe_reviewers(lease, ((conflicting_actor, "bound", "completed"),))
                self.journal.observe_reviewers(lease, ((conflicting_actor, "different", "unknown"),))
        if incidental_actor is not None or unknown_actor is not None:
            actor = incidental_actor or unknown_actor
            with self.journal.serial() as lease:
                self.journal.observe_reviewers(lease, ((actor, "completed-review-turn", "completed"),))
                if incidental_actor is not None:
                    self.journal.observe_reviewers(lease, ((actor, "later-incidental-turn", "completed"),))
                else:
                    self.journal.reviewer_unavailable(lease)
        if failed_actor is not None:
            with self.journal.serial() as lease:
                self.journal.observe_reviewers(lease, ((failed_actor, "old-review-turn", "failed"),))
        old = self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        result = self.call()
        self.assertTrue(result["ok"], result)
        self.assertNotIn("submit_command", result["handoff"])
        handoff = result["handoff"]
        self.assertIn("--continuation-id=" + handoff["continuation_id"], handoff["resume_command"])
        self.save_actor(A, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
            generation=self.basis["target_generation"])
        return service, old

    def test_legacy_packet_bytes_are_rechecked_after_manual_publication_is_confirmed(self):
        from tests.verification_receipt_test_support import add_receipt
        from task_governance_tool.review_finalization_basis import FinalizationBasis

        service, _ = self.prepared_sources()
        intent = self.journal.read()
        with self.journal.serial() as lease:
            submission, locations, retained = service._continuation_submission(intent)
            originals = tuple((item.binding.session_id, item.binding.original_result_digest)
                              for item in submission.bindings)
            self.assertEqual(tuple(actor for actor, _ in originals), (B, A))
            self.assertEqual(locations, (("reviews/packet.json", "reviews/b.json"),
                                        (intent.packet_path, intent.result_paths[0])))
            intent = self.journal.advance(lease, registration="dispatching", originals=originals,
                                          original_locations=locations, retained_receipt_ids=retained)
        registered = service.core.register(self.task_id, submission, basis=FinalizationBasis.from_record(intent))
        self.assertEqual(len(registered["receipts"]), 2)
        self.git("commit", "-m", "Publish the reviewed continuation manually")
        head = self.git("rev-parse", "HEAD").decode().strip()
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        resume = dict(resume_registered=True, expected_resume_basis=finalization.resume_basis_digest(intent))
        first = service.execute(**resume)
        self.assertEqual((first["blocking_code"], first["commit_id"], first["stages"]),
            ("verification_receipt_required", head,
             {"registration": "succeeded", "commit": "succeeded", "completion": "not_started"}), first)

        packet = self.repo / intent.packet_path
        issued = packet.read_bytes()
        changed = issued + b"\n"
        self.assertEqual(sha256(issued).hexdigest(), intent.packet_digest)
        self.assertNotEqual(sha256(changed).hexdigest(), intent.packet_digest)
        self.assertEqual(json.loads(changed), json.loads(issued))
        packet.write_bytes(changed)
        receipt = add_receipt(self.db, self.repo, self.task_id, self.basis["target_generation"])
        self.assertEqual(receipt.returncode, 0, receipt.stdout or receipt.stderr)
        before = service.core.read(self.task_id)
        self.assertTrue(before["review_evidence"]["gate"]["satisfied"])
        self.assertTrue(before["verification_evidence"]["gate"]["satisfied"])
        journal = service.path.read_bytes()
        with (mock.patch.object(service.core, "register", wraps=service.core.register) as register,
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete,
              mock.patch.object(finalization.git, "create_candidate", wraps=finalization.git.create_candidate) as candidate,
              mock.patch.object(finalization.git, "publish_candidate", wraps=finalization.git.publish_candidate) as publish):
            for report in (service.execute(check=True), service.execute(**resume)):
                self.assertEqual((report["status"], report["blocking_code"], report["commit_observation"], report["commit_id"]),
                    ("attention_required", "finalization_originals_unavailable", "published", head), report)
                self.assertEqual(report["observed_registered_receipt_ids"], first["registered_receipt_ids"])
                self.assertEqual(report["stages"], first["stages"])
                self.assertEqual([row["status"] for row in report["originals"]], ["available", "unavailable"])
            complete.assert_not_called()
            self.assertEqual(service.path.read_bytes(), journal)
            self.assertEqual(service.core.read(self.task_id), before)
            packet.write_bytes(issued)
            finished = service.execute(**resume)
            register.assert_not_called()
            candidate.assert_not_called()
            publish.assert_not_called()
        self.assertEqual(sum(not call.kwargs.get("check") for call in complete.call_args_list), 1)
        self.assertEqual((finished["status"], finished["commit_id"]), ("completed", head), finished)
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)

    def observe_historical_registration(self, *, rounds=None):
        from task_governance_tool.delegated_registration_history import observe_original_registrations
        from task_governance_tool.review_handoff_originals import observe_continued_originals, observe_legacy_initial_originals
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository

        def snapshot():
            return (self.db.read_bytes(), self.git("rev-parse", "HEAD"),
                    {path: path.read_bytes() for directory in (self.root, self.repo / "reviews")
                     for path in directory.rglob("*") if path.is_file()})

        before = snapshot()
        key = (self.caller.require(), self.task_id, self.basis["target_generation"])
        paths = self.resolution.paths
        preparation = PreparationRepository(paths.review_preparation_store(*key)).read_current(observation=True)
        transition_path = paths.review_continuation_store(*key)
        transitions = TransitionRepository(transition_path).read() if transition_path.exists() else ()
        rounds = self.journal.read_rounds() if rounds is None else rounds
        legacy_initial = observe_legacy_initial_originals(self.repo, preparation)
        continued = {row.continuation_id: observe_continued_originals(self.repo, row, preparation=(self.resolution, preparation))
                     for row in transitions if row.phase in {"prepared", "published"}}
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            observed = observe_original_registrations(connection, self.target.project.project_id, self.task_id,
                key[2], preparation=preparation, finalization_rounds=rounds, request_rounds=transitions,
                legacy_initial=legacy_initial, continued_originals=continued)
        self.assertEqual(snapshot(), before)
        return observed

    def test_manual_legacy_initial_registration_is_visible_with_undispatched_integrated_intent(self):
        from task_governance_tool.review_handoff_transport import HandoffError

        self.ready()
        key = (self.caller.require(), self.task_id, self.basis["target_generation"])
        prepared = PreparationRepository(self.resolution.paths.review_preparation_store(*key)).read_current(observation=True)
        self.assertEqual((prepared.version, prepared.route), (1, "integrated"))
        journal_before, = self.journal.read_rounds()
        self.assertEqual((journal_before.registration, journal_before.originals), ("not_started", ()))
        for actor, path in zip((A, B), prepared.result_paths, strict=True):
            self.save_actor(actor, prepared.packet_path, path)
        self.assertEqual(self.observe_historical_registration().state, "not_started")
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            accepted, unregistered_facts = self._prior_notice_registration(connection, intervening=True)
            self.assertTrue(accepted)
        ids = fixtures.HistoricalManualContinuationTests.register_manual_initial(self, prepared)
        self.assertEqual(len(ids), 2)
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(observed.rounds[0].receipt_ids, ids)
        self.assertEqual(observed.initial_results, tuple((rid, "pass") for rid in ids))
        self.assertEqual(self.journal.read_rounds(), (journal_before,))
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            accepted, registered_facts = self._prior_notice_registration(connection, intervening=True)
            self.assertTrue(accepted)
            self.assertNotEqual(registered_facts, unregistered_facts)
            self.assertTrue(self._prior_notice_registration(connection)[0])

        path = prepared.result_paths[0]
        removed = {}
        for name in (path, path + ".session.json"):
            material = self.repo / name
            removed[material] = material.read_bytes()
            material.unlink()
        missing = self.observe_historical_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(missing.native_receipt_ids), set(ids))
        self.assertFalse(missing.initial_results)
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            for intervening in (False, True):
                with self.subTest(intervening=intervening), self.assertRaises(HandoffError) as raised:
                    self._prior_notice_registration(connection, intervening=intervening)
                self.assertEqual(raised.exception.code, "review_target_mismatch")
            for material, raw in removed.items():
                material.write_bytes(raw)
            self.assertEqual(self._prior_notice_registration(connection, intervening=True), (True, registered_facts))
            self.assertTrue(self._prior_notice_registration(connection)[0])

    def test_prior_notice_does_not_attribute_an_independent_receipt_to_legacy_issuance(self):
        from tests.test_review_evidence import receipt_add

        self.ready()
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            before = self._prior_notice_registration(connection, intervening=True)
        standalone = receipt_add(self.db, self.repo, self.task_id, "unassigned-reviewer")
        self.assertEqual(standalone.returncode, 0, standalone.stdout)
        expected = json.loads(standalone.stdout)["data"]["receipt"]["review_receipt_id"]
        observation = self.observe_historical_registration()
        self.assertEqual(observation.native_receipt_ids, (expected,))
        self.assertEqual((observation.rounds[0].state, observation.rounds[0].receipt_ids), ("not_started", ()))
        with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
            self.assertTrue(before[0])
            self.assertEqual(self._prior_notice_registration(connection, intervening=True), before)

    def test_full_inventory_uses_unchanged_old_original_and_new_selected_original(self):
        service, old = self.prepared_sources()
        record = self.journal.read()
        with self.journal.serial():
            submission, locations, retained = service._continuation_submission(record)
        self.assertEqual(tuple(row.binding.session_id for row in submission.bindings), (B, A))
        self.assertEqual(locations[0], ("reviews/packet.json", "reviews/b.json"))
        self.assertEqual(retained, ())
        self.assertEqual((self.repo / "reviews/b.json").read_bytes(), old)
        from task_governance_tool.review_finalization_basis import FinalizationBasis
        service.core.register(self.task_id, submission, basis=FinalizationBasis.from_record(record))
        with self.journal.serial() as lease:
            record = self.journal.advance(lease, registration="dispatching",
                originals=tuple((row.binding.session_id, row.binding.original_result_digest) for row in submission.bindings),
                original_locations=locations, retained_receipt_ids=retained)
        available = service._originals(record)
        self.assertEqual([row["status"] for row in available], ["available", "available"], available)
        self.assertTrue(service.core.read(self.task_id)["review_evidence"]["gate"]["satisfied"])

    def test_resume_reuses_registered_legacy_continuation_and_retained_original(self):
        from task_governance_tool.review_finalization_basis import FinalizationBasis

        self.ready()
        key = self.caller.require(), self.task_id, self.basis["target_generation"]
        preparation = PreparationRepository(self.resolution.paths.review_preparation_store(*key)).read_current()
        for actor, path in zip((A, B), preparation.result_paths, strict=True):
            self.save_actor(actor, preparation.packet_path, path)
        retained, prior = fixtures.HistoricalManualContinuationTests.register_manual_initial(self, preparation)
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="reassess",
            prior_receipt_id=prior, reason="Reassess the issued legacy judgment")])).encode()
        handoff = self.call()["handoff"]
        request, = handoff["review_requests"]
        self.save_actor(B, handoff["packet_path"], request["result_path"])
        service = finalization.Finalizer(self.repo, self.task_id, self.caller, generation=self.basis["target_generation"])
        intent = self.journal.read()
        with self.journal.serial():
            submission, _locations, retained_ids = service._continuation_submission(intent)
        self.assertEqual(retained_ids, (retained,))
        registered = service.core.register(self.task_id, submission, basis=FinalizationBasis.from_record(intent))
        row, = registered["receipts"]
        successor = row["receipt"]["review_receipt_id"]
        self.assertEqual(self.journal.read(), intent)
        self.git("commit", "-m", "Publish a target with a continued legacy review")
        before = self.db.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        authorize = mock.Mock()
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(service.core, "complete") as complete,
              mock.patch.object(finalization.git, "publish_candidate") as publish):
            report = service.execute(resume_registered=True, authorize_unstarted_registration=authorize,
                                     expected_resume_basis=finalization.resume_basis_digest(intent))
        for writer in (authorize, register, complete, publish):
            writer.assert_not_called()
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="succeeded", completion="not_started"), report)
        self.assertTrue(report["reviews"]["gate"]["satisfied"], report)
        self.assertFalse(report["verification"]["gate"]["satisfied"], report)
        self.assertEqual(report["blocking_code"], "verification_receipt_required", report)
        self.assertEqual(report["registered_receipt_ids"], [successor])
        self.assertEqual(self.journal.read().retained_receipt_ids, (retained,))
        self.assertEqual((self.db.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)

    def test_lost_legacy_continuation_ack_preserves_the_old_original_registered_in_that_round(self):
        from tests.verification_receipt_test_support import add_receipt
        from task_governance_tool.review_finalization_basis import FinalizationBasis

        service, saved_b = self.prepared_sources()
        intent = self.journal.read()
        with self.journal.serial() as lease:
            submission, locations, retained = service._continuation_submission(intent)
            originals = tuple((item.binding.session_id, item.binding.original_result_digest) for item in submission.bindings)
            self.assertEqual(tuple(actor for actor, _ in originals), (B, A))
            self.assertEqual(locations[0], ("reviews/packet.json", "reviews/b.json"))
            self.assertEqual(retained, ())
            intent = self.journal.advance(lease, registration="dispatching", originals=originals,
                                          original_locations=locations, retained_receipt_ids=retained)
        registered = service.core.register(self.task_id, submission, basis=FinalizationBasis.from_record(intent))
        ids = tuple(row["receipt"]["review_receipt_id"] for row in registered["receipts"])
        self.assertEqual(len(ids), 2)
        self.assertEqual(self.journal.read(), intent)
        native = self.observe_historical_registration().rounds[-1]
        self.assertEqual((native.state, native.receipt_ids), ("recorded", ids))
        self.git("commit", "-m", "Publish a target with two continuation judgments")
        revision = self.git("rev-parse", "HEAD").decode("ascii").strip()
        receipt = add_receipt(self.db, self.repo, self.task_id, self.basis["target_generation"])
        self.assertEqual(receipt.returncode, 0, receipt.stdout or receipt.stderr)
        current = service.core.read(self.task_id)
        self.assertTrue(current["review_evidence"]["gate"]["satisfied"])
        self.assertTrue(current["verification_evidence"]["gate"]["satisfied"])
        reflog = self.git("reflog", "show", "--format=%H", "HEAD")
        authorize = mock.Mock()
        options = dict(resume_registered=True, authorize_unstarted_registration=authorize,
                       expected_resume_basis=finalization.resume_basis_digest(intent))
        original = self.repo / locations[0][1]
        self.assertEqual(original.read_bytes(), saved_b)
        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(service.core, "complete", wraps=service.core.complete) as complete,
              mock.patch.object(finalization.git, "publish_candidate") as publish):
            original.unlink()
            refused = service.execute(**options)
            self.assertEqual(refused["status"], "attention_required", refused)
            self.assertEqual(self.journal.read(), intent)
            complete.assert_not_called()
            original.write_bytes(saved_b)
            report = service.execute(**options)
        for writer in (authorize, register, publish):
            writer.assert_not_called()
        self.assertEqual(sum(not call.kwargs.get("check", False) for call in complete.call_args_list), 1)
        self.assertEqual((report["status"], report["task_status"], report["commit_id"]), ("completed", "done", revision), report)
        self.assertEqual(tuple(report["registered_receipt_ids"]), ids)
        self.assertEqual(tuple(row["registered_receipt_id"] for row in report["originals"]), ids)
        final = self.journal.read()
        self.assertEqual(final.original_locations, locations)
        self.assertEqual(final.retained_receipt_ids, ())
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), reflog)

    def test_complete_batch_registers_once_then_verification_gate_blocks_git(self):
        service, old = self.prepared_sources()
        before = self.git("rev-parse", "HEAD")
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(len(report["registered_receipt_ids"]), 2)
        self.assertEqual(len(report["originals"]), 2)
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        with mock.patch.object(service.core, "register", side_effect=AssertionError("do not register twice")):
            repeated = service.execute()
        self.assertEqual(repeated["registered_receipt_ids"], report["registered_receipt_ids"])
        self.assertEqual((self.repo / "reviews/b.json").read_bytes(), old)
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(observed.rounds[-1].receipt_ids, tuple(report["registered_receipt_ids"]))
        self.assertFalse(observed.initial_results)
        rounds = self.journal.read_rounds()
        applied = rounds[-1]
        changed = replace(applied, original_locations=tuple(reversed(applied.original_locations)))
        self.assertEqual(self.observe_historical_registration(rounds=(*rounds[:-1], changed)).state, "unresolved")
        wrong_path = ("reviews/packet.json", "reviews/a.json")
        self.assertEqual(applied.original_locations[0], ("reviews/packet.json", "reviews/b.json"))
        changed = replace(applied, original_locations=(wrong_path, *applied.original_locations[1:]))
        observed = self.observe_historical_registration(rounds=(*rounds[:-1], changed))
        self.assertEqual((observed.state, observed.reason), ("unresolved", "registration_mismatch"))

        from task_governance_tool import review_handoff_transport

        original = self.repo / "reviews/b.json"
        sidecar = self.repo / "reviews/b.json.session.json"
        read_bounded = review_handoff_transport.read_bounded

        def temporarily_unreadable(path, limit):
            if path == original:
                raise PermissionError()
            return read_bounded(path, limit)

        with mock.patch.object(review_handoff_transport, "read_bounded", side_effect=temporarily_unreadable):
            observed = self.observe_historical_registration()
        self.assertEqual((observed.state, observed.reason), ("unavailable", "registration_unavailable"))
        self.repo.joinpath("reviews/a.json").write_bytes(original.read_bytes())
        self.repo.joinpath("reviews/a.json.session.json").write_bytes(sidecar.read_bytes())
        duplicates = self.observe_historical_registration()
        self.assertEqual((duplicates.state, duplicates.reason), ("unresolved", "registration_mismatch"))
        for name in ("reviews/a.json", "reviews/a.json.session.json", "reviews/b.json", "reviews/b.json.session.json"):
            self.repo.joinpath(name).unlink()
        missing = self.observe_historical_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))

    def test_history_requires_the_selected_continuation_original(self):
        service, _ = self.prepared_sources()
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        record = self.journal.read()
        ids = tuple(report["registered_receipt_ids"])
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(observed.rounds[-1].receipt_ids, ids)
        selected, = record.result_paths
        original = self.repo / selected
        sidecar = original.with_name(original.name + ".session.json")
        from task_governance_tool import review_handoff_transport

        read_bounded = review_handoff_transport.read_bounded

        def inaccessible(path, limit):
            if path == original:
                raise PermissionError()
            return read_bounded(path, limit)

        with mock.patch.object(review_handoff_transport, "read_bounded", side_effect=inaccessible):
            unavailable = self.observe_historical_registration()
        self.assertEqual((unavailable.state, unavailable.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(set(unavailable.native_receipt_ids), set(ids))
        original.unlink()
        sidecar.unlink()
        self.assertEqual([row["status"] for row in service._originals(record)], ["available", "unavailable"])
        missing = self.observe_historical_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing.rounds[-1].receipt_ids, ())
        self.assertEqual(set(missing.native_receipt_ids), set(ids))

    def test_legacy_initial_journal_recovers_without_preparation_only_on_original_basis(self):
        from task_governance_tool.delegated_registration_history import observe_original_registrations
        from task_governance_tool.review_handoff_originals import observe_legacy_initial_originals

        self.ready()
        self.save_actor(A, "reviews/packet.json", "reviews/a.json")
        self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
            generation=self.basis["target_generation"])
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        record, = self.journal.read_rounds()
        ids = tuple(report["registered_receipt_ids"])

        def observe(value):
            before = self.db.read_bytes(), self.journal.path.read_bytes(), self.git("rev-parse", "HEAD")
            physical = observe_legacy_initial_originals(self.repo, record)
            with closing(storage.connect_initialized_readonly(self.target, operation_local=True)) as connection:
                result = observe_original_registrations(connection, self.basis["project_id"], self.task_id,
                    self.basis["target_generation"], finalization_rounds=(value,), legacy_initial=physical)
            self.assertEqual(before, (self.db.read_bytes(), self.journal.path.read_bytes(), self.git("rev-parse", "HEAD")))
            return result

        result = observe(record)
        self.assertEqual(result.state, "recorded", result)
        self.assertEqual(result.initial_results, tuple((rid, "pass") for rid in ids))
        for change in (dict(execution_id="tg_execution_" + "0" * 16),
                       dict(target_value="sha256:" + "1" * 64),
                       dict(artifact_manifest_id="tg_artifact_manifest_" + "2" * 16)):
            with self.subTest(change=change):
                result = observe(replace(record, basis={**record.basis, **change}))
                self.assertEqual((result.state, result.reason), ("unresolved", "historical_binding_unproven"))
                self.assertEqual(set(result.native_receipt_ids), set(ids))
                self.assertFalse(result.initial_results)
        swapped = replace(record, originals=tuple(reversed(record.originals)), receipt_ids=tuple(reversed(record.receipt_ids)))
        changed = observe(swapped)
        self.assertEqual((changed.state, changed.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(changed.native_receipt_ids), set(ids))
        self.assertFalse(changed.initial_results)
        for path in ("reviews/a.json", "reviews/a.json.session.json"):
            (self.repo / path).unlink()
        missing = observe(record)
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(set(missing.native_receipt_ids), set(ids))
        self.assertFalse(missing.initial_results)

    def test_history_recovers_the_legacy_capture_from_a_superseded_round(self):
        self.ready()
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=actor, action="supplement",
            prior_receipt_id=None, reason="Gather missing judgments") for actor in (A, B)])).encode()
        first = self.call()
        self.assertTrue(first["ok"], first)
        handoff = first["handoff"]
        captured_path = handoff["review_requests"][0]["result_path"]
        self.save_actor(A, handoff["packet_path"], captured_path)
        self.args.directory = "reviews/continue-2"
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="supplement",
            prior_receipt_id=None, reason="Gather the remaining judgment")])).encode()
        second = self.call()
        self.assertTrue(second["ok"], second)
        handoff = second["handoff"]
        self.save_actor(B, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
        service = finalization.Finalizer(self.repo, self.task_id, self.caller, generation=self.basis["target_generation"])
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual([row.state for row in observed.rounds], ["not_started", "superseded", "recorded"])
        self.assertEqual(observed.rounds[-1].receipt_ids, tuple(report["registered_receipt_ids"]))
        for path in (captured_path, captured_path + ".session.json"):
            (self.repo / path).unlink()
        self.assertEqual([row["status"] for row in service._originals(self.journal.read())], ["unavailable", "available"])
        missing = self.observe_historical_registration()
        self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(missing.rounds[-1].receipt_ids, ())
        self.assertEqual(missing.native_receipt_ids, observed.native_receipt_ids)

    def test_history_checks_retained_receipts_against_the_heads_at_each_round(self):
        self.ready()
        self.save_actor(A, "reviews/packet.json", "reviews/a.json")
        self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        service = finalization.Finalizer(self.repo, self.task_id, self.caller, generation=self.basis["target_generation"])
        initial = service.execute()
        self.assertEqual(initial["stages"]["registration"], "succeeded", initial)
        a_initial, b_initial = initial["registered_receipt_ids"]

        def reassess(actor, prior, sequence):
            self.args.directory = f"reviews/round-{sequence}"
            self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=actor, action="reassess",
                prior_receipt_id=prior, reason="Reassess the same material")])).encode()
            continued = self.call()
            self.assertTrue(continued["ok"], continued)
            handoff = continued["handoff"]
            self.save_actor(actor, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
            outcome = service.execute()
            self.assertEqual(outcome["stages"]["registration"], "succeeded", outcome)
            rid, = outcome["registered_receipt_ids"]
            return rid

        b_second = reassess(B, b_initial, 1)
        a_second = reassess(A, a_initial, 2)
        b_third = reassess(B, b_second, 3)
        rounds = self.journal.read_rounds()
        self.assertEqual(rounds[2].retained_receipt_ids, (b_second,))
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual({rid for rid, _ in observed.effective_results}, {a_second, b_third})
        for retained in ((b_initial,), (b_third,), ()):
            with self.subTest(retained=retained):
                forged = replace(rounds[2], retained_receipt_ids=retained)
                actual = self.observe_historical_registration(rounds=(*rounds[:2], forged, rounds[3]))
                self.assertEqual(actual.state, "unresolved", actual)

    def test_changed_original_never_dispatches_registration(self):
        service, _ = self.prepared_sources()
        (self.repo / "reviews/b.json").write_bytes(b"changed")
        with mock.patch.object(service.core, "register", side_effect=AssertionError("invalid original")):
            report = service.execute()
        self.assertFalse(report["ok"])
        self.assertEqual(report["stages"]["registration"], "not_started")

    def test_unselected_failed_actor_is_not_erased_by_another_reviewers_pass(self):
        service, _ = self.prepared_sources(failed_actor=B)
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(report["blocking_code"], "finalization_reviewer_failed")
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(self.journal.read_rounds()[0].reviewer_observations, ((B, "old-review-turn", "failed"),))

    def test_selected_successor_can_retire_its_own_execution_failure_without_editing_history(self):
        service, _ = self.prepared_sources(failed_actor=A)
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertNotEqual(report["blocking_code"], "finalization_reviewer_failed")
        self.assertTrue(service.saved_results_ready())
        self.assertEqual(self.journal.read_rounds()[0].reviewer_blocker, "finalization_reviewer_failed")

    def test_completed_retained_actor_mismatch_uses_bound_judgment_and_preserves_history(self):
        service, _ = self.prepared_sources(incidental_actor=B)
        old = self.journal.read_rounds()[0]
        result = service.execute()
        self.assertEqual(result["stages"]["registration"], "succeeded", result)
        self.assertNotEqual(result["blocking_code"], "finalization_reviewer_mismatch")
        self.assertTrue(service.saved_results_ready())
        self.assertEqual(self.journal.read_rounds()[0], old)

    def test_completed_selected_actor_mismatch_uses_registered_successor(self):
        service, _ = self.prepared_sources(incidental_actor=A)
        old = self.journal.read_rounds()[0]
        with self.assertRaises(finalization.FinalizationError):
            service._require_reviewer_history(self.journal.read())
        result = service.execute()
        self.assertNotEqual(result["blocking_code"], "finalization_reviewer_mismatch")
        self.assertTrue(service.saved_results_ready())
        self.assertEqual(self.journal.read_rounds()[0], old)

    def test_only_the_affected_reviewer_can_resolve_conflicting_turn_uncertainty(self):
        service, _ = self.prepared_sources(conflicting_actor=B)
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(report["blocking_code"], "finalization_reviewer_mismatch")
        with self.assertRaises(finalization.FinalizationError) as refusal:
            service.saved_results_ready()
        self.assertEqual(refusal.exception.code, "finalization_reviewer_mismatch")
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(self.journal.read_rounds()[0].reviewer_observations, ((B, "bound", "unknown"),))

    def test_selected_reviewer_can_resolve_its_own_conflicting_turn_uncertainty(self):
        service, _ = self.prepared_sources(conflicting_actor=A)
        old = self.journal.read_rounds()[0]
        self.assertEqual(service.execute()["stages"]["registration"], "succeeded")
        self.assertTrue(service.saved_results_ready())
        self.assertEqual(self.journal.read_rounds()[0], old)

    def test_unknown_execution_is_not_inferred_incidental_from_completed_observation(self):
        service, _ = self.prepared_sources(unknown_actor=B)
        result = service.execute()
        self.assertEqual(result["blocking_code"], "finalization_reviewer_unknown", result)
        self.assertEqual(result["stages"]["commit"], "not_started")

    def _prior_notice_registration(self, connection, *, intervening=False):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.delegated_verification_repository import Offer
        from task_governance_tool.review_continuation_repository import read_continuations
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository

        initial = self.journal.read_rounds()[0]
        basis = initial.basis
        parent = self.caller.require()
        key = parent, self.task_id, basis["target_generation"]
        paths = self.resolution.paths
        paths.review_source_operation_inventory = lambda *_: set(self.root.glob("answers-*.sqlite"))
        paths.delegated_review_recovery_store = lambda *_: self.root / "recovered.sqlite"
        offer = SimpleNamespace(parent_id=parent, branch=initial.branch, commit_message=initial.commit_message,
            worker_review=None, attempt_id=None,
            basis=SimpleNamespace(task_id=self.task_id, target_generation=basis["target_generation"],
                                  execution_id=basis["execution_id"], project_id=basis["project_id"],
                                  execution_generation=basis["ownership_generation"], contract_revision=basis["contract_revision"],
                                  target_value=basis["target_value"], target_base_revision=basis["target_base_revision"]),
            project_path_hash=basis["project_path_hash"], project_binding_generation=basis["project_binding_generation"])
        offer.handoff_basis = lambda: Offer.handoff_basis(offer)
        receipts = admission.native.generation_receipts(connection, basis["project_id"], self.task_id, key[2])
        continuations = read_continuations(connection, project_id=basis["project_id"], task_id=self.task_id)
        wait = admission._wait_history(RequestRepository(paths.review_wait_request_store(*key)))
        state = SimpleNamespace(offer=offer, preparation_id=None, failed_during_publication=False,
                                phase="received", transport="accepted")
        effects = []
        if intervening:
            approved = admission._settled_offer_followup(self.repo, self.resolution, connection, state,
                                                       continuations, effects, wait)
        else:
            approved = admission._parent_registration(self.repo, self.resolution, state, receipts,
                connection, basis["artifact_manifest_id"], paths.review_preparation_store(*key), self.journal.path,
                paths.review_continuation_store(*key), continuations, effects, wait)
        return approved, tuple(effect.core_facts(connection) for effect in effects) if approved else ()

    def test_prior_notice_accepts_the_registered_continuation_after_an_unfilled_initial_slot(self):
        from task_governance_tool import prior_notice_admission as admission

        service, unchanged = self.prepared_sources()
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertTrue(service.saved_results_ready())
        old, registered = self.journal.read_rounds()
        self.assertEqual((old.registration, registered.registration), ("not_started", "succeeded"))
        unfilled = self.repo / "reviews/a.json"
        sidecar = unfilled.with_name(unfilled.name + ".session.json")
        self.assertFalse(unfilled.exists())
        self.assertFalse(sidecar.exists())
        retained = self.repo / "reviews/b.json"
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            approved, evidence = self._prior_notice_registration(connection)
            self.assertTrue(approved)
            self.assertEqual(evidence[-1][0], registered.receipt_ids)
            sidecar.write_bytes(retained.with_name(retained.name + ".session.json").read_bytes())
            with self.assertRaisesRegex(admission.files.HandoffError, "handoff_file_changed"):
                self._prior_notice_registration(connection)
            sidecar.unlink()
            retained.unlink()
            with self.assertRaises((FileNotFoundError, admission.files.HandoffError)):
                self._prior_notice_registration(connection)
            retained.write_bytes(unchanged)
            self.assertTrue(self._prior_notice_registration(connection)[0])
        self.assertEqual(self.journal.read_rounds(), (old, registered))

    def _register_prior_notice_initial(self, actor, path, **options):
        from task_governance_tool import review_results
        from task_governance_tool.review_handoff_originals import submission
        from task_governance_tool.review_session_transport import decode_submission

        self.save_actor(actor, "reviews/packet.json", path, **options)
        task, framed = submission(self.repo, "reviews/packet.json", (path,))
        decoded = decode_submission(framed)
        with closing(storage.connect_initialized(self.target)) as connection, connection:
            result = review_results.add_review_results(connection, self.target.project, task, decoded.document,
                database_target=self.target, caller=self.caller, session_bindings=decoded.bindings)
        return result["receipts"][0]["receipt"]["review_receipt_id"]

    def _register_prior_notice_continuation(self, actor):
        handoff = self.call()["handoff"]
        request, = handoff["review_requests"]
        self.assertEqual(request["session_id"], actor)
        self.save_actor(actor, handoff["packet_path"], request["result_path"])
        service = finalization.Finalizer(self.repo, self.task_id, self.caller, generation=self.basis["target_generation"])
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        return self.journal.read(), self.repo / request["result_path"]

    def test_prior_notice_requires_the_issued_original_of_a_retained_initial_receipt(self):
        from task_governance_tool import prior_notice_admission as admission

        self.ready()
        result_path = "reviews/b.json"
        sibling = self._register_prior_notice_initial(B, result_path)
        registered, _ = self._register_prior_notice_continuation(A)
        self.assertEqual(registered.retained_receipt_ids, (sibling,))
        self.assertEqual(len(registered.originals), 1)
        original = self.repo / result_path
        sidecar = original.with_name(original.name + ".session.json")
        raw, metadata = original.read_bytes(), sidecar.read_bytes()
        durable = self.db.read_bytes(), self.journal.path.read_bytes()
        native = admission.read_binding_targets
        origins = admission.read_registration_origins

        def unbound(connection, receipt_ids):
            return tuple(row for row in native(connection, receipt_ids) if row[0] != sibling)

        def disappeared_at_core(connection, receipt_ids):
            return native(connection, receipt_ids) if receipt_ids == {sibling} else unbound(connection, receipt_ids)

        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            for intermediate in (False, True):
                with self.subTest(intermediate=intermediate):
                    admit = lambda: self._prior_notice_registration(connection, intervening=intermediate)[0]
                    self.assertTrue(admit())
                    with mock.patch.object(admission, "read_binding_targets", side_effect=unbound):
                        with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                            admit()
                    with mock.patch.object(admission, "read_binding_targets", side_effect=disappeared_at_core):
                        with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                            admit()
                    with mock.patch.object(admission, "read_registration_origins",
                                           side_effect=(origins(connection, {sibling}), {})):
                        with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                            admit()
                    original.unlink()
                    with self.assertRaisesRegex(admission.files.HandoffError, "handoff_file_changed"):
                        admit()
                    sidecar.unlink()
                    with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                        admit()
                    original.write_bytes(raw)
                    with self.assertRaises(FileNotFoundError) as missing:
                        admit()
                    self.assertEqual(missing.exception.filename, str(sidecar))
                    sidecar.write_bytes(metadata)
                    original.write_bytes(raw + b"\n")
                    with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                        admit()
                    original.write_bytes(raw)
                    self.assertTrue(admit())
        self.assertEqual((self.db.read_bytes(), self.journal.path.read_bytes()), durable)

    def test_prior_notice_keeps_a_retained_original_from_an_earlier_continuation(self):
        from task_governance_tool.reviews import ReviewEvidenceError

        self.ready()
        prior = self._register_prior_notice_initial(A, "reviews/a.json", verdict="changes_requested",
            findings=[dict(severity="medium", summary="Fix the original result")])
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="supplement",
            prior_receipt_id=None, reason="Continue the missing reviewer")])).encode()
        first, prior_original = self._register_prior_notice_continuation(B)
        self.args.directory = "reviews/continue-2"
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="reassess",
            prior_receipt_id=prior, reason="Reassess the original reviewer")])).encode()
        last, _ = self._register_prior_notice_continuation(A)
        self.assertEqual(last.retained_receipt_ids, first.receipt_ids)
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            for intermediate in (False, True):
                self.assertTrue(self._prior_notice_registration(connection, intervening=intermediate)[0])
            original = prior_original.read_bytes()
            prior_original.write_bytes(original + b"\n")
            for intermediate in (False, True):
                with self.assertRaises(ReviewEvidenceError) as changed:
                    self._prior_notice_registration(connection, intervening=intermediate)
                self.assertEqual(changed.exception.code, "invalid_review_evidence")

    def test_prior_notice_keeps_full_legacy_initial_attribution_after_single_reassessment(self):
        from task_governance_tool import prior_notice_admission as admission

        self.ready()
        key = self.caller.require(), self.task_id, self.basis["target_generation"]
        preparation = PreparationRepository(self.resolution.paths.review_preparation_store(*key)).read_current()
        initial_a, initial_b = preparation.result_paths
        self.save_actor(A, preparation.packet_path, initial_a)
        self.save_actor(B, preparation.packet_path, initial_b, verdict="changes_requested",
                        findings=[dict(severity="medium", summary="Fix the original result")])
        retained, prior = fixtures.HistoricalManualContinuationTests.register_manual_initial(self, preparation)
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            for intervening in (False, True):
                self.assertTrue(self._prior_notice_registration(connection, intervening=intervening)[0])

        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=B, action="reassess",
            prior_receipt_id=prior, reason="Reassess the registered initial B result")])).encode()
        continued, _ = self._register_prior_notice_continuation(B)
        self.assertEqual(continued.retained_receipt_ids, (retained,))
        self.assertEqual((continued.commit, continued.completion), ("not_started", "not_started"))
        (successor,) = continued.receipt_ids
        observed = self.observe_historical_registration()
        self.assertEqual(observed.state, "recorded", observed)
        self.assertEqual(tuple(row.receipt_ids for row in observed.rounds), ((retained, prior), (successor,)))
        self.assertEqual(dict(observed.effective_results), {retained: "pass", successor: "pass"})
        original = self.repo / initial_a
        sidecar = original.with_name(original.name + ".session.json")
        raw, metadata = original.read_bytes(), sidecar.read_bytes()
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            for intervening in (False, True):
                with self.subTest(intervening=intervening):
                    self.assertTrue(self._prior_notice_registration(connection, intervening=intervening)[0])
                    original.unlink()
                    sidecar.unlink()
                    with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                        self._prior_notice_registration(connection, intervening=intervening)
                    original.write_bytes(raw)
                    sidecar.write_bytes(metadata)
                    self.assertTrue(self._prior_notice_registration(connection, intervening=intervening)[0])

    def test_prior_notice_uses_exact_native_approval_for_a_legacy_original(self):
        from task_governance_tool import prior_notice_admission as admission, review_results
        from task_governance_tool import delegated_registration_history as history
        from task_governance_tool.review_handoff_originals import submission
        from task_governance_tool.review_session_transport import decode_submission

        self.ready()
        packet = "reviews/packet.json"
        paths = ("reviews/a.json", "reviews/b.json")
        originals = (self.save_actor(A, packet, paths[0], kind="self_review_fallback", approvals=("a",)),
                     self.save_actor(B, packet, paths[1]))
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            self.assertFalse(self._prior_notice_registration(connection)[0])
        task, framed = submission(self.repo, packet, paths, approvals=("a",))
        decoded = decode_submission(framed)
        with closing(storage.connect_initialized(self.target)) as connection, connection:
            registered = review_results.add_review_results(connection, self.target.project, task, decoded.document,
                database_target=self.target, caller=self.caller, session_bindings=decoded.bindings, user_approved_reviewers=("a",))
        fallback = registered["receipts"][0]["receipt"]
        self.assertEqual((fallback["receipt_kind"], fallback["user_approved"]), ("self_review_fallback", 1))
        self.assertEqual(self.journal.read().registration, "not_started")

        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            recorded = []
            read_core = admission.RecordedManualInitial.core_facts

            def record_core(effect, db):
                rows = read_core(effect, db)
                recorded.append((effect, rows))
                return rows

            identity = A, sha256(originals[0]).hexdigest()
            expected = tuple(row["receipt"]["review_receipt_id"] for row in registered["receipts"])
            with mock.patch.object(admission.RecordedManualInitial, "core_facts", record_core):
                for intervening in (False, True):
                    recorded.clear()
                    self.assertTrue(self._prior_notice_registration(connection, intervening=intervening)[0])
                    self.assertGreaterEqual(len(recorded), 2)  # Observation and the retained core effect both execute.
                    for effect, rows in recorded:
                        self.assertEqual(tuple(receipt for receipt, _, _ in rows), expected)
                        receipt, proof, judgment = rows[0]
                        self.assertEqual(receipt, fallback["review_receipt_id"])
                        self.assertEqual((proof.binding.session_id, proof.binding.original_result_digest), identity)
                        self.assertTrue(proof.approves_legacy_original("a", identity))
                        self.assertIsNone(judgment.continuation_id)
            observe = history.historical_registration_receipts

            def unapproved(*args):
                rows = observe(*args)
                receipt = fallback["review_receipt_id"]
                return {**rows, receipt: replace(rows[receipt], user_approved=False)}

            with mock.patch.object(history, "historical_registration_receipts", side_effect=unapproved):
                with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                    effect.core_facts(connection)
                for intervening in (False, True):
                    with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                        self._prior_notice_registration(connection, intervening=intervening)
        self.assertEqual(tuple((self.repo / path).read_bytes() for path in paths), originals)
        self.assertEqual(self.journal.read().registration, "not_started")

    def _assert_review_history_settled(self, **options):
        service, _ = self.prepared_sources(**options)
        before = self.journal.read_rounds()[0]
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            self.assertFalse(self._prior_notice_registration(connection)[0])
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertTrue(service.saved_results_ready())
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            self.assertTrue(self._prior_notice_registration(connection)[0])
        # A newer target can be current when the old round is an intervening effect.
        (self.repo / "source.py").write_text("value = 3\n", encoding="utf-8")
        self.git("add", "source.py")
        advanced = run_taskgov("review", "target", "set", "--repo", str(self.repo), "--db", str(self.db),
                               self.task_id, "--kind", "git_snapshot", "--json")
        self.assertEqual(advanced.returncode, 0, advanced.stdout or advanced.stderr)
        self.assertEqual(json.loads(advanced.stdout)["data"]["task"]["review_target_generation"],
                         self.basis["target_generation"] + 1)
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            self.assertTrue(self._prior_notice_registration(connection, intervening=True)[0])
        self.assertEqual(self.journal.read_rounds()[0], before)

    def test_prior_notice_accepts_the_same_reviewer_successor_and_keeps_the_old_failure(self):
        self._assert_review_history_settled(failed_actor=A)

    def test_prior_notice_accepts_the_exact_completed_mismatch_and_keeps_its_history(self):
        self._assert_review_history_settled(incidental_actor=B)

    def test_mixed_history_accepts_the_retained_judgment_and_selected_successor(self):
        self._assert_review_history_settled(incidental_actor=B, failed_actor=A)

    def test_mixed_history_rejects_missing_judgment_even_after_selected_successor(self):
        from task_governance_tool import prior_notice_admission as admission

        outsider = "00000000-0000-4000-8000-000000000004"
        service, _ = self.prepared_sources(incidental_actor=outsider, failed_actor=A)
        before = self.journal.read_rounds()[0]
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(report["blocking_code"], "finalization_reviewer_mismatch")
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(report["stages"]["completion"], "not_started")
        with self.assertRaises(finalization.FinalizationError) as refusal:
            service.saved_results_ready()
        self.assertEqual(refusal.exception.code, report["blocking_code"])
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                self._prior_notice_registration(connection)
        self.assertEqual(self.journal.read_rounds()[0], before)

    def _assert_review_history_unsettled(self, **options):
        from task_governance_tool import prior_notice_admission as admission

        service, _ = self.prepared_sources(**options)
        before = self.journal.read_rounds()[0]
        report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                self._prior_notice_registration(connection)
        self.assertEqual(self.journal.read_rounds()[0], before)

    def test_prior_notice_rejects_a_different_reviewers_success(self):
        self._assert_review_history_unsettled(failed_actor=B)

    def test_prior_notice_rejects_unknown_execution_without_an_exact_successor(self):
        self._assert_review_history_unsettled(unknown_actor=B)

    def test_lost_registration_ack_cannot_qualify_a_completed_outsider(self):
        service, _ = self.prepared_sources()
        advance = service.journal.advance

        def lose_ack(lease, **changes):
            if changes.get("registration") == "succeeded":
                raise finalization.FinalizationError("reconciliation_required")
            return advance(lease, **changes)

        with mock.patch.object(service.journal, "advance", side_effect=lose_ack):
            interrupted = service.execute()
        self.assertEqual(interrupted["stages"]["registration"], "dispatching", interrupted)
        outsider = "00000000-0000-4000-8000-000000000004"
        service.observe_reviewers(((outsider, "other-turn", "completed"), (A, "bound", "completed")))
        with mock.patch.object(service.core, "register", side_effect=AssertionError("duplicate registration")):
            report = service.execute()
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        self.assertEqual(len(report["registered_receipt_ids"]), 2)
        self.assertEqual(report["blocking_code"], "finalization_reviewer_unknown")
        self.assertFalse(service.saved_results_ready())
        self.assertEqual(report["stages"]["commit"], "not_started")
        self.assertEqual(report["stages"]["completion"], "not_started")

    def test_current_completed_mismatch_uses_exact_registered_set_without_new_round(self):
        import sqlite3
        from task_governance_tool import prior_notice_admission as admission

        self.ready()
        self.save_actor(A, "reviews/packet.json", "reviews/a.json")
        self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        with self.journal.serial() as lease:
            self.journal.observe_reviewers(lease, ((A, "completed-review-turn", "completed"),))
            self.journal.observe_reviewers(lease, ((A, "later-turn", "completed"),))
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
                                        generation=self.basis["target_generation"])
        self.assertFalse(service.saved_results_ready())
        result = service.execute()
        self.assertEqual(result["stages"]["registration"], "succeeded", result)
        self.assertNotEqual(result["blocking_code"], "finalization_reviewer_mismatch")
        self.assertTrue(service.saved_results_ready())
        self.assertEqual(len(self.journal.read_rounds()), 1)
        before = self.journal.read()
        self.assertEqual(before.reviewer_blocker, "finalization_reviewer_mismatch")
        root = PreparationRepository(self.resolution.paths.review_preparation_store()).read_current()
        with closing(storage.connect_initialized_readonly(self.target)) as connection:
            for journal in (before, replace(before, registration="dispatching", receipt_ids=())):
                effects = []
                _, receipts = admission._recorded_registrations(self.repo, self.resolution, connection,
                    root, (journal,), (), admission.answers.Settlement(), effects)
                self.assertEqual(receipts, set(before.receipt_ids))
                self.assertEqual(effects[0].core_facts(connection)[0], before.receipt_ids)
            drift = replace(before, reviewer_observations=((A, "uncertain-turn", "unknown"),),
                            reviewer_blocker="finalization_reviewer_unknown")
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                admission._recorded_registrations(self.repo, self.resolution, connection,
                    root, (drift,), (), admission.answers.Settlement(), [])
        self.assertEqual(self.journal.read(), before)
        recorded = run_taskgov("verification", "receipt", "add", self.task_id,
            "--result", "pass", "--duration-ms", "1", "--scope-coverage", "full",
            "--expected-target-generation", str(self.basis["target_generation"]),
            "--repo", str(self.repo), "--db", str(self.db), "--json")
        self.assertEqual(recorded.returncode, 0, recorded.stdout or recorded.stderr)
        with closing(sqlite3.connect(":memory:")) as restored:
            restored.row_factory = sqlite3.Row
            with closing(storage.connect_initialized_readonly(self.target)) as connection:
                connection.backup(restored)
            completed = service.execute()
            self.assertEqual(completed["status"], "completed", completed)
            intent = self.journal.read()
            completion = admission.RecordedCompletion(intent)
            with closing(storage.connect_initialized_readonly(self.target)) as connection:
                cycle, execution, passes = completion.core_facts(connection)
                self.assertEqual((cycle.completion_commit_hash, execution), (intent.candidate, intent.basis["execution_id"]))
                self.assertCountEqual(passes, intent.receipt_ids)
                with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                    admission.RecordedCompletion(replace(intent, candidate="f" * 40)).core_facts(connection)
            with self.assertRaisesRegex(admission.files.HandoffError, "review_target_mismatch"):
                completion.core_facts(restored)
        self.assertTrue(service.saved_results_ready())
        repeated = service.execute(check=True)
        self.assertEqual(repeated["status"], "completed", repeated)
        self.assertEqual(self.journal.read().reviewer_blocker, "finalization_reviewer_mismatch")

    def test_reviewer_failure_report_preserves_same_basis_and_changed_basis_choices(self):
        service, _ = self.prepared_sources(failed_actor=B)
        result = service.execute()
        self.assertIn("same-basis continuation", result["next_action"])
        self.assertIn("only needed reviewers", result["next_action"])
        self.assertIn("Changed material or conditions require a fresh target", result["next_action"])
        self.assertIn("unknown effects", result["next_action"])

    def test_records_only_cannot_convert_an_integrated_preparation(self):
        self.ready()
        self.args.records_only = True
        before = self.journal.read()
        result = self.call()
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["code"], "review_continuation_unavailable")
        self.assertEqual(self.journal.read(), before)
        self.assertFalse((self.repo / self.args.directory).exists())

    def test_unknown_root_effect_prevents_core_successor_admission(self):
        self.ready()
        with self.journal.serial() as lease:
            self.journal.advance(lease, registration="dispatching", originals=((A, "a" * 64), (B, "b" * 64)))
        result = self.call()
        self.assertFalse(result["ok"])
        self.assertEqual(result["errors"][0]["code"], "review_continuation_effect_unknown")
        from task_governance_tool.review_continuation_handoff_repository import read_state
        self.assertEqual(read_state(self.target, self.task_id, self.caller).records, ())
        self.assertFalse((self.repo / self.args.directory).exists())

    def test_native_commit_completion_and_report_reentry_preserve_exact_root_and_originals(self):
        service, old = self.prepared_sources()
        recorded = run_taskgov("verification", "receipt", "add", self.task_id,
            "--result", "pass", "--duration-ms", "1", "--scope-coverage", "full",
            "--expected-target-generation", str(self.basis["target_generation"]),
            "--repo", str(self.repo), "--db", str(self.db), "--json")
        self.assertEqual(recorded.returncode, 0, recorded.stdout or recorded.stderr)
        report = service.execute()
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="succeeded", completion="succeeded"))
        commit = self.git("rev-parse", "HEAD")
        self.assertEqual(self.git("show", "HEAD:source.py"), b"value = 2\n")
        self.assertEqual(self.git("rev-parse", "HEAD^" ).decode().strip(), self.basis["target_base_revision"])
        with mock.patch.object(service.core, "register", side_effect=AssertionError("registration replay")), \
             mock.patch.object(service.core, "complete", side_effect=AssertionError("completion replay")):
            repeated = service.execute()
        self.assertEqual(repeated["status"], "completed", repeated)
        self.assertEqual(self.git("rev-parse", "HEAD"), commit)
        self.assertEqual(repeated["registered_receipt_ids"], report["registered_receipt_ids"])
        self.assertEqual((self.repo / "reviews/b.json").read_bytes(), old)

    def test_identical_reassessment_body_cannot_reconcile_to_its_predecessor_receipt(self):
        service, _ = self.prepared_sources()
        first = service.execute()
        self.assertEqual(first["stages"]["registration"], "succeeded", first)
        old_record = self.journal.read()
        prior = next(row for row in service.core.read(self.task_id)["review_evidence"]["current_receipts"]
            if row["reviewer_key"] == "a")["review_receipt_id"]
        self.args.directory = "reviews/reassess-2"
        self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="reassess",
            prior_receipt_id=prior, reason="Reconsider the explanation under the unchanged conditions")])).encode()
        continued = self.call()
        self.assertTrue(continued["ok"], continued)
        handoff = continued["handoff"]
        raw = self.save_actor(A, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
        self.assertEqual(raw, (self.repo / old_record.result_paths[0]).read_bytes())
        from task_governance_tool.review_finalization_repository import registered_originals
        round_record = self.journal.read()
        candidate = replace(round_record, registration="dispatching", originals=((A, sha256(raw).hexdigest()),),
            original_locations=((handoff["packet_path"], handoff["review_requests"][0]["result_path"]),))
        self.assertEqual(registered_originals(self.target, candidate, [prior]), ())
        result = service.execute()
        self.assertEqual(result["stages"]["registration"], "succeeded", result)
        self.assertNotEqual(result["registered_receipt_ids"], [prior])

    def test_original_replay_projects_only_its_native_receipts_and_resolved_findings(self):
        import sqlite3
        from uuid import uuid4
        from task_governance_tool import delegated_verification, verification_runner_service
        from task_governance_tool.delegated_verification_repository import Offer, Progress
        from task_governance_tool.review_handoff_originals import read_original

        initial_results = ("reviews/review-1.json", "reviews/review-2.json")
        self.ready(initial_results=initial_results)
        self.save_actor(A, "reviews/packet.json", initial_results[0], verdict="changes_requested",
                        findings=[dict(severity="medium", summary="Check original condition")])
        self.save_actor(B, "reviews/packet.json", initial_results[1],
                        findings=[dict(severity="low", summary="Document the accepted choice")])
        worker = finalization.Finalizer(self.repo, self.task_id, self.caller)
        registered = worker.execute()
        self.assertEqual(registered["stages"]["registration"], "succeeded", registered)
        old_ids = registered["observed_registered_receipt_ids"]
        by_reviewer = {row["reviewer_key"]: row for row in registered["registered_findings"]}
        low = by_reviewer["b"]["review_finding_id"]
        public = run_taskgov("review", "finding", "resolve", low, "--resolution", "Accepted documented choice",
                             "--repo", str(self.repo), "--db", str(self.db), "--json")
        self.assertEqual(public.returncode, 0, public.stdout or public.stderr)

        original = self.journal.read_initial_observation()
        old = original.basis
        key = (self.caller.require(), self.task_id, old["target_generation"])
        prep = PreparationRepository(self.resolution.paths.review_preparation_store(*key)).read_current()
        digest = "sha256:" + "a" * 64
        runner_basis = verification_runner_service.DelegatedRunnerBasis(old["project_id"], self.task_id,
            old["execution_id"], old["ownership_generation"], old["contract_revision"], old["target_generation"],
            old["target_value"], old["target_base_revision"], digest, digest, digest, digest)
        offer = Offer(runner_basis, self.caller.require(), old["project_path_hash"], old["project_binding_generation"],
            "reviews", 2, original.branch, "tg_verification_runner_attempt_" + "a" * 16, str(uuid4()))
        state = Progress(offer, phase="received", preparation_id=prep.preparation_id, transport="accepted",
                         receipt=str(uuid4()), finalization_outcome="review_required")
        service = delegated_verification.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(service.close)
        material = [self.db, self.journal.path, self.repo / original.packet_path,
                    *(self.repo / path for path in original.result_paths)]
        live_material = [path.read_bytes() for path in material]
        read_preparation = service._published_preparation

        def advance_after_packet_confirmation(*args, **kwargs):
            nonlocal continued_material
            found = read_preparation(*args, **kwargs)
            if continued_material is None and kwargs.get("observe_packet", True) and found == prep.preparation_id:
                self.assertIsNone(self.journal.read_observation().continuation_id)
                self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="reassess",
                    prior_receipt_id=by_reviewer["a"]["review_receipt_id"], reason="Recheck the unchanged condition")])).encode()
                continued = self.call()["handoff"]
                path = continued["review_requests"][0]["result_path"]
                self.save_actor(A, continued["packet_path"], path, verdict="changes_requested",
                                findings=[dict(severity="medium", summary="Check later condition")])
                result = worker.execute()
                self.assertEqual(result["stages"]["registration"], "succeeded", result)
                recent = result["observed_registered_receipt_ids"]
                self.assertEqual(len(recent), 1)
                self.assertTrue(set(old_ids).isdisjoint(recent))
                material.extend(self.repo / path for path in (continued["packet_path"], path))
                continued_material = [path.read_bytes() for path in material]
            return found

        continued_material = None
        with mock.patch.object(delegated_verification, "resolve", return_value=self.resolution):
            self.assertEqual(service._published_preparation(self.repo, offer, self.caller,
                require_unused=False, initial_round=True), prep.preparation_id)
            live = service._reported_reply(self.repo, self.resolution, state)["finalization"]
            self.assertEqual((live["task_status"], live["commit_observation"], live["observed_registered_receipt_ids"]),
                             (registered["task_status"], "not_attempted", old_ids), live)
            self.assertIsNotNone(live["reviews"])
            self.assertEqual([path.read_bytes() for path in material], live_material)
            first, second = (self.repo / path for path in initial_results)
            original_bytes = {path: path.read_bytes() for path in (first, second)}
            physical = {name: read_original(self.repo, original.packet_path, name) for name in initial_results}
            for (name, source), (actor, reviewer, binding) in zip(
                    physical.items(), zip((A, B), ("a", "b"), original.originals, strict=True), strict=True):
                saved = source.bound.binding
                self.assertEqual((saved.session_id, saved.original_result_digest), binding)
                self.assertEqual((saved.session_id, source.legacy_review()["reviewer"]), (actor, reviewer), name)
            for damaged, replacement in (((second,), None), ((first, second), None), ((first,), b"[]")):
                with self.subTest(damaged=[path.name for path in damaged], wrong_type=replacement is not None):
                    try:
                        for path in damaged:
                            if replacement is None:
                                path.unlink()
                            else:
                                path.write_bytes(replacement)
                        snapshot = [path.read_bytes() if path.exists() else None for path in material]
                        replay = service._reported_reply(self.repo, self.resolution, state)
                        self.assertEqual((replay["attempt_id"], replay["acknowledged_turn"], replay["parent_may_end"]),
                                         (offer.attempt_id, state.receipt, False))
                        unknown = replay["finalization"]
                        self.assertEqual((unknown["blocking_code"], unknown["registered_receipt_ids"],
                                          unknown["observed_registered_receipt_ids"], unknown["reported_receipts"],
                                          unknown["registered_findings"], unknown["reviews"]),
                                         ("finalization_registration_unknown", [], None, None, None, None))
                        self.assertEqual(unknown["stages"], live["stages"])
                        self.assertEqual((unknown["task_status"], unknown["commit_observation"]),
                                         (live["task_status"], live["commit_observation"]))
                        self.assertEqual([row["status"] for row in unknown["originals"]],
                            ["unavailable" if path in damaged else "available" for path in (first, second)])
                        self.assertEqual(tuple(row["path"] for row in unknown["originals"]), initial_results)
                        for row in unknown["originals"]:
                            self.assertNotIn("registered_receipt_id", row)
                            if row["status"] == "available":
                                saved_review = physical[row["path"]].legacy_review()
                                self.assertEqual((row["review"]["reviewer"], row["review"]["summary"]),
                                                 (saved_review["reviewer"], saved_review["summary"]))
                                self.assertNotIn("summary_ref", row["review"])
                        self.assertEqual([path.read_bytes() if path.exists() else None for path in material], snapshot)
                    finally:
                        for path in damaged:
                            path.write_bytes(original_bytes[path])
            with mock.patch.object(service, "_published_preparation", side_effect=advance_after_packet_confirmation):
                reply = service._reported_reply(self.repo, self.resolution, state)
            self.assertIsNotNone(continued_material, "The real continuation writer must advance during replay")
            report = reply["finalization"]
            self.assertEqual((reply["attempt_id"], reply["acknowledged_turn"], reply["parent_may_end"]),
                             (offer.attempt_id, state.receipt, False))
            self.assertEqual(report["observed_registered_receipt_ids"], old_ids, report)
            self.assertEqual(report["registered_receipt_ids"], old_ids)
            self.assertEqual({row["review_receipt_id"] for row in report["reported_receipts"]}, set(old_ids))
            self.assertEqual({row["review_finding_id"] for row in report["registered_findings"]},
                             {row["review_finding_id"] for row in by_reviewer.values()})
            resolved = next(row for row in report["registered_findings"] if row["review_finding_id"] == low)
            self.assertEqual((resolved["severity"], resolved["status"]), ("low", "resolved"))
            self.assertNotIn("continuation_id", report)
            self.assertIsNone(report["reviews"])
            self.assertEqual([path.read_bytes() for path in material], continued_material)
            with mock.patch.object(finalization, "reported_review_evidence", side_effect=sqlite3.OperationalError("read unavailable")):
                unavailable = service._reported_reply(self.repo, self.resolution, state)["finalization"]
            self.assertEqual(unavailable["observed_registered_receipt_ids"], old_ids)
            self.assertIsNone(unavailable["reported_receipts"])
            self.assertIsNone(unavailable["registered_findings"])
            self.assertIn("reported_reviews_and_findings", unavailable["unavailable"])
        self.assertEqual([path.read_bytes() for path in material], continued_material)

    def test_report_keeps_retained_and_reassessed_findings_through_completion_and_delivery(self):
        self.ready()
        original_a = self.save_actor(A, "reviews/packet.json", "reviews/a.json",
            verdict="changes_requested", findings=[dict(severity="medium", summary="Check the unchanged condition")])
        original_b = self.save_actor(B, "reviews/packet.json", "reviews/b.json",
            findings=[dict(severity="low", summary="Document the accepted choice")])
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
                                        generation=self.basis["target_generation"])
        first = service.execute()
        self.assertEqual(first["stages"]["registration"], "succeeded", first)
        by_reviewer = {row["reviewer_key"]: row for row in first["registered_findings"]}
        prior, retained = (by_reviewer[key]["review_receipt_id"] for key in ("a", "b"))
        expected_findings = {row["review_finding_id"] for row in by_reviewer.values()}

        def command(*args):
            result = run_taskgov(*args, "--repo", str(self.repo), "--db", str(self.db), "--json")
            self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
            return json.loads(result.stdout)["data"]

        command("review", "finding", "resolve", by_reviewer["b"]["review_finding_id"],
                "--resolution", "Accepted documented choice")
        chain = [prior]
        for number in (1, 2):
            self.args.directory = f"reviews/reassess-{number}"
            self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="reassess",
                prior_receipt_id=chain[-1], reason="Reconsider the unchanged condition")])).encode()
            continued = self.call()
            self.assertTrue(continued["ok"], continued)
            pending = service.execute(check=True)
            # A selected but unregistered successor is not applied history.
            self.assertEqual(pending["registered_findings"], [])
            handoff = continued["handoff"]
            self.save_actor(A, handoff["packet_path"], handoff["review_requests"][0]["result_path"])
            registered = service.execute()
            self.assertEqual(registered["stages"]["registration"], "succeeded", registered)
            self.assertEqual(len(registered["observed_registered_receipt_ids"]), 1)
            chain.append(registered["observed_registered_receipt_ids"][0])
            self.assertEqual({row["review_finding_id"] for row in registered["registered_findings"]}, expected_findings)
            if number == 1:
                command("review", "finding", "resolve", by_reviewer["a"]["review_finding_id"],
                    "--resolution", "Actual reviewer confirmed the unchanged condition",
                    "--reassessment-receipt", chain[-1])

        command("verification", "receipt", "add", self.task_id, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(self.basis["target_generation"]))
        completed = service.execute()
        self.assertEqual(completed["status"], "completed", completed)
        shown = command("task", "show", self.task_id)
        self.assertEqual(shown["review_evidence"]["current_findings"], [])
        with mock.patch.object(service.core, "register", side_effect=AssertionError("no replay")), \
             mock.patch.object(service.core, "complete", side_effect=AssertionError("no replay")):
            repeated = service.execute(check=True)
        self.assertEqual(repeated["registered_findings"], completed["registered_findings"])
        self.assertEqual(repeated["reported_receipts"], completed["reported_receipts"])
        self.assertEqual(len(completed["registered_findings"]), 2)
        self.assertTrue(all(row["status"] == "resolved" for row in completed["registered_findings"]))
        sources = {row["review_receipt_id"]: row for row in completed["reported_receipts"]}
        self.assertEqual(set(sources), {*chain, retained})
        self.assertEqual(sources[retained]["roles"], ["retained"])
        self.assertEqual(sources[chain[-1]]["roles"], ["registered"])
        self.assertTrue(all(row["review_details"] == dict(status="not_recorded", provenance_version=1,
            checks=None, limitations=None) for row in sources.values()))
        for predecessor, successor in zip(chain, chain[1:]):
            self.assertEqual(sources[predecessor]["roles"], ["reassessment_source"])
            self.assertEqual(sources[predecessor]["successor_receipt_ids"], [successor])
        self.assertEqual(completed["observed_registered_receipt_ids"], [chain[-1]])
        self.assertEqual((self.repo / "reviews/a.json").read_bytes(), original_a)
        self.assertEqual((self.repo / "reviews/b.json").read_bytes(), original_b)
        self.assertIn("summary_ref", completed["originals"][0]["review"])
        from tests.test_review_wait_managed import ManagedHostTests, OTHER
        host = ManagedHostTests().host()
        host.task_id = self.task_id
        host.set_finalization_result(OTHER, completed)
        delivered = json.loads(host._direct_prompt(OTHER).splitlines()[2])
        self.assertEqual({key: value for key, value in delivered.items() if key != "delivery"}, completed)

        with mock.patch.object(finalization, "reported_review_evidence", side_effect=ValueError("unreadable")):
            unavailable = service.execute(check=True)
        self.assertEqual(unavailable["observed_registered_receipt_ids"], [chain[-1]])
        self.assertIsNone(unavailable["registered_findings"])
        self.assertIsNone(unavailable["reported_receipts"])
        self.assertIn("reported_reviews_and_findings", unavailable["unavailable"])
        with mock.patch.object(service.core, "read", side_effect=ValueError("unreadable")):
            unavailable = service.execute(check=True)
        self.assertIsNone(unavailable["observed_registered_receipt_ids"])
        self.assertIsNone(unavailable["registered_findings"])
        self.assertIsNone(unavailable["recorded_work"])
        with mock.patch.object(finalization, "registered_originals", return_value=()):
            unavailable = service.execute(check=True)
        self.assertIsNone(unavailable["observed_registered_receipt_ids"])
        self.assertIsNone(unavailable["registered_findings"])
        self.assertIn("registered_reviews_and_findings", unavailable["unavailable"])

        from task_governance_tool.review_finalization_repository import reported_review_evidence, RepositoryError
        current = self.journal.read()
        for changed in (
            replace(current, basis={**current.basis, "task_id": "tg_task_ffffffffffffffff"}),
            replace(current, basis={**current.basis, "target_generation": self.basis["target_generation"] + 1}),
            replace(current, retained_receipt_ids=("tg_review_receipt_ffffffffffffffff",)),
        ):
            with self.subTest(basis=changed.basis, retained=changed.retained_receipt_ids), self.assertRaises(RepositoryError):
                reported_review_evidence(self.target, changed, [chain[-1]])

    def test_report_validates_complete_history_across_finding_batch_limit(self):
        self.ready()
        findings = [dict(severity="low", summary=f"Recorded condition {index}") for index in range(64)]
        self.save_actor(A, "reviews/packet.json", "reviews/a.json", findings=findings)
        self.save_actor(B, "reviews/packet.json", "reviews/b.json")
        service = finalization.Finalizer(self.repo, self.task_id, self.caller,
                                        generation=self.basis["target_generation"])
        report = service.execute()
        prior = next(row["review_receipt_id"] for row in report["reviews"]["current_receipts"]
                     if row["reviewer_key"] == "a")
        for number in range(1, 7):
            self.args.directory = f"reviews/many-findings-{number}"
            self.raw = json.dumps(dict(version=1, reviewers=[dict(session_id=A, action="reassess",
                prior_receipt_id=prior, reason="Reconsider the unchanged recorded conditions")])).encode()
            continued = self.call()
            self.assertTrue(continued["ok"], continued)
            handoff = continued["handoff"]
            self.save_actor(A, handoff["packet_path"], handoff["review_requests"][0]["result_path"], findings=findings)
            report = service.execute()
            self.assertEqual(report["stages"]["registration"], "succeeded", report)
            self.assertIsNotNone(report["registered_findings"], report["unavailable"])
            self.assertEqual(len(report["registered_findings"]), 64 * (number + 1))
            prior = report["observed_registered_receipt_ids"][0]
        expected = {row["review_finding_id"] for row in service.core.read(self.task_id)["review_evidence"]["current_findings"]}
        self.assertEqual(len(expected), 448)
        with mock.patch.object(service.core, "register", side_effect=AssertionError("no replay")):
            checked = service.execute(check=True)
        self.assertEqual({row["review_finding_id"] for row in checked["registered_findings"]}, expected)
        self.assertEqual(len(checked["reported_receipts"]), 8)
        self.assertEqual(checked["registered_findings"], report["registered_findings"])

        from task_governance_tool import evidence_validation_repository as validation
        validate = validation.validate_selected_task_receipt_evidence
        finding_batches = []
        def fail_later_batch(*args, **kwargs):
            if kwargs["review_finding_ids"]:
                finding_batches.append(kwargs["review_finding_ids"])
                if len(finding_batches) == 2:
                    raise ValueError("Unavailable later batch")
            return validate(*args, **kwargs)
        from task_governance_tool.review_finalization_repository import reported_review_evidence
        with mock.patch.object(validation, "validate_selected_task_receipt_evidence", side_effect=fail_later_batch):
            with self.assertRaisesRegex(ValueError, "Unavailable later batch"):
                reported_review_evidence(self.target, self.journal.read(), [prior])
        self.assertEqual([len(batch) for batch in finding_batches], [400, 48])


if __name__ == "__main__":
    unittest.main()
