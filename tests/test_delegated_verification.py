"""Recovery, worker ownership and one-shot delivery on physical operational journals."""

from concurrent.futures import Future
from contextlib import closing, contextmanager
from dataclasses import replace
from itertools import chain, repeat
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from tests import m14_test_support  # Bootstrap the same source package as the other Runner tests.
from tests.test_m242_runner_service import git
from task_governance_tool import delegated_verification as service
from task_governance_tool import verification_entry as entry
from task_governance_tool.delegated_verification_repository import DelegationRepository, Offer
from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool.state_resolver import canonical_state_paths
from task_governance_tool.verification_runner_service import DelegatedRunnerBasis, DelegatedRunnerObservation


class VerificationEntryHistoryTests(TestCase):
    def setUp(self):
        self.parent, self.turn = str(uuid4()), str(uuid4())
        self.repo = Path.cwd()
        self.call = "call_expected"
        self.command = dict(id=self.call, type="commandExecution", cwd=str(self.repo),
                            exitCode=0, status="completed")
        self.other = dict(id="other_command", type="commandExecution")
        self.reader = entry._EntryReader(metadata={"threadId": self.parent}, codex_home=self.repo,
            confirmed_timezone="UTC", timezone_source="host_os", command=["fixture"], cwd=self.repo,
            timeout_seconds=10, timezone_reader=None)
        exchange = mock.patch.object(self.reader, "_json_call")
        self.exchange = exchange.start()
        self.addCleanup(exchange.stop)

    def first(self, items, *, cursor=None, thread=None, turn=None, status="inProgress", active="active"):
        result = dict(schemaVersion=1, thread=dict(id=thread or self.parent, kind="codex", hostId="local",
                                                  status=dict(type=active)),
                      page=dict(order="newest_first", limit=1, nextCursor="older-turn", hasMore=True),
                      turns=[dict(id=turn or self.turn, status=status, error=None, startedAt=1,
                                  completedAt=None, durationMs=None, items=items)])
        if cursor is not None:
            result["turns"][0]["nextItemCursor"] = cursor
        return result

    def more(self, items, *, cursor=None, **different_identity):
        return dict(dict(threadId=self.parent, turnId=self.turn, items=items, nextItemCursor=cursor),
                    **different_identity)

    def observe(self):
        return self.reader.observe_command(self.repo, self.turn, self.call)

    def test_short_and_paginated_first_match_need_only_one_read(self):
        for first in (self.first([self.command]), self.first([self.command], cursor="older-items")):
            with self.subTest(paginated="nextItemCursor" in first["turns"][0]):
                self.exchange.reset_mock()
                self.exchange.side_effect = [first]
                self.assertEqual(self.observe(), ChildTurn(self.parent, self.turn, "inProgress", "active"))
                self.exchange.assert_called_once()

    def test_configured_model_metadata_preserves_exact_command_authority_checks(self):
        first = self.first([self.command])
        first["thread"].update(model="gpt-6.1-sol", reasoningEffort="high")
        self.exchange.return_value = first
        self.assertEqual(self.observe(), ChildTurn(self.parent, self.turn, "inProgress", "active"))
        for change, expected in ((dict(id=str(uuid4())), "invalid_host_response"),
                                 (dict(status=dict(type="idle")), "caller_mismatch")):
            changed = {**first, "thread": {**first["thread"], **change}}
            self.exchange.return_value = changed
            with self.assertRaisesRegex(entry.HostAdapterError, expected):
                self.observe()
        first["turns"][0]["items"][0] = {**self.command, "exitCode": 1}
        self.exchange.return_value = first
        with self.assertRaisesRegex(entry.HostAdapterError, "shell_call_unconfirmed"):
            self.observe()

    def test_continues_only_with_item_cursors_then_checks_current_turn(self):
        self.exchange.side_effect = [self.first([self.other], cursor="item-page-2"),
            self.more([self.other], cursor="item-page-3"), self.more([self.command], cursor="unused-item-page"),
            self.first([self.other], cursor="new-cursor")]
        self.assertEqual(self.observe(), ChildTurn(self.parent, self.turn, "inProgress", "active"))
        self.assertEqual([call.args[0] for call in self.exchange.call_args_list], ["read_thread"] * 4)
        common = dict(threadId=self.parent, hostId="local", includeOutputs=False, maxOutputCharsPerItem=1)
        self.assertEqual([call.args[1] for call in self.exchange.call_args_list], [
            dict(common, turnLimit=1, itemLimit=32), dict(common, itemCursor="item-page-2", itemLimit=32),
            dict(common, itemCursor="item-page-3", itemLimit=32), dict(common, turnLimit=1, itemLimit=1)])
        self.assertTrue(all(0 < call.kwargs["timeout"] <= 10 for call in self.exchange.call_args_list))

    def test_refuses_wrong_parent_turn_or_command_and_insufficient_history(self):
        pages = [
            ([self.first([self.command], thread=str(uuid4()))], "invalid_host_response"),
            ([self.first([self.command], turn=str(uuid4()))], "caller_mismatch"),
            ([self.first([self.command], status="completed")], "caller_mismatch"),
            ([self.first([self.command], active="idle")], "caller_mismatch"),
            ([self.first([self.other])], "shell_call_unconfirmed"),
            ([self.first([self.command, self.command])], "shell_call_unconfirmed"),
        ]
        for change in (dict(cwd=str(self.repo / "other")), dict(exitCode=1), dict(exitCode=False),
                       dict(status="inProgress"), dict(type="mcpToolCall")):
            pages.append(([self.first([{**self.command, **change}], cursor="item-page-2")], "shell_call_unconfirmed"))
        first = self.first([self.other], cursor="item-page-2")
        for change in (dict(threadId=str(uuid4())), dict(turnId=str(uuid4()))):
            pages.append(([first, self.more([self.command], **change)], "caller_mismatch"))
        for current in (self.first([self.other], turn=str(uuid4())), self.first([self.other], active="idle")):
            pages.append(([first, self.more([self.command]), current], "caller_mismatch"))
        for responses, code in pages:
            with self.subTest(code=code, case=pages.index((responses, code))):
                self.exchange.reset_mock()
                self.exchange.side_effect = responses
                with self.assertRaisesRegex(entry.HostAdapterError, code):
                    self.observe()
                self.assertEqual(self.exchange.call_count, len(responses))

    def test_refuses_invalid_or_cyclic_continuations_without_accepting_match(self):
        first = self.first([self.other], cursor="item-page-2")
        no_cursor = self.more([self.command])
        del no_cursor["nextItemCursor"]
        for responses in ([self.first([self.command], cursor="\n")],
                          [first, self.more([self.command], cursor="item-page-2")],
                          [first, self.more([], cursor="item-page-3")],
                          [first, self.more([self.command] * 33)], [first, no_cursor]):
            with self.subTest(pages=len(responses)):
                self.exchange.reset_mock()
                self.exchange.side_effect = responses
                with self.assertRaisesRegex(entry.HostAdapterError, "invalid_host_response"):
                    self.observe()
                self.assertEqual(self.exchange.call_count, len(responses))

    def test_lookup_keeps_page_and_time_bounds(self):
        self.exchange.side_effect = [self.first([self.other], cursor="item-page-2"), *(
            self.more([self.other], cursor=f"item-page-{number}") for number in range(3, 18))]
        with self.assertRaisesRegex(entry.HostAdapterError, "shell_call_unconfirmed"):
            self.observe()
        self.assertEqual(self.exchange.call_count, 16)
        self.exchange.reset_mock()
        self.exchange.side_effect = [self.first([self.other], cursor="item-page-2")]
        with mock.patch.object(entry.time, "monotonic", side_effect=[0, 1, 10]):
            with self.assertRaisesRegex(entry.HostAdapterError, "shell_call_unconfirmed"):
                self.observe()
        self.exchange.assert_called_once()


class RecoveryPolicyTests(TestCase):
    def setUp(self):
        from task_governance_tool.review_answer_hook_setup import setup_verification_entry_hook

        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve()
        self.skill = self.repo / "skill"
        self.choices = self.skill / entry.CHOICES_PATH
        self.choices.parent.mkdir(parents=True)
        self.choices.write_text(json.dumps({"schema_version": 1, "choices": {
            "automatic_finalization": True, "review_wait": True, "review_answer_collection": True}}), encoding="utf-8")
        self.config = self.repo / ".codex" / "config.toml"
        self.config.parent.mkdir()
        self.config.write_text('[mcp_servers.taskgov_review_wait]\ncommand="fixture"\n', encoding="utf-8")
        setup_verification_entry_hook(self.repo, enabled=True, read_only=False)
        self.hooks = self.config.with_name("hooks.json")

    @staticmethod
    def replace_file(path, raw):
        candidate = path.with_suffix(".next")
        candidate.write_bytes(raw)
        candidate.replace(path)

    def observe(self, expected=None):
        return entry._observe_recovery_policy(self.repo, self.skill, expected)

    def test_same_content_atomic_replacements_reobserve_once(self):
        from task_governance_tool import setup_feature_config, usage_hook_setup
        from task_governance_tool.review_finalization_git import retry_recovery_observation

        for source in (self.choices, self.config, self.hooks):
            with self.subTest(source=source.name):
                raw = source.read_bytes()
                digests = None
                observations = []

                def check():
                    nonlocal digests
                    confirm, digests = self.observe(digests)
                    if not observations:
                        self.replace_file(source, raw)
                    observations.append(digests)
                    confirm()
                    confirm()

                with (mock.patch.object(setup_feature_config, "read_physical_file_bounded",
                                        wraps=setup_feature_config.read_physical_file_bounded) as choices,
                      mock.patch.object(usage_hook_setup, "read_physical_file_bounded",
                                        wraps=usage_hook_setup.read_physical_file_bounded) as hooks):
                    retry_recovery_observation(check)
                    self.assertEqual(choices.call_count, 2)
                    self.assertEqual(hooks.call_count, 4)
                self.assertEqual(observations, [digests, digests])

    def test_changed_configuration_and_withdrawal_do_not_reuse_policy(self):
        from task_governance_tool.review_finalization_git import RecoveryTargetRecheck

        for source, raw in ((self.choices, self.choices.read_bytes().replace(b'"review_answer_collection": true',
                                                                           b'"review_answer_collection": false')),
                            (self.config, self.config.read_bytes() + b"# changed file\n"),
                            (self.hooks, b'{"hooks":{}}')):
            with self.subTest(source=source.name):
                before = source.read_bytes()
                self.assertNotEqual(raw, before)
                confirm, digests = self.observe()
                self.replace_file(source, raw)
                try:
                    with self.assertRaises(RecoveryTargetRecheck):
                        confirm()
                    with self.assertRaises(entry.files.HandoffError):
                        self.observe(digests)
                finally:
                    self.replace_file(source, before)

    def test_mapped_configuration_change_does_not_reuse_recovery_policy(self):
        if os.name != "nt":
            self.skipTest("requires Windows mapped-write observation")
        import mmap
        from task_governance_tool.physical_read_guards import observe_path_identity
        from task_governance_tool.review_finalization_git import RecoveryTargetRecheck

        confirm, digests = self.observe()
        confirm()
        raw = self.config.read_bytes()
        updated = raw.replace(b"fixture", b"fixturz")
        self.assertNotEqual(updated, raw)
        identity = observe_path_identity(self.config)
        with self.config.open("r+b") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_WRITE) as view:
            view[:] = updated
            view.flush()
        self.assertEqual(self.config.read_bytes(), updated)
        self.assertEqual(observe_path_identity(self.config), identity)
        with self.assertRaises(RecoveryTargetRecheck):
            confirm()
        with self.assertRaises(entry.files.HandoffError):
            self.observe(digests)


class DelegatedVerificationTests(TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.paths = canonical_state_paths(self.repo / "skill", repo=self.repo)
        self.paths.review_wait_root.mkdir(parents=True)
        self.parent, self.turn = str(uuid4()), str(uuid4())
        self.caller = CallerIdentity(self.parent)
        digest = "sha256:" + "a" * 64
        self.basis = DelegatedRunnerBasis("project", "tg_task_" + "3" * 16, "tg_execution_" + "4" * 16,
            1, 1, 1, digest, "a" * 40, digest, digest, digest, digest)
        self.offer = Offer(self.basis, self.parent, "a" * 64, 1, "reviews/g1", 2,
            "refs/heads/work", "tg_verification_runner_attempt_" + "7" * 16, str(uuid4()))
        self.journal = service._journal(self.paths, self.parent, self.basis.task_id, 1)
        self.journal.create_offer(self.offer)
        self.binding = "sha256:" + "b" * 64
        self.service = service.DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)
        self.addCleanup(self.service.close)
        self.host = mock.Mock(parent_thread_id=self.parent)
        self.host.read_parent.return_value = ChildTurn(self.parent, self.turn, "completed", "idle")
        self.host.send_direct_probe.return_value = "accepted"
        self.host.prepare_finalization.return_value = ()
        self.host.observe_receipt.return_value = str(uuid4())
        self.target = SimpleNamespace(project=SimpleNamespace(project_id=self.basis.project_id),
            binding_path_hash=self.offer.project_path_hash, binding_generation=1, canonical_fixed=False)
        self.scope = SimpleNamespace(paths=self.paths, target=self.target)

    def accepted(self):
        claiming = self.journal.advance(self.journal.read(), "claim", self.turn)
        return self.journal.advance(claiming, "accepted", self.binding)

    def test_explicit_rereview_rechecks_predecessor_registration_before_runner_intent(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization import FinalizationError
        grant = WorkerReviewGrant("fixture", "high")
        old = replace(self.offer, directory="reviews/first", auto_finalize=True,
                      worker_review=grant, commit_message="Review change")
        task = "tg_task_" + "6" * 16
        old = replace(old, basis=replace(old.basis, task_id=task))
        prior = service._journal(self.paths, self.parent, task, 1)
        prior.create_offer(old)
        current = prior.read()
        for event, value in (("claim", self.turn), ("accepted", self.binding), ("publish", self.binding),
                ("ready", "tg_review_preparation_" + "e" * 16), ("review_results", "ok,ok"),
                ("finalization_result", "review_required"), ("dispatch", str(uuid4())), ("sent", "unknown")):
            current = prior.advance(current, event, value)
        fresh = replace(old, basis=replace(old.basis, target_generation=2), directory="reviews/second",
                        rereview_of_generation=1, attempt_id="tg_verification_runner_attempt_" + "c" * 16)
        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
            service._require_rereview(self.repo, self.scope, fresh)
        prior.advance(current, "received", str(uuid4()))
        for changed_field, value in (("target_value", "sha256:" + "b" * 64),
                                     ("execution_id", "tg_execution_" + "a" * 16)):
            changed = replace(fresh, basis=replace(fresh.basis, **{changed_field: value}))
            with self.subTest(changed_field=changed_field), self.assertRaisesRegex(
                    service.files.HandoffError, "review_target_mismatch"):
                service._require_rereview(self.repo, self.scope, changed)
        current = service._journal(self.paths, self.parent, task, 2)
        current.create_offer(fresh)
        record = SimpleNamespace(basis=old.handoff_basis(), commit="not_started", completion="not_started",
            candidate=None, reviewer_blocker=None, branch=old.branch, commit_message=old.commit_message,
            continuation_id=None)
        effects = []
        def run_locked(*unused, claim_admission, require_admission, **options):
            claim_admission()
            require_admission()
            effects.append("intent")
        with mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers, \
                mock.patch.object(service, "_rereview_continuations", return_value=()), \
                mock.patch.object(self.service, "_handoff_enabled", return_value=True), \
                mock.patch.object(service.git, "matching_snapshot"), mock.patch.object(service.git, "require_no_pending_merge"), \
                mock.patch.object(service, "require_offer_subject"), \
                mock.patch.object(service.runner, "run_delegated_verification", side_effect=run_locked) as runner, \
                mock.patch.object(self.service, "_reconcile", return_value=None) as reconcile:
            finalizer = finalizers.return_value
            finalizer.journal.read.return_value = record
            service._require_rereview(self.repo, self.scope, fresh)
            finalizer._require_registration.assert_called_once_with(record)
            finalizer._require_registration.reset_mock()
            # An operational registration with no matching native round is
            # still unresolved even when the initial notification settled.
            continuation = SimpleNamespace(**{
                **vars(record), "continuation_id": "tg_review_continuation_" + "b" * 16,
                "registration": "succeeded"})
            finalizer.journal.read.return_value = continuation
            before = current.read()
            with self.assertRaisesRegex(service.files.HandoffError, "review_continuation_conflict"):
                service._require_rereview(self.repo, self.scope, fresh)
            self.assertEqual(current.read(), before)
            finalizer._require_registration.assert_not_called()
            finalizer.journal.read.return_value = record
            finalizer._require_registration.side_effect = FinalizationError("finalization_registration_incomplete")
            with self.assertRaisesRegex(service.files.HandoffError, "finalization_registration_incomplete"):
                service._require_rereview(self.repo, self.scope, fresh)
            finalizer._require_registration.reset_mock(side_effect=True)
            finalizer.journal.read.return_value = continuation
            admission = Future()
            self.service._work_owned(self.repo, self.scope, current, self.host, self.turn, admission)
            runner.assert_called_once()
            self.assertEqual(effects, [])
            self.assertFalse(admission.done())
            self.assertEqual(current.read().phase, "claiming")
            finalizer._require_registration.assert_not_called()
            self.assertEqual(reconcile.call_args.kwargs["prelaunch_refusal"], "handoff_unavailable")

    def test_explicit_rereview_requires_the_bound_recovery_to_settle(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant

        self.journal.path.unlink()
        original = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant("fixture", "high"),
                           commit_message="Review unchanged target")
        self.journal.create_offer(original)
        accepted = self.accepted()
        publishing = self.journal.advance(accepted, "publish", accepted.binding)
        saved = self.journal.advance(publishing, "failed", "handoff_unavailable")
        preparation_id = "tg_review_preparation_" + "e" * 16
        recovery = service._recovered_journal(self.paths, original)
        recovery.create_recovered_review(saved, preparation_id)
        current = recovery.advance(recovery.read(), "review_results", "ok,ok")
        current = recovery.advance(current, "finalization_result", "review_required")
        current = recovery.advance(current, "dispatch", str(uuid4()))
        current = recovery.advance(current, "sent", "unknown")
        fresh = replace(original, basis=replace(original.basis, target_generation=2), directory="reviews/new",
                        rereview_of_generation=1, attempt_id="tg_verification_runner_attempt_" + "c" * 16)
        with mock.patch.object(self.service.__class__, "_published_preparation", return_value=preparation_id) as published:
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service._require_rereview(self.repo, self.scope, fresh)
            recovery.advance(current, "received", str(uuid4()))
            with (mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers,
                    mock.patch.object(service, "_rereview_continuations", return_value=())):
                finalizer = finalizers.return_value
                record = SimpleNamespace(basis=original.handoff_basis(), commit="not_started", completion="not_started",
                    candidate=None, reviewer_blocker=None, branch=original.branch, commit_message=original.commit_message,
                    continuation_id=None)
                finalizer.journal.read.return_value = record
                service._require_rereview(self.repo, self.scope, fresh)
                finalizer._require_registration.assert_called_once_with(record)
                dispatch = self.journal.advance(saved, "dispatch", self.turn)
                for pending in (dispatch, self.journal.advance(dispatch, "sent", "accepted")):
                    with (self.subTest(phase=pending.phase),
                            mock.patch.object(DelegationRepository, "read_observation",
                                autospec=True, side_effect=lambda store: pending if store.path == self.journal.path
                                                                  else store.read()),
                            self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch")):
                        service._require_rereview(self.repo, self.scope, fresh)
                sent = self.journal.read()
                with mock.patch.object(DelegationRepository, "read_observation", autospec=True,
                        side_effect=lambda store: replace(sent, transport="unknown") if store.path == self.journal.path
                                                   else store.read()):
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        service._require_rereview(self.repo, self.scope, fresh)
                settled = self.journal.advance(sent, "received", str(uuid4()))
                self.assertEqual(service._require_rereview(self.repo, self.scope, fresh).finalization, record)
                published.return_value = "tg_review_preparation_" + "a" * 16
                with self.assertRaisesRegex(service.files.HandoffError, "review_continuation_conflict"):
                    service._require_rereview(self.repo, self.scope, fresh)
        self.assertEqual(self.journal.read(), settled)

    def test_late_answers_need_received_notice_terminal_reviewers_and_exact_registration(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization import FinalizationError

        old = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant(), commit_message="Review")
        journal = DelegationRepository(self.journal.path.with_name("late.sqlite"))
        journal.create_offer(old)
        progress = journal.read()
        prep = "tg_review_preparation_" + "e" * 16
        for event, value in (("claim", self.turn), ("accepted", self.binding), ("publish", self.binding),
                ("ready", prep), ("review_results", "collection_pending,ok"), ("dispatch", self.turn), ("sent", "unknown")):
            progress = journal.advance(progress, event, value)
        pending = journal.advance(progress, "review_settled", "ok,ok")
        settled = journal.advance(pending, "received", str(uuid4()))
        self.assertIsNone(settled.finalization_outcome)
        fresh = replace(old, basis=replace(old.basis, target_generation=2), rereview_of_generation=1,
                        directory="reviews/second")
        actors = (str(uuid4()), str(uuid4()))
        record = SimpleNamespace(basis=old.handoff_basis(), commit="not_started", completion="not_started", candidate=None,
            reviewer_blocker=None, branch=old.branch, commit_message=old.commit_message, continuation_id=None,
            originals=tuple((actor, "a" * 64) for actor in actors),
            reviewer_observations=tuple((actor, str(uuid4()), "completed") for actor in actors))
        with (mock.patch.object(service, "_previous_offer_state", return_value=pending) as prior,
              mock.patch.object(service, "_rereview_continuations", return_value=()),
              mock.patch.object(self.service.__class__, "_published_preparation", return_value=prep) as preparation,
              mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers):
            finalizer = finalizers.return_value
            finalizer.journal.read.return_value = record
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service._require_rereview(self.repo, self.scope, fresh)
            finalizer._require_registration.assert_not_called()
            prior.return_value = settled
            self.assertEqual(service._require_rereview(self.repo, self.scope, fresh).finalization, record)
            finalizer._matched_state.assert_called_once_with(record)
            finalizer._require_registration.assert_called_once_with(record)
            finalizer._require_registration.side_effect = FinalizationError("finalization_registration_incomplete")
            with self.assertRaisesRegex(service.files.HandoffError, "finalization_registration_incomplete"):
                service._require_rereview(self.repo, self.scope, fresh)
            finalizer._require_registration.side_effect = None
            changed = record.reviewer_observations
            record.reviewer_observations = (changed[0],)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service._require_rereview(self.repo, self.scope, fresh)
            record.reviewer_observations = changed
            preparation.return_value = None
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service._require_rereview(self.repo, self.scope, fresh)
        self.assertEqual(journal.read(), settled)

    def test_original_report_authority_is_independent_of_live_target_generation(self):
        from task_governance_tool.review_finalization import FinalizationError, Finalizer
        from task_governance_tool.task_ownership import OwnershipBasis

        basis = self.offer.handoff_basis()
        owner = dict(owner_session_id=self.parent, completion_session_id=None, state="owned",
                     execution_id=basis["execution_id"], generation=basis["ownership_generation"])
        ordinary = dict(task_id=basis["task_id"], project_id=basis["project_id"], status="in_progress",
                        current_contract_revision=basis["contract_revision"], ownership=owner,
                        **{"review_" + k: v for k, v in basis.items() if k.startswith("target_")})
        finalizer = object.__new__(Finalizer)
        finalizer.repo = self.repo
        finalizer.resolution = self.scope
        finalizer.caller = self.caller
        finalizer.task_id = basis["task_id"]
        finalizer.core = SimpleNamespace(original_report_basis=mock.Mock())

        def observe(task):
            finalizer.core.original_report_basis.return_value = (task, OwnershipBasis(
                task["project_id"], task["task_id"], task["status"], **task["ownership"]))

        observe(ordinary)
        self.assertEqual(finalizer.require_original_report_authority(basis, None), 1)
        newer = {**ordinary, "review_target_generation": 2, "review_target_value": "sha256:" + "d" * 64}
        observe(newer)
        self.assertEqual(finalizer.require_original_report_authority(basis, None), 2)
        for name, qualities in (
                ("paused", {"status": "paused", "ownership": {**owner, "state": "none", "owner_session_id": None}}),
                ("resumed", {"ownership": {**owner, "generation": owner["generation"] + 2}}),
                ("new owner", {"ownership": {**owner, "owner_session_id": str(uuid4())}}),
                ("new execution", {"ownership": {**owner, "execution_id": "tg_execution_" + "c" * 16}})):
            with self.subTest(name=name), self.assertRaisesRegex(FinalizationError, "task_ownership_changed"):
                observe({**newer, **qualities})
                finalizer.require_original_report_authority(basis, None)
        pending_owner = {**owner, "state": "completion_only", "owner_session_id": None, "completion_session_id": self.parent}
        observe({**newer, "status": "review_pending", "ownership": pending_owner})
        self.assertEqual(finalizer.require_original_report_authority(basis, None), 2)
        commit = "f" * 40
        finished = SimpleNamespace(basis=basis, branch=self.offer.branch, completion="succeeded", commit="succeeded",
                                   candidate=commit, published_commit=commit)
        finished_task = {**ordinary, "status": "done", "completion_evidence_kind": "git_commit",
            "completion_evidence_revision": commit, "ownership": {**owner, "state": "none", "owner_session_id": None,
                "generation": owner["generation"] + 1}}
        observe(finished_task)
        with mock.patch.object(service.git, "published", return_value=True) as published:
            self.assertEqual(finalizer.require_original_report_authority(basis, finished), 1)
            published.assert_called_once_with(self.repo, candidate=commit, base=basis["target_base_revision"],
                                              fingerprint=basis["target_value"], expected_branch=self.offer.branch)
            published.return_value = False
            with self.assertRaisesRegex(FinalizationError, "review_target_mismatch"):
                finalizer.require_original_report_authority(basis, finished)
        with self.assertRaisesRegex(FinalizationError, "task_ownership_changed"):
            finalizer.require_original_report_authority(basis, None)
        finalizer.caller = CallerIdentity(str(uuid4()))
        with self.assertRaisesRegex(FinalizationError, "review_target_mismatch"):
            finalizer.require_original_report_authority(basis, finished)

    def test_original_reply_verifies_initial_ids_after_continuation_or_successor(self):
        from task_governance_tool.delegated_verification_repository import Progress, WorkerReviewGrant
        from task_governance_tool.review_finalization import FinalizationError

        orig = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant(), commit_message="Review")
        receipt = "tg_review_receipt_" + "a" * 16
        prep = "tg_review_preparation_" + "b" * 16
        state = Progress(orig, phase="received", preparation_id=prep, transport="accepted", receipt=str(uuid4()),
                         finalization_outcome="review_required")
        initial = SimpleNamespace(basis=orig.handoff_basis(), continuation_id=None, reviewer_observations=(),
            reviewer_blocker=None, registration="succeeded", commit="not_started", completion="not_started",
            receipt_ids=(receipt,), candidate=None)
        source = [{"path": "reviews/g1/review-1.json", "status": "available"}]
        with (mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers,
              mock.patch("task_governance_tool.review_answer_finalization._prepared_originals",
                         return_value=(SimpleNamespace(version=1), source, [object()])) as originals,
              mock.patch.object(self.service.__class__, "_published_preparation", return_value=prep),
              mock.patch.object(self.service, "_finalization_report") as live):
            finalizer = finalizers.return_value
            finalizer.journal.read_initial_observation.return_value = initial
            finalizer._originals.return_value = source
            for generation, continuation in ((1, "tg_review_continuation_" + "c" * 16), (2, None)):
                with self.subTest(generation=generation):
                    finalizer.journal.read_observation.return_value = SimpleNamespace(continuation_id=continuation)
                    finalizer.require_original_report_authority.return_value = generation
                    finalizer._require_registration.side_effect = None
                    reply = self.service._reported_reply(self.repo, self.scope, state)
                    self.assertEqual((reply["attempt_id"], reply["acknowledged_turn"], reply["parent_may_end"]),
                                     (orig.attempt_id, state.receipt, False))
                    self.assertEqual(reply["finalization"]["registered_receipt_ids"], [receipt])
                    self.assertEqual(reply["finalization"]["observed_registered_receipt_ids"], [receipt])
                    originals.assert_called_with(finalizer, initial, historical=True)
                    finalizer._require_registration.assert_called_with(initial, source)
                    finalizer._require_registration.side_effect = FinalizationError("finalization_registration_incomplete")
                    unknown = self.service._reported_reply(self.repo, self.scope, state)
                    self.assertEqual(unknown["attempt_id"], orig.attempt_id)
                    self.assertEqual(unknown["finalization"]["blocking_code"], "finalization_registration_unknown")
                    self.assertEqual(unknown["finalization"]["registered_receipt_ids"], [])
                    self.assertIsNone(unknown["finalization"]["observed_registered_receipt_ids"])
            originals.reset_mock()
            finalizer.require_original_report_authority.side_effect = FinalizationError("task_ownership_changed")
            denied = self.service._reported_reply(self.repo, self.scope, state)
            self.assertEqual((denied["reason"], denied["parent_may_end"]), ("task_ownership_changed", False))
            self.assertNotIn("finalization", denied)
            originals.assert_not_called()
            live.assert_not_called()

    def test_same_generation_shell_replay_checks_live_owner_and_git_for_received_offers(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.git_snapshot import capture_git_snapshot
        from task_governance_tool.review_finalization import FinalizationError, Finalizer
        from task_governance_tool.task_ownership import OwnershipBasis

        git(self.repo, "init", "--quiet", "-b", "work")
        material = self.repo / "source.py"
        material.write_bytes(b"value = 1\n")
        git(self.repo, "add", "source.py")
        def commit(message):
            git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "--quiet", "-m", message)

        commit("Fixture base")
        reviewed = b"value = 2\n"
        material.write_bytes(reviewed)
        git(self.repo, "add", "source.py")
        snapshot = capture_git_snapshot(self.repo)
        offer = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant(), commit_message="Review",
                        basis=replace(self.offer.basis, target_value=snapshot.fingerprint,
                                      target_base_revision=snapshot.base_revision))
        prep = "tg_review_preparation_" + "b" * 16
        explicit = replace(offer, basis=replace(offer.basis, target_generation=2), rereview_of_generation=1)
        continuation = "tg_review_continuation_" + "a" * 16
        with (self.offer_preparation(mock_git=False) as (parser, capture),
              mock.patch.object(service, "require_offer_subject"),
              mock.patch.object(service, "_read_delegated_task") as task_read,
              mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers):
            finalizer = finalizers.return_value
            finalizer.repo, finalizer.resolution, finalizer.caller = self.repo, self.scope, self.caller
            finalizer.task_id = self.basis.task_id
            finalizer.require_original_report_authority.side_effect = lambda *args, **kwargs: (
                Finalizer.require_original_report_authority(finalizer, *args, **kwargs))
            for occurrence, round_id in ((offer, None), (offer, continuation), (explicit, None), (explicit, continuation)):
                with self.subTest(generation=occurrence.basis.target_generation, continuation=round_id):
                    basis = occurrence.handoff_basis()
                    row = dict(task_id=basis["task_id"], project_id=basis["project_id"], status="in_progress",
                               current_contract_revision=basis["contract_revision"],
                               **{"review_" + k: v for k, v in basis.items() if k.startswith("target_")})
                    owner = OwnershipBasis(basis["project_id"], basis["task_id"], "in_progress",
                                           basis["execution_id"], basis["ownership_generation"], "owned", self.parent, None)
                    finalizer.core.original_report_basis.return_value = row, owner
                    task_read.return_value = row
                    journal = service._journal(self.paths, self.parent, basis["task_id"], basis["target_generation"])
                    if journal.path.exists():
                        journal.path.unlink()
                    journal.create_offer(occurrence)
                    state = journal.read()
                    for phase, value in (("claim", self.turn), ("accepted", self.binding), ("publish", self.binding), ("ready", prep)):
                        state = journal.advance(state, phase, value)
                    state = journal.advance(state, "review_results", "ok,ok" if occurrence is offer else "collection_pending,ok")
                    if occurrence is offer:
                        state = journal.advance(state, "finalization_result", "review_required")
                    state = journal.advance(state, "dispatch", str(uuid4()))
                    state = journal.advance(state, "sent", "accepted")
                    state = journal.advance(state, "received", str(uuid4()))
                    if occurrence is explicit:
                        state = journal.advance(state, "review_settled", "ok,ok")
                        self.assertTrue(service._settled_attention(state))
                        self.assertFalse(state.auto_finalizing)
                    intent = SimpleNamespace(basis=basis, branch=occurrence.branch, continuation_id=round_id,
                                             candidate=None, commit="not_started", completion="not_started",
                                             registration="succeeded", manual_commit=None)
                    finalizer.journal.read_observation.return_value = intent
                    selector = ["--rereview-of-generation", "1"] if occurrence is explicit else []
                    args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo),
                        "--directory", occurrence.directory, "--commit-message", occurrence.commit_message,
                        "target", self.basis.task_id, "--kind", "git_snapshot", *selector])
                    args.records_only = False
                    args.launch_reviewers = args.auto_finalize = True
                    before = journal.path.read_bytes()
                    self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(occurrence))
                    material.write_bytes(b"value = 3\n")
                    git(self.repo, "add", "source.py")
                    with self.assertRaisesRegex(service.git.FinalizationGitError, "review_target_mismatch"):
                        service.prepare_offer(self.repo, args, self.caller)
                    rejected = self.service._reported_reply(self.repo, self.scope, state)
                    self.assertEqual((rejected["reason"], rejected["parent_may_end"]), ("review_target_mismatch", False))
                    material.write_bytes(reviewed)
                    git(self.repo, "add", "source.py")
                    finalizer.core.original_report_basis.return_value = row, replace(owner, generation=owner.generation + 2)
                    with self.assertRaisesRegex(FinalizationError, "task_ownership_changed"):
                        service.prepare_offer(self.repo, args, self.caller)
                    rejected = self.service._reported_reply(self.repo, self.scope, state)
                    self.assertEqual((rejected["reason"], rejected["parent_may_end"]), ("task_ownership_changed", False))
                    finalizer.core.original_report_basis.return_value = row, owner
                    self.assertEqual(journal.path.read_bytes(), before)

            commit("Review")
            intent.candidate = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
            intent.commit = "dispatching"
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(explicit))
            published = intent.candidate
            intent.candidate = None
            intent.commit = "not_started"
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(explicit))
            intent.candidate = published
            intent.commit = intent.completion = "succeeded"
            intent.published_commit = published
            row.update(status="done", completion_evidence_kind="git_commit", completion_evidence_revision=published)
            finalizer.core.original_report_basis.return_value = row, replace(
                owner, status="done", state="none", owner_session_id=None, generation=owner.generation + 1)
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(explicit))
            row["completion_evidence_revision"] = "e" * 40
            with self.assertRaisesRegex(FinalizationError, "task_ownership_changed"):
                service.prepare_offer(self.repo, args, self.caller)
            row["completion_evidence_revision"] = published
            reviewed_tree = git(self.repo, "rev-parse", "HEAD^{tree}").stdout.decode().strip()
            other_candidate = git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                  "commit-tree", reviewed_tree, "-p", snapshot.base_revision,
                                  "-m", "Unpublished candidate").stdout.decode().strip()
            self.assertNotEqual(other_candidate, published)
            intent.candidate = other_candidate
            intent.manual_commit = published
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(explicit))
            open_row = {**row, "status": "review_pending", "completion_evidence_kind": "none", "completion_evidence_revision": ""}
            finalizer.core.original_report_basis.return_value = open_row, replace(owner, status="review_pending")
            task_read.return_value = open_row
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(explicit))
            finalizer.core.original_report_basis.return_value = row, replace(
                owner, status="done", state="none", owner_session_id=None, generation=owner.generation + 1)
            task_read.return_value = row
            git(self.repo, "switch", "-c", "different-branch")
            with self.assertRaisesRegex(service.git.FinalizationGitError, "review_target_mismatch"):
                service.prepare_offer(self.repo, args, self.caller)
            self.assertEqual(journal.path.read_bytes(), before)
            capture.assert_not_called()
            finalizer._matched_state.assert_not_called()
            finalizer.execute.assert_not_called()

    def test_recovered_original_replay_preserves_attempt_when_packet_disappears(self):
        from hashlib import sha256
        from tests.test_review_continuation import basis as preparation_basis
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.git_snapshot import capture_git_snapshot
        from task_governance_tool.review_finalization import Finalizer
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRecord, PreparationRepository
        from task_governance_tool.task_ownership import OwnershipBasis

        git(self.repo, "init", "--quiet", "-b", "work")
        (self.repo / ".gitignore").write_bytes(b"/reviews/\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "--quiet", "-m", "Fixture base")
        (self.repo / "source.py").write_bytes(b"value = 1\n")
        git(self.repo, "add", "source.py")
        snapshot = capture_git_snapshot(self.repo)
        self.journal.path.unlink()
        offer = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant(), commit_message="Review",
                        basis=replace(self.offer.basis, target_value=snapshot.fingerprint,
                                      target_base_revision=snapshot.base_revision))
        self.journal.create_offer(offer)
        publishing = self.journal.advance(self.accepted(), "publish", self.binding)
        original = self.journal.advance(publishing, "failed", "handoff_unavailable")
        prepare_id = "tg_review_preparation_" + "e" * 16
        recovering = service._recovered_journal(self.paths, offer)
        recovering.create_recovered_review(original, prepare_id)
        state = recovering.advance(recovering.read(), "review_results", "ok,ok")
        state = recovering.advance(state, "finalization_result", "review_required")
        state = recovering.advance(state, "dispatch", str(uuid4()))
        state = recovering.advance(state, "sent", "accepted")
        state = recovering.advance(state, "received", str(uuid4()))
        bound = offer.handoff_basis()
        locator_basis = dict(bound)
        locator_basis["parent_session_id"] = locator_basis.pop("parent_thread_id")
        locator_basis = preparation_basis(**locator_basis)
        packet = offer.directory + "/packet.json"
        paths = tuple(offer.directory + f"/review-{slot}.json" for slot in (1, 2))
        material = self.repo / packet
        material.parent.mkdir(parents=True)
        material.write_bytes(b"{}")
        digest = sha256(material.read_bytes()).hexdigest()
        key = (self.parent, self.basis.task_id, 1)
        locator = PreparationRepository(self.paths.review_preparation_store(*key))
        finalization = FinalizationRepository(self.paths.review_finalization_store(*key))
        shape, _answer = metadata_fixture()
        collection = tuple(dict(shape["basis"], version=2, preparation_id=prepare_id, execution_basis=locator_basis,
                                packet_digest="sha256:" + digest, request_digest="sha256:" + str(slot) * 64)
                           for slot in (1, 2))
        prepared = PreparationRecord(2, prepare_id, locator_basis, "integrated", packet, digest, paths,
                                     finalization.path.name, "2026-12-01T00:00:00Z", collection, offer.attempt_id)
        intent = FinalizationRecord(dict(bound, version=1, task_status="review_pending",
            artifact_manifest_id=locator_basis["artifact_manifest_id"]), packet, digest, paths, offer.branch,
            commit_message=offer.commit_message)
        with locator.serial(initial=prepared), finalization.serial(initial=intent) as lease:
            finalization.advance(lease, registration="dispatching",
                                 originals=tuple((str(uuid4()), digit * 64) for digit in ("a", "b")))
            finalization.advance(lease, registration="succeeded",
                                 receipt_ids=tuple("tg_review_receipt_" + digit * 16 for digit in ("a", "b")))

        with mock.patch.object(service, "resolve", return_value=self.scope):
            self.assertEqual(service._review_progress(self.repo, self.scope, original, observe_packet=True), state)
            material.rename(material.with_suffix(".retained"))
            fixed_paths = (self.journal.path, recovering.path, locator.path, finalization.path)
            before = [path.read_bytes() for path in fixed_paths]
            fresh = replace(offer, basis=replace(offer.basis, target_generation=2), directory="reviews/new",
                            rereview_of_generation=1, attempt_id="tg_verification_runner_attempt_" + "c" * 16)
            with self.assertRaisesRegex(service.files.HandoffError, "handoff_state_unavailable"):
                service._require_rereview(self.repo, self.scope, fresh)
            subsequent = replace(fresh, basis=replace(fresh.basis, target_generation=3),
                                 directory=offer.directory, rereview_of_generation=None)
            with mock.patch.object(service, "require_offer_subject"):
                service._require_prior_replay(self.repo, self.scope, subsequent, original, None, historical=True)

            config = SimpleNamespace(repo=self.repo, server_path=self.repo / "helper", codex_home=self.repo, timezone="UTC")
            metadata = {"threadId": self.parent, "turnId": self.turn}
            with (mock.patch.object(service, "require_offer_subject"),
                  mock.patch("task_governance_tool.review_finalization.Finalizer") as finalizers):
                finalizer = finalizers.return_value
                finalizer.repo, finalizer.resolution, finalizer.caller = self.repo, self.scope, self.caller
                finalizer.task_id = self.basis.task_id
                finalizer.journal = finalization
                finalizer.require_original_report_authority.side_effect = lambda *args, **kwargs: (
                    Finalizer.require_original_report_authority(finalizer, *args, **kwargs))
                finalizer._project_related_review_evidence.side_effect = lambda result, row: (
                    Finalizer._project_related_review_evidence(finalizer, result, row))
                owner = OwnershipBasis(bound["project_id"], bound["task_id"], "in_progress", bound["execution_id"],
                                       bound["ownership_generation"], "owned", self.parent, None)
                row = dict(project_id=bound["project_id"], task_id=bound["task_id"], status="in_progress",
                           current_contract_revision=bound["contract_revision"],
                           **{"review_" + k: v for k, v in bound.items() if k.startswith("target_")})
                for generation in (1, 2):
                    with self.subTest(generation=generation):
                        finalizer.core.original_report_basis.return_value = {**row, "review_target_generation": generation}, owner
                        reply = self.service.handle(config, service._offered(offer), metadata,
                                                    host_factory=lambda **_: self.host)
                        self.assertEqual((reply["attempt_id"], reply["preparation_id"], reply["transport"],
                                          reply["acknowledged_turn"], reply["parent_may_end"]),
                                         (offer.attempt_id, prepare_id, "accepted", state.receipt, False))
                        report = reply["finalization"]
                        self.assertEqual((report["blocking_code"], report["registered_receipt_ids"],
                                          report["observed_registered_receipt_ids"], report["reported_receipts"],
                                          report["registered_findings"]),
                                         ("finalization_registration_unknown", [], None, None, None))
                        self.assertIn("reported_reviews_and_findings", report["unavailable"])
                finalizer._originals.assert_not_called()
                finalizer._require_registration.assert_not_called()
                finalizer.execute.assert_not_called()
            self.host.send_direct_probe.assert_not_called()
            self.assertEqual([path.read_bytes() for path in fixed_paths], before)

    def test_native_initial_batch_excludes_continuation_receipts_and_other_targets(self):
        from task_governance_tool import review_finalization_repository as repository
        from task_governance_tool.review_session_repository import ReviewSessionBinding

        basis = self.offer.handoff_basis()
        actor = str(uuid4())
        binding = ReviewSessionBinding(actor, basis["execution_id"], "handoff", "a" * 64)
        receipt_ids = tuple("tg_review_receipt_" + n * 16 for n in ("a", "b", "c"))
        with closing(sqlite3.connect(":memory:")) as connection:
            connection.row_factory = sqlite3.Row
            connection.executescript("""
                CREATE TABLE schema_migrations(version INTEGER);
                INSERT INTO schema_migrations VALUES (29);
                CREATE TABLE review_receipts(
                    review_receipt_id TEXT, project_id TEXT, task_id TEXT, target_generation INTEGER,
                    target_kind TEXT, target_value TEXT, target_base_revision TEXT);
                CREATE TABLE review_receipt_judgments(review_receipt_id TEXT, continuation_id TEXT);
                """)
            for receipt_id, generation in zip(receipt_ids, (1, 1, 2)):
                connection.execute("INSERT INTO review_receipts VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (receipt_id, basis["project_id"], basis["task_id"], generation, basis["target_kind"],
                     basis["target_value"], basis["target_base_revision"]))
            connection.execute("INSERT INTO review_receipt_judgments VALUES (?, ?)",
                (receipt_ids[1], "tg_review_continuation_" + "d" * 16))
            initial = SimpleNamespace(basis=basis, continuation_id=None,
                                      originals=((actor, binding.original_result_digest),))
            with mock.patch.object(repository.review_session_repository, "read_bindings",
                    side_effect=lambda _con, *, receipt_ids: {key: binding for key in receipt_ids}):
                self.assertEqual(repository.registered_originals_in(
                    connection, initial, receipt_ids[:1]), receipt_ids[:1])
                for unacceptable in (receipt_ids[1:2], receipt_ids[2:]):
                    with self.subTest(receipt=unacceptable):
                        self.assertEqual(repository.registered_originals_in(connection, initial, unacceptable), ())

    def test_historical_replay_matches_selectors_before_new_generation_validation(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant

        task_id = "tg_task_" + "d" * 16
        initial = replace(self.offer, basis=replace(self.basis, task_id=task_id),
                          directory="reviews/old", auto_finalize=True, commit_message="Review unchanged target",
                          worker_review=WorkerReviewGrant("fixture", "high"))
        explicit = replace(initial, basis=replace(initial.basis, target_generation=2),
                           directory="reviews/earlier-rereview", rereview_of_generation=1,
                           attempt_id="tg_verification_runner_attempt_" + "a" * 16)
        pending = replace(initial, basis=replace(initial.basis, target_generation=4), directory="reviews/pending",
                          attempt_id="tg_verification_runner_attempt_" + "b" * 16)
        originals = {}
        for offer in (initial, explicit):
            journal = service._journal(self.paths, self.parent, task_id, offer.basis.target_generation)
            journal.create_offer(offer)
            current = journal.read()
            for event, value in (("claim", self.turn), ("accepted", self.binding), ("publish", self.binding),
                    ("ready", "tg_review_preparation_" + "e" * 16), ("review_results", "ok,ok"),
                    ("finalization_result", "review_required"), ("dispatch", str(uuid4())), ("sent", "accepted"),
                    ("received", str(uuid4()))):
                current = journal.advance(current, event, value)
            originals[journal.path] = journal.path.read_bytes()
        pending_journal = service._journal(self.paths, self.parent, task_id, 4)
        pending_journal.create_offer(pending)
        with self.offer_preparation() as (parser, basis), \
                mock.patch.object(service, "_read_delegated_task", return_value={"review_target_generation": 3}):
            basis.return_value = pending.basis
            def replay(directory, selector=(), subject=initial.commit_message):
                args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory", directory,
                    "--reviewer-model", "fixture", "--reviewer-effort", "high", "--commit-message", subject,
                    "target", task_id, "--kind", "git_snapshot", *selector])
                args.records_only = False
                args.launch_reviewers = args.auto_finalize = True
                return service.prepare_offer(self.repo, args, self.caller)
            self.assertEqual(replay(initial.directory), service._offered(initial))
            self.assertEqual(replay(explicit.directory, ("--rereview-of-generation", "1")), service._offered(explicit))
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                replay(explicit.directory)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                replay(initial.directory, subject="Different commit subject")
            with self.assertRaisesRegex(service.files.HandoffError, "handoff_directory_reserved"):
                replay(explicit.directory, ("--rereview-of-generation", "2"))
            with self.assertRaisesRegex(service.files.HandoffError, "handoff_directory_reserved"):
                replay(initial.directory, ("--rereview-of-generation", "3"))
            with self.assertRaisesRegex(service.files.HandoffError, "handoff_directory_reserved"):
                replay(explicit.directory, ("--rereview-of-generation", "3"))
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                replay(initial.directory, ("--rereview-of-generation", "2"))
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)
        self.assertEqual(pending_journal.read().offer, pending)

    def test_registered_continuation_with_no_wait_can_precede_rereview(self):
        from task_governance_tool import review_continuation as values, review_handoff_continuation as handoff
        from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
        from task_governance_tool.review_wait_runtime.request_continuation import RequestRound
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository

        wait_basis = dict(self.offer.handoff_basis(), artifact_manifest_id="tg_artifact_manifest_" + "a" * 16)
        native_basis = dict(wait_basis, version=1, parent_session_id=wait_basis["parent_thread_id"],
            authority_snapshot_id="tg_authority_snapshot_" + "b" * 16, acceptance_criterion_id=None,
            verification_criterion_id=None, review_tier=2, completion_commit_required=1,
            verification_requirement="required", verification_not_required_reason="")
        del native_basis["parent_thread_id"]
        reviewer = str(uuid4())
        choice = values.SelectedReviewer(reviewer, "supplement", None, "Review the retained snapshot")
        prep_id, round_id = "tg_review_preparation_" + "c" * 16, "tg_review_continuation_" + "d" * 16
        packet, results = "reviews/continued/packet.json", ("reviews/continued/review-1.json",)
        finalization = SimpleNamespace(basis=wait_basis, continuation_id=round_id, continuation_sequence=1,
            preparation_id=prep_id, active_sessions=(reviewer,), packet_path=packet,
            packet_digest="e" * 64, result_paths=results)
        native = SimpleNamespace(basis=native_basis, selected=(choice,), continuation_id=round_id,
                                 sequence=1, preparation_id=prep_id, route="integrated", state="registered")
        task = self.offer.basis.task_id
        transition_repo = TransitionRepository(self.paths.review_continuation_store(self.parent, task, 1))
        requests = RequestRepository(self.paths.review_wait_request_store(self.parent, task))
        wait_digest = handoff._digest(native_basis)
        transition = RequestRound(prep_id, round_id, 1, values.basis_digest(native_basis), wait_digest,
            values.selection_digest(native.selected), 0, None, None, None, packet_path=packet, result_paths=results)
        with transition_repo.serial(create=True) as lease:
            transition = transition_repo.fence(lease, transition)
            transition = transition_repo.advance(lease, transition, phase="settled")
            transition = transition_repo.advance(lease, transition, phase="prepared", packet_path=packet,
                packet_digest=finalization.packet_digest, result_paths=results)
        with requests.serial(create=True) as lease:
            requests.install_round(lease, transition)
        self.assertIsNone(handoff.require_settled_rereview_round(self.paths, finalization, native))
        with requests.serial() as lease:
            requests.append(lease, RequestRecord(wait_digest, self.turn, ((reviewer, str(uuid4())),),
                continuation_id=round_id, continuation_sequence=1))
        with self.assertRaisesRegex(service.files.HandoffError, "review_continuation_effect_unknown"):
            handoff.require_settled_rereview_round(self.paths, finalization, native)
        self.assertEqual(requests.read()[1].phase, "creating")

    def test_recovery_journal_preserves_original_attempt_and_uncertain_send(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant

        self.journal.path.unlink()
        automatic = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant("fixture", "high"))
        self.journal.create_offer(automatic)
        accepted = self.accepted()
        failed = self.journal.advance(self.journal.advance(accepted, "publish", accepted.binding), "failed",
                                      "handoff_unavailable")
        dispatching = self.journal.advance(failed, "dispatch", self.turn)
        original = self.journal.advance(dispatching, "sent", "unknown")
        before = self.journal.path.read_bytes()
        preparation = "tg_review_preparation_" + "a" * 16
        recovery = service._recovered_journal(self.paths, automatic)
        recovery.create_recovered_review(original, preparation)
        ready = recovery.read()
        service._require_recovered_progress(original, ready, preparation)
        self.assertEqual((ready.phase, ready.preparation_id, ready.parent_turn, ready.binding),
                         ("ready", preparation, failed.parent_turn, failed.binding))
        self.assertEqual(replace(ready.offer, notification_id=automatic.notification_id), automatic)
        self.assertNotEqual(ready.offer.notification_id, automatic.notification_id)
        self.assertIsNone(ready.fence)
        with self.assertRaisesRegex(RepositoryError, "state_exists"):
            recovery.create_recovered_review(original, preparation)
        self.assertEqual(self.journal.path.read_bytes(), before)
        self.assertEqual(recovery.read(), ready)
        with self.assertRaisesRegex(RepositoryError, "binding_mismatch"):
            recovery.recovered_offer(replace(original, offer=self.offer))

    def test_published_recovery_suppresses_only_the_original_unsent_failure(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant

        self.journal.path.unlink()
        automatic = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant())
        self.journal.create_offer(automatic)
        accepted = self.accepted()
        publishing = self.journal.advance(accepted, "publish", accepted.binding)
        failed = self.journal.advance(publishing, "failed", "handoff_unavailable")
        recovery = service._recovered_journal(self.paths, automatic)
        recovery.create_recovered_review(failed, "tg_review_preparation_" + "b" * 16)
        self.service._notify(self.paths, self.journal, self.host, failed, admitted=lambda: True)
        self.host.send_direct_probe.assert_not_called()
        self.assertEqual(self.journal.read(), failed)

    def test_unreadable_original_keeps_ordinary_resume_only_without_a_recovery_worker(self):
        from task_governance_tool.review_handoff_preparation import recover_unissued_handoff
        from task_governance_tool.review_preparation_repository import PreparationRepository

        finalizer = mock.Mock(repo=self.repo, caller=self.caller, task_id=self.basis.task_id,
                              resolution=self.scope)
        finalizer.journal.read_observation.return_value = SimpleNamespace(continuation_id=None)
        self.journal.path.write_bytes(b"unreadable original delegation")
        guard = mock.Mock()
        arguments = (finalizer, 1, "a" * 64, guard, mock.Mock(), mock.Mock())
        with mock.patch.object(PreparationRepository, "is_unissued", return_value=False):
            self.assertIsNone(recover_unissued_handoff(*arguments))
            recovery = service._recovered_journal(self.paths, self.offer)
            recovery.path.write_bytes(b"unreadable recovery delegation")
            with self.assertRaisesRegex(RepositoryError, "state_unreadable"):
                recover_unissued_handoff(*arguments)
        finalizer.journal.read_observation.return_value = SimpleNamespace(
            continuation_id="tg_review_continuation_" + "a" * 16)
        self.assertIsNone(recover_unissued_handoff(*arguments))
        finalizer.journal.read.assert_not_called()
        guard.assert_not_called()

    def test_standard_entry_joins_one_exact_command_before_worker(self):
        from task_governance_tool import verification_entry as entry
        from task_governance_tool.review_answer_hook_setup import setup_verification_entry_hook

        host_settings = self.repo / ".codex" / "config.toml"
        self.paths.skill_root.mkdir()
        host_settings.parent.mkdir()
        host_settings.write_text('[mcp_servers.taskgov_review_wait]\ncommand="fixture"\n', encoding="utf-8")
        setup_verification_entry_hook(self.repo, enabled=True, read_only=False)
        call = "call_exact_fixture"
        args = SimpleNamespace(records_only=False, source_operation="target", kind="git_snapshot", revision=None)
        offer = service._offered(self.offer)
        with mock.patch.object(entry, "resolve", return_value=self.scope), mock.patch.object(
            entry, "prepare_offer", return_value=offer,
        ), mock.patch.object(entry, "os", SimpleNamespace(environ={"CODEX_TOOL_CALL_ID": call})):
            pending = entry.reserve(self.repo, args, self.caller)
        self.assertEqual((pending["status"], pending["parent_may_end"]), ("awaiting_host_hook", False))
        self.assertIs(args.auto_finalize, True)
        self.assertIs(args.launch_reviewers, True)
        session = mock.Mock(skill=self.paths.skill_root, config=SimpleNamespace(
            repo=self.repo, server_path=self.repo / "server.exe", codex_home=self.repo, timezone="Asia/Tokyo"))
        session._location.return_value = self.paths
        event = dict(event=entry.EVENT, session_id=self.parent, turn_id=self.turn, tool_use_id=call)
        metadata = {"threadId": self.parent}
        reader = mock.Mock()
        reader.observe_command.side_effect = entry.HostAdapterError("caller_mismatch")
        self.assertEqual(entry.intake(session, {**event, "tool_use_id": "unrelated"}, metadata, None), {"ok": True})
        result = entry.intake(session, event, metadata, None, reader_factory=lambda **_: reader)
        self.assertFalse(result["parent_may_end"])
        output = entry.hook_output(result)
        self.assertNotIn("continue", output)
        self.assertNotIn("stopReason", output)
        self.assertIn("caller_mismatch", output["systemMessage"])
        session.verification_delegation.handle.assert_not_called()
        reader.observe_command.side_effect = None
        turn = ChildTurn(self.parent, self.turn, "inProgress", "active")
        reader.observe_command.return_value = turn
        session.verification_delegation.handle.return_value = dict(pending, ok=True, status="accepted", parent_may_end=True)
        result = entry.intake(session, event, metadata, None, reader_factory=lambda **_: reader)
        self.assertTrue(result["parent_may_end"])
        self.assertFalse(entry.hook_output(result)["continue"])
        session.verification_delegation.handle.assert_called_once()
        self.assertIs(session.verification_delegation.handle.call_args.kwargs["observed_caller"], turn)
        self.assertEqual(entry.intake(session, event, metadata, None), {"ok": True})

    def prepare_ignored_state(self):
        git(self.repo, "init", "--quiet")
        (self.repo / ".gitignore").write_bytes(b"/.taskgov/\n")

    def test_pending_registration_worker_is_one_shot_and_bound_to_the_exact_round(self):
        self.prepare_ignored_state()
        from contextlib import nullcontext
        from threading import Event
        from task_governance_tool import review_resume, review_finalization

        record = SimpleNamespace(basis={"target_generation": 1}, preparation_id="p",
            continuation_id=None, continuation_sequence=0, packet_digest="a" * 64)
        service = review_resume.ResumeWorker()
        self.addCleanup(service.close)
        session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
        finalizer = SimpleNamespace(repo=self.repo, resolution=SimpleNamespace(paths=self.paths, stored_project="project"),
            caller=self.caller, task_id=self.basis.task_id, generation=1,
            journal=mock.Mock(), execute=mock.Mock(return_value={"ok": False, "stages": {}}))
        resolver = mock.patch.object(review_resume, "resolve", return_value=finalizer.resolution)
        renewed = resolver.start()
        self.addCleanup(resolver.stop)
        finalizer.journal.read_observation.return_value = record
        attempt = "c" * 64
        missing = SimpleNamespace(journal=None)
        unknown = review_resume.inspect_attempt(missing, attempt)
        self.assertEqual(unknown["resume_observation"], {"resume_id": attempt, "outcome": "unknown"})
        self.assertIn("next_action", unknown)
        self.assertNotIn("stages", unknown)
        with self.assertRaisesRegex(entry.files.HandoffError, "invalid_entry_offer"):
            review_resume.inspect_attempt(missing, "malformed")
        basis = review_finalization.resume_basis_digest(record)
        entered, release = Event(), Event()
        effects = []

        def work():
            review_resume.stage("registration")
            entered.set()
            if not release.wait(10):
                raise AssertionError("intake waited for completion")
            effects.append("register")
            review_resume.failed("database_busy")
            return {"ok": False, "blocking_code": "unknown"}

        def inspect():
            return review_resume.inspect_attempt(finalizer, attempt)["resume_observation"]

        def start():
            return service.start(session, finalizer, attempt, basis, work)

        try:
            self.assertEqual(start(), "resume_accepted")
            self.assertTrue(entered.wait(5))
            pending = review_resume.inspect_attempt(finalizer, attempt)
            self.assertFalse(pending["ok"])
            self.assertEqual(pending["resume_observation"], {"resume_id": attempt, "outcome": "unknown"})
            self.assertNotIn("stages", pending)
            # A report takes the journal lease that the active worker needs.
            finalizer.execute.assert_not_called()
            self.assertEqual(start(), "resume_busy")
            self.assertFalse(effects)
        finally:
            release.set()
        service.thread.join(10)
        self.assertFalse(service.thread.is_alive())
        self.assertEqual(start(), "resume_claim_unconfirmed")
        # The first claim, terminal publication and duplicate claim all require admission.
        self.assertEqual(renewed.call_args_list, [mock.call(self.repo, writing=True)] * 3)
        result = inspect()
        self.assertEqual((result["outcome"], result["stage"], result["reason"]),
                         ("returned", "registration", "database_busy"))
        finalizer.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
        finalizer.journal.read_observation.side_effect = OSError("private failure")
        self.assertEqual(review_resume.inspect_attempt(finalizer, attempt), unknown)
        finalizer.journal.read_observation.side_effect = None
        finalizer.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
        record.packet_digest = "b" * 64
        self.assertEqual(inspect()["outcome"], "unknown")
        record.packet_digest = "a" * 64
        path = self.paths.verification_resume_observation(attempt, terminal=True)
        valid = json.loads(path.read_bytes())
        for stage, reason in (("registration", None), ("result", "database_busy"),
                              ("reviewer", "resume_busy"), ("admission", "resume_claim_unconfirmed"),
                              ("task", "resume_start_unconfirmed"), ("result", []), ("report", {})):
            with self.subTest(stage=stage, reason=reason):
                path.write_bytes(review_resume._encode(dict(valid, stage=stage, reason=reason)))
                self.assertEqual(review_resume.inspect_attempt(finalizer, attempt), unknown)
                finalizer.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
        path.write_bytes(review_resume._encode(valid))
        path.write_bytes(path.read_bytes().replace(b"database_busy", b"unexpected_private_detail"))
        self.assertEqual(inspect()["outcome"], "unknown")
        finalizer.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
        self.assertEqual(effects, ["register"])
        self.assertTrue(service.close())
        self.assertEqual(start(), "service_closed")

    def test_pending_resume_without_generation_defers_task_and_journal_lookup(self):
        from task_governance_tool import review_finalization, review_handoff, review_resume

        attempt = "7"*64
        self.scope.stored_project = "project"
        args = ["finalize", "--repo", str(self.repo), "--task-id", self.basis.task_id, "--resume-id", attempt]
        with (mock.patch.object(review_resume, "resolve", return_value=self.scope) as resolve,
              mock.patch.object(review_handoff.session_identity, "capture_caller_identity", return_value=self.caller),
              mock.patch.object(review_handoff.files, "emit_json", return_value=True) as emit,
              mock.patch.object(review_finalization, "Finalizer") as finalizer):
            for selector in ([], ["--target-generation", "1"]):
                self.assertEqual(review_handoff.main(args + selector), 1)
                self.assertEqual(emit.call_args.args[0], review_resume.unknown_attempt(attempt))
                resolve.assert_called_with(self.repo, writing=True)
                finalizer.assert_not_called()
            record = SimpleNamespace(basis={"target_generation": 1}, preparation_id="p",
                continuation_id=None, continuation_sequence=0, packet_digest="a"*64)
            driver = finalizer.return_value
            driver.resolution, driver.caller, driver.task_id, driver.generation = self.scope, self.caller, self.basis.task_id, 1
            driver.journal.read_observation.return_value = record
            driver.execute.return_value = {"ok": True, "stages": {}}
            basis = review_finalization.resume_basis_digest(record)
            claim = {"binding": review_resume._binding(driver, attempt, basis)}
            for terminal, row in ((False, claim), (True, dict(claim, stage="result", reason=None, elapsed_ms=1))):
                self.paths.verification_resume_observation(attempt, terminal=terminal).write_bytes(review_resume._encode(row))
            self.assertEqual(review_handoff.main(args), 0)
            driver.execute.assert_called_once_with(check=True, expected_resume_basis=basis)
            self.assertEqual(emit.call_args.args[0]["resume_observation"]["outcome"], "returned")

    def test_resume_worker_does_not_publish_after_ignore_loss_or_rebinding(self):
        self.prepare_ignored_state()
        from contextlib import nullcontext
        from task_governance_tool import review_resume
        from task_governance_tool.review_handoff_scope import ReviewHandoffIgnoreRequired

        worker = review_resume.ResumeWorker()
        self.addCleanup(worker.close)
        session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
        finalizer = SimpleNamespace(repo=self.repo, resolution=SimpleNamespace(paths=self.paths, stored_project="project"),
            caller=self.caller, task_id=self.basis.task_id, generation=1, journal=mock.Mock())
        for index, (outcome, renewal) in enumerate((
                (ReviewHandoffIgnoreRequired(observed=True), finalizer.resolution),
                ({"ok": True}, ReviewHandoffIgnoreRequired(observed=True)),
                ({"ok": True}, ReviewHandoffIgnoreRequired(observed=False)),
                ({"ok": False, "blocking_code": "database_busy"}, OSError()),
                ({"ok": True}, SimpleNamespace(paths=self.paths, stored_project="rebound")))):
            attempt = str(index) * 64
            run = mock.Mock(side_effect=[outcome])
            with mock.patch.object(review_resume, "resolve", side_effect=[finalizer.resolution, renewal]) as renew:
                self.assertEqual(worker.start(session, finalizer, attempt, "basis", run), "resume_accepted")
                worker.thread.join(10)
                self.assertFalse(worker.thread.is_alive())
                run.assert_called_once_with()
                self.assertEqual(renew.call_args_list, [mock.call(self.repo, writing=True)] * (2 if index else 1))
            self.assertTrue(self.paths.verification_resume_observation(attempt, terminal=False).exists())
            self.assertFalse(self.paths.verification_resume_observation(attempt, terminal=True).exists())
            self.assertEqual(review_resume.inspect_attempt(finalizer, attempt)["resume_observation"]["outcome"],
                             "unknown")
        finalizer.journal.read_observation.assert_not_called()
        busy = mock.Mock()
        with mock.patch.object(review_resume, "resolve",
                               side_effect=review_resume.ReviewHandoffScopeError("database_busy")):
            self.assertEqual(worker.start(session, finalizer, "e"*64, "basis", busy), "database_busy")
        busy.assert_not_called()
        self.assertFalse(worker.starting)
        self.assertFalse(self.paths.verification_resume_observation("e"*64, terminal=False).exists())
        (self.repo / ".gitignore").write_bytes(b"")
        denied = mock.Mock()
        self.assertEqual(worker.start(session, finalizer, "f"*64, "basis", denied), "resume_claim_unconfirmed")
        denied.assert_not_called()
        self.assertFalse(self.paths.verification_resume_observation("f"*64, terminal=False).exists())

    def test_resume_shutdown_during_claim_does_not_wait_for_disk_or_launch(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from task_governance_tool import review_resume

        session = SimpleNamespace(closed=False)
        finalizer = SimpleNamespace(caller=self.caller, task_id=self.basis.task_id, generation=1)
        for stop in ("session", "worker"):
            worker = review_resume.ResumeWorker()
            session.closed = False
            entered, release = Event(), Event()
            execute = mock.Mock()

            def publish(*args):
                entered.set()
                self.assertTrue(release.wait(8))

            args = session, finalizer, "a"*64, "basis", execute
            with mock.patch.object(review_resume, "_save", side_effect=publish), ThreadPoolExecutor(2) as pool:
                pending = pool.submit(worker.start, *args)
                try:
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(pool.submit(worker.start, *args).result(2), "resume_busy")
                    if stop == "session":
                        session.closed = True
                    else:
                        self.assertFalse(pool.submit(worker.close).result(2))
                finally:
                    release.set()
                self.assertEqual(pending.result(3), "service_closed")
            self.assertTrue(worker.close())
            self.assertIsNone(worker.thread)
            execute.assert_not_called()

    def test_resume_rejects_surviving_siblings_at_intake_and_before_launch(self):
        from contextlib import nullcontext
        from task_governance_tool import review_resume, review_finalization

        self.prepare_ignored_state()
        worker = review_resume.ResumeWorker()
        self.addCleanup(worker.close)
        session = mock.Mock(closed=False, _worker_scope=nullcontext)
        session.config.repo = self.repo
        record = SimpleNamespace(basis={"target_generation": 1}, preparation_id=None,
            continuation_id=None, continuation_sequence=0, packet_digest="a"*64)
        basis = review_finalization.resume_basis_digest(record)
        offer = dict(task_id=self.basis.task_id, target_generation=1, attempt_id=None, resume_basis=basis)
        finalizer = SimpleNamespace(repo=self.repo, caller=self.caller, task_id=self.basis.task_id, generation=1,
            resolution=SimpleNamespace(paths=self.paths, stored_project="project"), journal=mock.Mock(), execute=mock.Mock())
        finalizer.journal.read_observation.return_value = record
        execute = mock.Mock(return_value={"ok": True})
        with (mock.patch.object(review_resume, "resolve", return_value=finalizer.resolution),
              mock.patch.object(entry, "_require_configuration"),
              mock.patch.object(entry, "automatic_finalization_allowed", return_value=True),
              mock.patch.object(entry, "read_physical_file_bounded", return_value=(json.dumps(offer), None)),
              mock.patch.object(entry, "_resume") as resume):
            exists = review_resume.path_lexically_exists
            for case in ("result", "claim", "both", "unreadable"):
                call = "call_" + case
                path = entry._path(self.paths, self.parent, call)
                attempt = path.stem.removeprefix("entry-")
                binding = review_resume._binding(finalizer, attempt, basis)
                claim = self.paths.verification_resume_observation(attempt, terminal=False)
                result = self.paths.verification_resume_observation(attempt, terminal=True)
                if case in ("result", "both"):
                    result.write_bytes(review_resume._encode(dict(binding=binding, stage="result",
                                                                  reason=None, elapsed_ms=5)))
                if case in ("claim", "both"):
                    claim.write_bytes(review_resume._encode(dict(binding=binding)))
                def contents():
                    return tuple(p.read_bytes() if p.exists() else None for p in (claim, result))
                before = contents()
                def present(p):
                    if case == "unreadable" and p == result:
                        raise review_resume.StatePathError()
                    return exists(p)
                with mock.patch.object(review_resume, "path_lexically_exists", side_effect=present):
                    with self.assertRaisesRegex(entry.files.HandoffError, "resume_claim_unconfirmed"):
                        entry._admit(session, self.paths, path, {"turn_id": self.turn, "tool_use_id": call},
                                     {"threadId": self.parent}, None, lambda **kw: mock.Mock())
                    self.assertEqual(worker.start(session, finalizer, attempt, basis, execute),
                                     "resume_claim_unconfirmed")
                self.assertEqual(contents(), before)
                if case != "both":
                    observed = review_resume.inspect_attempt(finalizer, attempt)
                    self.assertEqual(observed["resume_observation"]["outcome"], "unknown")
                self.assertIsNone(worker.thread)
            finalizer.execute.assert_not_called()
            resume.assert_not_called()
            execute.assert_not_called()
            fresh = "e"*64
            self.assertEqual(worker.start(session, finalizer, fresh, basis, execute), "resume_accepted")
            worker.thread.join(10)
            execute.assert_called_once()
            self.assertTrue(self.paths.verification_resume_observation(fresh, terminal=True).is_file())
            lost = "d"*64
            def lose_claim():
                self.paths.verification_resume_observation(lost, terminal=False).unlink()
                return {"ok": True}
            self.assertEqual(worker.start(session, finalizer, lost, basis, lose_claim), "resume_accepted")
            worker.thread.join(10)
            self.assertFalse(worker.thread.is_alive())
            self.assertFalse(self.paths.verification_resume_observation(lost, terminal=True).exists())

    def test_resume_hook_delegates_dispatched_automatic_registration_only(self):
        from task_governance_tool import review_finalization
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_handoff_preparation import recovered_preparation_id

        automatic = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant())
        basis = dict(automatic.handoff_basis(), artifact_manifest_id="manifest")
        record = SimpleNamespace(basis=basis, preparation_id=None, branch=automatic.branch,
            packet_path="reviews/g1/packet.json", commit_message=automatic.commit_message,
            result_paths=("reviews/g1/review-1.json", "reviews/g1/review-2.json"),
            continuation_id=None, continuation_sequence=0, packet_digest="a" * 64,
            registration="dispatching", originals=(("reviewer", "digest"),))
        path = self.paths.review_finalization_store(self.parent, self.basis.task_id, 1)
        prep = SimpleNamespace(preparation_id="tg_review_preparation_" + "e"*16,
            basis=dict(basis, parent_session_id=self.parent), route="integrated", finalization_store=path.name,
            packet_path=record.packet_path, packet_digest=record.packet_digest, result_paths=record.result_paths,
            worker_attempt_id=automatic.attempt_id)

        selectors = dict(task_id=self.basis.task_id, target_generation=1, attempt_id=None,
                         resume_basis=review_finalization.resume_basis_digest(record))
        parent = ChildTurn(self.parent, self.turn, "inProgress", "active")
        reader = mock.Mock()
        reader.observe_command.return_value = parent
        session = mock.Mock(closed=False)
        session.config.repo = self.repo
        session._runtime.return_value = {"comparison": "matching"}
        session.resume_worker.start.return_value = "resume_accepted"
        with (mock.patch.object(entry, "_require_configuration"), mock.patch.object(entry, "_required_choices"),
              mock.patch.object(service.PreparationRepository, "read_current", return_value=prep),
              mock.patch.object(service.PreparationRepository, "is_unissued", return_value=False),
              mock.patch.object(review_finalization, "Finalizer") as cls):
            finalizer = cls.return_value
            finalizer.resolution = self.scope
            finalizer.repo, finalizer.caller, finalizer.path = self.repo, self.caller, path
            finalizer.task_id, finalizer.generation = self.basis.task_id, 1
            finalizer.journal.read_observation.return_value = record
            finalizer.journal.read.return_value = record
            finalizer.execute.return_value = dict(ok=False, status="attention_required", stages={})

            def ordinary():
                reply = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_parent")
                self.assertIs(reply["finalization"], finalizer.execute.return_value)
                self.assertFalse(reply["parent_may_end"])
                finalizer.execute.assert_called_once()
                finalizer.execute.reset_mock()
                session.resume_worker.start.assert_not_called()

            def issued(offer):
                self.journal.path.unlink()
                self.journal.create_offer(offer)
                state = self.journal.advance(self.accepted(), "publish", self.binding)
                return self.journal.advance(state, "ready", prep.preparation_id)

            def parent_takeover(journal, ready):
                state = journal.advance(ready, "review_results", ready.encode_results(("ok", "collection_pending")))
                state = journal.advance(state, "dispatch", self.turn)
                state = journal.advance(state, "sent", "accepted")
                state = journal.advance(state, "received", str(uuid4()))
                state = journal.advance(state, "review_settled", "ok,ok")
                self.assertEqual((state.reason, state.status), ("review_answer_attention", "answers_ready"))
                self.assertFalse(state.auto_finalizing)
                with mock.patch.object(entry, "_delegation") as delegation:
                    for status in ("not_started", "dispatching", "succeeded"):
                        originals = () if status == "not_started" else record.originals
                        with (self.subTest(status=status, recovered=journal is not self.journal),
                              mock.patch.object(record, "registration", status),
                              mock.patch.object(record, "originals", originals)):
                            ordinary()
                    delegation.assert_not_called()

            ordinary()  # Original nonautomatic offer.
            self.journal.path.write_bytes(b"unreadable")
            ordinary()
            parent_takeover(self.journal, issued(automatic))
            wrong = replace(automatic, directory="reviews/other")
            self.journal.advance(issued(wrong), "review_results", "ok,ok")
            ordinary()
            ready = issued(automatic)
            ordinary()
            self.journal.advance(ready, "review_results", "ok,ok")
            with mock.patch.object(prep, "worker_attempt_id", "tg_verification_runner_attempt_" + "9"*16):
                ordinary()
            with mock.patch.object(prep, "preparation_id", "tg_review_preparation_" + "9"*16):
                ordinary()
            with mock.patch.object(record, "continuation_id", "continued"):
                ordinary()
            reply = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_wait")
            self.assertEqual((reply["status"], reply["parent_may_end"]), ("resume_accepted", False))
            self.assertRegex(reply["resume_id"], "^[a-f0-9]{64}$")
            output = entry.hook_output(reply)
            self.assertNotIn("continue", output)
            self.assertIn("--resume-id", output["systemMessage"])
            finalizer.execute.assert_not_called()
            session.resume_worker.start.assert_called_once()
            for status in ("service_closed", "resume_busy", "database_busy",
                           "resume_start_unconfirmed", "resume_claim_unconfirmed"):
                session.resume_worker.start.return_value = status
                refusal = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_next")
                action = json.loads(entry.hook_output(refusal)["systemMessage"].removeprefix(
                    "Taskgov verification entry "))["next_action"]
                self.assertFalse(refusal["parent_may_end"] or refusal["ok"])
                self.assertIn("Do not replay", action)
                if status in ("resume_busy", "service_closed", "database_busy"):
                    self.assertIn("No worker started", action)
                    self.assertNotIn("--resume-id", action)
                else:
                    self.assertIn("uncertain", action)
            session.resume_worker.start.reset_mock()
            from task_governance_tool.review_handoff_preparation import RecoveredAutomaticReview
            recovered = RecoveredAutomaticReview(mock.Mock(), "preparation")
            with mock.patch("task_governance_tool.review_handoff_preparation.recover_unissued_handoff",
                            return_value=recovered), mock.patch.object(entry, "_delegation") as delegation:
                record.registration = "succeeded"
                session.resume_worker.start.return_value = "resume_accepted"
                for commit, completion in (("not_started", "not_started"), ("dispatching", "not_started"),
                                           ("succeeded", "not_started"), ("succeeded", "dispatching")):
                    record.commit, record.completion = commit, completion
                    reply = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_tail")
                    self.assertEqual(reply["status"], "resume_accepted")
                    session.resume_worker.start.assert_called_once()
                    session.resume_worker.start.reset_mock()
                delegation.assert_not_called()
                record.completion = "succeeded"
                entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_done")
                delegation.return_value.resume_review.assert_called_once()
                session.resume_worker.start.assert_not_called()
                record.registration = "dispatching"
            selectors["resume_basis"] = "b" * 64
            with self.assertRaisesRegex(entry.files.HandoffError, "review_continuation_conflict"):
                entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_other")
            session.resume_worker.start.assert_not_called()
            selectors["resume_basis"] = review_finalization.resume_basis_digest(record)
            self.journal.path.unlink()
            self.journal.create_offer(automatic)
            original = self.journal.advance(self.accepted(), "publish", self.binding)
            original = self.journal.advance(original, "failed", "handoff_unavailable")
            recovery = service._recovered_journal(self.paths, automatic)
            recovery.create_recovered_review(original, recovered_preparation_id(automatic, record))
            parent_takeover(recovery, recovery.read())

    def test_busy_automatic_route_never_falls_back_to_inline_registration(self):
        from task_governance_tool import review_finalization, review_resume
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy
        from task_governance_tool.sqlite_connection import ReadOnlyDatabaseBusy

        self.journal.path.unlink()
        self.journal.create_offer(replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant()))
        state = self.journal.advance(self.accepted(), "publish", self.binding)
        state = self.journal.advance(state, "ready", "tg_review_preparation_" + "a"*16)
        self.journal.advance(state, "review_results", "ok,ok")
        call = "call_busy_automatic"
        args = dict(event=entry.EVENT, session_id=self.parent, turn_id=self.turn, tool_use_id=call)
        session = mock.Mock(closed=False, skill=self.paths.skill_root)
        session.config.repo = self.repo
        session._location.return_value = self.paths
        session._runtime.return_value = {"comparison": "matching"}
        reader = mock.Mock()
        reader.observe_command.return_value = ChildTurn(self.parent, self.turn, "inProgress", "active")
        offer = dict(task_id=self.basis.task_id, target_generation=1, attempt_id=None, resume_basis="a"*64)
        entry._path(self.paths, self.parent, call).write_text(json.dumps(offer), encoding="utf-8")
        stops = []
        with (mock.patch.object(entry, "_require_configuration"), mock.patch.object(entry, "_required_choices"),
              mock.patch.object(entry, "automatic_finalization_allowed", return_value=True),
              mock.patch.object(service.PreparationRepository, "is_unissued", return_value=False) as fallback,
              mock.patch.object(review_finalization, "Finalizer") as cls,
              mock.patch.object(review_resume._Trace, "log", lambda trace, event, **kw:
                  stops.append(trace.failure) if event == "stopped" else None)):
            finalizer = cls.return_value
            finalizer.resolution = self.scope
            finalizer.repo, finalizer.caller = self.repo, self.caller
            finalizer.task_id, finalizer.generation = self.basis.task_id, 1
            finalizer.journal.read_observation.return_value = SimpleNamespace(
                continuation_id=None, registration="dispatching", originals=(("reviewer", "digest"),))
            for owner, name in ((DelegationRepository, "read_observation"),
                                (service.PreparationRepository, "read_current")):
                for busy in (ObservationBusy(), ReadOnlyDatabaseBusy()):
                    with self.subTest(read=name, reason=busy.code), mock.patch.object(owner, name, side_effect=busy):
                        stops.clear()
                        result = entry.intake(session, args, {"threadId": self.parent}, None,
                                              reader_factory=lambda **_: reader)
                        self.assertEqual(result, dict(ok=False, status=busy.code, parent_may_end=False))
                        self.assertEqual(stops, [busy.code])
                        self.assertIn(busy.code, entry.hook_output(result)["systemMessage"])
                        fallback.assert_not_called()
                        finalizer.execute.assert_not_called()
                        session.resume_worker.start.assert_not_called()

    def test_busy_project_admission_reaches_hook_and_closed_diagnostics(self):
        from task_governance_tool import review_resume, review_handoff_scope as scope, review_answer_handoff
        from task_governance_tool.review_wait_runtime import project_server as server
        from task_governance_tool.review_wait_runtime.failure_diagnostics import CallDiagnostics

        call = "call_busy_project"
        args = dict(event=entry.EVENT, session_id=self.parent, turn_id=self.turn, tool_use_id=call)
        session = mock.Mock(closed=False, skill=self.paths.skill_root)
        session.config.repo = self.repo
        session._runtime.return_value = {"comparison": "matching"}
        reader = mock.Mock()
        reader.observe_command.return_value = ChildTurn(self.parent, self.turn, "inProgress", "active")
        offer = dict(task_id=self.basis.task_id, target_generation=1, attempt_id=None, resume_basis="a"*64)
        entry._path(self.paths, self.parent, call).write_text(json.dumps(offer), encoding="utf-8")
        inspection = mock.Mock(scope=SimpleNamespace(skill_root=session.skill, canonical_repo=self.repo))
        inspection.first_issue.return_value = None
        busy = SimpleNamespace(error_code="database_busy", read_connection=None)
        session._location.side_effect = lambda **kw: server.ProjectReviewWaitSession._resolve_location(session, **kw).paths
        reasons = []
        with (mock.patch.object(server, "inspect_project_scope", return_value=inspection),
              mock.patch.object(server, "resolve_project_state", return_value=busy),
              mock.patch.object(scope, "inspect_project_scope", return_value=inspection),
              mock.patch.object(scope, "resolve_project_state", return_value=busy),
              mock.patch.object(entry, "_require_configuration"), mock.patch.object(entry, "_required_choices"),
              mock.patch.object(entry, "automatic_finalization_allowed", return_value=True),
              mock.patch.object(review_resume._Trace, "log",
                                lambda trace, event, **kw: reasons.append((event, trace.failure)))):
            for boundary in ("location", "finalizer"):
                diagnostic = CallDiagnostics(stage="project_admission")
                result = entry.intake(session, args, {"threadId": self.parent}, diagnostic, reader_factory=lambda **_: reader)
                self.assertEqual(result["status"], "database_busy")
                self.assertFalse(result["parent_may_end"])
                self.assertIn("database_busy", entry.hook_output(result)["systemMessage"])
                self.assertEqual(diagnostic.failure(result)["diagnostic"]["reason"], "database_busy")
                if boundary == "location":
                    reader.observe_command.assert_not_called()
                    self.assertFalse(reasons)
                    session._location.side_effect = None
                    session._location.return_value = self.paths
                else:
                    self.assertEqual(reasons[-1], ("stopped", "database_busy"))
            with self.assertRaisesRegex(scope.ReviewHandoffScopeError, "database_busy"):
                review_answer_handoff.root_for(self.repo, {})
            busy.error_code = "project_mismatch"
            with self.assertRaisesRegex(scope.ReviewHandoffScopeError, "finalization_project_unavailable"):
                scope.resolve(self.repo, writing=False)
        session.resume_worker.start.assert_not_called()

    def test_busy_intake_preserves_the_observation_contention_reason(self):
        from task_governance_tool import review_finalization, review_resume
        from task_governance_tool.review_wait_runtime.review_wait_repository import ObservationBusy
        call = "call_busy_resume"
        parent = ChildTurn(self.parent, self.turn, "inProgress", "active")
        session = mock.Mock(closed=False)
        session.config.repo = self.repo
        session._runtime.return_value = {"comparison": "matching"}
        reader = mock.Mock()
        reader.observe_command.return_value = parent
        offer = dict(task_id=self.basis.task_id, target_generation=1, attempt_id=None, resume_basis="a"*64)
        path = entry._path(self.paths, self.parent, call)
        reasons = []
        with (mock.patch.object(entry, "_require_configuration"), mock.patch.object(entry, "_required_choices"),
              mock.patch.object(entry, "automatic_finalization_allowed", return_value=True),
              mock.patch.object(entry, "read_physical_file_bounded", return_value=(json.dumps(offer), None)),
              mock.patch.object(review_finalization, "Finalizer") as cls,
              mock.patch.object(review_resume._Trace, "log",
                  lambda trace, event, **kw: reasons.append((event, trace.failure)))):
            cls.return_value.journal.read_observation.side_effect = ObservationBusy()
            with self.assertRaisesRegex(entry.files.HandoffError, "observation_busy"):
                entry._admit(session, self.paths, path, {"turn_id": self.turn, "tool_use_id": call},
                             {"threadId": self.parent}, None, lambda **kw: reader)
        self.assertEqual(reasons[-1], ("stopped", "observation_busy"))
        session.resume_worker.start.assert_not_called()

    def test_resume_reports_without_ending_the_explicit_recovery_turn(self):
        from task_governance_tool import verification_entry as entry

        for status in ("completed", "attention_required"):
            with self.subTest(status=status):
                report = {"status": status, "stages": {"registration": "succeeded"}}
                output = entry.hook_output(dict(ok=status == "completed", status=status,
                    parent_may_end=False, finalization=report))
                self.assertNotIn("continue", output)
                self.assertNotIn("stopReason", output)
                self.assertIn('"registration":"succeeded"', output["systemMessage"])

    def test_standard_entry_reuses_a_finalizing_offer_without_capturing_a_new_snapshot(self):
        from task_governance_tool import review_finalization, storage, tasks
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant

        subject = "Complete the original staged fixture"
        basis = replace(self.basis, task_id="tg_task_" + "6" * 16)
        offer = replace(self.offer, basis=basis, auto_finalize=True, worker_review=WorkerReviewGrant(),
                        commit_message=subject)
        retained = service._journal(self.paths, self.parent, basis.task_id, 1)
        retained.create_offer(offer)
        state = retained.read()
        for event, value in (("claim", self.turn), ("accepted", self.binding), ("publish", self.binding),
                             ("ready", "tg_review_preparation_" + "e" * 16), ("review_results", "ok,ok"),
                             ("finalization_result", "completed"), ("dispatch", str(uuid4())),
                             ("sent", "accepted"), ("received", str(uuid4()))):
            state = retained.advance(state, event, value)
        current = dict(status="done", review_target_generation=offer.basis.target_generation,
            current_contract_revision=offer.basis.contract_revision, review_target_kind="git_snapshot",
            review_target_value=offer.basis.target_value, review_target_base_revision=offer.basis.target_base_revision)
        with self.offer_preparation() as (parser, capture), \
                mock.patch.object(storage, "connect_initialized_readonly"), \
                mock.patch.object(tasks, "read_internal_task", return_value=current), \
                mock.patch.object(service, "require_offer_subject") as require_subject, \
                mock.patch.object(review_finalization, "Finalizer") as finalizer:
            finalizer.return_value.journal.read_observation.return_value = SimpleNamespace(continuation_id=None)
            args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory", offer.directory,
                "--commit-message", subject, "target", offer.basis.task_id, "--kind", "git_snapshot"])
            args.records_only = False
            args.auto_finalize = args.launch_reviewers = True
            self.assertEqual(service.prepare_offer(self.repo, args, self.caller), service._offered(offer))
            require_subject.assert_called_once_with(self.paths, offer, before_capture=False)
            finalizer.return_value.require_original_report_authority.assert_called_once_with(
                offer.handoff_basis(), finalizer.return_value.journal.read_observation.return_value,
                replay_branch=offer.branch)
            args.commit_message = "Different staged change"
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service.prepare_offer(self.repo, args, self.caller)
            capture.assert_not_called()

    def test_collected_resume_checks_bound_initial_and_continuation_turns_before_effects(self):
        from tests.test_review_answer_pure_values import metadata_fixture
        from task_governance_tool import review_finalization, verification_entry as entry
        from task_governance_tool.review_answer_transport import CollectedItem, CollectedSubmission

        metadata, answer = metadata_fixture()
        reviewer, reviewer_turn = str(uuid4()), str(uuid4())
        metadata["source_identity"].update(reviewer_session_id=reviewer, turn_id=reviewer_turn)
        item = CollectedItem(1, answer.raw, metadata, answer)
        continuation = {"continuation_id": "tg_review_continuation_" + "5" * 16}
        submission = CollectedSubmission(metadata["basis"]["preparation_id"], continuation, (item,), (), (), "", b"")
        record = SimpleNamespace(active_sessions=(reviewer,), continuation_id=continuation["continuation_id"],
                                 reviewer_observations=())
        parent = ChildTurn(self.parent, self.turn, "inProgress", "active")
        session = mock.Mock(skill=self.paths.skill_root, config=SimpleNamespace(repo=self.repo))
        session._runtime.return_value = {"comparison": "matching"}
        reader = mock.Mock()
        reader.observe_command.return_value = parent
        retained = mock.Mock()
        selectors = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": None,
                     "resume_basis": "a" * 64}

        def execute(*, guard, resume_registered, authorize_unstarted_registration, expected_resume_basis):
            self.assertTrue(resume_registered)
            self.assertEqual(expected_resume_basis, selectors["resume_basis"])
            authorize_unstarted_registration(record, submission)
            guard(retained)
            return {"ok": True, "status": "completed", "stages": {"registration": "succeeded"}}

        with mock.patch.object(entry, "_require_configuration"), \
                mock.patch.object(entry, "read_choices", return_value=(None, {
                    "review_wait": True, "review_answer_collection": True})), \
                mock.patch("task_governance_tool.review_handoff_preparation.recover_unissued_handoff", return_value=None), \
                mock.patch.object(review_finalization, "Finalizer") as finalizer:
            finalizer.return_value.execute.side_effect = execute
            reader._read_status.return_value = ChildTurn(reviewer, str(uuid4()), "completed", "idle")
            with self.assertRaisesRegex(service.files.HandoffError, "finalization_reviewer_mismatch"):
                entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_fixture")
            retained.assert_called_once_with((reviewer, reviewer_turn, "unknown"), mismatch=True)
            retained.reset_mock()
            reader._read_status.return_value = ChildTurn(reviewer, reviewer_turn, "completed", "idle")
            report = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_fixture")
            self.assertEqual((report["status"], report["parent_may_end"]), ("completed", False))
            self.assertIn("prior_maintenance_warnings", report["finalization"]["unavailable"])
            retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))

            from task_governance_tool import review_resume
            from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
            completed_turn = reader._read_status.return_value
            for child, expected in (
                    (OSError(), "finalization_reviewer_unknown"),
                    (replace(completed_turn, turn_id=str(uuid4())), "finalization_reviewer_mismatch"),
                    (replace(completed_turn, status="failed"), "finalization_reviewer_failed"),
                    (replace(completed_turn, status="interrupted"), "finalization_reviewer_failed"),
                    (replace(completed_turn, thread_status="systemError"), "finalization_reviewer_unavailable"),
                    (replace(completed_turn, status="inProgress"), "finalization_reviewer_unavailable")):
                reader._read_status.side_effect = [child]
                retained.side_effect = retained.unfinished.side_effect = RepositoryError("writer_busy")
                with self.assertRaises(RepositoryError), review_resume.observe_intake(selectors, "d"*64):
                    trace = review_resume._active.get()
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_busy")
                self.assertEqual((trace.stage, trace.failure), ("reviewer", expected))
            retained.side_effect = retained.unfinished.side_effect = reader._read_status.side_effect = None

            # A failed empty settlement must not replace the earlier stop.
            reader._read_status.reset_mock()
            retained.reset_mock()
            retained.begin.side_effect = lambda *_: setattr(session, "closed", True)
            retained.unfinished.side_effect = RepositoryError("writer_busy")
            with self.assertRaises(RepositoryError), review_resume.observe_intake(selectors, "e"*64):
                trace = review_resume._active.get()
                entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_closed")
            self.assertEqual((trace.stage, trace.failure), ("authority", "service_closed"))
            retained.unfinished.assert_called_once_with()
            retained.assert_not_called()
            reader._read_status.assert_not_called()
            retained.begin.side_effect = retained.unfinished.side_effect = None
            session.closed = False

            # Stop or revoke admission while the last child read is outstanding.
            from concurrent.futures import ThreadPoolExecutor
            from threading import Event
            for loss in ("shutdown", "parent", "runtime"):
                entered, release = Event(), Event()

                def blocked_child(actor):
                    entered.set()
                    if not release.wait(10):
                        raise AssertionError("unreleased reviewer")
                    return ChildTurn(actor, reviewer_turn, "completed", "idle")

                reader._read_status.side_effect = blocked_child
                with self.subTest(loss=loss), ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(entry._resume, session, selectors, {"threadId": self.parent},
                                         reader, parent, "call_fixture")
                    try:
                        self.assertTrue(entered.wait(5))
                        if loss == "shutdown":
                            session.closed = True
                        elif loss == "parent":
                            reader.observe_command.return_value = replace(parent, turn_id=str(uuid4()))
                        else:
                            session._runtime.return_value = {"comparison": "different"}
                    finally:
                        release.set()
                    with self.assertRaises(service.files.HandoffError) as stopped:
                        future.result(timeout=10)
                    if loss == "shutdown":
                        self.assertEqual(stopped.exception.code, "service_closed")
                session.closed = False
                reader.observe_command.return_value = parent
                reader._read_status.side_effect = None
                session._runtime.return_value = {"comparison": "matching"}

            # Withdraw authority during the closing parent read, after the child succeeded.
            for loss in ("automatic_finalization", "review_answer_collection", "review_wait", "runtime"):
                retained.reset_mock()
                choices = dict(automatic_finalization=True, review_answer_collection=True, review_wait=True)
                entry.read_choices.return_value = (None, choices)

                def closing_read(*args):
                    if retained.called:
                        if loss == "runtime":
                            session._runtime.return_value = {"comparison": "different"}
                        else:
                            choices[loss] = False
                    return parent

                reader.observe_command.side_effect = closing_read
                with self.subTest(loss=loss), self.assertRaisesRegex(service.files.HandoffError, "finalization_unavailable"):
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_closing")
                retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))
                reader.observe_command.side_effect = None
                session._runtime.return_value = {"comparison": "matching"}
                choices[loss] = True

            def check_restarted_reviewer():
                completed = ChildTurn(reviewer, reviewer_turn, "completed", "notLoaded")
                retained.reset_mock()
                reader._read_status.return_value = completed
                result = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_restart")
                self.assertEqual((result["status"], result["parent_may_end"]), ("completed", False))
                retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))
                for wrong in (replace(completed, child_id=str(uuid4())), replace(completed, turn_id=str(uuid4()))):
                    reader._read_status.return_value = wrong
                    with self.assertRaisesRegex(service.files.HandoffError, "finalization_reviewer_mismatch"):
                        entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_restart")
                for status, thread in (("completed", "active"), ("completed", "systemError"),
                                       ("inProgress", "notLoaded"), ("failed", "notLoaded"),
                                       ("interrupted", "notLoaded")):
                    with self.subTest(status=status, thread=thread, continuation=record.continuation_id):
                        reader._read_status.return_value = replace(completed, status=status, thread_status=thread)
                        with self.assertRaisesRegex(service.files.HandoffError, "finalization_reviewer_unavailable"):
                            entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_restart")
                reader._read_status.return_value = replace(completed, thread_status="idle")

            check_restarted_reviewer()
            late, late_turn = str(uuid4()), str(uuid4())
            # Exercise the real adapter, which rejects another thread before returning a ChildTurn.
            reader._read_status.side_effect = lambda actor: entry._EntryReader._read_status(reader, actor)
            from tests.test_review_wait_host import SECRET, read_result
            for status, thread in (("completed", "idle"), ("completed", "notLoaded"), ("inProgress", "active")):
                value = read_result()
                value["thread"].update(id=reviewer, status={"type": thread})
                value["turns"][0].update(id=reviewer_turn, status=status, error={"message": SECRET})
                reader._json_call.return_value = value
                retained.reset_mock()
                with self.subTest(status=status, thread=thread):
                    with self.assertRaisesRegex(service.files.HandoffError, "finalization_reviewer_unknown") as stopped:
                        entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_parser")
                    retained.begin.assert_called_once_with(reviewer, reviewer_turn)
                    retained.assert_called_once_with((reviewer, reviewer_turn, "unknown"))
                    retained.unfinished.assert_not_called()
                    self.assertNotIn(SECRET, str(stopped.exception))
            for thread_id, mismatch in ((late, True), ("bad", False)):
                reader._json_call.return_value = dict(schemaVersion=1,
                    thread=dict(id=thread_id, kind="codex", hostId="local", status={"type": "idle"}),
                    page=dict(order="newest_first", limit=1, nextCursor=None, hasMore=False), turns=[])
                retained.reset_mock()
                code = "finalization_reviewer_mismatch" if mismatch else "finalization_reviewer_unknown"
                with self.assertRaisesRegex(service.files.HandoffError, code):
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_parser")
                retained.assert_called_once_with((reviewer, reviewer_turn, "unknown"),
                                                **({"mismatch": True} if mismatch else {}))
            late_item = replace(item, slot=2, metadata={**metadata, "source_identity": {
                **metadata["source_identity"], "reviewer_session_id": late, "turn_id": late_turn}})
            submission = replace(submission, items=(item, late_item), retained_receipt_ids=("registered",))
            for withdrawal in ("first_read", "second_reservation"):
                retained.reset_mock()
                reader._read_status.reset_mock()
                choices = dict(review_answer_collection=True, review_wait=True)
                entry.read_choices.return_value = (None, choices)

                def first_read(actor):
                    if withdrawal == "first_read":
                        choices["review_answer_collection"] = False
                    return ChildTurn(actor, reviewer_turn, "completed", "idle")

                def reserve(actor, expected):
                    if actor == late:
                        choices["review_answer_collection"] = False

                reader._read_status.side_effect = first_read
                retained.begin.side_effect = reserve
                with self.subTest(withdrawal=withdrawal), self.assertRaisesRegex(
                        service.files.HandoffError, "finalization_unavailable"):
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_withdraw")
                reader._read_status.assert_called_once_with(reviewer)
                self.assertEqual(retained.begin.call_count, 1 if withdrawal == "first_read" else 2)
                self.assertEqual(retained.unfinished.call_count, int(withdrawal == "second_reservation"))
                retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))
                retained.begin.side_effect = None
                choices["review_answer_collection"] = True
            for status, thread, actual in (("completed", "idle", str(uuid4())),
                                            ("inProgress", "active", late_turn),
                                            ("completed", "idle", late_turn)):
                retained.reset_mock()
                reader._read_status.side_effect = [ChildTurn(reviewer, reviewer_turn, "completed", "idle"),
                                                   ChildTurn(late, actual, status, thread)]
                if status == "completed" and actual == late_turn:
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_late")
                    self.assertEqual(retained.call_count, 2)
                    retained.assert_called_with((late, late_turn, "completed"))
                else:
                    with self.assertRaises(service.files.HandoffError):
                        entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_late")
                    if status == "inProgress":
                        retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))
                        retained.unfinished.assert_called_once_with()
                    else:
                        retained.assert_called_with((late, late_turn, "unknown"), mismatch=True)
            from task_governance_tool.review_answer_transport import LegacyItem
            from task_governance_tool.review_session_transport import BoundResult
            bound = BoundResult(late_item.target, late_item.session_binding)
            legacy = LegacyItem(2, b"", "sha256:" + "b" * 64, {}, bound)
            record.basis = {"target_generation": 1}
            record.preparation_id = submission.preparation_id
            record.continuation_sequence = 2
            old = SimpleNamespace(basis=record.basis, continuation_id=None, continuation_sequence=0,
                packet_digest="b"*64, originals=(), reviewer_observations=((late, late_turn, "completed"),))
            prior = SimpleNamespace(**{**vars(old), "continuation_id": "tg_review_continuation_" + "4"*16,
                "continuation_sequence": 1, "active_sessions": (late,), "preparation_id": record.preparation_id})
            history = finalizer.return_value.journal.read_rounds
            history.return_value = (old, prior, record)
            identity = SimpleNamespace(continuation_id=prior.continuation_id, continuation_sequence=1,
                                       preparation_id=record.preparation_id)
            for source, context in ((old, None), (prior, SimpleNamespace(identity=identity))):
                saved = replace(legacy, bound=replace(bound, continuation=context))
                submission = replace(submission, items=(item, saved))
                retained.reset_mock()
                reader._read_status.side_effect = [ChildTurn(reviewer, reviewer_turn, "completed", "idle"),
                                                   ChildTurn(late, late_turn, "completed", "idle")]
                entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_saved")
                retained.assert_called_with((late, late_turn, "completed"))
                for change in (dict(reviewer_observations=()), dict(packet_digest="c"*64),
                               dict(reviewer_observations=((late, late_turn, "failed"),))):
                    with mock.patch.multiple(source, **change), self.assertRaises(service.files.HandoffError):
                        entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_missing")
                with mock.patch.object(record, "reviewer_observations", ((late, str(uuid4()), "completed"),)), \
                        self.assertRaisesRegex(service.files.HandoffError, "finalization_reviewer_mismatch"):
                    entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_conflict")
            from task_governance_tool.review_session_transport import ReviewSubmission
            collected = submission
            submission = ReviewSubmission({}, (bound, collected.bindings[0]))
            record.reviewer_observations = ((reviewer, reviewer_turn, "completed"),)
            reader._read_status.side_effect = [ChildTurn(reviewer, reviewer_turn, "completed", "idle"),
                                               ChildTurn(late, late_turn, "completed", "idle")]
            retained.reset_mock()
            entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_all_saved")
            retained.assert_called_with((late, late_turn, "completed"))
            record.reviewer_observations = ()
            submission = collected
            reader._read_status.side_effect = None
            record.continuation_id = None
            record.active_sessions = ()
            submission = replace(submission, continuation=None, items=(item,), retained_receipt_ids=())
            retained.reset_mock()
            report = entry._resume(session, selectors, {"threadId": self.parent}, reader, parent, "call_initial")
            self.assertEqual((report["status"], report["parent_may_end"]), ("completed", False))
            retained.assert_called_once_with((reviewer, reviewer_turn, "completed"))
            check_restarted_reviewer()

    def test_retained_resume_command_cannot_select_a_newer_same_generation_round(self):
        self.prepare_ignored_state()
        from task_governance_tool import review_finalization, verification_entry as entry

        old = "tg_review_continuation_" + "3" * 16
        current = "tg_review_continuation_" + "4" * 16
        call = "call_continued_fixture"
        args = SimpleNamespace(records_only=False, source_operation="resume", task_id=self.basis.task_id,
            target_generation=1, continuation_id=old, commit_message=None, reviewer_model=None, reviewer_effort=None)
        record = SimpleNamespace(basis={"target_generation": 1}, preparation_id="tg_review_preparation_" + "5" * 16,
            continuation_id=current, continuation_sequence=2, packet_digest="a" * 64)
        with mock.patch.object(entry, "resolve", return_value=self.scope), \
                mock.patch.object(entry, "_require_configuration"), \
                mock.patch.object(entry, "automatic_finalization_allowed", return_value=True), \
                mock.patch.object(entry, "os", SimpleNamespace(environ={"CODEX_TOOL_CALL_ID": call})), \
                mock.patch.object(review_finalization, "Finalizer") as finalizer:
            finalizer.return_value.journal.read.return_value = record
            path = entry._path(self.paths, self.parent, call)
            with self.assertRaisesRegex(service.files.HandoffError, "review_continuation_conflict"):
                entry.reserve(self.repo, args, self.caller)
            self.assertFalse(path.exists())
            finalizer.return_value._matched_state.assert_not_called()
            args.continuation_id = current
            reply = entry.reserve(self.repo, args, self.caller)
            self.assertEqual((reply["status"], reply["parent_may_end"]), ("awaiting_host_hook", False))
            import json
            self.assertEqual(json.loads(path.read_bytes())["resume_basis"], review_finalization.resume_basis_digest(record))

    def test_retired_public_mcp_offer_never_opens_the_journal(self):
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession

        session = ProjectReviewWaitSession(ProjectConfig(self.repo, self.repo / "server.mjs", self.repo, "UTC"))
        self.addCleanup(session.close)
        arguments = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        with mock.patch.object(session, "_location") as open_project:
            result = session.handle("delegate_verification", arguments, {"threadId": self.parent, "turnId": self.turn})
        self.assertEqual((result["ok"], result["error"], result["parent_may_end"]),
                         (False, "legacy_finalization_entry_retired", False))
        open_project.assert_not_called()
        self.assertIsNone(session.verification_delegation)
        self.assertEqual(self.journal.read().phase, "offered")

    def failed(self):
        return self.journal.advance(self.accepted(), "failed", "verification_failed")

    def notify(self, state, *, admitted=lambda: True):
        self.service._notify(self.paths, self.journal, self.host, state, admitted=admitted,
                             timeout=.35, interval=.005)

    def ready_worker_journal(self, name):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        journal = DelegationRepository(self.journal.path.with_name(name))
        offer = replace(self.offer, worker_review=WorkerReviewGrant())
        journal.create_offer(offer)
        state = journal.advance(journal.read(), "claim", self.turn)
        state = journal.advance(state, "accepted", self.binding)
        state = journal.advance(state, "publish", self.binding)
        ready = journal.advance(state, "ready", "tg_review_preparation_" + "5" * 16)
        return journal, ready

    @contextmanager
    def offer_preparation(self, *, mock_git=True):
        from argparse import ArgumentParser
        from contextlib import ExitStack
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool import review_handoff_preparation as preparation
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool import review_effect_scope as effects
        from task_governance_tool import storage

        parser = ArgumentParser()
        preparation.add_parser(parser.add_subparsers(dest="operation"), "prepare-finalization")
        basis = mock.Mock()
        observed_authority = object()
        reserve = effects.native_intent_reservation
        read = admission.connect_initialized_readonly
        history = storage.DatabaseTarget(storage.project_identity(self.repo), self.repo / "offer-history.sqlite", True)
        storage.initialize_database(history)

        def open_history(target, **options):
            if target is self.target:
                return storage.connect_readonly(history.db_path)
            return read(target, **options)

        @contextmanager
        def reservation(target, task_id):
            if target is self.target:
                # The synthetic Task authority is mocked here. Its history reads
                # still use the current schema and a real reservation transaction.
                with closing(storage.connect(history.db_path)) as connection, connection:
                    connection.execute("BEGIN IMMEDIATE")
                    yield connection
            else:
                with reserve(target, task_id) as connection:
                    yield connection

        with ExitStack() as stack:
            if mock_git:
                for name in ("require_git_root", "branch", "require_no_pending_merge", "matching_snapshot"):
                    stack.enter_context(mock.patch.object(service.git, name, return_value=self.offer.branch))
            stack.enter_context(mock.patch.object(service.runner, "capture_delegated_runner_preflight",
                side_effect=lambda *args, **kwargs: (basis(*args, **kwargs), observed_authority)))
            stack.enter_context(mock.patch.object(service, "read_review_target_authority_basis", return_value=observed_authority))
            stack.enter_context(mock.patch.object(effects, "native_intent_reservation", reservation))
            stack.enter_context(mock.patch.object(admission, "connect_initialized_readonly", side_effect=open_history))
            stack.enter_context(mock.patch.object(preparation, "_directory"))
            stack.enter_context(mock.patch.object(files, "require_ignored"))
            stack.enter_context(mock.patch.object(service, "answer_collection_allowed", return_value=True))
            stack.enter_context(mock.patch.object(service, "read_choices", return_value=(None, {
                "review_wait": True, "review_answer_collection": True})))
            stack.enter_context(mock.patch.object(service, "resolve", return_value=self.scope))
            yield parser, basis

    def test_subject_reservation_and_offer_replay_at_generation_bounds(self):
        from task_governance_tool import review_finalization_subject as subjects
        from task_governance_tool import review_handoff
        from contextlib import ExitStack
        import os

        @contextmanager
        def override_environment(key, value):
            # Restoring the whole environment drops unrelated empty values on Windows.
            previous = os.environ.get(key)
            os.environ[key] = value
            try:
                yield
            finally:
                if previous is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = previous

        with self.offer_preparation() as (_, observed_basis), ExitStack() as stack:
            stack.enter_context(override_environment("CODEX_THREAD_ID", self.parent))
            stack.enter_context(mock.patch.object(entry, "automatic_finalization_allowed", return_value=True))
            stack.enter_context(mock.patch.object(entry, "_require_configuration"))
            stack.enter_context(mock.patch.object(entry, "resolve", return_value=self.scope))
            stack.enter_context(mock.patch("task_governance_tool.storage.connect_initialized_readonly"))
            read_task = stack.enter_context(mock.patch("task_governance_tool.tasks.read_internal_task"))
            for i, generation in enumerate((1, 2**53 - 1, 2**53, 2**63 - 1), start=4):
                with self.subTest(generation=generation), override_environment("CODEX_TOOL_CALL_ID", f"boundary-{i}"):
                    task = "tg_task_" + str(i) * 16
                    read_task.return_value = {"review_target_generation": generation - 1}
                    observed_basis.return_value = replace(self.basis, task_id=task, target_generation=generation)
                    args = ["prepare-finalization", "--repo", str(self.repo),
                            "--directory", "reviews/bound", "--commit-message", "Verify bounds",
                            "target", task, "--kind", "git_snapshot"]
                    def prepare(expected_exit=0):
                        with mock.patch.object(service.files, "emit_json", return_value=True) as emit:
                            self.assertEqual(review_handoff.main(args), expected_exit)
                        return emit.call_args.args[0]
                    journal = service._journal(self.paths, self.parent, task, generation)
                    before = set(self.paths.review_wait_root.iterdir())
                    if generation > 2**53 - 1:
                        for _ in range(2):
                            refusal = prepare(expected_exit=1)
                            self.assertEqual(refusal["code"], "finalization_generation_out_of_range")
                            self.assertIn(str(2**53 - 1), refusal["message"])
                        self.assertEqual(set(self.paths.review_wait_root.iterdir()), before)
                    else:
                        offered = prepare()
                        stored = journal.read().offer
                        self.assertEqual(stored.basis.target_generation, generation)
                        self.assertEqual(stored.attempt_id, offered["attempt_id"])
                        self.assertEqual(stored.commit_message, "Verify bounds")
                        subjects.require_offer_subject(self.paths, stored, before_capture=True)
                        created = set(self.paths.review_wait_root.iterdir()) - before
                        self.assertIn(journal.path, created)
                        original = {path: path.read_bytes() for path in created}
                        next_call = f"boundary-{i}-retry"
                        with override_environment("CODEX_TOOL_CALL_ID", next_call):
                            self.assertEqual(prepare(), offered)
                        self.assertEqual(set(self.paths.review_wait_root.iterdir()) - before,
                                         created | {entry._path(self.paths, self.parent, next_call)})
                        self.assertEqual({path: path.read_bytes() for path in created}, original)

    def test_auto_finalization_is_an_immutable_offer_choice(self):
        from dataclasses import asdict
        import json
        from task_governance_tool import review_handoff_transport as files

        with self.offer_preparation() as (parser, basis):
            for mode, flags in enumerate(([], ["--launch-reviewers"], ["--launch-reviewers", "--auto-finalize"])):
                with self.subTest(flags=flags):
                    task = "tg_task_" + str(mode + 5) * 16
                    basis.return_value = replace(self.basis, task_id=task)
                    def args(options, subject="Update the staged fixture", directory="reviews/original"):
                        message = [] if subject is None else ["--commit-message", subject]
                        parsed = parser.parse_args(["prepare-finalization", "--repo", str(self.repo),
                            "--directory", directory, *message, "delegate", task, *options])
                        parsed.records_only = False
                        return parsed

                    with self.assertRaisesRegex(files.HandoffError, "handoff_invalid_input"):
                        service.prepare_offer(self.repo, args(["--auto-finalize"]), self.caller)
                    journal = service._journal(self.paths, self.parent, task, 1)
                    for invalid in (None, " \t ", "one\ntwo"):
                        with self.assertRaisesRegex(files.HandoffError, "handoff_invalid_input"):
                            service.prepare_offer(self.repo, args(flags, invalid), self.caller)
                        self.assertFalse(journal.path.exists())
                    original = service.prepare_offer(self.repo, args(flags), self.caller)
                    actual = journal.read().offer
                    self.assertEqual(actual.auto_finalize, mode == 2)
                    self.assertEqual(actual.commit_message, "Update the staged fixture")
                    with self.assertRaisesRegex(files.HandoffError, "handoff_invalid_arguments"):
                        parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory", "reviews/original",
                                           "--commit-message=A", "--commit-message=B", "delegate", task, *flags])
                    with closing(sqlite3.connect(journal.path)) as connection:
                        raw = connection.execute("SELECT payload FROM offer").fetchone()[0]
                    expected = asdict(actual)
                    del expected["rereview_of_generation"]
                    del expected["basis"]["plan_publication_source_digest"]
                    if mode < 2:
                        del expected["auto_finalize"]
                    if mode == 0:
                        del expected["worker_review"]
                    self.assertEqual(raw, json.dumps(expected, ensure_ascii=True, sort_keys=True, separators=(",", ":")))
                    for generation in (1, 2):
                        basis.return_value = replace(self.basis, task_id=task, target_generation=generation)
                        if generation == 2:
                            with self.subTest(previous_phase="offered"):
                                with self.assertRaisesRegex(files.HandoffError, "handoff_directory_reserved"):
                                    service.prepare_offer(self.repo, args(flags), self.caller)
                                self.assertEqual(journal.read().phase, "offered")
                            claiming = journal.advance(journal.read(), "claim", self.turn)
                            with self.subTest(previous_phase="claiming"):
                                with self.assertRaisesRegex(files.HandoffError, "reconciliation_required"):
                                    service.prepare_offer(self.repo, args(flags, directory="reviews/next"), self.caller)
                                self.assertFalse(service._journal(self.paths, self.parent, task, 2).path.exists())
                            journal.advance(claiming, "accepted", self.binding)
                            if os.name == "nt":
                                with self.assertRaisesRegex(files.HandoffError, "handoff_directory_reserved"):
                                    service.prepare_offer(self.repo, args(flags, directory="reviews/ORIGINAL"), self.caller)
                                self.assertEqual(journal.read().offer.directory, "reviews/original")
                                self.assertFalse(service._journal(self.paths, self.parent, task, 2).path.exists())
                        self.assertEqual(service.prepare_offer(self.repo, args(flags), self.caller), original)
                        self.assertEqual(service.prepare_offer(self.repo, args(flags, None), self.caller), original)
                        with self.assertRaisesRegex(files.HandoffError, "review_target_mismatch"):
                            service.prepare_offer(self.repo, args(flags, "Different subject"), self.caller)
                        changed = ["--launch-reviewers"] if mode == 2 else ["--launch-reviewers", "--auto-finalize"]
                        with self.assertRaisesRegex(files.HandoffError, "review_target_mismatch"):
                            service.prepare_offer(self.repo, args(changed), self.caller)

    def test_legacy_offer_representation_and_claim_check_only_its_own_reservation(self):
        from task_governance_tool.review_finalization_subject import reserve_offer_subject

        unrelated = replace(self.offer, basis=replace(self.basis, target_value="sha256:" + "f" * 64),
                            commit_message="Review another staged change")
        reserve_offer_subject(self.paths, unrelated)
        with self.offer_preparation() as (parser, observed_basis):
            observed_basis.return_value = self.basis
            args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory",
                                      self.offer.directory, "delegate", self.basis.task_id])
            args.records_only = False
            original = service.prepare_offer(self.repo, args, self.caller)
            self.assertEqual(original["attempt_id"], self.offer.attempt_id)
            # The caller's first read succeeded. The worker checks again before its irreversible claim.
            self.host.require_active_parent.side_effect = lambda: reserve_offer_subject(
                self.paths, replace(self.offer, commit_message="Restore the original change"))
            admission = Future()
            with mock.patch.object(service.runner, "run_delegated_verification") as run:
                self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, admission)
            run.assert_not_called()
            self.assertFalse(admission.result(timeout=1)["parent_may_end"])
            self.assertEqual(self.journal.read().phase, "offered")
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service.prepare_offer(self.repo, args, self.caller)
            accepted = self.accepted()
            observed_basis.return_value = replace(self.basis, target_generation=2)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service.prepare_offer(self.repo, args, self.caller)
            self.assertEqual(self.journal.read(), accepted)

    def test_prior_failure_notice_refuses_an_orphaned_offer_sidecar(self):
        from task_governance_tool import prior_notice_admission as admission

        prior = self.paths.delegated_verification_store(self.parent, self.basis.task_id, 2)
        prior.with_suffix(".sqlite-wal").touch()
        self.assertEqual(self.paths.prior_delegated_verification_generations(self.parent, self.basis.task_id, 3), (1,))
        proposal = replace(self.offer, basis=replace(self.basis, target_generation=3))
        # This namespace-only fixture has no core database. Supply the empty
        # historical-parent read so the real orphan reader is reached.
        with (mock.patch.object(admission, "connect_initialized_readonly", return_value=mock.Mock()),
              mock.patch.object(admission.native, "historical_operation_parents", return_value=()),
              self.assertRaisesRegex(service.RepositoryError, "state_unreadable")):
            admission.require_prior_notices(self.repo, self.scope, proposal)

    def test_prior_failure_notice_requires_exact_native_terminal_before_changed_target(self):
        from task_governance_tool.artifact_manifest import observe_staged_git_manifest
        from task_governance_tool.delegated_runner_history import OriginalRunnerObservation
        from task_governance_tool.delegated_runner_plan import PendingDelegatedPlan
        from task_governance_tool.delegated_review_history import OriginalReviewSlot, OriginalReviewSlots
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool import prior_notice_admission as prior_admission
        from task_governance_tool.prior_notice_admission import DelegationRepository, require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
        from task_governance_tool.reviews import add_review_receipt
        from task_governance_tool.storage import begin_initialized_write, connect_initialized, connect_initialized_readonly
        from task_governance_tool import verification_runner_plan_publisher as publisher
        from task_governance_tool.review_wait_runtime.request_continuation import RequestRound
        from tests.test_m242_runner_plan import entry_payload, plan_payload, source_from_value
        from tests.test_m242_runner_service import RunnerServiceFixture, git, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as root:
            fixture = RunnerServiceFixture(Path(root))
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                first, independent = _launch(fixture)
            _persist_terminal(fixture, independent, branch="pass")
            (fixture.repo / "focused.py").write_text("print('first replacement')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            earlier = replace(fixture.prepared(), runner_policy_digest=first.runner_policy_digest)
            intent = service.runner._persist_launch_intent(fixture.target, earlier, caller=self.caller)
            resolution = intent.resolution
            owner = earlier.authority.ownership
            previous = replace(self.basis, project_id=resolution.project_id, task_id=resolution.task_id,
                               execution_id=owner.execution_id, execution_generation=owner.generation,
                               target_generation=resolution.target_generation, contract_revision=resolution.contract_revision,
                               target_value=resolution.target_value, target_base_revision=resolution.target_base_revision,
                               plan_digest=resolution.selected_entry_digest, plan_raw_digest=resolution.plan_raw_digest,
                               runner_policy_digest=resolution.runner_policy_digest,
                               runner_implementation_digest=resolution.runner_implementation_digest)
            with closing(connect_initialized_readonly(fixture.target)) as connection:
                binding = read_project_binding_state(connection, expected_project_id=resolution.project_id)
            old = replace(self.offer, basis=previous, attempt_id=intent.attempt.verification_runner_attempt_id,
                          project_path_hash=binding.canonical_path_hash, project_binding_generation=binding.binding_generation)
            original_resolution = independent.resolution
            unused = service._journal(self.paths, self.parent, previous.task_id, original_resolution.target_generation)
            unused.create_offer(replace(old, basis=replace(previous,
                target_generation=original_resolution.target_generation, target_value=original_resolution.target_value,
                target_base_revision=original_resolution.target_base_revision)))
            unused_bytes = unused.path.read_bytes()
            journal = service._journal(self.paths, self.parent, previous.task_id, previous.target_generation)
            journal.create_offer(old)
            state = journal.read()
            for event, value in (("claim", self.turn), ("accepted", self.binding), ("failed", "verification_failed"),
                                 ("dispatch", str(uuid4())), ("sent", "accepted")):
                state = journal.advance(state, event, value)
            target = replace(fixture.target, binding_path_hash=old.project_path_hash,
                             binding_generation=old.project_binding_generation)
            scope = SimpleNamespace(target=target, paths=self.paths)
            successor = replace(old, basis=replace(previous, target_generation=previous.target_generation + 1,
                                                   target_value="sha256:" + "f" * 64))
            original = journal.path.read_bytes()
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                require_prior_notices(self.repo, scope, successor)
            _persist_terminal(fixture, intent, branch="blocking")
            original_read = DelegationRepository.read

            def read_conflicting_offer(repo):
                result = original_read(repo)
                if repo.path == unused.path:
                    return replace(result, offer=replace(
                        result.offer, attempt_id=independent.attempt.verification_runner_attempt_id))
                return result

            with mock.patch.object(DelegationRepository, "read", autospec=True, side_effect=read_conflicting_offer):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    require_prior_notices(self.repo, scope, successor)
            with mock.patch.object(DelegationRepository, "read", return_value=replace(state, transport="unknown")):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    require_prior_notices(self.repo, scope, successor)
            for offset in (1, 3):
                current = replace(successor, basis=replace(successor.basis, target_generation=previous.target_generation + offset))
                require_prior_notices(self.repo, scope, current)
                for refused in (replace(current, project_binding_generation=2),
                                replace(current, basis=replace(current.basis, target_value=previous.target_value))):
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        require_prior_notices(self.repo, scope, refused)
            # The original Runner identity is checked against its own native result.
            upgraded = replace(current, basis=replace(current.basis, runner_implementation_digest="sha256:" + "d" * 64))
            require_prior_notices(self.repo, scope, upgraded)
            middle = previous.target_generation + 2
            residue = self.paths.review_preparation_store(self.parent, previous.task_id, middle)
            residue.touch()
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(self.repo, scope, current)
            residue.unlink()
            intermediate = service._journal(self.paths, self.parent, previous.task_id, middle)
            intermediate.create_offer(replace(old, basis=replace(previous, target_generation=middle)))
            require_prior_notices(self.repo, scope, current)
            original_read = DelegationRepository.read
            ready = intermediate.read().advance("claim", self.turn).advance("accepted", self.binding)
            notice = ready.advance("failed", "handoff_unavailable").advance("dispatch", str(uuid4()))
            received = notice.advance("sent", "accepted").advance("received", str(uuid4()))
            rejected = notice.advance("sent", "rejected")
            ready = ready.advance("publish", self.binding).advance("ready", "tg_review_preparation_" + "c" * 16)
            worker = replace(intermediate.read(), offer=replace(ready.offer, worker_review=WorkerReviewGrant()))
            answers = worker.advance("claim", self.turn).advance("accepted", self.binding)
            answers = answers.advance("publish", self.binding).advance("ready", ready.preparation_id)
            answers = answers.advance("review_results", ",".join(("ok",) * answers.offer.reviewers))
            # An actually delivered notice with no issued preparation supplies
            # the settled starting point for the continuation race.
            observed_middle = received
            original_runner = prior_admission._settled_original_runner
            with mock.patch.object(DelegationRepository, "read", autospec=True,
                                   side_effect=lambda repo: observed_middle if repo.path == intermediate.path else original_read(repo)), \
                    mock.patch.object(prior_admission, "_settled_original_runner", side_effect=lambda con, state:
                                      OriginalRunnerObservation("settled", "fixture") if state is observed_middle
                                      else original_runner(con, state)):
                checked_before_continuation = require_prior_notices(self.repo, scope, current)
                for observed_middle in (ready, answers):
                    with self.subTest(phase=observed_middle.phase, preparation="issued_without_artifacts"):
                        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                            require_prior_notices(self.repo, scope, current)
                observed_middle = received
                undispatched = {middle: (SimpleNamespace(state="preparing"),)}
                with mock.patch.object(prior_admission.native, "continuation_facts", return_value=undispatched):
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        require_prior_notices(self.repo, scope, current)
                    with closing(connect_initialized(target, operation_local=True, review_task_id=previous.task_id)) as con, con:
                        begin_initialized_write(con, target, operation_local=True, review_task_id=previous.task_id)
                        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                            checked_before_continuation(con)
                transition = prior_admission.TransitionRepository(self.paths.review_continuation_store(
                    self.parent, previous.task_id, middle))
                digest = "c" * 64
                fence = RequestRound(ready.preparation_id, "tg_review_continuation_" + "d" * 16, 1, digest, digest,
                    digest, 0, None, None, None, packet_path="reviews/continued/packet.json",
                    result_paths=("reviews/continued/review-1.json",))
                with transition.serial(create=True) as lease:
                    transition.fence(lease, fence)
                original_fence = transition.path.read_bytes()
                for observed_middle in (ready, received, rejected):
                    with self.subTest(phase=observed_middle.phase, transport=observed_middle.transport):
                        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                            require_prior_notices(self.repo, scope, current)
                self.assertEqual(transition.path.read_bytes(), original_fence)
                transition.path.unlink()
                for observed_middle in (received, rejected):
                    require_prior_notices(self.repo, scope, current)
                observed_middle = ready
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    require_prior_notices(self.repo, scope, current)
                finalization = FinalizationRepository(self.paths.review_finalization_store(
                    self.parent, previous.task_id, middle))
                original_basis = {**ready.offer.handoff_basis(), "version": 1, "task_status": "in_progress",
                                  "artifact_manifest_id": "tg_artifact_manifest_" + "b" * 16}
                record = FinalizationRecord(original_basis, "reviews/original/packet.json", "a" * 64,
                    ("reviews/original/review-1.json",), ready.offer.branch, commit_message=ready.offer.commit_message)
                terminal = OriginalReviewSlots("observed", tuple(
                    OriginalReviewSlot(index, "bound", None, "completed", "saved", "matched", "ok", None)
                    for index in range(1, answers.offer.reviewers + 1)))
                with finalization.serial(initial=record) as lease, mock.patch(
                        "task_governance_tool.delegated_review_history.observe_original_review_slots", return_value=terminal):
                    settled_prior, unproved_preparation = (received, rejected), (ready, answers)
                    for observed_middle in settled_prior:
                        require_prior_notices(self.repo, scope, current)
                    for observed_middle in unproved_preparation:
                        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                            require_prior_notices(self.repo, scope, current)
                    finalization.advance(lease, originals=((str(uuid4()), "b" * 64),), registration="dispatching")
                    for observed_middle in settled_prior:
                        with self.subTest(phase=observed_middle.phase, dispatch="registration", originals="missing"):
                            with self.assertRaises(FileNotFoundError) as absent:
                                require_prior_notices(self.repo, scope, current)
                            self.assertEqual(Path(absent.exception.filename), self.repo / "reviews")
                    for observed_middle in unproved_preparation:
                        with self.subTest(phase=observed_middle.phase, dispatch="registration", preparation="unproved"):
                            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                                require_prior_notices(self.repo, scope, current)
                    finalization.advance(lease, registration="succeeded", receipt_ids=("tg_review_receipt_" + "a" * 16,))
                    finalization.advance(lease, candidate="c" * 40, commit="dispatching")
                    for observed_middle in (*settled_prior, *unproved_preparation):
                        with self.subTest(phase=observed_middle.phase, dispatch="commit"):
                            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                                require_prior_notices(self.repo, scope, current)
                finalization.path.unlink()
            residue.touch()
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(self.repo, scope, current)
            residue.unlink()
            foreign_task = "tg_task_" + "d" * 16
            wrong = replace(old, basis=replace(previous, task_id=foreign_task, target_generation=middle + 1))
            unrelated = service._journal(self.paths, self.parent, foreign_task, middle + 1)
            unrelated.create_offer(wrong)
            later = replace(current, basis=replace(current.basis, target_generation=middle + 2))
            require_prior_notices(self.repo, scope, later)
            misbound = service._journal(self.paths, self.parent, previous.task_id, middle + 1)
            misbound.create_offer(wrong)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(self.repo, scope, later)
            state = intermediate.read()
            for event, value in (("claim", self.turn), ("accepted", self.binding), ("failed", "verification_failed"),
                                 ("dispatch", str(uuid4())), ("sent", "unknown")):
                state = intermediate.advance(state, event, value)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(self.repo, scope, current)
            self.assertEqual(journal.path.read_bytes(), original)

            self.assertEqual(unused.path.read_bytes(), unused_bytes)
            self.assertEqual((journal.read().transport, journal.read().receipt), ("accepted", None))
            with self.offer_preparation() as (parser, observed_basis):
                observed_basis.return_value = successor.basis
                args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo),
                    "--directory", "reviews/changed", "--commit-message", "Review changed target",
                    "delegate", previous.task_id])
                args.records_only = False
                with mock.patch.object(service, "resolve", return_value=scope):
                    first = service.prepare_offer(self.repo, args, self.caller)
                    self.assertEqual(service.prepare_offer(self.repo, args, self.caller), first)
                    current = service._journal(self.paths, self.parent, previous.task_id, first["target_generation"])
                    preparation = self.paths.review_preparation_store(self.parent, previous.task_id, previous.target_generation)
                    effects = []

                    def run_under_lock(*unused, require_admission, **options):
                        require_admission()
                        effects.append("launch")

                    with mock.patch.object(self.service, "_handoff_enabled", return_value=True), \
                            mock.patch.object(self.service, "_reconcile", return_value=None) as reconcile, \
                            mock.patch.object(service.runner, "run_delegated_verification", side_effect=run_under_lock) as launch:
                        with mock.patch.object(type(current), "advance", side_effect=lambda before, event, value:
                                               before.advance(event, value)):
                            self.service._work_owned(self.repo, scope, current, self.host, self.turn, Future())
                        self.assertEqual(effects, ["launch"])
                        self.assertIsNone(reconcile.call_args.kwargs["prelaunch_refusal"])
                        preparation.touch()
                        self.service._work_owned(self.repo, scope, current, self.host, self.turn, Future())
                    self.assertEqual(launch.call_count, 2)
                    self.assertEqual(reconcile.call_args.kwargs["prelaunch_refusal"], "handoff_unavailable")
                    self.assertEqual(effects, ["launch"])
                self.assertEqual(journal.path.read_bytes(), original)

            # Start the material comparison without the previous fixture's proposed claim.
            self.assertEqual(current.read().phase, "claiming")
            current.path.unlink()
            # The same staged changes against an empty new HEAD are not a repair.
            preparation.unlink()
            git(fixture.repo, "commit", "--allow-empty", "--only", "-m", "Move the base only")
            changed_base = observe_staged_git_manifest(fixture.repo)
            same_change = replace(successor, basis=replace(successor.basis, target_value=changed_base.target_value,
                   target_base_revision=changed_base.target_base_revision))
            self.assertNotEqual(same_change.basis.target_value, previous.target_value)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, same_change)
            (fixture.repo / "focused.py").write_text("print('repaired')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            prepared = fixture.prepared()
            artifact = prepared.target.artifact
            proposed = replace(same_change, basis=replace(same_change.basis, target_value=artifact.target_value))
            checked = require_prior_notices(fixture.repo, scope, proposed)
            with closing(connect_initialized(target, operation_local=True, review_task_id=previous.task_id)) as con, con:
                begin_initialized_write(con, target, operation_local=True, review_task_id=previous.task_id)
                checked(con)

            package = fixture.repo / "package"
            plan = package / "config" / "verification-runner.json"
            plan.parent.mkdir(parents=True)
            (fixture.repo / ".git" / "info" / "exclude").write_text("/package/config/\n", encoding="utf-8")
            empty_plan = source_from_value(plan_payload(entries=[])).raw_blob
            plan.write_bytes(empty_plan)
            source = publisher.capture_runner_plan_authoring_source(fixture.repo, package)
            entry = entry_payload(task_id=previous.task_id, contract_revision=previous.contract_revision)
            pending = PendingDelegatedPlan(source, source_from_value(plan_payload(entries=[entry])))
            plan_target = replace(target, skill_root=package)
            original_link_check = publisher._single_link_matches
            inserts = []

            def record_receipt_before_atomic_replacement(path, **kwargs):
                result = original_link_check(path, **kwargs)
                if path.name.endswith(".tmp") and not inserts:
                    with closing(connect_initialized(target, operation_local=True, review_task_id=previous.task_id)) as con, con:
                        add_review_receipt(con, target.project, previous.task_id, reviewer="Late direct reviewer",
                                           kind="independent", verdict="pass", summary="The old basis was inspected.",
                                           database_target=target, caller=CallerIdentity(str(uuid4())),
                                           reviewer_class="human", model_state="not_applicable", skill_state="not_applicable",
                                           context_relation="external_context", review_profiles=["general"],
                                           review_lenses=["correctness"], review_methods=["review_packet_inspection"])
                    inserts.append(path)
                return result

            with mock.patch.object(publisher, "_single_link_matches", side_effect=record_receipt_before_atomic_replacement):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    pending.publish(fixture.repo, package, publication_guard=lambda:
                        service.runner._guard_delegated_plan_publication(plan_target, previous.task_id, checked))
            self.assertEqual(len(inserts), 1)
            self.assertEqual(plan.read_bytes(), empty_plan)
            self.assertEqual(list(plan.parent.iterdir()), [plan])
            counts = row_counts(fixture.db)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                service.runner._persist_launch_intent(target, prepared, self.caller, require_locked=checked)
            self.assertEqual(row_counts(fixture.db), counts)
            misbound.path.unlink()
            with self.offer_preparation() as (parser, observed_basis):
                observed_basis.return_value = replace(proposed.basis, target_generation=previous.target_generation + 4)
                args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory", "reviews/racing",
                    "--commit-message", "Resolve the old notice", "delegate", previous.task_id])
                args.records_only = False
                with mock.patch.object(service, "resolve", return_value=scope), \
                        mock.patch.object(service, "require_prior_notices", return_value=checked) as observe:
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        service.prepare_offer(self.repo, args, self.caller)
                    observe.assert_called_once()
                self.assertFalse(service._journal(self.paths, self.parent, previous.task_id,
                                                  observed_basis.return_value.target_generation).path.exists())
            self.assertEqual(journal.path.read_bytes(), original)
            # The same direct Receipt remains unexplained after notification receipt.
            journal.advance(journal.read(), "received", str(uuid4()))
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, proposed)

    def test_prior_failure_notice_requires_settled_ordinary_capture_in_an_offerless_generation(self):
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.reviews import add_review_receipt
        from task_governance_tool.storage import connect_initialized, connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture, git, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                first, failed = _launch(fixture)
            _persist_terminal(fixture, failed, branch="blocking")
            resolution = failed.resolution
            owner = first.authority.ownership
            basis = replace(self.basis, project_id=resolution.project_id, task_id=resolution.task_id,
                execution_id=owner.execution_id, execution_generation=owner.generation, target_generation=1,
                contract_revision=resolution.contract_revision, target_value=resolution.target_value,
                target_base_revision=resolution.target_base_revision, plan_digest=resolution.selected_entry_digest,
                plan_raw_digest=resolution.plan_raw_digest, runner_policy_digest=resolution.runner_policy_digest,
                runner_implementation_digest=resolution.runner_implementation_digest)
            with closing(connect_initialized_readonly(fixture.target)) as con:
                binding = read_project_binding_state(con, expected_project_id=resolution.project_id)
            old = replace(self.offer, basis=basis, attempt_id=failed.attempt.verification_runner_attempt_id,
                project_path_hash=binding.canonical_path_hash, project_binding_generation=binding.binding_generation)
            target = replace(fixture.target, binding_path_hash=old.project_path_hash,
                             binding_generation=old.project_binding_generation)
            scope = SimpleNamespace(target=target, paths=self.paths)
            journal = service._journal(self.paths, self.parent, basis.task_id, 1)
            journal.create_offer(old)
            state = journal.read()
            for event, value in (("claim", self.turn), ("accepted", self.binding), ("failed", "verification_failed"),
                                 ("dispatch", str(uuid4())), ("sent", "accepted")):
                state = journal.advance(state, event, value)
            original = journal.path.read_bytes()
            (fixture.repo / "focused.py").write_text("print('ordinary native capture')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            independent = replace(fixture.prepared(), runner_policy_digest=first.runner_policy_digest)
            capture = service.runner._persist_launch_intent(target, independent, caller=self.caller)
            self.assertEqual(capture.resolution.target_generation, 2)
            self.assertNotEqual(capture.attempt.verification_runner_attempt_id, old.attempt_id)
            self.assertFalse(service._journal(self.paths, self.parent, basis.task_id, 2).path.exists())
            next_offer = replace(old, basis=replace(basis, target_generation=3, target_value="sha256:" + "f" * 64))
            pending_counts = row_counts(fixture.db)
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                require_prior_notices(fixture.repo, scope, next_offer)
            self.assertEqual(row_counts(fixture.db), pending_counts)
            self.assertEqual(journal.path.read_bytes(), original)
            _persist_terminal(fixture, capture, branch="pass")
            self.assertIsNotNone(require_prior_notices(fixture.repo, scope, next_offer))
            captured = replace(next_offer, basis=replace(next_offer.basis,
                target_value=capture.resolution.target_value, target_base_revision=capture.resolution.target_base_revision))
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, captured)

            # A durable T2 can precede its original worker's preparation or failure transition.
            pending = service._journal(self.paths, self.parent, basis.task_id, 2)
            pending.create_offer(replace(old, basis=replace(captured.basis, target_generation=2),
                                         attempt_id=capture.attempt.verification_runner_attempt_id))
            held = pending.advance(pending.read(), "claim", self.turn)
            held = pending.advance(held, "accepted", self.binding)
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                require_prior_notices(fixture.repo, scope, next_offer)
            self.assertEqual(pending.read(), held)
            pending.path.unlink()

            orphan = self.paths.review_preparation_store(self.parent, basis.task_id, 2)
            orphan.touch()
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, next_offer)
            orphan.unlink()
            with closing(connect_initialized(target, operation_local=True, review_task_id=basis.task_id)) as con, con:
                add_review_receipt(con, target.project, basis.task_id, reviewer="Independent historical reviewer",
                    kind="independent", verdict="pass", summary="Checked the old target.",
                    database_target=target, caller=CallerIdentity(str(uuid4())),
                    reviewer_class="human", model_state="not_applicable", skill_state="not_applicable",
                    context_relation="external_context", review_profiles=["general"],
                    review_lenses=["correctness"], review_methods=["review_packet_inspection"])
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, next_offer)
            self.assertEqual(journal.path.read_bytes(), original)

    def test_manifestless_refusal_compares_the_delta_across_a_moved_base(self):
        from task_governance_tool.artifact_manifest import observe_staged_git_manifest, matches_staged_change_at_base
        from tests.test_m242_runner_service import git

        git(self.repo, "init", "--quiet")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        focused = self.repo / "focused.py"
        focused.write_text("old base\n", encoding="utf-8")
        git(self.repo, "add", "focused.py")
        git(self.repo, "commit", "-m", "Base")
        focused.write_text("staged repair\n", encoding="utf-8")
        git(self.repo, "add", "focused.py")
        prior = observe_staged_git_manifest(self.repo)

        # A new base can add an unrelated tracked file and an empty commit.
        (self.repo / "other").write_text("separate change\n", encoding="utf-8")
        git(self.repo, "add", "other")
        git(self.repo, "commit", "--only", "-m", "Advance base independently", "--", "other")
        git(self.repo, "commit", "--allow-empty", "--only", "-m", "Advance the base again")
        current = observe_staged_git_manifest(self.repo)
        self.assertNotEqual(current.target_value, prior.target_value)
        self.assertTrue(matches_staged_change_at_base(self.repo, current,
            base=prior.target_base_revision, fingerprint=prior.target_value))
        git(self.repo, "update-index", "--chmod=+x", "focused.py")
        changed = observe_staged_git_manifest(self.repo)
        self.assertFalse(matches_staged_change_at_base(self.repo, changed,
            base=prior.target_base_revision, fingerprint=prior.target_value))

    def test_legacy_verification_receipt_alone_does_not_imply_an_old_capture(self):
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.storage import (begin_initialized_write, connect_initialized,
                                                  connect_initialized_readonly, migrate_bound_database)
        from tests.test_m22_evidence_ledger_storage import initialize_v17_verification_fixture
        from tests.test_m242_runner_service import row_counts

        with TemporaryDirectory() as folder:
            target, task_id, _ = initialize_v17_verification_fixture(Path(folder))
            migrate_bound_database(target)
            project_id = target.project.project_id
            with closing(connect_initialized_readonly(target)) as connection:
                binding = read_project_binding_state(connection, expected_project_id=project_id)
                original = observe_original_runner(connection, project_id, task_id, 1)
                self.assertEqual((original.state, original.reason), ("absent", "no_native_capture"))
            target = replace(target, binding_path_hash=binding.canonical_path_hash,
                             binding_generation=binding.binding_generation)
            scope = SimpleNamespace(target=target, paths=self.paths)
            proposal = replace(self.offer, basis=replace(self.basis, project_id=project_id, task_id=task_id,
                                                        target_generation=2),
                               project_path_hash=binding.canonical_path_hash,
                               project_binding_generation=binding.binding_generation)
            repo = target.project.canonical_repo
            unchanged = row_counts(target.db_path)
            require_locked = require_prior_notices(repo, scope, proposal)
            with closing(connect_initialized(target)) as connection, connection:
                begin_initialized_write(connection, target)
                require_locked(connection)
            collided = replace(proposal, basis=replace(proposal.basis, target_generation=1))
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(repo, scope, collided)
            self.assertEqual(row_counts(target.db_path), unchanged)

    def test_prior_admission_accepts_migrated_manual_completion_with_no_execution_link(self):
        from task_governance_tool import storage
        from task_governance_tool.completion_history_repository import read_completion_cycle_for_target
        from task_governance_tool.prior_notice_admission import _native_completion, require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from tests.test_task_ownership_migration import schema23_runtime
        from tests.test_m242_runner_service import row_counts
        from tests.verification_receipt_test_support import (
            add_task, completion, initialize, payload, run_taskgov, seed_current_review_evidence, target_for,
        )

        with TemporaryDirectory() as folder:
            with schema23_runtime():
                repo, db = initialize(Path(folder))
                task_id = add_task(db, repo, verification="", verification_not_required_reason="No executable change")["task_id"]
                old_generation = seed_current_review_evidence(db, repo, task_id)
                result = completion(db, repo, task_id)
                self.assertEqual(result.returncode, 0, result.stdout)
            with closing(storage.connect(db)) as con:
                storage.apply_migrations(con)
                self.assertEqual(storage.current_schema_version(con), 40)
                binding = read_project_binding_state(con)
                historical = read_completion_cycle_for_target(con, project_id=binding.project_id,
                    task_id=task_id, target_generation=old_generation)
                self.assertEqual((historical[0].origin, historical[0].completeness, historical[1]),
                                 ("native_done", "complete", None))
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    _native_completion(con, binding.project_id, task_id, old_generation)

            args = ("--repo", str(repo), "--db", str(db), "--json")
            result = run_taskgov("task", "edit", task_id, *args, "--status", "in_progress", "--reopen-reason", "New authorized work")
            self.assertEqual(result.returncode, 0, result.stdout)
            shown = payload(run_taskgov("task", "show", task_id, *args, "--read-only"))["data"]
            owner = shown["task"]["ownership"]
            target = replace(target_for(db, repo), binding_path_hash=binding.canonical_path_hash,
                             binding_generation=binding.binding_generation)
            paths = canonical_state_paths(repo / "skill", repo=repo)
            scope = SimpleNamespace(target=target, paths=paths)
            basis = replace(self.basis, project_id=binding.project_id, task_id=task_id,
                execution_id=owner["execution_id"], execution_generation=owner["generation"],
                contract_revision=shown["contract"]["revision"] if shown["contract"] is not None else 0,
                target_generation=shown["task"]["review_target_generation"] + 1)
            offer = replace(self.offer, basis=basis, parent_id=owner["owner_session_id"],
                project_path_hash=binding.canonical_path_hash, project_binding_generation=binding.binding_generation)
            before = row_counts(db)
            checked = require_prior_notices(repo, scope, offer)
            with closing(storage.connect_initialized(target)) as con, con:
                storage.begin_initialized_write(con, target)
                checked(con)
            self.assertEqual(row_counts(db), before)
            self.assertFalse(paths.review_wait_root.exists())

            recent_generation = seed_current_review_evidence(db, repo, task_id, fingerprint="sha256:" + "e" * 64)
            result = completion(db, repo, task_id)
            self.assertEqual(result.returncode, 0, result.stdout)
            with closing(storage.connect(db)) as con:
                recent = read_completion_cycle_for_target(con, project_id=binding.project_id, task_id=task_id,
                                                          target_generation=recent_generation)
                self.assertEqual(recent[1], owner["execution_id"])
                with mock.patch("task_governance_tool.prior_notice_admission.read_completion_cycle_for_target",
                                return_value=(recent[0], None, recent[2])):
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        _native_completion(con, binding.project_id, task_id, recent_generation, allow_unlinked_history=True)

    def test_migrated_partial_completion_is_audit_only_during_successor_admission(self):
        from tests.test_completion_cycle_history import make_v14_target, seed_v14_tasks
        from tests.verification_receipt_test_support import payload, run_taskgov
        from task_governance_tool import storage
        from task_governance_tool.completion_history_repository import read_completion_cycle_for_target
        from task_governance_tool.prior_notice_admission import _native_completion, require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state

        with TemporaryDirectory() as folder:
            target = make_v14_target(Path(folder))
            task = seed_v14_tasks(target, variants=("external_revision",), include_ready=False)["external_revision"]
            with closing(storage.connect(target.db_path)) as con:
                con.execute("UPDATE tasks SET review_target_kind='external_revision', "
                            "review_target_value=completion_evidence_revision, review_target_generation=1 WHERE task_id=?", (task,))
                con.commit()
            storage.migrate_bound_database(target)
            project = target.project.project_id
            tables = ("review_receipts", "artifact_manifests", "verification_runner_attempts", "review_continuations")
            with closing(storage.connect_initialized_readonly(target)) as con:
                binding = read_project_binding_state(con, expected_project_id=project)
                history = read_completion_cycle_for_target(con, project_id=project, task_id=task, target_generation=1)
                self.assertEqual((history[0].origin, history[0].completeness, history[1]),
                                 ("legacy_current_done", "partial", None))
                self.assertIsNone(_native_completion(con, project, task, 1))
                self.assertEqual(tuple(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables),
                                 (0, 0, 0, 0))
                self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])

            repo = Path(target.project.canonical_repo)
            args = ("--repo", str(repo), "--db", str(target.db_path), "--json")
            result = run_taskgov("task", "edit", task, *args, "--status", "in_progress",
                                 "--reopen-reason", "A new independently verified change")
            self.assertEqual(result.returncode, 0, result.stdout)
            shown = payload(run_taskgov("task", "show", task, *args, "--read-only"))["data"]
            owner = shown["task"]["ownership"]
            target = replace(target, binding_path_hash=binding.canonical_path_hash,
                             binding_generation=binding.binding_generation)
            paths = canonical_state_paths(repo / "skill", repo=repo)
            scope = SimpleNamespace(target=target, paths=paths)
            basis = replace(self.basis, project_id=project, task_id=task, execution_id=owner["execution_id"],
                execution_generation=owner["generation"], contract_revision=shown["contract"]["revision"] if shown["contract"] else 0,
                target_generation=shown["task"]["review_target_generation"] + 1)
            proposal = replace(self.offer, basis=basis, parent_id=owner["owner_session_id"],
                project_path_hash=binding.canonical_path_hash, project_binding_generation=binding.binding_generation)
            require_locked = require_prior_notices(repo, scope, proposal)
            with closing(storage.connect_initialized(target)) as con, con:
                storage.begin_initialized_write(con, target)
                require_locked(con)
            self.assertFalse(paths.review_wait_root.exists())

            # The audit cannot settle an unresolved claimed operation. A
            # genuinely unused reservation remains independently harmless.
            paths.review_wait_root.mkdir(parents=True)
            residue = service._journal(paths, proposal.parent_id, task, 1)
            residue.create_offer(replace(proposal, basis=replace(basis, target_generation=1)))
            residue.advance(residue.read(), "claim", self.turn)
            self.assertTrue(residue.path.exists())
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                require_prior_notices(repo, scope, proposal)
            with closing(storage.connect_initialized_readonly(target)) as con:
                self.assertEqual(read_completion_cycle_for_target(con, project_id=project, task_id=task,
                                                                 target_generation=1), history)

    def test_prior_owners_standalone_wait_prevents_new_admission_without_an_offer(self):
        from tests.m14_test_support import run_taskgov_internal
        from tests.test_m242_runner_service import RunnerServiceFixture, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.review_wait_basis_repository import read_wait_basis
        from task_governance_tool.review_wait_runtime.managed_wait import basis_digest
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding
        from task_governance_tool.storage import connect_initialized_readonly

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            successor = CallerIdentity(str(uuid4()))
            with (mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller),
                  mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller)):
                _, intent = _launch(fixture)
            _persist_terminal(fixture, intent, branch="pass")
            target = fixture.target
            project = target.project.project_id
            task = fixture.task_id
            with closing(connect_initialized_readonly(target)) as con:
                native = read_wait_basis(con, project_id=project, task_id=task)
                placement = read_project_binding_state(con, expected_project_id=project)
            fields = {key: native[key] for key in WaitBinding.__dataclass_fields__ if key != "wait_id"}
            wait = WaitBinding(wait_id="historical-request", **fields)
            paths = canonical_state_paths(target.skill_root, repo=fixture.repo)
            paths.review_wait_root.mkdir(parents=True)
            request = RequestRepository(paths.review_wait_request_store(self.parent, task))
            with request.serial(create=True) as lease:
                request.append(lease, RequestRecord(basis_digest(wait), self.turn, ((str(uuid4()), str(uuid4())),)))
                recorded = request.advance(lease, "created", automation_id="retained-fixture-timer")
            original_bytes = request.path.read_bytes()
            for path in (paths.delegated_verification_store, paths.review_preparation_store, paths.review_finalization_store):
                self.assertFalse(path(self.parent, task, wait.target_generation).exists())
            target = replace(target, binding_path_hash=placement.canonical_path_hash,
                             binding_generation=placement.binding_generation)
            scope = SimpleNamespace(target=target, paths=paths)
            (fixture.repo / "focused.py").write_text("print('new stage')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            material = fixture.prepared().target.artifact
            basis = replace(self.basis, project_id=project, task_id=task, execution_id=wait.execution_id,
                execution_generation=wait.ownership_generation, contract_revision=wait.contract_revision,
                target_generation=wait.target_generation + 1, target_value=material.target_value,
                target_base_revision=material.target_base_revision)
            offer = replace(self.offer, basis=basis, project_path_hash=target.binding_path_hash,
                            project_binding_generation=target.binding_generation)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, offer)

            def edit(actor, *args):
                with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=actor):
                    result = run_taskgov_internal("task", "edit", "--repo", str(fixture.repo), "--db", str(fixture.db),
                        task, *args, "--json", maintenance_enabled=False)
                self.assertEqual(result.returncode, 0, result.stdout)

            edit(self.caller, "--status", "paused", "--pause-reason", "Transfer active work")
            edit(successor, "--status", "in_progress")
            owner = fixture.authority().ownership
            self.assertEqual((owner.owner_session_id, owner.execution_id), (successor.require(), wait.execution_id))
            candidate = replace(offer, parent_id=successor.require(),
                                basis=replace(basis, execution_generation=owner.generation))
            counts = row_counts(fixture.db)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, candidate)
            self.assertEqual((request.read()[1], request.path.read_bytes()), (recorded, original_bytes))
            self.assertEqual(row_counts(fixture.db), counts)

    def test_transferred_closed_standalone_wait_uses_its_retained_controller(self):
        self.check_closed_standalone_wait_after_ownership_change(retain_controller=True)

    def test_closed_standalone_wait_before_controller_survives_ownership_change(self):
        for same_parent in (False, True):
            with self.subTest(same_parent=same_parent):
                self.check_closed_standalone_wait_after_ownership_change(
                    retain_controller=False, same_parent=same_parent)

    def test_relocated_closed_wait_requires_retained_wait_binding_even_with_an_old_offer(self):
        for retain_controller in (False, True):
            with self.subTest(retain_controller=retain_controller):
                self.check_closed_standalone_wait_after_ownership_change(
                    retain_controller=retain_controller, same_parent=True, relocate=True)

    def check_closed_standalone_wait_after_ownership_change(self, *, retain_controller, same_parent=False,
                                                           relocate=False):
        from tests import test_review_wait_managed as wait_fixture
        from tests.m14_test_support import run_taskgov_internal
        from tests.test_m242_runner_service import RunnerServiceFixture, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal
        from tests.test_project_identity_bindings import apply_rebind, rebound_target
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.review_wait_basis_repository import read_wait_basis
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding
        from task_governance_tool.review_wait_runtime.review_wait_direct_repository import marker_path
        from task_governance_tool.storage import begin_initialized_write, connect_initialized, connect_initialized_readonly

        waiting = wait_fixture.ManagedFlowTests()
        self.addCleanup(waiting.doCleanups)
        waiting.setUp()
        former = CallerIdentity(wait_fixture.PARENT)
        successor = former if same_parent else CallerIdentity(str(uuid4()))
        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            with (mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=former),
                  mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=former)):
                _, intent = _launch(fixture)
            _persist_terminal(fixture, intent, branch="pass")
            target, task = fixture.target, fixture.task_id
            project = target.project.project_id
            with closing(connect_initialized_readonly(target)) as con:
                native = read_wait_basis(con, project_id=project, task_id=task)
                placement = read_project_binding_state(con, expected_project_id=project)
            native_wait = {key: native[key] for key in WaitBinding.__dataclass_fields__ if key != "wait_id"}
            binding = WaitBinding(wait_id="retained-wait", **native_wait)
            target = replace(target, binding_path_hash=placement.canonical_path_hash,
                             binding_generation=placement.binding_generation)
            waiting.paths = canonical_state_paths(target.skill_root, repo=fixture.repo)
            waiting.paths.fixed_root.mkdir(parents=True, exist_ok=True)
            waiting.basis = binding
            session_factory = waiting.session._session

            def before_direct_start(*args, **kwargs):
                session = session_factory(*args, **kwargs)

                def handle(operation, *inner, **options):
                    if operation == "direct_delete_start":
                        return {"ok": False}
                    return session.handle(operation, *inner, **options)

                return SimpleNamespace(handle=handle)

            if retain_controller:
                with mock.patch.object(waiting.session, "_session", side_effect=before_direct_start):
                    waiting.call(task_id=task)
            else:
                class Interrupted(BaseException):
                    pass

                with mock.patch.object(waiting.session, "_session", side_effect=Interrupted):
                    with self.assertRaises(Interrupted):
                        waiting.call(task_id=task)
                self.assertEqual(waiting.call("stop", task_id=task)["status"], "stopped")
            self.assertEqual(waiting.effects, ["create", "delete"])
            paths = waiting.paths
            request_store = RequestRepository(paths.review_wait_request_store(former.require(), task))
            request = request_store.read()[1]
            controller = paths.review_wait_store(request.automation_id)
            direct = marker_path(controller)
            self.assertEqual(request.phase, "closed")
            self.assertEqual(controller.is_file(), retain_controller)
            self.assertFalse(direct.exists())
            for locate in (paths.delegated_verification_store, paths.review_preparation_store):
                self.assertFalse(locate(former.require(), task, binding.target_generation).exists())
            def retained_state():
                return (request_store.path.read_bytes(), controller.read_bytes() if controller.is_file() else None,
                        row_counts(fixture.db))

            before = retained_state()

            (fixture.repo / "focused.py").write_text("print('new stage from the next owner')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            material = fixture.prepared().target.artifact
            basis = replace(self.basis, project_id=project, task_id=task, execution_id=binding.execution_id,
                execution_generation=binding.ownership_generation, contract_revision=binding.contract_revision,
                target_generation=binding.target_generation + 1, target_value=material.target_value,
                target_base_revision=material.target_base_revision)
            offer = replace(self.offer, basis=basis, parent_id=former.require(), project_path_hash=target.binding_path_hash,
                            project_binding_generation=target.binding_generation)
            scope = SimpleNamespace(target=target, paths=paths)
            self.assertTrue(callable(require_prior_notices(fixture.repo, scope, offer)))

            if relocate:
                old_basis = replace(basis, target_generation=binding.target_generation,
                                    target_value=binding.target_value, target_base_revision=binding.target_base_revision)
                old_offer = replace(offer, basis=old_basis, directory="reviews/old-reservation",
                                    attempt_id=service.runner.new_delegated_runner_attempt_id(),
                                    notification_id=str(uuid4()))
                old_store = DelegationRepository(paths.delegated_verification_store(
                    former.require(), task, old_basis.target_generation))
                old_store.create_offer(old_offer)
                old_bytes = old_store.path.read_bytes()
                self.assertTrue(callable(require_prior_notices(fixture.repo, scope, offer)))
                moved = rebound_target(target)
                update = apply_rebind(target, moved)
                moved = replace(moved, binding_path_hash=update.canonical_path_hash,
                                binding_generation=update.binding_generation)
                moved_scope = SimpleNamespace(target=moved, paths=paths)
                proposal = replace(offer, project_path_hash=update.canonical_path_hash,
                                   project_binding_generation=update.binding_generation)
                if retain_controller:
                    checked = require_prior_notices(fixture.repo, moved_scope, proposal)
                    with closing(connect_initialized(moved)) as con, con:
                        begin_initialized_write(con, moved)
                        checked(con)
                else:
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        require_prior_notices(fixture.repo, moved_scope, proposal)
                self.assertEqual((retained_state(), old_store.path.read_bytes()), (before, old_bytes))
                return

            def edit(actor, *args):
                with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=actor):
                    result = run_taskgov_internal("task", "edit", "--repo", str(fixture.repo), "--db", str(fixture.db),
                        task, *args, "--json", maintenance_enabled=False)
                self.assertEqual(result.returncode, 0, result.stdout)

            edit(former, "--status", "paused", "--pause-reason", "Transfer active work")
            edit(successor, "--status", "in_progress")
            owner = fixture.authority().ownership
            self.assertEqual((owner.owner_session_id, owner.execution_id), (successor.require(), binding.execution_id))
            self.assertGreater(owner.generation, binding.ownership_generation)
            candidate = replace(offer, parent_id=successor.require(),
                                basis=replace(basis, execution_generation=owner.generation))
            checked, confirm = service.files.observe_handoff_read(
                fixture.repo, lambda: require_prior_notices(fixture.repo, scope, candidate),
                branch=service.git.branch(fixture.repo))
            with closing(connect_initialized(target)) as con, con:
                begin_initialized_write(con, target)
                checked(con)
                confirm()
            self.assertEqual(retained_state(), before)

            companion = direct.with_name(direct.name + "-wal")
            companion.write_bytes(b"interrupted")
            with self.assertRaisesRegex(service.files.HandoffError, "handoff_file_changed"):
                confirm()
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, candidate)
            self.assertEqual(companion.read_bytes(), b"interrupted")

    def test_same_placement_closed_direct_wait_requires_earlier_native_target(self):
        from tests import test_review_wait_managed as wait_fixture
        from tests.m14_test_support import run_taskgov_internal
        from tests.test_m242_runner_service import RunnerServiceFixture, row_counts
        from tests.test_m243c_runner_gate import _persist_terminal
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.review_wait_basis_repository import read_wait_basis
        from task_governance_tool.review_wait_runtime.continuation_cleanup_repository import read_bound_effects
        from task_governance_tool.review_wait_runtime.request_repository import RequestRepository
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding
        from task_governance_tool.storage import begin_initialized_write, connect_initialized, connect_initialized_readonly

        folder = Path(self.enterContext(TemporaryDirectory()))
        fixture = RunnerServiceFixture(folder)
        caller = CallerIdentity(wait_fixture.PARENT)
        task = fixture.task_id
        with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=caller):
            started = run_taskgov_internal("task", "edit", "--repo", str(fixture.repo), "--db", str(fixture.db),
                task, "--status", "in_progress", "--json", maintenance_enabled=False)
        self.assertEqual(started.returncode, 0, started.stdout)
        previous_core = folder / "before-capture.sqlite"
        with closing(sqlite3.connect(fixture.db)) as source, closing(sqlite3.connect(previous_core)) as backup:
            source.backup(backup)

        intent = service.runner._persist_launch_intent(fixture.target, fixture.prepared(), caller=caller)
        _persist_terminal(fixture, intent, branch="pass")
        project = intent.resolution.project_id
        with closing(connect_initialized_readonly(fixture.target)) as con:
            native = read_wait_basis(con, project_id=project, task_id=task)
        binding = WaitBinding(wait_id="retained-direct-wait", **{
            key: native[key] for key in WaitBinding.__dataclass_fields__ if key != "wait_id"
        })
        target = replace(fixture.target, binding_path_hash=binding.project_path_hash,
                         binding_generation=binding.project_binding_generation)
        paths = canonical_state_paths(target.skill_root, repo=fixture.repo)
        scope = SimpleNamespace(target=target, paths=paths)

        waiting = wait_fixture.ManagedFlowTests()
        self.addCleanup(waiting.doCleanups)
        waiting.setUp()
        waiting.paths = paths
        waiting.basis = binding
        paths.fixed_root.mkdir(parents=True, exist_ok=True)
        reply = waiting.call(task_id=task)
        self.assertEqual(reply.get("status"), "waiting", reply)
        store = RequestRepository(paths.review_wait_request_store(caller.require(), task))
        request = store.read()[1]
        waiting.ended()

        def direct_effect():
            return read_bound_effects(paths, caller.require(), task, request)[1]

        waiting.until(lambda: direct_effect().worker_stopped_at is not None)
        self.assertEqual(direct_effect().timer_phase, "deleted")
        self.assertEqual(binding.target_generation, 1)
        request_bytes = store.path.read_bytes()

        (fixture.repo / "focused.py").write_text("print('next material')\n", encoding="utf-8")
        git(fixture.repo, "add", "--", "focused.py")
        material = fixture.prepared().target.artifact
        basis = replace(self.basis, project_id=project, task_id=task, execution_id=binding.execution_id,
            execution_generation=binding.ownership_generation, contract_revision=binding.contract_revision,
            target_generation=binding.target_generation + 1, target_value=material.target_value,
            target_base_revision=material.target_base_revision)
        offer = replace(self.offer, basis=basis, parent_id=caller.require(),
                        project_path_hash=binding.project_path_hash,
                        project_binding_generation=binding.project_binding_generation)
        confirm = require_prior_notices(fixture.repo, scope, offer)
        with closing(connect_initialized(target)) as con, con:
            begin_initialized_write(con, target)
            confirm(con)

        with closing(sqlite3.connect(previous_core)) as backup, closing(sqlite3.connect(fixture.db)) as restored:
            backup.backup(restored)
        restored_generation = fixture.authority().task["review_target_generation"]
        self.assertEqual(restored_generation + 1, binding.target_generation)
        counts = row_counts(fixture.db)
        with closing(connect_initialized(target)) as con, con:
            begin_initialized_write(con, target)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                confirm(con)
        collision = replace(offer, basis=replace(basis, target_generation=restored_generation + 1))
        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
            require_prior_notices(fixture.repo, scope, collision)
        self.assertEqual((store.read()[1], store.path.read_bytes(), row_counts(fixture.db)),
                         (request, request_bytes, counts))

    def test_closed_wait_history_uses_verified_old_owner_target_and_relocated_binding(self):
        from task_governance_tool.prior_notice_admission import RecordedHistoricalWait
        from task_governance_tool.review_wait_runtime.review_wait_controller import WaitBinding
        from task_governance_tool.storage import connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture, row_counts
        from tests.test_m243c_runner_gate import _launch
        from tests.test_project_identity_bindings import apply_rebind, rebound_target

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                prepared, intent = _launch(fixture)
            old_target = fixture.target
            owner = prepared.authority.ownership
            original = intent.resolution
            binding = WaitBinding("test-wait", original.project_id, old_target.project.canonical_path_hash, 1,
                original.task_id, owner.execution_id, original.contract_revision, "git_snapshot", original.target_value,
                original.target_base_revision, original.target_generation, original.artifact_manifest_id,
                self.parent, owner.generation)
            relocated = rebound_target(old_target)
            updated = apply_rebind(old_target, relocated)
            self.assertEqual(updated.binding_generation, 2)
            before = row_counts(fixture.db)
            with closing(connect_initialized_readonly(relocated)) as con:
                self.assertEqual(RecordedHistoricalWait(binding).core_facts(con), binding)
                for incorrect in (replace(binding, project_path_hash=updated.canonical_path_hash),
                                  replace(binding, parent_thread_id=str(uuid4())),
                                  replace(binding, target_value="sha256:" + "0" * 64)):
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        RecordedHistoricalWait(incorrect).core_facts(con)
            self.assertEqual(row_counts(fixture.db), before)

    def test_prior_request_read_distinguishes_blank_wait_root_from_companion(self):
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
        from task_governance_tool.storage import connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            project_id = fixture.target.project.project_id
            with closing(connect_initialized_readonly(fixture.target)) as connection:
                binding = read_project_binding_state(connection, expected_project_id=project_id)
            paths = canonical_state_paths(fixture.target.skill_root, repo=fixture.repo)
            scope = SimpleNamespace(target=fixture.target, paths=paths)
            proposal = replace(self.offer, basis=replace(self.basis, project_id=project_id, task_id=fixture.task_id),
                               project_path_hash=binding.canonical_path_hash,
                               project_binding_generation=binding.binding_generation)
            request_path = paths.review_wait_request_store(self.parent, fixture.task_id)
            self.assertFalse(request_path.parent.exists())
            self.assertTrue(callable(require_prior_notices(fixture.repo, scope, proposal)))
            self.assertFalse(request_path.parent.exists())
            request_path.parent.mkdir(parents=True)
            companion = request_path.with_name(request_path.name + "-wal")
            companion.write_bytes(b"retained request companion")
            with self.assertRaisesRegex(RepositoryError, "state_unreadable"):
                require_prior_notices(fixture.repo, scope, proposal)
            self.assertFalse(request_path.exists())
            self.assertEqual(companion.read_bytes(), b"retained request companion")

    def test_explicit_rereview_preserves_same_change_already_seen_on_another_base(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.storage import begin_initialized_write, connect_initialized, connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture, git, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                first, old = _launch(fixture)
            _persist_terminal(fixture, old, branch="pass")
            resolution = old.resolution
            with closing(connect_initialized_readonly(fixture.target)) as connection:
                binding = read_project_binding_state(connection, expected_project_id=resolution.project_id)
            target = replace(fixture.target, binding_path_hash=binding.canonical_path_hash,
                             binding_generation=binding.binding_generation)
            scope = SimpleNamespace(target=target, paths=self.paths)
            git(fixture.repo, "commit", "--quiet", "--allow-empty", "--only", "-m", "Advance the base only")
            current = replace(fixture.prepared(), runner_policy_digest=first.runner_policy_digest)
            self.assertNotEqual(current.target.artifact.target_base_revision, resolution.target_base_revision)
            basis = replace(self.basis, project_id=resolution.project_id, task_id=resolution.task_id,
                execution_id=first.authority.ownership.execution_id, execution_generation=first.authority.ownership.generation,
                contract_revision=resolution.contract_revision, target_generation=2,
                target_base_revision=current.target.artifact.target_base_revision,
                target_value=current.target.artifact.target_value)
            proposed = replace(self.offer, basis=basis, project_path_hash=binding.canonical_path_hash,
                               project_binding_generation=binding.binding_generation, auto_finalize=True,
                               worker_review=WorkerReviewGrant("fixture", "high"),
                               commit_message="Review the staged change")
            unchanged = row_counts(fixture.db)
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, proposed)
            self.assertEqual(row_counts(fixture.db), unchanged)

            # A direct native capture can precede an explicitly selected re-review.
            captured = service.runner._persist_launch_intent(target, current, caller=self.caller)
            self.assertEqual((captured.resolution.target_generation, captured.resolution.target_value),
                             (basis.target_generation, basis.target_value))
            _persist_terminal(fixture, captured, branch="pass")
            explicit = replace(proposed, basis=replace(basis, target_generation=3), rereview_of_generation=2)
            unchanged = row_counts(fixture.db)
            checked = require_prior_notices(fixture.repo, scope, explicit)
            with closing(connect_initialized(target)) as connection, connection:
                begin_initialized_write(connection, target)
                checked(connection)
            self.assertEqual(row_counts(fixture.db), unchanged)

    def test_historical_review_publication_can_precede_the_current_branch_tip(self):
        from task_governance_tool import review_finalization_git as finalization_git
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.git_snapshot import capture_git_snapshot, GitSnapshotError
        from tests.test_m242_runner_service import git

        git(self.repo, "init", "--quiet")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        material = self.repo / "tracked"
        material.write_text("base\n", encoding="utf-8")
        git(self.repo, "add", "tracked")
        git(self.repo, "commit", "-m", "Base")
        material.write_text("reviewed\n", encoding="utf-8")
        git(self.repo, "add", "tracked")
        old = capture_git_snapshot(self.repo)
        branch = finalization_git.branch(self.repo)
        git(self.repo, "commit", "-m", "Reviewed publication")
        published = git(self.repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
        git(self.repo, "commit", "--allow-empty", "-m", "Later branch history")

        arguments = dict(revision=published, base=old.base_revision, fingerprint=old.fingerprint, expected_branch=branch)
        finalization_git.require_historical_publication(self.repo, **arguments)
        with self.assertRaisesRegex(finalization_git.FinalizationGitError, "review_target_mismatch"):
            finalization_git.require_published_revision(self.repo, expected_branch=branch, revision=published)
        git(self.repo, "branch", "different-history", old.base_revision)
        with self.assertRaises(GitSnapshotError):
            finalization_git.require_historical_publication(
                self.repo, **{**arguments, "expected_branch": "refs/heads/different-history"})

        local_ref = "refs/heads/prior-publication"
        git(self.repo, "symbolic-ref", local_ref, branch)

        def read_publication():
            terminal = files.observe_historical_ref(self.repo, local_ref)
            finalization_git.require_historical_publication(self.repo, **{**arguments, "expected_branch": terminal})

        _, confirm = files.observe_handoff_read(self.repo, read_publication)
        confirm()
        original_observation = files.observe_git_ignore_inputs

        def change_reference_before_observation(*args, **options):
            git(self.repo, "symbolic-ref", local_ref, "refs/heads/different-history")
            return original_observation(*args, **options)

        with mock.patch.object(files, "observe_git_ignore_inputs", side_effect=change_reference_before_observation):
            with self.assertRaisesRegex(files.HandoffError, "handoff_file_changed"):
                files.observe_handoff_read(self.repo, read_publication)
        with self.assertRaisesRegex(files.HandoffIgnoreUnavailable, "handoff_ignore_required"):
            confirm()

    def test_historical_publication_absence_is_rechecked_at_the_first_missing_entry(self):
        from task_governance_tool import review_finalization_git as finalization_git
        from task_governance_tool import review_handoff_transport as files
        from task_governance_tool.prior_notice_admission import _publication_path_reserved
        from tests.test_m242_runner_service import git

        git(self.repo, "init", "--quiet")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        git(self.repo, "commit", "--allow-empty", "-m", "Base")
        branch = finalization_git.branch(self.repo)
        offer = replace(self.offer, directory="historical-reviews/missing-round/output")
        output = self.repo / offer.directory
        output.parent.parent.mkdir()

        def read_publication():
            return _publication_path_reserved(self.repo, offer)

        reserved, confirm = files.observe_handoff_read(self.repo, read_publication, branch=branch)
        self.assertFalse(reserved)
        confirm()
        output.mkdir(parents=True)
        (output / "packet.json").write_text("{}", encoding="utf-8")
        self.assertTrue(read_publication())
        with self.assertRaisesRegex(files.HandoffError, "handoff_file_changed"):
            confirm()

    def test_historical_finalization_read_distinguishes_busy_and_mismatched_journals(self):
        from task_governance_tool.prior_notice_admission import _read_finalization_history
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository

        path = self.paths.review_finalization_store(self.parent, self.basis.task_id, self.basis.target_generation)
        basis = {**self.offer.handoff_basis(), "version": 1, "task_status": "in_progress",
                 "artifact_manifest_id": "tg_artifact_manifest_" + "b" * 16}
        record = FinalizationRecord(basis, "reviews/g1/packet.json", "a" * 64,
            ("reviews/g1/review-1.json", "reviews/g1/review-2.json"), self.offer.branch)
        with FinalizationRepository(path).serial(initial=record):
            with closing(sqlite3.connect(path)) as writer:
                writer.execute("BEGIN EXCLUSIVE")
                with self.assertRaisesRegex(service.files.HandoffError, "database_busy"):
                    _read_finalization_history(path)
                writer.rollback()
            self.assertEqual(_read_finalization_history(path), (record, (record,)))
        path.write_bytes(b"not a valid finalization journal")
        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
            _read_finalization_history(path)

    def test_prior_failure_notice_waits_for_runner_cleanup_after_intervening_notice(self):
        from task_governance_tool.delegated_verification_repository import DelegationRepository, Progress
        from task_governance_tool.prior_notice_admission import require_prior_notices
        from task_governance_tool.project_binding_repository import read_project_binding_state
        from task_governance_tool.review_finalization_subject import reserve_offer_subject
        from task_governance_tool.review_handoff_continuation import _digest
        from task_governance_tool.review_wait_runtime.managed_wait import ManagedWait
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository
        from task_governance_tool.storage import begin_initialized_write, connect_initialized, connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture, git, row_counts
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            ignored = fixture.repo / ".git/info/exclude"
            ignored.write_text(ignored.read_text(encoding="utf-8") + "\n/reviews/\n", encoding="utf-8")
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                first, failed = _launch(fixture)
            _persist_terminal(fixture, failed, branch="blocking")
            owner = first.authority.ownership
            with closing(connect_initialized_readonly(fixture.target)) as con:
                binding = read_project_binding_state(con)

            def journal(intent, directory, reason):
                r = intent.resolution
                basis = DelegatedRunnerBasis(r.project_id, r.task_id, owner.execution_id, owner.generation,
                    r.contract_revision, r.target_generation, r.target_value, r.target_base_revision,
                    r.selected_entry_digest, r.plan_raw_digest, r.runner_implementation_digest, r.runner_policy_digest)
                offer = replace(self.offer, basis=basis, directory=directory,
                    attempt_id=intent.attempt.verification_runner_attempt_id, notification_id=str(uuid4()),
                    project_path_hash=binding.canonical_path_hash, project_binding_generation=binding.binding_generation)
                store = service._journal(self.paths, self.parent, basis.task_id, basis.target_generation)
                store.create_offer(offer)
                progress = store.read()
                for event, value in (("claim", self.turn), ("accepted", self.binding), ("failed", reason),
                                     ("dispatch", str(uuid4()))):
                    progress = store.advance(progress, event, value)
                return store, progress

            old, pending = journal(failed, "reviews/g1", "verification_failed")
            old.advance(pending, "sent", "accepted")
            target = replace(fixture.target, binding_path_hash=binding.canonical_path_hash,
                             binding_generation=binding.binding_generation)
            scope = SimpleNamespace(target=target, paths=self.paths)
            (fixture.repo / "focused.py").write_text("print('intervening Runner')\n", encoding="utf-8")
            git(fixture.repo, "add", "--", "focused.py")
            next_input = replace(fixture.prepared(), runner_policy_digest=first.runner_policy_digest)
            capture = service.runner._persist_launch_intent(target, next_input, caller=self.caller)
            middle, dispatched = journal(capture, "reviews/g2", "verification_unknown")
            self.assertEqual(dispatched.offer.basis.target_generation, 2)
            received = dispatched.advance("sent", "accepted").advance("received", str(uuid4()))
            unknown = dispatched.advance("sent", "unknown")
            received_after_unknown = unknown.advance("received", str(uuid4()))
            rejected = middle.advance(dispatched, "sent", "rejected")
            candidate = replace(rejected.offer, directory="reviews/g3", commit_message="Review repaired inputs",
                basis=replace(rejected.offer.basis, target_generation=3, target_value="sha256:" + "f" * 64))
            before = old.path.read_bytes(), middle.path.read_bytes()
            original_read = DelegationRepository.read
            before_counts = row_counts(fixture.db)
            def earlier_state(state):
                return mock.patch.object(DelegationRepository, "read", autospec=True,
                    side_effect=lambda store: state if store.path == middle.path else original_read(store))

            for state in (received, rejected):
                with self.subTest(transport=state.transport), mock.patch.object(DelegationRepository, "read", autospec=True,
                        side_effect=lambda repo: state if repo.path == middle.path else original_read(repo)):
                    with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                        require_prior_notices(fixture.repo, scope, candidate)
                    with self.offer_preparation() as (parser, observed_basis):
                        observed_basis.return_value = candidate.basis
                        args = parser.parse_args(["prepare-finalization", "--repo", str(fixture.repo),
                            "--directory", candidate.directory, "--commit-message", candidate.commit_message,
                            "delegate", candidate.basis.task_id])
                        args.records_only = False
                        with mock.patch.object(service, "resolve", return_value=scope):
                            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                                service.prepare_offer(fixture.repo, args, self.caller)
            self.assertEqual(row_counts(fixture.db), before_counts)
            reserved = service._journal(self.paths, self.parent, candidate.basis.task_id, 3)
            self.assertFalse(reserved.path.exists())
            self.assertFalse((fixture.repo / candidate.directory).exists())
            # A reservation already returned to the parent still needs a fresh native claim check.
            reserve_offer_subject(self.paths, candidate)
            launches = []

            def run_under_lock(*unused, require_admission, **options):
                proof = require_admission()
                with closing(connect_initialized(target)) as connection, connection:
                    begin_initialized_write(connection, target)
                    proof.require_locked(connection)
                launches.append("T1")

            def claim(name):
                offered = DelegationRepository(reserved.path.with_name(name + ".sqlite"))
                offered.create_offer(candidate)
                with mock.patch.object(service.git, "matching_snapshot"), \
                        mock.patch.object(service.git, "require_no_pending_merge"), \
                        mock.patch.object(self.service, "_handoff_enabled", return_value=True), \
                        mock.patch.object(self.service, "_reconcile", return_value=None) as reconcile, \
                        mock.patch.object(service.runner, "run_delegated_verification", side_effect=run_under_lock):
                    self.service._work_owned(fixture.repo, scope, offered, self.host, self.turn, Future())
                return reconcile.call_args.kwargs["prelaunch_refusal"]

            self.assertEqual(claim("runner-cleanup-pending"), "reconciliation_required")
            self.assertEqual(launches, [])
            self.assertEqual(row_counts(fixture.db), before_counts)
            service.runner._persist_cleanup_only(target, capture.attempt)
            for state in (dispatched, unknown):
                with self.subTest(phase=state.phase), earlier_state(state):
                    with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                        require_prior_notices(fixture.repo, scope, candidate)
            for state in (received, rejected, received_after_unknown):
                with self.subTest(transport=state.transport), mock.patch.object(DelegationRepository, "read", autospec=True,
                        side_effect=lambda repo: state if repo.path == middle.path else original_read(repo)):
                    checked = require_prior_notices(fixture.repo, scope, candidate)
                    with closing(connect_initialized(target)) as connection, connection:
                        begin_initialized_write(connection, target)
                        checked(connection)
            self.assertEqual((old.path.read_bytes(), middle.path.read_bytes()), before)
            waiting = RequestRepository(self.paths.review_wait_request_store(self.parent, candidate.basis.task_id))
            wait_basis = {**rejected.offer.handoff_basis(), "parent_session_id": self.parent,
                          "artifact_manifest_id": capture.resolution.artifact_manifest_id}

            def reserve():
                with self.offer_preparation() as (parser, observed_basis):
                    observed_basis.return_value = candidate.basis
                    args = parser.parse_args(["prepare-finalization", "--repo", str(fixture.repo),
                        "--directory", candidate.directory, "--commit-message", candidate.commit_message,
                        "delegate", candidate.basis.task_id])
                    args.records_only = False
                    with mock.patch.object(service, "resolve", return_value=scope):
                        return service.prepare_offer(fixture.repo, args, self.caller)

            publication = Progress(rejected.offer).advance("claim", self.turn).advance("accepted", self.binding)
            publication = publication.advance("publish", self.binding)
            ready = publication.advance("ready", "tg_review_preparation_" + "a" * 16)
            failed_publication = publication.advance("failed", "handoff_unavailable").advance("dispatch", str(uuid4()))
            failed_publication = failed_publication.advance("sent", "accepted").advance("received", str(uuid4()))
            with earlier_state(ready):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    reserve()
                self.assertEqual(claim("issued-locator-missing"), "handoff_unavailable")
            output = fixture.repo / rejected.offer.directory
            output.mkdir(parents=True)
            packet = output / "packet.json"
            packet.write_bytes(b'{"interrupted":true}')
            with earlier_state(failed_publication):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    reserve()
                self.assertEqual(claim("publication-packet-left"), "handoff_unavailable")
            self.assertEqual(packet.read_bytes(), b'{"interrupted":true}')
            self.assertEqual(launches, [])
            self.assertFalse(reserved.path.exists())

            with waiting.serial(create=True) as lease:
                waiting.append(lease, RequestRecord(_digest(wait_basis), self.turn, ((str(uuid4()), str(uuid4())),)))
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    require_prior_notices(fixture.repo, scope, candidate)
                created = waiting.advance(lease, "created", automation_id="test-paused-timer")
            host = mock.Mock()
            host.view_heartbeat.return_value = SimpleNamespace(status="PAUSED", rule="test-rule")
            management = ManagedWait(SimpleNamespace(clock=None, sessions={}))
            with mock.patch.object(management, "_host", return_value=host):
                stopped = management.handle("stop", {"task_id": candidate.basis.task_id},
                    {"threadId": self.parent, "turnId": self.turn}, self.paths)
            self.assertEqual(stopped["status"], "stopped", stopped)
            host.verify_created.assert_called_once_with("test-rule", recovery=True)
            host.delete_heartbeat.assert_called_once_with(host.view_heartbeat.return_value, cleanup=True)
            self.assertEqual(waiting.read()[1], replace(created, phase="closed"))
            self.assertEqual(reserve()["target_generation"], 3)
            self.assertIsNone(claim("closed-before-prepare"))
            self.assertEqual(launches, ["T1"])
            with waiting.serial() as lease:
                waiting.append(lease, replace(created, parent_turn=str(uuid4()), phase="creating", automation_id=None))
                waiting.advance(lease, "unknown")
            with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                require_prior_notices(fixture.repo, scope, candidate)
            self.assertEqual((old.path.read_bytes(), middle.path.read_bytes()), before)

    def test_prior_failure_notice_checks_parent_publication_and_native_dispatch(self):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.review_answer import AnswerError
        from task_governance_tool.review_answer_collection import CollectionService
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.review_handoff_originals import SavedOriginal
        from task_governance_tool.storage import connect_initialized, connect_initialized_readonly
        from tests.review_answer_fixture_support import review_fixture

        with review_fixture(schema_version=40) as fixture:
            metadata, answer = fixture.metadata()
            source = metadata["basis"]
            basis = source["execution_basis"]
            key = basis["parent_session_id"], basis["task_id"], basis["target_generation"]
            root = SimpleNamespace(basis=basis, preparation_id=source["preparation_id"],
                collection_bases=(source,), packet_path="reviews/packet.json",
                result_paths=(metadata["original"]["path"],), worker_attempt_id=None)
            scope = SimpleNamespace(paths=self.paths, target=fixture.target)
            path = self.paths.review_answer_collection_store(*key, root.preparation_id)
            collection = CollectionRepository(path)
            collection.initialize((source,))
            collector = CollectionService(self.repo, collection, original_paths=root.result_paths,
                                          admit_basis=lambda *_: None)
            observe = lambda: admission.answers.observe(self.repo, scope, key, root)
            abandoned = {**source, "preparation_id": "tg_review_preparation_" + "b" * 16}
            residue = CollectionRepository(self.paths.review_answer_collection_store(*key, abandoned["preparation_id"]))
            residue.initialize((abandoned,))
            self.assertEqual(observe().dispatches, ())
            original_path = self.repo / root.result_paths[0]
            original_path.parent.mkdir()
            collector.bind(1, metadata["binding"])
            observation = dict(source_identity=metadata["source_identity"], answer_bytes=answer.raw,
                complete=True, terminal="completed", answer_source=metadata["answer_source"],
                terminal_source=metadata["terminal_source"])
            effects = []

            def interrupted(*args):
                effects.append(collection.read()[0]["attempts"][0]["publication"]["state"])
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    observe()
                raise OSError("synthetic failure before replacement")

            with mock.patch.object(service.files, "require_ignored"), \
                    mock.patch.object(service.files, "write_exclusive", side_effect=interrupted):
                with self.assertRaises(AnswerError):
                    collector.observe(1, observation)
                self.assertEqual(effects, ["intent"])
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    observe()
                self.assertFalse(original_path.exists())
                original_path.write_bytes(answer.raw)
                collector.reconcile_publication(1)
                self.assertEqual(observe().dispatches, ())
                digest = "sha256:" + "c" * 64
                collector.mark_registration((1,), digest)
                snapshot = collection.read()
                for state in ("dispatched", "unknown"):
                    with self.subTest(state=state), closing(connect_initialized_readonly(fixture.target)) as con:
                        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                            observe().core_facts(con)
                    if state == "dispatched":
                        with collection.serial() as lease:
                            collection.update(lease, 1, lambda row: {
                                **row, "registration": {**row["registration"], "state": "unknown"}})
                self.assertEqual(snapshot[0]["registration"]["submission_digest"], digest)
                with closing(connect_initialized(fixture.target)) as con, con:
                    receipt, _ = fixture.add(con)
                with closing(connect_initialized_readonly(fixture.target)) as con:
                    checked, _ = observe().core_facts(con)
                    receipt_id = receipt["review_receipt_id"]
                    self.assertEqual(checked[0]["receipt_id"], receipt_id)
                    claims = (("registered", digest, receipt_id), ("dispatched", digest, None), ("unknown", digest, None),
                              ("not_started", None, None), ("dispatched", "sha256:" + "d" * 64, None),
                              ("registered", digest, "tg_review_receipt_" + "e" * 16))
                    for claim in claims:
                        original = SavedOriginal(root.packet_path, root.result_paths[0], answer.raw, {}, b"", None,
                                                 "pass", metadata, historical_registration=claim, _answer=answer)
                        with self.subTest(claim=claim):
                            if claim in claims[:3]:
                                bound = observe().with_source_receipts(((original, receipt_id),))
                                self.assertEqual(bound.core_facts(con), observe().core_facts(con))
                                self.assertEqual(bound.dispatches[0].entry["receipt_id"], receipt_id)
                            else:
                                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                                    observe().with_source_receipts(((original, receipt_id),))
                self.assertEqual(collection.read()[0]["registration"]["state"], "unknown")
                self.assertEqual(original_path.read_bytes(), answer.raw)
                residue_collector = CollectionService(self.repo, residue, original_paths=root.result_paths,
                                                     admit_basis=lambda *_: None)
                residue_collector.bind(1, {**metadata["binding"], "basis_digest": basis_digest(abandoned)})
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    observe()

    def test_prior_failure_notice_requires_completed_turn_for_saved_legacy_collection(self):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.review_answer_collection import CollectionService
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.review_answer_values import basis_digest
        from task_governance_tool.storage import connect_initialized_readonly
        from tests.review_answer_fixture_support import review_fixture

        with review_fixture(schema_version=40) as fixture:
            metadata, answer = fixture.metadata()
            source = {**metadata["basis"], "route": "integrated"}
            basis = source["execution_basis"]
            key = basis["parent_session_id"], basis["task_id"], basis["target_generation"]
            finalization = self.paths.review_finalization_store(*key)
            finalization.touch()
            prepare = self.paths.review_preparation_store(*key)
            prepare.touch()
            paths = (metadata["original"]["path"],)
            issued = dict(packet_path="reviews/packet.json", packet_digest=source["packet_digest"].removeprefix("sha256:"),
                          result_paths=paths)
            original_basis = {**basis, "parent_thread_id": key[0]}
            del original_basis["parent_session_id"]
            first = SimpleNamespace(**issued, basis=original_basis, registration="not_started", commit="not_started",
                completion="not_started", reviewer_blocker=None, originals=(), branch="refs/heads/fixture", commit_message=None)
            root = SimpleNamespace(**issued, basis=basis, finalization_store=finalization.name, version=2,
                preparation_id=source["preparation_id"], route="integrated", collection_bases=(source,), worker_attempt_id=None)
            offer = SimpleNamespace(parent_id=key[0], basis=SimpleNamespace(task_id=key[1], target_generation=key[2]),
                handoff_basis=lambda: original_basis, branch=first.branch, commit_message=None, worker_review=None, attempt_id=None)
            state = SimpleNamespace(offer=offer, preparation_id=root.preparation_id, failed_during_publication=False,
                                    phase="received", transport="accepted")
            scope = SimpleNamespace(paths=self.paths, target=fixture.target)
            store = CollectionRepository(self.paths.review_answer_collection_store(*key, root.preparation_id))
            (record,) = store.initialize((source,))
            self.assertEqual(record["version"], 1)
            collector = CollectionService(self.repo, store, original_paths=paths, admit_basis=lambda *_: None)
            output = self.repo / paths[0]
            output.parent.mkdir(exist_ok=True)
            binding = {**metadata["binding"], "basis_digest": basis_digest(source)}
            identity = metadata["source_identity"]
            observation = dict(source_identity=identity, answer_bytes=answer.raw, complete=True,
                               terminal="unknown", answer_source=metadata["answer_source"], terminal_source=None)
            with mock.patch.object(admission, "FinalizationRepository") as finalizations, \
                    mock.patch.object(admission, "PreparationRepository") as preparations, \
                    mock.patch.object(admission, "_initial_publication"), \
                    mock.patch.object(service.files, "require_ignored"), \
                    closing(connect_initialized_readonly(fixture.target)) as connection:
                finalizations.return_value.read_with_rounds.return_value = (first, (first,))
                preparations.return_value.read_current.return_value = root

                def accepted():
                    effects = []
                    self.assertTrue(admission._settled_offer_followup(self.repo, scope, connection, state, (), effects))
                    self.assertEqual(tuple(proof.core_facts(connection) for proof in effects), (((), ()),))

                accepted()  # Unissued slot, no physical effect.
                collector.bind(1, binding)
                for terminal, witness in (("unknown", None), ("in_progress", metadata["terminal_source"])):
                    with self.subTest(terminal=terminal):
                        current = collector.observe(1, {**observation, "terminal": terminal, "terminal_source": witness})
                        self.assertEqual((current["attempts"][0]["terminal"], current["attempts"][0]["publication"]["state"],
                                          current["registration"]["state"]), (terminal, "saved", "not_started"))
                        before = store.path.read_bytes(), output.read_bytes()
                        reason = "reconciliation_required" if terminal == "in_progress" else "review_target_mismatch"
                        with self.assertRaisesRegex(service.files.HandoffError, reason):
                            admission._settled_offer_followup(self.repo, scope, connection, state, (), [])
                        self.assertEqual((store.path.read_bytes(), output.read_bytes()), before)
                collector.observe_terminal(1, dict(reviewer_session_id=identity["reviewer_session_id"], turn_id=identity["turn_id"],
                    terminal="completed", terminal_source=metadata["terminal_source"]))
                accepted()
                self.assertEqual(output.read_bytes(), answer.raw)
                self.assertEqual(store.read()[0]["registration"]["state"], "not_started")

    def test_prior_failure_notice_preserves_manual_ready_with_a_matching_settled_continuation(self):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool import review_continuation as values
        from task_governance_tool.review_wait_runtime.request_continuation import RequestRound

        prep_id = "tg_review_preparation_" + "a" * 16
        continuation_id = "tg_review_continuation_" + "b" * 16
        accepted = self.journal.read().advance("claim", self.turn).advance("accepted", self.binding)
        ready = accepted.advance("publish", self.binding).advance("ready", prep_id)
        notice = accepted.advance("failed", "handoff_unavailable").advance("dispatch", str(uuid4()))
        received = notice.advance("sent", "accepted").advance("received", str(uuid4()))
        rejected = notice.advance("sent", "rejected")
        keys = self.parent, self.basis.task_id, self.basis.target_generation
        finalization = self.paths.review_finalization_store(*keys)
        finalization.touch()
        offer_basis = ready.offer.handoff_basis()
        manifest_id = "tg_artifact_manifest_" + "c" * 16
        prep_basis = {key: value for key, value in offer_basis.items() if key != "parent_thread_id"}
        prep_basis.update(version=1, parent_session_id=self.parent, artifact_manifest_id=manifest_id,
            authority_snapshot_id="tg_authority_snapshot_" + "d" * 16, acceptance_criterion_id=None,
            verification_criterion_id=None, verification_requirement="required", verification_not_required_reason="",
            completion_commit_required=1, review_tier=1)
        selection = values.validate_selection({"version": 1, "reviewers": [
            {"session_id": str(uuid4()), "action": "reassess", "prior_receipt_id": "tg_review_receipt_" + "e" * 16,
             "reason": "Reassess the original review."}]})
        transition = admission.TransitionRepository(self.paths.review_continuation_store(*keys))
        published_packet = "reviews/continued/packet.json"
        published_results = ("reviews/continued/review-1.json",)
        published_digest = "c" * 64
        root = SimpleNamespace(basis={**offer_basis, "artifact_manifest_id": manifest_id}, branch=ready.offer.branch,
            continuation_id=None,
            commit_message=ready.offer.commit_message, registration="succeeded", commit="not_started",
            completion="not_started", packet_path="reviews/original/packet.json", packet_digest="b" * 64,
            result_paths=("reviews/original/review-1.json",))
        preparation = SimpleNamespace(basis=prep_basis, preparation_id=prep_id, route="integrated",
            finalization_store=finalization.name, packet_path=root.packet_path, packet_digest=root.packet_digest,
            result_paths=root.result_paths, worker_attempt_id=None, collection_bases=())
        continued = SimpleNamespace(preparation_id=prep_id, continuation_id=continuation_id, continuation_sequence=1,
            registration="succeeded", commit="not_started", completion="not_started", packet_path=published_packet,
            replaced_registration_round=None, active_sessions=tuple(choice.session_id for choice in selection),
            packet_digest=published_digest, result_paths=published_results)
        native = SimpleNamespace(basis=prep_basis, preparation_id=prep_id, continuation_id=continuation_id,
            sequence=1, state="registered", route="integrated", selected=selection)
        fence = RequestRound(prep_id, continuation_id, 1, values.basis_digest(prep_basis), "d" * 64,
            values.selection_digest(selection), 0, None, None, None, packet_path=published_packet,
            result_paths=published_results)
        with mock.patch.object(admission, "FinalizationRepository") as finalizations, \
                mock.patch.object(admission, "PreparationRepository") as preparations, \
                mock.patch.object(admission, "_initial_publication"), \
                mock.patch.object(admission, "_retained_request_settled", return_value=True), \
                mock.patch.object(admission, "_recorded_registrations", return_value=(set(), set())), \
                mock.patch("task_governance_tool.review_handoff_continuation._read_packet"), \
                transition.serial(create=True) as lease:
            finalizations.return_value.read_with_rounds.return_value = (continued, (root, continued))
            preparations.return_value.read_current.return_value = preparation
            row = transition.fence(lease, fence)
            for state in (ready, received, rejected):
                self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, state, (native,), []))
            row = transition.advance(lease, row, phase="settled")
            row = transition.advance(lease, row, phase="prepared", packet_digest=published_digest,
                                     packet_path=published_packet, result_paths=published_results)
            transition.advance(lease, row, phase="published")
            for state in (ready, received, rejected):
                with self.subTest(phase=state.phase, transport=state.transport):
                    self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, state, (native,), []))
                    self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, state, (), []))
                    with mock.patch.object(continued, "active_sessions", (str(uuid4()),)):
                        self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, state, (native,), []))
                    with mock.patch.object(native, "state", "prepared"):
                        self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, state, (native,), []))

    def test_prior_failure_notice_checks_recovered_worker_independent_of_original_delivery(self):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool.delegated_review_history import (
            FirstTurnObservation, IssuedFirstTurn, OriginalReviewSlot, OriginalReviewSlots, _first_turn_status,
        )
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant, notification_dispatch_value
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository

        self.journal.path.unlink()
        offer = replace(self.offer, auto_finalize=True, worker_review=WorkerReviewGrant())
        self.journal.create_offer(offer)
        original = self.accepted()
        for event, value in (("publish", original.binding), ("failed", "handoff_unavailable"),
                             ("dispatch", str(uuid4())), ("sent", "accepted"), ("received", str(uuid4()))):
            original = self.journal.advance(original, event, value)
        original_bytes = self.journal.path.read_bytes()
        self.assertTrue(admission.is_settled_offer(original))
        self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), []))
        prep_id = "tg_review_preparation_" + "a" * 16
        recovery = service._recovered_journal(self.paths, offer)
        recovery.create_recovered_review(original, prep_id)
        self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, original, (), []))

        receipt_ids = tuple(f"tg_review_receipt_{n:016x}" for n in range(1, offer.reviewers + 1))
        started = recovery.read()
        attention = started.advance("review_results", "format_invalid,ok").advance("dispatch", str(uuid4()))
        attention = attention.advance("sent", "accepted")
        progress = recovery.advance(started, "review_results", ",".join(("ok",) * offer.reviewers))
        progress = recovery.advance(progress, "finalization_result", "review_changes_requested")
        progress = recovery.advance(progress, "dispatch", notification_dispatch_value(str(uuid4()), receipt_ids))
        unreceived = recovery.advance(progress, "sent", "accepted")
        progress = recovery.advance(unreceived, "received", str(uuid4()))
        recovered_bytes = recovery.path.read_bytes()
        finalization = FinalizationRepository(self.paths.review_finalization_store(
            offer.parent_id, offer.basis.task_id, offer.basis.target_generation))
        basis = {**offer.handoff_basis(), "version": 1, "task_status": "in_progress",
                 "artifact_manifest_id": "tg_artifact_manifest_" + "b" * 16}
        review_paths = tuple(f"{offer.directory}/review-{n}.json" for n in range(1, offer.reviewers + 1))
        record = FinalizationRecord(basis, f"{offer.directory}/packet.json", "c" * 64,
            review_paths, offer.branch, commit_message=offer.commit_message)
        prep_basis = {key: value for key, value in basis.items() if key not in ("task_status", "parent_thread_id")}
        prep_basis["parent_session_id"] = offer.parent_id
        preparation = SimpleNamespace(basis=prep_basis, preparation_id=prep_id, route="integrated",
            finalization_store=finalization.path.name, packet_path=record.packet_path, packet_digest=record.packet_digest,
            result_paths=record.result_paths, worker_attempt_id=offer.attempt_id, collection_bases=())
        proved = []
        for n in range(1, offer.reviewers + 1):
            issued = IssuedFirstTurn(offer.attempt_id, prep_id, str(uuid4()), "sha256:" + "d" * 64,
                                    str(uuid4()), str(uuid4()), offer.project_path_hash)
            proved.append(OriginalReviewSlot(n, "bound", issued, "completed", "saved", "matched", "ok", None, "pass"))
        with finalization.serial(initial=record) as lease, \
                mock.patch.object(admission, "PreparationRepository") as prep, \
                mock.patch.object(admission, "_initial_publication",
                                  return_value=mock.sentinel.original_manifest), \
                mock.patch.object(admission, "_recorded_registrations", return_value=(set(), set())), \
                mock.patch.object(admission, "original_binding_exists", return_value=True), \
                mock.patch("task_governance_tool.delegated_review_history.observe_original_review_slots") as slots:
            prep.return_value.read_current.return_value = preparation
            absent = replace(proved[0], publication="none", original="absent", verdict=None, worker_result="format_invalid")
            slots.return_value = OriginalReviewSlots("observed", (absent, *proved[1:]))
            self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [], recovered=attention))
            self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                             recovered=attention.advance("received", str(uuid4()))))
            unknown_notice = replace(attention, transport="unknown")
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                admission._settled_offer_followup(self.repo, self.scope, None, original, (), [], recovered=unknown_notice)
            self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                             recovered=unknown_notice, notice_superseded=True))
            for unresolved in (replace(absent, first_turn="unknown"), replace(absent, assignment=None, first_turn="unknown")):
                slots.return_value = OriginalReviewSlots("observed", (unresolved, *proved[1:]))
                self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                                  recovered=attention))
            pending = started.advance("review_results", "collection_pending,ok").advance("dispatch", str(uuid4()))
            pending = pending.advance("sent", "accepted")
            self.assertTrue(pending.has_running_reviews())
            observations = (FirstTurnObservation(absent.assignment, "completed"),)
            ended = replace(absent, worker_result="collection_pending",
                            first_turn=_first_turn_status(absent.assignment, "unknown", observations))
            for notice in (pending, pending.advance("received", str(uuid4()))):
                slots.return_value = OriginalReviewSlots("observed", (ended, *proved[1:]))
                self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                                 recovered=notice, first_turns=observations))
                slots.assert_called_with(self.repo, self.scope, notice, first_turns=observations, supplements=frozenset())
                for unresolved in (replace(ended, first_turn="unknown"),
                                   replace(ended, launch_phase="issued", assignment=None, first_turn="unissued"),
                                   replace(ended, original="conflict")):
                    slots.return_value = OriginalReviewSlots("observed", (unresolved, *proved[1:]))
                    self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                                      recovered=notice, first_turns=observations))
            finalization.advance(lease, registration="dispatching",
                originals=tuple((slot.assignment.reviewer_id, "e" * 64) for slot in proved))
            finalization.advance(lease, registration="succeeded", receipt_ids=receipt_ids)
            for unresolved in (replace(proved[0], first_turn="unknown"),
                               replace(proved[0], first_turn="conflict"),
                               replace(proved[0], original="unavailable")):
                slots.return_value = OriginalReviewSlots("observed", (unresolved, *proved[1:]))
                self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, original, (), []))
            active = replace(proved[0], first_turn="in_progress")
            slots.return_value = OriginalReviewSlots("observed", (active, *proved[1:]))
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                admission._settled_offer_followup(self.repo, self.scope, None, original, (), [])
            slots.return_value = OriginalReviewSlots("observed", tuple(proved))
            self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), []))
            slots.assert_called_with(self.repo, self.scope, progress, first_turns=(), supplements=frozenset())
            self.assertTrue(admission._settled_offer_followup(self.repo, self.scope, None, original, (), [],
                                                             recovered=unreceived))
            observed = finalization.read()
            successor = replace(offer, basis=replace(offer.basis, target_generation=2, target_value="sha256:" + "f" * 64))
            effects = [admission.RecordedRegistration(observed, receipt_ids)]
            admission._require_repair_notice(unreceived, successor, (preparation, (observed, (observed,))), effects)
            self.assertEqual(effects[-1], admission.RecordedRepairNotice(observed, receipt_ids))
            for invalid in (replace(unreceived, transport="unknown"), replace(unreceived, notice_repair_receipt_ids=())):
                with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                    admission._require_repair_notice(
                        invalid, successor, (preparation, (observed, (observed,))), effects.copy())
            ready = replace(progress, phase="ready", review_results=(), finalization_outcome=None)
            missing = OriginalReviewSlot(1, "launch_missing", None, "unissued", "none", "absent", None, None)
            slots.return_value = OriginalReviewSlots("observed", (missing, *proved[1:]))
            with self.assertRaisesRegex(service.files.HandoffError, "reconciliation_required"):
                admission._worker_effects_settled(self.repo, self.scope, None, ready)
            self.assertTrue(admission._worker_effects_settled(self.repo, self.scope, None, ready, completed=True))
            unanswered = replace(proved[0], publication="none", original="absent", verdict=None)
            slots.return_value = OriginalReviewSlots("observed", (unanswered, *proved[1:]))
            self.assertTrue(admission._worker_effects_settled(self.repo, self.scope, None, ready))
            with mock.patch.object(preparation, "preparation_id", "tg_review_preparation_" + "d" * 16):
                self.assertFalse(admission._settled_offer_followup(self.repo, self.scope, None, original, (), []))
        self.assertEqual(self.journal.path.read_bytes(), original_bytes)
        self.assertEqual(recovery.path.read_bytes(), recovered_bytes)

    def test_completed_cycle_explains_only_matching_valid_standalone_positive_judgments(self):
        from task_governance_tool.prior_notice_admission import _settled_standalone_receipts
        from task_governance_tool.review_answer_repository import HistoricalRegistrationReceipt

        target = "git_snapshot", self.basis.target_value, self.basis.target_base_revision
        cycle = SimpleNamespace(review_target_kind=target[0], review_target_value=target[1],
            review_target_base_revision=target[2], review_target_generation=1, review_tier=2,
            gate_basis=SimpleNamespace(qualifying_receipt_ids=("independent",)))
        fallback = HistoricalRegistrationReceipt(1, target, "pass", 1, None, None, None, "self", "self_review_fallback", True)
        receipts = {
            "independent": replace(fallback, kind="independent", reviewer_key="other", user_approved=False),
            "approved": fallback,
            "unapproved": replace(fallback, user_approved=False),
            "different-target": replace(fallback, target=(target[0], "sha256:" + "f" * 64, target[2])),
            "different-generation": replace(fallback, generation=2),
            "issued": replace(fallback, binding=SimpleNamespace(binding_source="handoff")),
            "collected": replace(fallback, collection_basis={}),
            "changes-requested": replace(fallback, verdict="changes_requested"),
            "waiver": replace(fallback, kind="not_required", verdict="not_required", user_approved=False),
        }
        registrations = {1: (receipts, ())}
        completion = cycle, self.basis.execution_id, ("independent",)
        self.assertEqual(_settled_standalone_receipts(completion, registrations), {"independent", "approved"})
        cycle.review_tier = 1
        self.assertEqual(_settled_standalone_receipts(completion, registrations), {"independent", "unapproved"})
        cycle.review_tier = 0
        cycle.gate_basis.qualifying_receipt_ids = ("selected-waiver",)
        receipts["selected-waiver"] = receipts["waiver"]
        self.assertEqual(_settled_standalone_receipts((cycle, self.basis.execution_id, ()), registrations),
                         {"selected-waiver", "waiver"})

    def test_initial_repair_findings_are_scoped_by_their_receipt(self):
        from task_governance_tool.prior_notice_admission import RecordedRepairNotice
        from task_governance_tool.prior_notice_repository import repair_finding_ids
        from task_governance_tool.reviews import add_review_finding, add_review_receipt
        from task_governance_tool.storage import connect_initialized, connect_initialized_readonly
        from tests.test_m242_runner_service import RunnerServiceFixture
        from tests.test_m243c_runner_gate import _launch, _persist_terminal

        with TemporaryDirectory() as folder:
            fixture = RunnerServiceFixture(Path(folder))
            with mock.patch("task_governance_tool.cli.capture_caller_identity", return_value=self.caller), \
                    mock.patch("tests.test_m243c_runner_gate.capture_caller_identity", return_value=self.caller):
                _, attempt = _launch(fixture)
            _persist_terminal(fixture, attempt, branch="pass")
            target, task = fixture.target, fixture.task_id

            def receipt(reviewer):
                with closing(connect_initialized(target, operation_local=True, review_task_id=task)) as con, con:
                    return add_review_receipt(con, target.project, task, reviewer=reviewer, kind="independent",
                        verdict="pass", summary="Reviewed the prior target.", database_target=target,
                        caller=CallerIdentity(str(uuid4())), reviewer_class="human", model_state="not_applicable",
                        skill_state="not_applicable", context_relation="external_context", review_profiles=["general"],
                        review_lenses=["correctness"], review_methods=["review_packet_inspection"]).receipt["review_receipt_id"]

            def finding(receipt_id, severity):
                with closing(connect_initialized(target, operation_local=True, review_task_id=task)) as con, con:
                    return add_review_finding(con, target.project, task, receipt_id=receipt_id, severity=severity,
                        summary="Review finding for the scope comparison.", database_target=target,
                        caller=self.caller).finding["review_finding_id"]

            selected = receipt("Prior repair reviewer")
            unrelated = receipt("Independent unselected reviewer")
            blocker = finding(selected, "medium")
            finding(selected, "low")
            finding(unrelated, "high")
            basis = {"project_id": target.project.project_id, "task_id": task, "target_generation": 1}
            with closing(connect_initialized_readonly(target)) as con:
                self.assertEqual(repair_finding_ids(con, basis, (selected,)), (blocker,))
                for field, other in (("project_id", "another-project"), ("task_id", self.basis.task_id),
                                     ("target_generation", 2)):
                    self.assertEqual(repair_finding_ids(con, {**basis, field: other}, (selected,)), ())
                receipts, findings = RecordedRepairNotice(SimpleNamespace(basis=basis), (selected,)).core_facts(con)
                self.assertEqual(set(receipts), {selected})
                self.assertEqual(len(findings), 1)

    def test_parent_managed_recovery_requires_matching_originals_and_unstarted_publication(self):
        from task_governance_tool import prior_notice_admission as admission
        from task_governance_tool import review_results, storage
        from task_governance_tool.review_continuation import basis_digest
        from task_governance_tool.review_handoff_originals import submission
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.review_session_transport import decode_submission
        from task_governance_tool.reviews import ReviewEvidenceError
        from task_governance_tool.review_wait_runtime.request_continuation import RequestRound
        from tests.test_review_continuation import A, B
        from tests.test_review_finalization_continuation import FinalizationContinuationTests

        fixture = FinalizationContinuationTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.ready()
        paths = fixture.resolution.paths
        preparation = PreparationRepository(paths.review_preparation_store()).read_current()
        intent = fixture.journal.read()
        self.assertEqual((preparation.packet_path, preparation.packet_digest, preparation.result_paths),
                         (intent.packet_path, intent.packet_digest, intent.result_paths))
        self.assertEqual(preparation.finalization_store, fixture.journal.path.name)
        self.assertEqual(preparation.basis["parent_session_id"], fixture.caller.require())
        originals = tuple(fixture.save_actor(actor, preparation.packet_path, path)
                          for actor, path in zip((A, B), preparation.result_paths, strict=True))
        task, framed = submission(fixture.repo, preparation.packet_path, preparation.result_paths)
        decoded = decode_submission(framed)
        identities = tuple((item.binding.session_id, item.binding.original_result_digest) for item in decoded.bindings)

        def eligible(*, intervening=False):
            with closing(storage.connect_initialized_readonly(fixture.target)) as connection:
                return fixture._prior_notice_registration(connection, intervening=intervening)[0]

        with fixture.journal.serial() as lease:
            fixture.journal.advance(lease, originals=identities, registration="dispatching")
        self.assertFalse(eligible())
        with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
            eligible(intervening=True)
        with closing(storage.connect_initialized(fixture.target)) as connection, connection:
            registered = review_results.add_review_results(connection, fixture.target.project, task, decoded.document,
                database_target=fixture.target, caller=fixture.caller, session_bindings=decoded.bindings)
        receipt_ids = tuple(row["receipt"]["review_receipt_id"] for row in registered["receipts"])
        self.assertEqual(len(receipt_ids), 2)
        self.assertTrue(eligible())  # Exact native success can settle the lost local acknowledgement.
        with fixture.journal.serial() as lease:
            fixture.journal.advance(lease, registration="succeeded", receipt_ids=receipt_ids)
        self.assertTrue(eligible())
        self.assertTrue(eligible(intervening=True))

        continuation = admission.TransitionRepository(paths.review_continuation_store())
        digest = "c" * 64
        pending = RequestRound(preparation.preparation_id, "tg_review_continuation_" + "d" * 16, 1,
            basis_digest(preparation.basis), digest, digest, 0, None, None, None,
            packet_path="reviews/continued/packet.json", result_paths=("reviews/continued/review-1.json",))
        with continuation.serial(create=True) as lease:
            continuation.fence(lease, pending)
        self.assertFalse(eligible())
        continuation.path.unlink()
        wrong = replace(preparation, basis={**preparation.basis, "artifact_manifest_id": "tg_artifact_manifest_" + "f" * 16})
        with mock.patch.object(PreparationRepository, "read_current", return_value=wrong):
            self.assertFalse(eligible())

        first = fixture.repo / preparation.result_paths[0]
        first.unlink()
        with self.assertRaises(FileNotFoundError) as missing:
            eligible()
        self.assertEqual(Path(missing.exception.filename), first)
        first.write_bytes(originals[0] + b"\n")
        with self.assertRaises(ReviewEvidenceError) as changed:
            eligible()
        self.assertEqual(changed.exception.code, "invalid_review_evidence")
        first.write_bytes(originals[0])
        self.assertTrue(eligible())
        head = fixture.git("rev-parse", "HEAD").decode().strip()
        tree = fixture.git("write-tree").decode().strip()
        candidate = fixture.git("commit-tree", tree, "-p", head, "-m", "Isolated finalization candidate").decode().strip()
        with fixture.journal.serial() as lease:
            for phase in ({"candidate": candidate, "commit": "dispatching"}, {"commit": "succeeded"},
                          {"completion": "dispatching"}):
                with self.subTest(phase=phase):
                    fixture.journal.advance(lease, **phase)
                    self.assertFalse(eligible())
                    self.assertFalse(eligible(intervening=True))
        self.assertEqual(fixture.git("rev-parse", "HEAD").decode().strip(), head)
        self.assertEqual(tuple((fixture.repo / path).read_bytes() for path in preparation.result_paths), originals)

    def test_native_parent_registration_matches_only_the_registered_original_digests(self):
        from hashlib import sha256
        from task_governance_tool import prior_notice_repository as native
        from task_governance_tool.storage import connect_initialized_readonly
        from tests.review_answer_fixture_support import A, B, review_fixture

        with review_fixture(schema_version=38) as fixture:
            originals = [fixture.original(actor) for actor in (A, B)]
            fixture.register(originals)
            basis = SimpleNamespace(**fixture.basis)
            with closing(connect_initialized_readonly(fixture.target)) as connection:
                receipts = native.settled_receipts(connection, basis)
                self.assertEqual(len(receipts), 2)
                self.assertTrue(native.registrations_match(connection, basis, receipts))
                identities = [(actor, sha256(raw).hexdigest()) for actor, (raw, _) in zip((A, B), originals)]
                self.assertEqual(set(native.matching_original_receipts(connection, basis.execution_id, receipts, identities).values()), receipts)
                self.assertIsNone(native.matching_original_receipts(connection, basis.execution_id, receipts, identities[:1]))
                self.assertIsNone(native.matching_original_receipts(connection, basis.execution_id, receipts,
                    [(A, identities[1][1]), (B, identities[0][1])]))

    def test_unreadable_reservation_leaves_offer_available_for_the_same_parent(self):
        from task_governance_tool import review_finalization_subject as subjects

        with self.offer_preparation() as (parser, observed_basis):
            task = "tg_task_" + "7" * 16
            observed_basis.return_value = replace(self.basis, task_id=task)
            prefix = ["prepare-finalization", "--repo", str(self.repo), "--directory", "reviews/new"]
            def prepare(subject=None):
                message = ["--commit-message", subject] if subject is not None else []
                args = parser.parse_args([*prefix, *message, "delegate", task])
                args.records_only = False
                return service.prepare_offer(self.repo, args, self.caller)
            original = prepare("Preserve the first subject")
            journal = service._journal(self.paths, self.parent, task, original["target_generation"])
            before = journal.read()
            with mock.patch.object(subjects, "read_physical_file_bounded", side_effect=PermissionError):
                with self.assertRaisesRegex(service.files.HandoffError, "handoff_state_unavailable"):
                    prepare()
                config = SimpleNamespace(repo=self.repo)
                with mock.patch.object(service, "_journal", return_value=journal):
                    factory = mock.Mock()
                    diagnostic = SimpleNamespace(retained_effects="not_inspected")
                    args = {name: original[name] for name in ("task_id", "target_generation", "attempt_id")}
                    response = self.service.handle(config, args, {"threadId": self.parent, "turnId": self.turn},
                                                   host_factory=factory, diagnostic=diagnostic)
                self.assertFalse(response["parent_may_end"])
                self.assertEqual(diagnostic.retained_effects, "present_unresolved")
                factory.assert_not_called()
            self.assertEqual(journal.read(), before)
            self.assertEqual(prepare(), original)

    def test_handoff_directory_identity_for_missing_components(self):
        from task_governance_tool.review_handoff_transport import same_handoff_directory

        (self.repo / "reviews").mkdir()
        self.assertTrue(same_handoff_directory(self.repo, "reviews/next/slot", "reviews/next/slot"))
        self.assertEqual(same_handoff_directory(self.repo, "reviews/next/slot", "reviews/NEXT/Slot"), os.name == "nt")
        self.assertFalse(same_handoff_directory(self.repo, "reviews/next/slot", "reviews/NEXT/another"))
        self.assertFalse(same_handoff_directory(self.repo, "reviews/next", "reviews/next/slot"))
        self.assertFalse(same_handoff_directory(self.repo, "reviews/\U00010400", "reviews/\U00010428"))
        self.assertFalse((self.repo / "reviews/next").exists())

    def test_older_reserved_name_blocks_preparation_across_a_generation_without_an_offer(self):
        with self.offer_preparation() as (parser, basis):
            task_id = self.basis.task_id
            def prepare(directory):
                args = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory", directory,
                                          "--commit-message", "Review the staged target", "delegate", task_id])
                args.records_only = False
                return service.prepare_offer(self.repo, args, self.caller)

            old = self.journal.read()
            missing = service._journal(self.paths, self.parent, task_id, 2)
            current = service._journal(self.paths, self.parent, task_id, 3)
            other_parent = str(uuid4())
            unrelated = service._journal(self.paths, other_parent, task_id, 1)
            unrelated.path.write_bytes(b"not a relevant offer")
            recovered = service._recovered_journal(self.paths, replace(old.offer, parent_id=other_parent))
            recovered.path.write_bytes(b"not an original offer")
            basis.return_value = replace(self.basis, target_generation=3, target_value="sha256:" + "f" * 64)
            with mock.patch.object(DelegationRepository, "read", side_effect=AssertionError("old transitions read")):
                with self.assertRaisesRegex(service.files.HandoffError, "handoff_directory_reserved"):
                    prepare(old.offer.directory)
                self.assertFalse(current.path.exists())
            fresh = prepare("reviews/new")
            self.assertEqual(fresh["target_generation"], 3)
            self.assertEqual(prepare("reviews/new"), fresh)
            self.assertFalse(missing.path.exists())
            self.assertFalse((self.repo / old.offer.directory).exists())
            self.assertEqual(self.journal.read(), old)

    def test_prior_reserved_name_at_authenticated_claim_preserves_both_journals(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        from task_governance_tool.review_finalization_subject import reserve_offer_subject

        git(self.repo, "init", "--quiet", "-b", "work")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        def stage(contents):
            (self.repo / "check.txt").write_text(contents, encoding="utf-8")
            git(self.repo, "add", "--", "check.txt")
        stage("base\n")
        git(self.repo, "commit", "--quiet", "-m", "Base")
        git(self.repo, "branch", "same-commit")
        stage("planned snapshot\n")
        snapshot = service.git.capture_git_snapshot(self.repo)
        merge_head = self.repo / ".git" / "MERGE_HEAD"
        old = self.offer
        prior = service._journal(self.paths, self.parent, old.basis.task_id, old.basis.target_generation)
        if not prior.path.exists():
            prior.create_offer(old)
        before = prior.read()
        new = replace(old, basis=replace(old.basis, target_generation=old.basis.target_generation + 2,
                                       target_value=snapshot.fingerprint, target_base_revision=snapshot.base_revision),
                      attempt_id=service.runner.new_delegated_runner_attempt_id(), notification_id=str(uuid4()),
                      worker_review=WorkerReviewGrant(), auto_finalize=True, commit_message="Review the new target")
        journal = service._journal(self.paths, self.parent, new.basis.task_id, new.basis.target_generation)
        reserve_offer_subject(self.paths, new)
        journal.create_offer(new)
        offered = journal.read()
        self.target.project.canonical_repo = str(self.repo)
        self.target.skill_root = self.repo / "skill"
        prepared = SimpleNamespace(authority=SimpleNamespace(task={"task_id": new.basis.task_id,
            "review_target_generation": new.basis.target_generation - 1}, ownership=None))
        native_plan, native_write = mock.Mock(return_value=lambda: None), mock.Mock()
        for change in ("branch", "merge", "index", None):
            with self.subTest(change=change):
                admission = Future()
                locked = []
                def prepare(*args, **kwargs):
                    self.assertFalse(locked)
                    self.assertEqual(service.git.capture_git_snapshot(self.repo), snapshot)
                    return new.basis, prepared, None

                @contextmanager
                def entered(name):
                    locked.append(name)
                    try:
                        yield
                    finally:
                        locked.pop()

                @contextmanager
                def project_lock(*args):
                    self.assertEqual(locked, ["runner"])
                    if change == "branch":
                        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/same-commit")
                        self.assertEqual(service.git.capture_git_snapshot(self.repo), snapshot)
                    elif change == "merge":
                        merge_head.write_text(snapshot.base_revision + "\n", encoding="ascii")
                    elif change == "index":
                        stage("latest staged snapshot\n")
                    with entered("project"):
                        yield

                matching_snapshot = service.git.matching_snapshot
                def locked_snapshot(*args, **kwargs):
                    self.assertEqual(locked, ["runner", "project"])
                    return matching_snapshot(*args, **kwargs)

                with (mock.patch.object(self.service, "_handoff_enabled", return_value=True),
                      mock.patch.object(service.runner, "_prepare_delegated", side_effect=prepare),
                      mock.patch.object(service.runner, "_runner_paths", return_value=self.paths),
                      mock.patch.object(service.runner, "_deny_unresolved_attempt"),
                      mock.patch.object(service.runner, "zero_wait_runner_lock", side_effect=lambda _: entered("runner")),
                      mock.patch.object(service.runner, "runner_plan_mutation_lock", side_effect=project_lock),
                      mock.patch.object(service.runner, "_observe_runner_plan_authority", native_plan),
                      mock.patch.object(service.runner, "_observe_runner_launch_inputs",
                                        return_value=(lambda: lambda: None, lambda: True)),
                      mock.patch.object(service.runner, "_revalidate_prepared_runner", return_value=prepared),
                      mock.patch.object(service.runner, "_persist_launch_intent", native_write),
                      mock.patch.object(service.git, "matching_snapshot", side_effect=locked_snapshot)):
                    self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, admission)
                reply = admission.result(timeout=1)
                self.assertEqual((reply["reason"], reply["parent_may_end"]),
                                 ("target_changed" if change else "handoff_directory_reserved", False))
                if change:
                    self.assertNotIn("next_action", reply)
                else:
                    self.assertIn("未使用の別の保存先名", reply["next_action"])
                    hook = json.loads(entry.hook_output(reply)["systemMessage"].split("entry ", 1)[1])
                    self.assertEqual(hook["next_action"], reply["next_action"])
                self.assertEqual((prior.read(), journal.read()), (before, offered))
                git(self.repo, "symbolic-ref", "HEAD", "refs/heads/work")
                merge_head.unlink(missing_ok=True)
                stage("planned snapshot\n")
        self.assertEqual(native_plan.call_count, 4)
        native_write.assert_not_called()
        self.assertFalse((self.repo / old.directory).exists())

    def test_late_claim_of_superseded_offer_preserves_existing_next_reservation(self):
        with self.offer_preparation() as (parser, basis):
            for mode, flags in enumerate(([], ["--launch-reviewers"], ["--launch-reviewers", "--auto-finalize"])):
                with self.subTest(flags=flags):
                    task = "tg_task_" + str(5 + mode) * 16
                    def prepare(directory, subject):
                        parsed = parser.parse_args(["prepare-finalization", "--repo", str(self.repo), "--directory",
                                                    directory, "--commit-message", subject, "delegate", task, *flags])
                        parsed.records_only = False
                        return service.prepare_offer(self.repo, parsed, self.caller)

                    basis.return_value = replace(self.basis, task_id=task)
                    first = prepare("reviews/first", "Review the first change")
                    journal = service._journal(self.paths, self.parent, task, first["target_generation"])
                    basis.return_value = replace(basis.return_value, target_generation=2, target_value="sha256:" + "f" * 64)
                    second = prepare("reviews/second", "Review the second change")
                    self.assertNotEqual(first["attempt_id"], second["attempt_id"])
                    claimed = journal.advance(journal.read(), "claim", self.turn)
                    self.assertEqual(prepare("reviews/second", "Review the second change"), second)
                    with self.assertRaisesRegex(service.files.HandoffError, "review_target_mismatch"):
                        prepare("reviews/third", "Review another change")
                    self.assertEqual(journal.read(), claimed)

    def test_eight_slot_review_results_fit_the_existing_event_bound(self):
        from task_governance_tool.delegated_verification_repository import REVIEW_RESULTS

        _, state = self.ready_worker_journal("eight-slot-result-bound.sqlite")
        state = replace(state, offer=replace(state.offer, reviewers=8))
        for reason in sorted(REVIEW_RESULTS):
            with self.subTest(reason=reason):
                outcomes = (reason,) * 8
                encoded = state.encode_results(outcomes)
                self.assertLessEqual(len(encoded.encode("utf-8")), 128)
                if reason == "in_progress":
                    with self.assertRaises(RepositoryError):
                        state.advance("review_results", encoded)
                else:
                    self.assertEqual(state.advance("review_results", encoded).review_results, outcomes)

    def test_only_fresh_complete_auto_finalization_batch_can_report_once(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        for automatic in (False, True):
            for outcomes in (("ok", "ok"), ("collection_pending", "ok")):
                with self.subTest(automatic=automatic, outcomes=outcomes):
                    journal = DelegationRepository(self.journal.path.with_name(str(uuid4()) + ".sqlite"))
                    journal.create_offer(replace(self.offer, worker_review=WorkerReviewGrant(), auto_finalize=automatic))
                    state = journal.advance(journal.read(), "claim", self.turn)
                    state = journal.advance(state, "accepted", self.binding)
                    state = journal.advance(state, "publish", self.binding)
                    state = journal.advance(state, "ready", "tg_review_preparation_" + "a" * 16)
                    state = journal.advance(state, "review_results", state.encode_results(outcomes))
                    if state.has_running_reviews():
                        state = journal.advance(state, "dispatch", self.turn)
                        state = journal.advance(state, "sent", "unknown")
                        state = journal.advance(state, "review_settled", "ok,ok")
                    if not automatic or state.settled_results:
                        self.assertTrue(state.has_prepared_reply())
                        with self.assertRaisesRegex(RepositoryError, "state_transition_invalid"):
                            journal.advance(state, "finalization_result", "completed")
                        continue
                    self.assertFalse(state.has_prepared_reply())
                    with self.assertRaisesRegex(RepositoryError, "state_transition_invalid"):
                        journal.advance(state, "finalization_result", "raw result text")
                    state = journal.advance(state, "finalization_result", "completed")
                    self.assertTrue(state.needs_notification_reconciliation())
                    state = journal.advance(state, "dispatch", self.turn)
                    state = journal.advance(state, "sent", "accepted")
                    received = journal.advance(state, "received", str(uuid4()))
                    self.assertEqual(journal.read(), received)
                    self.assertEqual((received.finalization_outcome, received.phase), ("completed", "received"))
                    with self.assertRaisesRegex(RepositoryError, "state_transition_invalid"):
                        journal.advance(received, "dispatch", self.turn)

    def test_ambiguous_launch_reports_once_then_records_the_bound_siblings_final_outcome(self):
        journal, ready = self.ready_worker_journal("worker-review.sqlite3")
        offer = ready.offer

        def reviews(*_, on_attention, **kwargs):
            on_attention(("launch_unknown", "in_progress"))
            pending = journal.read()
            self.assertEqual((pending.phase, pending.review_results), ("received", ("launch_unknown", "in_progress")))
            self.host.send_direct_probe.assert_called_once_with(offer.notification_id)
            return ("launch_unknown", "ok")

        with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(self.service, "_handoff_enabled", return_value=True),
              mock.patch.object(self.service, "_ready_reply", return_value=service._reply(ready)),
              mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=reviews)):
            self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, Future())
        final = DelegationRepository(journal.path).read()
        self.assertEqual(final.phase, "received")
        self.assertEqual(final.review_issues(), [{"slot": 1, "reason": "launch_unknown"}])
        self.assertEqual(final.review_issues(as_notified=True), [{"slot": 1, "reason": "launch_unknown"},
                                                                {"slot": 2, "reason": "in_progress"}])
        self.host.send_direct_probe.assert_called_once()
        self.assertFalse(final.has_running_reviews())

    def test_owned_preparation_check_preserves_read_contention_before_reviewer_dispatch(self):
        journal, ready = self.ready_worker_journal("worker-preparation.sqlite3")
        self.journal._connection_timeout = 0

        def published(*_):
            self.journal.read_observation()
            return ready.preparation_id

        def reviews(*args, require_preparation, **kwargs):
            with closing(sqlite3.connect(self.journal.path, timeout=0)) as reader:
                reader.execute("BEGIN EXCLUSIVE")
                public = self.service._ready_reply(self.repo, self.target, ready, self.caller)
                self.assertFalse(public["parent_may_end"])
                with self.assertRaises(RepositoryError) as unavailable:
                    require_preparation()
                self.assertEqual(unavailable.exception.code, "observation_busy")
            require_preparation()
            return ("ok", "ok")

        with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(self.service, "_handoff_enabled", return_value=True),
              mock.patch.object(self.service, "_published_preparation", side_effect=published),
              mock.patch.object(service.runner, "inspect_delegated_verification"),
              mock.patch.object(service, "_preparation_refusal", return_value=None),
              mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=reviews) as run):
            self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, Future())
        run.assert_called_once()
        self.assertEqual(journal.read().status, "answers_ready")

    def test_initial_ready_preparation_retries_wrapped_core_lock_before_review_collection(self):
        from task_governance_tool import review_handoff_scope, setup
        from task_governance_tool.state_resolver import resolve_setup_project_state
        from task_governance_tool.storage import initialize_uuid_database

        install = m14_test_support.PhysicalInstall(self.repo, self.repo / "skill")
        unresolved = resolve_setup_project_state(skill_root=install.skill_root, repo=self.repo)
        target = initialize_uuid_database(setup._unbound_target(unresolved)).target
        m14_test_support.activate_fresh_uuid_fixture(install, project_id=target.project.project_id)
        journal, ready = self.ready_worker_journal("worker-ready-recovery.sqlite3")
        project_scope = SimpleNamespace(skill_root=install.skill_root, canonical_repo=self.repo)
        inspection = SimpleNamespace(scope=project_scope, first_issue=lambda **_: None)
        published = self.service._published_preparation
        scope_errors = []
        recovered_bindings = []

        def lookup(repo, offer, caller):
            if blocker.in_transaction:
                try:
                    return published(repo, offer, caller)
                except review_handoff_scope.ReviewHandoffScopeError as exc:
                    scope_errors.append(exc.code)
                    raise
                finally:
                    blocker.rollback()
            # The remainder of the recovered lookup identifies the saved Packet.
            recovered_bindings.append(service.resolve(repo, writing=False).binding)
            return ready.preparation_id

        admission = Future()
        with (closing(sqlite3.connect(target.db_path)) as blocker,
              mock.patch.object(review_handoff_scope, "inspect_project_scope", return_value=inspection),
              mock.patch.object(self.service, "_published_preparation", side_effect=lookup),
              mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(self.service, "_handoff_enabled", return_value=True),
              mock.patch.object(service.runner, "inspect_delegated_verification",
                                return_value=SimpleNamespace(status="passed", preparation_binding=ready.binding)),
              mock.patch.object(service, "_publication_branch_matches", return_value=True),
              mock.patch.object(service.runner, "run_delegated_verification") as launch,
              mock.patch("task_governance_tool.worker_review.run_reviews", return_value=("ok", "ok")) as run):
            blocker.execute("BEGIN EXCLUSIVE")
            self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, admission)
        self.assertEqual(scope_errors, ["finalization_project_unavailable"])
        self.assertEqual((admission.result(timeout=0), journal.read().status),
                         (service._reply(ready), "answers_ready"))
        self.assertEqual(recovered_bindings, ["matching"])
        self.assertEqual(run.call_args.args[2], ready)
        run.assert_called_once()
        launch.assert_not_called()
        self.host.send_direct_probe.assert_not_called()

    def test_sqlite_contention_saves_the_same_review_result_and_notifies_once(self):
        journal, ready = self.ready_worker_journal("worker-contention.sqlite3")
        journal._connection_timeout = 0
        errors = []
        observe, advance = journal.read_observation, journal.advance
        def read():
            try:
                return observe()
            except RepositoryError as exc:
                errors.append(exc.code)
                raise
        def write(before, event, value):
            try:
                return advance(before, event, value)
            except RepositoryError as exc:
                errors.append(exc.code)
                blocker.rollback()
                blocker.execute("BEGIN EXCLUSIVE")
                raise
        with closing(sqlite3.connect(journal.path, timeout=0)) as blocker:
            def reviews(*args, **kwargs):
                blocker.execute("BEGIN")
                blocker.execute("SELECT kind FROM events").fetchall()
                return ("format_invalid", "ok")
            def change_lock(_):
                self.assertEqual(blocker.execute("SELECT kind FROM events ORDER BY sequence").fetchall()[-1], ("ready",))
                blocker.rollback()
                self.assertEqual(errors, ["writer_busy", "observation_busy"])
            with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                  mock.patch.object(self.service, "_handoff_enabled", return_value=True),
                  mock.patch.object(self.service, "_ready_reply", return_value=service._reply(ready)),
                  mock.patch.object(journal, "read_observation", side_effect=read),
                  mock.patch.object(journal, "advance", side_effect=write),
                  mock.patch.object(self.service._closed, "wait", side_effect=change_lock),
                  mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=reviews) as run):
                self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, Future())
        self.assertEqual(errors, ["writer_busy", "observation_busy"])
        run.assert_called_once()
        saved = journal.read()
        self.assertEqual((saved.phase, saved.review_results), ("received", ("format_invalid", "ok")))
        self.host.send_direct_probe.assert_called_once_with(ready.offer.notification_id)

    def test_uncertain_review_result_write_only_recognizes_its_exact_committed_result(self):
        for committed in (False, True):
            with self.subTest(committed=committed):
                journal, ready = self.ready_worker_journal(f"worker-unknown-{committed}.sqlite3")
                self.host.reset_mock()
                advance = journal.advance
                attempted = []
                def lost_result(before, event, value):
                    if event != "review_results":
                        return advance(before, event, value)
                    attempted.append(value)
                    if committed:
                        advance(before, event, value)
                    raise RepositoryError("state_unreadable")
                with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                      mock.patch.object(self.service, "_handoff_enabled", return_value=True),
                      mock.patch.object(self.service, "_ready_reply", return_value=service._reply(ready)),
                      mock.patch.object(journal, "advance", side_effect=lost_result),
                      mock.patch("task_governance_tool.worker_review.run_reviews", return_value=("format_invalid", "ok")) as run):
                    self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, Future())
                run.assert_called_once()
                self.assertEqual(attempted, ["format_invalid,ok"])
                self.assertEqual(journal.read().phase, "received" if committed else "ready")
                self.assertEqual(self.host.send_direct_probe.call_count, int(committed))

    def test_busy_observation_after_pending_notice_resumes_collection_without_another_send(self):
        journal, ready = self.ready_worker_journal("worker-post-notice.sqlite3")
        notification_steps = self.service._notification_steps
        waits = []
        with closing(sqlite3.connect(journal.path, timeout=0)) as writer:
            def notify_then_block(*args, **kwargs):
                yield from notification_steps(*args, **kwargs)
                writer.execute("BEGIN EXCLUSIVE")
            def release(delay):
                waits.append(delay)
                writer.rollback()
            def reviews(*args, on_attention, **kwargs):
                on_attention(("launch_unknown", "in_progress"))
                return ("launch_unknown", "ok")
            with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                  mock.patch.object(self.service, "_handoff_enabled", return_value=True),
                  mock.patch.object(self.service, "_ready_reply", return_value=service._reply(ready)),
                  mock.patch.object(self.service, "_notification_steps", side_effect=notify_then_block) as notice,
                  mock.patch.object(self.service._closed, "wait", side_effect=release),
                  mock.patch("task_governance_tool.worker_review.run_reviews", side_effect=reviews) as run):
                self.service._work_owned(self.repo, self.scope, journal, self.host, self.turn, Future())
        self.assertEqual(waits, [1])
        self.assertEqual(journal.read().settled_results, ("launch_unknown", "ok"))
        notice.assert_called_once()
        run.assert_called_once()
        self.host.send_direct_probe.assert_called_once_with(ready.offer.notification_id)

    def test_recovered_originals_and_delivery_settle_in_either_order(self):
        from task_governance_tool.delegated_verification_repository import WorkerReviewGrant
        for delivery in ("accepted", "rejected", "unknown"):
            with self.subTest(delivery=delivery):
                journal = DelegationRepository(self.journal.path.with_name(f"recovery-{delivery}.sqlite3"))
                offer = replace(self.offer, worker_review=WorkerReviewGrant())
                journal.create_offer(offer)
                state = journal.advance(journal.read(), "claim", self.turn)
                state = journal.advance(state, "accepted", self.binding)
                state = journal.advance(state, "publish", self.binding)
                state = journal.advance(state, "ready", "tg_review_preparation_" + "5" * 16)
                notice = ("ok", "collection_pending")
                state = journal.advance(state, "review_results", state.encode_results(notice))
                state = journal.advance(state, "dispatch", self.turn)
                state = journal.advance(state, "review_settled", "ok,ok")
                self.assertEqual(state.phase, "dispatching")
                self.assertEqual(service._reply(state)["status"], "answers_ready")
                state = journal.advance(state, "sent", delivery)
                self.assertEqual((state.phase, state.status, state.receipt), ("sent", "answers_ready", None))
                self.assertEqual(state.needs_notification_reconciliation(), delivery != "rejected")
                if delivery == "accepted":
                    state = journal.advance(state, "received", str(uuid4()))
                    self.assertEqual((state.phase, state.status), ("received", "answers_ready"))
                self.assertEqual((state.transport, state.fence, state.review_results), (delivery, self.turn, notice))
                self.assertEqual(journal.read(), state)

    def test_reopening_each_phase_does_not_reacquire_the_consumed_right(self):
        before = self.journal.read()
        claiming = self.journal.advance(before, "claim", self.turn)
        self.assertFalse(service._reply(claiming)["parent_may_end"])
        accepted = self.journal.advance(claiming, "accepted", self.binding)
        reopened = DelegationRepository(self.journal.path)
        self.assertEqual(reopened.read(), accepted)
        self.assertTrue(service._reply(accepted)["parent_may_end"])
        for stale in (before, claiming):
            with self.assertRaises(RepositoryError):
                reopened.advance(stale, "claim", self.turn)
        self.assertEqual(reopened.read(), accepted)

    def test_acceptance_checks_deployment_once_after_the_parent_read(self):
        calls = []
        admission_calls = []

        def compatible():
            calls.append("deployment")
            return True

        def execute(_target, _basis, *, attempt_id, on_admitted, **kwargs):
            calls.clear()
            on_admitted(attempt_id, self.binding)
            admission_calls.extend(calls)

        self.host.require_active_parent.side_effect = lambda: calls.append("parent")
        with (mock.patch.object(self.service, "_compatible", side_effect=compatible),
              mock.patch.object(service, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(service, "resolve", return_value=self.scope),
              mock.patch.object(service.runner, "run_delegated_verification", side_effect=execute),
              mock.patch.object(self.service, "_reconcile", return_value=None)):
            admission = Future()
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, admission)
        self.assertEqual(admission_calls, ["parent", "deployment"])
        self.assertTrue(admission.result(timeout=1)["parent_may_end"])
        self.assertEqual(self.journal.read().phase, "accepted")

    def observe_outage_notice_authority(self, repo, scope, offer):
        # These fixtures have no Git checkout. Only the Packet comparison is
        # unavailable. Recheck the simulated project permission at dispatch.
        self.assertEqual((repo, scope, offer), (self.repo, self.scope, self.offer))
        return lambda: self.service._delivery_enabled(repo, offer)

    def exercise_git_outage(self, *, recover_at=None, withdraw_at_deadline=False, publishing=False,
                            intermittent_contention=False):
        state = self.accepted()
        if publishing:
            state = self.journal.advance(state, "publish", self.binding)
        elapsed = 0
        observations = []
        preparation = "tg_review_preparation_" + "6" * 16
        read_journal = self.journal.read_observation
        reads = 0

        def read():
            nonlocal reads
            reads += 1
            if intermittent_contention and reads % 10 == 0:
                raise RepositoryError("observation_busy")
            return read_journal()

        def wait(seconds):
            nonlocal elapsed
            self.assertGreater(seconds, 0)
            elapsed += seconds
            self.assertLessEqual(elapsed, 630)

        def settle(_repo, _target, journal, current, _caller):
            observations.append(elapsed)
            if recover_at is None or elapsed < recover_at:
                raise service.runner.VerificationRunnerGitUnavailable()
            if current.phase == "accepted":
                current = journal.advance(current, "publish", current.binding)
            journal.advance(current, "ready", preparation)

        def permitted(*args):
            return not (withdraw_at_deadline and 600 in observations)

        with (mock.patch.object(service, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(self.service._closed, "wait", side_effect=wait),
              mock.patch.object(self.journal, "read_observation", side_effect=read),
              mock.patch.object(self.service, "_delivery_enabled", side_effect=permitted),
              mock.patch.object(self.service, "_observe_notice_authority", self.observe_outage_notice_authority),
              mock.patch.object(self.service, "_settle", side_effect=settle),
              mock.patch.object(service.runner, "run_delegated_verification") as launch):
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
            result = self.journal.read()
            if result.phase == "received":
                self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
                self.assertEqual(self.journal.read(), result)
            launch.assert_not_called()
        self.assertEqual(result.offer, state.offer)
        return elapsed, result

    def test_git_outage_at_deadline_notifies_the_original_parent_once(self):
        elapsed, result = self.exercise_git_outage(intermittent_contention=True)
        self.assertEqual((elapsed, result.phase, result.reason), (600, "received", "git_reconciliation_required"))
        self.assertFalse(result.can_recover_unissued_handoff())
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def test_git_outage_after_publication_intent_preserves_its_original_notice(self):
        elapsed, result = self.exercise_git_outage(publishing=True, intermittent_contention=True)
        self.assertEqual((elapsed, result.phase, result.reason), (600, "received", "git_reconciliation_required"))
        self.assertTrue(result.can_recover_unissued_handoff())
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def test_git_recovery_on_last_observation_publishes_without_notifying(self):
        elapsed, result = self.exercise_git_outage(recover_at=599, intermittent_contention=True)
        self.assertEqual((elapsed, result.phase, result.binding), (600, "ready", self.binding))
        self.host.send_direct_probe.assert_not_called()

    def test_lost_authority_at_git_deadline_preserves_original_attempt(self):
        elapsed, result = self.exercise_git_outage(withdraw_at_deadline=True, intermittent_contention=True)
        self.assertEqual((elapsed, result.phase, result.reason), (600, "accepted", None))
        self.host.send_direct_probe.assert_not_called()

    def test_blocked_deadline_write_rechecks_git_when_authority_returns(self):
        state = self.journal.advance(self.accepted(), "publish", self.binding)
        self.journal._connection_timeout = 0
        preparation = "tg_review_preparation_" + "6" * 16
        elapsed = 0
        wakeups = iter((600, 630, 660))
        observations = []
        blocked_writes = []
        advance = self.journal.advance

        def wait(_seconds):
            nonlocal elapsed
            elapsed = next(wakeups)

        def settle(_repo, _target, journal, current, _caller):
            observations.append(elapsed)
            if elapsed < 660:
                raise service.runner.VerificationRunnerGitUnavailable()
            journal.advance(current, "ready", preparation)

        def write(before, event, value):
            if event == "failed" and not blocked_writes:
                with closing(sqlite3.connect(self.journal.path, timeout=0)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    try:
                        return advance(before, event, value)
                    except RepositoryError as error:
                        blocked_writes.append((elapsed, error.code))
                        raise
            return advance(before, event, value)

        with (mock.patch.object(service, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(self.service._closed, "wait", side_effect=wait),
              mock.patch.object(self.journal, "advance", side_effect=write),
              mock.patch.object(self.service, "_delivery_enabled", side_effect=lambda *_: None if elapsed == 630 else True),
              mock.patch.object(self.service, "_settle", side_effect=settle),
              mock.patch.object(service.runner, "run_delegated_verification") as launch):
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
        self.assertEqual(blocked_writes, [(600, "writer_busy")])
        self.assertEqual(observations, [0, 600, 660])
        self.assertEqual(self.journal.read(), state.advance("ready", preparation))
        launch.assert_not_called()
        self.host.send_direct_probe.assert_not_called()

    def test_lost_reply_to_committed_deadline_failure_uses_the_recorded_outcome(self):
        advance = self.journal.advance
        committed_failures = []

        def lose_failure_reply(before, event, value):
            after = advance(before, event, value)
            if event == "failed":
                committed_failures.append(after.reason)
                raise RepositoryError("state_unreadable")
            return after

        with mock.patch.object(self.journal, "advance", side_effect=lose_failure_reply):
            elapsed, result = self.exercise_git_outage(intermittent_contention=True)
        self.assertEqual((elapsed, result.phase, committed_failures), (630, "received", ["git_reconciliation_required"]))
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def check_journal_busy_at_deadline(self, *, advance_phase):
        state = self.accepted()
        elapsed = 0
        wakeups = iter((600, 630, 1230))
        observations = []
        read_journal = self.journal.read_observation

        def wait(_seconds):
            nonlocal elapsed
            elapsed = next(wakeups)
            if elapsed == 630 and advance_phase:
                self.journal.advance(state, "publish", self.binding)

        def read():
            if elapsed == 600:
                raise RepositoryError("observation_busy")
            return read_journal()

        def settle(_repo, _target, _journal, current, _caller):
            observations.append((elapsed, current.phase))
            raise service.runner.VerificationRunnerGitUnavailable()

        with (mock.patch.object(service, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(self.service._closed, "wait", side_effect=wait),
              mock.patch.object(self.journal, "read_observation", side_effect=read),
              mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(self.service, "_observe_notice_authority", self.observe_outage_notice_authority),
              mock.patch.object(self.service, "_settle", side_effect=settle),
              mock.patch.object(service.runner, "run_delegated_verification") as launch):
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
        result = self.journal.read()
        self.assertEqual((result.offer, result.phase, result.reason), (state.offer, "received", "git_reconciliation_required"))
        launch.assert_not_called()
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        return observations

    def test_busy_journal_across_deadline_checks_git_as_soon_as_the_state_is_readable(self):
        self.assertEqual(self.check_journal_busy_at_deadline(advance_phase=False), [(0, "accepted"), (630, "accepted")])

    def test_new_publication_phase_after_journal_contention_gets_its_own_observation_window(self):
        self.assertEqual(self.check_journal_busy_at_deadline(advance_phase=True),
                         [(0, "accepted"), (630, "publishing"), (1230, "publishing")])

    def test_git_outage_cannot_dispatch_while_delivery_authority_is_unknown(self):
        state = self.accepted()
        failed_at_deadline = False
        elapsed = 0

        def settle(*args):
            nonlocal failed_at_deadline
            failed_at_deadline = elapsed >= 600
            raise service.runner.VerificationRunnerGitUnavailable()

        def wait(seconds):
            nonlocal elapsed
            elapsed += seconds
            if failed_at_deadline:
                self.service._closed.set()

        with (mock.patch.object(service, "monotonic", side_effect=lambda: elapsed),
              mock.patch.object(self.service._closed, "wait", side_effect=wait),
              mock.patch.object(self.service, "_delivery_enabled", side_effect=lambda *_: None if failed_at_deadline else True),
              mock.patch.object(self.service, "_settle", side_effect=settle)):
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
        self.assertTrue(failed_at_deadline)
        self.assertEqual(self.journal.read(), state)
        self.host.send_direct_probe.assert_not_called()

    def test_accepted_worker_recovers_after_consecutive_exclusive_journal_locks(self):
        state = self.accepted()
        admission = Future()
        admission.set_result(service._reply(state))
        delays = []
        with closing(sqlite3.connect(self.journal.path, timeout=0)) as writer:
            writer.execute("BEGIN EXCLUSIVE")

            def release_after_backoff(delay):
                delays.append(delay)
                self.assertLessEqual(len(delays), 7)
                if len(delays) == 7:
                    writer.rollback()

            with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                  mock.patch.object(self.service._closed, "wait", side_effect=release_after_backoff),
                  mock.patch.object(service.runner, "inspect_delegated_verification",
                                    return_value=DelegatedRunnerObservation("failed")) as inspect,
                  mock.patch.object(service.runner, "run_delegated_verification") as launch):
                settled = self.service._reconcile(self.repo, self.target, self.journal, state, self.caller, admission)
        self.assertEqual(delays, [1, 2, 4, 8, 16, 30, 30])
        self.assertEqual((settled.phase, settled.reason), ("failed", "verification_failed"))
        inspect.assert_called_once()
        launch.assert_not_called()
        self.notify(settled)
        self.host.send_direct_probe.assert_called_once()
        self.assertEqual(self.journal.read().phase, "received")

    def test_shared_reader_delays_publication_until_one_ready_preparation(self):
        git(self.repo, "init", "--quiet", "-b", "work")
        state = self.accepted()
        preparation_id = "tg_review_preparation_" + "5" * 16
        self.journal._connection_timeout = 0
        published = []
        delays = []

        def publish(_repo, offer, *, begin_publication, **kwargs):
            if begin_publication():
                published.append(offer.attempt_id)
                return {"preparation_id": preparation_id}

        with closing(sqlite3.connect(self.journal.path, timeout=0)) as reader:
            reader.execute("BEGIN")
            reader.execute("SELECT kind FROM events").fetchall()

            def release_after_three_conflicts(delay):
                self.assertEqual(self.journal.read_observation(), state)
                self.assertEqual(published, [])
                delays.append(delay)
                self.assertLessEqual(len(delays), 3)
                if len(delays) == 3:
                    reader.rollback()

            with (mock.patch.object(self.service._closed, "wait", side_effect=release_after_three_conflicts),
                  mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                  mock.patch.object(service.runner, "run_delegated_verification") as launch,
                  mock.patch.object(service.runner, "inspect_delegated_verification",
                                    return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)),
                  mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=publish)):
                result = self.service._reconcile(self.repo, self.target, self.journal, state, self.caller, Future())
            events = reader.execute("SELECT kind FROM events ORDER BY sequence").fetchall()
        self.assertEqual(events, [("claim",), ("accepted",), ("publish",), ("ready",)])
        self.assertEqual((result.phase, result.preparation_id), ("ready", preparation_id))
        self.assertEqual(self.journal.read(), result)
        self.assertEqual(published, [self.offer.attempt_id])
        self.assertEqual(delays, [1, 2, 4])
        launch.assert_not_called()

    def test_begin_write_contention_preserves_the_unused_transition(self):
        state = self.accepted()
        self.journal._connection_timeout = 0
        with closing(sqlite3.connect(self.journal.path, timeout=0)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaises(RepositoryError) as refused:
                self.journal.advance(state, "publish", self.binding)
            self.assertEqual(refused.exception.code, "writer_busy")
            self.assertEqual(self.journal.read_observation(), state)
        self.assertEqual(self.journal.advance(state, "publish", self.binding).phase, "publishing")

    def test_ambiguous_write_failures_keep_the_ordinary_error(self):
        from task_governance_tool.review_wait_runtime import review_wait_repository
        for code, active, rollback_fails in (
                (sqlite3.SQLITE_BUSY, False, False),
                (sqlite3.SQLITE_BUSY, True, True),
                (sqlite3.SQLITE_LOCKED, True, False),
                (sqlite3.SQLITE_IOERR, True, False)):
            with self.subTest(code=code, active=active, rollback_fails=rollback_fails):
                connection = mock.Mock(in_transaction=active)
                error = sqlite3.OperationalError()
                error.sqlite_errorcode = code
                connection.commit.side_effect = error
                if rollback_fails:
                    connection.rollback.side_effect = sqlite3.OperationalError()
                with (mock.patch.object(review_wait_repository, "connect_traced", return_value=connection),
                      self.assertRaises(RepositoryError) as refused,
                      self.journal._connection(write=True, classify_busy=True)):
                    pass
                self.assertEqual(refused.exception.code, "state_unreadable")

    def test_only_the_shared_no_launch_decision_can_offer_a_manual_receipt(self):
        state = self.accepted()
        for status, reason, expected in (("failed", "runtime_unavailable", "verification_failed"),
                                         ("failed", "process_setup_failed", "verification_failed"),
                                         ("pending", "runner_state_invalid", "verification_unknown"),
                                         ("cleanup_only", "runner_state_invalid", "verification_unknown")):
            with (self.subTest(status=status, reason=reason),
                  mock.patch.object(service.runner, "inspect_delegated_verification",
                                    return_value=DelegatedRunnerObservation(status, reason)),
                  mock.patch.object(self.journal, "advance") as advance):
                self.service._settle(self.repo, self.target, self.journal, state, self.caller)
                advance.assert_called_once_with(state, "failed", expected)

    def test_busy_reconciliation_stops_on_opt_out_without_changing_the_attempt(self):
        state, admission = self.accepted(), Future()
        with (closing(sqlite3.connect(self.journal.path, timeout=0)) as writer,
              mock.patch.object(self.service, "_delivery_enabled", side_effect=[True, False]),
              mock.patch.object(self.service._closed, "wait") as wait,
              mock.patch.object(self.service, "_settle") as settle):
            writer.execute("BEGIN EXCLUSIVE")
            result = self.service._reconcile(self.repo, self.target, self.journal, state, self.caller, admission)
        self.assertIsNone(result)
        wait.assert_called_once_with(1)
        self.assertFalse(admission.result()["parent_may_end"])
        self.assertEqual(self.journal.read(), state)
        settle.assert_not_called()

    def test_reconciliation_reuses_publication_after_busy_stores_and_git_ignore_timeout(self):
        from hashlib import sha256
        from tests.test_review_continuation import basis
        from tests.test_review_preparation_repository import record
        from task_governance_tool.review_finalization_repository import FinalizationRecord, FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository

        git(self.repo, "init", "--quiet", "-b", "work")
        (self.repo / ".gitignore").write_text("/reviews/\n", encoding="utf-8")
        state = self.journal.advance(self.accepted(), "publish", self.binding)
        locator = PreparationRepository(self.paths.review_preparation_store(self.parent, self.basis.task_id, 1))
        intent = FinalizationRepository(self.paths.review_finalization_store(self.parent, self.basis.task_id, 1))
        packet = self.offer.directory + "/packet.json"
        results = tuple(self.offer.directory + f"/review-{i}.json" for i in (1, 2))
        packet_file = self.repo / packet
        packet_file.parent.mkdir(parents=True)
        packet_file.write_bytes(b"{}")
        digest = sha256(packet_file.read_bytes()).hexdigest()
        bound = self.offer.handoff_basis()
        locator_basis = dict(bound)
        locator_basis["parent_session_id"] = locator_basis.pop("parent_thread_id")
        prep = record(route="integrated", basis=basis(**locator_basis), packet_path=packet, packet_digest=digest,
                      result_paths=results, finalization_store=intent.path.name)
        intent_basis = dict(bound, version=1, task_status="review_pending",
                            artifact_manifest_id=prep.basis["artifact_manifest_id"])
        with locator.serial(initial=prep), intent.serial(initial=FinalizationRecord(
                intent_basis, packet, digest, results, self.offer.branch)):
            pass

        run = subprocess.run
        observe_packet = []

        def check_ignore(args, **kwargs):
            if "check-ignore" in args and args[-1] == packet:
                observe_packet.append(packet)
                if len(observe_packet) in (1, 3):
                    raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            return run(args, **kwargs)

        with (closing(sqlite3.connect(locator.path, timeout=0)) as locator_writer,
              closing(sqlite3.connect(intent.path, timeout=0)) as intent_writer):
            locator_writer.execute("BEGIN EXCLUSIVE")
            intent_writer.execute("BEGIN EXCLUSIVE")
            def release_in_order(delay):
                if delay == 2:
                    locator_writer.rollback()
                elif delay == 8:
                    intent_writer.rollback()
                self.assertLessEqual(delay, 16)

            with (mock.patch.object(self.service._closed, "wait", side_effect=release_in_order) as wait,
                  mock.patch.object(self.service, "_delivery_enabled", return_value=True),
                  mock.patch.object(service, "resolve", return_value=self.scope),
                  mock.patch.object(subprocess, "run", side_effect=check_ignore),
                  mock.patch.object(service.runner, "inspect_delegated_verification",
                                    return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)),
                  mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
                settled = self.service._reconcile(self.repo, self.target, self.journal, state, self.caller, Future())
                self.assertEqual((settled.phase, settled.preparation_id), ("ready", prep.preparation_id))
                unavailable = self.service._ready_reply(self.repo, self.target, settled, self.caller)
                self.assertFalse(unavailable["parent_may_end"])
                restored = self.service._ready_reply(self.repo, self.target, settled, self.caller)
                self.assertEqual((restored["parent_may_end"], restored["preparation_id"]), (True, prep.preparation_id))
        self.assertEqual(wait.call_args_list, [mock.call(1), mock.call(2), mock.call(4), mock.call(8), mock.call(16)])
        self.assertEqual(self.journal.read(), settled)
        self.assertEqual(observe_packet, [packet] * 4)
        self.assertEqual(sha256(packet_file.read_bytes()).hexdigest(), digest)
        publish.assert_not_called()

    def test_damaged_journal_stops_reconciliation_without_treating_it_as_contention(self):
        state, admission = self.accepted(), Future()
        with closing(sqlite3.connect(self.journal.path)) as writer:
            writer.execute("PRAGMA user_version = 2")
        with (mock.patch.object(self.service, "_delivery_enabled", side_effect=[True, True]),
              mock.patch.object(self.service._closed, "wait") as wait,
              mock.patch.object(self.service, "_settle") as settle):
            result = self.service._reconcile(self.repo, self.target, self.journal, state, self.caller, admission)
        self.assertIsNone(result)
        self.assertFalse(admission.result()["parent_may_end"])
        wait.assert_called_once_with(1)
        settle.assert_not_called()

    def test_uncertain_or_changed_deployment_rejects_before_intake(self):
        arguments = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        for comparison in ("different", "unknown"):
            with self.subTest(comparison=comparison), mock.patch.object(self.service, "_compatible", return_value=False), \
                    mock.patch.object(service, "resolve") as resolve:
                reply = self.service.handle(None, arguments, {"threadId": self.parent, "turnId": self.turn})
                self.assertEqual(reply.get("error"), "runtime_identity_unavailable", reply)
                self.assertFalse(reply["parent_may_end"])
                resolve.assert_not_called()
                self.assertEqual(self.journal.read().phase, "offered")

    def test_failed_idle_parent_receives_notice_once_despite_response_loss(self):
        state = self.failed()
        self.host.read_parent.return_value = replace(self.host.read_parent.return_value, status="failed")
        self.host.send_direct_probe.side_effect = TimeoutError()
        self.notify(state)
        recovered = self.journal.read()
        self.assertEqual(recovered.phase, "received")
        self.assertEqual(recovered.transport, "unknown")
        self.assertEqual(recovered.receipt, self.host.observe_receipt.return_value)
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def test_interrupted_parent_receives_notice_only_when_terminal_and_idle(self):
        idle = replace(self.host.read_parent.return_value, status="interrupted")
        observations = []
        for status, thread_status in (("inProgress", "idle"), ("interrupted", "active"),
                                      ("interrupted", "notLoaded"), ("interrupted", "systemError")):
            observations.extend([replace(idle, status=status, thread_status=thread_status)] * 2)
        self.host.read_parent.side_effect = [*observations, idle, idle]
        self.notify(self.failed())
        self.assertEqual(self.host.read_parent.call_count, len(observations) + 2)
        self.assertEqual(self.journal.read().phase, "received")
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def test_active_polls_share_one_full_check_until_the_send_fence(self):
        idle = self.host.read_parent.return_value
        active = replace(idle, status="inProgress", thread_status="active")
        self.host.read_parent.side_effect = [active] * 12 + [idle, idle]
        checks = []

        def compatible():
            checks.append(self.host.read_parent.call_count)
            return True

        with (mock.patch.object(self.service, "_compatible", side_effect=compatible),
              mock.patch.object(service, "read_choices", return_value=(None, {"review_wait": True})),
              mock.patch.object(service, "resolve", return_value=self.scope) as resolve):
            self.notify(self.failed(), admitted=lambda: self.service._delivery_enabled(self.repo, self.offer))
        self.assertEqual(checks, [0, 14])
        self.assertEqual(resolve.call_count, 2)
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        self.assertEqual(self.journal.read().phase, "received")

    def test_delivery_choice_defaults_and_fail_closed_errors_share_one_observation(self):
        auto = replace(self.offer, auto_finalize=True, worker_review=service.WorkerReviewGrant(),
                       commit_message="Finish the reviewed fixture")
        for offer, choices, expected in (
                (auto, {"review_wait": True}, True),
                (auto, {"automatic_finalization": True}, False),
                (auto, {"review_wait": True, "automatic_finalization": False}, False),
                (self.offer, {"review_wait": True, "automatic_finalization": False}, True),
                (self.offer, {}, False),
                (auto, OSError("temporary fixture read error"), None),
                (self.offer, OSError("temporary fixture read error"), None),
                (auto, ValueError("malformed fixture choices"), False),
                (self.offer, ValueError("malformed fixture choices"), False)):
            with self.subTest(auto=offer.auto_finalize, choices=choices):
                read = ({"side_effect": choices} if isinstance(choices, Exception)
                        else {"return_value": (None, choices)})
                with (mock.patch.object(service, "read_choices", **read) as observe,
                      mock.patch.object(service, "resolve", return_value=self.scope) as resolve):
                    self.assertIs(self.service._delivery_enabled(self.repo, offer), expected)
                observe.assert_called_once()
                self.assertEqual(resolve.call_count, int(expected is True))

    def test_authority_withdrawn_during_active_wait_stops_on_periodic_check(self):
        before = self.failed()
        self.host.read_parent.return_value = replace(self.host.read_parent.return_value,
                                                     status="inProgress", thread_status="active")
        now = 0

        def elapse(seconds):
            nonlocal now
            now += seconds

        admitted = mock.Mock(side_effect=[True, False])
        with (mock.patch.object(service, "monotonic", side_effect=lambda: now),
              mock.patch.object(self.service._closed, "wait", side_effect=elapse)):
            self.service._notify(self.paths, self.journal, self.host, before, admitted=admitted,
                                 timeout=2 * service._PASSIVE_AUTHORITY_CHECK_SECONDS)
        self.assertEqual(admitted.call_count, 2)
        self.assertEqual(self.host.read_parent.call_count, service._PASSIVE_AUTHORITY_CHECK_SECONDS)
        self.assertEqual(self.journal.read(), before)
        self.host.send_direct_probe.assert_not_called()

    def assert_withdrawal_during_fence_read_preserves_send_right(self, withdraw):
        before = self.failed()
        choices = {"review_wait": True}
        idle = self.host.read_parent.return_value

        def observations():
            yield idle
            withdraw(choices)
            yield idle

        self.host.read_parent.side_effect = observations()
        with (mock.patch.object(service, "read_choices", return_value=(None, choices)),
              mock.patch.object(service, "resolve", return_value=self.scope)):
            self.notify(before, admitted=lambda: self.service._delivery_enabled(self.repo, self.offer))
        self.assertEqual(self.host.read_parent.call_count, 2)
        self.assertEqual(self.journal.read(), before)
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_shutdown_during_fence_read_prevents_dispatch(self):
        self.assert_withdrawal_during_fence_read_preserves_send_right(lambda _: self.service.close())

    def test_policy_withdrawn_during_fence_read_prevents_dispatch(self):
        self.assert_withdrawal_during_fence_read_preserves_send_right(lambda choices: choices.update(review_wait=False))

    def test_project_rebound_during_fence_read_prevents_dispatch(self):
        self.assert_withdrawal_during_fence_read_preserves_send_right(lambda _: setattr(self.target, "binding_generation", 2))

    def test_temporarily_unreadable_delivery_policy_retains_one_send(self):
        # Initial check unavailable, last check unavailable, then both succeed.
        eligible = mock.Mock(side_effect=[None, True, None, True, True])
        self.notify(self.failed(), admitted=eligible)
        self.assertEqual(eligible.call_count, 5)
        self.assertEqual(self.host.read_parent.call_count, 4)
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        self.assertEqual(self.journal.read().phase, "received")

    def test_restart_after_saving_send_intent_observes_only_original_fence(self):
        old = self.journal.advance(self.failed(), "dispatch", self.turn)
        self.notify(old)
        self.host.send_direct_probe.assert_not_called()
        self.assertEqual(self.journal.read().receipt, self.host.observe_receipt.return_value)
        self.assertEqual(self.host.observe_receipt.call_args.args, (self.offer.notification_id, self.turn))

    def test_definitive_rejection_is_retained_without_an_observation_or_resend(self):
        self.host.send_direct_probe.return_value = "rejected"
        self.notify(self.failed())
        rejected = self.journal.read()
        self.assertEqual((rejected.phase, rejected.transport, rejected.receipt), ("sent", "rejected", None))
        self.notify(rejected)
        self.host.observe_receipt.assert_not_called()
        self.host.send_direct_probe.assert_called_once()
        with self.assertRaises(RepositoryError):
            self.journal.advance(rejected, "received", str(uuid4()))

    def test_parent_switch_before_dispatch_and_project_optout_do_not_send(self):
        old = self.failed()
        original = self.host.read_parent.return_value
        new_turn = replace(original, turn_id=str(uuid4()), status="inProgress", thread_status="active")
        self.host.read_parent.side_effect = chain([original], repeat(new_turn))
        self.notify(old)
        self.host.read_parent.side_effect = None
        self.service._notify(self.paths, self.journal, self.host, old, admitted=lambda: False, timeout=.3, interval=.005)
        self.assertEqual(self.journal.read(), old)
        self.host.send_direct_probe.assert_not_called()

    def test_transient_pre_send_contention_retains_the_worker_until_delivery(self):
        from contextlib import contextmanager
        lease = service.ParentDispatchRepository.serial
        attempts = []

        @contextmanager
        def busy_once(repository):
            attempts.append(repository.path)
            if len(attempts) == 1:
                raise RepositoryError("writer_busy")
            with lease(repository):
                yield

        with mock.patch.object(service.ParentDispatchRepository, "serial", busy_once):
            self.notify(self.failed())
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.journal.read().phase, "received")
        self.host.send_direct_probe.assert_called_once()

    def assert_notification_write_recovers(self, event, *, delivery="accepted"):
        before = self.failed()
        advance = self.journal.advance
        read = self.journal.read_observation
        attempts, observations, waits = [], [], []
        self.host.send_direct_probe.return_value = delivery
        with closing(sqlite3.connect(self.journal.path, timeout=0)) as reader:
            def hold_shared_lock(state, kind, value):
                if kind == event:
                    if not attempts:
                        reader.execute("BEGIN")
                        reader.execute("SELECT count(*) FROM events").fetchone()
                    attempts.append(kind)
                return advance(state, kind, value)

            def observe():
                observations.append(event)
                if len(observations) <= 2:
                    raise RepositoryError("observation_busy")
                return read()

            def release_after_three_busy_commits(seconds):
                waits.append(seconds)
                self.assertLessEqual(len(waits), 8)
                if len(attempts) == 3 and reader.in_transaction:
                    reader.rollback()
                return False

            with (mock.patch.object(self.journal, "_connection_timeout", 0),
                  mock.patch.object(self.journal, "advance", side_effect=hold_shared_lock),
                  mock.patch.object(self.journal, "read_observation", side_effect=observe),
                  mock.patch.object(self.service._closed, "wait", side_effect=release_after_three_busy_commits)):
                self.notify(before)
        self.assertEqual(len(attempts), 4)
        self.assertEqual(len(observations), 5)
        self.assertEqual(waits, [.005, .01, .02, .04, .08])
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        saved = self.journal.read()
        self.assertEqual((saved.transport, saved.fence), (delivery, self.turn))
        if delivery == "rejected":
            self.host.observe_receipt.assert_not_called()
            self.assertEqual((saved.phase, saved.receipt), ("sent", None))
        else:
            self.host.observe_receipt.assert_called_once()
            self.assertEqual((saved.phase, saved.receipt), ("received", self.host.observe_receipt.return_value))

    def test_shared_reader_blocking_dispatch_releases_to_one_delivery(self):
        self.assert_notification_write_recovers("dispatch")
        self.assertEqual(self.host.read_parent.call_count, 8)
        with closing(sqlite3.connect(self.journal.path)) as reader:
            self.assertEqual(reader.execute("SELECT count(*) FROM events WHERE kind='dispatch'").fetchone(), (1,))

    def test_monotonic_deadline_precedes_reservation_and_transport(self):
        for milliseconds in (349, 350, 351):
            with self.subTest(milliseconds=milliseconds):
                self.host.reset_mock()
                journal = service.DelegationRepository(self.journal.path.with_name(f"deadline-{milliseconds}.sqlite"))
                journal.create_offer(self.offer)
                state = journal.advance(journal.read(), "claim", self.turn)
                state = journal.advance(state, "accepted", self.binding)
                state = journal.advance(state, "failed", "verification_failed")
                now = 0
                parent = self.host.read_parent.return_value

                def read_parent():
                    nonlocal now
                    if self.host.read_parent.call_count == 2:
                        now = milliseconds / 1000
                    return parent

                self.host.read_parent.side_effect = read_parent
                with mock.patch.object(service, "monotonic", side_effect=lambda: now):
                    self.service._notify(self.paths, journal, self.host, state, admitted=lambda: True, timeout=.350)
                sends = int(milliseconds < 350)
                self.assertEqual(self.host.send_direct_probe.call_count, sends)
                self.assertEqual(self.host.observe_receipt.call_count, sends)
                self.assertEqual(journal.read().fence, self.turn if sends else None)

    def test_expiry_immediately_after_commit_consumes_only_the_reserved_intent(self):
        before = self.failed()
        advance = self.journal.advance
        now = 0
        parent = self.host.read_parent.return_value

        def read_parent():
            nonlocal now
            now = .349
            return parent

        def reserve(state, event, value):
            nonlocal now
            saved = advance(state, event, value)
            if event == "dispatch":
                self.assertEqual(self.journal.read(), saved)
                now = .350
            return saved

        self.host.read_parent.side_effect = read_parent
        with (mock.patch.object(service, "monotonic", side_effect=lambda: now),
              mock.patch.object(self.journal, "advance", side_effect=reserve)):
            self.notify(before)
        dispatched = self.journal.read()
        self.assertEqual((dispatched.phase, dispatched.fence, dispatched.transport, dispatched.receipt),
                         ("dispatching", self.turn, None, None))
        self.assertEqual(dispatched.notice_repair_receipt_ids, ())
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_shutdown_immediately_after_commit_also_preserves_the_send_fence(self):
        before = self.failed()
        advance = self.journal.advance

        def reserve(state, event, value):
            saved = advance(state, event, value)
            if event == "dispatch":
                self.service.close()
            return saved

        with mock.patch.object(self.journal, "advance", side_effect=reserve):
            self.notify(before)
        self.assertEqual((self.journal.read().phase, self.journal.read().fence), ("dispatching", self.turn))
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()

    def test_shared_reader_blocking_unknown_transport_preserves_original_receipt(self):
        self.assert_notification_write_recovers("sent", delivery="unknown")

    def test_shared_reader_blocking_rejection_saves_it_without_reading_receipt(self):
        self.assert_notification_write_recovers("sent", delivery="rejected")

    def test_shared_reader_blocking_receipt_saves_it_without_calling_host_again(self):
        self.assert_notification_write_recovers("received")

    def assert_notification_write_reply_loss(self, event):
        before = self.failed()
        advance = self.journal.advance
        def lose_reply(state, kind, value):
            saved = advance(state, kind, value)
            if kind == event:
                raise RepositoryError("state_unreadable")
            return saved

        with mock.patch.object(self.journal, "advance", side_effect=lose_reply):
            self.notify(before)
        if event == "dispatch":
            self.host.send_direct_probe.assert_not_called()
        else:
            self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        self.host.observe_receipt.assert_called_once()
        self.assertEqual(self.host.observe_receipt.call_args.args, (self.offer.notification_id, self.turn))
        saved = self.journal.read()
        self.assertEqual((saved.phase, saved.receipt), ("received", self.host.observe_receipt.return_value))

    def test_lost_dispatch_commit_reply_uses_only_the_saved_fence(self):
        self.assert_notification_write_reply_loss("dispatch")

    def test_lost_transport_commit_reply_keeps_the_one_sent_message(self):
        self.assert_notification_write_reply_loss("sent")

    def test_lost_receipt_commit_reply_does_not_repeat_host_observation(self):
        self.assert_notification_write_reply_loss("received")

    def assert_uncertain_transport_record(self, transport, *, observation=None):
        before = self.failed()
        advance = self.journal.advance
        self.host.send_direct_probe.return_value = transport

        def refuse_transport_record(state, kind, value):
            if kind == "sent":
                raise RepositoryError("state_unreadable")
            return advance(state, kind, value)

        with (mock.patch.object(self.journal, "advance", side_effect=refuse_transport_record) as writes,
              mock.patch.object(self.journal, "read_observation",
                                side_effect=observation or self.journal.read_observation)):
            if observation is None:
                self.notify(before)
            else:
                with self.assertRaises(RepositoryError):
                    self.notify(before)
        saved = self.journal.read()
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)
        self.assertIsNone(saved.transport)
        if observation is None and transport != "rejected":
            self.host.observe_receipt.assert_called_once()
            self.assertEqual(self.host.observe_receipt.call_args.args, (self.offer.notification_id, self.turn))
            self.assertEqual((saved.phase, saved.receipt), ("received", self.host.observe_receipt.return_value))
            self.assertEqual([call.args[1] for call in writes.call_args_list], ["dispatch", "sent", "received"])
        else:
            self.host.observe_receipt.assert_not_called()
            self.assertEqual((saved.phase, saved.receipt), ("dispatching", None))
            self.assertEqual([call.args[1] for call in writes.call_args_list], ["dispatch", "sent"])

    def test_uncertain_transport_record_after_acceptance_uses_original_fence(self):
        self.assert_uncertain_transport_record("accepted")

    def test_uncertain_transport_record_after_unknown_delivery_uses_original_fence(self):
        self.assert_uncertain_transport_record("unknown")

    def test_uncertain_transport_record_after_rejection_does_not_observe(self):
        self.assert_uncertain_transport_record("rejected")

    def test_uncertain_transport_record_with_new_fence_does_not_observe(self):
        self.assert_uncertain_transport_record("accepted", observation=lambda: replace(self.journal.read(), fence=str(uuid4())))

    def test_uncertain_transport_record_with_unreadable_journal_does_not_observe(self):
        self.assert_uncertain_transport_record("accepted", observation=RepositoryError("state_unreadable"))

    def test_ambiguous_dispatch_failure_with_unused_intent_does_not_retry_send(self):
        before = self.failed()
        with mock.patch.object(self.journal, "advance", side_effect=RepositoryError("state_unreadable")) as advance:
            self.notify(before)
        advance.assert_called_once()
        self.host.send_direct_probe.assert_not_called()
        self.host.observe_receipt.assert_not_called()
        self.assertEqual(self.journal.read(), before)

    def test_dispatch_lease_cleanup_error_preserves_known_rejection(self):
        from contextlib import contextmanager
        lease = service.ParentDispatchRepository.serial
        before = self.failed()
        self.host.send_direct_probe.return_value = "rejected"

        @contextmanager
        def cleanup_error(repository):
            with lease(repository):
                yield
            raise RepositoryError("state_unreadable")

        with mock.patch.object(service.ParentDispatchRepository, "serial", cleanup_error):
            self.notify(before)
        self.host.send_direct_probe.assert_called_once()
        self.host.observe_receipt.assert_not_called()
        self.assertEqual(self.journal.read().transport, "rejected")

    def test_transient_failure_in_either_parent_read_preserves_one_delivery(self):
        idle = self.host.read_parent.return_value
        transient = service.HostAdapterError("host_call_failed", boundary_reason="host_response_timeout",
                                            operation="read_thread", termination="confirmed")
        self.host.read_parent.side_effect = [transient, idle, transient, idle, idle]
        self.notify(self.failed())
        self.assertEqual(self.host.read_parent.call_count, 5)
        self.assertEqual(self.journal.read().phase, "received")
        self.host.send_direct_probe.assert_called_once_with(self.offer.notification_id)

    def test_unresolved_read_helper_preserves_the_unused_send_right(self):
        old = self.failed()
        self.host.read_parent.side_effect = service.HostAdapterError(
            "host_call_failed", boundary_reason="host_cleanup_unknown", operation="read_thread", termination="unresolved")
        with self.assertRaises(service.HostAdapterError):
            self.notify(old)
        self.assertEqual(self.journal.read(), old)
        self.host.send_direct_probe.assert_not_called()

    def test_public_failure_replies_preserve_transport_and_receipt_evidence(self):
        from task_governance_tool.review_wait_runtime.failure_diagnostics import CallDiagnostics
        from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        session = ProjectReviewWaitSession(ProjectConfig(self.repo, self.repo / "server.mjs", self.repo, "UTC"))
        self.addCleanup(session.close)
        session.verification_delegation = self.service
        args = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        original = self.failed()
        dispatching = self.journal.advance(original, "dispatch", self.turn)
        with mock.patch.object(session, "_location", return_value=self.paths), mock.patch.object(
                session, "_policy_enabled", return_value=True), mock.patch.object(service, "resolve", return_value=self.scope), \
                mock.patch.object(DelegatedVerificationHost, "from_environment", return_value=self.host):
            self.service._workers[self.journal.path] = mock.Mock()
            self.addCleanup(self.service._workers.clear)
            for state in (original, dispatching, *(replace(dispatching, phase="sent", transport=t)
                          for t in ("accepted", "rejected", "unknown")),
                          replace(dispatching, phase="received", transport="unknown", receipt=str(uuid4()))):
                with self.subTest(phase=state.phase, transport=state.transport), mock.patch.object(
                        DelegationRepository, "read", return_value=state):
                    diagnostic = CallDiagnostics()
                    reply = self.service.handle(session.config, args, {"threadId": self.parent, "turnId": self.turn},
                                                diagnostic=diagnostic)
                    self.assertEqual((reply["status"], reply["transport"], reply["acknowledged_turn"]),
                                     (state.phase, state.transport, state.receipt))
                    settled = state.phase == "received" or state.transport == "rejected"
                    self.assertEqual(diagnostic.retained_effects, "settled" if settled else "present_unresolved")
                    self.assertEqual(diagnostic.local_state, "not_attempted")
                    self.assertEqual(diagnostic.host_mutation, "not_dispatched")

    def test_public_failure_after_claim_reports_a_local_change(self):
        from task_governance_tool.review_wait_runtime.failure_diagnostics import CallDiagnostics
        from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        session = ProjectReviewWaitSession(ProjectConfig(self.repo, self.repo / "server.mjs", self.repo, "UTC"))
        self.addCleanup(session.close)
        session.verification_delegation = self.service
        args = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        with mock.patch.object(session, "_location", return_value=self.paths), mock.patch.object(
                session, "_policy_enabled", return_value=True), mock.patch.object(service, "resolve", return_value=self.scope), \
                mock.patch.object(DelegatedVerificationHost, "from_environment", return_value=self.host), \
                mock.patch.object(self.service, "_delivery_enabled", return_value=True), mock.patch.object(
                    service.runner, "run_delegated_verification",
                    side_effect=service.runner.VerificationRunnerServiceError("target_stale", "Staged target changed")), \
                mock.patch.object(service.runner, "inspect_delegated_verification",
                                  return_value=DelegatedRunnerObservation("not_admitted")) as inspect, \
                mock.patch.object(self.service, "_notify"):
            diagnostic = CallDiagnostics()
            reply = self.service.handle(session.config, args, {"threadId": self.parent, "turnId": self.turn},
                                        diagnostic=diagnostic)
        inspect.assert_called_once_with(self.target, self.basis, caller=self.caller, attempt_id=self.offer.attempt_id)
        self.assertEqual((self.journal.read().phase, self.journal.read().reason), ("failed", "target_changed"))
        self.assertEqual((reply["status"], reply["reason"], reply["parent_may_end"]), ("failed", "target_changed", False))
        self.assertEqual(diagnostic.local_state, "may_have_changed")
        self.assertEqual(diagnostic.retained_effects, "present_unresolved")

    def test_lost_publication_reply_rechecks_the_binding_before_returning_ready(self):
        accepted = self.accepted()
        changed = "sha256:" + "c" * 64
        observations = (DelegatedRunnerObservation("passed", preparation_binding=self.binding),
                        DelegatedRunnerObservation("passed", preparation_binding=changed))

        def interrupt(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            raise OSError("lost publication reply")

        with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(self.service, "_published_preparation", return_value="tg_review_preparation_" + "5" * 16),
              mock.patch.object(service, "_publication_branch_matches", return_value=True),
              mock.patch.object(service.runner, "inspect_delegated_verification", side_effect=observations),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=interrupt) as publish):
            self.service._settle(self.repo, self.target, self.journal, accepted, self.caller)
        settled = self.journal.read()
        self.assertEqual((settled.phase, settled.reason, settled.preparation_id), ("failed", "preparation_stale", None))
        publish.assert_called_once()

    def test_ready_replay_distinguishes_target_packet_and_missing_publication(self):
        publishing = self.journal.advance(self.accepted(), "publish", self.binding)
        prepared = "tg_review_preparation_" + "5" * 16
        ready = self.journal.advance(publishing, "ready", prepared)
        changed = DelegatedRunnerObservation("passed", preparation_binding="sha256:" + "c" * 64)
        for locator, branch_matches, reason in (
            (prepared, True, "preparation_stale"),
            (prepared, False, "target_changed"),
            (prepared, service.git.GitSnapshotUnavailable("invalid_review_evidence", "Git unavailable", "target"),
             "reconciliation_required"),
            (None, True, "handoff_unavailable"),
        ):
            with (self.subTest(locator=locator, branch_matches=branch_matches),
                  mock.patch.object(self.service, "_published_preparation", return_value=locator),
                  mock.patch.object(service, "_publication_branch_matches", return_value=branch_matches,
                                    side_effect=branch_matches if isinstance(branch_matches, Exception) else None),
                  mock.patch.object(service.runner, "inspect_delegated_verification", return_value=changed),
                  mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
                reply = self.service._ready_reply(self.repo, self.target, ready, self.caller)
                self.assertEqual((reply["parent_may_end"], reply["reason"], reply["preparation_id"]), (False, reason, None))
                self.assertEqual(self.journal.read(), ready)
                publish.assert_not_called()

    def test_ready_replay_after_transient_branch_or_merge_read_reuses_the_saved_preparation(self):
        git(self.repo, "init", "--quiet", "-b", "work")
        publishing = self.journal.advance(self.accepted(), "publish", self.binding)
        ready = self.journal.advance(publishing, "ready", "tg_review_preparation_" + "5" * 16)
        passed = DelegatedRunnerObservation("passed", preparation_binding=self.binding)
        marker = self.repo / ".git" / "MERGE_HEAD"
        lstat = Path.lstat
        def unreadable_marker(path):
            if path == marker:
                raise PermissionError()
            return lstat(path)

        read_head = service.git._symbolic_head
        with (mock.patch.object(self.service, "_published_preparation", return_value=ready.preparation_id),
              mock.patch.object(service.runner, "inspect_delegated_verification", return_value=passed),
              mock.patch.object(service.runner, "run_delegated_verification") as launch,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            for fault in (mock.patch.object(Path, "lstat", unreadable_marker),
                          mock.patch.object(service.git, "_symbolic_head", side_effect=lambda repo: read_head(repo / "absent"))):
                with fault:
                    reply = self.service._ready_reply(self.repo, self.target, ready, self.caller)
                    self.assertEqual((reply["reason"], reply["parent_may_end"]), ("reconciliation_required", False))
                reply = self.service._ready_reply(self.repo, self.target, ready, self.caller)
                self.assertEqual((reply["status"], reply["preparation_id"], reply["parent_may_end"]),
                                 ("ready", ready.preparation_id, True))
                self.assertEqual(self.journal.read(), ready)
            launch.assert_not_called()
            publish.assert_not_called()

    def test_changed_packet_binding_before_publication_preserves_the_pass_and_issues_nothing(self):
        accepted = self.accepted()
        changed = DelegatedRunnerObservation("passed", preparation_binding="sha256:" + "c" * 64)
        with (mock.patch.object(service.runner, "inspect_delegated_verification", return_value=changed),
              mock.patch.object(service, "_publication_branch_matches", return_value=True),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            self.service._settle(self.repo, self.target, self.journal, accepted, self.caller)
        result = self.journal.read()
        self.assertEqual((result.reason, result.binding, result.preparation_id), ("preparation_stale", self.binding, None))
        self.assertFalse(service._reply(result)["parent_may_end"])
        publish.assert_not_called()

    def test_claim_recovery_cannot_adopt_a_current_pass_as_its_original_packet_binding(self):
        claiming = self.journal.advance(self.journal.read(), "claim", self.turn)
        with (mock.patch.object(service.runner, "inspect_delegated_verification",
                                return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            self.service._settle(self.repo, self.target, self.journal, claiming, self.caller)
        result = self.journal.read()
        self.assertEqual((result.phase, result.reason, result.binding), ("failed", "handoff_unavailable", None))
        publish.assert_not_called()

    def test_ready_replay_rejects_an_owner_change_during_saved_file_inspection(self):
        publishing = self.journal.advance(self.accepted(), "publish", self.binding)
        ready = self.journal.advance(publishing, "ready", "tg_review_preparation_" + "5" * 16)
        observation = DelegatedRunnerObservation("passed", preparation_binding=self.binding)

        def inspect_files(*args):
            nonlocal observation
            observation = DelegatedRunnerObservation("stale")
            return ready.preparation_id

        with (mock.patch.object(self.service, "_published_preparation", side_effect=inspect_files),
              mock.patch.object(service.runner, "inspect_delegated_verification", side_effect=lambda *a, **kw: observation),
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            result = self.service._ready_reply(self.repo, self.target, ready, self.caller)
        self.assertEqual((result["ok"], result["parent_may_end"], result["preparation_id"]), (False, False, None))
        self.assertEqual(ready, self.journal.read())
        publish.assert_not_called()

    def test_ready_replay_after_opt_out_during_parent_read_preserves_preparation(self):
        from task_governance_tool.review_wait_runtime.failure_diagnostics import CallDiagnostics
        from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession

        git(self.repo, "init", "--quiet", "-b", "work")
        publishing = self.journal.advance(self.accepted(), "publish", self.binding)
        ready = self.journal.advance(publishing, "ready", "tg_review_preparation_" + "5" * 16)
        choices = {"review_wait": True}
        session = ProjectReviewWaitSession(ProjectConfig(self.repo, self.repo / "server.mjs", self.repo, "UTC"))
        self.addCleanup(session.close)
        session.verification_delegation = self.service
        args = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        metadata = {"threadId": self.parent, "turnId": self.turn}
        self.host.require_active_parent.side_effect = lambda: choices.update(review_wait=False)
        with (mock.patch.object(session, "_location", return_value=self.paths),
              mock.patch.object(session, "_policy_enabled", side_effect=lambda: choices["review_wait"]),
              mock.patch.object(service, "resolve", return_value=self.scope),
              mock.patch.object(service, "read_choices", return_value=(None, choices)),
              mock.patch.object(DelegatedVerificationHost, "from_environment", return_value=self.host),
              mock.patch.object(self.service, "_published_preparation", return_value=ready.preparation_id),
              mock.patch.object(service.runner, "inspect_delegated_verification",
                                return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)),
              mock.patch.object(service.runner, "run_delegated_verification") as launch,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish):
            diagnostic = CallDiagnostics()
            denied = self.service.handle(session.config, args, metadata, diagnostic=diagnostic)
            self.assertEqual((denied["status"], denied["parent_may_end"], denied["preparation_id"]),
                             ("unavailable", False, None))
            self.assertEqual(diagnostic.retained_effects, "settled")
            self.assertEqual(self.journal.read(), ready)
            self.host.require_active_parent.side_effect = None
            choices["review_wait"] = True
            restored = self.service.handle(session.config, args, metadata)
        self.assertEqual((restored["status"], restored["parent_may_end"], restored["preparation_id"]),
                         ("ready", True, ready.preparation_id))
        self.assertEqual(self.journal.read(), ready)
        launch.assert_not_called()
        publish.assert_not_called()
        self.host.send_direct_probe.assert_not_called()

    def test_joined_worker_rechecks_project_binding_after_receiving_its_ack(self):
        accepted = self.accepted()
        config = SimpleNamespace(repo=self.repo, server_path=self.repo / "server", codex_home=self.repo, timezone="UTC")
        args = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}
        metadata = {"threadId": self.parent, "turnId": self.turn}
        active = mock.Mock()
        active.thread.is_alive.return_value = True
        self.service._workers[self.journal.path] = active
        self.addCleanup(self.service._workers.clear)

        def acknowledge_after_rebind():
            self.target.binding_generation += 1
            return service._reply(accepted)

        active.admission.result.side_effect = acknowledge_after_rebind
        with (mock.patch.object(service, "resolve", return_value=self.scope),
              mock.patch.object(service, "read_choices", return_value=(None, {"review_wait": True}))):
            denied = self.service.handle(config, args, metadata, host_factory=lambda **_: self.host)
        self.assertEqual((denied["status"], denied["parent_may_end"], denied["attempt_id"]),
                         ("unavailable", False, self.offer.attempt_id))
        self.assertEqual(self.journal.read(), accepted)
        active.admission.result.assert_called_once()

    def test_replay_during_maintenance_waits_for_publication_decision(self):
        from concurrent.futures import Future
        from threading import Event

        maintenance_started, waiting_for_replay, replay_attached = Event(), Event(), Event()
        choices = {"review_wait": True}
        config = SimpleNamespace(repo=self.repo, server_path=self.repo / "server", codex_home=self.repo, timezone="UTC")
        metadata = {"threadId": self.parent, "turnId": self.turn}
        args = {"task_id": self.basis.task_id, "target_generation": 1, "attempt_id": self.offer.attempt_id}

        class ObservedAdmission(Future):
            def result(self):
                if waiting_for_replay.is_set():
                    replay_attached.set()
                return super().result(timeout=10)

        def execute(_target, _basis, *, attempt_id, on_admitted, **kwargs):
            on_admitted(attempt_id, self.binding)
            return SimpleNamespace(changed_fields=["review_target"])

        def maintain(*args):
            maintenance_started.set()
            replay_attached.wait()

        def refuse(*args, begin_publication, **kwargs):
            choices["review_wait"] = False
            self.assertFalse(begin_publication())
            return None

        with (mock.patch.object(service, "Future", ObservedAdmission),
              mock.patch.object(service, "read_choices", return_value=(None, choices)),
              mock.patch.object(service, "resolve", return_value=self.scope),
              mock.patch.object(service.runner, "run_delegated_verification", side_effect=execute) as run,
              mock.patch.object(service.runner, "inspect_delegated_verification",
                                return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)),
              mock.patch.object(service.maintenance, "run_post_commit_maintenance", side_effect=maintain) as upkeep,
              mock.patch("task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=refuse) as issue):
            try:
                initial = self.service.handle(config, args, metadata, host_factory=lambda **_: self.host)
                self.assertEqual((initial["status"], initial["parent_may_end"]), ("accepted", True))
                self.assertTrue(maintenance_started.wait(10))
                waiting_for_replay.set()
                replay = self.service.handle(config, args, metadata, host_factory=lambda **_: self.host)
                self.assertEqual((replay["status"], replay["parent_may_end"], replay["reason"]),
                                 ("unavailable", False, "reconciliation_required"))
                self.assertEqual(replay["attempt_id"], self.offer.attempt_id)
                self.assertEqual(self.journal.read().phase, "accepted")
            finally:
                replay_attached.set()
                self.service.close()
        run.assert_called_once()
        upkeep.assert_called_once()
        issue.assert_called_once()
        self.host.send_direct_probe.assert_not_called()

    def test_pass_publishes_one_set_and_reserves_same_physical_locations(self):
        git(self.repo, "init", "--quiet", "-b", "work")
        state = self.accepted()
        pid = "tg_review_preparation_" + "5" * 16

        def issue(*args, begin_publication, **kwargs):
            self.assertTrue(begin_publication())
            self.assertEqual(self.journal.read().phase, "publishing")
            return {"preparation_id": pid}

        with mock.patch.object(self.service, "_delivery_enabled", return_value=True), mock.patch.object(
                service.runner, "inspect_delegated_verification",
                return_value=DelegatedRunnerObservation("passed", preparation_binding=self.binding)), mock.patch(
                "task_governance_tool.review_handoff_preparation.publish_pass_handoff", side_effect=issue) as publish:
            self.service._settle(self.repo, self.target, self.journal, state, self.caller)
            self.assertEqual((self.journal.read().phase, self.journal.read().preparation_id), ("ready", pid))
            self.assertEqual(publish.call_args.args, (self.repo, self.offer))
            self.assertEqual(publish.call_args.kwargs["preparation_binding"], self.binding)

    def test_post_intent_error_and_recovery_skip_target_maintenance(self):
        from concurrent.futures import Future

        def fail_after_admission(_target, _basis, *, attempt_id, on_admitted, **_options):
            on_admitted(attempt_id, self.binding)
            raise service.runner.VerificationRunnerServiceError("runner_state_invalid", "Runner state unavailable")

        with (mock.patch.object(self.service, "_delivery_enabled", return_value=True),
              mock.patch.object(service.git, "matching_snapshot"),
              mock.patch.object(service.runner, "run_delegated_verification", side_effect=fail_after_admission) as execute,
              mock.patch.object(service.runner, "inspect_delegated_verification",
                                return_value=DelegatedRunnerObservation("pending")),
              mock.patch.object(self.service, "_notify"),
              mock.patch.object(service.maintenance, "run_post_commit_maintenance") as maintain):
            admission = Future()
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, admission)
            self.assertTrue(admission.result()["parent_may_end"])
            self.assertEqual(self.journal.read().reason, "verification_unknown")
            self.service._work_owned(self.repo, self.scope, self.journal, self.host, self.turn, Future())
            execute.assert_called_once()
            maintain.assert_not_called()

    def test_recovery_of_pending_attempt_reconciles_without_reexecution_or_publication(self):
        state = self.accepted()
        with mock.patch.object(service.runner, "run_delegated_verification") as execute, mock.patch.object(
                service.runner, "inspect_delegated_verification", return_value=DelegatedRunnerObservation("pending")), mock.patch(
                "task_governance_tool.review_handoff_preparation.publish_pass_handoff") as publish:
            self.service._settle(self.repo, self.target, self.journal, state, self.caller)
            self.assertEqual(self.journal.read().reason, "verification_unknown")
            execute.assert_not_called()
            publish.assert_not_called()

    def test_offer_initialization_failure_leaves_the_generation_available_for_retry(self):
        from multiprocessing import get_context

        candidate = DelegationRepository(self.journal.path.with_name("candidate.sqlite"))
        child = get_context("spawn").Process(target=_exit_during_offer_creation, args=(candidate.path, self.offer))
        child.start()
        try:
            child.join(15)
            self.assertEqual(child.exitcode, 23)
        finally:
            if child.is_alive():
                child.kill()
                child.join()
            child.close()
        self.assertFalse(candidate.path.exists())
        reopened = DelegationRepository(candidate.path)
        reopened.create_offer(self.offer)
        self.assertEqual(reopened.read().offer, self.offer)

    def test_competing_offer_cannot_read_partial_state_or_replace_the_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import contextmanager
        from threading import Event

        candidate = DelegationRepository(self.journal.path.with_name("candidate.sqlite"))
        other = replace(self.offer, notification_id=str(uuid4()))
        writing, resume = Event(), Event()
        connection = DelegationRepository._connection

        @contextmanager
        def delay_commit(repository, **options):
            with connection(repository, **options) as handle:
                yield handle
                if options.get("write"):
                    writing.set()
                    self.assertTrue(resume.wait(10))

        with mock.patch.object(DelegationRepository, "_connection", delay_commit), ThreadPoolExecutor(1) as executor:
            winner = executor.submit(candidate.create_offer, self.offer)
            try:
                self.assertTrue(writing.wait(10))
                self.assertFalse(candidate.path.exists())
                with self.assertRaisesRegex(RepositoryError, "writer_busy"):
                    DelegationRepository(candidate.path).create_offer(other)
            finally:
                resume.set()
            winner.result(timeout=10)
        self.assertEqual(candidate.read().offer, self.offer)
        claimed = candidate.advance(candidate.read(), "claim", self.turn)
        accepted = candidate.advance(claimed, "accepted", self.binding)
        with self.assertRaises(RepositoryError):
            DelegationRepository(candidate.path).create_offer(other)
        self.assertEqual(candidate.read(), accepted)

    def test_lost_publication_response_leaves_the_complete_original_offer(self):
        from task_governance_tool import delegated_verification_repository as repository

        candidate = DelegationRepository(self.journal.path.with_name("candidate.sqlite"))
        publish = repository.rename_no_replace

        def lose_acknowledgement(*args, **kwargs):
            publish(*args, **kwargs)
            raise repository.StatePathError()

        with mock.patch.object(repository, "rename_no_replace", lose_acknowledgement):
            with self.assertRaises(RepositoryError):
                candidate.create_offer(self.offer)
        reopened = DelegationRepository(candidate.path)
        self.assertEqual(reopened.read().offer, self.offer)
        with self.assertRaisesRegex(RepositoryError, "state_exists"):
            reopened.create_offer(replace(self.offer, notification_id=str(uuid4())))
        self.assertEqual(reopened.read().offer, self.offer)


def _exit_during_offer_creation(path, offer):
    import os
    from contextlib import contextmanager

    connection = DelegationRepository._connection

    @contextmanager
    def stop_before_commit(repository, **options):
        with connection(repository, **options) as handle:
            yield handle
            os._exit(23)

    with mock.patch.object(DelegationRepository, "_connection", stop_before_commit):
        DelegationRepository(path).create_offer(offer)
