"""Installed offer, MCP intake, actual Runner, initial review publication and parent delivery."""

from hashlib import sha256
from contextlib import ExitStack, closing, contextmanager, nullcontext, redirect_stdout
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4


PARENT = "3cfecf52-17a4-46ad-99b2-1846ac59d051"
DISPATCH = "f06da143-84c1-4adc-b80f-9d6efd8fd640"
RECEIPT = "97565f83-06d9-4629-a3c0-dc13333efc6a"
RECOVERY_RECEIPT = "daab82c3-55bc-465e-831d-8b47eb87f20a"
SUCCESSOR_TURN = "9659fbec-f137-43ed-954e-0a05d78b04fb"
DIRECTORY = "reviews/initial"
COMMIT_SUBJECT = "Update the delegated verification fixture"
ENTRY_CALL = "call_standard_desktop_fixture"
SUCCESSOR_CALL = "call_successor_desktop_fixture"


def entry_hook(session, repo, turn, call, *, paginated=False, reads=1, peer_stack=None):
    from task_governance_tool import verification_entry
    from task_governance_tool.review_wait_runtime.review_wait_server import _call

    reader = verification_entry._EntryReader(metadata={"threadId": PARENT}, codex_home=repo,
        command=["fixture-host"], cwd=repo, confirmed_timezone="UTC", timezone_source="host_os",
        timeout_seconds=10, timezone_reader=None)
    command = dict(type="commandExecution", id=call, cwd=str(repo), status="completed", exitCode=0)
    other = dict(type="agentMessage", id="unrelated", text="Fixture")
    base_turn = dict(id=turn, status="inProgress", error=None, startedAt=1, completedAt=None, durationMs=None)

    def history(items, **cursor):
        return dict(schemaVersion=1, thread=dict(id=PARENT, kind="codex", hostId="local",
                        status=dict(type="active")), page=dict(order="newest_first", limit=1,
                        nextCursor="older-turn", hasMore=True), turns=[dict(base_turn, items=items, **cursor)])

    if paginated:
        responses = [history([other], nextItemCursor="older-items"),
            dict(threadId=PARENT, turnId=turn, items=[command], nextItemCursor=None), history([other])]
    else:
        responses = [history([command])] * (reads or 1)
    with (patch.object(verification_entry._EntryReader, "from_environment", return_value=reader),
          ExitStack() as stack):
        page_reads = (peer_stack or stack).enter_context(patch.object(reader, "_json_call",
            side_effect=responses if reads is not None else None, return_value=history([command])))
        result = _call({"name": verification_entry.TOOL, "arguments": dict(event="PostToolUse", session_id=PARENT,
            turn_id=turn, tool_use_id=call), "_meta": {"threadId": PARENT}}, session)
    if reads is not None:
        assert page_reads.call_count == len(responses), page_reads.call_args_list
    hook = result["structuredContent"]
    assert result["isError"] is False, result
    report = json.loads(hook["systemMessage"].removeprefix("Taskgov verification entry "))
    assert (hook.get("continue") is False) == report["parent_may_end"], hook
    return report


@contextmanager
def change_review_wait_after_final_material(skill, enabled):
    from task_governance_tool import delegated_verification, setup_features
    from task_governance_tool.review_effect_scope import task_effect_is_held

    observe = delegated_verification._observe_prior_admission
    changes = []

    def observe_and_change(*args, **kwargs):
        result, confirm = observe(*args, **kwargs)

        def confirm_and_change():
            confirm()
            if enabled is not None and not changes:
                assert task_effect_is_held()
                _, current, changed = setup_features._wait_policy(skill, enabled, read_only=False)
                assert current is enabled and changed
                changes.append(current)

        return result, confirm_and_change

    with patch.object(delegated_verification, "_observe_prior_admission", side_effect=observe_and_change):
        yield changes


@contextmanager
def replace_index_during_native_admission(repo):
    from task_governance_tool import prior_notice_repository
    from task_governance_tool.review_effect_scope import task_effect_is_held

    index = repo / ".git/index"
    alternate = index.with_name("fixture-index")
    alternate.write_bytes(index.read_bytes())
    witness = repo / "changed-during-admission.txt"
    witness.write_text(str(uuid4()), encoding="utf-8")
    subprocess.run(["git", "add", "--", witness.name], cwd=repo,
                   env={**os.environ, "GIT_INDEX_FILE": str(alternate)}, check=True, timeout=35)
    replacement = sha256(alternate.read_bytes()).hexdigest()
    discover = prior_notice_repository.effect_generations
    replacements = []

    def discover_and_replace(connection, *args, **kwargs):
        found = discover(connection, *args, **kwargs)
        if connection.in_transaction and task_effect_is_held() and not replacements:
            os.replace(alternate, index)
            replacements.append(replacement)
        return found

    with patch.object(prior_notice_repository, "effect_generations", side_effect=discover_and_replace):
        yield replacements


@contextmanager
def change_git_permission_during_native_admission(repo, kind, *, check_number=1, plan=None):
    from task_governance_tool import delegated_verification, prior_notice_repository
    from task_governance_tool.review_effect_scope import task_effect_is_held

    discover = prior_notice_repository.effect_generations
    matching = delegated_verification.git.matching_snapshot
    lstat = Path.lstat
    events = {"changes": [], "reobservations": []}
    checks = 0
    if plan is not None:
        events["plan_entries"] = []

    def discover_and_change(connection, *args, **kwargs):
        nonlocal checks
        result = discover(connection, *args, **kwargs)
        if connection.in_transaction and task_effect_is_held():
            checks += 1
            if plan is not None:
                events["plan_entries"].append(len(json.loads(plan.read_bytes())["entries"]))
        if checks == check_number and connection.in_transaction and task_effect_is_held() and not events["changes"]:
            if kind == "occupied":
                destination = repo / DIRECTORY
                destination.mkdir(parents=True)
                (destination / "other-owner.txt").write_bytes(b"Preserve the existing owner's material")
            else:
                ignore = repo / ".gitignore"
                before = ignore.read_bytes()
                assert b"/reviews/" in before
                replacement = b"/reviews/initial/*.json" if kind == "directory" else b"#reviews/"
                ignore.write_bytes(before.replace(b"/reviews/", replacement))
            events["changes"].append(kind)
        return result

    def observe_after_release(*args, **kwargs):
        if events["changes"]:
            assert not task_effect_is_held(), "Git classification retained the Task fence"
            events["reobservations"].append("released")
            if kind == "unavailable":
                raise delegated_verification.git.GitSnapshotUnavailable(
                    "invalid_review_evidence", "Git read unavailable", "review_target_value")
        return matching(*args, **kwargs)

    def read_merge_marker(path, *args, **kwargs):
        if kind == "merge_unavailable" and events["changes"] and path == repo / ".git/MERGE_HEAD":
            raise PermissionError("Merge status is unavailable")
        return lstat(path, *args, **kwargs)

    with (patch.object(prior_notice_repository, "effect_generations", side_effect=discover_and_change),
          patch.object(delegated_verification.git, "matching_snapshot", side_effect=observe_after_release),
          patch.object(Path, "lstat", read_merge_marker)):
        yield events


@contextmanager
def change_runner_plan_during_native_admission(plan, check_number):
    from task_governance_tool import prior_notice_repository
    from task_governance_tool.review_effect_scope import task_effect_is_held

    discover = prior_notice_repository.effect_generations
    checks = []

    def discover_and_change(connection, *args, **kwargs):
        found = discover(connection, *args, **kwargs)
        if connection.in_transaction and task_effect_is_held():
            before = json.loads(plan.read_bytes())
            checks.append({"entries": len(before["entries"]), "changed": len(checks) + 1 == check_number})
            if checks[-1]["changed"]:
                assert before["trusted_local"] is True
                before["trusted_local"] = False
                plan.write_bytes(json.dumps(before, sort_keys=True).encode("utf-8"))
        return found

    with patch.object(prior_notice_repository, "effect_generations", side_effect=discover_and_change):
        yield checks


def installed_initial_ignore_probe(scripts, repo, task, *, location, outcome):
    sys.path.insert(0, str(scripts))
    from task_governance_tool import review_handoff

    execute = subprocess.run
    checked = []
    watched = DIRECTORY + ("/" if location == "directory" else "/packet.json")

    def observe(command, *args, **kwargs):
        if "check-ignore" in command and "--quiet" in command and command[-1] == watched:
            checked.append(location)
            if outcome == "timeout":
                raise subprocess.TimeoutExpired(command, 2)
            if outcome != 0:
                return subprocess.CompletedProcess(command, outcome)
        return execute(command, *args, **kwargs)

    output = StringIO()
    with patch.object(subprocess, "run", side_effect=observe), redirect_stdout(output):
        code = review_handoff.main(["prepare-finalization", "--repo", str(repo), "--directory", DIRECTORY,
            "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture", "--reviewer-effort", "high",
            "target", task, "--kind", "git_snapshot"])
    return {"exit_code": code, "reply": json.loads(output.getvalue()), "checked": checked}


def installed_reservation_policy_probe(scripts, repo, task, *, revoke, replace_index=False,
                                       contend_runner_trust=False, git_input_change=None):
    from argparse import ArgumentParser

    sys.path.insert(0, str(scripts))
    from task_governance_tool import delegated_verification, review_handoff_preparation, verification_entry
    from task_governance_tool.review_handoff_transport import HandoffError
    from task_governance_tool.session_identity import CallerIdentity
    from task_governance_tool.verification_runner_service import VerificationRunnerServiceError

    parser = ArgumentParser()
    review_handoff_preparation.add_parser(parser.add_subparsers(dest="operation"), "prepare-finalization")
    arguments = ["prepare-finalization", "--repo", str(repo), "--directory", DIRECTORY,
        "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture", "--reviewer-effort", "high",
        "target", task, "--kind", "git_snapshot"]
    args = parser.parse_args(arguments)
    args.records_only = False
    trust_contenders = []
    observe = delegated_verification._observe_prior_admission

    def with_trust_contender(*positional, **keywords):
        (rereview, recheck), confirm = observe(*positional, **keywords)

        def checked(connection):
            recheck(connection)
            setup = subprocess.run([sys.executable, "-I", "-S", "-B", str(Path(__file__).resolve()),
                "--runner-trust-writer", str(scripts), str(repo)], cwd=repo, capture_output=True, check=True, timeout=45)
            plan = scripts.parent / "config" / "verification-runner.json"
            trust_contenders.append({
                "result": json.loads(setup.stdout), "trusted": json.loads(plan.read_bytes())["trusted_local"]})

        return (rereview, checked), confirm

    with (change_review_wait_after_final_material(scripts.parent, False if revoke else None) as changes,
          replace_index_during_native_admission(repo) if replace_index else nullcontext() as index_changes,
          change_git_permission_during_native_admission(repo, git_input_change)
          if git_input_change is not None else nullcontext() as git_changes,
          patch.object(delegated_verification, "_observe_prior_admission", side_effect=with_trust_contender)
          if contend_runner_trust else nullcontext()):
        if git_input_change is not None:
            from task_governance_tool import review_handoff

            output = StringIO()
            with redirect_stdout(output):
                exit_code = review_handoff.main(arguments)
            assert exit_code == 1
            reply = json.loads(output.getvalue())
        else:
            try:
                reply = verification_entry.reserve(repo, args, CallerIdentity(PARENT))
            except (HandoffError, VerificationRunnerServiceError) as error:
                reply = {"error": error.code}
    return {"reply": reply, "changes": changes, **({"index_changes": index_changes} if replace_index else {}),
            **({"trust_contenders": trust_contenders} if contend_runner_trust else {}),
            **({"git_input_change": git_changes} if git_input_change is not None else {})}


@contextmanager
def observe_task_writer_during_t1(scripts, repo, task_id):
    from task_governance_tool import verification_runner_service as service
    from task_governance_tool.review_effect_scope import task_effect_is_held

    revalidate = service._revalidate_prepared_runner
    run = subprocess.run
    events = []

    def observe_git(command, *args, **kwargs):
        result = run(command, *args, **kwargs)
        if not events and "rev-parse" in command and result.returncode == 0:
            held = task_effect_is_held()
            writer = run([sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"), "task", "edit", task_id,
                          "--title", "Changed during T1 Git observation", "--json"], cwd=repo,
                         env={**os.environ, "CODEX_THREAD_ID": PARENT}, capture_output=True, timeout=35)
            reply = json.loads(writer.stdout)
            events.append(dict(held=held, git_exit=result.returncode, writer_exit=writer.returncode,
                               changed=reply["data"].get("changed_fields", [])))
        return result

    def with_writer(*args, **kwargs):
        with patch.object(subprocess, "run", side_effect=observe_git):
            return revalidate(*args, **kwargs)

    with patch.object(service, "_revalidate_prepared_runner", side_effect=with_writer):
        yield events


def ordinary_t1_probe(scripts, repo, task_id, *, change_index):
    sys.path.insert(0, str(scripts))
    from task_governance_tool import cli, verification_runner_service as service
    from task_governance_tool.review_effect_scope import task_effect_is_held

    @contextmanager
    def replace_observed_index():
        observe = service._observe_runner_launch_inputs
        events = []

        def observe_inputs(*args, **kwargs):
            finish, package = observe(*args, **kwargs)

            def after_observation():
                confirmed = finish()
                (repo / "check.py").write_bytes(b"raise SystemExit(17)\n")
                child = subprocess.run(["git", "add", "--", "check.py"], cwd=repo, check=True)
                events.append(dict(held=task_effect_is_held(), git_exit=child.returncode))
                return confirmed

            return after_observation, package

        with patch.object(service, "_observe_runner_launch_inputs", side_effect=observe_inputs):
            yield events

    output = StringIO()
    observation = replace_observed_index() if change_index else observe_task_writer_during_t1(scripts, repo, task_id)
    with redirect_stdout(output), observation as events:
        code = cli.main(["--repo", str(repo), "review", "target", "set", task_id, "--kind", "git_snapshot", "--json"])
    return {"code": code, "report": json.loads(output.getvalue()), "observed": events}


def installed_session(scripts, repo, offer, *, review=False, reviewer_host=None, verdicts=None,
                      delivery_unknown=False, replay_answers=False, interrupt_finalization_reads=False,
                      probe_intake=False, entry_call=ENTRY_CALL, deployment_change=None, paginated_entry=False,
                      recover_preparation=False, receipt_pending=False, intake_turn=DISPATCH,
                      original_failure_pending=False, race_selection=None, late_attention=False,
                      manual_publication=None, packet_writer_probe=False, runner_writer_probe=False,
                      t1_writer_probe=False, historical_review_assignments=None, recovered_delivery_unknown=False,
                      recovered_receipt_pending=False, review_wait_revoked_before_t1=False,
                      index_replaced_during_t1=False, change_plan_at_native_check=None, git_input_change=None,
                      git_change_at_native_check=1, observe_effects=False, incomplete_readback=False,
                      consumed_entry_replay=False, expected_review_objects=None):
    """Exercise the installed server. Only its bounded Desktop peer is replaced."""
    bootstrap = runpy.run_path(str(scripts / "review_wait_server.py"), run_name="installed_review_wait_server")
    runtime_identity = bootstrap["runtime_identity"]
    from contextlib import closing
    from task_governance_tool import delegated_verification, maintenance, review_handoff_transport as files, verification_runner_selection
    from task_governance_tool.review_answer_preparation import locate
    from task_governance_tool.review_effect_scope import task_effect_is_held
    from task_governance_tool import review_finalization_git
    from task_governance_tool.review_finalization import Finalizer
    from task_governance_tool.review_handoff_preparation import _requests
    from task_governance_tool.review_handoff_scope import resolve
    from task_governance_tool.review_wait_runtime.delegated_verification_host import DelegatedVerificationHost
    from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
    from task_governance_tool.storage import SCHEMA_VERSION, connect_initialized_readonly
    from task_governance_tool.verification_runner_repository import read_current_verification_runner_gate_snapshot

    assert Path(delegated_verification.__file__).resolve().is_relative_to(scripts)
    assert runtime_identity.inspect(loaded_schema=SCHEMA_VERSION)["comparison"] == "matching"
    assert "CODEX_THREAD_ID" not in os.environ  # A service process must use the incoming MCP request identity.
    host_events = []
    sent_reports = []
    packet_writes = []
    runner_writes = []
    assignments = {}
    late_available = False

    def outside_task_effect(operation):
        def run(*args, **kwargs):
            assert not task_effect_is_held(), operation.__name__
            return operation(*args, **kwargs)
        return run

    checked_path = files.checked_path

    def check_publication_path(root, name, **kwargs):
        held_at_git = task_effect_is_held()
        path = checked_path(root, name, **kwargs)
        if (packet_writer_probe and not packet_writes and path.name == "packet.json"
                and path.parent.is_dir() and not path.exists()):
            observed = {"path": name, "held_at_git": held_at_git}
            packet_writes.append(observed)
            try:
                process = subprocess.run([sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"),
                    "task", "edit", offer["task_id"], "--priority", "high", "--json"], cwd=repo,
                    env={**os.environ, "CODEX_THREAD_ID": PARENT}, capture_output=True, timeout=35)
            except subprocess.TimeoutExpired:
                observed["writer_timeout"] = True
                raise
            observed["writer_exit"] = process.returncode
            response = json.loads(process.stdout)
            if process.returncode != 0:
                observed["writer_error"] = response.get("error")
                raise AssertionError(observed)
            edit = response["data"]
            observed.update(priority=edit["task"]["priority"], changed_fields=edit["changed_fields"])
        return path

    observe_dispatch = Finalizer._observe_dispatch_inputs
    match_runner = verification_runner_selection._stored_runner_physical_basis_matches

    def observe_dispatch_with_runner_writer(finalizer, record, **options):
        if not runner_writer_probe or not options.get("require_originals") or record.commit != "not_started":
            return observe_dispatch(finalizer, record, **options)

        def update_after_runner_observation(*args, **kwargs):
            assert not task_effect_is_held()
            matched = match_runner(*args, **kwargs)
            if not runner_writes:
                command = [sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"), "task", "edit", offer["task_id"],
                           "--title", "Changed after the Runner observation", "--json"]
                process = subprocess.run(command, cwd=repo, env={**os.environ, "CODEX_THREAD_ID": PARENT},
                                         capture_output=True, timeout=35)
                response = json.loads(process.stdout)
                runner_writes.append({"matched": matched, "exit_code": process.returncode,
                    "changed_fields": response["data"]["changed_fields"]})
            return matched

        with patch.object(verification_runner_selection, "_stored_runner_physical_basis_matches", update_after_runner_observation):
            return observe_dispatch(finalizer, record, **options)

    class Peer(DelegatedVerificationHost):
        def __init__(self, *, metadata, observed_caller=None, **_):
            super().__init__(metadata=metadata, codex_home=repo, confirmed_timezone="UTC",
                             timezone_source="host_os", command=["fixture-host"], observed_caller=observed_caller)
            self.turn_id = self._caller_turn

        def require_active_parent(self):
            assert not task_effect_is_held()
            allowed = (intake_turn, RECEIPT, RECOVERY_RECEIPT) if recover_preparation else (intake_turn, RECEIPT)
            assert self.parent_thread_id == PARENT and self.turn_id in allowed
            active = SimpleNamespace(child_id=PARENT, turn_id=self.turn_id, status="inProgress", thread_status="active")
            with patch.object(self, "read_parent", return_value=active):
                super().require_active_parent()

        def prepare_failure(self, notification_id, **facts):
            assert facts["parent_thread_id"] == PARENT and facts["task_id"] == offer["task_id"]
            assert facts["target_generation"] == offer["target_generation"]
            self.notification_id = notification_id
            host_events.append(["prepare", facts["reason"]])
            if facts["reason"] == "review_answer_attention":
                reason = "format_invalid"
                if late_attention:
                    reason = "collection_pending"
                elif incomplete_readback or verdicts and verdicts[0] == "interrupted":
                    reason = "collection_unavailable"
                elif verdicts and verdicts[0] == "oversized_finding":
                    reason = "capacity_exceeded"
                expected_issues = [{"slot": 1, "reason": reason}]
                if verdicts and verdicts[1] == "unrecognized":
                    expected_issues.append({"slot": 2, "reason": "format_invalid"})
                assert facts["review_issues"] == expected_issues, facts
                super().prepare_failure(notification_id, **facts)
                assert ("修正結果を確かめてから再レビュー" in self._direct_prompt(notification_id)) == (
                    verdicts is not None and verdicts[1] == "changes_requested"), facts

        @contextmanager
        def open_reviewers(self, project, *, stopped, authorize_read, authorize_effect):
            assert not task_effect_is_held()
            if reviewer_host is not None:
                with reviewer_host(project, stopped=stopped, authorize_read=authorize_read,
                                   authorize_effect=authorize_effect) as host:
                    yield host
                return
            if historical_review_assignments is not None:
                assert project == repo and not stopped()

                class HistoricalReviewerReads:
                    def read_issued_first_turn(self, reviewer, turn, *, project_path_hash):
                        assert not task_effect_is_held()
                        authorize_read()
                        assert project_path_hash == historical_review_assignments["project_path_hash"]
                        assert historical_review_assignments["turns"][reviewer] == turn
                        host_events.append(["observe_initial_turn", reviewer])
                        return "completed"

                yield HistoricalReviewerReads()
                return
            from task_governance_tool.review_answer_collection import worker_source
            assert review and project == repo and not stopped()
            assigned = assignments if late_attention else {}
            class Reviewers:
                def create_reviewer(self, *, model, effort):
                    assert not task_effect_is_held()
                    authorize_effect()
                    assert model == "fixture" and effort == "high"
                    reviewer = str(uuid4())
                    assigned[reviewer] = None
                    host_events.append(["launch", reviewer])
                    return reviewer

                def start_review(self, reviewer, request, *, model, effort):
                    assert not task_effect_is_held()
                    authorize_effect()
                    assert assigned[reviewer] is None
                    if expected_review_objects:
                        from task_governance_tool.review_handoff_preparation import read_for_reviewer
                        view = read_for_reviewer(repo, DIRECTORY + "/packet.json")
                        assert view["context_check"] == "matched_at_read"
                        material = view["review_material"]
                        assert material["status"] == "git_objects_verified"
                        objects = {row["new_path"]: row["after_object_id"] for row in material["changes"]}
                        assert expected_review_objects.items() <= objects.items()
                    turn = str(uuid4())
                    assigned[reviewer] = (turn, "sha256:" + sha256(request.encode()).hexdigest())
                    host_events.append(["initial_turn", turn])
                    return turn

                def observe(self, reviewer, turn, request_digest):
                    assert not task_effect_is_held()
                    authorize_read()
                    assert len(assigned) == 2 and assigned[reviewer] == (turn, request_digest)
                    slot = list(assigned).index(reviewer)
                    if late_attention and slot == 0 and not late_available:
                        raise OSError("The Desktop peer has not returned this original yet")
                    verdict = (verdicts or ("unrecognized", "unable_to_review"))[slot]
                    if verdict == "interrupted":
                        from task_governance_tool.review_wait_runtime.worker_reviewer_host import WorkerReviewerHost

                        def interrupted_page(method, params):
                            assert params["threadId"] == reviewer
                            if method == "thread/read":
                                return {"thread": dict(id=reviewer, cwd=str(repo), ephemeral=False,
                                    turns=[], status={"type": "idle"})}
                            assert method == "thread/turns/list"
                            return dict(data=[dict(id=turn, status="interrupted", error=None,
                                items=[], itemsView="notLoaded")], nextCursor=None)

                        return WorkerReviewerHost(repo, interrupted_page, authorize_read=authorize_read).observe(
                            reviewer, turn, request_digest)
                    findings = [{"severity":"medium", "summary":"The staged check misses a case."}] if verdict == "changes_requested" else []
                    if verdict == "oversized_finding":
                        verdict = "changes_requested"
                        findings = [{"severity": "medium", "summary": "Test case " * 100 + "x"}]
                    payload = dict(verdict=verdict, summary=f"Fixture review {slot + 1} returned {verdict}.",
                                   findings=findings, checks=["Read assigned material."], limitations=["Controlled reviewer."])
                    return dict(source_identity=dict(reviewer_session_id=reviewer, turn_id=turn, message_id=str(uuid4())),
                                answer_bytes=json.dumps(payload).encode(), complete=True, terminal="completed",
                                answer_source=worker_source("answer_observation"),
                                terminal_source=worker_source("terminal_observation"))
            yield Reviewers()

        def read_parent(self):
            assert not task_effect_is_held()
            return SimpleNamespace(child_id=PARENT, turn_id=self.turn_id if recover_preparation else intake_turn,
                                   status="completed", thread_status="idle")

        def send_direct_probe(self, notification_id):
            assert not task_effect_is_held()
            host_events.append(["send", notification_id])
            if verdicts is None or getattr(self, "notification_id", None) is not None:
                assert notification_id == self.notification_id
            else:
                prompt = self._direct_prompt(notification_id)
                _, correlation, report, _ = prompt.split("\n", 3)
                identity = json.loads(correlation.split(": ", 1)[1])
                report = json.loads(report)
                assert (identity["notification_id"], identity["parent_thread_id"], identity["task_id"]) == (
                    notification_id, PARENT, offer["task_id"])
                assert identity["target"] == report["target"] and report["delivery"]["source_body"] == "complete"
                sent_reports.append(report)
            if (delivery_unknown or original_failure_pending and self.turn_id == DISPATCH
                    or recovered_delivery_unknown and self.turn_id == RECEIPT):
                raise OSError("Response lost after dispatch")
            return "accepted"

        def observe_receipt(self, notification_id, fence, *, deadline):
            assert not task_effect_is_held()
            assert ["send", notification_id] in host_events and fence == (
                self.turn_id if recover_preparation else intake_turn) and deadline > 0
            if (delivery_unknown or receipt_pending or original_failure_pending and self.turn_id == DISPATCH
                    or (recovered_delivery_unknown or recovered_receipt_pending) and self.turn_id == RECEIPT):
                raise OSError("Same-parent receipt unreadable")
            received = RECOVERY_RECEIPT if recover_preparation and self.turn_id == RECEIPT else RECEIPT
            host_events.append(["receive", received])
            return received

    session = ProjectReviewWaitSession(ProjectConfig(repo, scripts / "fixture-host.mjs", repo, "UTC"),
                                       runtime_identity=runtime_identity)
    standard = offer["status"] == "awaiting_host_hook"
    tool = "review_verification_entry" if standard else "review_wait_delegate_verification"
    assert tool in {item["name"] for item in session.catalogue()}
    arguments = {key: offer[key] for key in ("task_id", "target_generation", "attempt_id")}
    if not standard:
        refused = session.handle("delegate_verification", arguments, {"threadId": PARENT, "turnId": DISPATCH})
        assert (refused["ok"], refused["error"], refused["parent_may_end"]) == (
            False, "legacy_finalization_entry_retired", False)
        assert session.verification_delegation is None
    def call(turn):
        if standard and turn == intake_turn:
            if consumed_entry_replay:
                from task_governance_tool import verification_entry
                from task_governance_tool.review_wait_runtime.review_wait_server import _call
                with patch.object(verification_entry._EntryReader, "from_environment") as readers:
                    consumed = _call({"name": verification_entry.TOOL, "arguments": dict(event="PostToolUse",
                        session_id=PARENT, turn_id=turn, tool_use_id=entry_call),
                        "_meta": {"threadId": PARENT}}, session)
                readers.assert_not_called()
                assert consumed["isError"] is False and consumed["structuredContent"] == {}, consumed
                host_events.append(["consumed_hook", None])
                # The consumed public hook is a no-op. Observe the retained
                # service's original result separately; do not add a parent RPC.
                return call(RECEIPT)
            report = entry_hook(session, repo, turn, entry_call, paginated=paginated_entry)
            return {**report, "ok": report["parent_may_end"] is True}
        if session.verification_delegation is None:
            session.verification_delegation = delegated_verification.DelegatedVerification(
                compatible=lambda: session._runtime().get("comparison") == "matching",
                launch_matches=session._launch_runtime_matches,
            )
        return session.verification_delegation.handle(session.config, arguments, {"threadId":PARENT, "turnId":turn})
    def join_workers():
        with session.verification_delegation._lock:
            workers = tuple(active.thread for active in session.verification_delegation._workers.values())
        for worker in workers:
            worker.join(900 if verdicts is not None else 600)
            assert not worker.is_alive(), "installed verification worker did not settle"
    with (patch.object(DelegatedVerificationHost, "from_environment", side_effect=Peer),
          patch.object(files, "checked_path", side_effect=check_publication_path),
          patch.object(Finalizer, "_observe_dispatch_inputs", observe_dispatch_with_runner_writer),
          patch.object(files, "check_recovery_material",
                       side_effect=outside_task_effect(files.check_recovery_material)),
          patch.object(delegated_verification.runner, "_run_intent_under_lock",
                       side_effect=outside_task_effect(delegated_verification.runner._run_intent_under_lock)),
          patch.object(review_finalization_git, "publish_candidate",
                       side_effect=outside_task_effect(review_finalization_git.publish_candidate)),
          patch.object(maintenance, "run_post_commit_maintenance", wraps=maintenance.run_post_commit_maintenance) as maintain,
          (count_standard_entry_effects() if observe_effects else nullcontext()) as effects,
          (fail_first_review_readback() if incomplete_readback else nullcontext())):
        if late_attention:
            scope = resolve(repo, writing=False)
            journal = delegated_verification._journal(scope.paths, PARENT, offer["task_id"], offer["target_generation"])
            ack = call(DISPATCH)
            assert ack["parent_may_end"] and ack["attempt_id"] == offer["attempt_id"], ack
            join_workers()
            pending = journal.read()
            assert (pending.phase, pending.reason, pending.review_results, pending.receipt) == (
                "received", "review_answer_attention", ("collection_pending", "ok"), RECEIPT), pending
            late_available = True
            call(RECEIPT)
            join_workers()
            settled = journal.read()
            assert (settled.phase, settled.receipt, settled.settled_results, settled.finalization_outcome) == (
                "received", RECEIPT, ("ok", "ok"), None), settled
            return {"host": host_events, "reviewer_turns": {actor: turn for actor, (turn, _) in assignments.items()},
                    "notification": settled.offer.notification_id, "receipt": settled.receipt}
        if recover_preparation:
            return check_preparation_recovery(
                scripts, repo, session, offer, call, join_workers, Peer, host_events, sent_reports,
                busy_registration=recover_preparation in ("busy_registration", "interrupted_tail"),
                interrupt_tail=recover_preparation == "interrupted_tail",
                receipt_pending=receipt_pending, original_failure_pending=original_failure_pending,
                recovered_delivery_unknown=recovered_delivery_unknown, recovered_receipt_pending=recovered_receipt_pending)
        if probe_intake:
            with ExitStack() as stack:
                race = (stack.enter_context(native_continuation_before_t1(race_selection))
                        if race_selection is not None else [])
                publication = (stack.enter_context(publish_before_finishing_reviews(scripts, repo, offer, **manual_publication))
                               if manual_publication is not None else None)
                t1 = (stack.enter_context(observe_task_writer_during_t1(scripts, repo, offer["task_id"]))
                      if t1_writer_probe else None)
                changed_policy = (stack.enter_context(change_review_wait_after_final_material(scripts.parent, False))
                                  if review_wait_revoked_before_t1 else None)
                replacement = (stack.enter_context(replace_index_during_native_admission(repo))
                               if index_replaced_during_t1 else None)
                git_changes = (stack.enter_context(change_git_permission_during_native_admission(repo, git_input_change,
                    check_number=git_change_at_native_check,
                    plan=scripts.parent / "config/verification-runner.json" if git_change_at_native_check > 1 else None))
                               if git_input_change is not None else None)
                plan_checks = (stack.enter_context(change_runner_plan_during_native_admission(
                    scripts.parent / "config/verification-runner.json", change_plan_at_native_check))
                    if change_plan_at_native_check is not None else None)
                ack = call(intake_turn)
                join_workers()
            result = {"ack": ack, "host": host_events, "native_race": race}
            if effects is not None:
                result["effects"] = {"after_operation": effects(), "after_replay": None}
            if t1 is not None:
                result["t1_writes"] = t1
            if changed_policy is not None:
                result["review_wait_changes"] = changed_policy
            if replacement is not None:
                result["index_changes"] = replacement
            if git_changes is not None:
                result["git_input_change"] = git_changes
            if plan_checks is not None:
                result["plan_checks"] = plan_checks
            if packet_writer_probe:
                paths = resolve(repo, writing=False).paths
                key = PARENT, offer["task_id"], offer["target_generation"]
                final = delegated_verification._journal(paths, *key).read()
                result.update(packet_writes=packet_writes, phase=final.phase, reason=final.reason,
                    preparation_id=final.preparation_id,
                    packet_exists=(repo / final.offer.directory / "packet.json").exists(),
                    preparation_exists=paths.review_preparation_store(*key).exists())
            if runner_writer_probe:
                from task_governance_tool.review_finalization_repository import FinalizationRepository
                scope = resolve(repo, writing=False)
                key = PARENT, offer["task_id"], offer["target_generation"]
                record = FinalizationRepository(scope.paths.review_finalization_store(*key)).read()
                result.update(runner_writes=runner_writes,
                    finalization=[record.registration, record.commit, record.completion])
            if publication is not None:
                assert publication.get("complete"), publication
                result["publication"] = publication
            return result
        if deployment_change is not None:
            scope = resolve(repo, writing=False)
            journal = delegated_verification._journal(scope.paths, PARENT, offer["task_id"], offer["target_generation"])
            with patch.object(Peer, "open_reviewers") as reviewers:
                result = check_deployment_before_launch(
                    scripts, session, journal, call, join_workers, deployment_change,
                )
            reviewers.assert_not_called()
            return {**result, "host": host_events}
        if replay_answers:
            scope = resolve(repo, writing=False)
            journal = delegated_verification._journal(scope.paths, PARENT, offer["task_id"], offer["target_generation"])
            ack = replay_saved_answers(repo, offer, journal, Peer, call, join_workers)
        elif interrupt_finalization_reads:
            with (lock_first_task_read_after_inventory(),
                  interrupt_saved_candidate_read(repo, offer, sent_reports)):
                ack = call(DISPATCH)
                join_workers()
        else:
            ack = call(intake_turn)
            join_workers()
        assert ack["ok"] and ack["parent_may_end"] and ack["attempt_id"] == offer["attempt_id"], ack
        first_effects = effects() if effects is not None else None
        replay = call(RECEIPT)
        if effects is not None:
            join_workers()
            replay_effects = effects()
        assert replay.get("attempt_id") == offer["attempt_id"], (replay, host_events)
    scope = resolve(repo, writing=False)
    if verdicts is None:
        maintain.assert_called_once_with(scope.target, maintenance.MutationOutcome(state_changed=True, viewer_relevant=True))
    journal = delegated_verification._journal(scope.paths, PARENT, arguments["task_id"], arguments["target_generation"])
    final = journal.read()
    with closing(connect_initialized_readonly(scope.target, operation_local=True)) as connection:
        graph = read_current_verification_runner_gate_snapshot(connection, project_id=scope.target.project.project_id,
                                                               task_id=arguments["task_id"])
        if review and final.preparation_id and (verdicts is None and not final.offer.auto_finalize
                or verdicts == ["changes_requested", "unable_to_review"]):
            from task_governance_tool.delegated_runner_history import observe_original_runner
            from task_governance_tool.review_finalization_repository import FinalizationRepository
            from task_governance_tool.review_preparation_repository import PreparationRepository
            key = PARENT, arguments["task_id"], arguments["target_generation"]
            intent = FinalizationRepository(scope.paths.review_finalization_store(*key)).read()
            prepared = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
            for progress in (final, None):
                original = observe_original_runner(connection, scope.target.project.project_id, *key[1:],
                    progress=progress, finalization=intent, preparation=prepared)
                assert (original.state, original.attempt_id, original.outcome) == ("settled", offer["attempt_id"], "pass"), original
    assert graph["attempt"].verification_runner_attempt_id == offer["attempt_id"] and graph["state"] == "terminal"
    result = {"ack": ack, "replay": replay, "phase": final.phase, "host": host_events,
              "runner": graph["observation"].outcome, "runner_reason": graph["observation"].reason,
              "receipt": final.receipt, "origin": final.parent_turn}
    if observe_effects:
        result["effects"] = {"after_operation": first_effects, "after_replay": replay_effects}
    if verdicts is not None:
        result["reports"] = sent_reports
    elif final.phase == "ready" or review:
        directory = final.offer.directory
        packet_path = directory + "/packet.json"
        raw = (repo / packet_path).read_bytes()
        _, issued = locate(repo, packet_path, raw, files.decode_packet(raw))
        assert issued.preparation_id == final.preparation_id == replay["preparation_id"] and issued.route == "integrated"
        args = SimpleNamespace(directory=directory, reviewers=2, task_id=arguments["task_id"])
        from task_governance_tool.review_packet import snapshot_export_packet_digest
        original_requests = _requests(repo, args, packet_path, collected=True,
            export_packet_digest=snapshot_export_packet_digest(files.decode_packet(raw), sha256(raw).hexdigest()))["review_requests"]
        for saved, request, destination in zip(issued.collection_bases, original_requests, issued.result_paths, strict=True):
            assert saved["request_digest"] == "sha256:" + sha256(request["request"].encode("utf-8")).hexdigest()
            assert saved["protocol"] == "review-answer-v1" and saved["version"] == 2
            assert saved["execution_basis"]["parent_session_id"] == PARENT
            assert request["result_path"] == destination
        result["issued"] = list(issued.result_paths)
    else:
        assert not (repo / final.offer.directory / "packet.json").exists()
        result["issued"] = []
    return result


def check_preparation_recovery(scripts, repo, session, offer, call, join_workers, peer, events, reports, *,
                               busy_registration=False, interrupt_tail=False,
                               receipt_pending=False, original_failure_pending=False,
                               recovered_delivery_unknown=False, recovered_receipt_pending=False):
    from task_governance_tool import delegated_verification
    from task_governance_tool.review_finalization_repository import FinalizationRepository
    from task_governance_tool.review_handoff_scope import resolve
    from task_governance_tool.review_preparation_repository import PreparationRepository

    paths = resolve(repo, writing=False).paths
    task, generation = offer["task_id"], offer["target_generation"]
    key = (PARENT, task, generation)
    journal = delegated_verification._journal(paths, *key)
    finalization = FinalizationRepository(paths.review_finalization_store(*key))
    preparation = PreparationRepository(paths.review_preparation_store(*key))
    connection_factory = PreparationRepository._connection
    interrupted = []
    standard = offer["status"] == "awaiting_host_hook"
    observed_publication = delegated_verification.DelegatedVerification._published_preparation

    @contextmanager
    def interrupted_publication(repository, *, write=False, **options):
        def deny_preparation_insert(action, table, *_):
            if action == sqlite3.SQLITE_INSERT and table == "preparations":
                interrupted.append(table)
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        with connection_factory(repository, write=write, **options) as connection:
            if write and repository.path == preparation.path:
                connection.set_authorizer(deny_preparation_insert)
            yield connection

    def temporarily_unobservable_publication(*args, **kwargs):
        if interrupted:
            raise delegated_verification.runner.VerificationRunnerGitUnavailable()
        return observed_publication(*args, **kwargs)

    with ExitStack() as failure:
        failure.enter_context(patch.object(PreparationRepository, "_connection", autospec=True,
                                           side_effect=interrupted_publication))
        reviewers = failure.enter_context(patch.object(peer, "open_reviewers"))
        if standard:
            failure.enter_context(patch.object(delegated_verification, "_GIT_RECONCILIATION_SECONDS", 0))
            failure.enter_context(patch.object(delegated_verification.DelegatedVerification,
                "_published_preparation", staticmethod(temporarily_unobservable_publication)))
        assert call(DISPATCH)["parent_may_end"]
        join_workers()
        reviewers.assert_not_called()
    original = journal.read()
    intent = finalization.read()
    packet = repo / intent.packet_path
    def saved_artifacts():
        return (packet.read_bytes(), packet.stat().st_mtime_ns, preparation.path.stat().st_ino,
                preparation.lock_path.stat().st_ino)

    before = saved_artifacts()
    assert interrupted == ["preparations"] and preparation.path.read_bytes() == b""
    reason = "git_reconciliation_required" if standard else "handoff_unavailable"
    pending = receipt_pending or original_failure_pending
    assert (original.phase, original.transport, original.receipt is None, original.reason) == (
        "sent" if pending else "received", "unknown" if original_failure_pending else "accepted", pending, reason), (original, events)
    assert original.failed_during_publication
    assert original.preparation_id is None and original.offer.attempt_id == offer["attempt_id"]
    assert sha256(before[0]).hexdigest() == intent.packet_digest

    def resume(selector, turn=RECEIPT):
        process = subprocess.run([sys.executable, "-I", "-S", "-B", str(scripts / "review_handoff.py"),
            "prepare-finalization", "--repo", str(repo), "resume", task, "--target-generation", str(generation)],
            cwd=repo, env={**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": selector},
            capture_output=True, timeout=45, check=True)
        shell = json.loads(process.stdout)
        assert shell["status"] == "awaiting_host_hook" and not shell["parent_may_end"], shell
        return entry_hook(session, repo, turn, selector, reads=None)

    if busy_registration:
        from task_governance_tool import review_answer_registration
        from task_governance_tool.storage import StorageError
        with patch.object(review_answer_registration, "connect_initialized",
                          side_effect=StorageError("database_busy", "fixture contention")) as writer:
            accepted = resume("call_recover_original_review")
            join_workers()
            writer.assert_called_once()
    else:
        accepted = resume("call_recover_original_review")
    if not original.offer.auto_finalize:
        assert (accepted["status"], accepted["parent_may_end"]) == ("handoff_recovered", False), accepted
        handoff = accepted["handoff"]
        assert len(handoff["review_requests"]) == 2 and "submit_command" not in handoff, handoff
        assert handoff["preparation"]["preparation_id"] == preparation.read_current().preparation_id
        assert preparation.read_current().worker_attempt_id is None
        assert resume("call_reconcile_manual_review") == accepted
        assert journal.read() == original and finalization.read() == intent and saved_artifacts() == before
        assert not delegated_verification._recovered_journal(paths, original.offer).path.exists()
        return {"host": events, "handoff": handoff}

    assert accepted["parent_may_end"] and accepted["attempt_id"] == offer["attempt_id"], accepted
    assert "handoff" not in accepted and accepted["status"] == "ready", accepted
    join_workers()
    completed = delegated_verification._recovered_journal(paths, original.offer).read()
    delivery_pending = recovered_delivery_unknown or recovered_receipt_pending
    assert (completed.phase, completed.transport, completed.parent_turn, completed.receipt) == (
        "sent" if delivery_pending else "received", "unknown" if recovered_delivery_unknown else "accepted",
        original.parent_turn, None if delivery_pending else RECOVERY_RECEIPT), completed
    assert completed.offer.attempt_id == original.offer.attempt_id and completed.binding == original.binding
    retained = preparation.read_current()
    assert retained.preparation_id == completed.preparation_id == accepted["preparation_id"]
    assert retained.worker_attempt_id == original.offer.attempt_id
    assert saved_artifacts() == before
    assert journal.read() == original and completed.offer.notification_id != original.offer.notification_id
    if completed.reason == "review_answer_attention":
        assert not reports and completed.review_issues()
        return {"host": events, "review_issues": completed.review_issues()}
    report, = reports
    if busy_registration:
        assert report["blocking_code"] == "database_busy", report
        assert finalization.read().registration == "dispatching"
        before_events = list(events)
        result, metrics = check_async_registration(scripts, repo, session, task, generation, events,
                                                    finalization if interrupt_tail else None)
        assert events == before_events and reports == [report]
        assert journal.read() == original
        assert delegated_verification._recovered_journal(paths, original.offer).read() == completed
        return {"host": events, "report": result, "metrics": metrics}
    if delivery_pending:
        return {"host": events, "report": report}
    saved_events = list(events)
    replay = resume("call_reconcile_recovered_review", turn=RECOVERY_RECEIPT)
    assert replay["finalization"]["commit_id"] == report["commit_id"] and events == saved_events, replay
    assert replay["finalization"]["registered_receipt_ids"] == report["registered_receipt_ids"], replay
    return {"host": events, "report": report, "replay": replay}


def completed_reviewer_reader(turns):
    from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn

    def read_reviewer(_reader, reviewer):
        return ChildTurn(reviewer, turns[reviewer], "completed", "idle")
    return read_reviewer


def check_async_registration(scripts, repo, session, task, generation, events, interrupt_after=None):
    from task_governance_tool import review_answer_registration as registration, review_finalization as final
    from task_governance_tool import verification_entry, verification_runner_selection as selection
    from time import monotonic

    turns = dict(zip([value for name, value in events if name == "launch"],
                     [value for name, value in events if name == "initial_turn"], strict=True))
    assert len(turns) == 2
    call = "call_recover_busy_registration"
    command = [sys.executable, "-I", "-S", "-B", str(scripts / "review_handoff.py")]
    def shell(*args, code=0):
        proc = subprocess.run([*command, *args], cwd=repo, capture_output=True, timeout=120,
            env={**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})
        assert proc.returncode == code, (proc.stdout, proc.stderr)
        return json.loads(proc.stdout)
    selector = ("--target-generation", str(generation))
    prepared = shell("prepare-finalization", "--repo", str(repo), "resume", task, *selector)
    inspect = ("finalize", "--repo", str(repo), "--task-id", task, *selector,
               "--check", "--resume-id", prepared["resume_id"])
    entered, release = Event(), Event()
    connect = registration.connect_initialized
    def hold_writer(*args, **kwargs):
        entered.set()
        assert release.wait(180)
        return connect(*args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(verification_entry._EntryReader, "_read_status",
                                        completed_reviewer_reader(turns)))
        effects = stack.enter_context(count_finalization_effects())
        def count(cls, name):
            return stack.enter_context(patch.object(cls, name, autospec=True, side_effect=getattr(cls, name)))
        full = count(final.Finalizer, "_matched_state")
        authority = count(final.Finalizer, "_match_resume_authority")
        runner = count(selection, "_stored_runner_physical_basis_matches")
        from task_governance_tool import review_answer_handoff as handoff
        source_snapshots = count(handoff, "_snapshot_basis")
        writer = stack.enter_context(patch.object(registration, "connect_initialized", side_effect=hold_writer))
        if interrupt_after is not None:
            observe = verification_entry._EntryReader.observe_command
            interruptions = []

            def lose_parent(reader, repo, turn, current_call):
                if writer.called and not interruptions and interrupt_after.read().registration == "succeeded":
                    interruptions.append(current_call)
                    raise verification_entry.HostAdapterError("shell_call_unconfirmed")
                return observe(reader, repo, turn, current_call)

            stack.enter_context(patch.object(verification_entry._EntryReader, "observe_command", lose_parent))
        started = monotonic()
        try:
            reply = entry_hook(session, repo, RECOVERY_RECEIPT, call, reads=None, peer_stack=stack)
            elapsed = monotonic() - started
            assert (reply["status"], reply["parent_may_end"]) == ("resume_accepted", False), reply
            assert entered.wait(240) and session.resume_worker.thread.is_alive()
            # Two discarded projections use authority only. Keep the full initial
            # observation and both the writer's opening and closing checks.
            counts = [full.call_count, authority.call_count, runner.call_count]
            assert counts == [3, 2, 2], counts
            captures = source_snapshots.call_count
            # A v1 batch needs only the writer's capture. A v2 batch also
            # has an independent framing and preliminary admission.
            assert captures in (1, 3), captures
            pending = shell(*inspect, code=1)
            assert pending["resume_observation"]["outcome"] == "unknown" and "stages" not in pending
            assert session.resume_worker.thread.is_alive() and effects() == [1, 0, 0]
        finally:
            release.set()
        session.resume_worker.thread.join(420)
        assert not session.resume_worker.thread.is_alive()
        # Reconcile using only the shell ID, as after loss of the hook reply.
        result = shell(*inspect)
        assert result["resume_observation"]["outcome"] == "returned", result
        assert "prior_maintenance_warnings" in result["unavailable"]
        if interrupt_after is not None:
            assert interruptions == [call] and effects() == [1, 0, 0], result
            assert result["resume_observation"]["reason"] == "shell_call_unconfirmed", result
            assert result["stages"] == dict(registration="succeeded", commit="not_started",
                                             completion="not_started"), result
            ids = result["registered_receipt_ids"]
            call = "call_recover_registered_tail"
            tail = shell("prepare-finalization", "--repo", str(repo), "resume", task, *selector)
            assert tail["resume_id"] != prepared["resume_id"]
            reply = entry_hook(session, repo, RECOVERY_RECEIPT, call, reads=None, peer_stack=stack)
            assert (reply["status"], reply["parent_may_end"]) == ("resume_accepted", False), reply
            session.resume_worker.thread.join(420)
            assert not session.resume_worker.thread.is_alive()
            result = shell(*inspect[:-1], tail["resume_id"])
            assert result["resume_observation"]["reason"] is None, result
            assert result["registered_receipt_ids"] == ids
            assert "prior_maintenance_warnings" in result["unavailable"]
        assert effects() == [1, 1, 1] and writer.call_count == 1, effects()
        return result, dict(intake_seconds=elapsed, before_write=counts, source_snapshots=captures,
                            total_seconds=monotonic() - started, effects=effects())


@contextmanager
def native_continuation_before_t1(selection):
    from task_governance_tool import review_continuation as values
    from task_governance_tool import review_continuation_handoff_repository as core
    from task_governance_tool import verification_runner_service as runner

    persist = runner._persist_launch_intent
    observed = []

    def finish_previous_write(target, prepared, caller, *, attempt_id, rereview, require_locked=None,
                              claim_admission=None):
        assert rereview is not None and not observed
        task_id = rereview.finalization.basis["task_id"]
        old = core.read_state(target, task_id, caller)
        assert old.records == rereview.continuations == ()
        record = core.admit(target, old.basis, selection["preparation_id"], "integrated",
                            (values.SelectedReviewer(**selection["reviewer"]),), caller)
        current = core.read_state(target, task_id, caller)
        assert current.records == (record,) and current.basis == old.basis
        observed.append({"committed_continuation": record.continuation_id, "native_state": record.state})
        try:
            return persist(target, prepared, caller, attempt_id=attempt_id, rereview=rereview,
                           require_locked=require_locked, claim_admission=claim_admission)
        except runner.VerificationRunnerServiceError as error:
            observed[-1]["t1_refused"] = error.code
            raise

    with patch.object(runner, "_persist_launch_intent", side_effect=finish_previous_write):
        yield observed


@contextmanager
def fail_first_review_readback():
    """Leave both saved originals intact, but lose the first slot's final readback."""
    from task_governance_tool.review_answer import AnswerError
    from task_governance_tool.review_answer_collection import CollectionService

    readback = CollectionService.readback_item
    def fail(service, slot):
        if slot == 1:
            raise AnswerError("collection_unavailable", reason="missing")
        return readback(service, slot)
    with patch.object(CollectionService, "readback_item", fail):
        yield


@contextmanager
def count_standard_entry_effects():
    """Observe real Windows creation and domain writers; never replace their results."""
    from task_governance_tool import _verification_runner_win32 as native
    from task_governance_tool import review_finalization

    calls = dict.fromkeys(("runner_create", "registration", "git_publication", "completion"), 0)
    returned = dict(calls)

    def observe(name, operation):
        def counted(*args, **kwargs):
            if name == "completion" and kwargs.get("check", False):
                return operation(*args, **kwargs)
            calls[name] += 1
            result = operation(*args, **kwargs)
            returned[name] += 1
            return result
        return counted

    core = review_finalization.Core
    with (patch.object(native, "create_suspended_child", side_effect=observe("runner_create", native.create_suspended_child)),
          patch.object(core, "register", autospec=True, side_effect=observe("registration", core.register)),
          patch.object(review_finalization.git, "publish_candidate",
                       side_effect=observe("git_publication", review_finalization.git.publish_candidate)),
          patch.object(core, "complete", autospec=True, side_effect=observe("completion", core.complete))):
        yield lambda: {"calls": dict(calls), "returned": dict(returned)}


@contextmanager
def count_finalization_effects():
    from task_governance_tool import review_finalization

    core = review_finalization.Core
    with (patch.object(core, "register", autospec=True, side_effect=core.register) as register,
          patch.object(review_finalization.git, "publish_candidate",
                       wraps=review_finalization.git.publish_candidate) as publish,
          patch.object(core, "complete", autospec=True, side_effect=core.complete) as complete):
        yield lambda: [register.call_count, publish.call_count,
                       sum(not call.kwargs.get("check", False) for call in complete.call_args_list)]


@contextmanager
def publish_before_finishing_reviews(scripts, repo, offer, *, arguments, complete_in_worker, lose_registration_ack=False):
    from task_governance_tool import delegated_verification, review_finalization
    from task_governance_tool.session_identity import CallerIdentity

    actual_finish = delegated_verification.DelegatedVerification._finish_reviews
    observed = {}

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, timeout=30)

    def shell(*args, call):
        environment = {**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call}
        result = subprocess.run([sys.executable, "-I", "-S", "-B", str(scripts / "review_handoff.py"), *args],
                                cwd=repo, env=environment, capture_output=True, timeout=100)
        assert result.returncode == 0, (result.stdout or result.stderr).decode("utf-8", "replace")
        return json.loads(result.stdout)

    def finish(worker, root, scope, journal, host, state, admission):
        if observed.get("complete"):
            return actual_finish(worker, root, scope, journal, host, state, admission)
        assert state.phase == "answers_ready" and state.preparation_id is not None and state.fence is None
        service = review_finalization.Finalizer(repo, offer["task_id"], CallerIdentity(PARENT),
                                                  generation=offer["target_generation"])
        intent = service.journal.read()
        assert (intent.registration, intent.commit, intent.completion, intent.candidate) == (
            "not_started", "not_started", "not_started", None)
        if lose_registration_ack:
            native_ids = []
            register = service.core.register

            def lose_response(*args, **kwargs):
                result = register(*args, **kwargs)
                native_ids.extend(row["receipt"]["review_receipt_id"] for row in result["receipts"])
                raise review_finalization.FinalizationError("registration_ack_unknown")

            with patch.object(service.core, "register", side_effect=lose_response) as writer:
                lost = service.execute()
            observed["ack_loss"] = dict(writer_calls=writer.call_count, native_receipts=native_ids,
                report_stages=lost["stages"], report_code=lost["blocking_code"],
                report_receipts=lost["observed_registered_receipt_ids"])
            writer.assert_called_once()
            assert lost["stages"] == dict(registration="dispatching", commit="not_started", completion="not_started"), lost
            assert len(native_ids) == 2 and lost["observed_registered_receipt_ids"] == native_ids, lost
            intent = service.journal.read()
            registration = service.execute(check=True)["registration_observation"]
            observed["ack_loss"]["before_publication"] = registration
            assert registration["classification"] == "recorded", registration
            assert [row["receipt_id"] for row in registration["native"]["entries"]] == native_ids, registration
        else:
            shell("submit", "--repo", str(repo), "--packet", intent.packet_path, "--", *intent.result_paths,
                  call="call_fixture_public_submit")
        before = service.core.read(offer["task_id"])
        assert before["review_evidence"]["gate"]["satisfied"] and before["verification_evidence"]["gate"]["satisfied"]
        ids = [row["review_receipt_id"] for row in before["review_evidence"]["current_receipts"]]
        assert len(ids) == 2 and service.journal.read() == intent
        git("commit", "-m", "Publish the reviewed Runner snapshot manually")
        revision = git("rev-parse", "HEAD").decode("ascii").strip()
        reflog = git("reflog", "show", "--format=%H", "HEAD")
        checked = service.execute(check=True)
        assert (checked["commit_observation"], checked["commit_id"]) == ("published", revision), checked
        assert checked["verification"]["gate"]["blocking_code"] == "evidence_basis_stale", checked
        assert checked["blocking_code"] is None and "explicit recovery" in checked["next_action"], checked
        if lose_registration_ack:
            observed["after_publication"] = dict(revision=revision, receipt_ids=checked["observed_registered_receipt_ids"],
                registration_observation=checked["registration_observation"], report_code=checked["blocking_code"])
            assert checked["observed_registered_receipt_ids"] == native_ids, checked
            published, task_state, recovered = service.observe_registration_recovery(intent)
            assert published == revision and task_state["task"]["status"] != "done"
            assert recovered is not None and list(recovered.receipt_ids) == native_ids, recovered
        replay = shell(*arguments, call="call_fixture_manual_git_replay")
        assert replay["attempt_id"] == offer["attempt_id"] and service.journal.read() == intent, replay
        observed.update(revision=revision, receipts=ids)
        observed["initial_registration"] = intent.registration
        with count_finalization_effects() as effects:
            if complete_in_worker:
                actual_finish(worker, root, scope, journal, host, state, admission)
            observed["writer_calls"] = effects()
        after = service.core.read(offer["task_id"])
        observed["task_status"] = after["task"]["status"]
        record = service.journal.read()
        observed["stages"] = [record.registration, record.commit, record.completion]
        observed["worker_outcome"] = journal.read().finalization_outcome
        assert git("reflog", "show", "--format=%H", "HEAD") == reflog
        observed["complete"] = True

    def finish_with_trace(*args):
        try:
            return finish(*args)
        except Exception:
            from traceback import format_exc
            observed["finish_failure"] = format_exc()
            raise

    with patch.object(delegated_verification.DelegatedVerification, "_finish_reviews", autospec=True, side_effect=finish_with_trace):
        yield observed


def installed_supplement_history(scripts, repo, turns, *, reserve=None, offer=None, probe_only=False):
    """Use the real metadata reader at both entries, with only its Desktop peer replaced."""
    @contextmanager
    def reader(project, authorize_read, **_):
        from task_governance_tool.review_wait_runtime.worker_reviewer_host import WorkerReviewerHost

        def exchange(method, params):
            reviewer = params["threadId"]
            if method == "thread/read":
                return dict(thread=dict(id=reviewer, cwd=str(repo), ephemeral=False, turns=[], status=dict(type="idle")))
            assert method == "thread/turns/list" and params["itemsView"] == "notLoaded"
            assert params["sortDirection"] == "desc"
            return dict(data=[dict(id=turn, status="completed", error=None, items=[], itemsView="notLoaded")
                              for turn in turns[reviewer]], nextCursor=None)

        yield WorkerReviewerHost(project, exchange, authorize_read=authorize_read)

    if reserve:
        sys.path.insert(0, str(scripts))
        from task_governance_tool import delegated_verification, review_handoff
        with patch.object(delegated_verification, "_reservation_turn_reader", reader):
            sys.exit(review_handoff.main(reserve))
    return installed_session(scripts, repo, offer, reviewer_host=reader, entry_call=SUCCESSOR_CALL,
                             probe_intake=probe_only, observe_effects=True, intake_turn=SUCCESSOR_TURN)


def installed_continuation_hook(scripts, repo, task_id, actor=None, reviewer_turn=None, *, arm=False,
                                resume_call=None, reviewer_turns=None, report_effects=False):
    bootstrap = runpy.run_path(str(scripts / "review_wait_server.py"), run_name="installed_review_wait_server")
    from task_governance_tool import verification_entry
    from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
    from task_governance_tool.review_wait_runtime.review_wait_server import _call

    def page(thread, args):
        status = "inProgress" if thread == PARENT else "completed"
        if thread == PARENT:
            turn = RECEIPT
            items = [dict(type="subAgentActivity", id="reassessment", kind="started", agentThreadId=actor)]
        else:
            assert thread == actor, thread
            turn = reviewer_turn
            body = dict(verdict="changes_requested", summary="Reassessment found an outstanding issue.",
                        findings=[dict(severity="medium", summary="A separate case still needs coverage.")],
                        checks=["Read assigned snapshot."], limitations=["Controlled reviewer."])
            items = [dict(type="agentMessage", id="answer-" + reviewer_turn, phase="final_answer",
                          text="```json\n" + json.dumps(body) + "\n```")]
        return dict(schemaVersion=1, thread=dict(id=thread, kind="codex", hostId="local"),
                    page=dict(order="newest_first", limit=args["turnLimit"], hasMore=False, nextCursor=None),
                    turns=[dict(id=turn, status=status, items=items, error=None, startedAt=1,
                                completedAt=2 if status == "completed" else None,
                                durationMs=1 if status == "completed" else None)])

    class Host:
        def __init__(self, metadata):
            self._metadata = metadata

        def _json_call(self, method, args):
            assert method == "read_thread", method
            return page(args["threadId"], args)

    def no_wait(*args, **kwargs):
        raise AssertionError("Direct continuation registration cannot start a wait worker")

    session = ProjectReviewWaitSession(ProjectConfig(repo, scripts / "fixture-host.mjs", repo, "UTC"),
        runtime_identity=bootstrap["runtime_identity"], managed_host_factory=lambda **kwargs: Host(kwargs["metadata"]),
        session_factory=no_wait)
    if resume_call is not None:
        turns = reviewer_turns if reviewer_turns is not None else {actor: reviewer_turn}

        with (patch.object(verification_entry._EntryReader, "_read_status", completed_reviewer_reader(turns)),
              count_finalization_effects() if report_effects else nullcontext() as effects):
            result = entry_hook(session, repo, RECEIPT, resume_call, reads=None)
            return {**result, "writer_calls": effects()} if report_effects else result
    arguments = {"task_id": task_id, "reviewer_ids": [actor]}
    if arm:
        arguments["action"] = "arm"
    result = _call({"name": "review_answer_collect", "arguments": arguments,
                    "_meta": {"threadId": PARENT, "turnId": RECEIPT}}, session)
    return json.loads(result["content"][0]["text"])


def settle_continuation_wait(test, request, paths, basis, actor, turn, reserve):
    from task_governance_tool.review_wait_runtime.review_wait_controller import (
        Reservation, Reviewer, ReviewWaitController, WaitBinding,
    )
    from task_governance_tool.review_wait_runtime.review_wait_direct import binding_digest
    from task_governance_tool.review_wait_runtime.review_wait_direct_repository import (
        DirectRecord, DirectRepository, instant,
    )
    from task_governance_tool.review_wait_runtime.review_wait_repository import ReviewWaitRepository

    automation_id = "fixture-rereview-wait"
    binding = WaitBinding(wait_id="fixture-rereview-occurrence",
                          **{key: basis[key] for key in WaitBinding.__dataclass_fields__ if key != "wait_id"})
    controller = ReviewWaitController(binding, (Reviewer(actor, turn),),
        Reservation(automation_id, PARENT, "FREQ=MINUTELY;INTERVAL=10", "UTC", "PAUSED", "d" * 64))
    wait_path = paths.review_wait_store(automation_id)
    with request.serial() as lease:
        request.advance(lease, "created", automation_id=automation_id)
        request.advance(lease, "prepared")
        request.advance(lease, "started")
    missing_cleanup = reserve("call_cleanup_required", 1)
    test.assertEqual(missing_cleanup["code"], "review_continuation_cleanup_required", missing_cleanup)
    ReviewWaitRepository.create(wait_path, controller)
    direct = DirectRepository.for_wait(wait_path)
    now = datetime.now(UTC).replace(microsecond=0)
    marker = DirectRecord(str(uuid4()), binding_digest(controller), RECEIPT, "waiting", instant(now),
        instant(now + timedelta(minutes=20)), version=2, timer_phase="arming",
        timer_rule="FREQ=DAILY;BYHOUR=0;BYMINUTE=10;BYSECOND=0;COUNT=1", timer_updated_at=1,
        timer_due_at=instant(now + timedelta(minutes=10)), worker_id=str(uuid4()))
    direct.create_record(marker)
    direct.update(marker.probe_id, timer_phase="active", timer_updated_at=2)
    direct.update(marker.probe_id, timer_phase="deleting")
    direct.update(marker.probe_id, timer_phase="deleted")
    direct.update(marker.probe_id, status="dispatching")
    with request.serial() as lease:
        request.advance(lease, "closing")
        request.advance(lease, "closed")
    unknown = reserve("call_unknown_continuation_send", 1)
    test.assertEqual(unknown["code"], "review_continuation_effect_unknown", unknown)
    direct.update(marker.probe_id, status="accepted")
    unjoined = reserve("call_unjoined_wait_worker", 1)
    test.assertEqual(unjoined["code"], "review_continuation_worker_exit_unknown", unjoined)
    worker = Thread(target=lambda: None)
    worker.start()
    worker.join(5)
    test.assertFalse(worker.is_alive())
    direct.confirm_worker_stopped(marker.probe_id, marker.worker_id, marker.binding_digest,
                                  instant(datetime.now(UTC) + timedelta(seconds=1)))


def check_deployment_before_launch(scripts, session, journal, call, join_workers, deployment_change):
    from task_governance_tool import _verification_runner_win32 as native, self_status

    from shutil import copytree, ignore_patterns

    package = scripts.parent
    repo = session.config.repo
    source = "scripts/task_governance_tool/review_wait_runtime/project_server.py"
    installed_source = package / source
    add_attribute = native._AttributeList.add
    resume = native.SuspendedChild.resume_once
    hash_source = self_status._hash_core_file
    accepted = []
    publications = []
    read_refusals = []

    def temporarily_unreadable(path, **limits):
        if path == installed_source and not read_refusals:
            read_refusals.append(path)
            raise PermissionError("fixture cannot read deployed source")
        return hash_source(path, **limits)

    class RuntimeInventory:
        def __getattr__(self, name):
            return getattr(os, name)

        @contextmanager
        def scandir(self, path):
            with os.scandir(path) as entries:
                if Path(path) == installed_source.parent and not read_refusals:
                    read_refusals.append(installed_source)
                    yield (SimpleNamespace(
                        name=entry.name, is_file=entry.is_file,
                        stat=lambda **_: SimpleNamespace(st_file_attributes=0x400),
                    ) if entry.name == installed_source.name else entry for entry in entries)
                else:
                    yield entries

    def publish(release, expected):
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-B", str(release / "scripts/publish_deployment.py"), "--repo", str(repo)],
            cwd=repo, capture_output=True, timeout=120,
        )
        report = json.loads(result.stdout)
        assert (result.returncode, report.get("code") or report.get("status")) == expected, (
            report, result.stderr.decode("utf-8", "replace"),
        )
        publications.append(expected[1])

    def change_after_native_preparation(attributes, attribute, value, size):
        add_attribute(attributes, attribute, value, size)
        if attribute != native.PROC_THREAD_ATTRIBUTE_HANDLE_LIST:
            return
        state = journal.read()
        assert state.phase == "accepted" and state.binding is not None
        accepted.append(state)
        if deployment_change == "different":
            publish(updated, (0, "published"))
            assert session._runtime()["comparison"] == "different"
        elif deployment_change == "unknown":
            fault.enter_context(patch.object(self_status, "_hash_core_file", temporarily_unreadable))
        elif deployment_change == "reparse":
            observer = session.runtime_identity.matches_verified_core.__func__.__globals__
            # The core hashes still match, but the same Python path now
            # reports a non-link reparse attribute to the final inventory.
            fault.enter_context(patch.dict(observer, {"os": RuntimeInventory()}))

    kernel = native._apis().kernel32
    create = kernel.CreateProcessW

    def create_with_competing_update(*args):
        assert deployment_change == "launch_first"
        publish(updated, (1, "database_busy"))
        assert session._runtime()["comparison"] == "matching"
        return create(*args)

    def resume_after_update(child):
        assert process.call_count == 1
        # The real native child exists and is still suspended. Publication
        # can acquire the lock without waiting for it to start or finish.
        publish(updated, (0, "published"))
        assert session._runtime()["comparison"] == "different"
        return resume(child)

    launched = int(deployment_change == "launch_first")
    with tempfile.TemporaryDirectory(prefix="", dir=repo.parent) as releases:
        original, updated = Path(releases) / "old", Path(releases) / "new"
        if deployment_change in {"different", "launch_first"}:
            for release in (original, updated):
                copytree(package, release, ignore=ignore_patterns("config", "state", "adapters", "__pycache__"))
            changed = updated / source
            changed.write_bytes(changed.read_bytes() + b"\n")
            manifest = updated / "release-manifest.json"
            payload = json.loads(manifest.read_bytes())
            payload["core_files"][source] = "sha256:" + sha256(changed.read_bytes()).hexdigest()
            manifest.write_text(json.dumps(payload), encoding="utf-8")
        try:
            with (ExitStack() as fault,
                  patch.object(native._AttributeList, "add", change_after_native_preparation),
                  patch.object(kernel, "CreateProcessW", side_effect=create_with_competing_update) as process):
                if launched:
                    fault.enter_context(patch.object(native.SuspendedChild, "resume_once", resume_after_update))
                call(DISPATCH)
                join_workers()
                recorded = journal.read()
                assert len(accepted) == 1, accepted
                if deployment_change in {"unknown", "reparse"}:
                    # T2 can prove the original no-launch observation when
                    # it reads the core after the one-shot launch fault.
                    assert read_refusals == [installed_source], read_refusals
                    assert (recorded.phase, recorded.reason) == ("received", "runtime_unavailable"), recorded
                else:
                    assert recorded == accepted[0], (recorded.phase, recorded.reason)
                assert process.call_count == launched
        finally:
            if "published" in publications:
                publish(original, (0, "published"))
        assert session._runtime()["comparison"] == "matching"
    expected = {
        "different": ["published", "published"],
        "launch_first": ["database_busy", "published", "published"],
        "unknown": [],
        "reparse": [],
    }
    assert publications == expected[deployment_change], publications
    with patch.object(kernel, "CreateProcessW") as process:
        # A matching service observes the durable state of the same request.
        assert session.verification_delegation.close()
        session.verification_delegation = None
        replay = call(RECEIPT)
        join_workers()
        replay_again = call(RECEIPT)
        process.assert_not_called()
    final = journal.read()
    return {"attempt_id": accepted[0].offer.attempt_id, "phase": final.phase, "reason": final.reason,
            "replay": replay, "replay_again": replay_again, "native_launches": launched}


@contextmanager
def lock_first_task_read_after_inventory():
    from task_governance_tool import review_finalization as native
    from task_governance_tool.sqlite_connection import StorageError

    execute = native.Finalizer.execute
    injected = False
    errors = []
    def run(finalizer, **kwargs):
        if kwargs.get("check") or injected:
            return execute(finalizer, **kwargs)
        inventory = finalizer._originals
        read = finalizer.core.read
        after_inventory = False
        def originals(record):
            nonlocal after_inventory
            rows = inventory(record)
            after_inventory = record.registration == "not_started" and len(rows) == 2 and all(
                row["status"] == "available" for row in rows)
            return rows
        def read_task(task_id):
            nonlocal injected
            if after_inventory and not injected:
                injected = True
                with closing(sqlite3.connect(finalizer.core.target.db_path, timeout=0)) as writer:
                    writer.execute("BEGIN EXCLUSIVE")
                    try:
                        read(task_id)
                    except StorageError as exc:
                        errors.append((type(exc).__name__, exc.code))
                        raise
                    raise AssertionError("the exclusive core lock allowed the Task read")
            return read(task_id)
        with patch.object(finalizer, "_originals", originals), patch.object(finalizer.core, "read", read_task):
            return execute(finalizer, **kwargs)

    with (patch.object(native.Finalizer, "execute", run),
          patch.object(native.Core, "register", autospec=True, side_effect=native.Core.register) as register,
          patch.object(native.git, "publish_candidate", wraps=native.git.publish_candidate) as publish,
          patch.object(native.Core, "complete", autospec=True, side_effect=native.Core.complete) as complete):
        yield
    assert errors == [("ReadOnlyDatabaseBusy", "database_busy")], errors
    register.assert_called_once()
    publish.assert_called_once()
    assert sum(not item.kwargs.get("check", False) for item in complete.call_args_list) == 1


@contextmanager
def interrupt_saved_candidate_read(repo, offer, sent_reports):
    """Lose one read-only Git process after the receipts and candidate are durable."""
    from task_governance_tool import review_finalization as native
    from task_governance_tool.delegated_verification import DelegatedVerification
    from task_governance_tool.review_finalization_repository import FinalizationRepository
    from task_governance_tool.review_handoff_scope import resolve

    scope = resolve(repo, writing=False)
    intent = FinalizationRepository(scope.paths.review_finalization_store(
        PARENT, offer["task_id"], offer["target_generation"]))
    published = native.git.published
    popen = subprocess.Popen
    saved = None
    def observe(path, **binding):
        def start(argv, *args, **kwargs):
            nonlocal saved
            observes_branch = "for-each-ref" in argv and argv[-2:] == ["--", binding["expected_branch"]]
            if saved is None and observes_branch:
                saved = intent.read()
                assert (saved.candidate, saved.registration, saved.commit) == (
                    binding["candidate"], "succeeded", "not_started")
                assert len(saved.receipt_ids) == 2
                assert native.registered_originals(scope.target, saved, saved.receipt_ids) == saved.receipt_ids
                raise OSError("Git branch observation could not start")
            return popen(argv, *args, **kwargs)
        if saved is None:
            with patch.object(subprocess, "Popen", start):
                return published(path, **binding)
        return published(path, **binding)

    authorized = []
    check_permission = DelegatedVerification._handoff_enabled
    def observe_permission(service, path, original):
        allowed = check_permission(service, path, original)
        if saved is not None and allowed:
            authorized.append((path, original))
        return allowed

    prepare = DelegatedVerification._published_preparation
    recovered = []
    def observe_preparation(path, original, caller, **kwargs):
        result = prepare(path, original, caller, **kwargs)
        if authorized and not recovered and result is not None:
            assert path == repo and original.attempt_id == offer["attempt_id"]
            assert authorized[-1] == (repo, original)
            with intent.serial():
                assert intent.read() == saved
            recovered.append(result)
        return result

    publish = native.git.publish_candidate
    def publish_same_candidate(path, **binding):
        assert saved is not None and len(recovered) == 1
        assert binding["candidate"] == saved.candidate
        return publish(path, **binding)

    with (patch.object(DelegatedVerification, "_handoff_enabled", observe_permission),
          patch.object(DelegatedVerification, "_published_preparation", staticmethod(observe_preparation)),
          patch.object(native.git, "published", side_effect=observe),
          patch.object(native.git, "create_candidate", wraps=native.git.create_candidate) as create,
          patch.object(native.git, "publish_candidate", side_effect=publish_same_candidate)):
        yield
    assert saved is not None
    assert [report["status"] for report in sent_reports] == ["completed"], [
        (report["blocking_code"], report["stages"]) for report in sent_reports]
    assert sent_reports[0]["commit_id"] == sent_reports[0]["candidate_commit_id"] == saved.candidate
    create.assert_called_once()


def replay_saved_answers(repo, offer, journal, peer, call, join_workers):
    """Resume twice at the same saved answers, once while the owning worker waits for its parent."""
    from task_governance_tool import delegated_verification, review_finalization as native

    with patch.object(delegated_verification.DelegatedVerification, "_finish_reviews", return_value=None):
        ack = call(DISPATCH)
        join_workers()
    state = journal.read()
    assert state.phase == "answers_ready" and state.fence is None, state.phase
    originals = tuple(repo / DIRECTORY / f"review-{slot}.json" for slot in (1, 2))
    saved = tuple(path.read_bytes() for path in originals)
    ignore = repo / ".gitignore"
    allowed = ignore.read_bytes()
    original = originals[0].relative_to(repo).as_posix()

    def refuse_original():
        ignore.write_bytes(allowed.replace(b"/reviews/", b"/reviews/initial/*") + f"!/{original}\n".encode())
        assert subprocess.run(["git", "check-ignore", "-q", "--", original], cwd=repo).returncode == 1
        reply = call(RECEIPT)
        assert (reply["ok"], reply["parent_may_end"], reply.get("reason")) == (False, False, "handoff_ignore_required"), reply
        assert reply["attempt_id"] == offer["attempt_id"] and reply["next_action"]
        assert journal.read() == state

    waiting, release = Event(), Event()
    read_parent = peer.read_parent
    def wait_for_parent(host):
        waiting.set()
        assert release.wait(120), "parent did not release its existing worker"
        return read_parent(host)

    with (patch.object(native.Core, "register", autospec=True, side_effect=native.Core.register) as register,
          patch.object(native.git, "publish_candidate", wraps=native.git.publish_candidate) as publish,
          patch.object(native.Core, "complete", autospec=True, side_effect=native.Core.complete) as complete):
        try:
            refuse_original()
            join_workers()
            register.assert_not_called()
            ignore.write_bytes(allowed)
            with patch.object(peer, "read_parent", wait_for_parent):
                restored = call(RECEIPT)
                assert restored["parent_may_end"] and restored["attempt_id"] == offer["attempt_id"], restored
                assert waiting.wait(120), "worker did not reach the parent-idle check"
                refuse_original()
                register.assert_not_called()
                publish.assert_not_called()
                complete.assert_not_called()
                ignore.write_bytes(allowed)
                original_reads = []
                run = subprocess.run
                def timeout_first_read(argv, **kwargs):
                    if "check-ignore" in argv and argv[-1] == original:
                        original_reads.append(original)
                        if len(original_reads) == 1:
                            raise subprocess.TimeoutExpired(argv, 2)
                    return run(argv, **kwargs)
                with patch.object(subprocess, "run", side_effect=timeout_first_read):
                    release.set()
                    join_workers()
                assert len(original_reads) >= 2, original_reads
        finally:
            ignore.write_bytes(allowed)
            release.set()
            join_workers()
        register.assert_called_once()
        publish.assert_called_once()
        assert sum(not item.kwargs.get("check", False) for item in complete.call_args_list) == 1
    assert tuple(path.read_bytes() for path in originals) == saved
    assert journal.read().phase == "received"
    return ack


class InstalledDelegatedVerificationTests(unittest.TestCase):
    def test_standard_initial_ignore_observation_distinguishes_public_outcomes(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        for location in ("directory", "packet"):
            with self.subTest(location=location), self.prepared_case(17, standard=True, prepare_offer=False) as (
                    repo, scripts, cli, execute, task):
                paths = canonical_state_paths(scripts.parent, repo=repo)
                shown = cli("task", "show", task, "--read-only")
                journal = paths.delegated_verification_store(PARENT, task, shown["task"]["review_target_generation"] + 1)
                before = (row_counts(paths.database), git(repo, "ls-files", "--stage", "-z").stdout,
                          git(repo, "show-ref", "--head").stdout)
                for outcome in (1, 128, "timeout", 0):
                    result = execute(Path(__file__).resolve(), "--initial-ignore", str(scripts), str(repo),
                        data={"task": task, "location": location, "outcome": outcome})
                    self.assertTrue(result["checked"], result)
                    if outcome == 0:
                        self.assertEqual((result["exit_code"], result["reply"]["status"]), (0, "awaiting_host_hook"))
                        self.assertTrue(journal.exists())
                    else:
                        message = ("Review output paths are not ignored by Git; restore their Git exclusion before presenting the offer again."
                            if outcome == 1 else
                            "Git ignore coverage could not be observed; preserve the offer and recheck Git availability before retrying.")
                        self.assertEqual(result["exit_code"], 1)
                        self.assertEqual(result["reply"], {"ok": False, "code": "handoff_ignore_required", "message": message})
                        self.assertFalse(journal.exists())
                        self.assertEqual(cli("task", "show", task, "--read-only"), shown)
                    self.assertEqual((row_counts(paths.database), git(repo, "ls-files", "--stage", "-z").stdout,
                                      git(repo, "show-ref", "--head").stdout), before)

    def test_missing_plan_t1_retains_confirmed_ignore_refusal(self):
        self.check_missing_plan_t1_git_refusal("ignore", "handoff_ignore_required")

    def test_missing_plan_t1_retains_unavailable_git_refusal(self):
        self.check_missing_plan_t1_git_refusal("unavailable", "handoff_unavailable")

    def test_missing_plan_t1_retains_unavailable_merge_refusal(self):
        self.check_missing_plan_t1_git_refusal("merge_unavailable", "target_unavailable")

    def check_missing_plan_t1_git_refusal(self, kind, reason):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths
        from task_governance_tool.verification_entry import hook_output

        with self.prepared_case(17, standard=True, auto_finalize=True, procedure="add", existing_plan=False) as (
                repo, scripts, cli, execute, _, _, offer, worker_env):
            task, generation = offer["task_id"], offer["target_generation"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan = scripts.parent / "config/verification-runner.json"
            self.assertEqual(json.loads(plan.read_bytes())["entries"], [])
            before = (row_counts(paths.database), git(repo, "ls-files", "--stage", "-z").stdout,
                      git(repo, "show-ref", "--head").stdout, cli("task", "show", task, "--read-only"))
            denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "probe_intake": True, "git_input_change": kind, "git_change_at_native_check": 2})
            self.assertEqual(denied["git_input_change"], {"changes": [kind], "reobservations": ["released"],
                                                       "plan_entries": [0, 1]})
            self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), (reason, False))
            self.assertEqual(len(json.loads(plan.read_bytes())["entries"]), 1)
            state = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation)).read()
            self.assertEqual((state.reason, state.parent_turn, state.binding), (reason, DISPATCH, None))
            self.assertNotIn(state.phase, {"offered", "claiming", "accepted", "publishing"})
            self.assertNotIn("launch", [action for action, _ in denied["host"]])
            self.assertEqual((row_counts(paths.database), git(repo, "ls-files", "--stage", "-z").stdout,
                              git(repo, "show-ref", "--head").stdout, cli("task", "show", task, "--read-only")), before)
            if kind == "ignore":
                rendered = json.loads(hook_output(denied["ack"])["systemMessage"].split("entry ", 1)[1])
                self.assertIn("Git除外", rendered["next_action"])

    def test_standard_reservation_and_t1_distinguish_late_ignore_withdrawal(self):
        self.check_late_git_permission_change("ignore", "handoff_ignore_required",
            "Review output paths are not ignored by Git; restore their Git exclusion before presenting the offer again.")

    def test_standard_reservation_and_t1_retain_late_git_unavailable(self):
        self.check_late_git_permission_change("unavailable", "handoff_unavailable",
            "Git ignore coverage could not be observed; preserve the offer and recheck Git availability before retrying.")

    def test_standard_reservation_and_t1_distinguish_directory_only_withdrawal(self):
        self.check_late_git_permission_change("directory", "handoff_ignore_required",
            "Review output paths are not ignored by Git; restore their Git exclusion before presenting the offer again.")

    def test_initial_intake_rechecks_already_withdrawn_directory_exclusion(self):
        self.check_intake_after_directory_withdrawal(successor=False)

    def test_reservation_rejects_output_occupied_during_final_native_check(self):
        self.check_output_occupied_during_native_check(reservation=True)

    def test_intake_rejects_output_occupied_during_final_native_check(self):
        self.check_output_occupied_during_native_check(reservation=False)

    def check_output_occupied_during_native_check(self, *, reservation):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(17, standard=True, prepare_offer=False, existing_plan=True) as (repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            test = Path(__file__).resolve()
            journal = paths.delegated_verification_store(PARENT, task, 1)
            offer = None
            if not reservation:
                offer = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                    "--directory", DIRECTORY, "--commit-message", COMMIT_SUBJECT,
                    "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot")

            def unchanged():
                return (row_counts(paths.database), journal.read_bytes() if journal.exists() else None,
                        (scripts.parent / "config/verification-runner.json").read_bytes(),
                        (repo / ".gitignore").read_bytes(), git(repo, "ls-files", "--stage", "-z").stdout,
                        git(repo, "show-ref", "--head").stdout, cli("task", "show", task, "--read-only"))

            before = unchanged()
            if reservation:
                denied = execute(test, "--policy-reservation", str(scripts), str(repo),
                    data={"task": task, "revoke": False, "git_input_change": "occupied"})
                self.assertEqual((denied["reply"]["ok"], denied["reply"]["code"]), (False, "handoff_file_changed"))
            else:
                environment = {k:v for k,v in os.environ.items() if k != "CODEX_THREAD_ID"}
                denied = execute(test, "--installed", str(scripts), str(repo), env=environment,
                    data={"offer": offer, "probe_intake": True, "git_input_change": "occupied"})
                self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), ("handoff_unavailable", False))
                self.assertEqual(denied["host"], [])
            self.assertEqual(denied["git_input_change"], {"changes": ["occupied"], "reobservations": []})
            self.assertEqual(unchanged(), before)
            self.assertEqual((repo / DIRECTORY / "other-owner.txt").read_bytes(), b"Preserve the existing owner's material")
            self.assertFalse((repo / DIRECTORY / "packet.json").exists())
            self.assertEqual(subprocess.run(["git", "-C", str(repo), "check-ignore", "--quiet", DIRECTORY + "/"]).returncode, 0)

    def test_successor_intake_rechecks_already_withdrawn_directory_exclusion(self):
        self.check_intake_after_directory_withdrawal(successor=True)

    def check_intake_after_directory_withdrawal(self, *, successor):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(17, standard=True, auto_finalize=True, procedure="add", existing_plan=False) as (
                repo, scripts, cli, execute, helper, arguments, offer, worker_env):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            test = Path(__file__).resolve()
            old_journal = paths.delegated_verification_store(PARENT, offer["task_id"], offer["target_generation"])
            old_bytes = None
            call, turn = ENTRY_CALL, DISPATCH
            if successor:
                previous = execute(test, "--installed", str(scripts), str(repo), env=worker_env, data={"offer": offer})
                self.assertEqual((previous["runner"], previous["phase"]), ("fail", "received"))
                old_bytes = old_journal.read_bytes()
                (repo / "check.py").write_text("# Legitimate successor\nraise SystemExit(17)\n", encoding="utf-8")
                git(repo, "add", "--", "check.py")
                args = list(arguments)
                args[args.index("--directory") + 1] = "reviews/successor"
                call, turn = SUCCESSOR_CALL, SUCCESSOR_TURN
                offer = execute(helper, *args, env={**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})
            task, generation = offer["task_id"], offer["target_generation"]
            journal = paths.delegated_verification_store(PARENT, task, generation)
            directory = DelegationRepository(journal).read().offer.directory
            plan = scripts.parent / "config/verification-runner.json"
            allowed = (repo / ".gitignore").read_bytes()
            (repo / ".gitignore").write_bytes(allowed.replace(b"/reviews/", ("/" + directory + "/*.json").encode()))
            self.assertEqual(subprocess.run(["git", "-C", str(repo), "check-ignore", "--quiet", directory + "/"]).returncode, 1)
            for name in ("packet.json", "review-1.json", "review-2.json"):
                self.assertEqual(subprocess.run(["git", "-C", str(repo), "check-ignore", "--quiet", directory + "/" + name]).returncode, 0)

            def unchanged():
                return (row_counts(paths.database), journal.read_bytes(), plan.read_bytes(),
                        git(repo, "ls-files", "--stage", "-z").stdout, git(repo, "show-ref", "--head").stdout,
                        cli("task", "show", task, "--read-only"))

            before = unchanged()
            denied = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "probe_intake": True, "entry_call": call, "intake_turn": turn})
            self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), ("handoff_ignore_required", False))
            self.assertEqual(denied["host"], [])
            self.assertEqual(unchanged(), before)
            self.assertEqual(DelegationRepository(journal).read().phase, "offered")
            self.assertFalse((repo / directory).exists())
            if successor:
                self.assertEqual(old_journal.read_bytes(), old_bytes)
            (repo / ".gitignore").write_bytes(allowed)
            resumed = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "entry_call": call, "intake_turn": turn})
            self.assertEqual((resumed["runner"], resumed["phase"]), ("fail", "received"))
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], before[0]["verification_runner_attempts"] + 1)
            if successor:
                self.assertEqual(old_journal.read_bytes(), old_bytes)

    def check_late_git_permission_change(self, kind, intake_reason, message):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(17, standard=True, prepare_offer=False) as (repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            test = Path(__file__).resolve()
            ignore = repo / ".gitignore"
            allowed = ignore.read_bytes()
            shown = cli("task", "show", task, "--read-only")
            generation = shown["task"]["review_target_generation"] + 1
            journal = paths.delegated_verification_store(PARENT, task, generation)

            def snapshot():
                return (row_counts(paths.database), *(git(repo, *args).stdout for args in (
                    ("ls-files", "--stage", "-z"), ("rev-parse", "HEAD"),
                    ("symbolic-ref", "HEAD"), ("show-ref", "--head"))))

            before = snapshot()
            refused = execute(test, "--policy-reservation", str(scripts), str(repo),
                data={"task": task, "revoke": False, "git_input_change": kind})
            self.assertEqual(refused["reply"], {"ok": False, "code": "handoff_ignore_required", "message": message})
            self.assertEqual(refused["git_input_change"], {"changes": [kind], "reobservations": ["released"]})
            if kind == "directory":
                self.assertEqual(subprocess.run(["git", "-C", str(repo), "check-ignore", "--quiet", DIRECTORY + "/"]).returncode, 1)
                for name in ("packet.json", "review-1.json", "review-2.json"):
                    self.assertEqual(subprocess.run(["git", "-C", str(repo), "check-ignore", "--quiet", DIRECTORY + "/" + name]).returncode, 0)
            self.assertFalse(journal.exists())
            self.assertEqual(snapshot(), before)
            ignore.write_bytes(allowed)
            offer = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                "--directory", DIRECTORY, "--commit-message", COMMIT_SUBJECT,
                "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot")
            saved = journal.read_bytes()
            worker_env = {name: value for name, value in os.environ.items() if name != "CODEX_THREAD_ID"}
            refused = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "probe_intake": True, "git_input_change": kind})
            self.assertEqual((refused["ack"]["status"], refused["ack"]["reason"], refused["ack"]["parent_may_end"]),
                             ("unavailable", intake_reason, False))
            self.assertEqual(refused["git_input_change"], {"changes": [kind], "reobservations": ["released"]})
            self.assertEqual(journal.read_bytes(), saved)
            self.assertEqual(snapshot(), before)
            self.assertEqual(cli("task", "show", task, "--read-only"), shown)

    def test_standard_reservation_and_t1_recheck_index_after_final_history_read(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, execute, task = case
            test = Path(__file__).resolve()
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan = scripts.parent / "config/verification-runner.json"
            shown = cli("task", "show", task, "--read-only")
            generation = shown["task"]["review_target_generation"] + 1
            journal = paths.delegated_verification_store(PARENT, task, generation)
            before = (plan.read_bytes(), row_counts(paths.database), git(repo, "show-ref", "--head").stdout)
            index = repo / ".git/index"
            waiting = paths.review_wait_names()
            original_index = sha256(index.read_bytes()).hexdigest()

            def reserve(replace_index):
                return execute(test, "--policy-reservation", str(scripts), str(repo),
                    data={"task": task, "revoke": False, "replace_index": replace_index})

            refused = reserve(True)
            self.assertEqual(refused["reply"]["error"], "review_target_mismatch", refused)
            staged = sha256(index.read_bytes()).hexdigest()
            self.assertEqual(refused["index_changes"], [staged])
            self.assertNotEqual(staged, original_index)
            self.assertFalse(journal.exists())
            self.assertEqual(set(paths.review_wait_names()), set(waiting))
            self.assertEqual((plan.read_bytes(), row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)

            offer = reserve(False)["reply"]
            self.assertEqual((offer["status"], offer["target_generation"]), ("awaiting_host_hook", generation))
            saved = journal.read_bytes()
            prior_markers = {path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")}
            worker_env = {name: value for name, value in os.environ.items() if name != "CODEX_THREAD_ID"}
            refused = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "probe_intake": True, "index_replaced_during_t1": True})
            newer = sha256(index.read_bytes()).hexdigest()
            self.assertEqual(refused["index_changes"], [newer])
            self.assertNotEqual(newer, staged)
            self.assertEqual((refused["ack"]["status"], refused["ack"]["reason"], refused["ack"]["parent_may_end"]),
                             ("unavailable", "target_changed", False), refused)
            self.assertEqual(refused["host"], [])
            self.assertEqual(journal.read_bytes(), saved)
            self.assertEqual({path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")}, prior_markers)
            self.assertEqual((plan.read_bytes(), row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)
            self.assertEqual(cli("task", "show", task, "--read-only"), shown)

    def test_standard_reservation_holds_runner_plan_through_publication(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(17, standard=True, procedure="add", existing_plan=True, prepare_offer=False) as (
                repo, scripts, cli, execute, task):
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan = scripts.parent / "config" / "verification-runner.json"
            shown = cli("task", "show", task, "--read-only")["task"]
            generation = shown["review_target_generation"] + 1
            store = paths.delegated_verification_store(PARENT, task, generation)
            before = (set(paths.review_wait_names()), row_counts(paths.database))
            test = Path(__file__).resolve()

            cli("setup", "--verification-runner", "off")
            self.assertIs(json.loads(plan.read_bytes())["trusted_local"], False)
            denied = execute(test, "--policy-reservation", str(scripts), str(repo),
                             data={"task": task, "revoke": False})
            self.assertIn("error", denied["reply"])
            self.assertFalse(store.exists())
            self.assertEqual((set(paths.review_wait_names()), row_counts(paths.database)), before)

            cli("setup", "--verification-runner", "on")
            accepted = execute(test, "--policy-reservation", str(scripts), str(repo),
                               data={"task": task, "revoke": False, "contend_runner_trust": True})
            contender, = accepted["trust_contenders"]
            self.assertEqual(contender, {"result": {"blocked": "plan_update_busy"}, "trusted": True})
            self.assertEqual((accepted["reply"]["status"], accepted["reply"]["target_generation"]),
                             ("awaiting_host_hook", generation))
            self.assertTrue(store.is_file())
            self.assertEqual(row_counts(paths.database), before[1])
            retained = store.read_bytes()
            cli("setup", "--verification-runner", "off")
            self.assertIs(json.loads(plan.read_bytes())["trusted_local"], False)
            self.assertEqual(store.read_bytes(), retained)

    def test_standard_intake_rechecks_plan_at_each_native_boundary(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        for existing_plan, change_at_check in ((True, 1), (False, 1), (False, 2)):
            with self.subTest(existing_plan=existing_plan, change_at_check=change_at_check), self.prepared_case(
                    17, standard=True, auto_finalize=True, procedure="add", existing_plan=existing_plan) as case:
                repo, scripts, cli, execute, _, _, offer, worker_env = case
                task, generation = offer["task_id"], offer["target_generation"]
                paths = canonical_state_paths(scripts.parent, repo=repo)
                journal = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
                plan = scripts.parent / "config/verification-runner.json"
                original = plan.read_bytes()
                old_journal = journal.path.read_bytes()
                counts = row_counts(paths.database)
                refs = git(repo, "show-ref", "--head").stdout
                shown = cli("task", "show", task, "--read-only")
                markers = {path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")}

                def intake(**changes):
                    return execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                        data={"offer": offer, "probe_intake": True, "receipt_pending": True, **changes})

                denied = intake(change_plan_at_native_check=change_at_check)
                expected = ([{"entries": int(existing_plan), "changed": True}] if change_at_check == 1 else
                            [{"entries": 0, "changed": False}, {"entries": 1, "changed": True}])
                self.assertEqual(denied["plan_checks"], expected)
                self.assertFalse(denied["ack"]["parent_may_end"], denied)
                current_plan = json.loads(plan.read_bytes())
                self.assertIs(current_plan["trusted_local"], False)
                self.assertEqual(len(current_plan["entries"]), int(existing_plan or change_at_check == 2))
                self.assertEqual(row_counts(paths.database), counts)
                self.assertEqual(git(repo, "show-ref", "--head").stdout, refs)
                self.assertEqual(cli("task", "show", task, "--read-only"), shown)
                self.assertNotIn("launch", [action for action, _ in denied["host"]])
                if change_at_check == 2:
                    # The earlier claim and publication succeeded; the later intent was never saved.
                    self.assertEqual(journal.read().parent_turn, DISPATCH)
                    continue
                self.assertEqual(denied["ack"]["reason"], "target_changed", denied)
                self.assertEqual(journal.path.read_bytes(), old_journal)
                self.assertEqual({path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")}, markers)

                plan.write_bytes(original)
                admitted = intake(change_plan_at_native_check=0)
                self.assertEqual((admitted["ack"]["status"], admitted["ack"]["attempt_id"], admitted["ack"]["parent_may_end"]),
                                 ("accepted", offer["attempt_id"], True), admitted)
                self.assertEqual(admitted["plan_checks"], ([{"entries": 1, "changed": False}] if existing_plan else
                                 [{"entries": 0, "changed": False}, {"entries": 1, "changed": False}]))
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], counts["verification_runner_attempts"] + 1)
                self.assertEqual(plan.read_bytes() == original, existing_plan)

    def test_standard_reservation_and_t1_use_current_review_wait_policy(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        for existing_plan in (True, False):
            with self.subTest(existing_plan=existing_plan), self.prepared_case(
                    17, standard=True, procedure="add", existing_plan=existing_plan, prepare_offer=False
            ) as (repo, scripts, cli, execute, task):
                paths = canonical_state_paths(scripts.parent, repo=repo)
                plan = scripts.parent / "config/verification-runner.json"
                test = Path(__file__).resolve()
                shown = cli("task", "show", task, "--read-only")
                generation = shown["task"]["review_target_generation"] + 1
                marker = paths.review_effect_task_prefix(shown["task"]["project_id"], task).with_suffix(f".{generation}.dirty")
                before = (plan.read_bytes(), row_counts(paths.database), git(repo, "show-ref", "--head").stdout)
                wait_before = set(paths.review_wait_names())

                def dirty_markers():
                    return {path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")}

                def reserve(revoke):
                    return execute(test, "--policy-reservation", str(scripts), str(repo),
                                   data={"task": task, "revoke": revoke})

                before_reservation = dirty_markers()
                denied = reserve(True)
                self.assertEqual(denied, {"reply": {"error": "review_wait_not_enabled"}, "changes": [False]})
                self.assertEqual(set(paths.review_wait_names()), wait_before)
                self.assertEqual(dirty_markers(), before_reservation)
                self.assertEqual((plan.read_bytes(), row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)

                cli("setup", "--review-wait", "on")
                offer = reserve(False)["reply"]
                self.assertEqual((offer["status"], offer["target_generation"]), ("awaiting_host_hook", generation))
                journal = paths.delegated_verification_store(PARENT, task, generation)
                journal_before = journal.read_bytes()
                entry = {name for name in paths.review_wait_names() if name.startswith("entry-")}
                self.assertEqual(len(entry), 1)
                environment = dict(os.environ)
                environment.pop("CODEX_THREAD_ID", None)

                def intake(revoke):
                    return execute(test, "--installed", str(scripts), str(repo), env=environment,
                        data={"offer": offer, "probe_intake": True, "review_wait_revoked_before_t1": revoke})

                for marker_exists in (True, False):
                    with self.subTest(marker_exists=marker_exists):
                        if not marker_exists:
                            marker.unlink()
                        self.assertEqual(marker.exists(), marker_exists)
                        before_intake = dirty_markers()
                        denied = intake(True)
                        self.assertEqual(denied["review_wait_changes"], [False])
                        self.assertEqual((denied["ack"]["status"], denied["ack"]["reason"], denied["ack"]["parent_may_end"]),
                                         ("unavailable", "review_wait_not_enabled", False), denied)
                        self.assertEqual(denied["host"], [])
                        self.assertEqual(journal.read_bytes(), journal_before)
                        self.assertEqual({name for name in paths.review_wait_names() if name.startswith("entry-")}, entry)
                        self.assertEqual((plan.read_bytes(), row_counts(paths.database),
                                          git(repo, "show-ref", "--head").stdout), before)
                        self.assertEqual(dirty_markers(), before_intake)
                        self.assertEqual(cli("task", "show", task, "--read-only"), shown)
                        cli("setup", "--review-wait", "on")

                admitted = intake(False)
                self.assertEqual((admitted["ack"]["status"], admitted["ack"]["attempt_id"],
                                  admitted["ack"]["parent_may_end"]), ("accepted", offer["attempt_id"], True), admitted)
                counts = row_counts(paths.database)
                self.assertEqual(counts["verification_runner_attempts"], before[1]["verification_runner_attempts"] + 1)
                self.assertTrue(marker.exists())
                self.assertEqual(plan.read_bytes() == before[0], existing_plan)
                self.assertEqual(git(repo, "show-ref", "--head").stdout, before[2])

    def test_standard_successor_keeps_an_unused_offer_from_a_prior_owner(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        parent_b = str(uuid4())
        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, arguments, offer_a, worker_env = case
            task = offer_a["task_id"]
            generation = offer_a["target_generation"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            key_a = (PARENT, task, generation)
            old = DelegationRepository(paths.delegated_verification_store(*key_a))
            original = old.read()
            old_bytes = old.path.read_bytes()
            self.assertEqual(original.phase, "offered")
            before = cli("task", "show", task, "--read-only")["task"]
            parent_env = {**worker_env, "CODEX_THREAD_ID": parent_b, "CODEX_TOOL_CALL_ID": ENTRY_CALL}
            test = Path(__file__).resolve()

            def as_b(*args):
                return execute(scripts / "taskgov.py", *args, "--json", env=parent_env)["data"]

            def reserve(directory, *, call=ENTRY_CALL, expected_code=0):
                args = list(arguments)
                args[args.index("--directory") + 1] = directory
                return execute(helper, *args, env={**parent_env, "CODEX_TOOL_CALL_ID": call}, expected_code=expected_code)

            cli("task", "edit", task, "--status", "paused", "--pause-reason", "Transfer unstarted work")
            as_b("task", "edit", task, "--status", "in_progress")
            resumed = as_b("task", "show", task, "--read-only")["task"]
            self.assertEqual(resumed["review_target_generation"], before["review_target_generation"])
            self.assertEqual(resumed["ownership"]["execution_id"], before["ownership"]["execution_id"])
            self.assertEqual(resumed["ownership"]["owner_session_id"], parent_b)
            self.assertGreater(resumed["ownership"]["generation"], before["ownership"]["generation"])

            before_counts = row_counts(paths.database)
            old_intake = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer_a, "probe_intake": True})
            self.assertFalse(old_intake["ack"]["parent_may_end"], old_intake)
            self.assertEqual(row_counts(paths.database), before_counts)
            self.assertEqual(old.path.read_bytes(), old_bytes)
            offer_b = reserve("reviews/parent-b")
            self.assertEqual(offer_b["target_generation"], generation)
            self.assertNotEqual(offer_b["attempt_id"], offer_a["attempt_id"])
            previous = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer_b, "parent_session": parent_b, "review": True, "verdicts": ["pass", "pass"]})
            self.assertEqual((previous["runner"], previous["reports"][0]["status"]), ("pass", "completed"), previous)
            completed = as_b("task", "show", task, "--read-only")
            self.assertEqual((completed["task"]["status"], completed["completion_history"]["total"]), ("done", 1))
            self.assertEqual(completed["review_evidence"]["gate"]["qualifying_independent_passes"], 2)
            self.assertEqual(old.path.read_bytes(), old_bytes)
            revision = git(repo, "show-ref", "--head").stdout
            as_b("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Start new authorized work")
            reopened = as_b("task", "show", task, "--read-only")
            (repo / "check.py").write_text("raise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "check.py")

            # A retained operation at the previous holder would conflict with B's real completion.
            # Model just the companion restored beside an otherwise unused reservation.
            operation = paths.review_preparation_store(*key_a)
            companion = operation.with_name(operation.name + "-wal")
            companion.write_bytes(b"interrupted")
            denied = reserve("reviews/conflict", call="call_conflicting_historical_offer", expected_code=1)
            self.assertEqual(denied["code"], "review_target_mismatch", denied)
            self.assertEqual(companion.read_bytes(), b"interrupted")
            companion.unlink()

            successor = reserve("reviews/after-reopen", call=SUCCESSOR_CALL)
            self.assertEqual((successor["status"], successor["target_generation"]),
                             ("awaiting_host_hook", reopened["task"]["review_target_generation"] + 1), successor)
            launches = [event[1] for event in previous["host"] if event[0] == "launch"]
            turns = [event[1] for event in previous["host"] if event[0] == "initial_turn"]
            historical = dict(project_path_hash=original.offer.project_path_hash,
                              turns=dict(zip(launches, turns, strict=True)))
            result = execute(test, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "parent_session": parent_b, "probe_intake": True, "entry_call": SUCCESSOR_CALL,
                      "intake_turn": SUCCESSOR_TURN, "historical_review_assignments": historical})
            self.assertEqual((result["ack"]["status"], result["ack"]["attempt_id"], result["ack"]["parent_may_end"]),
                             ("accepted", successor["attempt_id"], True), result)
            current = as_b("task", "show", task, "--read-only")
            self.assertEqual((current["task"]["status"], current["completion_history"]["total"],
                              current["task"]["review_target_generation"]), ("in_progress", 1, successor["target_generation"]))
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             before_counts["verification_runner_attempts"] + 2)
            self.assertEqual(git(repo, "show-ref", "--head").stdout, revision)
            self.assertEqual((old.read(), old.path.read_bytes()), (original, old_bytes))

    def test_standard_successor_reconciles_a_prior_owners_claim_at_the_proposed_generation(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        for entry, same_execution in (("reservation", True), ("reservation", False),
                                      ("authenticated", True), ("authenticated", False)):
            with self.subTest(entry=entry, same_execution=same_execution), self.prepared_case(
                    0, standard=True, procedure="add", auto_finalize=True
            ) as (repo, scripts, cli, execute, helper, arguments, offer_a, worker_env):
                task, generation = offer_a["task_id"], offer_a["target_generation"]
                paths = canonical_state_paths(scripts.parent, repo=repo)
                original = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
                self.assertEqual(original.read().phase, "offered")
                old_task = cli("task", "show", task, "--read-only")["task"]
                if entry == "reservation":
                    original.advance(original.read(), "claim", DISPATCH)

                parent_b = str(uuid4())
                shell = {**worker_env, "CODEX_THREAD_ID": parent_b, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
                if same_execution:
                    cli("task", "edit", task, "--status", "paused", "--pause-reason", "Recover the original Task")
                else:
                    cli("task", "edit", task, "--status", "blocked", "--blocked-reason", "Previous execution interrupted")
                    execute(scripts / "taskgov.py", "task", "edit", task, "--status", "ready", "--json", env=shell)
                execute(scripts / "taskgov.py", "task", "edit", task, "--status", "in_progress", "--json", env=shell)

                def show():
                    return execute(scripts / "taskgov.py", "task", "show", task, "--read-only", "--json", env=shell)["data"]

                resumed = show()
                self.assertEqual(resumed["task"]["ownership"]["execution_id"] == old_task["ownership"]["execution_id"],
                                 same_execution)
                self.assertEqual(resumed["task"]["ownership"]["owner_session_id"], parent_b)
                self.assertEqual(resumed["task"]["review_target_generation"] + 1, generation)
                (repo / "check.py").write_text("# Stage different material\nraise SystemExit(17)\n", encoding="utf-8")
                git(repo, "add", "--", "check.py")
                args = list(arguments)
                args[args.index("--directory") + 1] = "reviews/new-holder"
                current = paths.delegated_verification_store(parent_b, task, generation)
                plan = scripts.parent / "config/verification-runner.json"

                def effects():
                    return ({name for name in paths.review_wait_names() if not name.endswith(".lock")},
                            plan.read_bytes(), row_counts(paths.database),
                            git(repo, "show-ref", "--head").stdout,
                            {path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")})

                if entry == "reservation":
                    old_bytes = original.path.read_bytes()
                    before = effects()
                    denied = execute(helper, *args, env=shell, expected_code=1)
                    self.assertEqual(denied["code"], "reconciliation_required", denied)
                    self.assertFalse(current.exists())
                else:
                    offer_b = execute(helper, *args, env=shell)
                    self.assertEqual((offer_b["status"], offer_b["target_generation"]), ("awaiting_host_hook", generation))
                    self.assertNotEqual(offer_b["attempt_id"], offer_a["attempt_id"])
                    saved = current.read_bytes()
                    # Restore the earlier owner's interrupted claim after the valid B reservation.
                    original.advance(original.read(), "claim", DISPATCH)
                    old_bytes = original.path.read_bytes()
                    before = effects()
                    denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                        data={"offer": offer_b, "parent_session": parent_b, "probe_intake": True,
                              "entry_call": SUCCESSOR_CALL, "intake_turn": SUCCESSOR_TURN})
                    self.assertEqual((denied["ack"]["status"], denied["ack"]["reason"], denied["ack"]["parent_may_end"]),
                                     ("unavailable", "reconciliation_required", False), denied)
                    self.assertEqual(denied["host"], [])
                    self.assertIn("next_action", denied["ack"])
                    self.assertEqual(current.read_bytes(), saved)
                self.assertEqual(effects(), before)
                self.assertEqual(show(), resumed)
                self.assertEqual((original.read().phase, original.path.read_bytes()), ("claiming", old_bytes))

    def test_standard_successor_reconciles_a_claim_after_the_same_parent_resumes(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, offer_args, offer, worker_env = case
            task, generation = offer["task_id"], offer["target_generation"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            journal = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            claim = journal.advance(journal.read(), "claim", DISPATCH)
            current = cli("task", "show", task, "--read-only")["task"]
            replay_shell = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": "call_replay_before_resume"}
            self.assertEqual(execute(helper, *offer_args, env=replay_shell)["attempt_id"], offer["attempt_id"])

            cli("task", "edit", task, "--status", "paused", "--pause-reason", "Recover the interrupted claim")
            cli("task", "edit", task, "--status", "in_progress")
            resumed = cli("task", "show", task, "--read-only")
            old_owner, new_owner = current["ownership"], resumed["task"]["ownership"]
            self.assertEqual(new_owner["execution_id"], old_owner["execution_id"])
            self.assertEqual(new_owner["owner_session_id"], old_owner["owner_session_id"])
            self.assertGreater(new_owner["generation"], old_owner["generation"])
            self.assertEqual(resumed["task"]["review_target_generation"] + 1, generation)
            (repo / "check.py").write_text("# Start a different change\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            args = list(offer_args)
            args[args.index("--directory") + 1] = "reviews/after-resuming"

            def effects():
                return (journal.read(), journal.path.read_bytes(), row_counts(paths.database),
                        (scripts.parent / "config/verification-runner.json").read_bytes(),
                        git(repo, "show-ref", "--head").stdout,
                        {name for name in paths.review_wait_names() if not name.endswith(".lock")},
                        {path.name: path.read_bytes() for path in paths.review_effects_root.glob("*.dirty")})

            before = effects()
            shell = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            refused = execute(helper, *args, env=shell, expected_code=1)
            self.assertEqual(refused["code"], "reconciliation_required", refused)
            self.assertIn("next_action", refused)
            self.assertEqual(effects(), before)
            self.assertEqual(journal.read(), claim)
            self.assertEqual(cli("task", "show", task, "--read-only"), resumed)

    def assert_replay_denied(self, repo, scripts, offer, *, error, stage, reason):
        from tests.test_review_wait_server import HELLO, READY, request
        from task_governance_tool.review_wait_runtime.project_server import ProjectConfig, ProjectReviewWaitSession
        from task_governance_tool.review_wait_runtime.review_wait_server import serve
        from task_governance_tool.state_resolver import canonical_state_paths

        paths = canonical_state_paths(scripts.parent, repo=repo)
        journal = paths.delegated_verification_store(PARENT, offer["task_id"], offer["target_generation"])
        before = (paths.database.read_bytes(), journal.read_bytes())
        metadata = {"threadId": PARENT, "turnId": RECEIPT}
        arguments = {key: offer[key] for key in ("task_id", "target_generation", "attempt_id")}
        delegate = request("tools/call", {"name": "review_wait_delegate_verification",
            "arguments": arguments, "_meta": metadata}, request_id=2)
        prepare = request("tools/call", {"name": "review_wait_prepare", "_meta": metadata,
            "arguments": {"task_id": offer["task_id"], "automation_id": "timer-1", "reviewer_ids": [DISPATCH]}},
            request_id=3)
        session = ProjectReviewWaitSession(ProjectConfig(repo, repo / "fixture-host.mjs", repo, "UTC"))
        session.skill = scripts.parent
        output = BytesIO()
        self.assertEqual(serve(BytesIO(HELLO + READY + delegate + prepare), output, session), 0)
        delegated, ordinary = [json.loads(line)["result"] for line in output.getvalue().splitlines()[-2:]]
        self.assertTrue(delegated["isError"])
        self.assertTrue(ordinary["isError"])
        delegated_refusal = json.loads(delegated["content"][0]["text"])
        refusal = json.loads(ordinary["content"][0]["text"])
        self.assertEqual(set(refusal), {"ok", "error", "diagnostic"})
        diagnostic = refusal["diagnostic"]
        self.assertEqual((refusal["ok"], refusal["error"], diagnostic["stage"], diagnostic["reason"]),
                         (False, error, stage, reason))
        self.assertIs(delegated_refusal["parent_may_end"], False)
        self.assertEqual(delegated_refusal, {**refusal, "parent_may_end": False})
        self.assertEqual(before, (paths.database.read_bytes(), journal.read_bytes()))

    @contextmanager
    def prepared_case(self, status, *, review=False, model="fixture", effort="high", auto_finalize=False,
                      standard=False, procedure=None, prepare_offer=True, existing_plan=False, verification=None,
                      self_host=False):
        from tests.m14_test_support import make_physical_install, make_source_self_host
        from tests.test_review_handoff_preparation import LEGACY_INTEGRATED_FIXTURE
        from tests.test_m242_runner_service import git
        with tempfile.TemporaryDirectory() as temporary:
            if self_host:
                install = make_source_self_host(Path(temporary))
                git(install.project_root, "init", "--quiet")
                git(install.project_root, "config", "core.autocrlf", "false")
                # Runner's private TEMP plus the full source package can exceed
                # Git for Windows' default path limit in this nested repository.
                if sys.platform == "win32":
                    git(install.project_root, "config", "--local", "core.longpaths", "true")
            else:
                install = make_physical_install(Path(temporary), git_managed=True)
            repo = install.project_root
            scripts = install.skill_root / "scripts"
            helper = scripts / "review_handoff.py"
            environment = {**os.environ, "CODEX_THREAD_ID": PARENT}
            if standard:
                environment["CODEX_TOOL_CALL_ID"] = ENTRY_CALL
            def execute(script, *args, data=None, env=environment, expected_code=0, emulate_legacy=False):
                entry = [str(script)]
                if emulate_legacy and script == helper and args[0] == "prepare-finalization":
                    entry = ["-c", LEGACY_INTEGRATED_FIXTURE, str(scripts)]
                process = subprocess.run([sys.executable, "-I", "-S", "-B", *entry, *args],
                    input=None if data is None else json.dumps(data).encode("utf-8"), cwd=repo, env=env,
                    capture_output=True, timeout=1200 if auto_finalize else 900)
                self.assertEqual(process.returncode, expected_code, (process.stdout or process.stderr).decode("utf-8", "replace"))
                return json.loads(process.stdout)
            def cli(*args, data=None):
                scope = ("--repo", str(repo)) if self_host else ()
                return execute(install.entrypoint, *args, *scope, "--json", data=data)["data"]
            git(repo, "config", "user.name", "Fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            ignores = "/.taskgov/\n/.agents/\n/.codex/\n/reviews/\n"
            if self_host:
                ignores += "/task-governance-tool/config/\n/task-governance-tool/state/\n"
                git(repo, "add", "--", "task-governance-tool", "AGENTS.md", "docs", "plan.md")
            (repo / ".gitignore").write_text(ignores, encoding="utf-8")
            (repo / ".codex").mkdir()
            (repo / ".codex/config.toml").write_text('[mcp_servers.taskgov_review_wait]\ncommand="fixture-only"\n',
                                                      encoding="utf-8")
            (repo / "check.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
            git(repo, "add", "--", ".gitignore", "check.py")
            git(repo, "commit", "--quiet", "-m", "Base")
            cli("setup", "--verification-runner", "on", "--review-wait", "on", "--review-answer-collection", "on")
            step = {"step_id":"check", "mode":"script", "entrypoint":"check.py", "argv":[], "cwd":".",
                    "timeout_seconds":20, "cpu_seconds":10, "windows_limits":{"memory_mib":192, "process_limit":2},
                    "output_byte_limit":1048576}
            if verification is not None:
                step.update(verification(repo))
            draft = {"version": 2, "steps": [step]}
            approved = {"kind": "inline", "draft": draft}
            if procedure == "add":
                task = cli("task", "add", "--from-stdin", data={
                    "version": 1, "common": {}, "tasks": [{
                        "title": "Delegated verification", "review_tier": 2, "status": "in_progress",
                        "verification": "Run the fixed check", "verification_procedure": approved,
                        "contract": {"scope": "Verify a fixed staged change", "acceptance": "Retain the actual Runner result"},
                    }],
                })["tasks"][0]["task"]["task_id"]
            else:
                task = cli("task", "add", "--title", "Delegated verification", "--review-tier", "2", "--status", "in_progress",
                           "--verification", "Run the fixed check", "--contract-scope", "Verify a fixed staged change",
                           "--contract-acceptance", "Retain the actual Runner result")["task"]["task_id"]
                if procedure == "edit":
                    cli("task", "edit", task, "--verification-procedure-from-stdin", data=approved)
                else:
                    cli("task", "edit", task, "--runner-plan-action", "replace", data=draft)
            plan_path = scripts.parent / "config" / "verification-runner.json"
            if existing_plan:
                cli("task", "edit", task, "--runner-plan-action", "replace", data=draft)
            elif procedure:
                self.assertEqual(json.loads(plan_path.read_bytes())["entries"], [])
            (repo / "check.py").write_text(f"raise SystemExit({status})\n", encoding="utf-8")
            git(repo, "add", "check.py")
            if not prepare_offer:
                yield repo, scripts, cli, execute, task
                return
            offer_args = ("prepare-finalization", "--repo", str(repo), "--directory", DIRECTORY,
                          "--commit-message", COMMIT_SUBJECT, "delegate", task)
            if standard:
                offer_args = (*offer_args[:-2], "--reviewer-model", model, "--reviewer-effort", effort,
                              "target", task, "--kind", "git_snapshot")
            elif review:
                offer_args += ("--launch-reviewers", "--reviewer-model", model, "--reviewer-effort", effort)
            if auto_finalize and not standard:
                offer_args += ("--auto-finalize",)
            # Only old offer/replay fixtures enter the historical preparation adapter.
            execute_offer = partial(execute, emulate_legacy=not standard)
            offer = execute_offer(helper, *offer_args)
            self.assertEqual(offer["status"], "awaiting_host_hook" if standard else "offered")
            self.assertFalse(offer["parent_may_end"])
            if procedure and not existing_plan:
                self.assertEqual(json.loads(plan_path.read_bytes())["entries"], [])
            worker_env = {k:v for k,v in environment.items() if k != "CODEX_THREAD_ID"}
            yield repo, scripts, cli, execute_offer, helper, offer_args, offer, worker_env

    def check_case(self, status, *, review=False):
        with self.prepared_case(status, review=review) as (repo, scripts, cli, execute, helper, offer_args, offer, worker_env):
            task = offer["task_id"]
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer":offer,"review":review}, env=worker_env)
            self.assertEqual(execute(helper, *offer_args)["attempt_id"], offer["attempt_id"])
            self.assertEqual(observed["origin"], DISPATCH)
            task_view = cli("task", "show", task, "--audit")
            self.assertEqual(task_view["task"]["review_target_generation"], 1)
            self.assertEqual(task_view["review_evidence"]["recent_receipts"], [])
            if review:
                self.assertEqual((observed["runner"], observed["phase"], observed["receipt"]), ("pass", "received", RECEIPT), observed)
                self.assertEqual([event[0] for event in observed["host"]],
                                 ["launch", "initial_turn", "launch", "initial_turn", "prepare", "send", "receive"])
                self.assertEqual(observed["replay"]["review_issues"], [{"slot":1,"reason":"format_invalid"}])
                self.assertFalse((repo / observed["issued"][0]).exists())
                answer = json.loads((repo / observed["issued"][1]).read_bytes())
                self.assertEqual(answer["verdict"], "unable_to_review")
            elif status == 0:
                self.assertEqual((observed["runner"], observed["phase"], observed["host"]), ("pass", "ready", []), observed)
                self.assertEqual(observed["issued"], [DIRECTORY + "/review-1.json", DIRECTORY + "/review-2.json"])
                view = execute(helper, "read", "--repo", str(repo), "--packet", DIRECTORY + "/packet.json")
                self.assertEqual(set(view["result_template"]), {"verdict", "summary", "findings", "checks", "limitations"})
                cli("setup", "--review-wait", "off")
                self.assert_replay_denied(repo, scripts, offer, error="review_wait_not_enabled",
                                          stage="policy", reason="review_wait_not_enabled")
                cli("setup", "--review-wait", "on")
                moved = repo.rename(repo.with_name("moved"))
                self.assert_replay_denied(moved, moved / scripts.relative_to(repo), offer, error="review_wait_unavailable",
                                          stage="project_admission", reason="project_relocation_required")
            else:
                self.assertEqual((observed["runner"], observed["runner_reason"], observed["phase"]),
                                 ("fail", "step_nonzero", "received"), observed)
                self.assertEqual([row[0] for row in observed["host"]], ["prepare", "send", "receive"])
                self.assertEqual((observed["receipt"], observed["issued"]), (RECEIPT, []))

    def test_passing_snapshot_first_issue(self):
        self.check_case(0)

    def test_ordinary_preparation_after_stale_offer_uses_new_subject_and_originals(self):
        from tests.test_m242_runner_service import git, row_counts
        from tests.test_review_answer_tracking_installed import PUBLIC_COLLECTION, arrival
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0) as (repo, scripts, cli, execute, helper, _, offer, worker_env):
            task = offer["task_id"]
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 0)
            base = git(repo, "rev-parse", "HEAD").stdout.strip()
            (repo / "check.py").write_text("# Verify the replacement snapshot\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            tree = git(repo, "write-tree").stdout.strip()
            directory = "reviews/replacement"
            subject = "Verify the replacement snapshot"
            prepare = ("prepare-finalization", "--repo", str(repo), "--directory", directory)
            target = execute(helper, *prepare, "--commit-message", subject, "target", task, "--kind", "git_snapshot")
            self.assertEqual(target["source"]["verification_route"], "runner_pass", target)
            generation = target["source"]["review_target"]["generation"]
            self.assertEqual(generation, offer["target_generation"])
            handoff = target["handoff"]
            self.assertEqual(handoff["status"], "ready", target)
            before = row_counts(database)
            self.assertEqual(before["verification_runner_attempts"], 1)
            refused = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                              data={"offer": offer, "probe_intake": True}, env=worker_env)
            refusal = refused["ack"]
            self.assertEqual((refusal["ok"], refusal["parent_may_end"], refusal["reason"]),
                             (False, False, "target_changed"), refused)
            self.assertEqual(row_counts(database), before)
            self.assertFalse((repo / DIRECTORY / "packet.json").exists())
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], generation)

            replies = [arrival(1), arrival(2)]
            collected = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo),
                                data={"task_id": task, "arrivals": replies})
            self.assertEqual(collected["response"]["collected"], [1, 2], collected)
            originals = [row["result_path"] for row in handoff["review_requests"]]
            self.assertEqual(originals, [f"{directory}/review-{slot}.json" for slot in (1, 2)])
            saved = [(repo / path).read_bytes() for path in originals]
            report = execute(helper, "finalize", "--repo", str(repo), "--task-id", task,
                             "--target-generation", str(generation))
            self.assertEqual((report["status"], report["task_status"]), ("completed", "done"), report)
            self.assertEqual([row["path"] for row in report["originals"]], originals)
            self.assertEqual([row["status"] for row in report["originals"]], ["available", "available"])
            self.assertEqual(len(set(report["registered_receipt_ids"])), 2)
            self.assertEqual([(repo / path).read_bytes() for path in originals], saved)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip().decode("ascii"), report["commit_id"])
            self.assertEqual(git(repo, "rev-parse", "HEAD^").stdout.strip(), base)
            self.assertEqual(git(repo, "rev-parse", "HEAD^{tree}").stdout.strip(), tree)
            body = git(repo, "cat-file", "commit", "HEAD").stdout.split(b"\n\n", 1)[1]
            self.assertEqual(body, f"{subject}\n\nTask: {task}\n".encode("utf-8"))

    def test_failing_snapshot_same_parent_receipt(self):
        self.check_case(7)

    def test_installed_helper_rejects_retired_delegate_and_reserves_standard_target(self):
        with self.prepared_case(0, prepare_offer=False) as (repo, scripts, cli, execute, task):
            helper = scripts / "review_handoff.py"
            common = ("prepare-finalization", "--repo", str(repo), "--directory", DIRECTORY,
                      "--commit-message", COMMIT_SUBJECT)
            refusal = execute(helper, *common, "delegate", task, expected_code=1)
            self.assertEqual((refusal["ok"], refusal["code"]), (False, "legacy_finalization_entry_retired"))
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)
            host_env = {**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": ENTRY_CALL}
            offer = execute(helper, *common, "--reviewer-model", "fixture", "--reviewer-effort", "high",
                            "target", task, "--kind", "git_snapshot", env=host_env)
            self.assertEqual((offer["status"], offer["parent_may_end"]), ("awaiting_host_hook", False))

    def test_public_target_capture_after_an_unclaimed_offer(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.delegated_verification_repository import DelegationRepository, Progress
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.verification_runner_repository import (
            read_generation_manifest, read_verification_runner_generation_locked,
        )

        for kind in ("git_snapshot", "git_commit"):
            with self.subTest(kind=kind), self.prepared_case(0, auto_finalize=True, standard=True) as case:
                repo, scripts, cli, _, _, _, offer, _ = case
                task = offer["task_id"]
                generation = offer["target_generation"]
                head = git(repo, "rev-parse", "HEAD").stdout.strip()
                if kind == "git_commit":
                    cli("task", "edit", task, "--runner-plan-action", "detach")
                    capture = cli("review", "target", "set", task, "--kind", kind, "--revision", head.decode("ascii"))
                    self.assertEqual(capture["verification_route"], "receipt_required")
                else:
                    capture = cli("review", "target", "set", task, "--kind", kind)
                    self.assertEqual(capture["verification_route"], "runner_pass")
                self.assertEqual(capture["task"]["review_target_generation"], generation)
                scope = resolve_project_state(
                    skill_root=scripts.parent, repo=repo, operation_local=True, retain_read_connection=True)
                paths = scope.paths
                offer_store = paths.delegated_verification_store(PARENT, task, generation)
                progress = DelegationRepository(offer_store).read()
                self.assertEqual(progress.phase, "offered")
                before = paths.database.read_bytes(), offer_store.read_bytes(), row_counts(paths.database)
                project = scope.target.project.project_id
                with closing(scope.read_connection) as connection:
                    key = (project, task, generation)
                    manifest = read_generation_manifest(connection, *key)
                    self.assertIsNone(manifest.row["integrated_subject_reference"])
                    graph = read_verification_runner_generation_locked(
                        connection, project_id=project, task_id=task, target_generation=generation)
                    other_states = [progress.advance("claim", DISPATCH),
                                    Progress(replace(progress.offer, project_path_hash="0" * 64))]
                    if kind == "git_snapshot":
                        self.assertEqual(graph["state"], "terminal")
                        attempt = graph["attempt"].verification_runner_attempt_id
                        self.assertNotEqual(attempt, offer["attempt_id"])
                        other_states.append(Progress(replace(progress.offer, attempt_id=attempt)))
                        expected = ("settled", "terminal", attempt, "pass", "unbound_runner_graph")
                    else:
                        self.assertIsNone(graph)
                        expected = ("manual_capture", "non_runner_target", None, None, "ordinary_capture")
                    for state in (None, progress):
                        observed = observe_original_runner(connection, *key, progress=state)
                        self.assertEqual((observed.state, observed.reason, observed.attempt_id,
                                          observed.outcome, observed.origin_evidence), expected)
                    for state in other_states:
                        observed = observe_original_runner(connection, *key, progress=state)
                        self.assertEqual(observed.state, "unresolved")
                        self.assertIsNone(observed.origin_evidence)
                self.assertEqual((paths.database.read_bytes(), offer_store.read_bytes(), row_counts(paths.database)), before)
                self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), head)
                self.assertFalse((repo / DIRECTORY / "packet.json").exists())

    def test_manual_receipt_capture_after_an_unclaimed_offer_was_detached(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state

        with self.prepared_case(0, standard=True) as case:
            repo, scripts, cli, execute, helper, _, offer, _ = case
            task, generation = offer["task_id"], offer["target_generation"]
            cli("task", "edit", task, "--runner-plan-action", "detach")
            (repo / "check.py").write_text("# Manually verified target\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            directory = "reviews/manual-after-detach"
            prepare = ("prepare-finalization", "--repo", str(repo), "--directory", directory)
            # The retained parent-managed writer predates the standard automatic entry.
            target = execute(helper, *prepare, "--commit-message", "Manually verify the target",
                             "target", task, "--kind", "git_snapshot", emulate_legacy=True)
            self.assertEqual(target["source"]["verification_route"], "receipt_required")
            self.assertEqual(target["source"]["review_target"]["generation"], generation)
            handoff = execute(helper, *prepare, "receipt", task, "--result=pass", "--duration-ms=1",
                              "--scope-coverage=full", "--expected-target-generation=" + str(generation),
                              emulate_legacy=True)
            self.assertEqual(handoff["handoff"]["preparation"]["route"], "integrated")

            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True,
                                          retain_read_connection=True)
            paths = scope.paths
            operational_key = PARENT, task, generation
            offer_path = paths.delegated_verification_store(*operational_key)
            finalization_path = paths.review_finalization_store(*operational_key)
            preparation_path = paths.review_preparation_store(*operational_key)
            progress = DelegationRepository(offer_path).read()
            intent = FinalizationRepository(finalization_path).read_observation()
            prep = PreparationRepository(preparation_path).read_current(observation=True)
            self.assertEqual(progress.phase, "offered")
            self.assertIsNone(prep.worker_attempt_id)
            packet_path = repo / prep.packet_path
            self.assertEqual(json.loads(packet_path.read_bytes())["verification_evidence"]["source_kind"], "caller_attestation")
            records = paths.database, offer_path, finalization_path, preparation_path, packet_path
            before = tuple(path.read_bytes() for path in records), row_counts(paths.database), git(repo, "show-ref").stdout
            self.assertFalse(any(before[1].values()))
            key = scope.target.project.project_id, task, generation

            def observe(connection, state):
                return observe_original_runner(connection, *key, progress=state,
                                               finalization=intent, preparation=prep, repo=repo)

            with closing(scope.read_connection) as reader:
                for state in (None, progress):
                    original = observe(reader, state)
                    self.assertEqual((original.state, original.reason, original.outcome),
                                     ("manual_capture", "matched_preparation", None))
                self.assertEqual(observe(reader, progress.advance("claim", DISPATCH)).state, "unresolved")
                with closing(sqlite3.connect(":memory:")) as restored:
                    reader.backup(restored)
                    restored.row_factory = sqlite3.Row
                    restored.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                    restored.execute("DELETE FROM criterion_evidence_links WHERE evidence_reference_id IN ("
                                     "SELECT evidence_reference_id FROM evidence_references WHERE project_id=? AND task_id=? "
                                     "AND target_generation=? AND source_kind='verification_receipt')", key)
                    restored.execute("DELETE FROM evidence_references WHERE project_id=? AND task_id=? "
                                     "AND target_generation=? AND source_kind='verification_receipt'", key)
                    restored.execute("DELETE FROM verification_receipts WHERE project_id=? AND task_id=? AND target_generation=?", key)
                    self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
                    self.assertEqual(observe(restored, progress).state, "unresolved")
            self.assertEqual((tuple(path.read_bytes() for path in records), row_counts(paths.database),
                              git(repo, "show-ref").stdout), before)
            head = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
            replace_target = ("review", "target", "set", task, "--kind", "git_commit", "--revision", head)
            prefix = paths.review_effect_task_prefix(key[0], task)
            old_marker = prefix.with_suffix(f".{generation}.dirty")
            next_marker = prefix.with_suffix(f".{generation + 1}.dirty")
            old_mark = old_marker.read_bytes()
            old_view = cli("task", "show", task)
            self.assertTrue(old_view["verification_evidence"]["gate"]["satisfied"])
            self.assertFalse(next_marker.exists())
            old_marker.write_bytes(b"invalid marker")
            refused = execute(scripts / "taskgov.py", *replace_target, "--json", expected_code=2)
            self.assertEqual([error["code"] for error in refused["errors"]], ["project_state_unreadable"])
            self.assertEqual(cli("task", "show", task), old_view)
            self.assertEqual((tuple(path.read_bytes() for path in records), row_counts(paths.database),
                              git(repo, "show-ref").stdout), before)
            self.assertEqual(old_marker.read_bytes(), b"invalid marker")
            self.assertFalse(next_marker.exists())

            old_marker.write_bytes(old_mark)
            later = cli(*replace_target)
            self.assertEqual(later["task"]["review_target_generation"], generation + 1)
            self.assertEqual(cli("task", "show", task)["verification_evidence"]["counts"]["receipts_exact_current"], 0)
            published_marks = old_marker.read_bytes(), next_marker.read_bytes()
            self.assertNotEqual(published_marks[0], old_mark)
            current = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True,
                                            retain_read_connection=True)
            before = tuple(path.read_bytes() for path in records), row_counts(paths.database), git(repo, "show-ref").stdout
            with closing(current.read_connection) as reader:
                for state in (None, progress):
                    original = observe(reader, state)
                    self.assertEqual((original.state, original.reason, original.attempt_id, original.outcome),
                                     ("unresolved", "historical_runner_record_missing", None, None))
                self.assertEqual(observe(reader, progress.advance("claim", DISPATCH)).state, "unresolved")
            self.assertEqual((tuple(path.read_bytes() for path in records), row_counts(paths.database),
                              git(repo, "show-ref").stdout), before)
            self.assertEqual((old_marker.read_bytes(), next_marker.read_bytes()), published_marks)

    def test_runner_target_replacement_requires_old_generation_mark_before_intent(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.verification_runner_repository import read_verification_runner_generation_locked

        with self.prepared_case(0, standard=True, prepare_offer=False) as case:
            repo, scripts, cli, execute, task = case
            selected = cli("review", "target", "set", task, "--kind", "diff_fingerprint", "--revision", "sha256:" + "1" * 64)
            self.assertEqual(selected["verification_route"], "receipt_required")
            generation = selected["task"]["review_target_generation"]
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(generation))
            old_view = cli("task", "show", task)
            self.assertTrue(old_view["verification_evidence"]["gate"]["satisfied"])
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            project = scope.target.project.project_id
            prefix = scope.paths.review_effect_task_prefix(project, task)
            marker = prefix.with_suffix(f".{generation}.dirty")
            accepted_mark = marker.read_bytes()
            canonical = scope.paths.database.read_bytes()
            empty_graph = row_counts(scope.paths.database)
            self.assertFalse(any(empty_graph.values()))

            marker.write_bytes(b"invalid marker")
            args = ("review", "target", "set", task, "--kind", "git_snapshot")
            refused = execute(scripts / "taskgov.py", *args, "--json", expected_code=2)
            self.assertEqual([error["code"] for error in refused["errors"]], ["project_state_unreadable"])
            self.assertEqual(cli("task", "show", task), old_view)
            self.assertEqual((scope.paths.database.read_bytes(), row_counts(scope.paths.database)), (canonical, empty_graph))
            self.assertEqual(marker.read_bytes(), b"invalid marker")

            marker.write_bytes(accepted_mark)
            new = cli(*args)
            self.assertEqual((new["task"]["review_target_generation"], new["verification_route"]), (generation + 1, "runner_pass"))
            self.assertNotEqual(marker.read_bytes(), accepted_mark)
            self.assertTrue(prefix.with_suffix(f".{generation + 1}.dirty").is_file())
            self.assertEqual(row_counts(scope.paths.database)["verification_runner_attempts"], 1)
            current = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True, retain_read_connection=True)
            with closing(current.read_connection) as reader:
                result = read_verification_runner_generation_locked(
                    reader, project_id=project, task_id=task, target_generation=generation + 1)
                self.assertEqual((result["state"], result["observation"].outcome), ("terminal", "pass"))

    def test_graphless_restored_delegated_packet_never_proves_manual_capture(self):
        with self.prepared_case(0) as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            task, generation = offer["task_id"], offer["target_generation"]
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": offer}, env=worker_env)
            self.assertEqual((observed["runner"], observed["phase"]), ("pass", "ready"))
            self.check_graphless_preparation(repo, scripts, cli, task, generation, source="runner_observation",
                                             outcome="pass", reason="historical_runner_record_missing")

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_graphless_historical_attestation_cannot_disguise_closed_runner_fallback(self):
        with self.prepared_case(0, standard=True, prepare_offer=False,
                                verification=lambda _repo: {"windows_limits": None}) as case:
            repo, scripts, cli, execute, task = case
            helper = scripts / "review_handoff.py"
            prepare = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/fallback")
            target = execute(helper, *prepare, "--commit-message", "Verify the staged change",
                             "target", task, "--kind", "git_snapshot", emulate_legacy=True)
            self.assertEqual(target["source"]["verification_route"], "receipt_required")
            generation = target["source"]["review_target"]["generation"]
            handoff = execute(helper, *prepare, "receipt", task, "--result=pass", "--duration-ms=1",
                              "--scope-coverage=full", "--expected-target-generation=" + str(generation),
                              emulate_legacy=True)
            self.assertEqual(handoff["handoff"]["preparation"]["route"], "integrated")
            other_task = cli("task", "add", "--title", "Unrelated target with no history")["task"]["task_id"]
            self.check_graphless_preparation(repo, scripts, cli, task, generation, source="caller_attestation",
                                             outcome="blocked_prelaunch", reason="historical_runner_record_missing",
                                             other_task=other_task)
            self.check_unsettled_legacy_fallback_and_manual_recovery(repo, scripts, cli, execute, task)
        # The legacy observation above is not a current authenticated admission
        # basis. Reserve the T1 control from a genuine settled manual round.
        self.check_standard_successor_after_manual_commit_review(fallback=True, observe_effects=True)

    def check_unsettled_legacy_fallback_and_manual_recovery(self, repo, scripts, cli, execute, task):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        paths = canonical_state_paths(scripts.parent, repo=repo)
        cli("task", "edit", task, "--runner-plan-action", "replace", data={"version": 2, "steps": [{
            "step_id": "check", "mode": "script", "entrypoint": "check.py", "argv": [], "cwd": ".",
            "timeout_seconds": 20, "cpu_seconds": 10, "windows_limits": {"memory_mib": 192, "process_limit": 2},
            "output_byte_limit": 1048576,
        }]})
        (repo / "check.py").write_text("# Changed successor\nraise SystemExit(0)\n", encoding="utf-8")
        git(repo, "add", "check.py")
        helper = scripts / "review_handoff.py"
        parent_env = {**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": "call_before_runner_restore"}
        args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/successor",
                "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture", "--reviewer-effort", "high",
                "target", task, "--kind", "git_snapshot")
        def downstream():
            with closing(sqlite3.connect(paths.database)) as reader:
                return tuple(reader.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in
                             ("review_receipts", "review_collection_dispatches", "task_completion_cycles"))

        before = (row_counts(paths.database), downstream(), git(repo, "show-ref").stdout)
        refused = execute(helper, *args, env=parent_env, expected_code=1)
        self.assertEqual(refused["code"], "historical_runner_record_missing")
        self.assertIn("original attempt and its cleanup", refused["message"])
        self.assertIn("manual completion", refused["next_action"])
        self.assertEqual((row_counts(paths.database), downstream(), git(repo, "show-ref").stdout), before)

        cli("task", "edit", task, "--runner-plan-action", "detach")
        selected = cli("review", "target", "set", task, "--kind", "git_snapshot")
        self.assertEqual(selected["verification_route"], "receipt_required")
        subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True, timeout=10)
        cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
            "--scope-coverage", "full", "--expected-target-generation",
            str(selected["task"]["review_target_generation"]))
        for reviewer in ("historical-fallback-a", "historical-fallback-b"):
            cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent",
                "--verdict", "pass", "--summary", "Controlled review fixture",
                "--reviewer-class", "human", "--model-state", "not_applicable",
                "--skill-state", "not_applicable", "--context-relation", "external_context",
                "--review-profile", "general", "--review-lens", "correctness",
                "--review-method", "review_packet_inspection")
        git(repo, "commit", "--quiet", "-m", "Verify manual recovery after historical Runner loss")
        revision = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
        done = cli("task", "complete", task, "--verification-complete", "--review-complete",
                   "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
        self.assertEqual(done["task"]["status"], "done")
        self.assertEqual(row_counts(paths.database), before[0])
        self.assertEqual(downstream(), (before[1][0] + 2, before[1][1], before[1][2] + 1))

    def check_graphless_preparation(self, repo, scripts, cli, task, generation, *, source, outcome, reason, other_task=None):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool import delegated_runner_history
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state

        cli("task", "edit", task, "--runner-plan-action", "detach")
        head = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
        later = cli("review", "target", "set", task, "--kind", "git_commit", "--revision", head)
        self.assertEqual(later["task"]["review_target_generation"], generation + 1)

        scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True,
                                      retain_read_connection=True)
        paths = scope.paths
        operational_key = PARENT, task, generation
        intent = FinalizationRepository(paths.review_finalization_store(*operational_key)).read_observation()
        prep = PreparationRepository(paths.review_preparation_store(*operational_key)).read_current(observation=True)
        self.assertIsNone(prep.worker_attempt_id)
        raw = (repo / prep.packet_path).read_bytes()
        self.assertEqual(sha256(raw).hexdigest(), prep.packet_digest)
        self.assertEqual(json.loads(raw)["verification_evidence"]["source_kind"], source)
        key = scope.target.project.project_id, task, generation
        counts = row_counts(paths.database)
        with closing(scope.read_connection) as reader, closing(sqlite3.connect(":memory:")) as restored:
            def observe(connection):
                return observe_original_runner(connection, *key, finalization=intent, preparation=prep, repo=repo)

            before = observe(reader)
            self.assertEqual((before.state, before.reason, before.outcome), ("settled", "terminal", outcome))
            self.assertIsNotNone(before.attempt_id)
            reader.backup(restored)
            restored.row_factory = sqlite3.Row
            restored.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
            restored.execute("DELETE FROM criterion_evidence_links WHERE evidence_reference_id IN ("
                             "SELECT evidence_reference_id FROM evidence_references WHERE project_id=? AND task_id=? "
                             "AND target_generation=? AND source_kind='runner_observation')", key)
            restored.execute("DELETE FROM evidence_references WHERE project_id=? AND task_id=? "
                             "AND target_generation=? AND source_kind='runner_observation'", key)
            for table in reversed(tuple(counts)):
                restored.execute(f"DELETE FROM {table} WHERE project_id=? AND task_id=? AND target_generation=?", key)
            self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
            changes = restored.total_changes
            orphan = observe(restored)
            self.assertEqual((orphan.state, orphan.reason, orphan.attempt_id, orphan.outcome),
                             ("unresolved", reason, None, None))
            retained_packet = delegated_runner_history.read_bound_verification_packet(repo, prep)
            self.assertEqual(retained_packet["verification_evidence"]["source_kind"], source)
            self.assertTrue(restored.in_transaction)
            with patch.object(delegated_runner_history, "read_bound_verification_packet",
                              side_effect=AssertionError("native recheck must not reopen the old Packet")):
                self.assertEqual(observe_original_runner(restored, *key, finalization=intent, preparation=prep,
                    read_packet=lambda observed: retained_packet if observed == prep else None), orphan)
            self.assertEqual(restored.total_changes, changes)
            if other_task is not None:
                self.check_verification_survives_missing_manifest(restored, key, other_task)
        self.assertEqual(row_counts(paths.database), counts)

    def check_verification_survives_missing_manifest(self, restored, key, other_task):
        from task_governance_tool.delegated_runner_history import observe_original_runner, original_generations

        def remove_reference(kind):
            binding = (*key, kind)
            restored.execute("DELETE FROM criterion_evidence_links WHERE evidence_reference_id IN ("
                             "SELECT evidence_reference_id FROM evidence_references WHERE project_id=? AND task_id=? "
                             "AND target_generation=? AND source_kind=?)", binding)
            deleted = restored.execute("DELETE FROM evidence_references WHERE project_id=? AND task_id=? "
                                       "AND target_generation=? AND source_kind=?", binding)
            self.assertEqual(deleted.rowcount, 1)

        def assert_missing_capture():
            self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
            changes = restored.total_changes
            self.assertEqual(original_generations(restored, *key, key[2] + 1), (key[2], key[2] + 1))
            orphan = observe_original_runner(restored, *key)
            self.assertEqual((orphan.state, orphan.reason, orphan.attempt_id, orphan.outcome),
                             ("unresolved", "missing_capture", None, None))
            other = observe_original_runner(restored, key[0], other_task, key[2])
            self.assertEqual((other.state, other.reason), ("absent", "no_native_capture"))
            self.assertEqual(restored.total_changes, changes)

        remove_reference("artifact_manifest")
        restored.execute("DELETE FROM artifact_manifest_entries WHERE artifact_manifest_id IN ("
                         "SELECT artifact_manifest_id FROM artifact_manifests WHERE project_id=? AND task_id=? "
                         "AND target_generation=?)", key)
        deleted = restored.execute("DELETE FROM artifact_manifests WHERE project_id=? AND task_id=? AND target_generation=?", key)
        self.assertEqual(deleted.rowcount, 1)
        assert_missing_capture()

        restored.execute("SAVEPOINT receipt_only")
        remove_reference("verification_receipt")
        assert_missing_capture()
        restored.execute("ROLLBACK TO receipt_only")
        restored.execute("RELEASE receipt_only")

        deleted = restored.execute("DELETE FROM verification_receipts WHERE project_id=? AND task_id=? AND target_generation=?", key)
        self.assertEqual(deleted.rowcount, 1)
        assert_missing_capture()
        remove_reference("verification_receipt")
        self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(original_generations(restored, *key, key[2] + 1), (key[2] + 1,))
        gap = observe_original_runner(restored, *key)
        self.assertEqual((gap.state, gap.reason), ("absent", "no_native_capture"))

    def test_next_delegated_generation_after_ordinary_capture_of_an_unclaimed_offer(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_runner_history import observe_original_runner
        from task_governance_tool.delegated_verification_repository import DelegationRepository, Progress
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.verification_runner_repository import read_verification_runner_generation_locked

        with self.prepared_case(0, review=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, _, old, worker_env = case
            task = old["task_id"]
            base = git(repo, "rev-parse", "HEAD").stdout.strip()
            check = repo / "check.py"
            check.write_text("# Ordinary target\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            ordinary = execute(helper, "prepare-finalization", "--repo", str(repo), "--directory", "reviews/ordinary",
                               "--commit-message", "Verify the ordinary target", "target", task, "--kind", "git_snapshot")
            self.assertEqual(ordinary["source"]["review_target"]["generation"], old["target_generation"])
            self.assertEqual(ordinary["source"]["verification_route"], "runner_pass", ordinary)

            scope = resolve_project_state(
                skill_root=scripts.parent, repo=repo, operation_local=True, retain_read_connection=True)
            paths = scope.paths
            database = paths.database
            generation = old["target_generation"]
            project = scope.target.project.project_id
            operational_key = PARENT, task, generation
            offer_store = paths.delegated_verification_store(*operational_key)
            progress = DelegationRepository(offer_store).read()
            intent = FinalizationRepository(paths.review_finalization_store(*operational_key)).read()
            issued = PreparationRepository(paths.review_preparation_store(*operational_key)).read_current()
            self.assertEqual(progress.phase, "offered")
            self.assertIsNone(issued.worker_attempt_id)
            before = database.read_bytes(), offer_store.read_bytes()
            with closing(scope.read_connection) as connection:
                graph = read_verification_runner_generation_locked(
                    connection, project_id=project, task_id=task, target_generation=generation)
                attempt = graph["attempt"].verification_runner_attempt_id
                self.assertNotEqual(attempt, old["attempt_id"])
                for state in (progress, None):
                    with self.subTest(progress=state is not None):
                        original = observe_original_runner(connection, project, task, generation, progress=state,
                                                           finalization=intent, preparation=issued)
                        self.assertEqual((original.state, original.reason, original.attempt_id, original.outcome),
                                         ("settled", "terminal", attempt, "pass"))
                        self.assertEqual(original.origin_evidence, "bound_preparation")
                claimed = progress.advance("claim", DISPATCH)
                same_attempt = Progress(replace(progress.offer, attempt_id=attempt))
                wrong_binding = Progress(replace(progress.offer, project_path_hash="0" * 64))
                for phase in (claimed, claimed.advance("failed", "target_changed"), same_attempt, wrong_binding):
                    with self.subTest(phase=phase.phase, attempt=phase.offer.attempt_id):
                        self.assertEqual(observe_original_runner(
                            connection, project, task, generation, progress=phase,
                            finalization=intent, preparation=issued).state, "unresolved")
                for state in (progress, None):
                    self.assertEqual(observe_original_runner(
                        connection, project, task, generation, progress=state).state, "unresolved")
            self.assertEqual((database.read_bytes(), offer_store.read_bytes()), before)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip(), base)

            check.write_text("# Later delegated target\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            tree = git(repo, "write-tree").stdout.strip()
            subject = "Verify the later delegated target"
            directory = "reviews/later"
            prepare = ("prepare-finalization", "--repo", str(repo), "--directory", directory,
                       "--commit-message", subject, "delegate", task, "--launch-reviewers",
                       "--reviewer-model", "fixture", "--reviewer-effort", "high", "--auto-finalize")
            new = execute(helper, *prepare)
            self.assertEqual((new["status"], new["target_generation"]), ("offered", old["target_generation"] + 1))
            self.assertNotEqual(new["attempt_id"], old["attempt_id"])
            self.assertEqual(execute(helper, *prepare), new)
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": new, "review": True, "verdicts": ["pass", "pass"]}, env=worker_env)
            report, = observed["reports"]
            self.assertEqual((observed["runner"], observed["receipt"]), ("pass", RECEIPT), observed)
            self.assertEqual([event[0] for event in observed["host"]],
                             ["launch", "initial_turn", "launch", "initial_turn", "send", "receive"])
            self.assertEqual((report["status"], report["task_status"]), ("completed", "done"), report)
            self.assertEqual(report["target"]["target_generation"], new["target_generation"])
            self.assertEqual([row["path"] for row in report["originals"]],
                             [f"{directory}/review-{slot}.json" for slot in (1, 2)])
            self.assertEqual(len(set(report["registered_receipt_ids"])), 2)
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 2)
            self.assertFalse((repo / DIRECTORY / "packet.json").exists())
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip().decode("ascii"), report["commit_id"])
            self.assertEqual(git(repo, "rev-parse", "HEAD^").stdout.strip(), base)
            self.assertEqual(git(repo, "rev-parse", "HEAD^{tree}").stdout.strip(), tree)
            body = git(repo, "cat-file", "commit", "HEAD").stdout.split(b"\n\n", 1)[1]
            self.assertEqual(body, f"{subject}\n\nTask: {task}\n".encode("utf-8"))

    def test_standard_entry_distinguishes_reserved_name_from_changed_git_target(self):
        from dataclasses import replace

        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True) as case:
            repo, scripts, cli, execute, helper, old_args, old, worker_env = case
            task, generation = old["task_id"], old["target_generation"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            prior = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            skipped = paths.delegated_verification_store(PARENT, task, generation + 1)
            pending = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation + 2))
            original = prior.read()
            before = row_counts(paths.database)
            self.assertEqual(before["verification_runner_attempts"], 0)

            def entry_env(call):
                return {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call}

            def stage(contents):
                (repo / "check.py").write_text(contents, encoding="utf-8")
                git(repo, "add", "--", "check.py")

            def conflicting_spelling(directory):
                parent, leaf = directory.rsplit("/", 1)
                return f"{parent}/{leaf.upper()}" if os.name == "nt" else directory

            self.assertEqual(execute(helper, *old_args, env=entry_env(ENTRY_CALL + "_old_replay")), old)
            self.assertEqual(prior.read(), original)
            self.assertEqual(original.offer.directory, DIRECTORY)
            for selected in (generation, generation + 1):
                stage(f"# Explicit replacement target {selected}\nraise SystemExit(0)\n")
                fingerprint = "sha256:" + sha256(git(repo, "diff", "--cached", "--binary").stdout).hexdigest()
                target = cli("review", "target", "set", task, "--kind", "diff_fingerprint", "--revision", fingerprint)
                self.assertEqual(target["task"]["review_target_generation"], selected)
            self.assertFalse(skipped.exists())

            # A terminal Runner result can prove admission without opening review or finalization stages.
            runnable = "# Fresh delegated target\nraise SystemExit(7)\n"
            stage(runnable)
            prepare = ("--commit-message", "Verify the fresh target", "--reviewer-model", "fixture",
                       "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot")
            common = ("prepare-finalization", "--repo", str(repo), "--directory")
            self.assertFalse((repo / DIRECTORY).exists())
            refusal = execute(helper, *common, conflicting_spelling(DIRECTORY), *prepare, expected_code=1,
                              env=entry_env(ENTRY_CALL + "_reserved"))
            self.assertEqual(refusal["code"], "handoff_directory_reserved", refusal)
            self.assertIn("未使用の別の保存先名", refusal["message"])
            self.assertFalse(pending.path.exists())
            self.assertEqual((prior.read(), row_counts(paths.database)), (original, before))

            directory, call = "reviews/fresh", ENTRY_CALL + "_fresh"
            new = execute(helper, *common, directory, *prepare, env=entry_env(call))
            self.assertEqual((new["status"], new["target_generation"]), ("awaiting_host_hook", generation + 2))
            self.assertNotEqual(new["attempt_id"], old["attempt_id"])
            offered = pending.read()
            self.assertEqual(offered.offer.directory, directory)

            def intake():
                return execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": new, "probe_intake": True, "entry_call": call}, env=worker_env)

            # Model an old reservation restored after the new name was offered.
            backup = prior.path.with_suffix(".original")
            prior.path.rename(backup)
            try:
                prior.create_offer(replace(original.offer, directory=conflicting_spelling(directory)))
                restored = prior.read()
                stage("# Actual staged drift after reservation\nraise SystemExit(0)\n")
                changed = intake()
                self.assertEqual((changed["ack"]["reason"], changed["ack"]["parent_may_end"]), ("target_changed", False))
                self.assertNotIn("next_action", changed["ack"])
                self.assertEqual(changed["host"], [])
                self.assertEqual((prior.read(), pending.read(), row_counts(paths.database)), (restored, offered, before))
                stage(runnable)
                branch = git(repo, "symbolic-ref", "HEAD").stdout.strip().decode("utf-8")
                head = git(repo, "rev-parse", "HEAD").stdout
                index = git(repo, "write-tree").stdout
                git(repo, "switch", "-c", "same-head-and-index")
                try:
                    self.assertEqual((git(repo, "rev-parse", "HEAD").stdout, git(repo, "write-tree").stdout), (head, index))
                    changed = intake()
                    self.assertEqual((changed["ack"]["reason"], changed["ack"]["parent_may_end"]), ("target_changed", False))
                    self.assertNotIn("next_action", changed["ack"])
                    self.assertEqual(changed["host"], [])
                    self.assertEqual((prior.read(), pending.read(), row_counts(paths.database)), (restored, offered, before))
                finally:
                    git(repo, "symbolic-ref", "HEAD", branch)
                blocked = intake()
                self.assertEqual((blocked["ack"]["reason"], blocked["ack"]["parent_may_end"]),
                                 ("handoff_directory_reserved", False))
                self.assertEqual(blocked["ack"]["next_action"], refusal["message"])
                self.assertEqual(blocked["host"], [])
                self.assertFalse((repo / directory).exists())
                self.assertEqual((prior.read(), pending.read(), row_counts(paths.database)), (restored, offered, before))
            finally:
                backup.replace(prior.path)

            accepted = intake()
            self.assertEqual((accepted["ack"]["ok"], accepted["ack"]["parent_may_end"], accepted["ack"]["attempt_id"]),
                             (True, True, new["attempt_id"]), accepted)
            recorded = pending.read()
            self.assertEqual((recorded.offer, recorded.parent_turn, recorded.reason),
                             (offered.offer, DISPATCH, "verification_failed"))
            self.assertIsNotNone(recorded.binding)
            counts = row_counts(paths.database)
            self.assertEqual((counts["verification_runner_attempts"], counts["verification_runner_observations"]), (1, 1))
            self.assertEqual(prior.read(), original)
            self.assertFalse(skipped.exists())

    def test_worker_review_format_failure_returns_to_parent_with_valid_sibling_saved(self):
        self.check_case(0, review=True)

    def test_registered_worker_supplement_permits_only_the_matching_successor_history(self):
        for capture in (False, True):
            with self.subTest(later_registration=capture):
                self.check_successor_history(capture=capture)

    def check_successor_history(self, *, capture):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, _, execute, helper, args, offer, env = case
            task, generation = offer["task_id"], str(offer["target_generation"])
            fixture = Path(__file__).resolve()
            initial = execute(fixture, "--installed", str(scripts), str(repo), env=env,
                data=dict(offer=offer, review=True,
                          verdicts=["unrecognized", "unrecognized"] if capture
                          else ["oversized_finding", "changes_requested"]))
            self.assertEqual((initial["phase"], initial["receipt"]), ("received", RECEIPT))
            if not capture:
                self.assertEqual(initial["replay"]["review_issues"], [{"slot": 1, "reason": "capacity_exceeded"}])
            actor, sibling = [v for k, v in initial["host"] if k == "launch"]
            first, other = [v for k, v in initial["host"] if k == "initial_turn"]

            def hook(reviewer, turn, **options):
                return execute(fixture, "--continuation-hook", str(scripts), str(repo), env=env,
                               data=dict(task_id=task, actor=reviewer, reviewer_turn=turn, **options))

            def collect(reviewer, boundary, directory):
                selected = dict(action="supplement", session_id=reviewer, prior_receipt_id=None, reason="Complete review")
                handoff = execute(helper, "continue", "--repo", str(repo), "--task-id", task, "--target-generation",
                    generation, "--directory", directory, data=dict(version=1, reviewers=[selected]))["handoff"]
                self.assertEqual(hook(reviewer, boundary, arm=True)["status"], "armed")
                turn = str(uuid4())
                self.assertEqual(hook(reviewer, turn)["collected"], [1])
                return handoff, turn

            handoff, later = collect(actor, first, "reviews/supplement")
            sibling_history = [other]
            if capture:
                handoff, selected_turn = collect(sibling, other, "reviews/next-supplement")
                sibling_history.insert(0, selected_turn)
            call = "call_resume_supplement"
            parent = dict(env, CODEX_THREAD_ID=PARENT, CODEX_TOOL_CALL_ID=call)
            from task_governance_tool.review_finalization_repository import FinalizationRepository
            paths = canonical_state_paths(scripts.parent, repo=repo)
            journal = paths.review_finalization_store(PARENT, task, int(generation))
            if capture:
                execute(helper, "prepare-finalization", "--repo", str(repo), "resume", task, "--target-generation",
                        generation, "--continuation-id", handoff["continuation_id"], env=parent)
                registered = hook(actor, later, resume_call=call,
                                  reviewer_turns={actor: later, sibling: sibling_history[0]})["finalization"]
                self.assertEqual(len(registered["registered_receipt_ids"]), 2)
            else:
                # Native registration can precede the finalizer's acknowledgement.
                registered = execute(helper, "submit", "--repo", str(repo), "--packet", handoff["packet_path"],
                                     "--", *(row["result_path"] for row in handoff["review_requests"]), env=parent)
                self.assertEqual(len(registered["data"]["receipts"]), 2)
                self.assertEqual(FinalizationRepository(journal).read().registration, "not_started")
            original_journal = journal.read_bytes()
            (repo / "check.py").write_text("raise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            database = paths.database
            before = row_counts(database)
            parent["CODEX_TOOL_CALL_ID"] = SUCCESSOR_CALL
            fresh = ["reviews/next" if part == DIRECTORY else part for part in args]

            def probe(history, *, reserve=None, successor=None, code=0, probe_only=False):
                return execute(fixture, "--supplement-history", str(scripts), str(repo), expected_code=code,
                    env=parent if reserve else env, data=dict(turns={actor: history, sibling: sibling_history},
                                                             reserve=reserve, offer=successor, probe_only=probe_only))

            unrelated = str(uuid4())
            conflicts = ([unrelated, first],) if capture else ([unrelated, first], [first], [unrelated, later, first])
            for history in conflicts:
                self.assertEqual(probe(history, reserve=fresh, code=1)["code"], "review_target_mismatch")
            successor = probe([later, first], reserve=fresh)
            self.assertEqual(successor["status"], "awaiting_host_hook")
            for history in conflicts:
                refused = probe(history, successor=successor, probe_only=True)
                self.assertFalse(refused["ack"]["parent_may_end"])
                self.assertEqual(refused["effects"]["after_operation"]["calls"]["runner_create"], 0)
            self.assertEqual(row_counts(database), before)
            result = probe([later, first], successor=successor)
            self.assertEqual(result["replay"]["attempt_id"], successor["attempt_id"])
            self.assertEqual((result["runner"], result["runner_reason"]), ("fail", "step_nonzero"))
            counts = dict(runner_create=1, registration=0, git_publication=0, completion=0)
            counted = dict(calls=counts, returned=counts)
            self.assertEqual(result["effects"], dict(after_operation=counted, after_replay=counted))
            self.assertEqual(journal.read_bytes(), original_journal)
            self.assertEqual(row_counts(database)["verification_runner_attempts"],
                             before["verification_runner_attempts"] + 1)

    def test_interrupted_worker_initial_turn_can_arm_and_collect_its_supplement(self):
        self.check_worker_supplement("interrupted", "collection_unavailable")

    def test_malformed_worker_initial_answer_can_still_arm_and_collect_its_supplement(self):
        self.check_worker_supplement("unrecognized", "format_invalid")

    def test_recovered_interrupted_worker_can_arm_and_collect_its_supplement(self):
        self.check_worker_supplement("interrupted", "collection_unavailable", recovering=True)

    def test_recovered_malformed_worker_can_arm_and_collect_its_supplement(self):
        self.check_worker_supplement("unrecognized", "format_invalid", recovering=True)

    def check_worker_supplement(self, initial_verdict, reason, *, recovering=False):
        from tests.test_review_answer_tracking_installed import PUBLIC_COLLECTION, arrival
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, review=True, standard=recovering, auto_finalize=recovering) as (
                repo, scripts, cli, execute, helper, _, offer, env):
            task, generation = offer["task_id"], offer["target_generation"]
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": [initial_verdict, "pass"],
                      "recover_preparation": recovering}, env=env)
            state = observed if recovering else observed["replay"]
            self.assertEqual(state["review_issues"], [{"slot": 1, "reason": reason}])
            launches = [value for kind, value in observed["host"] if kind == "launch"]
            turns = [value for kind, value in observed["host"] if kind == "initial_turn"]
            self.assertEqual((len(launches), len(turns)), (2, 2))
            child, first = launches[0], turns[0]
            initial = repo / DIRECTORY / "review-1.json"
            sibling = repo / DIRECTORY / "review-2.json"
            sibling_bytes = sibling.read_bytes()
            paths = canonical_state_paths(scripts.parent, repo=repo)
            key = (PARENT, task, generation)
            journal = DelegationRepository(paths.delegated_verification_store(*key))
            original = journal.read_observation()
            active = journal
            if recovering:
                self.assertIsNone(original.preparation_id)
                active = DelegationRepository(paths.delegated_review_recovery_store(*key))
            progress = active.read_observation()
            collection = CollectionRepository(paths.review_answer_collection_store(*key, progress.preparation_id))
            originals = collection.read()
            if initial_verdict == "interrupted":
                self.assertIsNone(originals[0]["binding"])
            else:
                self.assertEqual(originals[0]["binding"]["reviewer_session_id"], child)
            self.assertEqual(originals[1]["binding"]["reviewer_session_id"], launches[1])
            self.assertFalse(initial.exists())

            def prepare_supplement(actor, target_generation=generation, *, expected_code=0):
                selection = {"version": 1, "reviewers": [{"action": "supplement", "session_id": actor,
                    "prior_receipt_id": None, "reason": "Complete the initial review"}]}
                return execute(helper, "continue", "--repo", str(repo), "--task-id", task,
                    "--target-generation", str(target_generation), "--directory", "reviews/supplement",
                    data=selection, expected_code=expected_code)

            def collect(actor, turn, status, action=None):
                row = {**arrival(1, status=status), "session": actor, "turn": turn}
                return execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo), data={"task_id": task,
                    "arrivals": [row], "action": action})

            if initial_verdict == "interrupted":
                unknown = prepare_supplement(str(uuid4()), expected_code=1)
                self.assertEqual(unknown["errors"][0]["code"], "review_continuation_unavailable", unknown)
                stale = prepare_supplement(child, generation + 1, expected_code=1)
                self.assertEqual(stale["errors"][0]["code"], "review_continuation_basis_changed", stale)
                self.assertFalse((repo / "reviews/supplement").exists())
                self.assertFalse(paths.review_continuation_store(*key).exists())

            result = prepare_supplement(child)
            request, = result["handoff"]["review_requests"]
            self.assertEqual(request["session_id"], child)
            self.assertFalse(collect(launches[1], turns[1], "completed", "arm")["response"]["ok"])
            prior_status = "interrupted" if initial_verdict == "interrupted" else "completed"
            armed = collect(child, first, prior_status, "arm")
            self.assertTrue(armed["response"]["ok"], armed)
            self.assertEqual(armed["reads"], [[child, 2]])
            self.assertEqual(collect(child, first, prior_status, "arm")["reads"], [])
            self.assertFalse(collect(child, first, prior_status)["response"]["ok"])
            recovered = collect(child, str(uuid4()), "completed")["response"]
            self.assertTrue(recovered["ok"], recovered)
            self.assertEqual(recovered["collected"], [1], recovered)
            self.assertEqual((repo / request["result_path"]).read_bytes(), arrival(1)["answer"].encode("utf-8"))
            self.assertFalse(initial.exists())
            self.assertEqual(sibling.read_bytes(), sibling_bytes)
            self.assertEqual(collection.read(), originals)
            self.assertEqual(journal.read_observation(), original)
            self.assertEqual(active.read_observation(), progress)
            self.assertEqual(cli("task", "show", task)["review_evidence"]["current_receipts"], [])

    def test_historical_slot_inspection_after_repair_has_zero_effects(self):
        from tests.test_m242_runner_service import git
        from task_governance_tool.delegated_review_history import observe_original_review_slots
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.sqlite_connection import connect_readonly
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.verification_runner_repository import original_binding_exists

        with self.prepared_case(0, review=True) as (repo, scripts, _, execute, _, _, offer, worker_env):
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": ["unrecognized", "changes_requested"]}, env=worker_env)
            self.assertEqual(observed["phase"], "received")
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            scope_key = PARENT, offer["task_id"], offer["target_generation"]
            journal_path = scope.paths.delegated_verification_store(*scope_key)
            progress = DelegationRepository(journal_path).read()
            launch_path = scope.paths.worker_review_launch_store(*scope_key, progress.preparation_id)
            collection_path = scope.paths.review_answer_collection_store(*scope_key, progress.preparation_id)
            check = repo / "check.py"
            check.write_text("# Corrected staged target\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")

            def metrics():
                with closing(connect_readonly(scope.paths.database)) as connection:
                    self.assertTrue(original_binding_exists(connection, progress.offer.handoff_basis()))
                    native = tuple(connection.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in (
                        "verification_runner_attempts", "review_collection_dispatches",
                        "review_collection_dispatch_entries", "review_collection_sources", "review_receipts",
                    ))
                with closing(connect_readonly(launch_path)) as connection:
                    events = dict(connection.execute("SELECT event,count(*) FROM events GROUP BY event"))
                original_names = sorted(path.name for path in (repo / DIRECTORY).iterdir())
                journals = tuple(path.read_bytes() for path in (journal_path, launch_path, collection_path))
                return native, events, original_names, journals

            before = metrics()
            self.assertEqual(before[0], (1, 0, 0, 0, 0))
            self.assertEqual((before[1]["thread_started"], before[1]["turn_started"]), (2, 2))
            self.assertEqual(before[2], ["packet.json", "review-2.json"])
            result = observe_original_review_slots(repo, scope, progress)
            self.assertEqual(result.state, "observed")
            self.assertTrue(all(slot.settled_answer for slot in result.slots))
            self.assertEqual([slot.verdict for slot in result.slots], [None, "changes_requested"])
            self.assertEqual(metrics(), before)

    def test_slot_notice_includes_the_saved_siblings_change_request(self):
        with self.prepared_case(0, review=True) as (repo, scripts, cli, execute, _, _, offer, worker_env):
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": ["unrecognized", "changes_requested"]}, env=worker_env)
            self.assertEqual(result["phase"], "received", result)
            self.assertEqual([event[0] for event in result["host"]].count("send"), 1)
            self.assertEqual(cli("task", "show", offer["task_id"])["review_evidence"]["current_receipts"], [])

    def check_finalization(self, verdicts, *, delivery_unknown=False, replay_answers=False,
                           interrupt_finalization_reads=False, before_intake=None, standard=False,
                           procedure=None, verification=None, paginated_entry=False,
                           observe_effects=False, receipt_pending=False, changed_successor=False):
        from tests.test_m242_runner_service import git
        with self.prepared_case(
            0, review=True, auto_finalize=True, standard=standard, procedure=procedure, verification=verification,
        ) as case:
            repo, scripts, cli, execute, helper, offer_args, offer, worker_env = case
            task = offer["task_id"]
            def revision(name):
                return git(repo, "rev-parse", name).stdout.decode("ascii").strip()
            base = revision("HEAD")
            staged = git(repo, "write-tree").stdout.decode("ascii").strip()
            if observe_effects:
                from tests.test_m242_runner_service import row_counts
                from task_governance_tool.state_resolver import canonical_state_paths
                paths = canonical_state_paths(scripts.parent, repo=repo)
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
                self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)
            plan_path = scripts.parent / "config" / "verification-runner.json"
            initial_plan_version = json.loads(plan_path.read_bytes())["version"]
            if before_intake is not None:
                before_intake(case)
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer":offer, "review":True, "verdicts":verdicts, "delivery_unknown":delivery_unknown,
                      "replay_answers":replay_answers, "interrupt_finalization_reads":interrupt_finalization_reads,
                      "paginated_entry":paginated_entry, "observe_effects":observe_effects,
                      "receipt_pending":receipt_pending}, env=worker_env)
            self.assertEqual((observed["runner"], observed["origin"]), ("pass", DISPATCH))
            if procedure:
                saved_plan = plan_path.read_bytes()
                saved_plan_time = plan_path.stat().st_mtime_ns
                entry, = json.loads(saved_plan)["entries"]
                self.assertEqual(entry["task_id"], task)
                self.assertEqual([step["entrypoint"] for step in entry["steps"]], ["check.py"])
                self.assertEqual(json.loads(saved_plan)["version"], initial_plan_version)
            self.assertEqual(observed["receipt"], None if delivery_unknown or receipt_pending else RECEIPT)
            events = observed["host"]
            expected = ["launch", "initial_turn", "launch", "initial_turn", "send"]
            if not delivery_unknown and not receipt_pending:
                expected.append("receive")
            self.assertEqual([event[0] for event in events], expected)
            report, = observed["reports"]
            replay = observed["replay"]
            self.assertEqual(replay["transport"], "unknown" if delivery_unknown else "accepted")
            self.assertEqual(replay["acknowledged_turn"], observed["receipt"])
            self.assertEqual(report["target"]["target_generation"], offer["target_generation"])
            self.assertEqual(report["target"]["target_base_revision"], base)
            self.assertEqual(len(set(report["registered_receipt_ids"])), 2)
            reviews = report["reviews"]["current_receipts"]
            self.assertEqual({row["reviewer_key"] for row in reviews}, {identity for name, identity in events if name == "launch"})
            self.assertCountEqual([row["verdict"] for row in reviews], verdicts)
            self.assertEqual([row["review"]["verdict"] for row in report["originals"]], list(verdicts))
            self.assertEqual(report["stages"]["registration"], "succeeded")
            task_view = cli("task", "show", task)
            self.assertEqual(task_view["task"]["status"], report["task_status"])
            self.assertEqual(task_view["review_evidence"]["counts"]["receipts_current_generation"], 2)
            if observe_effects:
                expected_effects = dict(runner_create=1, registration=1,
                    git_publication=int(all(v == "pass" for v in verdicts)),
                    completion=int(all(v == "pass" for v in verdicts)))
                counted = {"calls": expected_effects, "returned": expected_effects}
                self.assertEqual(observed["effects"], {"after_operation": counted, "after_replay": counted})
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
                self.assertEqual(task_view["completion_history"]["total"], expected_effects["completion"])
            if all(verdict == "pass" for verdict in verdicts):
                self.assertEqual((report["status"], report["task_status"], report["commit_observation"]),
                                 ("completed", "done", "published"))
                self.assertEqual(set(report["stages"].values()), {"succeeded"})
                self.assertEqual(revision("HEAD"), report["commit_id"])
                self.assertEqual(revision("HEAD^"), base)
                self.assertEqual(revision("HEAD^{tree}"), staged)
                body = git(repo, "cat-file", "commit", "HEAD").stdout.split(b"\n\n", 1)[1]
                self.assertEqual(body, f"{COMMIT_SUBJECT}\n\nTask: {task}\n".encode("utf-8"))
                if standard and not delivery_unknown:
                    offered_again = execute(helper, *offer_args)
                    self.assertEqual(offered_again, offer, "the same shell entry must select its original attempt after done")
                    replayed_entry = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                        data={"offer": offered_again, "review": True, "probe_intake": True,
                              "paginated_entry": paginated_entry, "observe_effects": observe_effects}, env=worker_env)
                    self.assertEqual(replayed_entry["host"], [])
                    if observe_effects:
                        zero = dict.fromkeys(expected_effects, 0)
                        self.assertEqual(replayed_entry["effects"], {
                            "after_operation": {"calls": zero, "returned": zero}, "after_replay": None})
                    acknowledged = replayed_entry["ack"]
                    self.assertIs(acknowledged["parent_may_end"], False)
                    self.assertEqual(acknowledged["acknowledged_turn"], RECEIPT)
                    self.assertEqual(acknowledged["finalization"]["commit_id"], report["commit_id"])
                    self.assertEqual(cli("task", "show", task)["review_evidence"]["counts"]["receipts_current_generation"], 2)
                    self.assertEqual(revision("HEAD"), report["commit_id"])
                    if procedure:
                        self.assertEqual(plan_path.read_bytes(), saved_plan)
                        self.assertEqual(plan_path.stat().st_mtime_ns, saved_plan_time)
            else:
                self.assertEqual((report["status"], report["stages"]["commit"], report["stages"]["completion"]),
                                 ("attention_required", "not_started", "not_started"))
                self.assertNotEqual(report["task_status"], "done")
                self.assertEqual(revision("HEAD"), base)
                self.assertEqual([row["severity"] for row in report["registered_findings"]], ["medium"])
            self.assertEqual(replay["finalization"]["registered_receipt_ids"], report["registered_receipt_ids"])
            self.assertEqual(replay["finalization"]["commit_id"], report["commit_id"])
            if changed_successor:
                from task_governance_tool.delegated_verification_repository import DelegationRepository
                self.assertTrue(standard and observe_effects and receipt_pending)
                self.assertEqual(observed["phase"], "sent")
                prior = paths.delegated_verification_store(PARENT, task, offer["target_generation"])
                original = prior.read_bytes()
                launches = [value for kind, value in events if kind == "launch"]
                turns = [value for kind, value in events if kind == "initial_turn"]
                historical = {"project_path_hash": DelegationRepository(prior).read().offer.project_path_hash,
                              "turns": dict(zip(launches, turns, strict=True))}
                original_stage = (repo / "check.py").read_bytes()
                (repo / "check.py").write_text("# Changed work after the repair notice\nraise SystemExit(17)\n", encoding="utf-8")
                git(repo, "add", "--", "check.py")
                args = list(offer_args)
                args[args.index("--directory") + 1] = "reviews/changed"
                successor = execute(helper, *args, env={**worker_env, "CODEX_THREAD_ID": PARENT,
                                                       "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL})
                self.assertEqual(successor["target_generation"], offer["target_generation"] + 1)
                self.assertNotEqual(successor["attempt_id"], offer["attempt_id"])
                next_result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                    data={"offer": successor, "entry_call": SUCCESSOR_CALL, "intake_turn": SUCCESSOR_TURN,
                          "observe_effects": True, "historical_review_assignments": historical}, env=worker_env)
                expected_next = dict(runner_create=1, registration=0, git_publication=0, completion=0)
                counted = {"calls": expected_next, "returned": expected_next}
                self.assertEqual(next_result["effects"], {"after_operation": counted, "after_replay": counted})
                self.assertEqual((next_result["runner"], next_result["runner_reason"]), ("fail", "step_nonzero"))
                self.assertFalse(any(kind == "launch" for kind, _ in next_result["host"]))
                self.assertEqual({actor for kind, actor in next_result["host"] if kind == "observe_initial_turn"},
                                 set(historical["turns"]))
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 2)
                self.assertEqual(prior.read_bytes(), original, "the old unreceived notice must remain unchanged")
                self.assertEqual(revision("HEAD"), base)
                with closing(sqlite3.connect(paths.database)) as connection:
                    self.assertCountEqual([row[0] for row in connection.execute("SELECT review_receipt_id FROM review_receipts")],
                                          report["registered_receipt_ids"])
                (repo / "check.py").write_bytes(original_stage)
                git(repo, "add", "--", "check.py")
                before_replay = row_counts(paths.database)
                reserved = execute(helper, *offer_args, expected_code=1,
                    env={**worker_env, "CODEX_THREAD_ID": PARENT,
                         "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL + "_original"})
                self.assertEqual(reserved["code"], "handoff_directory_reserved")
                self.assertEqual(row_counts(paths.database), before_replay)
                self.assertEqual(prior.read_bytes(), original)
                # Re-present the saved authenticated intake, rather than
                # executing another shell reservation for its old directory.
                represented = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                    data={"offer": offer, "probe_intake": True, "observe_effects": True,
                          "historical_review_assignments": historical, "consumed_entry_replay": True}, env=worker_env)
                zero = dict.fromkeys(expected_next, 0)
                self.assertEqual(represented["effects"]["after_operation"], {"calls": zero, "returned": zero})
                reply = represented["ack"]
                self.assertEqual((reply["attempt_id"], reply["target_generation"], reply["parent_may_end"]),
                                 (offer["attempt_id"], offer["target_generation"], False))
                self.assertIsNone(reply["acknowledged_turn"])
                self.assertEqual(represented["host"].count(["consumed_hook", None]), 1)
                self.assertEqual(reply["finalization"]["registered_receipt_ids"], report["registered_receipt_ids"])
                self.assertEqual(reply["finalization"]["observed_registered_receipt_ids"], report["registered_receipt_ids"])
                self.assertFalse(any(kind in ("launch", "initial_turn", "send") for kind, _ in represented["host"]))
                self.assertEqual(row_counts(paths.database), before_replay)
                self.assertEqual(prior.read_bytes(), original)

    @unittest.skipUnless(sys.platform == "win32", "Observe the actual Windows process-creation boundary")
    def test_standard_pipeline_counts_success_and_completed_replay(self):
        self.check_finalization(("pass", "pass"), standard=True, procedure="add", observe_effects=True)

    @unittest.skipUnless(sys.platform == "win32", "Observe the actual Windows process-creation boundary")
    def test_self_host_verifies_and_publishes_candidate_without_replacing_running_package(self):
        """Keep CLI, MCP and DB on the deployed version while the index contains a different package."""
        from tests.test_m242_runner_service import git

        module = "scripts/task_governance_tool/__init__.py"
        manifest = "release-manifest.json"
        deployed = {}
        staged = {}

        def stage_candidate(repo):
            package = repo / "task-governance-tool"
            for name in (module, manifest):
                deployed[name] = (package / name).read_bytes()
            candidate = deployed[module] + b"\nCANDIDATE_ONLY = True\n"
            release = json.loads(deployed[manifest])
            release["core_files"][module] = "sha256:" + sha256(candidate).hexdigest()
            # Write only to Git's object store and index in this disposable repository.
            for name, body in ((module, candidate), (manifest, json.dumps(release).encode())):
                source = repo.parent / "candidate-blob"
                source.write_bytes(body)
                oid = git(repo, "hash-object", "-w", "--no-filters", str(source)).stdout.decode().strip()
                path = f"task-governance-tool/{name}"
                git(repo, "update-index", "--cacheinfo", f"100644,{oid},{path}")
                staged[path] = oid
            check = repo / "candidate_check.py"
            check.write_text(
                "import hashlib, json, sys\n"
                "from pathlib import Path\n"
                "package = Path(__file__).resolve().parent / 'task-governance-tool'\n"
                "sys.path.insert(0, str(package / 'scripts'))\n"
                "import task_governance_tool as candidate\n"
                f"module = package / {module!r}\n"
                "assert Path(candidate.__file__).resolve() == module and candidate.CANDIDATE_ONLY\n"
                f"core = json.loads((package / {manifest!r}).read_bytes())['core_files']\n"
                f"assert core[{module!r}] == 'sha256:' + hashlib.sha256(module.read_bytes()).hexdigest()\n",
                encoding="utf-8",
            )
            git(repo, "add", "--", check.name)
            return {"entrypoint": check.name}

        with self.prepared_case(0, standard=True, auto_finalize=True, procedure="add",
                                self_host=True, verification=stage_candidate) as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            tree = git(repo, "write-tree").stdout
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": ["pass", "pass"],
                      "observe_effects": True, "expected_review_objects": staged}, env=worker_env)
            self.assertEqual((result["runner"], result["receipt"]), ("pass", RECEIPT))
            self.assertEqual([kind for kind, _ in result["host"]],
                             ["launch", "initial_turn", "launch", "initial_turn", "send", "receive"])
            counts = dict(runner_create=1, registration=1, git_publication=1, completion=1)
            for phase in ("after_operation", "after_replay"):
                self.assertEqual(result["effects"][phase], {"calls": counts, "returned": counts})
            report, = result["reports"]
            self.assertEqual((report["status"], report["task_status"]), ("completed", "done"))
            self.assertEqual(git(repo, "rev-parse", "HEAD^{tree}").stdout, tree)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.decode().strip(), report["commit_id"])
            for name, original in deployed.items():
                self.assertEqual((scripts.parent / name).read_bytes(), original)
            state = cli("task", "show", offer["task_id"])
            self.assertEqual(state["task"]["completion_commit_hash"], report["commit_id"])
            self.assertEqual(state["review_evidence"]["counts"]["receipts_current_generation"], 2)

    @unittest.skipUnless(sys.platform == "win32", "Observe the actual Windows process-creation boundary")
    def test_standard_pipeline_counts_changed_target_after_unreceived_repair(self):
        self.check_finalization(("changes_requested", "unable_to_review"), standard=True,
            observe_effects=True, receipt_pending=True, changed_successor=True)

    @unittest.skipUnless(sys.platform == "win32", "Observe the actual Windows process-creation boundary")
    def test_standard_pipeline_counts_failure_without_review_or_publication(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(17, standard=True) as case:
            repo, scripts, cli, execute, helper, args, offer, worker_env = case
            paths = canonical_state_paths(scripts.parent, repo=repo)
            before = git(repo, "show-ref", "--head").stdout
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "observe_effects": True}, env=worker_env)
            expected = dict(runner_create=1, registration=0, git_publication=0, completion=0)
            counted = {"calls": expected, "returned": expected}
            self.assertEqual(result["effects"], {"after_operation": counted, "after_replay": counted})
            self.assertEqual((result["runner"], result["runner_reason"]), ("fail", "step_nonzero"))
            self.assertEqual([kind for kind, _ in result["host"]], ["prepare", "send", "receive"])
            self.assertEqual(result["issued"], [])
            # A fresh directory is a new request, distinct from the replay counted above.
            # The current entry still requires changed material after a settled nonzero exit.
            retry = list(args)
            retry[retry.index("--directory") + 1] = "reviews/retry"
            parent = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            denied = execute(helper, *retry, env=parent, expected_code=1)
            self.assertEqual(denied["code"], "review_target_mismatch", denied)
            self.assertFalse(paths.delegated_verification_store(
                PARENT, offer["task_id"], offer["target_generation"] + 1).exists())
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
            state = cli("task", "show", offer["task_id"])
            self.assertEqual(state["completion_history"]["total"], 0)
            self.assertEqual(state["review_evidence"]["counts"]["receipts_current_generation"], 0)
            self.assertEqual(git(repo, "show-ref", "--head").stdout, before)

    @unittest.skipUnless(sys.platform == "win32", "Observe the actual Windows process-creation boundary")
    def test_standard_pipeline_rechecks_saved_sibling_at_reservation_and_t1(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.review_answer_collection_repository import CollectionRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True) as case:
            repo, scripts, _, execute, helper, args, offer, worker_env = case
            paths = canonical_state_paths(scripts.parent, repo=repo)
            initial = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": ["pass", "changes_requested"],
                      "incomplete_readback": True, "observe_effects": True}, env=worker_env)
            self.assertEqual(initial["replay"]["review_issues"], [{"slot": 1, "reason": "collection_unavailable"}])
            task, generation = offer["task_id"], offer["target_generation"]
            journal = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            progress = journal.read()
            self.assertEqual((progress.phase, progress.review_results), ("received", ("collection_unavailable", "ok")))
            collection = CollectionRepository(paths.review_answer_collection_store(PARENT, task, generation,
                                                                                   progress.preparation_id))
            self.assertEqual([r["attempts"][0]["publication"]["state"] for r in collection.read()], ["saved", "saved"])
            launches = [value for kind, value in initial["host"] if kind == "launch"]
            turns = [value for kind, value in initial["host"] if kind == "initial_turn"]
            self.assertEqual((len(launches), len(turns)), (2, 2))
            historical = {"project_path_hash": progress.offer.project_path_hash, "turns": dict(zip(launches, turns, strict=True))}
            victim = repo / progress.offer.directory / "review-2.json"
            backup = victim.with_name("retained-original")
            self.assertTrue(victim.resolve().is_relative_to(repo.resolve()))
            original = victim.read_bytes()
            old_journal = journal.path.read_bytes()
            (repo / "check.py").write_text("# Different work after an incomplete batch\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            arguments = list(args)
            arguments[arguments.index("--directory") + 1] = "reviews/next"
            parent_env = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            pending = paths.delegated_verification_store(PARENT, task, generation + 1)
            counts = row_counts(paths.database)

            @contextmanager
            def changed_original(kind):
                victim.rename(backup)
                try:
                    if kind == "replacement":
                        changed = original.replace(b": ", b":\t", 1)
                        self.assertNotEqual(changed, original)
                        self.assertEqual(json.loads(changed), json.loads(original))
                        victim.write_bytes(changed)
                    yield
                finally:
                    if victim.exists():
                        victim.unlink()
                    backup.rename(victim)

            for kind in ("missing", "replacement"):
                with self.subTest(entry="reservation", original=kind), changed_original(kind):
                    refused = execute(helper, *arguments, env=parent_env, expected_code=1)
                    self.assertFalse(pending.exists())
                    self.assertEqual(row_counts(paths.database), counts)
                    # A failed physical open is an unavailable read in the
                    # existing public wrapper; a decoded digest conflict is distinct.
                    self.assertEqual(refused["code"], "handoff_io_or_input_failed" if kind == "missing"
                                     else "review_target_mismatch")
            successor = execute(helper, *arguments, env=parent_env)
            self.assertEqual(successor["target_generation"], generation + 1)
            zero = dict.fromkeys(("runner_create", "registration", "git_publication", "completion"), 0)
            request = {"offer": successor, "probe_intake": True, "entry_call": SUCCESSOR_CALL,
                       "intake_turn": SUCCESSOR_TURN, "historical_review_assignments": historical, "observe_effects": True}
            for kind in ("missing", "replacement"):
                with self.subTest(entry="authenticated_t1", original=kind), changed_original(kind):
                    refused = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                                      data=request, env=worker_env)
                    self.assertEqual(refused["effects"]["after_operation"], {"calls": zero, "returned": zero})
                    self.assertEqual(row_counts(paths.database), counts)
                    self.assertEqual((refused["ack"]["reason"], refused["ack"]["parent_may_end"]),
                                     ("runner_unavailable" if kind == "missing" else "handoff_unavailable", False))
            allowed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), data=request, env=worker_env)
            one = {**zero, "runner_create": 1}
            self.assertTrue(allowed["ack"]["parent_may_end"])
            self.assertEqual(allowed["effects"]["after_operation"], {"calls": one, "returned": one})
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], counts["verification_runner_attempts"] + 1)
            self.assertEqual((journal.path.read_bytes(), victim.read_bytes()), (old_journal, original))

    def test_worker_finishes_two_passing_reviews_and_notifies_the_same_parent(self):
        self.check_finalization(("pass", "pass"), standard=True, paginated_entry=True)

    def test_public_resume_recovers_only_unissued_preparation_from_the_saved_packet(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as (repo, scripts, cli, execute, _, _, offer, worker_env):
            base = git(repo, "rev-parse", "HEAD").stdout
            staged = git(repo, "write-tree").stdout
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "recover_preparation": True, "review": True, "verdicts": ["pass", "pass"]},
                env=worker_env)
            self.assertEqual([event[0] for event in result["host"]], ["prepare", "send", "receive", "launch",
                "initial_turn", "launch", "initial_turn", "send", "receive"])
            report = result["report"]
            self.assertEqual((report["status"], report["task_status"]), ("completed", "done"), report)
            self.assertEqual(set(report["stages"].values()), {"succeeded"}, report)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.strip().decode(), report["commit_id"])
            self.assertEqual(git(repo, "rev-parse", "HEAD^").stdout, base)
            self.assertEqual(git(repo, "rev-parse", "HEAD^{tree}").stdout, staged)
            task = cli("task", "show", offer["task_id"])
            self.assertEqual(task["task"]["status"], "done")
            self.assertEqual(len(task["review_evidence"]["current_receipts"]), 2)
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def test_recovered_delegation_resumes_busy_registration_asynchronously(self):
        self.check_busy_registration("busy_registration")

    def test_recovered_delegation_resumes_after_interrupted_registration_tail(self):
        self.check_busy_registration("interrupted_tail")

    def check_busy_registration(self, scenario):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths
        with self.prepared_case(0, standard=True, auto_finalize=True) as (repo, scripts, cli, execute, _, _, offer, env):
            base = git(repo, "rev-parse", "HEAD").stdout
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "recover_preparation": scenario, "review": True,
                      "verdicts": ["pass", "pass"]}, env=env)
            print("Isolated registration recovery", result["metrics"], file=sys.stderr)
            self.assertEqual(result["report"]["task_status"], "done")
            self.assertEqual(len(set(result["report"]["registered_receipt_ids"])), 2)
            self.assertEqual(git(repo, "rev-parse", "HEAD^").stdout, base)
            self.assertEqual([name for name, _ in result["host"]].count("launch"), 2)
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def test_original_manual_recovery_keeps_parent_managed_handoff(self):
        with self.prepared_case(0) as (repo, scripts, cli, execute, _, _, offer, worker_env):
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "recover_preparation": True}, env=worker_env)
            self.assertEqual([kind for kind, _ in observed["host"]], ["prepare", "send", "receive"])
            self.assertEqual(observed["handoff"]["packet_path"], DIRECTORY + "/packet.json")
            task = cli("task", "show", offer["task_id"])
            self.assertEqual((task["task"]["status"], task["review_evidence"]["current_receipts"]), ("in_progress", []))

    def check_successor_after_pending_failure_notice(self, *, parent_recovery, remove_initial_records=False):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0 if parent_recovery else 2, standard=not parent_recovery) as case:
            repo, scripts, cli, execute, helper, _, offer, worker_env = case
            task, generation = offer["task_id"], offer["target_generation"]
            fixture = Path(__file__).resolve()
            result = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "receipt_pending": True, "recover_preparation": parent_recovery})
            paths = canonical_state_paths(scripts.parent, repo=repo)
            old = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            before = old.read()
            self.assertEqual((before.phase, before.transport, before.receipt), ("sent", "accepted", None))
            self.assertEqual(before.reason, "handoff_unavailable" if parent_recovery else "verification_failed")
            self.assertEqual([event for event in result["host"] if event[0] != "prepare"],
                             [["send", before.offer.notification_id]])
            if parent_recovery:
                from tests.test_review_answer_tracking_installed import PUBLIC_COLLECTION, arrival

                handoff = result["handoff"]
                collected = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PUBLIC_COLLECTION,
                     str(scripts), str(repo)], cwd=repo, env={**worker_env, "CODEX_THREAD_ID": PARENT},
                     input=json.dumps({"task_id": task, "arrivals": [arrival(1, "changes_requested"), arrival(2)]}).encode(),
                     capture_output=True, timeout=45)
                self.assertEqual(collected.returncode, 0, collected.stderr.decode(errors="replace"))
                self.assertEqual(json.loads(collected.stdout)["response"]["collected"], [1, 2], collected.stdout)
                originals = [row["result_path"] for row in handoff["review_requests"]]
                registered = execute(helper, "submit", "--repo", str(repo), "--packet", handoff["packet_path"], "--", *originals)
                self.assertEqual(len(registered["data"]["receipts"]), 2, registered)
                originals = {path: (repo / path).read_bytes() for path in originals}
            else:
                self.assertEqual(result["runner"], "fail")
                originals = {}
            counts = row_counts(paths.database)
            self.assertEqual((counts["verification_runner_attempts"], counts["verification_runner_observations"]), (1, 1))
            original_journal = old.path.read_bytes()
            head = git(repo, "rev-parse", "HEAD").stdout
            (repo / "check.py").write_text("# Changed verification target\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/successor",
                    "--commit-message", "Check the changed target", "--reviewer-model", "fixture", "--reviewer-effort", "high",
                    "target", task, "--kind", "git_snapshot")
            shell_env = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            if remove_initial_records:
                from task_governance_tool.delegated_registration_history import observe_original_registrations
                from task_governance_tool.state_resolver import resolve_project_state
                from task_governance_tool.storage import connect_initialized_readonly

                for path in (paths.review_preparation_store(PARENT, task, generation),
                             paths.review_finalization_store(PARENT, task, generation)):
                    self.assertTrue(path.is_file())
                    path.rename(repo / "reviews" / ("isolated-" + path.name))
                    self.assertFalse(path.exists())
                receipts = {item["receipt"]["review_receipt_id"] for item in registered["data"]["receipts"]}
                scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
                effect_paths = tuple(sorted(paths.review_effects_root.iterdir()))
                with closing(connect_initialized_readonly(scope.target, operation_local=True)) as con:
                    observation = observe_original_registrations(con, scope.target.project.project_id, task, generation,
                        preparation_id=handoff["preparation"]["preparation_id"])
                self.assertIn(observation.state, {"unavailable", "unresolved"}, observation)
                self.assertEqual(set(observation.native_receipt_ids), receipts)
                self.assertNotIn("recorded", {row.state for row in observation.rounds})
                check = execute(helper, "finalize", "--repo", str(repo), "--task-id", task,
                                "--target-generation", str(generation), "--check", expected_code=1)
                self.assertEqual((check["status"], check["code"]), ("unavailable", "finalization_not_prepared"), check)
                self.assertEqual(tuple(sorted(paths.review_effects_root.iterdir())), effect_paths)
                denied = execute(helper, *args, env=shell_env, emulate_legacy=False, expected_code=1)
                self.assertEqual(denied["code"], "review_target_mismatch", denied)
                self.assertFalse(paths.delegated_verification_store(PARENT, task, generation + 1).exists())
                self.assertEqual(row_counts(paths.database), counts)
                return
            successor = execute(helper, *args, env=shell_env, emulate_legacy=False)
            self.assertEqual((successor["status"], successor["target_generation"], successor["parent_may_end"]),
                             ("awaiting_host_hook", generation + 1, False))
            repeat_env = {**shell_env, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL + "_repeat"}
            self.assertEqual(execute(helper, *args, env=repeat_env, emulate_legacy=False), successor)
            self.assertEqual(row_counts(paths.database), counts)
            result = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "receipt_pending": True, "intake_turn": SUCCESSOR_TURN,
                      "entry_call": SUCCESSOR_CALL})
            self.assertTrue(result["ack"]["parent_may_end"], result)
            self.assertEqual((result["runner"], result["origin"]), ("fail", SUCCESSOR_TURN))
            self.assertNotEqual(result["ack"]["attempt_id"], offer["attempt_id"])
            sends = [value for kind, value in result["host"] if kind == "send"]
            self.assertEqual(len(sends), 1, result)
            self.assertNotIn(before.offer.notification_id, sends)
            counts = row_counts(paths.database)
            self.assertEqual((counts["verification_runner_attempts"], counts["verification_runner_observations"]), (2, 2))
            self.assertEqual(old.path.read_bytes(), original_journal)
            self.assertEqual({path: (repo / path).read_bytes() for path in originals}, originals)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            current = cli("task", "show", task)
            self.assertEqual((current["task"]["status"], current["review_evidence"]["current_receipts"]), ("in_progress", []))

    def test_standard_hook_accepts_change_after_unacknowledged_verification_failure(self):
        self.check_successor_after_pending_failure_notice(parent_recovery=False)

    def test_standard_reopen_accepts_a_change_after_an_unacknowledged_completed_publication(self):
        self.check_standard_reopen_after_publication()

    def test_standard_reopen_accepts_a_change_after_unacknowledged_automatic_recovery(self):
        self.check_standard_reopen_after_publication(recovered=True)

    def test_standard_reopen_accepts_a_change_under_a_new_owner(self):
        self.check_standard_reopen_after_publication(recovered=True, reopen_parent="e7c821b9-b10b-4bdf-a8bb-602760b2430f")

    def test_standard_successor_uses_an_unreceived_recovered_repair_notice(self):
        self.check_standard_successor_after_recovered_notice()

    def test_standard_successor_preserves_a_settled_unanswered_recovery_slot(self):
        self.check_standard_successor_after_recovered_notice(attention=True)

    def test_standard_successor_after_a_manually_completed_repair_with_old_notice_unreceived(self):
        self.check_standard_successor_after_a_manually_completed_correction(verification_failed=False)

    def test_standard_successor_after_a_manually_completed_verification_failure_with_old_notice_unreceived(self):
        self.check_standard_successor_after_a_manually_completed_correction(verification_failed=True)

    def check_standard_successor_after_a_manually_completed_correction(self, *, verification_failed):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(2 if verification_failed else 0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, _, initial, worker_env = case
            fixture = Path(__file__).resolve()
            task, generation = initial["task_id"], initial["target_generation"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan_entry, = json.loads((scripts.parent / "config/verification-runner.json").read_bytes())["entries"]
            options = ({"receipt_pending": True} if verification_failed else
                       {"review": True, "verdicts": ["changes_requested", "pass"], "delivery_unknown": True})
            first = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env, data={"offer": initial, **options})
            journal = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            notice = journal.read()
            notice_bytes = journal.path.read_bytes()
            reviewers = [actor for action, actor in first["host"] if action == "launch"]
            turns = [turn for action, turn in first["host"] if action == "initial_turn"]
            self.assertEqual((notice.phase, notice.receipt), ("sent", None))
            if verification_failed:
                self.assertEqual((first["runner"], notice.reason, notice.transport), ("fail", "verification_failed", "accepted"))
                self.assertFalse(reviewers or turns)
                history = None
                finding = None
            else:
                self.assertEqual(notice.transport, "unknown")
                report, = first["reports"]
                finding, = report["registered_findings"]
                self.assertEqual(notice.notice_repair_receipt_ids, tuple(report["registered_receipt_ids"]))
                self.assertEqual(len(notice.notice_repair_receipt_ids), 2)
                self.assertEqual((len(reviewers), len(turns)), (2, 2))
                history = {"project_path_hash": notice.offer.project_path_hash,
                           "turns": dict(zip(reviewers, turns, strict=True))}

            (repo / "check.py").write_text("# Correct the reported finding\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            arguments = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/after-manual-repair",
                         "--commit-message", "Verify the new work", "--reviewer-model", "fixture", "--reviewer-effort",
                         "high", "target", task, "--kind", "git_snapshot")
            shell = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            initial_counts = row_counts(paths.database)
            if not verification_failed:
                denied = execute(helper, *arguments, env=shell, expected_code=1)
                self.assertEqual(denied["code"], "reconciliation_required", denied)
                self.assertIn("original operation", denied["next_action"])
                self.assertEqual(row_counts(paths.database), initial_counts)
                self.assertFalse(paths.delegated_verification_store(PARENT, task, generation + 1).exists())

            cli("task", "edit", task, "--runner-plan-action", "detach")
            git(repo, "commit", "--quiet", "-m", "Correct the first review finding")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            target = cli("review", "target", "set", task, "--kind", "git_commit", "--revision", revision)
            corrected_generation = target["task"]["review_target_generation"]
            self.assertGreater(corrected_generation, generation)
            self.assertEqual(target["verification_route"], "receipt_required")
            subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True)
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1", "--scope-coverage", "full",
                "--expected-target-generation", str(corrected_generation))
            for reviewer in ("Manual reviewer A", "Manual reviewer B"):
                cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent", "--verdict", "pass",
                    "--summary", "Validated the manual correction", "--reviewer-class", "human", "--model-state", "not_applicable",
                    "--skill-state", "not_applicable", "--context-relation", "external_context", "--review-profile", "general",
                    "--review-lens", "correctness", "--review-method", "review_packet_inspection")
            if finding is not None:
                cli("review", "finding", "resolve", finding["review_finding_id"], "--resolution", "Verified the corrected check")
            done = cli("task", "complete", task, "--verification-complete", "--review-complete", "--completion-evidence-kind",
                       "git_commit", "--completion-revision", revision)
            self.assertEqual(done["task"]["status"], "done")
            cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Continue with independent work")
            cli("task", "edit", task, "--runner-plan-action", "replace", data={"version": 2, "steps": plan_entry["steps"]})
            current = cli("task", "show", task, "--read-only")
            self.assertEqual(current["completion_history"]["total"], 1)
            (repo / "check.py").write_text("# Stage the next independent change\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            refs = git(repo, "show-ref", "--head").stdout
            self.assertEqual(row_counts(paths.database), initial_counts)
            successor = execute(helper, *arguments, env=shell)
            self.assertEqual((successor["status"], successor["target_generation"]),
                             ("awaiting_host_hook", current["task"]["review_target_generation"] + 1), successor)
            self.assertEqual(row_counts(paths.database), initial_counts)
            result = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "receipt_pending": True, "entry_call": SUCCESSOR_CALL,
                      "intake_turn": SUCCESSOR_TURN, "historical_review_assignments": history})
            self.assertTrue(result["ack"]["parent_may_end"], result)
            self.assertEqual((result["runner"], result["origin"]), ("fail", SUCCESSOR_TURN))
            self.assertEqual({actor for action, actor in result["host"] if action == "observe_initial_turn"}, set(reviewers))
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             initial_counts["verification_runner_attempts"] + 1)
            self.assertEqual(git(repo, "show-ref", "--head").stdout, refs)
            self.assertEqual((journal.read(), journal.path.read_bytes()), (notice, notice_bytes))
            self.assertEqual(cli("task", "show", task, "--read-only")["completion_history"]["total"], 1)

    def test_standard_successor_reconciles_an_unconfirmed_ordinary_attention_notice(self):
        from contextlib import closing
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, _, original, worker_env = case
            task, generation = original["task_id"], original["target_generation"]
            fixture = Path(__file__).resolve()
            previous = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": original, "review": True, "verdicts": ["unrecognized", "pass"],
                      "delivery_unknown": True})
            paths = canonical_state_paths(scripts.parent, repo=repo)
            journal = DelegationRepository(paths.delegated_verification_store(PARENT, task, generation))
            unknown = journal.read()
            self.assertEqual((unknown.phase, unknown.reason, unknown.transport, unknown.receipt),
                             ("sent", "review_answer_attention", "unknown", None))
            self.assertEqual(unknown.review_issues(), [{"slot": 1, "reason": "format_invalid"}])
            saved = repo / unknown.offer.directory / "review-2.json"
            old_original = saved.read_bytes()
            backup = repo.parent / "before-attention-receipt.sqlite"
            with closing(sqlite3.connect(journal.path)) as source, closing(sqlite3.connect(backup)) as destination:
                source.backup(destination)
            (repo / "check.py").write_text("# Verify different material\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")

            args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/next-attention",
                    "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture", "--reviewer-effort", "high",
                    "target", task, "--kind", "git_snapshot")

            def reserve(call, expected_code=0):
                return execute(helper, *args, env={**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call},
                               expected_code=expected_code)

            before = (row_counts(paths.database), paths.review_wait_names(), git(repo, "show-ref", "--head").stdout)
            denied = reserve(SUCCESSOR_CALL + "_unconfirmed", expected_code=1)
            self.assertEqual(denied["code"], "reconciliation_required", denied)
            self.assertEqual((row_counts(paths.database), paths.review_wait_names(),
                              git(repo, "show-ref", "--head").stdout), before)
            self.assertEqual((journal.read(), saved.read_bytes()), (unknown, old_original))

            journal.advance(unknown, "received", RECEIPT)
            successor = reserve(SUCCESSOR_CALL)
            self.assertEqual(successor["status"], "awaiting_host_hook")
            successor_store = DelegationRepository(paths.delegated_verification_store(
                PARENT, task, successor["target_generation"]))
            with closing(sqlite3.connect(backup)) as source, closing(sqlite3.connect(journal.path)) as destination:
                source.backup(destination)
            self.assertEqual(journal.read(), unknown)
            actors = [value for action, value in previous["host"] if action == "launch"]
            turns = [value for action, value in previous["host"] if action == "initial_turn"]
            observed = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "probe_intake": True, "intake_turn": SUCCESSOR_TURN,
                      "entry_call": SUCCESSOR_CALL, "historical_review_assignments": {
                          "project_path_hash": unknown.offer.project_path_hash, "turns": dict(zip(actors, turns, strict=True)),
                      }})
            self.assertEqual((observed["ack"]["reason"], observed["ack"]["parent_may_end"]),
                             ("reconciliation_required", False), observed)
            self.assertFalse(any(action in ("launch", "initial_turn", "send") for action, _ in observed["host"]))
            self.assertEqual(successor_store.read().phase, "offered")
            self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout), (before[0], before[2]))
            self.assertEqual((journal.read(), saved.read_bytes()), (unknown, old_original))
            latest = cli("task", "show", task, "--read-only")
            self.assertEqual((latest["completion_history"]["total"], latest["review_evidence"]["current_receipts"]), (0, []))

    def test_same_material_from_an_unfinished_manual_preparation_cannot_start_again(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, prepare_offer=False) as (repo, scripts, cli, execute, task):
            helper = scripts / "review_handoff.py"
            paths = canonical_state_paths(scripts.parent, repo=repo)
            entry, = json.loads((scripts.parent / "config" / "verification-runner.json").read_bytes())["entries"]
            cli("task", "edit", task, "--runner-plan-action", "detach")
            options = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/old-manual")
            target = execute(helper, *options, "--commit-message", COMMIT_SUBJECT,
                             "target", task, "--kind", "git_snapshot", emulate_legacy=True)
            generation = target["source"]["review_target"]["generation"]
            execute(helper, *options, "receipt", task, "--result=pass", "--duration-ms=1", "--scope-coverage=full",
                    f"--expected-target-generation={generation}", emulate_legacy=True)
            packet = repo / "reviews/old-manual/packet.json"
            original_packet = packet.read_bytes()
            cli("task", "edit", task, "--runner-plan-action", "replace", data={"version": 2, "steps": entry["steps"]})
            authority = cli("task", "show", task, "--read-only")
            self.assertEqual((authority["task"]["review_target_generation"], authority["completion_history"]["total"]),
                             (generation, 0))
            before = (row_counts(paths.database), paths.review_wait_names(), git(repo, "diff", "--cached", "--raw").stdout)
            worker_env = {name: value for name, value in os.environ.items() if name != "CODEX_THREAD_ID"}
            args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/next-automatic",
                    "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture", "--reviewer-effort", "high",
                    "target", task, "--kind", "git_snapshot")

            def reserve(call, expected_code=0):
                return execute(helper, *args, env={**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call},
                               expected_code=expected_code)

            denied = reserve(SUCCESSOR_CALL + "_same_material", expected_code=1)
            self.assertEqual(denied["code"], "review_target_mismatch")
            self.assertEqual((row_counts(paths.database), paths.review_wait_names(),
                              git(repo, "diff", "--cached", "--raw").stdout), before)
            self.assertEqual(packet.read_bytes(), original_packet)
            self.assertEqual(before[0]["verification_runner_attempts"], 0)

            (repo / "check.py").write_text("# Verify distinct material\nraise SystemExit(0)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            successor = reserve(SUCCESSOR_CALL)
            self.assertEqual((successor["status"], successor["target_generation"]), ("awaiting_host_hook", generation + 1))
            checked = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL,
                      "review": True, "verdicts": ["pass", "changes_requested"]})
            self.assertTrue(checked["ack"]["parent_may_end"], checked)
            self.assertEqual(checked["runner"], "pass")
            self.assertEqual(sum(action == "launch" for action, _ in checked["host"]), 2)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
            self.assertEqual(packet.read_bytes(), original_packet)

    def test_standard_successor_after_manual_initial_commit_review_and_reopen(self):
        self.check_standard_successor_after_manual_commit_review()

    def test_standard_successor_after_manual_continued_commit_review_and_reopen(self):
        self.check_standard_successor_after_manual_commit_review(continued=True)

    def test_standard_successor_after_collected_manual_continued_commit_review_and_reopen(self):
        self.check_standard_successor_after_manual_commit_review(continued=True, collected=True)

    def test_standard_successor_holds_ambiguous_legacy_manual_batch(self):
        self.check_standard_successor_after_manual_commit_review(continued=True, ambiguous=True)

    def test_standard_successor_after_manual_commit_review_without_completion(self):
        self.check_standard_successor_after_manual_commit_review(completed=False)

    def test_standard_successor_holds_missing_manual_original_at_both_entries(self):
        self.check_standard_successor_after_manual_commit_review(missing_original=True)

    def test_standard_successor_holds_same_size_time_replaced_original_at_both_entries(self):
        self.check_standard_successor_after_manual_commit_review(replaced_original=True)

    def test_standard_successor_after_manual_supplement_fills_unanswered_initial(self):
        self.check_standard_successor_after_manual_commit_review(supplement=True)

    def test_settled_manual_snapshot_distinguishes_repeated_and_changed_material(self):
        self.check_standard_successor_after_manual_commit_review(snapshot=True, repeat_material=True, next_reviews=True)

    def test_settled_manual_snapshot_without_completion_keeps_material_checks(self):
        self.check_standard_successor_after_manual_commit_review(snapshot=True, repeat_material=True, completed=False)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_graphless_completed_manual_fallback_holds_both_entries(self):
        self.check_standard_successor_after_manual_commit_review(fallback=True)

    @unittest.skipUnless(sys.platform == "win32", "Windows closed Runner fallback")
    def test_graphless_fallback_after_a_normal_newer_update_holds_both_entries(self):
        self.check_standard_successor_after_manual_commit_review(fallback=True, newer_update_after_runner_loss=True,
                                                               observe_effects=True)

    def check_standard_successor_after_manual_commit_review(self, *, continued=False, completed=True, missing_original=False,
                                                           collected=False, ambiguous=False, supplement=False, fallback=False,
                                                           snapshot=False, repeat_material=False, next_reviews=False,
                                                           replaced_original=False, newer_update_after_runner_loss=False,
                                                           observe_effects=False):
        from tests.test_m242_runner_service import git, row_counts
        from tests.test_review_results import receipt
        from tests.test_review_continuation import A, B
        from tests.test_review_answer_tracking_installed import PUBLIC_COLLECTION, arrival, reviewer
        from task_governance_tool.state_resolver import canonical_state_paths
        from task_governance_tool.delegated_verification_repository import DelegationRepository

        verification = (lambda _repo: {"windows_limits": None}) if fallback else None
        with self.prepared_case(0, standard=True, prepare_offer=False,
                                verification=verification) as (repo, scripts, cli, execute, task):
            helper = scripts / "review_handoff.py"
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan, = json.loads((scripts.parent / "config/verification-runner.json").read_bytes())["entries"]
            if not collected:
                cli("setup", "--review-answer-collection", "off")
            if not fallback and not snapshot:
                # A required manual Receipt alone cannot establish whether an
                # old prelaunch Runner existed. Keep a genuine completed
                # Runner for this positive manual-review settlement control.
                git(repo, "commit", "--quiet", "-m", "Publish the manually reviewed commit target")
            head = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            prepare = ("prepare", "--repo", str(repo), "--directory", "reviews/manual")
            target_args = ("--kind", "git_snapshot") if fallback or snapshot else ("--kind", "git_commit", "--revision", head)
            target = execute(helper, *prepare, "target", task, *target_args)
            generation = target["source"]["review_target"]["generation"]
            if fallback:
                self.assertEqual(target["source"]["verification_route"], "receipt_required")
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
                subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True, timeout=10)
                plan["steps"][0]["windows_limits"] = {"memory_mib": 192, "process_limit": 2}
            else:
                self.assertEqual(target["source"]["verification_route"], "runner_pass")
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
            prepared = (execute(helper, *prepare, "receipt", task, "--result=pass", "--duration-ms=1",
                                "--scope-coverage=full", f"--expected-target-generation={generation}")
                        if fallback else target)
            handoff = prepared["handoff"]

            def save(actor, name, packet_path, output):
                packet = json.loads((repo / packet_path).read_bytes())
                document = packet["result_template"]
                document["receipts"] = [receipt(name)]
                result = execute(helper, "--records-only", "save", "--repo", str(repo), "--packet", packet_path,
                    "--output", output, data=document, env={**os.environ, "CODEX_THREAD_ID": actor})
                self.assertEqual(result["status"], "saved")

            outputs = [row["result_path"] for row in handoff["review_requests"]]
            if collected:
                observed = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo),
                    data={"task_id": task, "arrivals": [arrival(1), arrival(2)]})
                self.assertEqual(observed["response"]["collected"], [1, 2], observed)
            elif not supplement:
                for actor, name, output in zip((A, B), ("manual-a", "manual-b"), outputs, strict=True):
                    save(actor, name, handoff["packet_path"], output)
            if not supplement:
                registered = execute(helper, "--records-only", "submit", "--repo", str(repo),
                                     "--packet", handoff["packet_path"], "--", *outputs)["data"]
                self.assertTrue(registered["review_gate"]["satisfied"])
            dormant = []
            if supplement:
                self.assertTrue(all(not (repo / name).exists() and not (repo / (name + ".session.json")).exists()
                                    for name in outputs))
                # Save while the initial Packet is current, then retain the
                # authentic unregistered pair outside its issued locations.
                save(A, "manual-a", handoff["packet_path"], outputs[0])
                for name in (outputs[0], outputs[0] + ".session.json"):
                    original = repo / name
                    retained = original.with_name(original.name + ".fixture-retained")
                    original.rename(retained)
                    dormant.append((original, retained))
                followup = execute(helper, "--records-only", "continue", "--repo", str(repo), "--task-id", task,
                    "--target-generation", str(generation), "--directory", "reviews/manual-supplement",
                    data={"version": 1, "reviewers": [{"session_id": actor, "action": "supplement",
                        "prior_receipt_id": None, "reason": "Complete the unanswered issued review"} for actor in (A, B)]})["handoff"]
                supplied = [row["result_path"] for row in followup["review_requests"]]
                for actor, name, output in zip((A, B), ("manual-a", "manual-b"), supplied, strict=True):
                    save(actor, name, followup["packet_path"], output)
                refreshed = execute(helper, "--records-only", "submit", "--repo", str(repo),
                                    "--packet", followup["packet_path"], "--", *supplied)["data"]
                self.assertTrue(refreshed["review_gate"]["satisfied"])
            if continued:
                # Legacy batches have no dispatch membership. The typed prior
                # of the second original also proves the earlier original was
                # registered before this continuation (the existing reader's
                # rule); a collected dispatch proves the whole initial batch.
                slot = 1 if collected or ambiguous else 2
                actor = reviewer(slot) if collected else (A, B)[slot - 1]
                prior = registered["receipts"][slot - 1]["receipt"]["review_receipt_id"]
                followup = execute(helper, "--records-only", "continue", "--repo", str(repo), "--task-id", task,
                    "--target-generation", str(generation), "--directory", "reviews/manual-continued",
                    data={"version": 1, "reviewers": [{"session_id": actor, "action": "reassess",
                        "prior_receipt_id": prior, "reason": "Explicitly reassess the same original target"}]})["handoff"]
                output, = [row["result_path"] for row in followup["review_requests"]]
                if collected:
                    armed = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo),
                        data={"task_id": task, "arrivals": [arrival(slot)], "action": "arm"})
                    self.assertTrue(armed["response"]["ok"], armed)
                    observed = execute("-c", PUBLIC_COLLECTION, str(scripts), str(repo),
                        data={"task_id": task, "arrivals": [arrival(slot, revision=2)]})
                    self.assertEqual(observed["response"]["collected"], [1], observed)
                else:
                    save(actor, ("manual-a", "manual-b")[slot - 1], followup["packet_path"], output)
                refreshed = execute(helper, "--records-only", "submit", "--repo", str(repo),
                                    "--packet", followup["packet_path"], "--", output)["data"]
                self.assertTrue(refreshed["review_gate"]["satisfied"])
            self.assertFalse(paths.delegated_verification_store(PARENT, task, generation).exists())
            self.assertFalse(paths.review_finalization_store(PARENT, task, generation).exists())
            if fallback or snapshot:
                git(repo, "commit", "--quiet", "-m", "Publish the manually verified fallback snapshot")
                head = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
            if completed:
                done = cli("task", "complete", task, "--verification-complete", "--review-complete",
                           "--completion-evidence-kind", "git_commit", "--completion-revision", head)
                self.assertEqual(done["task"]["status"], "done")
                cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Verify distinct new work")
            self.assertEqual(cli("task", "show", task)["completion_history"]["total"], int(completed))
            cli("setup", "--review-answer-collection", "on")
            cli("task", "edit", task, "--runner-plan-action", "replace", data={"version": 2, "steps": plan["steps"]})
            (repo / "check.py").write_text("# Distinct stage after a genuine manual commit review\n"
                                          f"raise SystemExit({0 if next_reviews else 17})\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            originals = {path: path.read_bytes() for path in (repo / "reviews").rglob("*") if path.is_file()}
            before = row_counts(paths.database), git(repo, "show-ref", "--head").stdout
            args = ("prepare-finalization", "--repo", str(repo), "--directory", "reviews/after-manual",
                    "--commit-message", "Verify independent work after manual review", "--reviewer-model", "fixture",
                    "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot")
            parent_env = {**os.environ, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            worker_env = {k:v for k,v in parent_env.items() if k != "CODEX_THREAD_ID"}
            missing = repo / outputs[1]
            backup = missing.with_name("retained-missing-original")
            replacements = []

            def hold_original():
                details = missing.stat()
                missing.rename(backup)
                if replaced_original:
                    original = backup.read_bytes()
                    # JSON whitespace changes retain the decoded answer and size,
                    # while the saved original's digest must still reject them.
                    changed = original.replace(b": ", b":\t", 1)
                    self.assertNotEqual(changed, original)
                    self.assertEqual(json.loads(changed), json.loads(original))
                    missing.write_bytes(changed)
                    os.utime(missing, ns=(details.st_atime_ns, details.st_mtime_ns))
                    replaced = missing.stat()
                    self.assertEqual((replaced.st_size, replaced.st_mtime_ns),
                                     (details.st_size, details.st_mtime_ns))
                    self.assertNotEqual(replaced.st_ino, details.st_ino)

            def restore_original():
                if replaced_original:
                    retained = missing.with_name(f"retained-replacement-{len(replacements)}")
                    missing.rename(retained)
                    replacements.append(retained)
                backup.rename(missing)

            def initial_residue(indices, present):
                for index in indices:
                    original, retained = dormant[index]
                    (retained if present else original).rename(original if present else retained)

            if supplement:
                for indices in ((0,), (1,), (0, 1)):
                    initial_residue(indices, True)
                    denied = execute(helper, *args, env=parent_env, expected_code=1)
                    self.assertFalse(denied["ok"])
                    self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)
                    initial_residue(indices, False)
            if ambiguous:
                # Reassessing A does not prove that the later-inserted B
                # original preceded this legacy round. The formal historical
                # membership rule keeps individual PASSes but withholds a new
                # automatic attempt, even after manual completion and reopen.
                denied = execute(helper, *args, env=parent_env, expected_code=1)
                self.assertEqual(denied["code"], "legacy_batch_attribution_unproven")
                self.assertIn("manual", json.dumps(denied["next_action"]).lower())
                self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)
                self.assertEqual({path: path.read_bytes() for path in originals}, originals)
                return
            if missing_original or replaced_original:
                self.assertTrue(missing.resolve().is_relative_to(repo.resolve()))
                self.assertTrue(backup.parent.resolve().is_relative_to(repo.resolve()))
                hold_original()
                denied = execute(helper, *args, env=parent_env, expected_code=1)
                self.assertEqual(denied["code"], "review_target_mismatch")
                self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)
                restore_original()
            if repeat_material:
                changed = (repo / "check.py").read_bytes()
                git(repo, "restore", "--source", head, "--staged", "--worktree", "--", "check.py")
                denied = execute(helper, *args, env=parent_env, expected_code=1)
                self.assertEqual(denied["code"], "review_target_mismatch", denied)
                self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout), before)
                (repo / "check.py").write_bytes(changed)
                git(repo, "add", "--", "check.py")
            if newer_update_after_runner_loss:
                self.assertTrue(fallback)
                current_generation = cli("task", "show", task)["task"]["review_target_generation"]
                newer = cli("review", "target", "set", task, "--kind", "git_snapshot")
                self.assertEqual(newer["task"]["review_target_generation"], current_generation + 1)
                self.assertEqual(newer["verification_route"], "blocked")
                self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 2)
                (repo / "check.py").write_text("# Distinct material after a newer native capture\n"
                                               "raise SystemExit(17)\n", encoding="utf-8")
                git(repo, "add", "--", "check.py")
                before = row_counts(paths.database), git(repo, "show-ref", "--head").stdout
            offer = execute(helper, *args, env=parent_env)
            self.assertEqual(offer["status"], "awaiting_host_hook")
            self.assertEqual(row_counts(paths.database), before[0])
            journal = paths.delegated_verification_store(PARENT, task, offer["target_generation"])
            if repeat_material:
                saved = journal.read_bytes()
                git(repo, "restore", "--source", head, "--staged", "--worktree", "--", "check.py")
                denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                    data={"offer": offer, "probe_intake": True, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL})
                self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), ("target_changed", False), denied)
                self.assertEqual(denied["host"], [])
                self.assertEqual(journal.read_bytes(), saved)
                self.assertEqual(row_counts(paths.database), before[0])
                (repo / "check.py").write_bytes(changed)
                git(repo, "add", "--", "check.py")
            if supplement:
                saved = journal.read_bytes()
                for indices in ((0,), (1,), (0, 1)):
                    initial_residue(indices, True)
                    denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                        data={"offer": offer, "probe_intake": True, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL})
                    self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), ("handoff_unavailable", False))
                    self.assertEqual(denied["host"], [])
                    self.assertEqual(journal.read_bytes(), saved)
                    self.assertEqual(row_counts(paths.database), before[0])
                    initial_residue(indices, False)
            if fallback:
                # Controlled incomplete restore in this disposable project's DB:
                # preserve the real manual Preparation, answers and same-target
                # completion Cycle while only the old Runner graph is missing.
                self.assertTrue(paths.database.resolve().is_relative_to(repo.resolve()))
                image = paths.database.with_suffix(".fixture-runner-image")
                with closing(sqlite3.connect(paths.database)) as source, closing(sqlite3.connect(image)) as retained:
                    source.backup(retained)
                with closing(sqlite3.connect(paths.database)) as restored, restored:
                    restored.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                    project = restored.execute("SELECT project_id FROM tasks WHERE task_id=?", (task,)).fetchone()[0]
                    key = project, task, generation
                    restored.execute("DELETE FROM criterion_evidence_links WHERE evidence_reference_id IN ("
                        "SELECT evidence_reference_id FROM evidence_references WHERE project_id=? AND task_id=? "
                        "AND target_generation=? AND source_kind='runner_observation')", key)
                    restored.execute("DELETE FROM evidence_references WHERE project_id=? AND task_id=? "
                        "AND target_generation=? AND source_kind='runner_observation'", key)
                    for table in reversed(tuple(row_counts(paths.database))):
                        restored.execute(f"DELETE FROM {table} WHERE project_id=? AND task_id=? AND target_generation=?", key)
                    self.assertEqual(restored.execute("PRAGMA foreign_key_check").fetchall(), [])
                if newer_update_after_runner_loss:
                    # A normal public write still succeeds on the newer valid
                    # capture; it cannot explain away the lost older Runner.
                    target_fields = ("review_target_kind", "review_target_value", "review_target_base_revision",
                                     "review_target_generation")
                    unchanged = cli("task", "show", task)
                    cli("task", "edit", task, "--add-note", "Normal newer operation after old Runner loss")
                    updated = cli("task", "show", task)
                    self.assertEqual(tuple(updated["task"][field] for field in target_fields),
                                     tuple(unchanged["task"][field] for field in target_fields))
                    self.assertEqual(updated["contract"], unchanged["contract"])
                saved = journal.read_bytes()
                missing_counts = row_counts(paths.database)
                self.assertEqual(missing_counts["verification_runner_attempts"],
                                 before[0]["verification_runner_attempts"] - 1)
                denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                    data={"offer": offer, "probe_intake": True, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL,
                          "observe_effects": observe_effects})
                self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]),
                                 ("historical_runner_record_missing", False))
                if observe_effects:
                    zero = dict.fromkeys(("runner_create", "registration", "git_publication", "completion"), 0)
                    self.assertEqual(denied["effects"]["after_operation"], {"calls": zero, "returned": zero})
                self.assertIn("manual completion", denied["ack"]["next_action"])
                self.assertEqual(denied["host"], [])
                self.assertEqual(journal.read_bytes(), saved)
                self.assertEqual(row_counts(paths.database), missing_counts)
                retained_offer = journal.with_suffix(".fixture-retained")
                journal.rename(retained_offer)
                try:
                    denied = execute(helper, *args, env={**parent_env, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL + "_lost_runner"},
                                     expected_code=1)
                    self.assertEqual(denied["code"], "historical_runner_record_missing")
                    self.assertIn("original attempt and its cleanup", denied["message"])
                    self.assertIn("manual completion", denied["next_action"])
                    self.assertFalse(journal.exists())
                finally:
                    retained_offer.rename(journal)
                self.assertEqual((row_counts(paths.database), git(repo, "show-ref", "--head").stdout),
                                 (missing_counts, before[1]))
                self.assertEqual({path: path.read_bytes() for path in originals}, originals)
                with closing(sqlite3.connect(image)) as retained, closing(sqlite3.connect(paths.database)) as restored:
                    retained.backup(restored)
                self.assertEqual(row_counts(paths.database), before[0])
            if missing_original or replaced_original:
                saved = journal.read_bytes()
                hold_original()
                denied = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                    data={"offer": offer, "probe_intake": True, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL})
                self.assertEqual((denied["ack"]["reason"], denied["ack"]["parent_may_end"]), ("handoff_unavailable", False))
                self.assertEqual(denied["host"], [])
                self.assertEqual(journal.read_bytes(), saved)
                self.assertEqual(row_counts(paths.database), before[0])
                restore_original()
            request = {"offer": offer, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL,
                       "observe_effects": observe_effects}
            if next_reviews:
                request.update(review=True, verdicts=["pass", "changes_requested"])
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env, data=request)
            self.assertTrue(observed["ack"]["parent_may_end"])
            if observe_effects:
                one = dict(runner_create=1, registration=0, git_publication=0, completion=0)
                counted = {"calls": one, "returned": one}
                self.assertEqual(observed["effects"], {"after_operation": counted, "after_replay": counted})
            self.assertEqual((observed["runner"], observed["phase"]), ("pass" if next_reviews else "fail", "received"))
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], before[0]["verification_runner_attempts"] + 1)
            if next_reviews:
                self.assertEqual(sum(action == "launch" for action, _ in observed["host"]), 2)
                current = cli("task", "show", task, "--read-only")["review_evidence"]["current_receipts"]
                self.assertEqual(len(current), 2)
                self.assertTrue(all(row["receipt_kind"] == "independent" for row in current))
                self.assertEqual(len({row["reviewer_key"] for row in current}), 2)
                prior = {row["receipt"]["review_receipt_id"] for row in registered["receipts"]}
                self.assertTrue(prior.isdisjoint(row["review_receipt_id"] for row in current))
            self.assertEqual(git(repo, "show-ref", "--head").stdout, before[1])
            self.assertEqual({path: path.read_bytes() for path in originals}, originals)

    def check_standard_successor_after_recovered_notice(self, *, attention=False):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, _, original, worker_env = case
            task, generation = original["task_id"], original["target_generation"]
            fixture = Path(__file__).resolve()
            first_verdict = "unrecognized" if attention else "changes_requested"
            previous = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": original, "review": True, "verdicts": [first_verdict, "pass"],
                      "recover_preparation": True, "recovered_receipt_pending": True})
            paths = canonical_state_paths(scripts.parent, repo=repo)
            recovered = DelegationRepository(paths.delegated_review_recovery_store(PARENT, task, generation))
            progress = recovered.read()
            self.assertEqual((progress.transport, progress.receipt), ("accepted", None))
            kept_original = None
            if attention:
                self.assertEqual(previous["review_issues"], [{"slot": 1, "reason": "format_invalid"}])
                self.assertEqual((progress.reason, progress.phase, progress.finalization_outcome),
                                 ("review_answer_attention", "sent", None))
                self.assertFalse(progress.notice_repair_receipt_ids)
                old_output = repo / progress.offer.directory
                self.assertFalse((old_output / "review-1.json").exists())
                kept_original = (old_output / "review-2.json").read_bytes()
            else:
                report = previous["report"]
                self.assertEqual((report["status"], report["stages"]["commit"], report["stages"]["completion"]),
                                 ("attention_required", "not_started", "not_started"))
                self.assertEqual(progress.notice_repair_receipt_ids, tuple(report["registered_receipt_ids"]))
                self.assertEqual(len(progress.notice_repair_receipt_ids), 2)
            saved = recovered.path.read_bytes()
            actors = [value for action, value in previous["host"] if action == "launch"]
            turns = [value for action, value in previous["host"] if action == "initial_turn"]
            history = {"project_path_hash": progress.offer.project_path_hash, "turns": dict(zip(actors, turns, strict=True))}
            head = git(repo, "rev-parse", "HEAD").stdout
            (repo / "check.py").write_text("# Correct the reported finding\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            before = row_counts(paths.database)
            successor = execute(helper, "prepare-finalization", "--repo", str(repo), "--directory", "reviews/next-repair",
                "--commit-message", "Apply the reviewed correction", "--reviewer-model", "fixture",
                "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot",
                env={**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL})
            self.assertEqual((successor["status"], successor["target_generation"]), ("awaiting_host_hook", generation + 1))
            self.assertEqual(row_counts(paths.database), before)
            result = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "receipt_pending": True, "intake_turn": SUCCESSOR_TURN,
                      "entry_call": SUCCESSOR_CALL, "historical_review_assignments": history})
            self.assertTrue(result["ack"]["parent_may_end"], result)
            self.assertEqual((result["runner"], result["origin"]), ("fail", SUCCESSOR_TURN))
            self.assertNotIn("launch", [action for action, _ in result["host"]])
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             before["verification_runner_attempts"] + 1)
            self.assertEqual(recovered.path.read_bytes(), saved)
            if attention:
                self.assertFalse((old_output / "review-1.json").exists())
                self.assertEqual((old_output / "review-2.json").read_bytes(), kept_original)
                self.assertEqual(cli("task", "show", task, "--read-only")["review_evidence"]["current_receipts"], [])
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(cli("task", "show", task, "--read-only")["completion_history"]["total"], 0)

    def check_standard_reopen_after_publication(self, *, recovered=False, reopen_parent=PARENT):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=recovered or reopen_parent != PARENT) as case:
            repo, scripts, cli, execute, helper, _, old_offer, worker_env = case
            fixture = Path(__file__).resolve()
            task, generation = old_offer["task_id"], old_offer["target_generation"]
            prior = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": old_offer, "review": True, "verdicts": ["pass", "pass"], "delivery_unknown": not recovered,
                      "recover_preparation": recovered, "recovered_delivery_unknown": recovered})
            report = prior["report"] if recovered else prior["reports"][0]
            self.assertEqual((report["status"], report["task_status"], len(report["registered_receipt_ids"])),
                             ("completed", "done", 2))
            paths = canonical_state_paths(scripts.parent, repo=repo)
            original_path = paths.delegated_verification_store(PARENT, task, generation)
            prior_path = paths.delegated_review_recovery_store(PARENT, task, generation) if recovered else original_path
            progress = DelegationRepository(prior_path).read()
            self.assertEqual((progress.transport, progress.receipt), ("unknown", None))
            reviewers = [value for action, value in prior["host"] if action == "launch"]
            turns = [value for action, value in prior["host"] if action == "initial_turn"]
            self.assertEqual((len(reviewers), len(turns)), (2, 2))
            historical_assignments = {"project_path_hash": progress.offer.project_path_hash,
                                      "turns": dict(zip(reviewers, turns, strict=True))}
            old_journals = {path: path.read_bytes() for path in (
                original_path, prior_path, paths.review_finalization_store(PARENT, task, generation),
                paths.review_preparation_store(PARENT, task, generation))}
            old_execution = cli("task", "show", task, "--read-only")["task"]["ownership"]["execution_id"]
            git(repo, "commit", "--allow-empty", "-m", "Advance the completed branch")
            self.assertEqual(git(repo, "rev-parse", "HEAD^").stdout.decode().strip(), report["commit_id"])
            head = git(repo, "rev-parse", "HEAD").stdout
            shell_env = {**worker_env, "CODEX_THREAD_ID": reopen_parent, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            def reopened_cli(*args):
                return execute(scripts / "taskgov.py", *args, "--json", env=shell_env)["data"]
            reopened = reopened_cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "New authorized work")
            self.assertEqual(reopened["task"]["status"], "in_progress")
            reopened_target = reopened_cli("task", "show", task, "--read-only")["task"]
            self.assertEqual(reopened_target["review_target_generation"], generation + 1)
            self.assertEqual(reopened_target["ownership"]["owner_session_id"], reopen_parent)
            self.assertNotEqual(reopened_target["ownership"]["execution_id"], old_execution)
            (repo / "check.py").write_text("# Verify a new attempt after reopening\nraise SystemExit(17)\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            before = row_counts(paths.database)
            successor = execute(helper, "prepare-finalization", "--repo", str(repo), "--directory", "reviews/successor",
                "--commit-message", "Verify the reopened task", "--reviewer-model", "fixture", "--reviewer-effort", "high",
                "target", task, "--kind", "git_snapshot", env=shell_env)
            self.assertEqual((successor["status"], successor["target_generation"]),
                             ("awaiting_host_hook", reopened_target["review_target_generation"] + 1))
            self.assertNotEqual(successor["attempt_id"], old_offer["attempt_id"])
            self.assertEqual(row_counts(paths.database), before)
            result = execute(fixture, "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": successor, "parent_session": reopen_parent, "receipt_pending": True, "intake_turn": SUCCESSOR_TURN,
                      "entry_call": SUCCESSOR_CALL, "historical_review_assignments": historical_assignments})
            self.assertTrue(result["ack"]["parent_may_end"], result)
            self.assertEqual((result["runner"], result["origin"]), ("fail", SUCCESSOR_TURN))
            self.assertEqual({value for action, value in result["host"] if action == "observe_initial_turn"},
                             set(reviewers) if reopen_parent == PARENT else set())
            self.assertNotIn("launch", [action for action, _ in result["host"]])
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             before["verification_runner_attempts"] + 1)
            self.assertEqual({path: path.read_bytes() for path in old_journals}, old_journals)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(reopened_cli("task", "show", task, "--read-only")["completion_history"]["total"], 1)

    def test_standard_hook_accepts_change_after_unacknowledged_parent_managed_recovery(self):
        self.check_successor_after_pending_failure_notice(parent_recovery=True)

    def test_missing_physical_preparation_and_initial_intent_keep_native_receipts_unsettled(self):
        self.check_successor_after_pending_failure_notice(parent_recovery=True, remove_initial_records=True)

    def test_managed_package_publication_resumes_the_same_release(self):
        import py_compile
        import stat
        from tests.m14_test_support import _copy_skill, make_physical_install, refresh_test_manifest
        from task_governance_tool import package_deployment
        from task_governance_tool.state_resolver import canonical_state_paths
        from task_governance_tool.verification_runner_process import RunnerProcessError
        from task_governance_tool.verification_runner_service import _guard_deployed_launch

        with tempfile.TemporaryDirectory(prefix="") as temporary:
            root = Path(temporary)
            install = make_physical_install(root / "existing")
            repo, package = install.project_root, install.skill_root
            subprocess.run([sys.executable, "-I", "-S", "-B", str(install.entrypoint),
                            "--repo", str(repo), "setup", "--json"], check=True, capture_output=True)
            paths = canonical_state_paths(package, repo=repo)
            def assert_no_publication_artifacts():
                self.assertEqual(list(paths.package_deployment_root.iterdir()), [])

            preserved = [paths.database, package / "state/retained", package / "adapters/local"]
            preserved += [package / "config" / name for name in ("verification-runner.json", "viewer.json",
                "effort-advisory.json", "setup-features.json")]
            for path in preserved:
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b"local fixture\n")
            original = [path.read_bytes() for path in preserved]
            layout_path = Path("assets/fixture-layout")
            (package / layout_path).write_bytes(b"old managed file\n")
            retyped_path = Path("assets/fixture-retyped")
            (package / retyped_path).mkdir()
            (package / retyped_path / "managed.txt").write_bytes(b"old managed child\n")
            refresh_test_manifest(package)
            incoming = _copy_skill(root / "new", source_root=package)
            different = _copy_skill(root / "different", source_root=package)
            for release, addition in ((incoming, b"\n"), (different, b"\n\n")):
                path = release / "SKILL.md"
                path.write_bytes(path.read_bytes() + addition)
                refresh_test_manifest(release)

            incoming_layout = incoming / layout_path
            incoming_layout.unlink()
            incoming_layout.mkdir()
            (incoming_layout / "asset.txt").write_bytes(b"new managed directory\n")
            removed_directory = incoming / retyped_path
            (removed_directory / "managed.txt").unlink()
            removed_directory.rmdir()
            incoming_file = different / retyped_path
            (incoming_file / "managed.txt").unlink()
            incoming_file.rmdir()
            incoming_file.write_bytes(b"new managed file\n")
            refresh_test_manifest(different)

            local_relative = Path("assets/first-local.pyc")
            local_dir = package / local_relative
            local_data = local_dir / "__pycache__" / "local.txt"
            local_data.parent.mkdir(parents=True)
            local_data.write_bytes(b"local bytes outside both manifests\n")
            local_identity = local_dir.stat()
            local_under_retyped = package / retyped_path / "another-local-directory"
            local_under_retyped.mkdir()
            retyped_identity = local_under_retyped.stat()
            tagged_cache = package / "scripts/task_governance_tool/__pycache__"
            tagged_cache.mkdir(exist_ok=True)
            stale_bytecode = tagged_cache / f"__init__.{sys.implementation.cache_tag}.pyc"
            canonical_package = package_deployment.inspect_project_scope(
                repo=repo, repo_explicit=True, script_path=install.entrypoint, include_package=False,
            ).scope.skill_root
            source_module = canonical_package / "scripts/task_governance_tool/__init__.py"
            py_compile.compile(str(source_module), cfile=str(stale_bytecode),
                               doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
            stale_bytecode.chmod(stat.S_IREAD)
            unowned_cache_file = tagged_cache / "local.txt"
            unowned_cache_file.write_bytes(b"local cache-directory data\n")
            unowned_regular = package / "assets/unmapped.pyc"
            unowned_regular.write_bytes(b"local file without a managed Python source\n")
            new_source = incoming / "scripts/local_helper.py"
            new_source.write_bytes(b"VALUE = 1\n")
            unproven_caches = {
                package / "scripts/local_helper.pyc": b"user bytes predating the new source\n",
                package / "scripts/taskgov.pyc": b"user bytes next to an old source\n",
            }
            for path, data in unproven_caches.items():
                path.write_bytes(data)
            other_source = canonical_package / "scripts/review_handoff.py"
            alternate_spelling = package / "scripts/review_handoff.pyc"
            py_compile.compile(
                str(other_source), cfile=str(alternate_spelling),
                dfile=str(other_source.with_name(other_source.name.upper())),
                doraise=True, invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP,
            )
            unproven_caches[alternate_spelling] = alternate_spelling.read_bytes()
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_destination_occupied"):
                package_deployment.publish(different, repo=repo)
            self.assertTrue(os.path.samestat(local_under_retyped.stat(), retyped_identity))
            assert_no_publication_artifacts()

            destinations = {
                "future_assets": "future_assets/fixture.txt",
                "assets/future_assets": "assets/future_assets/fixture.txt",
                "assets/future-example.txt": "assets/future-example.txt",
            }
            for name in destinations.values():
                added = incoming / name
                added.parent.mkdir(parents=True, exist_ok=True)
                added.write_bytes(b"new release file\n")
            refresh_test_manifest(incoming)
            installed_manifest = package_deployment._verified_current(package)
            ordinary_file = package / "assets/future-example.txt"
            ordinary_file.write_bytes(b"unlisted regular file\n")
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(ordinary_file.read_bytes(), b"unlisted regular file\n")
            assert_no_publication_artifacts()
            ordinary_file.unlink()

            old_namespace = []
            package_deployment._scan_core_entries(package, namespace=old_namespace)
            capacity = [package / "assets" / f"local-capacity-{index:04}"
                        for index in range(package_deployment.MAX_PACKAGE_ENTRIES - len(old_namespace))]
            self.assertTrue(capacity)
            for directory in capacity:
                directory.mkdir()
            self.assertEqual(package_deployment._verified_current(package), installed_manifest)
            package_deployment._verified_current(incoming)
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            assert_no_publication_artifacts()
            self.assertTrue(capacity[-1].is_dir())
            self.assertEqual(package_deployment._verified_current(package), installed_manifest)
            for directory in capacity:
                directory.rmdir()

            for name in destinations:
                with self.subTest(destination=name):
                    unowned = package / name
                    unowned.mkdir()
                    before = unowned.stat()
                    with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_destination_occupied"):
                        package_deployment.publish(incoming, repo=repo)
                    self.assertTrue(unowned.is_dir())
                    self.assertTrue(os.path.samestat(unowned.stat(), before))
                    assert_no_publication_artifacts()
                    self.assertTrue(install.entrypoint.is_file())
                    self.assertEqual(package_deployment._verified_current(package), installed_manifest)
                    unowned.rmdir()

            move = package_deployment._move_entry
            package_manifest = package / "release-manifest.json"

            def interrupt_after_manifest(source, destination, *, repo):
                move(source, destination, repo=repo)
                if source == package_manifest:
                    raise OSError("fixture interrupted after retiring the old manifest")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt_after_manifest),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            self.assertFalse(package_manifest.exists())
            staged_skill = paths.package_deployment / "incoming/SKILL.md"
            staged_bytes = staged_skill.read_bytes()
            staged_skill.unlink()
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(package_deployment._verified_current(package), installed_manifest)
            self.assertTrue(paths.package_deployment.is_dir())
            self.assertFalse((paths.package_deployment / "previous/scripts").exists())
            staged_skill.write_bytes(staged_bytes)
            obstruction = package / "future_assets"
            obstruction.mkdir()
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_destination_occupied"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(package_deployment._verified_current(package), installed_manifest)
            self.assertTrue(install.entrypoint.is_file())
            self.assertFalse((paths.package_deployment / "previous/scripts").exists())
            self.assertTrue(obstruction.is_dir())
            obstruction.rmdir()

            def interrupt_after_first_old_root(source, destination, *, repo):
                move(source, destination, repo=repo)
                if source == package / "LICENSE":
                    raise OSError("fixture interrupted after the first old root")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt_after_first_old_root),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            pending_user_file = paths.package_deployment / "user-item"
            pending_user_file.write_bytes(b"unrecognized pending entry\n")
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(pending_user_file.read_bytes(), b"unrecognized pending entry\n")
            self.assertTrue((paths.package_deployment / "previous/LICENSE").is_file())
            self.assertTrue((package / "SKILL.md").is_file())
            pending_user_file.unlink()

            retained_manifest = paths.package_deployment / "previous/release-manifest.json"
            retained_bytes = retained_manifest.read_bytes()
            invalid_identity = json.loads(retained_bytes)
            invalid_identity["package_name"] = "fixture-unrelated-package"
            retained_manifest.write_text(json.dumps(invalid_identity), encoding="utf-8")
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_core_invalid"):
                package_deployment.publish(incoming, repo=repo)
            self.assertTrue((package / "SKILL.md").is_file())
            self.assertFalse((paths.package_deployment / "previous/SKILL.md").exists())
            self.assertEqual(json.loads(retained_manifest.read_bytes()), invalid_identity)
            retained_manifest.write_bytes(retained_bytes)

            damaged = b"damaged staged contents\n"
            staged_skill.write_bytes(damaged)
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(staged_skill.read_bytes(), damaged)
            self.assertTrue((package / "SKILL.md").is_file())
            self.assertFalse((paths.package_deployment / "previous/SKILL.md").exists())
            staged_skill.write_bytes(staged_bytes)

            def interrupt(source, destination, *, repo):
                move(source, destination, repo=repo)
                if source == package / "scripts":
                    raise OSError("fixture interrupted after moving installed scripts")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            self.assertTrue(paths.package_deployment.is_dir())
            self.assertFalse((package / "scripts").exists())
            target = SimpleNamespace(skill_root=package, project=SimpleNamespace(canonical_repo=repo))
            comparisons = []
            with self.assertRaises(RunnerProcessError) as launch:
                with _guard_deployed_launch(target, None, lambda *_: comparisons.append(True)):
                    self.fail("pending deployment admitted a native launch")
            self.assertEqual(launch.exception.code, "runtime_unavailable")
            self.assertEqual(comparisons, [])
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_release_mismatch"):
                package_deployment.publish(different, repo=repo)
            self.assertTrue(paths.package_deployment.is_dir())
            self.assertEqual([path.read_bytes() for path in preserved], original)

            staged_license = paths.package_deployment / "incoming/LICENSE"
            def interrupt_after_first_new_root(source, destination, *, repo):
                move(source, destination, repo=repo)
                if source == staged_license:
                    raise OSError("fixture interrupted after the first new root")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt_after_first_new_root),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            placed_license = package / "LICENSE"
            license_bytes = placed_license.read_bytes()
            placed_license.write_bytes(damaged)
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(placed_license.read_bytes(), damaged)
            self.assertTrue(staged_skill.is_file())
            self.assertFalse(package_manifest.exists())
            placed_license.write_bytes(license_bytes)

            new_obstruction = package / "assets"
            new_obstruction.mkdir()
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_destination_occupied"):
                package_deployment.publish(incoming, repo=repo)
            self.assertTrue(new_obstruction.is_dir())
            self.assertTrue(staged_skill.is_file())
            self.assertFalse(package_manifest.exists())
            new_obstruction.rmdir()

            late_parent = package / "late-local"
            late_parent.mkdir()
            incoming_manifest = package_deployment._verified_current(incoming)
            incoming_count = len(package_deployment._paths_with_parents(incoming_manifest.core_files))
            late_local = [late_parent / f"kept-{index:04}"
                          for index in range(package_deployment.MAX_PACKAGE_ENTRIES - incoming_count + 2)]
            for path in late_local:
                path.mkdir()
            installed_namespace = []
            package_deployment._scan_core_entries(package, namespace=installed_namespace)
            self.assertLess(len(installed_namespace), package_deployment.MAX_PACKAGE_ENTRIES)
            with self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable"):
                package_deployment.publish(incoming, repo=repo)
            self.assertTrue(staged_skill.is_file())
            self.assertTrue(late_local[-1].is_dir())
            self.assertFalse(package_manifest.exists())
            for path in late_local:
                path.rmdir()
            late_parent.rmdir()

            def interrupt_local_restore(source, destination, *, repo):
                move(source, destination, repo=repo)
                if destination == local_dir:
                    raise OSError("fixture interrupted after restoring a local directory")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt_local_restore),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            self.assertTrue(paths.package_deployment.is_dir())
            self.assertTrue(os.path.samestat(local_dir.stat(), local_identity))
            self.assertEqual(local_data.read_bytes(), b"local bytes outside both manifests\n")
            self.assertFalse(local_under_retyped.exists())

            self.assertEqual(package_deployment.publish(incoming, repo=repo), "published")
            self.assertFalse(paths.package_deployment.exists())
            self.assertEqual((package / "SKILL.md").read_bytes(), (incoming / "SKILL.md").read_bytes())
            for name in destinations.values():
                self.assertEqual((package / name).read_bytes(), (incoming / name).read_bytes())
            self.assertEqual((package / layout_path / "asset.txt").read_bytes(), b"new managed directory\n")
            self.assertTrue(os.path.samestat(local_dir.stat(), local_identity))
            self.assertEqual(local_data.read_bytes(), b"local bytes outside both manifests\n")
            self.assertTrue(os.path.samestat(local_under_retyped.stat(), retyped_identity))
            self.assertEqual(unowned_cache_file.read_bytes(), b"local cache-directory data\n")
            self.assertFalse(stale_bytecode.exists())
            self.assertEqual(unowned_regular.read_bytes(), b"local file without a managed Python source\n")
            self.assertEqual((package / "scripts/local_helper.py").read_bytes(), new_source.read_bytes())
            self.assertEqual({path: path.read_bytes() for path in unproven_caches}, unproven_caches)
            self.assertEqual(package_deployment.publish(incoming, repo=repo), "already_current")
            self.assertEqual([path.read_bytes() for path in preserved], original)

    def test_managed_package_preparation_and_detached_cleanup_allow_another_publisher(self):
        from concurrent.futures import ThreadPoolExecutor
        from tests.m14_test_support import _copy_skill, make_physical_install, refresh_test_manifest
        from task_governance_tool import package_deployment as deployment
        from task_governance_tool.state_resolver import canonical_state_paths
        from task_governance_tool.state_transition import StateTransitionError

        with tempfile.TemporaryDirectory(prefix="") as temporary:
            root = Path(temporary)
            install = make_physical_install(root / "project")
            repo, package = install.project_root, install.skill_root
            subprocess.run([sys.executable, "-I", "-S", "-B", str(install.entrypoint),
                            "--repo", str(repo), "setup", "--json"], check=True, capture_output=True)
            paths = canonical_state_paths(package, repo=repo)
            first = _copy_skill(root / "first", source_root=package)
            second = _copy_skill(root / "second", source_root=package)
            for release in (first, second):
                skill = release / "SKILL.md"
                skill.write_bytes(skill.read_bytes() + f"\n{release.parent.name}\n".encode())
                refresh_test_manifest(release)
            original, first_core, second_core = (
                deployment._verified_current(path) for path in (package, first, second)
            )
            staged_first, detached_second = Event(), Event()
            release_first, clean_second = Event(), Event()
            workspaces, preflights = {}, []
            stage, preflight, remove = deployment._stage, deployment._require_free_new_paths, deployment.rmtree

            def stage_while_unlocked(source, destination, manifest):
                with deployment.state_transition_lock(paths.state_root):
                    self.assertFalse(paths.package_deployment.exists())
                stage(source, destination, manifest)
                workspaces[source] = destination.parents[1]
                if source == first:
                    staged_first.set()
                    self.assertTrue(release_first.wait(90))

            def preflight_once(installed, current, incoming, **options):
                self.assertEqual(installed, package)
                with self.assertRaises(StateTransitionError) as busy:
                    with deployment.state_transition_lock(paths.state_root):
                        self.fail("the destination preflight ran outside the publication lock")
                self.assertEqual(busy.exception.code, "database_busy")
                preflights.append((current, incoming))
                preflight(installed, current, incoming, **options)

            def cleanup_while_unlocked(workspace, **kwargs):
                if workspace == workspaces.get(second):
                    self.assertTrue((workspace / "published").is_dir())
                    self.assertFalse(paths.package_deployment.exists())
                    self.assertTrue(workspaces[first].is_dir())
                    self.assertNotEqual(workspaces[first], workspace)
                    detached_second.set()
                    self.assertTrue(clean_second.wait(90))
                remove(workspace, **kwargs)

            with (patch.object(deployment, "_stage", stage_while_unlocked),
                  patch.object(deployment, "_require_free_new_paths", preflight_once),
                  patch.object(deployment, "rmtree", cleanup_while_unlocked),
                  ThreadPoolExecutor(max_workers=2) as publishers):
                first_result = publishers.submit(deployment.publish, first, repo=repo)
                try:
                    self.assertTrue(staged_first.wait(90))
                    second_result = publishers.submit(deployment.publish, second, repo=repo)
                    self.assertTrue(detached_second.wait(90))
                    self.assertEqual(deployment._verified_current(package), second_core)
                    release_first.set()
                    self.assertEqual(first_result.result(timeout=90), "published")
                    self.assertTrue((workspaces[second] / "published").is_dir())
                finally:
                    release_first.set()
                    clean_second.set()
                self.assertEqual(second_result.result(timeout=90), "published")
            self.assertEqual(preflights, [(original, second_core), (second_core, first_core)])
            self.assertEqual(deployment._verified_current(package), first_core)
            self.assertEqual(list(paths.package_deployment_root.iterdir()), [])

    @unittest.skipUnless(sys.platform == "win32", "Windows case-only physical rename")
    def test_managed_package_case_only_rename_fits_inventory_limit(self):
        from tests.m14_test_support import _copy_skill, make_physical_install, refresh_test_manifest
        from task_governance_tool import package_deployment

        with tempfile.TemporaryDirectory(prefix="") as temporary:
            root = Path(temporary)
            install = make_physical_install(root / "existing")
            repo, package = install.project_root, install.skill_root
            subprocess.run([sys.executable, "-I", "-S", "-B", str(install.entrypoint),
                            "--repo", str(repo), "setup", "--json"], check=True, capture_output=True)
            old_spelling, new_spelling = "OldCase", "oldcase"
            old_parent = package / "assets" / old_spelling
            old_parent.mkdir()
            alias = package / "assets" / new_spelling
            if not alias.exists() or not old_parent.samefile(alias):
                self.skipTest("fixture filesystem distinguishes the two spellings")
            (old_parent / "core.txt").write_bytes(b"manifest-owned content\n")
            refresh_test_manifest(package)
            incoming = _copy_skill(root / "release", source_root=package)
            incoming_assets = incoming / "assets"
            intermediate = incoming_assets / "case-change"
            (incoming_assets / old_spelling).rename(intermediate)
            intermediate.rename(incoming_assets / new_spelling)
            refresh_test_manifest(incoming)
            expected = package_deployment._verified_current(incoming)

            local = old_parent / "local-empty"
            local.mkdir()
            identity = local.stat()
            capacity = package / "local-capacity"
            capacity.mkdir()
            before = []
            package_deployment._scan_core_entries(package, namespace=before)
            for index in range(package_deployment.MAX_PACKAGE_ENTRIES - len(before)):
                (capacity / f"retained-{index:04}").mkdir()
            before.clear()
            package_deployment._scan_core_entries(package, namespace=before)
            self.assertEqual(len(before), package_deployment.MAX_PACKAGE_ENTRIES)
            package_deployment._verified_current(package)

            move = package_deployment._move_entry
            def interrupt_first_root(source, destination, *, repo):
                move(source, destination, repo=repo)
                if source == package / "LICENSE":
                    raise OSError("fixture interrupted at the inventory limit")

            with (patch.object(package_deployment, "_move_entry", side_effect=interrupt_first_root),
                  self.assertRaisesRegex(package_deployment.PublicationError, "deployment_unavailable")):
                package_deployment.publish(incoming, repo=repo)
            self.assertEqual(package_deployment.publish(incoming, repo=repo), "published")
            self.assertEqual(package_deployment._verified_current(package), expected)
            self.assertTrue(os.path.samestat((package / "assets" / new_spelling / local.name).stat(), identity))
            after = []
            package_deployment._scan_core_entries(package, namespace=after)
            self.assertEqual(len(after), package_deployment.MAX_PACKAGE_ENTRIES)

    @unittest.skipUnless(sys.platform == "win32", "Windows read-only hard links")
    def test_managed_package_cleanup_preserves_readonly_hardlink_attributes(self):
        import py_compile
        import stat
        from tests.m14_test_support import _copy_skill, make_physical_install, refresh_test_manifest
        from task_governance_tool import package_deployment
        from task_governance_tool.state_resolver import canonical_state_paths

        with tempfile.TemporaryDirectory(prefix="") as temporary:
            root = Path(temporary)
            install = make_physical_install(root / "existing")
            repo, package = install.project_root, install.skill_root
            subprocess.run([sys.executable, "-I", "-S", "-B", str(install.entrypoint),
                            "--repo", str(repo), "setup", "--json"], check=True, capture_output=True)
            incoming = _copy_skill(root / "release", source_root=package)
            skill = incoming / "SKILL.md"
            skill.write_bytes(skill.read_bytes() + b"\n")
            refresh_test_manifest(incoming)

            scripts = package / "scripts"
            tagged = scripts / "__pycache__" / f"taskgov.{sys.implementation.cache_tag}.pyc"
            legacy = scripts / "taskgov.pyc"
            canonical_package = package_deployment.inspect_project_scope(
                repo=repo, repo_explicit=True, script_path=install.entrypoint, include_package=False,
            ).scope.skill_root
            py_compile.compile(str(canonical_package / "scripts/taskgov.py"), cfile=str(tagged), doraise=True,
                               invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
            legacy.write_bytes(tagged.read_bytes())
            aliases = (repo / "kept-tagged-cache", repo / "kept-legacy-cache")
            for path, alias in zip((tagged, legacy), aliases, strict=True):
                try:
                    os.link(path, alias)
                except OSError as exc:
                    if getattr(exc, "winerror", None) in (5, 50, 1314):
                        self.skipTest("fixture cannot create Windows hard links")
                    raise

            contents = [path.read_bytes() for path in aliases]
            for alias in aliases:
                alias.chmod(stat.S_IREAD)
                self.assertTrue(alias.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)
            self.assertEqual(package_deployment.publish(incoming, repo=repo), "published")
            self.assertEqual(package_deployment.publish(incoming, repo=repo), "already_current")
            self.assertFalse(tagged.exists())
            self.assertFalse(legacy.exists())
            self.assertFalse(canonical_state_paths(package, repo=repo).package_deployment.exists())
            self.assertEqual([path.read_bytes() for path in aliases], contents)
            for alias in aliases:
                self.assertTrue(alias.stat().st_file_attributes & stat.FILE_ATTRIBUTE_READONLY)

    @unittest.skipUnless(sys.platform == "win32", "Windows native process preparation")
    def test_changed_deployment_refuses_launch_after_standard_entry_acceptance(self):
        self.check_deployment_launch_refusal("different", "verification_unknown")
        self.check_deployment_launch_refusal("launch_first", "verification_unknown", native_launches=1)

    @unittest.skipUnless(sys.platform == "win32", "Windows native process preparation")
    def test_unreadable_deployment_refuses_launch_after_standard_entry_acceptance(self):
        self.check_deployment_launch_refusal("unknown", "runtime_unavailable")

    @unittest.skipUnless(sys.platform == "win32", "Windows native process preparation")
    def test_reparse_python_entry_refuses_launch_with_matching_file_digests(self):
        self.check_deployment_launch_refusal("reparse", "runtime_unavailable")

    def check_deployment_launch_refusal(self, comparison, reason, *, native_launches=0):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True) as (repo, scripts, cli, execute, _, _, offer, worker_env):
            before = git(repo, "rev-parse", "HEAD").stdout
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": offer, "deployment_change": comparison}, env=worker_env)
            self.assertEqual((observed["attempt_id"], observed["phase"], observed["reason"]),
                             (offer["attempt_id"], "received", reason))
            self.assertEqual(observed["native_launches"], native_launches)
            for reply in (observed["replay"], observed["replay_again"]):
                self.assertEqual((reply["attempt_id"], reply["reason"], reply["parent_may_end"]),
                                 (offer["attempt_id"], reason, False))
            self.assertEqual([event[0] for event in observed["host"]], ["prepare", "send", "receive"])
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, before)
            task = cli("task", "show", offer["task_id"], "--audit")
            self.assertEqual(task["review_evidence"]["recent_receipts"], [])
            self.assertFalse((repo / DIRECTORY / "packet.json").exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows Git environment")
    def test_standard_entry_runs_existing_git_regression_inside_windows_runner(self):
        from shutil import copyfile, copytree, ignore_patterns
        from tests.test_m242_runner_service import git

        def verification(repo):
            source = Path(__file__).resolve().parents[1]
            entrypoint = Path("tests/test_m242_runner_git.py")
            package = Path("task-governance-tool/scripts/task_governance_tool")
            (repo / entrypoint.parent).mkdir()
            copyfile(source / entrypoint, repo / entrypoint)
            copytree(source / package, repo / package, ignore=ignore_patterns("__pycache__"))
            git(repo, "add", "--", entrypoint.as_posix(), package.as_posix())
            return {
                "entrypoint": entrypoint.as_posix(),
                "argv": ["RunnerGitTests.test_staged_materialization_uses_index_bytes_and_omits_ambient_files"],
                "timeout_seconds": 180,
                "cpu_seconds": 120,
                "windows_limits": {"memory_mib": 384, "process_limit": 8},
            }

        self.check_finalization(("pass", "pass"), standard=True, verification=verification)

    @unittest.skipUnless(sys.platform == "win32", "Windows native working-directory launch")
    def test_standard_entry_with_long_step_working_directory_reads_staged_relative_input(self):
        from tests.test_m242_runner_service import git
        from task_governance_tool.state_resolver import canonical_state_paths
        from task_governance_tool.verification_runner_lifecycle import attempt_paths, verification_runner_state_paths

        def verification(repo):
            skill = repo / ".agents" / "skills" / "task-governance-tool"
            state = canonical_state_paths(skill, repo=repo)
            paths = verification_runner_state_paths(state.verification_runner_root)
            target = attempt_paths(paths, "tg_verification_runner_attempt_0000000000000000").target
            target_units = len(str(target).encode("utf-16-le")) // 2
            width, remainder = divmod(260 - target_units - 3, 3)
            parts = ("a" * width, "b" * width, "c" * (width + remainder))
            relative = "/".join(parts)
            input_path = repo.joinpath(*parts, "input.txt")
            input_path.parent.mkdir(parents=True)
            input_path.write_bytes(b"staged input")
            entrypoint = repo / "read_relative.py"
            entrypoint.write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "cwd = Path.cwd()\n"
                "assert len(str(cwd).encode('utf-16-le')) // 2 == 260\n"
                "assert cwd.samefile(Path(__file__).parent / sys.argv[1])\n"
                "assert Path('input.txt').read_bytes() == b'staged input'\n",
                encoding="utf-8",
            )
            git(repo, "add", "--", entrypoint.name, input_path.relative_to(repo).as_posix())
            input_path.write_bytes(b"unstaged input")
            return {"entrypoint": entrypoint.name, "cwd": relative, "argv": [relative]}

        self.check_finalization(("pass", "pass"), standard=True, verification=verification)

    def test_standard_entry_publishes_approved_missing_plan_once_and_completes(self):
        self.check_finalization(("pass", "pass"), standard=True, procedure="add")

    def test_standard_t1_keeps_plan_and_intent_unpublished_after_concurrent_task_change(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, procedure="add") as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            plan = scripts.parent / "config" / "verification-runner.json"
            before = plan.read_bytes()
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "probe_intake": True, "t1_writer_probe": True}, env=worker_env)
            self.assertEqual(result["t1_writes"], [{"held": False, "git_exit": 0, "writer_exit": 0, "changed": ["title"]}], result)
            self.assertFalse(result["ack"]["parent_may_end"])
            self.assertNotIn("launch", [event[0] for event in result["host"]])
            task = cli("task", "show", offer["task_id"])["task"]
            self.assertEqual((task["title"], task["review_target_generation"]), ("Changed during T1 Git observation", 0))
            self.assertEqual(plan.read_bytes(), before)
            self.assertEqual(row_counts(canonical_state_paths(scripts.parent, repo=repo).database)["verification_runner_attempts"], 0)

    def test_ordinary_t1_rechecks_current_task_and_observed_index_before_intent(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, prepare_offer=False) as (repo, scripts, cli, execute, task):
            database = canonical_state_paths(scripts.parent, repo=repo).database
            before = (repo / "check.py").read_bytes()
            for change_index in (False, True):
                result = execute(Path(__file__).resolve(), "--ordinary-t1", str(scripts), str(repo),
                    data={"task_id": task, "change_index": change_index})
                expected = {"held": False, "git_exit": 0}
                if not change_index:
                    expected.update(writer_exit=0, changed=["title"])
                self.assertEqual(result["observed"], [expected], result)
                self.assertNotEqual(result["code"], 0, result)
                self.assertEqual([error["code"] for error in result["report"]["errors"]], ["target_stale"], result)
                self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)
                self.assertEqual(row_counts(database)["verification_runner_attempts"], 0)
            (repo / "check.py").write_bytes(before)
            git(repo, "add", "--", "check.py")
            selected = cli("review", "target", "set", task, "--kind", "git_snapshot")
            self.assertEqual(selected["verification_route"], "runner_pass")
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def test_standard_entry_rejects_a_stale_packet_after_git_observation(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True, procedure="add") as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            base = git(repo, "rev-parse", "HEAD").stdout
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "probe_intake": True, "packet_writer_probe": True}, env=worker_env)
            self.assertEqual(result["packet_writes"], [{"path": DIRECTORY + "/packet.json", "held_at_git": False,
                "writer_exit": 0, "priority": "high", "changed_fields": ["priority"]}], result)
            self.assertEqual((result["phase"], result["reason"], result["preparation_id"], result["packet_exists"],
                              result["preparation_exists"]), ("received", "preparation_stale", None, False, False), result)
            self.assertNotIn("launch", [kind for kind, _ in result["host"]])
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, base)
            task = cli("task", "show", offer["task_id"])
            self.assertEqual((task["task"]["status"], task["task"]["priority"],
                              task["task"]["review_target_generation"]), ("in_progress", "high", offer["target_generation"]))
            self.assertEqual(task["review_evidence"]["current_receipts"], [])
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def test_runner_observation_allows_a_task_cutover_before_publication_intent(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True, procedure="add") as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            base = git(repo, "rev-parse", "HEAD").stdout
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": offer, "review": True, "verdicts": ["pass", "pass"],
                      "probe_intake": True, "runner_writer_probe": True}, env=worker_env)
            write, = result["runner_writes"]
            self.assertTrue(write["matched"], result)
            self.assertEqual(write["exit_code"], 0, result)
            self.assertIn("title", write["changed_fields"])
            self.assertEqual(result["finalization"], ["succeeded", "not_started", "not_started"], result)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, base)
            task = cli("task", "show", offer["task_id"])
            self.assertEqual(task["task"]["title"], "Changed after the Runner observation")
            self.assertGreater(task["task"]["review_target_generation"], offer["target_generation"])
            self.assertNotEqual(task["task"]["status"], "done")
            self.assertEqual(task["completion_history"]["total"], 0)
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def test_standard_entry_with_changed_approval_leaves_the_plan_empty(self):
        with self.prepared_case(0, standard=True, procedure="add") as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            plan_path = scripts.parent / "config" / "verification-runner.json"
            original = plan_path.read_bytes()
            task = offer["task_id"]
            cli("task", "edit", task, "--verification-procedure-from-stdin", data={
                "kind": "inline", "draft": {"version": 2, "steps": [{
                    "step_id": "different", "mode": "script", "entrypoint": "different.py", "argv": [],
                    "cwd": ".", "timeout_seconds": 20, "cpu_seconds": 10,
                    "windows_limits": {"memory_mib": 192, "process_limit": 2}, "output_byte_limit": 1048576,
                }]},
            })
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                             data={"offer": offer, "probe_intake": True}, env=worker_env)
            self.assertFalse(result["ack"]["parent_may_end"])
            self.assertNotIn("launch", [event[0] for event in result["host"]])
            self.assertEqual(plan_path.read_bytes(), original)
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)

    def test_manual_verification_and_completion_do_not_write_a_missing_plan(self):
        from tests.test_m242_runner_service import git

        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, _, task = case
            plan_path = scripts.parent / "config" / "verification-runner.json"
            before = plan_path.read_bytes(), plan_path.stat().st_mtime_ns
            selected = cli("review", "target", "set", task, "--kind", "git_snapshot")
            self.assertEqual(selected["verification_route"], "receipt_required")
            subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True, timeout=10)
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation",
                str(selected["task"]["review_target_generation"]))
            for reviewer in ("manual-fixture-a", "manual-fixture-b"):
                cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent",
                    "--verdict", "pass", "--summary", "Controlled review fixture",
                    "--reviewer-class", "human", "--model-state", "not_applicable",
                    "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness",
                    "--review-method", "review_packet_inspection")
            git(repo, "commit", "--quiet", "-m", "Verify manual completion")
            commit = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
            result = cli("task", "complete", task, "--verification-complete", "--review-complete",
                         "--completion-evidence-kind", "git_commit", "--completion-revision", commit)
            self.assertEqual(result["task"]["status"], "done")
            self.assertEqual((plan_path.read_bytes(), plan_path.stat().st_mtime_ns), before)

    def test_manual_completion_requires_each_gate_and_adds_only_completion(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, execute, task = case
            paths = canonical_state_paths(scripts.parent, repo=repo)
            plan = scripts.parent / "config/verification-runner.json"
            plan_before = plan.read_bytes(), plan.stat().st_mtime_ns
            git(repo, "commit", "--quiet", "-m", "Publish the approved manual target")
            revision = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
            selected = cli("review", "target", "set", task, "--kind", "git_commit", "--revision", revision)
            self.assertEqual(selected["verification_route"], "receipt_required")
            arguments = ("task", "complete", task, "--verification-complete", "--review-complete",
                         "--completion-evidence-kind", "git_commit", "--completion-revision", revision, "--json")

            def effects():
                with closing(sqlite3.connect(paths.database)) as connection:
                    receipts = connection.execute("SELECT review_receipt_id FROM review_receipts ORDER BY review_receipt_id").fetchall()
                return (row_counts(paths.database), receipts, git(repo, "show-ref", "--head").stdout,
                        paths.review_wait_names(), (repo / "reviews").exists())

            before = effects()
            missing = execute(scripts / "taskgov.py", *arguments, expected_code=1)
            self.assertEqual(missing["errors"][0]["code"], "verification_receipt_required")
            self.assertEqual(effects(), before)
            self.assertEqual(cli("task", "show", task)["completion_history"]["total"], 0)
            subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True, timeout=10)
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(selected["task"]["review_target_generation"]))
            before = effects()
            missing = execute(scripts / "taskgov.py", *arguments, expected_code=1)
            self.assertEqual(missing["errors"][0]["code"], "review_receipts_insufficient")
            self.assertEqual(effects(), before)
            self.assertEqual(cli("task", "show", task)["completion_history"]["total"], 0)
            for reviewer in ("manual-fixture-a", "manual-fixture-b"):
                cli("review", "receipt", "add", task, "--reviewer", reviewer, "--kind", "independent",
                    "--verdict", "pass", "--summary", "Controlled review fixture",
                    "--reviewer-class", "human", "--model-state", "not_applicable",
                    "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness", "--review-method", "review_packet_inspection")
            before = effects()
            done = execute(scripts / "taskgov.py", *arguments)["data"]
            self.assertEqual(done["task"]["status"], "done")
            self.assertEqual(effects(), before)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
            self.assertEqual(cli("task", "show", task)["completion_history"]["total"], 1)
            self.assertEqual((plan.read_bytes(), plan.stat().st_mtime_ns), plan_before)

    def test_standard_successor_issues_two_reviews_after_three_manual_passes(self):
        self.check_standard_successor_after_manual_completion("git_commit", reviews=3, next_reviews=True)

    def test_standard_successor_issues_two_reviews_after_an_unselected_approved_fallback(self):
        self.check_standard_successor_after_manual_completion("git_commit", approved_fallback=True, next_reviews=True)

    def test_standard_successor_holds_direct_manual_snapshot_without_runner_origin(self):
        self.check_standard_successor_after_manual_completion("git_snapshot", missing_origin=True)

    def test_standard_successor_rejects_a_completed_manual_snapshot_with_only_a_new_base(self):
        self.check_standard_successor_after_manual_completion(
            "git_snapshot", next_reviews=True, repeat_material=True)

    def test_standard_successor_after_a_manual_external_completion(self):
        self.check_standard_successor_after_manual_completion("external_revision")

    def test_standard_successor_after_a_typed_manual_completion_keeps_its_unused_offer(self):
        self.check_standard_successor_after_manual_completion("external_revision", retain_unused_offer=True)

    def test_standard_successor_keeps_an_unused_offer_from_the_same_parents_old_execution(self):
        self.check_standard_successor_after_manual_completion(
            "external_revision", retain_unused_offer=True, restart_execution=True)

    def test_standard_successor_after_a_manual_no_change_completion(self):
        self.check_standard_successor_after_manual_completion("diff_fingerprint")

    def test_standard_successor_after_two_mechanical_waivers_and_tier_increase(self):
        self.check_standard_successor_after_manual_completion("diff_fingerprint", reviews=0, mechanical_waivers=2)

    def check_standard_successor_after_manual_completion(self, target_kind, *, reviews=2, next_reviews=False,
                                                         approved_fallback=False, mechanical_waivers=0,
                                                         retain_unused_offer=False, restart_execution=False,
                                                         repeat_material=False, missing_origin=False):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            repo, scripts, cli, execute, task = case
            paths = canonical_state_paths(scripts.parent, repo=repo)
            if retain_unused_offer:
                from task_governance_tool.delegated_verification_repository import DelegationRepository

                old_offer = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                    "--directory", DIRECTORY, "--commit-message", COMMIT_SUBJECT, "--reviewer-model", "fixture",
                    "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot")
                self.assertEqual(old_offer["status"], "awaiting_host_hook")
                old = DelegationRepository(paths.delegated_verification_store(PARENT, task, old_offer["target_generation"]))
                original, original_bytes = old.read(), old.path.read_bytes()
                self.assertEqual(original.phase, "offered")
                if restart_execution:
                    cli("task", "edit", task, "--status", "blocked", "--blocked-reason", "The original work ended")
                    cli("task", "edit", task, "--status", "ready")
                    cli("task", "edit", task, "--status", "in_progress")
                    owner = cli("task", "show", task, "--read-only")["task"]["ownership"]
                    self.assertEqual(owner["owner_session_id"], PARENT)
                    self.assertNotEqual(owner["execution_id"], original.offer.basis.execution_id)
            if mechanical_waivers:
                cli("task", "edit", task, "--review-tier", "0", "--review-tier-change-reason", "Mechanical old target")
            if target_kind != "git_snapshot":
                git(repo, "commit", "--quiet", "-m", "Publish the manual verification target")
            head = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
            revision = {"git_snapshot": (), "git_commit": ("--revision", head),
                        "external_revision": ("--revision", "external-release-17"),
                        "diff_fingerprint": ("--revision", "sha256:" + sha256(b"").hexdigest())}[target_kind]
            selected = cli("review", "target", "set", task, "--kind", target_kind, *revision)
            generation = selected["task"]["review_target_generation"]
            if missing_origin:
                # Model a retained legacy capture, before the native writer
                # recorded positive non-Runner origin. Never backfill that fact.
                with closing(sqlite3.connect(paths.database)) as legacy, legacy:
                    legacy.setconfig(sqlite3.SQLITE_DBCONFIG_ENABLE_TRIGGER, False)
                    legacy.execute("UPDATE artifact_manifests SET integrated_subject_reference=NULL "
                                   "WHERE task_id=? AND target_generation=?", (task, generation))
            if retain_unused_offer:
                self.assertEqual(generation, old_offer["target_generation"])
            if target_kind in ("git_snapshot", "git_commit"):
                self.assertEqual(selected["verification_route"], "receipt_required")
            if repeat_material:
                old_diff = git(repo, "diff", "--cached", "--raw", "--no-abbrev").stdout
            subprocess.run([sys.executable, str(repo / "check.py")], cwd=repo, check=True, timeout=10)
            cli("verification", "receipt", "add", task, "--result", "pass", "--duration-ms", "1",
                "--scope-coverage", "full", "--expected-target-generation", str(generation))
            old_receipts = set()
            for reviewer in range(mechanical_waivers):
                record = cli("review", "receipt", "add", task, "--reviewer", f"mechanical-{reviewer}",
                    "--kind", "not_required", "--verdict", "not_required", "--summary", "Mechanical old target")
                old_receipts.add(record["receipt"]["review_receipt_id"])
            fallback_id = None
            if approved_fallback:
                record = cli("review", "receipt", "add", task, "--reviewer", "approved-manual-fallback",
                    "--kind", "self_review_fallback", "--verdict", "pass", "--summary", "Controlled self-review",
                    "--user-approved", "--reviewer-class", "human", "--model-state", "not_applicable",
                    "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness", "--review-method", "review_packet_inspection")
                fallback_id = record["receipt"]["review_receipt_id"]
            for slot in range(reviews):
                record = cli("review", "receipt", "add", task, "--reviewer", f"manual-fixture-{slot}", "--kind", "independent",
                    "--verdict", "pass", "--summary", "Controlled independent review",
                    "--reviewer-class", "human", "--model-state", "not_applicable",
                    "--skill-state", "not_applicable", "--context-relation", "external_context",
                    "--review-profile", "general", "--review-lens", "correctness",
                    "--review-method", "review_packet_inspection")
                old_receipts.add(record["receipt"]["review_receipt_id"])
            self.assertEqual(len(old_receipts), reviews + mechanical_waivers)
            if target_kind == "git_snapshot":
                git(repo, "commit", "--quiet", "-m", "Publish the manual verification target")
                head = git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip()
            if target_kind == "external_revision":
                evidence = ("external_revision", "--completion-revision", revision[1],
                            "--completion-evidence-reason", "Approved external release", "--external-revision-approved")
            elif target_kind == "diff_fingerprint":
                evidence = ("commit_not_required",)
            else:
                evidence = ("git_commit", "--completion-revision", head)
            done = cli("task", "complete", task, "--verification-complete", "--review-complete",
                       "--completion-evidence-kind", *evidence)
            self.assertEqual(done["task"]["status"], "done")
            completed = cli("task", "show", task, "--read-only")
            self.assertEqual((completed["task"]["completion_evidence_kind"], completed["completion_history"]["total"]),
                             (evidence[0], 1))
            if approved_fallback:
                audit = cli("task", "show", task, "--audit", "--read-only")
                cycle, = audit["completion_history"]["cycles"]
                self.assertEqual(cycle["gate_basis"]["kind"], "independent_passes")
                self.assertEqual(set(cycle["gate_basis"]["qualifying_receipt_ids"]), old_receipts)
                self.assertNotIn(fallback_id, old_receipts)
                old_receipts.add(fallback_id)
            if mechanical_waivers:
                audit = cli("task", "show", task, "--audit", "--read-only")
                cycle, = audit["completion_history"]["cycles"]
                chosen, = cycle["gate_basis"]["qualifying_receipt_ids"]
                self.assertEqual(cycle["gate_basis"]["kind"], "not_required")
                self.assertIn(chosen, old_receipts)
            cli("task", "edit", task, "--status", "in_progress", "--reopen-reason", "Verify the next change")
            reopened = cli("task", "show", task, "--read-only")
            self.assertEqual((reopened["task"]["review_target_generation"], reopened["completion_history"]["total"]),
                             (generation + 1, 1))
            if mechanical_waivers:
                cli("task", "edit", task, "--review-tier", "2", "--review-tier-change-reason", "Review the new target")
                reopened = cli("task", "show", task, "--read-only")
                self.assertEqual(reopened["task"]["review_tier"], 2)
            worker_env = {name: value for name, value in os.environ.items() if name != "CODEX_THREAD_ID"}
            shell_env = {**worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL}
            if repeat_material:
                git(repo, "revert", "--no-edit", head)
                git(repo, "restore", "--source", head, "--staged", "--worktree", "--", "check.py")
                self.assertEqual(git(repo, "diff", "--cached", "--raw", "--no-abbrev").stdout, old_diff)
                new_base = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
                self.assertNotEqual(new_base, selected["task"]["review_target_base_revision"])
                before = (row_counts(paths.database), paths.review_wait_names())
                denied = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                    "--directory", "reviews/repeated-manual-material", "--commit-message", "Review the new work",
                    "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot",
                    env={**shell_env, "CODEX_TOOL_CALL_ID": SUCCESSOR_CALL + "_same_material"}, expected_code=1)
                self.assertEqual(denied["code"], "review_target_mismatch", denied)
                self.assertEqual((row_counts(paths.database), paths.review_wait_names()), before)
                head = new_base
            status = 0 if next_reviews else 17
            (repo / "check.py").write_text(f"# Verify the new stage\nraise SystemExit({status})\n", encoding="utf-8")
            git(repo, "add", "--", "check.py")
            before = row_counts(paths.database)
            if retain_unused_offer:
                self.assertEqual(before["verification_runner_attempts"], 0)
            if missing_origin:
                self.assertEqual(target_kind, "git_snapshot")
                self.assertEqual(before["verification_runner_attempts"], 0)
                effects = paths.review_wait_names(), git(repo, "show-ref", "--head").stdout
                refused = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                    "--directory", "reviews/successor", "--commit-message", "Verify the next change",
                    "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot",
                    env=shell_env, expected_code=1)
                self.assertEqual(refused["code"], "historical_runner_record_missing")
                self.assertIn("manual completion procedure", refused["next_action"])
                self.assertEqual(row_counts(paths.database), before)
                self.assertEqual((paths.review_wait_names(), git(repo, "show-ref", "--head").stdout), effects)
                return
            offer = execute(scripts / "review_handoff.py", "prepare-finalization", "--repo", str(repo),
                "--directory", "reviews/successor", "--commit-message", "Verify the next change",
                "--reviewer-model", "fixture", "--reviewer-effort", "high", "target", task, "--kind", "git_snapshot",
                env=shell_env)
            self.assertEqual((offer["status"], offer["target_generation"]),
                             ("awaiting_host_hook", reopened["task"]["review_target_generation"] + 1))
            self.assertEqual(row_counts(paths.database), before)
            options = {"review": True, "verdicts": ["pass", "changes_requested"]} if next_reviews else {"receipt_pending": True}
            result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo), env=worker_env,
                data={"offer": offer, "intake_turn": SUCCESSOR_TURN, "entry_call": SUCCESSOR_CALL, **options})
            self.assertTrue(result["ack"]["parent_may_end"], result)
            self.assertEqual((result["runner"], result["origin"]), ("pass" if next_reviews else "fail", SUCCESSOR_TURN))
            reviewers = {value for action, value in result["host"] if action == "launch"}
            self.assertEqual(len(reviewers), 2 if next_reviews else 0)
            if next_reviews:
                report, = result["reports"]
                self.assertEqual({receipt["reviewer_key"] for receipt in report["reviews"]["current_receipts"]}, reviewers)
                self.assertTrue(old_receipts.isdisjoint(report["registered_receipt_ids"]))
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"],
                             before["verification_runner_attempts"] + 1)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout.decode("ascii").strip(), head)
            self.assertEqual(cli("task", "show", task)["completion_history"]["total"], 1)
            if retain_unused_offer:
                self.assertEqual((old.read(), old.path.read_bytes()), (original, original_bytes))

    def test_native_runner_requires_plan_steps_to_match_current_procedure(self):
        with self.prepared_case(0, standard=True, procedure="add", prepare_offer=False) as case:
            _, scripts, cli, execute, task = case
            step = {"step_id": "check", "mode": "script", "entrypoint": "check.py", "argv": [],
                    "cwd": ".", "timeout_seconds": 20, "cpu_seconds": 10,
                    "windows_limits": {"memory_mib": 192, "process_limit": 2}, "output_byte_limit": 1048576}
            cli("task", "edit", task, "--runner-plan-action", "replace", data={"version": 2, "steps": [step]})
            cli("task", "edit", task, "--verification-procedure-from-stdin", data={
                "kind": "inline", "draft": {"version": 2, "steps": [{**step, "timeout_seconds": 15}]},
            })
            refused = execute(scripts / "taskgov.py", "review", "target", "set", task, "--kind", "git_snapshot",
                              "--json", expected_code=2)
            self.assertEqual(refused["errors"][0]["code"], "plan_procedure_mismatch")
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)

    def test_standard_entry_verification_failure_never_starts_reviews_or_commits(self):
        from tests.test_m242_runner_service import git
        with self.prepared_case(6, standard=True, procedure="edit") as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            base = git(repo, "rev-parse", "HEAD").stdout
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer":offer}, env=worker_env)
            self.assertEqual((observed["runner"], observed["runner_reason"], observed["phase"]),
                             ("fail", "step_nonzero", "received"))
            self.assertEqual([event[0] for event in observed["host"]], ["prepare", "send", "receive"])
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, base)
            self.assertEqual(cli("task", "show", offer["task_id"])["task"]["status"], "in_progress")
            plan_path = scripts.parent / "config" / "verification-runner.json"
            entry, = json.loads(plan_path.read_bytes())["entries"]
            self.assertEqual(entry["task_id"], offer["task_id"])

    def test_standard_explicit_rereview_launches_new_reviewers_once_for_unchanged_snapshot(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, _, execute, helper, args, original, environment = case
            tree = git(repo, "write-tree").stdout
            database = canonical_state_paths(scripts.parent, repo=repo).database
            def reserve(arguments, call, code=0):
                return execute(helper, *arguments, expected_code=code, env={
                    **environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})
            def run(offer, call):
                return execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                    data={"offer": offer, "entry_call": call, "review": True,
                          "verdicts": ["changes_requested", "unable_to_review"]}, env=environment)
            def assert_hook_replay(offer, call, registered):
                replayed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                    data={"offer": offer, "entry_call": call, "probe_intake": True}, env=environment)
                self.assertEqual(replayed["ack"]["attempt_id"], offer["attempt_id"])
                self.assertEqual(replayed["host"], [])
                report = replayed["ack"]["finalization"]
                self.assertEqual(report["registered_receipt_ids"], registered)
                self.assertEqual(report["observed_registered_receipt_ids"], registered)
            fresh = tuple("reviews/rereview" if item == DIRECTORY else item for item in args)
            selected = ("--rereview-of-generation", str(original["target_generation"]))
            explicit = (*fresh, *selected)
            self.assertFalse(reserve(explicit, "call_before_review", 1)["ok"])
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 0)
            first = run(original, ENTRY_CALL)
            self.assertEqual(reserve(args, "call_repeat_first"), original)
            assert_hook_replay(original, "call_repeat_first", first["reports"][0]["registered_receipt_ids"])
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)
            reserved = reserve((*args, *selected), "call_rereview_in_original_directory", 1)
            self.assertEqual(reserved["code"], "handoff_directory_reserved", reserved)
            self.assertFalse(reserve(fresh, "call_missing_rereview_selector", 1)["ok"])
            second = reserve(explicit, "call_explicit_rereview")
            self.assertEqual(second["target_generation"], original["target_generation"] + 1)
            self.assertNotEqual(second["attempt_id"], original["attempt_id"])
            self.assertEqual(reserve(explicit, "call_repeat_pending_rereview"), second)
            self.assertFalse(reserve(fresh, "call_repeat_without_rereview_selector", 1)["ok"])
            reviewed = run(second, "call_explicit_rereview")
            self.assertEqual(reserve(explicit, "call_repeat_settled_rereview"), second)
            assert_hook_replay(second, "call_repeat_settled_rereview", reviewed["reports"][0]["registered_receipt_ids"])
            third_args = tuple("reviews/third" if item == DIRECTORY else item for item in args)
            third_args += ("--rereview-of-generation", str(second["target_generation"]))
            third = reserve(third_args, "call_third_rereview")
            self.assertEqual(third["target_generation"], second["target_generation"] + 1)
            final = run(third, "call_third_rereview")
            self.assertEqual(len({row["attempt_id"] for row in (original, second, third)}), 3)
            for prior_args, prior_offer, replay_call, report in (
                    (explicit, second, "call_historical_second", reviewed["reports"][0]),
                    (args, original, "call_historical_first", first["reports"][0])):
                self.assertEqual(reserve(prior_args, replay_call), prior_offer)
                expected_ids = report["registered_receipt_ids"]
                self.assertTrue(set(expected_ids).isdisjoint(final["reports"][0]["registered_receipt_ids"]))
                assert_hook_replay(prior_offer, replay_call, expected_ids)
            missing = repo / DIRECTORY / "review-1.json"
            preserved = missing.with_suffix(".retained")
            missing.rename(preserved)
            try:
                call = "call_historical_original_unavailable"
                self.assertEqual(reserve(args, call), original)
                replayed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                    data={"offer": original, "entry_call": call, "probe_intake": True}, env=environment)
                self.assertEqual(replayed["ack"]["attempt_id"], original["attempt_id"])
                self.assertEqual(replayed["ack"]["finalization"]["blocking_code"], "finalization_registration_unknown")
                self.assertEqual(replayed["ack"]["finalization"]["registered_receipt_ids"], [])
                self.assertIsNone(replayed["ack"]["finalization"]["observed_registered_receipt_ids"])
                self.assertEqual(replayed["host"], [])
            finally:
                preserved.rename(missing)
            collision = reserve((*args, "--rereview-of-generation", str(third["target_generation"])),
                                "call_fourth_using_first_directory", 1)
            self.assertEqual(collision["code"], "handoff_directory_reserved", collision)
            self.assertIn("未使用の別の保存先名", collision["message"])
            self.assertEqual(reserve(fresh, "call_historical_missing_selector", 1)["code"], "review_target_mismatch")
            reviewers = [identity for result in (first, reviewed, final) for kind, identity in result["host"] if kind == "launch"]
            self.assertEqual(len(reviewers), 6)
            self.assertEqual(len(set(reviewers)), 6)
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 3)
            self.assertEqual(git(repo, "write-tree").stdout, tree)

    def test_standard_explicit_rereview_accepts_a_settled_recovered_predecessor(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, _, execute, helper, args, original, environment = case
            tree = git(repo, "write-tree").stdout
            head = git(repo, "rev-parse", "HEAD").stdout
            database = canonical_state_paths(scripts.parent, repo=repo).database
            entry = (Path(__file__).resolve(), "--installed", str(scripts), str(repo))
            verdicts = ["changes_requested", "unable_to_review"]
            recovered = execute(*entry, data={"offer": original, "review": True,
                                                "recover_preparation": True, "verdicts": verdicts}, env=environment)
            report = recovered["report"]
            self.assertEqual((report["stages"]["registration"], report["stages"]["commit"], report["stages"]["completion"]),
                             ("succeeded", "not_started", "not_started"))
            self.assertEqual(len(report["registered_receipt_ids"]), 2)
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)
            def reserve(arguments, call):
                return execute(helper, *arguments, env={**environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})
            self.assertEqual(reserve(args, "call_replay_recovered_target"), original)
            replayed = execute(*entry, data={"offer": original, "entry_call": "call_replay_recovered_target",
                                             "probe_intake": True}, env=environment)
            self.assertEqual(replayed["ack"]["attempt_id"], original["attempt_id"])
            self.assertEqual(replayed["ack"]["finalization"]["registered_receipt_ids"], report["registered_receipt_ids"])
            self.assertEqual(replayed["host"], [])
            fresh = tuple("reviews/after-recovery" if item == DIRECTORY else item for item in args)
            fresh += ("--rereview-of-generation", str(original["target_generation"]))
            newer = reserve(fresh, "call_fresh_after_recovery")
            self.assertEqual(newer["target_generation"], original["target_generation"] + 1)
            self.assertNotEqual(newer["attempt_id"], original["attempt_id"])
            verified = execute(*entry, data={"offer": newer, "entry_call": "call_fresh_after_recovery",
                                              "review": True, "verdicts": verdicts}, env=environment)
            self.assertEqual((verified["runner"], verified["phase"]), ("pass", "received"))
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 2)
            reviewers = [identity for result in (recovered, verified) for kind, identity in result["host"] if kind == "launch"]
            self.assertEqual((len(reviewers), len(set(reviewers))), (4, 4))
            self.assertEqual(git(repo, "write-tree").stdout, tree)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)

    def test_standard_explicit_rereview_rechecks_the_predecessor_after_external_git(self):
        from task_governance_tool.state_resolver import canonical_state_paths
        from tests.test_m242_runner_service import row_counts

        probe = r"""
import json
from pathlib import Path
import subprocess
import sys
scripts, task, *arguments = sys.argv[1:]
scripts = Path(scripts)
sys.path.insert(0, str(scripts))
from task_governance_tool import review_finalization, review_handoff
from task_governance_tool.review_effect_scope import task_effect_is_held
check_registration = review_finalization.Finalizer._require_registration
run = subprocess.run
observed = []
registration_active = False

def check(*args, **kwargs):
    global registration_active
    registration_active = True
    try:
        return check_registration(*args, **kwargs)
    finally:
        registration_active = False

def observe_git(command, *args, **kwargs):
    result = run(command, *args, **kwargs)
    if registration_active and not observed and "check-ignore" in command and "--quiet" in command:
        writer = run([sys.executable, "-I", "-S", "-B", str(scripts / "taskgov.py"), "task", "edit",
                      task, "--priority", "low", "--json"], capture_output=True, timeout=55)
        observed.append({"git": result.returncode, "task_effect": task_effect_is_held(),
                         "writer": writer.returncode, "errors": json.loads(writer.stdout)["errors"]})
    return result

review_finalization.Finalizer._require_registration = check
subprocess.run = observe_git
code = review_handoff.main(arguments)
print(json.dumps(observed), file=sys.stderr)
raise SystemExit(code)
"""
        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, args, original, environment = case
            task = original["task_id"]
            generation = original["target_generation"]
            predecessor = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": original, "review": True,
                      "verdicts": ["changes_requested", "unable_to_review"]}, env=environment)
            self.assertEqual((predecessor["runner"], predecessor["phase"], predecessor["receipt"]),
                             ("pass", "received", RECEIPT), predecessor)
            current = cli("task", "show", task)["task"]
            self.assertNotEqual(current["priority"], "low")
            directory = "reviews/rereview-external-git"
            fresh = tuple(directory if item == DIRECTORY else item for item in args)
            fresh += ("--rereview-of-generation", str(generation))
            caller = {**environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": "rereview_external_git"}
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", probe, str(scripts), task, *fresh],
                                    cwd=repo, env=caller, capture_output=True, timeout=120)
            response = json.loads(result.stdout)
            self.assertNotEqual(result.returncode, 0, response)
            self.assertEqual(json.loads(result.stderr.splitlines()[-1]),
                             [{"git": 0, "task_effect": False, "writer": 0, "errors": []}])
            after = cli("task", "show", task)["task"]
            self.assertEqual((after["priority"], after["review_target_generation"]), ("low", generation))
            paths = canonical_state_paths(scripts.parent, repo=repo)
            self.assertFalse(paths.delegated_verification_store(PARENT, task, generation + 1).exists())
            self.assertFalse((repo / directory).exists())
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
            cli("task", "edit", task, "--priority", current["priority"])
            ready = execute(helper, *fresh, env={**caller, "CODEX_TOOL_CALL_ID": "rereview_expected_predecessor"})
            self.assertEqual((ready["status"], ready["target_generation"]), ("awaiting_host_hook", generation + 1))
            self.assertTrue(paths.delegated_verification_store(PARENT, task, generation + 1).exists())
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)

    def test_standard_explicit_rereview_refuses_unconfirmed_predecessor_notice(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, _, execute, helper, args, original, environment = case
            prior = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                data={"offer": original, "review": True, "delivery_unknown": True,
                      "verdicts": ["changes_requested", "unable_to_review"]}, env=environment)
            self.assertEqual((prior["runner"], prior["phase"], prior["replay"]["transport"], prior["receipt"]),
                             ("pass", "sent", "unknown", None))
            next_directory = "reviews/unconfirmed-predecessor"
            fresh = tuple(next_directory if item == DIRECTORY else item for item in args)
            denied = execute(helper, *fresh, "--rereview-of-generation", str(original["target_generation"]),
                expected_code=1, env={**environment, "CODEX_THREAD_ID": PARENT,
                                      "CODEX_TOOL_CALL_ID": "call_unconfirmed_predecessor"})
            self.assertEqual((denied["ok"], denied["code"]), (False, "review_target_mismatch"), denied)
            self.assertFalse((repo / next_directory).exists())
            database = canonical_state_paths(scripts.parent, repo=repo).database
            self.assertEqual(row_counts(database)["verification_runner_attempts"], 1)

    def rereview_selected_reviewer(self, repo, scripts, offer):
        from task_governance_tool import review_continuation_handoff_repository as core
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_handoff_scope import resolve
        from task_governance_tool.session_identity import CallerIdentity

        with patch("task_governance_tool.review_handoff_scope.__file__",
                   str(scripts / "task_governance_tool/review_handoff_scope.py")):
            scope = resolve(repo, writing=False)
        task, generation = offer["task_id"], offer["target_generation"]
        finalization = FinalizationRepository(scope.paths.review_finalization_store(PARENT, task, generation))
        state = core.read_state(scope.target, task, CallerIdentity(PARENT))
        selected = next(row for row in state.heads if row.verdict == "changes_requested")
        reviewer = dict(session_id=selected.session_id, action="reassess", prior_receipt_id=selected.receipt_id,
                        reason="Reassess the unchanged snapshot after a missing explanation.")
        initial = finalization.read_initial_observation()
        _, turn, status = next(row for row in initial.reviewer_observations if row[0] == selected.session_id)
        self.assertEqual(status, "completed")
        return scope, finalization, reviewer, turn

    def test_standard_rereview_after_direct_continuation_and_recovered_original_replay(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool import delegated_verification
        from task_governance_tool.review_wait_runtime.request_repository import RequestRecord, RequestRepository

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, args, original, environment = case
            task, generation = original["task_id"], original["target_generation"]
            entry = (Path(__file__).resolve(), "--installed", str(scripts), str(repo))
            continuations = (Path(__file__).resolve(), "--continuation-hook", str(scripts), str(repo))
            verdicts = ["changes_requested", "unable_to_review"]
            head = git(repo, "rev-parse", "HEAD").stdout
            tree = git(repo, "write-tree").stdout

            def run(offer, call, **options):
                return execute(*entry, data={"offer": offer, "entry_call": call, **options}, env=environment)

            def shell(arguments, call, code=0, data=None):
                return execute(helper, *arguments, expected_code=code, data=data,
                               env={**environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})

            recovered = run(original, ENTRY_CALL, review=True, recover_preparation=True,
                            original_failure_pending=True, verdicts=verdicts)
            initial_ids = recovered["report"]["registered_receipt_ids"]
            self.assertEqual(len(initial_ids), 2)
            scope, finalization, reviewer, first_turn = self.rereview_selected_reviewer(repo, scripts, original)
            key = (PARENT, task, generation)
            initial_journal = delegated_verification._journal(scope.paths, *key)
            initial = initial_journal.read()
            recovery_journal = delegated_verification._recovered_journal(scope.paths, initial.offer)
            recovery = recovery_journal.read()
            self.assertEqual((initial.phase, initial.transport, recovery.phase, recovery.receipt),
                             ("sent", "unknown", "received", RECOVERY_RECEIPT))
            self.assertNotEqual(initial.offer.notification_id, recovery.offer.notification_id)
            initial_counts = row_counts(scope.paths.database)

            next_directory = "reviews/after-continuation"
            fresh = tuple(next_directory if item == DIRECTORY else item for item in args)
            fresh += ("--rereview-of-generation", str(generation))
            self.assertEqual(shell(fresh, "call_pending_original_notice", code=1)["code"], "review_target_mismatch")
            self.assertEqual(row_counts(scope.paths.database), initial_counts)

            continued = shell(("continue", "--repo", str(repo), "--task-id", task, "--target-generation",
                               str(generation), "--directory", "reviews/continued"),
                              "call_continue_reassessment", data=dict(version=1, reviewers=[reviewer]))["handoff"]
            continuation_id = continued["continuation_id"]
            self.assertEqual(finalization.read().continuation_id, continuation_id)
            request = RequestRepository(scope.paths.review_wait_request_store(PARENT, task))
            self.assertEqual(request.read(), (0, None))
            self.assertEqual(request.read_rounds()[-1].continuation_id, continuation_id)
            self.assertEqual(shell(args, "call_replay_with_pending_original_notice"), original)
            old_reply = run(original, "call_replay_with_pending_original_notice", probe_intake=True)
            self.assertEqual(old_reply["host"], [])
            ack = old_reply["ack"]
            self.assertEqual((ack["attempt_id"], ack["preparation_id"], ack["acknowledged_turn"],
                              ack["transport"], ack["parent_may_end"]),
                             (original["attempt_id"], recovery.preparation_id, RECOVERY_RECEIPT, "accepted", False))
            self.assertEqual(ack["finalization"]["registered_receipt_ids"], initial_ids)
            self.assertEqual(ack["finalization"]["observed_registered_receipt_ids"], initial_ids)
            self.assertNotIn("continuation_id", ack["finalization"])
            self.assertEqual(initial_journal.read(), initial)
            self.assertEqual(recovery_journal.read(), recovery)

            actor = reviewer["session_id"]
            continuation_turn = str(uuid4())
            armed = execute(*continuations, data=dict(task_id=task, actor=actor, reviewer_turn=first_turn, arm=True),
                            env=environment)
            self.assertEqual(armed.get("status"), "armed", armed)
            collected = execute(*continuations, data=dict(task_id=task, actor=actor, reviewer_turn=continuation_turn),
                                env=environment)
            self.assertEqual(collected.get("collected"), [1], collected)
            resume_call = "call_resume_reassessment"
            resume = shell(("prepare-finalization", "--repo", str(repo), "resume", task, "--target-generation",
                            str(generation), "--continuation-id", continuation_id), resume_call)
            self.assertEqual((resume["status"], resume["parent_may_end"]), ("awaiting_host_hook", False))
            direct = execute(*continuations, data=dict(task_id=task, actor=actor, reviewer_turn=continuation_turn,
                                                       resume_call=resume_call), env=environment)
            self.assertIn("finalization", direct, direct)
            current_report = direct["finalization"]
            self.assertEqual((direct["parent_may_end"], current_report["continuation_id"],
                              current_report["stages"]),
                             (False, continuation_id, dict(registration="succeeded", commit="not_started",
                                                          completion="not_started")))
            self.assertEqual(len(current_report["registered_receipt_ids"]), 1)
            self.assertTrue(set(current_report["registered_receipt_ids"]).isdisjoint(initial_ids))
            self.assertEqual(request.read(), (0, None))
            self.assertEqual(recovery_journal.read(), recovery)
            self.assertEqual(shell(fresh, "call_still_pending_original_notice", code=1)["code"],
                             "review_target_mismatch")

            # The bounded Desktop peer exposed the previously attempted notice's
            # matching parent receipt. Record only its normal monotone observation.
            initial_journal.advance(initial, "received", str(uuid4()))
            round_record = request.read_rounds()[-1]
            with request.serial() as lease:
                request.append(lease, RequestRecord(round_record.wait_basis_digest, RECEIPT,
                    ((actor, continuation_turn),), continuation_id=continuation_id,
                    continuation_sequence=continued["continuation_sequence"]))
            creating = shell(fresh, "call_creating_continuation_wait", code=1)
            self.assertEqual(creating["code"], "review_continuation_effect_unknown", creating)
            settle_continuation_wait(self, request, scope.paths, finalization.read().basis, actor, continuation_turn,
                                     lambda call, code: shell(fresh, call, code=code))
            self.assertEqual(row_counts(scope.paths.database), initial_counts)
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], generation)
            self.assertFalse((repo / next_directory).exists())

            newer = shell(fresh, "call_rereview_after_cleanup")
            self.assertEqual(newer["target_generation"], generation + 1)
            self.assertNotEqual(newer["attempt_id"], original["attempt_id"])
            verified = run(newer, "call_rereview_after_cleanup", review=True, verdicts=verdicts)
            self.assertEqual((verified["runner"], verified["phase"]), ("pass", "received"))
            self.assertTrue(set(initial_ids).isdisjoint(verified["reports"][0]["registered_receipt_ids"]))
            saved_counts = row_counts(scope.paths.database)
            self.assertEqual(shell(args, "call_original_after_successor"), original)
            old_reply = run(original, "call_original_after_successor", probe_intake=True)
            self.assertEqual(old_reply["host"], [])
            self.assertEqual(old_reply["ack"]["attempt_id"], original["attempt_id"])
            self.assertEqual(old_reply["ack"]["finalization"]["observed_registered_receipt_ids"], initial_ids)
            physical = repo / DIRECTORY / "review-1.json"
            preserved = physical.with_suffix(".retained")
            physical.rename(preserved)
            try:
                self.assertEqual(shell(args, "call_missing_original_after_successor"), original)
                missing = run(original, "call_missing_original_after_successor", probe_intake=True)
                self.assertEqual((missing["host"], missing["ack"]["attempt_id"]), ([], original["attempt_id"]))
                report = missing["ack"]["finalization"]
                self.assertEqual((report["blocking_code"], report["registered_receipt_ids"],
                                  report["observed_registered_receipt_ids"]),
                                 ("finalization_registration_unknown", [], None))
            finally:
                preserved.rename(physical)
            self.assertEqual(row_counts(scope.paths.database), saved_counts)
            launches = [identity for result in (recovered, verified) for event, identity in result["host"] if event == "launch"]
            self.assertEqual((len(launches), len(set(launches))), (4, 4))
            self.assertEqual(row_counts(scope.paths.database)["verification_runner_attempts"], 2)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(git(repo, "write-tree").stdout, tree)

    def test_standard_rereview_after_received_attention_and_late_parent_registration(self):
        from contextlib import closing
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool import delegated_verification
        from task_governance_tool.review_answer_collection import CollectionInvalidated
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.storage import connect_readonly

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, args, original, environment = case
            task, generation = original["task_id"], original["target_generation"]
            entry = (Path(__file__).resolve(), "--installed", str(scripts), str(repo))
            resumes = (Path(__file__).resolve(), "--continuation-hook", str(scripts), str(repo))
            verdicts = ["changes_requested", "unable_to_review"]
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            journal = delegated_verification._journal(scope.paths, PARENT, task, generation)
            directory = "reviews/after-attention"
            new_args = (*tuple(directory if item == DIRECTORY else item for item in args),
                        "--rereview-of-generation", str(generation))
            head = git(repo, "rev-parse", "HEAD").stdout
            tree = git(repo, "write-tree").stdout

            def shell(arguments, call, expected=0):
                return execute(helper, *arguments, expected_code=expected, env={
                    **environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})

            def registration_counts():
                with closing(connect_readonly(scope.paths.database)) as connection:
                    return tuple(connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in (
                        "review_collection_dispatches", "review_collection_dispatch_entries",
                        "review_collection_sources", "review_receipts"))

            observed = execute(*entry, data=dict(offer=original, review=True, verdicts=verdicts,
                                                 late_attention=True), env=environment)
            actor_turns = observed["reviewer_turns"]
            self.assertEqual(len(actor_turns), 2)
            self.assertEqual([item for item in observed["host"] if item[0] in {"prepare", "send", "receive"}],
                [["prepare", "review_answer_attention"], ["send", observed["notification"]], ["receive", RECEIPT]])
            before = row_counts(scope.paths.database)
            self.assertEqual(before["verification_runner_attempts"], 1)
            self.assertFalse(cli("task", "show", task)["review_evidence"]["current_receipts"])
            blocked = shell(new_args, "call_attention_before_registration", expected=1)
            self.assertEqual(blocked["code"], "review_target_mismatch", blocked)
            self.assertEqual(row_counts(scope.paths.database), before)
            self.assertFalse((repo / directory).exists())

            request = ("prepare-finalization", "--repo", str(repo), "resume", task, "--target-generation", str(generation))

            def resume(call):
                self.assertEqual(shell(request, call)["status"], "awaiting_host_hook")
                reply = execute(*resumes, data=dict(task_id=task, reviewer_turns=actor_turns,
                                                   resume_call=call), env=environment)
                self.assertFalse(reply["parent_may_end"])
                report = reply["finalization"]
                self.assertEqual(report["stages"], dict(registration="succeeded", commit="not_started",
                                                        completion="not_started"))
                return report["registered_receipt_ids"]

            initial_ids = resume("call_first_parent_late_registration")
            self.assertEqual(len(initial_ids), 2)
            exact_rows = cli("task", "show", task)["review_evidence"]["current_receipts"]
            self.assertEqual({row["review_receipt_id"] for row in exact_rows}, set(initial_ids))
            registered = row_counts(scope.paths.database)
            native = registration_counts()
            self.assertEqual(native, (1, 2, 2, 2))
            self.assertEqual(resume("call_confirm_parent_registration"), initial_ids)
            self.assertEqual(row_counts(scope.paths.database), registered)
            self.assertEqual(registration_counts(), native)
            self.assertEqual((journal.read().receipt, journal.read().finalization_outcome), (RECEIPT, None))

            next_call = "call_rereview_after_late_registration"
            newer = shell(new_args, next_call)
            self.assertEqual(newer["target_generation"], generation + 1)
            self.assertNotEqual(newer["attempt_id"], original["attempt_id"])
            verified = execute(*entry, data=dict(offer=newer, entry_call=next_call, review=True, verdicts=verdicts),
                               env=environment)
            self.assertEqual((verified["runner"], verified["phase"]), ("pass", "received"))
            self.assertTrue(set(actor_turns).isdisjoint(identity for kind, identity in verified["host"] if kind == "launch"))
            self.assertTrue(set(initial_ids).isdisjoint(verified["reports"][0]["registered_receipt_ids"]))
            after = row_counts(scope.paths.database)
            self.assertEqual(after["verification_runner_attempts"], 2)
            later_native = registration_counts()
            self.assertEqual(later_native, (2, 4, 4, 4))
            # Only current tracking can expire upon a new Git observation.
            # The separate installed fixture expires the original while it is
            # current, then checks its history after a successor is captured.
            preparation = PreparationRepository(scope.paths.review_preparation_store(
                PARENT, task, newer["target_generation"])).read_current()
            service = service_for(repo, scope, preparation, preparation.collection_bases[0])
            check = repo / "check.py"
            original_check = check.read_bytes()
            try:
                check.write_bytes(original_check + b"\n# Obsolete source tracking control\n")
                git(repo, "add", "--", "check.py")
                with self.assertRaises(CollectionInvalidated):
                    service.check_basis(preparation.collection_bases[0], 1)
            finally:
                check.write_bytes(original_check)
                git(repo, "add", "--", "check.py")
            self.assertEqual(service.repository.read()[0]["tracking_state"], "invalidated")
            replay_call = "call_late_original_after_successor"
            self.assertEqual(shell(args, replay_call), original)
            replay = execute(*entry, data=dict(offer=original, entry_call=replay_call, probe_intake=True), env=environment)
            self.assertEqual((replay["host"], replay["ack"]["attempt_id"]), ([], original["attempt_id"]))
            self.assertEqual(replay["ack"]["finalization"]["observed_registered_receipt_ids"], initial_ids)
            self.assertEqual(row_counts(scope.paths.database), after)
            self.assertEqual(registration_counts(), later_native)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(git(repo, "write-tree").stdout, tree)

    def test_standard_rereview_t1_rejects_a_committed_native_continuation(self):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.delegated_verification_repository import DelegationRepository

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, args, original, environment = case
            entry = (Path(__file__).resolve(), "--installed", str(scripts), str(repo))
            verdicts = ["changes_requested", "unable_to_review"]
            prior = execute(*entry, data=dict(offer=original, review=True, verdicts=verdicts), env=environment)
            self.assertEqual((prior["runner"], prior["phase"]), ("pass", "received"))
            scope, _, reviewer, _ = self.rereview_selected_reviewer(repo, scripts, original)
            task, generation = original["task_id"], original["target_generation"]
            predecessor = DelegationRepository(scope.paths.delegated_verification_store(PARENT, task, generation)).read()
            reviewers = [value for action, value in prior["host"] if action == "launch"]
            turns = [value for action, value in prior["host"] if action == "initial_turn"]
            self.assertEqual((len(reviewers), len(turns)), (2, 2))
            historical_assignments = {"project_path_hash": predecessor.offer.project_path_hash,
                                      "turns": dict(zip(reviewers, turns, strict=True))}
            prior_task = cli("task", "show", task)["task"]
            counts = row_counts(scope.paths.database)
            head = git(repo, "rev-parse", "HEAD").stdout
            tree = git(repo, "write-tree").stdout
            directory, call = "reviews/t1-race", "call_new_rereview_before_t1"
            fresh = tuple(directory if item == DIRECTORY else item for item in args)
            next_offer = execute(helper, *fresh, "--rereview-of-generation", str(generation),
                                 env={**environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})
            self.assertEqual(next_offer["target_generation"], generation + 1)
            denied = execute(*entry, data=dict(offer=next_offer, entry_call=call, probe_intake=True,
                race_selection=dict(preparation_id=prior["ack"].get("preparation_id") or prior["replay"]["preparation_id"],
                                    reviewer=reviewer), historical_review_assignments=historical_assignments), env=environment)
            self.assertFalse(denied["ack"]["parent_may_end"], denied)
            race, = denied["native_race"]
            self.assertEqual((race["native_state"], race["t1_refused"]), ("preparing", "review_continuation_conflict"))
            self.assertEqual({value for event, value in denied["host"] if event == "observe_initial_turn"},
                             set(reviewers))
            self.assertFalse(any(event == "launch" for event, _ in denied["host"]))
            self.assertEqual(row_counts(scope.paths.database), counts)
            after = cli("task", "show", task)["task"]
            for name in ("review_target_generation", "review_target_kind", "review_target_value", "review_target_base_revision"):
                self.assertEqual(after[name], prior_task[name])
            self.assertFalse((repo / directory).exists())
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)
            self.assertEqual(git(repo, "write-tree").stdout, tree)

    def test_standard_entry_reuses_offer_after_project_plan_lock_contention(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.review_effect_scope import task_effect
        from task_governance_tool.state_resolver import resolve_project_state
        from task_governance_tool.state_transition import state_transition_lock
        from task_governance_tool.verification_entry import hook_output

        with self.prepared_case(6, standard=True, procedure="add") as case:
            repo, scripts, cli, execute, helper, offer_args, offer, worker_env = case
            task = offer["task_id"]
            scope = resolve_project_state(skill_root=scripts.parent, repo=repo, operation_local=True)
            paths = scope.paths
            plan = scripts.parent / "config" / "verification-runner.json"
            before = plan.read_bytes(), plan.stat().st_mtime_ns
            with state_transition_lock(paths.state_root):
                refused = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                                  data={"offer": offer, "probe_intake": True}, env=worker_env)
            self.assertEqual((refused["ack"]["status"], refused["ack"]["reason"], refused["ack"]["parent_may_end"]),
                             ("busy", "plan_update_busy", False))
            self.assertEqual(refused["ack"]["attempt_id"], offer["attempt_id"])
            self.assertEqual(refused["host"], [])
            self.assertEqual((plan.read_bytes(), plan.stat().st_mtime_ns), before)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)

            with task_effect(scope.target, task):
                refused = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                                  data={"offer": offer, "probe_intake": True}, env=worker_env)
            self.assertEqual((refused["ack"]["status"], refused["ack"]["reason"], refused["ack"]["parent_may_end"]),
                             ("busy", "database_busy", False))
            self.assertEqual(refused["ack"]["attempt_id"], offer["attempt_id"])
            self.assertIn("Re-present the same offer", hook_output(refused["ack"])["systemMessage"])
            self.assertEqual(refused["host"], [])
            self.assertEqual((plan.read_bytes(), plan.stat().st_mtime_ns), before)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)

            new_call = "call_standard_desktop_fixture_after_plan_lock"
            offered_again = execute(helper, *offer_args, env={
                **worker_env, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": new_call,
            })
            self.assertEqual(offered_again, offer)
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": offered_again, "entry_call": new_call}, env=worker_env)
            self.assertEqual((observed["runner"], observed["runner_reason"], observed["phase"]),
                             ("fail", "step_nonzero", "received"))
            self.assertEqual([event[0] for event in observed["host"]], ["prepare", "send", "receive"])
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 1)
            entry, = json.loads(plan.read_bytes())["entries"]
            self.assertEqual(entry["task_id"], task)

    def test_standard_entry_does_not_restore_an_explicitly_detached_plan(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, procedure="add", existing_plan=True) as case:
            repo, scripts, cli, execute, _, _, offer, worker_env = case
            task = offer["task_id"]
            plan = scripts.parent / "config" / "verification-runner.json"
            self.assertEqual(len(json.loads(plan.read_bytes())["entries"]), 1)
            cli("task", "edit", task, "--runner-plan-action", "detach")
            before = plan.read_bytes(), plan.stat().st_mtime_ns
            self.assertEqual(json.loads(before[0])["entries"], [])
            refused = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                              data={"offer": offer, "probe_intake": True}, env=worker_env)
            self.assertEqual((refused["ack"]["reason"], refused["ack"]["parent_may_end"]), ("target_changed", False))
            self.assertEqual(refused["host"], [])
            self.assertEqual((plan.read_bytes(), plan.stat().st_mtime_ns), before)
            paths = canonical_state_paths(scripts.parent, repo=repo)
            self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
            self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)

    def test_offer_subject_tampering_blocks_helper_and_mcp_until_restored(self):
        from tests.test_m242_runner_service import row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        def challenge_intake(case):
            repo, scripts, cli, execute, helper, offer_args, offer, worker_env = case
            task = offer["task_id"]
            paths = canonical_state_paths(scripts.parent, repo=repo)
            journal = paths.delegated_verification_store(PARENT, task, offer["target_generation"])
            reservation, = paths.review_wait_root.glob("subject-*.json")
            original_reservation = reservation.read_bytes()
            self.assertEqual(json.loads(original_reservation)["commit_message"], COMMIT_SUBJECT)
            with closing(sqlite3.connect(journal)) as connection:
                original, = connection.execute("SELECT payload FROM offer WHERE singleton=1").fetchone()
            self.assertEqual(json.loads(original)["commit_message"], COMMIT_SUBJECT)
            subject_option = offer_args.index("--commit-message")
            replay_args = offer_args[:subject_option] + offer_args[subject_option + 2:]

            def write_payload(payload):
                with closing(sqlite3.connect(journal)) as connection, connection:
                    connection.execute("UPDATE offer SET payload=? WHERE singleton=1", (payload,))

            for value in (None, "Replace the reserved subject"):
                with self.subTest(stored_subject=value):
                    payload = json.loads(original)
                    if value is None:
                        del payload["commit_message"]
                    else:
                        payload["commit_message"] = value
                    altered = json.dumps(payload, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
                    write_payload(altered)
                    response = execute(helper, *replay_args, expected_code=1)
                    self.assertEqual((response["ok"], response["code"]), (False, "review_target_mismatch"), response)
                    result = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                                     data={"offer": offer, "probe_intake": True}, env=worker_env)
                    ack = result["ack"]
                    self.assertEqual((ack["ok"], ack["parent_may_end"], ack["reason"]),
                                     (False, False, "handoff_unavailable"), result)
                    self.assertEqual(result["host"], [])
                    self.assertEqual(row_counts(paths.database)["verification_runner_attempts"], 0)
                    self.assertEqual(cli("task", "show", task)["task"]["review_target_generation"], 0)
                    self.assertEqual(reservation.read_bytes(), original_reservation)
                    with closing(sqlite3.connect(journal)) as connection:
                        self.assertEqual(connection.execute("SELECT payload FROM offer").fetchall(), [(altered,)])
                        self.assertEqual(connection.execute("SELECT COUNT(*) FROM events").fetchone(), (0,))

            write_payload(original)
            self.assertEqual(execute(helper, *replay_args), offer)

        self.check_finalization(("pass", "pass"), before_intake=challenge_intake)

    def test_legacy_finalization_command_only_reads_worker_collected_answers(self):
        from tests.test_m242_runner_service import git
        with self.prepared_case(0, review=True) as (repo, scripts, cli, execute, helper, _, offer, worker_env):
            task = offer["task_id"]
            observed = execute(Path(__file__).resolve(), "--installed", str(scripts), str(repo),
                               data={"offer": offer, "review": True, "verdicts": ["pass", "pass"]}, env=worker_env)
            self.assertEqual(observed["phase"], "answers_ready", observed)
            before = cli("task", "show", task)
            head = git(repo, "rev-parse", "HEAD").stdout
            for arguments in ((), ("--check",)):
                report = execute(helper, "finalize", "--repo", str(repo), "--task-id", task,
                                 "--target-generation", str(offer["target_generation"]), *arguments)
                self.assertEqual(report["stages"], dict(registration="not_started", commit="not_started",
                                                       completion="not_started"))
                self.assertEqual(len(report["originals"]), 2)
            self.assertEqual(cli("task", "show", task), before)
            self.assertEqual(git(repo, "rev-parse", "HEAD").stdout, head)

    def test_registration_and_saved_candidate_recover_after_read_failures(self):
        self.check_finalization(("pass", "pass"), interrupt_finalization_reads=True)

    def test_represent_saved_answers_refuses_unignored_original_and_recovers_same_intent(self):
        self.check_finalization(("pass", "pass"), replay_answers=True)

    def test_worker_returns_findings_and_unable_judgment_without_publishing(self):
        self.check_finalization(("changes_requested", "unable_to_review"))

    def test_unknown_final_delivery_reconciles_completion_without_repeating_effects(self):
        self.check_finalization(("pass", "pass"), delivery_unknown=True)

    def check_manual_publication_finishes_original_runner_task(self, *, complete_in_worker, lose_registration_ack=False):
        from tests.test_m242_runner_service import git, row_counts
        from task_governance_tool.state_resolver import canonical_state_paths

        with self.prepared_case(0, standard=True, auto_finalize=True) as case:
            repo, scripts, cli, execute, helper, arguments, offer, environment = case
            task, generation = offer["task_id"], offer["target_generation"]
            test = Path(__file__).resolve()
            result = execute(test, "--installed", str(scripts), str(repo), env=environment,
                data=dict(offer=offer, review=True, verdicts=["pass", "pass"], probe_intake=True,
                          manual_publication=dict(arguments=arguments, complete_in_worker=complete_in_worker,
                                                  lose_registration_ack=lose_registration_ack)))
            self.assertTrue(result["ack"]["parent_may_end"], result)
            issued = result["publication"]
            self.assertEqual(issued["initial_registration"], "dispatching" if lose_registration_ack else "not_started", issued)
            revision = issued["revision"]
            reflog = git(repo, "reflog", "show", "--format=%H", "HEAD").stdout
            paths = canonical_state_paths(scripts.parent, repo=repo)

            def shell(args, call):
                return execute(helper, *args, env={**environment, "CODEX_THREAD_ID": PARENT, "CODEX_TOOL_CALL_ID": call})

            def resume(call):
                args = ("prepare-finalization", "--repo", str(repo), "resume", task, "--target-generation", str(generation))
                self.assertEqual(shell(args, call)["status"], "awaiting_host_hook")
                return execute(test, "--continuation-hook", str(scripts), str(repo), env=environment,
                    data=dict(task_id=task, reviewer_turns={}, resume_call=call, report_effects=True))

            if complete_in_worker:
                self.assertEqual(issued["writer_calls"], [0, 0, 1], issued)
                self.assertEqual(issued["task_status"], "done", issued)
                self.assertEqual(issued["stages"], ["succeeded"] * 3, issued)
                if lose_registration_ack:
                    self.assertEqual(issued["worker_outcome"], "completed", issued)
            else:
                self.assertEqual((issued["writer_calls"], issued["stages"]), ([0, 0, 0], ["not_started"] * 3), issued)
                self.assertEqual(cli("task", "show", task)["completion_history"]["total"], 0)
                resumed = resume("call_fixture_manual_git_resume")
                report = resumed["finalization"]
                self.assertEqual(resumed["writer_calls"], [0, 0, 1], resumed)
                self.assertEqual((report["status"], report["commit_id"], report["candidate_commit_id"]),
                                 ("completed", revision, None), report)
                self.assertCountEqual(report["observed_registered_receipt_ids"], issued["receipts"])
            done = cli("task", "show", task)
            self.assertEqual((done["task"]["status"], done["task"]["completion_evidence_revision"],
                              done["completion_history"]["total"]), ("done", revision, 1), done)
            self.assertCountEqual([row["review_receipt_id"] for row in done["review_evidence"]["current_receipts"]],
                                  issued["receipts"])
            audit = cli("task", "show", task, "--audit")
            self.assertEqual(audit["verification_evidence"]["counts"]["receipts_total"], 0)
            counts = row_counts(paths.database)
            self.assertEqual(counts["verification_runner_attempts"], 1)
            self.assertEqual(shell(arguments, "call_fixture_manual_done_replay")["attempt_id"], offer["attempt_id"])
            recovered = resume("call_fixture_manual_done_resume")
            self.assertEqual(recovered["writer_calls"], [0, 0, 0], recovered)
            self.assertEqual((recovered["finalization"]["status"], recovered["finalization"]["commit_id"]),
                             ("completed", revision), recovered)
            self.assertEqual(cli("task", "show", task)["completion_history"], done["completion_history"])
            self.assertEqual(row_counts(paths.database), counts)
            self.assertEqual(git(repo, "reflog", "show", "--format=%H", "HEAD").stdout, reflog)

    def test_standard_worker_finishes_after_manual_publication_of_runner_target(self):
        self.check_manual_publication_finishes_original_runner_task(complete_in_worker=True)

    def test_standard_worker_recovers_lost_registration_ack_after_manual_runner_publication(self):
        self.check_manual_publication_finishes_original_runner_task(complete_in_worker=True, lose_registration_ack=True)

    def test_standard_resume_finishes_after_manual_publication_of_runner_target(self):
        self.check_manual_publication_finishes_original_runner_task(complete_in_worker=False)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--initial-ignore"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        print(json.dumps(installed_initial_ignore_probe(
            installed_scripts, project, **json.loads(sys.stdin.buffer.read()))))
    elif sys.argv[1:2] == ["--installed"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        arguments = json.loads(sys.stdin.buffer.read())
        PARENT = arguments.pop("parent_session", PARENT)
        print(json.dumps(installed_session(installed_scripts, project, **arguments)))
    elif sys.argv[1:2] == ["--policy-reservation"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        print(json.dumps(installed_reservation_policy_probe(
            installed_scripts, project, **json.loads(sys.stdin.buffer.read()))))
    elif sys.argv[1:2] == ["--runner-trust-writer"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        sys.path.insert(0, str(installed_scripts))
        from task_governance_tool.setup_features import _runner
        from task_governance_tool.verification_runner_plan import VerificationRunnerPlanError
        try:
            present, trusted, changed = _runner(project, installed_scripts.parent, False, False)
        except VerificationRunnerPlanError as error:
            print(json.dumps({"blocked": error.code}))
        else:
            print(json.dumps({"present": present, "trusted": trusted, "changed": changed}))
    elif sys.argv[1:2] == ["--ordinary-t1"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        print(json.dumps(ordinary_t1_probe(installed_scripts, project, **json.loads(sys.stdin.buffer.read()))))
    elif sys.argv[1:2] == ["--supplement-history"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        print(json.dumps(installed_supplement_history(installed_scripts, project, **json.loads(sys.stdin.buffer.read()))))
    elif sys.argv[1:2] == ["--continuation-hook"]:
        installed_scripts, project = map(Path, sys.argv[2:])
        print(json.dumps(installed_continuation_hook(installed_scripts, project, **json.loads(sys.stdin.buffer.read()))))
    else:
        unittest.main()
