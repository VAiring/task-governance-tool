"""Whole manual-review settlement from real initial and continuation writers."""
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import os
import subprocess
from subprocess import TimeoutExpired
import unittest
from unittest import mock

from tests import test_delegated_verification_integration as installed
from tests.test_m242_runner_service import git, row_counts
from tests.test_review_continuation import A, B
from tests.test_review_results import receipt
from tests.test_review_answer_tracking_installed import PUBLIC_COLLECTION, arrival, reviewer
from task_governance_tool import delegated_registration_history as history
from task_governance_tool import review_handoff_originals as originals_reader
from task_governance_tool.review_answer_collection_repository import CollectionRepository
from task_governance_tool.review_answer_repository import historical_registration_candidates
from task_governance_tool.review_handoff_originals import (
    observe_collected_initial_originals, observe_continued_originals, observe_legacy_initial_originals,
    observe_initial_result_presence,
)
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.review_wait_runtime.continuation_transition_repository import TransitionRepository
from task_governance_tool.state_resolver import resolve_project_state
from task_governance_tool.state_paths import path_lexically_exists
from task_governance_tool.storage import connect_initialized_readonly


class ManualReviewSettlementTests(unittest.TestCase):
    prepared_case = installed.InstalledDelegatedVerificationTests.prepared_case

    @contextmanager
    def manual_case(self, mode, *, collected=False, unignored_sidecar=False):
        with self.prepared_case(0, standard=True, prepare_offer=False) as (repo, scripts, cli, execute, task):
            helper = scripts / "review_handoff.py"
            if unignored_sidecar:
                self.assertTrue(collected)
                ignore = repo / ".gitignore"
                old = ignore.read_text(encoding="utf-8")
                self.assertEqual(old.count("/reviews/\n"), 1)
                ignore.write_text(old.replace("/reviews/\n", "/reviews/*\n!/reviews/manual/\n/reviews/manual/*\n"
                    "!/reviews/manual/review-1.json.session.json\n"), encoding="utf-8")
                git(repo, "add", "--", ".gitignore")
            if not collected:
                cli("setup", "--review-answer-collection", "off")
            cli("task", "edit", task, "--runner-plan-action", "detach")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            args = ("--records-only", "prepare", "--repo", str(repo), "--directory", "reviews/manual")
            target = execute(helper, *args, "target", task, "--kind", "git_commit", "--revision", revision)
            generation = target["source"]["review_target"]["generation"]
            initial = execute(helper, *args, "receipt", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(generation))["handoff"]
            initial_paths = tuple(row["result_path"] for row in initial["review_requests"])
            if unignored_sidecar:
                self.assertEqual(initial_paths[0], "reviews/manual/review-1.json")
                for path in (initial["packet_path"], *initial_paths):
                    checked = subprocess.run(["git", "check-ignore", "--quiet", "--", path], cwd=repo)
                    self.assertEqual(checked.returncode, 0, path)
                checked = subprocess.run(["git", "check-ignore", "--quiet", "--", initial_paths[0] + ".session.json"], cwd=repo)
                self.assertEqual(checked.returncode, 1)
                self.assertFalse((repo / (initial_paths[0] + ".session.json")).exists())

            def save(actor, name, handoff, output):
                document = json.loads((repo / handoff["packet_path"]).read_bytes())["result_template"]
                document["receipts"] = [receipt(name)]
                execute(helper, "--records-only", "save", "--repo", str(repo), "--packet", handoff["packet_path"],
                    "--output", output, data=document, env={**os.environ, "CODEX_THREAD_ID": actor})

            def collect(slots, *, arm=False):
                request = {"task_id": task, "arrivals": [arrival(slot, revision=2 if arm else 1) for slot in slots]}
                if arm:
                    prepared = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo), data={
                        **request, "arrivals": [arrival(slot) for slot in slots], "action":"arm"})
                    self.assertTrue(prepared["response"]["ok"], prepared)
                result = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo), data=request)
                self.assertTrue(result["response"]["ok"], result)
                self.assertEqual(result["response"]["collected"], list(range(1, len(slots) + 1)), result)

            def submit(handoff):
                outputs = [row["result_path"] for row in handoff["review_requests"]]
                result = execute(helper, "--records-only", "submit", "--repo", str(repo),
                    "--packet", handoff["packet_path"], "--", *outputs)["data"]
                self.assertTrue(result["review_gate"]["satisfied"])
                return result

            dormant = []
            if mode in {"supplement", "late_supplement"} and collected:
                # Establish the actual independent initial assignments without
                # saving an answer. Continuation dedication comes from these
                # assignments, not from the later selection's UUIDs alone.
                pending = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo), data={"task_id": task,
                    "arrivals": [arrival(slot, status="inProgress") for slot in (1, 2)]})
                self.assertTrue(pending["response"].get("bound"), pending)
                self.assertEqual(pending["response"]["collected"], [])
                self.assertTrue(all(not (repo / name).exists() for name in initial_paths))
            if mode == "supplement" and not collected:
                # Save this genuine unregistered pair while its initial Packet
                # is current, then preserve it outside the issued locations.
                save(A, "manual-a", initial, initial_paths[0])
                for name in (initial_paths[0], initial_paths[0] + ".session.json"):
                    original = repo / name
                    retained = original.with_name(original.name + ".fixture-retained")
                    original.rename(retained)
                    dormant.append((original, retained))
            if mode == "late_supplement":
                self.assertTrue(collected)
                collect((2,))
            elif mode != "supplement":
                if collected:
                    collect((1, 2))
                else:
                    for actor, name, output in zip((A, B), ("manual-a", "manual-b"), initial_paths, strict=True):
                        save(actor, name, initial, output)
                registered = submit(initial)
            if mode in {"reassess", "ambiguous", "supplement", "late_supplement"}:
                slots = (1, 2) if mode == "supplement" else (1,) if mode in {"ambiguous", "late_supplement"} else (2,)
                actors = (reviewer(1), reviewer(2)) if collected else (A, B)
                unsubmitted = mode in {"supplement", "late_supplement"}
                selected = [{"session_id": actors[slot - 1], "action": "supplement" if unsubmitted else "reassess",
                    "prior_receipt_id": None if unsubmitted else registered["receipts"][slot - 1]["receipt"]["review_receipt_id"],
                    "reason": "Complete the exact issued review"} for slot in slots]
                continued = execute(helper, "--records-only", "continue", "--repo", str(repo), "--task-id", task,
                    "--target-generation", str(generation), "--directory", "reviews/continued",
                    data={"version": 1,"reviewers": selected})["handoff"]
                if collected:
                    collect(slots, arm=True)
                else:
                    for slot, row in zip(slots, continued["review_requests"], strict=True):
                        save(actors[slot - 1], ("manual-a", "manual-b")[slot - 1], continued, row["result_path"])
                submit(continued)
            cli("task", "complete", task, "--verification-complete", "--review-complete",
                "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
            cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Observe the completed old review")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            key = scope.target.project.project_id, task, generation
            preparation = PreparationRepository(scope.paths.review_preparation_store(installed.PARENT, task, generation)).read_current(observation=True)
            self.assertEqual(preparation.route, "manual")
            self.assertFalse(scope.paths.review_finalization_store(installed.PARENT, task, generation).exists())
            self.assertEqual(row_counts(scope.paths.database)["verification_runner_attempts"], 0)
            yield repo, scope, key, preparation, dormant

    def observe(self, repo, scope, key, preparation, *, change=None):
        before = row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout
        originals = {path: path.read_bytes() for path in (repo / "reviews").rglob("*") if path.is_file()}
        requests_path = scope.paths.review_continuation_store(installed.PARENT, key[1], key[2])
        requests = TransitionRepository(requests_path).read() if path_lexically_exists(requests_path) else ()
        legacy = observe_legacy_initial_originals(repo, preparation)
        presence = observe_initial_result_presence(repo, preparation)
        continued = {row.continuation_id: observe_continued_originals(repo, row, preparation=(scope, preparation)) for row in requests}
        collected = observe_collected_initial_originals(repo, scope, preparation) if preparation.version == 2 else None
        collections = {}
        if preparation.version == 2:
            collections[None] = CollectionRepository(scope.paths.review_answer_collection_store(
                installed.PARENT, key[1], key[2], preparation.preparation_id)).read_observation()
        inputs = dict(preparation=preparation, request_rounds=requests, legacy_initial=legacy if preparation.version == 1 else None,
            initial_presence=presence, continued_originals=continued, collected_initial=collected, collections=collections)
        if change is not None:
            change(inputs)
        with closing(connect_initialized_readonly(scope.target, operation_local=True, review_task_id=key[1])) as connection:
            inventory = historical_registration_candidates(connection, key[1], key[2], key[2])
            changes = connection.total_changes
            raw_inputs = {name: value for name,value in inputs.items() if name != "initial_presence"}
            original = history.observe_original_registrations(connection, *key, inventory=inventory, **raw_inputs)
            # The adapter consumes only the retained physical observations and
            # native snapshot; a short core recheck must not touch the files.
            with mock.patch("task_governance_tool.review_handoff_originals.read_original", side_effect=AssertionError("native recheck read physical originals")):
                observed = history.observe_manual_registrations(connection, *key, inventory=inventory, **inputs)
            self.assertEqual(connection.total_changes, changes)
            self.assertEqual(observed.native_receipt_ids, original.native_receipt_ids)
            self.assertEqual(observed.rounds, original.rounds)
        self.assertEqual((row_counts(scope.paths.database), git(repo, "show-ref", "--head").stdout), before)
        self.assertEqual({path:path.read_bytes() for path in originals}, originals)
        return original, observed

    def test_unsubmitted_initial_settles_through_complete_registered_supplement(self):
        with self.manual_case("supplement") as (repo, scope, key, prep, dormant):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([(row.state, len(row.receipt_ids)) for row in observed.rounds], [("not_started", 0), ("recorded", 2)])
            # Presence is checked separately even if the aggregate native
            # registration is healthy. Missing observation is not absence.
            for presence in (None, replace(observe_initial_result_presence(repo, prep), state="unavailable")):
                _, missing = self.observe(repo, scope, key, prep, change=lambda values: values.update(initial_presence=presence, legacy_initial=None))
                self.assertNotEqual(missing.state, "recorded", missing)
            for indices in ((0,), (1,), (0, 1)):
                with self.subTest(saved_initial_parts=indices):
                    for index in indices:
                        original_file, retained = dormant[index]
                        retained.rename(original_file)
                    try:
                        _, blocked = self.observe(repo, scope, key, prep)
                        self.assertNotEqual(blocked.state, "recorded", blocked)
                        self.assertEqual(len(blocked.native_receipt_ids), 2)
                    finally:
                        for index in indices:
                            original_file, retained = dormant[index]
                            original_file.rename(retained)
            _, wrong = self.observe(repo, scope, key, prep, change=lambda values: values.update(
                initial_presence=replace(values["initial_presence"], packet_digest="0" * 64)))
            self.assertNotEqual(wrong.state, "recorded")
            for error, expected in ((TimeoutExpired("git", 1), "unavailable"),
                                    (originals_reader.files.HandoffError("handoff_ignore_required"), "conflict")):
                with self.subTest(physical_observation=expected):
                    with mock.patch.object(originals_reader.files, "require_ignored_material", side_effect=error):
                        presence = observe_initial_result_presence(repo, prep)
                    self.assertEqual(presence.state, expected)
                    _, blocked = self.observe(repo, scope, key, prep,
                        change=lambda values: values.update(initial_presence=presence))
                    self.assertNotEqual(blocked.state, "recorded")
                    self.assertEqual(len(blocked.native_receipt_ids), 2)

    def test_normal_manual_initial_registration_stays_recorded(self):
        with self.manual_case("initial") as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual(len(observed.rounds[0].receipt_ids), 2)

    def test_normal_manual_reassessment_preserves_initial_and_continued_results(self):
        with self.manual_case("reassess") as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([len(row.receipt_ids) for row in observed.rounds], [2, 1])

    def test_ambiguous_legacy_batch_preserves_individual_receipts_without_settlement(self):
        with self.manual_case("ambiguous") as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual((observed.state, observed.reason), ("unresolved", "legacy_batch_attribution_unproven"))
            self.assertEqual(len(observed.native_receipt_ids), 3)

    def test_collected_manual_initial_registration_stays_recorded(self):
        with self.manual_case("initial", collected=True) as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)

    def test_collected_manual_supplement_settles_unsubmitted_initial(self):
        with self.manual_case("supplement", collected=True) as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([(row.state, len(row.receipt_ids)) for row in observed.rounds], [("not_started", 0), ("recorded", 2)])

    def test_collected_manual_reassessment_preserves_the_complete_registration(self):
        with self.manual_case("reassess", collected=True) as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([len(row.receipt_ids) for row in observed.rounds], [2, 1])

    def test_collected_supplement_adopts_the_registered_late_initial_original(self):
        with self.manual_case("late_supplement", collected=True) as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([(row.state, len(row.receipt_ids)) for row in observed.rounds], [("not_started", 0), ("recorded", 2)])
            self.assertEqual(observed.registered_initial_paths, (prep.result_paths[1],))
            self.assertTrue((repo / prep.result_paths[1]).is_file())
            self.assertFalse((repo / (prep.result_paths[1] + ".session.json")).exists())

    def test_unsubmitted_collected_sidecar_name_needs_no_new_git_exclusion(self):
        with self.manual_case("supplement", collected=True, unignored_sidecar=True) as (repo, scope, key, prep, _):
            original, observed = self.observe(repo, scope, key, prep)
            self.assertEqual(observed, original)
            self.assertEqual(observed.state, "recorded", observed)
            self.assertEqual([(row.state, len(row.receipt_ids)) for row in observed.rounds], [("not_started", 0), ("recorded", 2)])
            self.assertFalse((repo / (prep.result_paths[0] + ".session.json")).exists())

    def test_registered_manual_replacement_preserves_retirement_and_healthy_original(self):
        from tests.test_review_answer_rejection import RejectedAnswerInstalledTests
        from tests.test_review_answer_late_arrival import ManualLateAnswerTests
        from tests import test_delegated_registration_history as installed_history
        from task_governance_tool.session_identity import capture_caller_identity

        class ReplacementCase(RejectedAnswerInstalledTests):
            prepared = ManualLateAnswerTests.prepared

            def run_replacement(self):
                _, arrivals = self.old_batch(dispatched=False)
                command, response = self.replace_rejected()
                self.assertEqual(command.returncode, 0, response)
                self.handoff = response["handoff"]
                armed = self.collect_public([arrivals[0]], action="arm")
                self.assertTrue(armed["response"]["ok"], armed)
                self.assert_collected(self.collect_public([arrival(1, revision=2)]), [1])
                submitted = self.invoke("submit", "--repo", str(self.root), "--packet", self.handoff["packet_path"],
                    "--", *(row["result_path"] for row in self.handoff["review_requests"]))
                self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
                self.assertEqual(len(self.current_receipts()), 2)
                parent = capture_caller_identity().require()
                original = installed_history.observe_installed_registration(self, parent, observe_initial_sources=True)

                def adapter(*args, **kwargs):
                    kwargs.pop("preparation_id")
                    kwargs.pop("finalization_rounds")
                    return history.observe_manual_registrations(*args, **kwargs)

                with mock.patch.object(installed_history, "observe_original_registrations", adapter):
                    observed = installed_history.observe_installed_registration(self, parent, observe_initial_sources=True)
                self.assertEqual(observed, original)
                self.assertEqual(observed.state, "recorded", observed)
                self.assertEqual([(row.state, len(row.receipt_ids)) for row in observed.rounds], [("replaced", 0), ("recorded", 2)])

        # Run exactly this installed scenario, without discovering inherited
        # fixture tests as additional cases in this module's CI lane.
        ReplacementCase("run_replacement").debug()


if __name__ == "__main__":
    unittest.main()
