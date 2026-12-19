"""First-valid answer tracking through installed public collection and completion.

Only public host pages are mocked. No collection binding, answer, operational
record or Receipt is injected; every subprocess starts with fresh runtime state.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

from tests import test_review_answer_installed_finalization as finalization_fixture
from tests import test_review_handoff_preparation as fixtures


def reviewer(slot):
    return "91000000-0000-4000-8000-" + format(1000 + slot, "012x")


def turn(slot, revision=1):
    return "91000000-0000-4000-8000-" + format(2000 + 100 * revision + slot, "012x")


def answer(slot, verdict="pass", revision=1):
    return " \r\n```json\r\n" + json.dumps({
        "verdict": verdict,
        "summary": f"Assigned review {slot}, judgment {revision}: 日本語の原本",
        "findings": [],
        "checks": ["Complete assigned material inspected"],
        "limitations": ["Offline public host fixture"],
    }, ensure_ascii=False, separators=(",", ":")) + "\r\n```\r\n"


def arrival(slot, verdict="pass", revision=1, *, text=None, status="completed"):
    return {"session": reviewer(slot), "turn": turn(slot, revision),
            "message": f"message-{slot}-{revision}", "status": status,
            "answer": answer(slot, verdict, revision) if text is None else text}


PUBLIC_COLLECTION = r'''
import json,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
from task_governance_tool.review_wait_runtime.project_server import ProjectConfig,ProjectReviewWaitSession
from task_governance_tool.review_wait_runtime.review_wait_server import _call
from task_governance_tool.session_identity import capture_caller_identity
repo,request=Path(sys.argv[2]),json.loads(sys.stdin.buffer.read())
parent=capture_caller_identity().require()
parent_turn='91000000-0000-4000-8000-000000000001'
rows=request['arrivals'];reads=[]

def page(thread,limit,tid,items,status='completed'):
 return dict(schemaVersion=1,thread=dict(id=thread,kind='codex',hostId='local'),
  page=dict(order='newest_first',limit=limit,hasMore=False,nextCursor=None),
  turns=[dict(id=tid,status=status,items=items,error=None,startedAt=1,
   completedAt=2 if status=='completed' else None,durationMs=1 if status=='completed' else None)])

class Host:
 def __init__(self,metadata):self._metadata=metadata
 def _json_call(self,method,args):
  assert method=='read_thread', 'collection must not send or schedule'
  assert args['hostId']=='local' and args['includeOutputs'] is False and args['maxOutputCharsPerItem']==256
  assert set(args)=={'threadId','hostId','turnLimit','includeOutputs','maxOutputCharsPerItem'}
  thread,limit=args['threadId'],args['turnLimit'];reads.append([thread,limit])
  assert limit in (1,2)
  if thread==parent:
   return page(parent,limit,parent_turn,[dict(type='subAgentActivity',id='dispatch-'+str(index),
    kind='started',agentThreadId=row['session']) for index,row in enumerate(rows,1)])
  row=next(row for row in rows if row['session']==thread)
  items=[] if row['status']!='completed' else [dict(type='agentMessage',id=row['message'],phase='final_answer',text=row['answer'])]
  return page(thread,limit,row['turn'],items,row['status'])

def no_worker(*args,**kwargs):raise AssertionError('parent collection started a wait worker')
session=ProjectReviewWaitSession(ProjectConfig(repo,Path(sys.argv[1])/'review_wait_host.mjs',repo,'UTC'),
 managed_host_factory=lambda **kwargs:Host(kwargs['metadata']),session_factory=no_worker)
arguments=dict(task_id=request['task_id'],reviewer_ids=[row['session'] for row in rows])
if request.get('action') is not None:arguments['action']=request['action']
response=_call(dict(name='review_answer_collect',arguments=arguments,
 _meta=dict(threadId=parent,turnId=parent_turn)),session)
print(json.dumps(dict(response=json.loads(response['content'][0]['text']),reads=reads),ensure_ascii=True))
'''


class InstalledAnswerTrackingTests(fixtures.PreparationFixture):
    git = fixtures.ReviewerMaterialTests.git
    committed_fixture = fixtures.ReviewerMaterialTests.committed_fixture
    prepared = finalization_fixture.InstalledAnswerFinalizationTests.prepared
    finalize = finalization_fixture.InstalledAnswerFinalizationTests.finalize

    def invoke(self, *args, **kwargs):
        if args[0] == "prepare-finalization":
            return self.invoke_legacy_integrated(*args, **kwargs)
        return super().invoke(*args, **kwargs)

    def setUp(self):
        super().setUp()
        self.cli("setup", "--review-answer-collection", "on", "--review-wait", "off")
        self.task_id, self.handoff = self.prepared(contract=True)
        self.initial = self.handoff
        self.initial_paths = tuple(row["result_path"] for row in self.initial["review_requests"])

    def collect_public(self, arrivals, *, action=None):
        request = dict(task_id=self.task_id, arrivals=arrivals, action=action)
        completed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", PUBLIC_COLLECTION,
            str(self.install.skill_root / "scripts"), str(self.root)],
            input=json.dumps(request).encode("utf-8"), cwd=self.root, capture_output=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        return json.loads(completed.stdout)

    def assert_collected(self, observed, slots):
        response = observed["response"]
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["collected"], slots, response)
        self.assertEqual(response["unavailable"], [], response)

    def originals(self, paths=None):
        return {path: (self.root / path).read_bytes() for path in (paths or self.initial_paths)}

    def current_receipts(self):
        return self.cli("task", "show", self.task_id)["review_evidence"]["current_receipts"]

    def audited_receipts(self):
        return self.cli("task", "show", self.task_id, "--audit")["review_evidence"]["recent_receipts"]

    def test_public_registration_observes_git_before_the_task_fence_and_rechecks_its_index(self):
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state

        self.assert_collected(self.collect_public([arrival(1), arrival(2)]), [1, 2])
        originals = self.originals()
        head = self.git('rev-parse', 'HEAD')
        name = self.initial['packet_path']
        task = self.cli('task', 'show', self.task_id)['task']
        key = task['ownership']['completion_session_id'], self.task_id, task['review_target_generation']
        resolution = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        root = PreparationRepository(resolution.paths.review_preparation_store(*key)).read_current()
        self.assertEqual([basis['version'] for basis in root.collection_bases], [2, 2])
        repository = service_for(self.root, resolution, root, root.collection_bases[0]).repository

        def result(priority, change_index):
            completed = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', finalization_fixture.REGISTER_OBSERVATION,
                str(self.install.skill_root / 'scripts'), str(self.root), name,
                str(self.install.entrypoint), priority, change_index], cwd=self.root, capture_output=True, check=False)
            self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
            report = json.loads(completed.stdout)
            self.assertEqual(report['observations'], [[True, priority]], report)
            return report

        refused = result('high', 'change-index')
        self.assertNotEqual(refused['code'], 0, refused)
        self.assertEqual([error['code'] for error in refused['response']['errors']], ['collection_unavailable'])
        self.assertEqual(self.current_receipts(), [])
        self.assertEqual([row['registration']['state'] for row in repository.read()], ['not_started'] * 2)
        self.git('add', 'source.py')

        accepted = result('low', 'keep-index')
        self.assertEqual(accepted['code'], 0, accepted)
        self.assertEqual(len(accepted['response']['data']['receipts']), 2)
        self.assertEqual([row['registration']['state'] for row in repository.read()], ['registered'] * 2)
        self.assertEqual(self.git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.originals(), originals)

    def check_wait_replay(self, history, route):
        self.cli("setup", "--review-wait", "on")
        # The public wait is still supported on the explicit manual path.
        manual = ("prepare", "--repo", str(self.root), "--directory=reviews/manual-wait")
        targeted = self.invoke(*manual, "target", self.task_id, "--kind=git_snapshot")
        self.assertEqual(targeted.returncode, 0, targeted.stdout or targeted.stderr)
        generation = json.loads(targeted.stdout)["source"]["review_target"]["generation"]
        prepared = self.invoke(*manual, "receipt", self.task_id, "--result=pass", "--duration-ms=1",
                               "--scope-coverage=full", "--expected-target-generation=" + str(generation))
        self.assertEqual(prepared.returncode, 0, prepared.stdout or prepared.stderr)
        handoff = json.loads(prepared.stdout)["handoff"]
        self.assertEqual(handoff["preparation"]["route"], "manual")
        originals = tuple(row["result_path"] for row in handoff["review_requests"])
        expected = [[row["id"], row["turn_id"], len(history["items"])] for row in history["reviewers"]]
        for resumed in (False, True):
            request = dict(task_id=self.task_id, route=route, resume=resumed, history=history)
            completed = subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(Path(__file__).with_name("review_answer_wait_replay.py")),
                 str(self.install.skill_root / "scripts"), str(self.root)],
                input=json.dumps(request).encode(), cwd=self.root, capture_output=True)
            self.assertEqual(completed.returncode, 0, completed.stderr.decode(errors="replace"))
            result = json.loads(completed.stdout)
            self.assertEqual(result["saved"], expected)
            if resumed:
                self.assert_collected(result, [1, 2])
                self.assertEqual({tuple(read) for read in result["reads"]}, {(row[0], 2) for row in expected})
            else:
                self.assertEqual(result["response"]["status"], "waiting")
                self.assertTrue(result["response"]["parent_may_end"])
        submission = ("submit", "--repo", str(self.root), "--packet", handoff["packet_path"], "--", *originals)
        submitted = self.invoke(*submission)
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        ids = [row["review_receipt_id"] for row in self.current_receipts()]
        self.assertEqual(len(set(ids)), 2)
        repeated = self.invoke(*submission)
        self.assertEqual(repeated.returncode, 0, repeated.stdout or repeated.stderr)
        self.assertEqual([row["review_receipt_id"] for row in self.current_receipts()], ids)
        self.git("commit", "-m", "Complete the manual wait fixture")
        commit = self.git("rev-parse", "HEAD").decode().strip()
        completed = self.cli("task", "complete", self.task_id, "--verification-complete", "--review-complete",
                             "--completion-evidence-kind", "git_commit", "--completion-revision", commit)
        self.assertEqual(completed["task"]["status"], "done")
        receipts = self.audited_receipts()
        self.assertEqual(len(receipts), 2)
        self.assertEqual({row["verdict"] for row in receipts}, {"pass"})
        provenance = [row["review_provenance"]["host_observation"] for row in receipts]
        self.assertEqual({(row["reviewer_session_id"], row["turn_id"]) for row in provenance},
                         {(row[0], row[1]) for row in expected})

    def check_prelaunch_wait(self, route):
        from task_governance_tool.session_identity import capture_caller_identity
        parent = capture_caller_identity().require()
        reviewers = [dict(id=reviewer(i), path=f"/root/reviewer_{i}", turn_id=turn(i)) for i in (1, 2)]
        items = [dict(type="reasoning", id=f"item-{i}") for i in range(58)]
        items[28].update(type="collabAgentToolCall", tool="wait", status="completed",
                         senderThreadId=parent, receiverThreadIds=[])
        if route == "paged":
            items[28].update(prompt=None, model=None, reasoningEffort=None, agentsStates={},
                             startedAtMs=1795363746277, completedAtMs=1795363791286)
        for index, row in enumerate(reviewers, 53):
            items[index].update(type="subAgentActivity", kind="started", agentPath=row["path"],
                                agentThreadId=row["id"])
        self.check_wait_replay(dict(parent_id=parent, turn_id=turn(3), items=items, reviewers=reviewers), route)

    def test_paged_prelaunch_wait_registers_two_answers_after_resume(self):
        self.check_prelaunch_wait("paged")

    def test_whole_prelaunch_wait_registers_two_answers_after_resume(self):
        self.check_prelaunch_wait("whole")

    def continue_reviewer(self, prior, *, directory="reviews/continued"):
        selection = dict(version=1, reviewers=[dict(session_id=reviewer(1), action="reassess",
            prior_receipt_id=prior, reason="Reassess the unchanged material after the missing explanation")])
        completed = self.invoke("continue", "--repo", str(self.root), "--task-id", self.task_id,
            "--target-generation", "1", "--directory", directory,
            raw=json.dumps(selection).encode("utf-8"))
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        self.handoff = json.loads(completed.stdout)["handoff"]
        self.assertEqual(self.handoff["route"], "integrated")
        self.assertNotIn("submit_command", self.handoff)
        self.assertIn("finalization_command", self.handoff)
        self.assertEqual([row["session_id"] for row in self.handoff["review_requests"]], [reviewer(1)])
        return self.handoff

    def registered_blocker(self, verdict):
        self.assert_collected(self.collect_public([arrival(1, verdict), arrival(2)]), [1, 2])
        originals = self.originals()
        before = self.git("rev-parse", "HEAD")
        completed, report = self.finalize(self.task_id)
        self.assertNotEqual(completed.returncode, 0, report)
        self.assertEqual(report["blocking_code"],
            "review_unable" if verdict == "unable_to_review" else "review_required", report)
        blocking_count = ("unable_current_generation" if verdict == "unable_to_review"
                          else "changes_requested_current_generation")
        self.assertEqual(report["reviews"]["counts"][blocking_count], 1)
        self.assertEqual(report["stages"], dict(registration="succeeded", commit="not_started", completion="not_started"))
        self.assertEqual(self.git("rev-parse", "HEAD"), before)
        receipts = self.current_receipts()
        prior = next(row["review_receipt_id"] for row in receipts if row["verdict"] != "pass")
        retained = next(row["review_receipt_id"] for row in receipts if row["verdict"] == "pass")
        return prior, retained, originals

    def invalidate_first_saved_source(self, service, registration):
        from task_governance_tool.review_answer_runtime import collect_bound

        before = service.repository.read()
        self.assertEqual((before[0]["tracking_state"], before[0]["registration"]["state"]), ("frozen", registration))
        (self.root / "source.py").write_bytes(b"value = 3\n")
        self.git("add", "--", "source.py")

        class UnusedHost:
            def __getattr__(self, name):
                raise AssertionError(f"obsolete collection should stop before {name}")

        rejection = {"collected": [], "unavailable": [{"slot": 1,
            "failure": {"class": "binding_mismatch", "field": None, "reason": "identity"}}]}
        actor = before[0]["binding"]["reviewer_session_id"]
        self.assertEqual(collect_bound(service, UnusedHost(), (actor,), explicit_recovery=True), rejection)
        invalidated = service.repository.read()
        self.assertEqual(invalidated, ({**before[0], "tracking_state": "invalidated"}, before[1]))
        self.assertEqual(collect_bound(service, UnusedHost(), (actor,), explicit_recovery=True), rejection)
        self.assertEqual(service.repository.read(), invalidated)
        return before[0]["registration"]

    def test_explicit_rereview_original_report_observes_registered_invalidated_source(self):
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state

        prior, retained, originals = self.registered_blocker("changes_requested")
        task = self.cli("task", "show", self.task_id)["task"]
        ownership = task["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        generation = task["review_target_generation"]
        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        key = parent, self.task_id, generation
        preparation = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
        service = service_for(self.root, scope, preparation, preparation.collection_bases[0])
        source = self.root / "source.py"
        before = source.read_bytes()
        tree = self.git("write-tree")
        try:
            invalidated_registration = self.invalidate_first_saved_source(service, "registered")
            self.assertEqual(invalidated_registration["receipt_id"], prior)
        finally:
            source.write_bytes(before)
            self.git("add", "--", "source.py")
        self.assertEqual(self.git("write-tree"), tree)
        self.assertEqual(service.repository.read()[0]["tracking_state"], "invalidated")

        paths = (scope.paths.database, scope.paths.review_finalization_store(*key), service.repository.path,
                 self.root / preparation.packet_path)
        read_history = """
import json
from dataclasses import replace
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4
scripts, repo, task, parent, generation = sys.argv[1:]
sys.path.insert(0, scripts)
from task_governance_tool import review_handoff_originals
from task_governance_tool.delegated_verification import DelegatedVerification
from task_governance_tool.delegated_verification_repository import Offer, Progress
from task_governance_tool.review_answer_finalization import observe_historical_originals
from task_governance_tool.review_finalization import Finalizer
from task_governance_tool.review_preparation_repository import PreparationRepository
from task_governance_tool.session_identity import CallerIdentity
from task_governance_tool.verification_runner_service import DelegatedRunnerBasis

repo, generation = Path(repo), int(generation)
finalizer = Finalizer(repo, task, CallerIdentity(parent), generation=generation)
record = finalizer.journal.read_initial_observation()
target_generation = finalizer.require_original_report_authority(record.basis, record)
current = finalizer._originals(record)
historical, historical_ids = observe_historical_originals(finalizer, record)
assert historical_ids == list(record.receipt_ids)
scope = finalizer.resolution
preparation = PreparationRepository(scope.paths.review_preparation_store(parent, task, generation)).read_current()
basis = record.basis
digest = "sha256:" + "a" * 64
runner = DelegatedRunnerBasis(basis["project_id"], task, basis["execution_id"], basis["ownership_generation"],
    basis["contract_revision"], generation, basis["target_value"], basis["target_base_revision"],
    digest, digest, digest, digest)
offer = Offer(runner, parent, basis["project_path_hash"], basis["project_binding_generation"],
    str(Path(record.packet_path).parent.as_posix()), len(record.result_paths), record.branch,
    "tg_verification_runner_attempt_" + "a" * 16, str(uuid4()), commit_message=record.commit_message)
state = Progress(offer, phase="received", preparation_id=preparation.preparation_id, transport="accepted",
    receipt=str(uuid4()), finalization_outcome="review_required")
service = DelegatedVerification(compatible=lambda: True, launch_matches=lambda *_: True)

def replay():
    reply = service._reported_reply(repo, scope, state)
    assert (reply["attempt_id"], reply["acknowledged_turn"], reply["parent_may_end"]) == (
        offer.attempt_id, state.receipt, False), reply
    return reply["finalization"]

def unconfirmed(report):
    assert (report["blocking_code"], report["registered_receipt_ids"], report["observed_registered_receipt_ids"],
            report["reported_receipts"], report["registered_findings"], report["reviews"]) == (
                "finalization_registration_unknown", [], None, None, None, None), report
    for item in report["originals"]:
        assert "registered_receipt_id" not in item and "summary_ref" not in item.get("review", {}), report

def unavailable_native(_core, task_id, submission):
    assert task_id == record.basis["task_id"] and submission.preparation_id == preparation.preparation_id
    return dict(status="unknown", preparation_id=submission.preparation_id,
                submission_digest=submission.submission_digest, current_basis=None, entries=[],
                reason="inventory_unavailable")

read_batch = review_handoff_originals.read_original_batch
read_original = review_handoff_originals.read_original

def source_not_dispatched(*args, **kwargs):
    sources = read_batch(*args, **kwargs)
    if not kwargs["historical"]:
        return sources
    assert sources[0].historical_registration[2] == record.receipt_ids[0]
    return (replace(sources[0], historical_registration=("not_started", None, None)), *sources[1:])

def historical_batch_unavailable(*args, **kwargs):
    if kwargs["historical"]:
        raise PermissionError("separate historical original observation unavailable")
    return read_batch(*args, **kwargs)

def historical_second_unavailable(repo, packet, path, **kwargs):
    if kwargs["historical"] and path == record.result_paths[1]:
        raise PermissionError("separate second original observation unavailable")
    return read_original(repo, packet, path, **kwargs)

try:
    if target_generation == generation:
        same_generation = finalizer.observe_initial_replay(record)
        assert same_generation["blocking_code"] == "finalization_originals_unavailable", same_generation
    report = replay()
    assert report["observed_registered_receipt_ids"] == list(record.receipt_ids), report
    assert report["registered_receipt_ids"] == list(record.receipt_ids), report
    assert {row["review_receipt_id"] for row in report["reported_receipts"]} == set(record.receipt_ids), report
    assert report["originals"] == historical, report

    with patch.object(type(finalizer.core), "collection_registration", autospec=True,
                      side_effect=unavailable_native) as inventory:
        report = replay()
        inventory.assert_called_once()
        unconfirmed(report)
        assert report["originals"] == historical, report
    with patch.object(type(finalizer.core), "collection_registration", side_effect=OSError("native read unavailable")):
        report = replay()
        unconfirmed(report)
        assert report["originals"] == historical, report
    with patch.object(review_handoff_originals, "read_original_batch", side_effect=source_not_dispatched):
        report = replay()
        unconfirmed(report)
        assert report["originals"] == historical, report

    if target_generation == generation:
        with (patch.object(review_handoff_originals, "read_original_batch", side_effect=historical_batch_unavailable),
              patch.object(review_handoff_originals, "read_original", side_effect=historical_second_unavailable),
              patch.object(type(finalizer.core), "collection_registration",
                           side_effect=AssertionError("partial history must not check native")) as inventory):
            report = replay()
            inventory.assert_not_called()
            unconfirmed(report)
            assert report["originals"] == historical, report

        first, second = (repo / path for path in record.result_paths)
        original, unrelated = first.read_bytes(), second.read_bytes()
        tracked = (scope.paths.database, finalizer.path, repo / record.packet_path, second)
        frozen = [path.read_bytes() for path in tracked]
        try:
            for replacement in (None, unrelated):
                if replacement is None:
                    first.unlink()
                else:
                    first.write_bytes(replacement)
                unknown = replay()
                unconfirmed(unknown)
                assert unknown["originals"][0]["status"] == "unavailable", unknown
                assert unknown["originals"][1] == historical[1], unknown
                assert [path.read_bytes() for path in tracked] == frozen
        finally:
            first.write_bytes(original)
finally:
    service.close()
print(json.dumps(dict(generation=target_generation, ids=record.receipt_ids,
    current=[item['status'] for item in current], historical=[item['status'] for item in historical])))
"""

        def assert_original_report(expected_generation):
            frozen = [path.read_bytes() for path in paths]
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", read_history,
                str(self.install.skill_root / "scripts"), str(self.root), self.task_id, parent, str(generation)],
                cwd=self.root, capture_output=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report, dict(generation=expected_generation, ids=[prior, retained],
                current=["unavailable", "available"], historical=["available", "available"]))
            self.assertEqual([path.read_bytes() for path in paths], frozen)
            self.assertEqual(self.originals(), originals)
            self.assertEqual(self.git("write-tree"), tree)

        assert_original_report(generation)
        successor = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=reviews/g2",
            "--commit-message", "Review the same staged fixture again", "target", self.task_id, "--kind=git_snapshot")
        self.assertEqual(successor.returncode, 0, successor.stdout or successor.stderr)
        self.assertEqual(json.loads(successor.stdout)["source"]["review_target"]["generation"], generation + 1)
        assert_original_report(generation + 1)

    def test_historical_initial_registration_requires_physical_parent_originals(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from task_governance_tool import review_handoff_transport
        from task_governance_tool.review_answer_finalization import prepared_reports
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_handoff_originals import read_original_batch
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state
        from tests.test_delegated_registration_history import observe_installed_registration

        task = self.cli("task", "show", self.task_id)["task"]
        ownership = task["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        prior, retained, _originals = self.registered_blocker("changes_requested")
        healthy = observe_installed_registration(self, parent)
        self.assertEqual(healthy.state, "recorded", healthy)
        self.assertEqual(dict(healthy.initial_results), {prior: "changes_requested", retained: "pass"})
        self.assertEqual(observe_installed_registration(self, parent, observe_initial_sources=True), healthy)

        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        key = parent, self.task_id, task["review_target_generation"]
        path = scope.paths.review_finalization_store(*key)
        journal = FinalizationRepository(path)
        record, = journal.read_rounds()
        finalizer = SimpleNamespace(repo=self.root, resolution=scope, path=path, journal=journal)
        preparation = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
        service = service_for(self.root, scope, preparation, preparation.collection_bases[0])
        history_before = read_original_batch(self.root, preparation.packet_path, preparation.result_paths,
                                            preparation=(scope, preparation), current=False, historical=True)
        self.assertEqual(service.repository.read()[0]["tracking_state"], "frozen")
        original_claim = history_before[0].historical_registration
        self.assertEqual((original_claim[0], original_claim[2]), ("registered", prior))
        repository_type = type(service.repository)
        read_records = repository_type.read

        def substitute_registration(reader):
            rows = read_records(reader)
            if reader.path != service.repository.path:
                return rows
            first = {**rows[0], "registration": {**rows[0]["registration"], "receipt_id": retained}}
            return (first, *rows[1:])

        with patch.object(repository_type, "read", substitute_registration):
            wrong_claim = read_original_batch(self.root, preparation.packet_path, preparation.result_paths,
                                              preparation=(scope, preparation), current=False, historical=True)
            inconsistent = observe_installed_registration(self, parent)
        self.assertEqual(wrong_claim[0].historical_registration, ("registered", original_claim[1], retained))
        self.assertEqual((inconsistent.state, inconsistent.reason), ("unresolved", "registration_mismatch"))
        self.assertEqual(inconsistent.native_receipt_ids, healthy.native_receipt_ids)
        self.assertFalse(inconsistent.initial_results)
        before = self.invalidate_first_saved_source(service, "registered")
        history_after = read_original_batch(self.root, preparation.packet_path, preparation.result_paths,
                                           preparation=(scope, preparation), current=False, historical=True)
        self.assertEqual(history_before, history_after)
        self.assertEqual(history_after[0].historical_registration,
                         ("registered", before["submission_digest"], prior))
        for collect in (False, True):
            self.assertEqual(observe_installed_registration(self, parent, observe_initial_sources=collect), healthy)

        original = self.root / self.initial_paths[0]
        read_bounded = review_handoff_transport.read_bounded

        def inaccessible(path, limit):
            if path == original:
                raise PermissionError()
            return read_bounded(path, limit)

        with patch.object(review_handoff_transport, "read_bounded", side_effect=inaccessible):
            reports = prepared_reports(finalizer, record)
            denied = observe_installed_registration(self, parent, observe_initial_sources=True)
        self.assertEqual([row["status"] for row in reports], ["unavailable", "available"])
        self.assertEqual((denied.state, denied.reason), ("unavailable", "registration_unavailable"))
        self.assertEqual(denied.native_receipt_ids, healthy.native_receipt_ids)
        self.assertFalse(denied.initial_results)

        for path in self.initial_paths:
            (self.root / path).unlink()
        self.assertEqual([row["status"] for row in prepared_reports(finalizer, record)], ["unavailable", "unavailable"])
        for collect in (False, True):
            with self.subTest(collection_metadata=collect):
                missing = observe_installed_registration(self, parent, observe_initial_sources=collect)
                self.assertEqual((missing.state, missing.reason), ("unresolved", "registration_mismatch"))
                self.assertEqual(missing.rounds[0].state, "unresolved")
                self.assertEqual(missing.native_receipt_ids, healthy.native_receipt_ids)
                self.assertFalse(missing.initial_results)

    def test_finalization_report_excludes_invalidated_unregistered_original(self):
        from types import SimpleNamespace
        from task_governance_tool.review_answer_finalization import prepared_reports
        from task_governance_tool.review_answer_handoff import service_for
        from task_governance_tool.review_finalization_repository import FinalizationRepository
        from task_governance_tool.review_handoff_originals import read_original_batch
        from task_governance_tool.review_preparation_repository import PreparationRepository
        from task_governance_tool.state_resolver import resolve_project_state
        from tests.test_delegated_registration_history import observe_installed_registration

        task = self.cli("task", "show", self.task_id)["task"]
        ownership = task["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        self.assert_collected(self.collect_public([arrival(1, "changes_requested"), arrival(2)]), [1, 2])
        scope = resolve_project_state(skill_root=self.install.skill_root, repo=self.root, operation_local=True)
        key = parent, self.task_id, task["review_target_generation"]
        path = scope.paths.review_finalization_store(*key)
        journal = FinalizationRepository(path)
        record, = journal.read_rounds()
        finalizer = SimpleNamespace(repo=self.root, resolution=scope, path=path, journal=journal)
        preparation = PreparationRepository(scope.paths.review_preparation_store(*key)).read_current()
        service = service_for(self.root, scope, preparation, preparation.collection_bases[0])
        self.assertEqual((record.registration, tuple(self.current_receipts())), ("not_started", ()))
        before = prepared_reports(finalizer, record)
        self.assertEqual([row["status"] for row in before], ["available", "available"])
        self.assertEqual(before[0]["review"]["verdict"], "changes_requested")
        self.invalidate_first_saved_source(service, "not_started")
        store_before = service.repository.path.read_bytes()
        after = prepared_reports(finalizer, record)
        self.assertEqual((after[0]["status"], "review" in after[0]), ("unavailable", False))
        self.assertEqual(after[1], before[1])
        historical = read_original_batch(self.root, preparation.packet_path, preparation.result_paths,
                                         preparation=(scope, preparation), current=False, historical=True)
        self.assertEqual(historical[0].historical_registration, ("not_started", None, None))
        self.assertFalse(observe_installed_registration(self, parent).native_receipt_ids)
        self.assertEqual(service.repository.path.read_bytes(), store_before)

    def assert_history_rechecks_collected_material(self, parent, paths, healthy, round_index):
        from unittest.mock import patch
        from task_governance_tool import review_handoff_originals, review_handoff_transport
        from tests.test_delegated_registration_history import observe_installed_registration

        ignore = self.root / ".gitignore"
        original_ignore = ignore.read_bytes()
        lf_ignore = original_ignore.replace(b"\r\n", b"\n")
        self.assertIn(b"/reviews/\n", lf_ignore)
        self.assertTrue(all(not (self.root / (name + ".session.json")).exists() for name in paths))
        unignored = lf_ignore.replace(b"/reviews/\n", b"/reviews/**\n!/reviews/**/\n" + f"!/{paths[0]}\n".encode())
        read_original = review_handoff_originals.read_original
        read_bytes = review_handoff_transport.read_bounded
        run = review_handoff_transport.subprocess.run

        for outcome in ("observed", "conflict", "unavailable"):
            with self.subTest(historical_round=round_index, closing_git=outcome):
                packet = None
                closing = False
                checked = False

                def record_source(repo, packet_path, result_path, **kwargs):
                    nonlocal packet
                    source = read_original(repo, packet_path, result_path, **kwargs)
                    if result_path == paths[-1]:
                        packet = packet_path
                    return source

                def finish_packet(path, limit):
                    nonlocal closing
                    raw = read_bytes(path, limit)
                    if packet is not None and path == self.root / packet and not closing:
                        closing = True
                        if outcome == "conflict":
                            ignore.write_bytes(unignored)
                            for name, code in ((paths[0], 1), (packet, 0), *((name, 0) for name in paths[1:])):
                                actual = run(["git", "check-ignore", "--quiet", "--", name], cwd=self.root, check=False)
                                self.assertEqual(actual.returncode, code)
                    return raw

                def check_material(command, *args, **kwargs):
                    nonlocal checked
                    if closing and "check-ignore" in command and "--stdin" in command:
                        expected = b"\0".join(name.encode("utf-8") for name in (packet, *paths)) + b"\0"
                        if kwargs["input"] == expected:
                            checked = True
                            if outcome == "unavailable":
                                return subprocess.CompletedProcess(command, 128, b"")
                    return run(command, *args, **kwargs)

                try:
                    with patch.object(review_handoff_originals, "read_original", side_effect=record_source), \
                         patch.object(review_handoff_transport, "read_bounded", side_effect=finish_packet), \
                         patch.object(review_handoff_transport.subprocess, "run", side_effect=check_material):
                        observed = observe_installed_registration(self, parent)
                    self.assertTrue(checked, "the closing Git query must include every consumed physical original")
                    self.assertEqual(observed.native_receipt_ids, healthy.native_receipt_ids)
                    if outcome == "observed":
                        self.assertEqual(observed, healthy)
                    else:
                        expected = (("unresolved", "registration_mismatch") if outcome == "conflict"
                                    else ("unavailable", "registration_unavailable"))
                        self.assertEqual((observed.state, observed.reason), expected)
                        self.assertFalse(observed.rounds[round_index].receipt_ids)
                finally:
                    ignore.write_bytes(original_ignore)

    def assert_reassessment_completes(self, verdict):
        from tests.test_delegated_registration_history import observe_installed_registration

        ownership = self.cli("task", "show", self.task_id)["task"]["ownership"]
        parent = ownership["owner_session_id"] or ownership["completion_session_id"]
        prior, retained, originals = self.registered_blocker(verdict)
        initial_history = observe_installed_registration(self, parent)
        self.assertEqual(initial_history.state, "recorded", initial_history)
        self.assertEqual(set(initial_history.native_receipt_ids), {prior, retained})
        self.assert_history_rechecks_collected_material(parent, self.initial_paths, initial_history, 0)
        self.continue_reviewer(prior)
        path = self.handoff["review_requests"][0]["result_path"]
        # A fresh continuation cannot reuse the initial child-binding admission.
        unarmed = self.collect_public([arrival(1, verdict)])
        self.assertFalse(unarmed["response"]["ok"], unarmed)
        self.assertFalse((self.root / path).exists())
        armed = self.collect_public([arrival(1, verdict)], action="arm")
        self.assertEqual(armed["response"]["status"], "armed", armed)
        self.assertTrue(armed["response"]["ok"], armed)
        self.assertEqual(armed["reads"], [[reviewer(1), 2]])
        duplicate_arm = self.collect_public([arrival(1, verdict)], action="arm")
        self.assertEqual(duplicate_arm["response"], armed["response"])
        # The terminal answer observed before dispatch is explicitly excluded.
        old = self.collect_public([arrival(1, verdict)])
        self.assertFalse(old["response"]["ok"], old)
        self.assertFalse((self.root / path).exists())
        self.assert_collected(self.collect_public([arrival(1, revision=2)]), [1])
        accepted = (self.root / path).read_bytes()
        self.assertEqual(accepted, answer(1, revision=2).encode("utf-8"))
        # Restarted parent processing cannot replace the first accepted answer.
        self.assert_collected(self.collect_public([arrival(1, "changes_requested", revision=3)]), [1])
        self.assertEqual((self.root / path).read_bytes(), accepted)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assertEqual(report["status"], "completed", report)
        receipts = self.current_receipts()
        self.assertEqual(len(receipts), 2)
        self.assertIn(retained, [row["review_receipt_id"] for row in receipts])
        self.assertNotIn(prior, [row["review_receipt_id"] for row in receipts])
        successor = next(row for row in receipts if row["review_receipt_id"] != retained)
        self.assertEqual(successor["judgment_revision"], 2)
        history = observe_installed_registration(self, parent)
        self.assertEqual(history.state, "recorded", history)
        self.assertEqual([row.state for row in history.rounds], ["recorded", "recorded"])
        self.assertEqual(set(history.initial_results), {(prior, verdict), (retained, "pass")})
        self.assertEqual(set(history.effective_results), {(successor["review_receipt_id"], "pass"), (retained, "pass")})
        self.assertEqual(set(history.native_receipt_ids), {prior, retained, successor["review_receipt_id"]})
        self.assert_history_rechecks_collected_material(parent, (path,), history, 1)
        borrowed = observe_installed_registration(self, parent, retained_receipt_id=prior)
        self.assertEqual(borrowed.state, "unresolved")
        audited = next(row for row in self.audited_receipts()
            if row["review_receipt_id"] == successor["review_receipt_id"])
        observed = audited["review_provenance"]["host_observation"]
        self.assertEqual((observed["reviewer_session_id"], observed["turn_id"], observed["message_id"]),
            (reviewer(1), turn(1, 2), "message-1-2"))
        self.assertEqual(observed["binding_source"], dict(adapter="codex-app-tools-review-answer",
            version=2, operation="reviewer_tracking"))
        self.assertEqual(self.originals(), originals)
        self.assertEqual(self.cli("task", "show", self.task_id)["task"]["status"], "done")
        self.assertEqual(self.git("show", "HEAD:source.py"), b"value = 2\n")
        commit = self.git("rev-parse", "HEAD")
        repeated, repeated_report = self.finalize(self.task_id)
        self.assertEqual(repeated.returncode, 0, repeated_report)
        self.assertEqual(repeated_report["registered_receipt_ids"], report["registered_receipt_ids"])
        self.assertEqual(self.git("rev-parse", "HEAD"), commit)
        after_done = self.collect_public([arrival(1, "changes_requested", revision=4)])
        self.assertFalse(after_done["response"]["ok"], after_done)
        self.assertEqual((self.root / path).read_bytes(), accepted)
        self.assertEqual(self.current_receipts(), receipts)

    def test_public_unable_reassessment_completes_and_retains_other_pass(self):
        self.assert_reassessment_completes("unable_to_review")

    def test_public_ng_reassessment_completes_and_retains_other_pass(self):
        self.assert_reassessment_completes("changes_requested")

    def test_retained_checks_and_limits_survive_multiple_rounds_completion_and_notification(self):
        def observed(slot, revision, verdict, checks, limitations):
            return arrival(slot, verdict, revision, text=json.dumps(dict(
                verdict=verdict, summary=f"Review {slot} revision {revision}", findings=[],
                checks=checks, limitations=limitations), ensure_ascii=False))

        first = observed(1, 1, "unable_to_review", ["Initial inspection 日本語"], ["Missing explanation"])
        sibling = observed(2, 1, "pass", ["Sibling source", "Sibling tests"], ["Offline only"])
        self.assert_collected(self.collect_public([first, sibling]), [1, 2])
        _, report = self.finalize(self.task_id)
        self.assertEqual(report["stages"]["registration"], "succeeded", report)
        prior = next(row["review_receipt_id"] for row in report["reviews"]["current_receipts"]
                     if row["verdict"] == "unable_to_review")
        retained = next(row["review_receipt_id"] for row in report["reviews"]["current_receipts"]
                        if row["verdict"] == "pass")
        expected = {prior: json.loads(first["answer"]), retained: json.loads(sibling["answer"])}
        chain = [prior]
        original_bytes = self.originals()
        previous = first
        for revision in (2, 3):
            self.continue_reviewer(chain[-1], directory=f"reviews/details-{revision}")
            _, pending = self.finalize(self.task_id, check=True)
            self.assertNotIn("registered", [role for row in pending["reported_receipts"] for role in row["roles"]])
            self.assertTrue(self.collect_public([previous], action="arm")["response"]["ok"])
            # Explicit empty arrays in a saved answer are not missing evidence.
            latest = observed(1, revision, "unable_to_review" if revision == 2 else "pass",
                              [] if revision == 2 else ["Final tests", "Final inspection"],
                              [] if revision == 2 else ["No live Hook"])
            self.assert_collected(self.collect_public([latest]), [1])
            _, report = self.finalize(self.task_id)
            successor = report["observed_registered_receipt_ids"][0]
            chain.append(successor)
            expected[successor] = json.loads(latest["answer"])
            previous = latest

        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(self.originals(), original_bytes)
        rows = {row["review_receipt_id"]: row for row in report["reported_receipts"]}
        self.assertEqual(len(rows), len(report["reported_receipts"]))
        self.assertEqual(set(rows), set(expected))
        self.assertEqual(rows[retained]["roles"], ["retained"])
        self.assertEqual(rows[chain[-1]]["roles"], ["registered"])
        for predecessor, successor in zip(chain, chain[1:]):
            self.assertEqual(rows[predecessor]["roles"], ["reassessment_source"])
            self.assertEqual(rows[predecessor]["successor_receipt_ids"], [successor])
        for key, payload in expected.items():
            self.assertEqual(rows[key]["review_details"], dict(status="available", provenance_version=2,
                checks=payload["checks"], limitations=payload["limitations"]))
        _, checked = self.finalize(self.task_id, check=True)
        self.assertEqual(checked["reported_receipts"], report["reported_receipts"])

        from tests.test_review_wait_managed import ManagedHostTests, OTHER
        host = ManagedHostTests().host()
        host.task_id = self.task_id
        host.set_finalization_result(OTHER, checked)
        delivered = json.loads(host._direct_prompt(OTHER).splitlines()[2])
        self.assertEqual(delivered["reported_receipts"], checked["reported_receipts"])
        self.assertEqual(delivered["delivery"]["source_body"], "complete")

    def test_malformed_initial_answer_can_be_followed_by_first_valid_answer(self):
        invalid = self.collect_public([arrival(1, text="not a structured review"), arrival(2)])
        self.assertFalse(invalid["response"]["ok"], invalid)
        self.assertFalse((self.root / self.initial_paths[0]).exists())
        sibling = (self.root / self.initial_paths[1]).read_bytes()
        valid = self.collect_public([arrival(1, revision=2), arrival(2)])
        self.assert_collected(valid, [1, 2])
        accepted = self.originals()
        self.assertEqual(accepted[self.initial_paths[0]], answer(1, revision=2).encode("utf-8"))
        self.assertEqual(accepted[self.initial_paths[1]], sibling)
        self.assert_collected(self.collect_public([
            arrival(1, "unable_to_review", revision=3), arrival(2, "changes_requested", revision=2)]), [1, 2])
        self.assertEqual(self.originals(), accepted)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assertEqual(report["status"], "completed", report)
        observations = {row["review_provenance"]["host_observation"]["reviewer_session_id"]:
            row["review_provenance"]["host_observation"] for row in self.audited_receipts()}
        self.assertEqual(observations[reviewer(1)]["turn_id"], turn(1, 2))
        self.assertEqual(observations[reviewer(2)]["turn_id"], turn(2))
        for observed in observations.values():
            self.assertEqual(observed["binding_source"], dict(adapter="codex-app-tools-review-answer",
                version=2, operation="reviewer_tracking"))

    def bind_pending(self):
        observed = self.collect_public([arrival(1, status="inProgress"), arrival(2, status="inProgress")])
        self.assertTrue(observed["response"].get("bound"), observed)
        self.assertEqual(observed["response"]["collected"], [])
        self.assertTrue(all(not (self.root / path).exists() for path in self.initial_paths))

    def assert_stale_unpublished(self):
        stale = self.collect_public([arrival(1), arrival(2)])
        self.assertFalse(stale["response"]["ok"], stale)
        self.assertTrue(all(not (self.root / path).exists() for path in self.initial_paths))
        self.assertEqual(self.current_receipts(), [])

    def test_contract_change_rejects_outstanding_answers_before_publication(self):
        self.bind_pending()
        self.cli("task", "edit", self.task_id, "--contract-scope", "Changed explicitly approved scope",
            "--contract-acceptance", "Changed explicitly approved acceptance",
            "--contract-authority-ref", f"user_instruction:{self.task_id}:2",
            "--contract-change-reason", "Isolated invalidation scenario")
        self.assert_stale_unpublished()

    def test_new_target_rejects_outstanding_answers_before_publication(self):
        self.bind_pending()
        changed = self.invoke("prepare-finalization", "--repo", str(self.root), "--directory=reviews/g2",
            "--commit-message", "Update the staged fixture again", "target", self.task_id, "--kind=git_snapshot")
        self.assertEqual(changed.returncode, 0, changed.stdout or changed.stderr)
        self.assertEqual(json.loads(changed.stdout)["source"]["review_target"]["generation"], 2)
        self.assert_stale_unpublished()

    def test_changed_reviewed_material_rejects_outstanding_answers(self):
        self.bind_pending()
        (self.root / "source.py").write_text("value = 3\n", encoding="utf-8")
        self.git("add", "source.py")
        self.assert_stale_unpublished()

    def test_superseding_unjudged_round_requires_a_new_arm_and_excludes_old_answer(self):
        prior, retained, originals = self.registered_blocker("unable_to_review")
        first = self.continue_reviewer(prior)
        first_path = first["review_requests"][0]["result_path"]
        armed = self.collect_public([arrival(1, "unable_to_review")], action="arm")
        self.assertTrue(armed["response"]["ok"], armed)
        second = self.continue_reviewer(prior, directory="reviews/continued-again")
        self.assertNotEqual(second["continuation_id"], first["continuation_id"])
        second_path = second["review_requests"][0]["result_path"]
        unarmed = self.collect_public([arrival(1, revision=2)])
        self.assertFalse(unarmed["response"]["ok"], unarmed)
        armed = self.collect_public([arrival(1, revision=2)], action="arm")
        self.assertTrue(armed["response"]["ok"], armed)
        excluded = self.collect_public([arrival(1, revision=2)])
        self.assertFalse(excluded["response"]["ok"], excluded)
        self.assertFalse((self.root / first_path).exists())
        self.assertFalse((self.root / second_path).exists())
        self.assert_collected(self.collect_public([arrival(1, revision=3)]), [1])
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assertEqual(report["status"], "completed", report)
        self.assertFalse((self.root / first_path).exists())
        self.assertEqual(self.originals(), originals)
        self.assertIn(retained, [row["review_receipt_id"] for row in self.current_receipts()])
