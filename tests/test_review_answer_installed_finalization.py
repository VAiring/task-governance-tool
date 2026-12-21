"""Installed collected originals through the existing commit/completion path."""
from __future__ import annotations
import hashlib
import json
import os
import subprocess
import sys
from unittest import mock

from tests import test_review_finalization as old_finalization
from tests import test_review_handoff_preparation as fixtures
from tests import test_review_answer_installed as collection_fixture


FINALIZE = r'''
import json,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from task_governance_tool import review_finalization as f,usage_evidence_service
from task_governance_tool.session_identity import capture_caller_identity
repo,task,mode=Path(sys.argv[2]),sys.argv[3],sys.argv[4]
usage_patch=patch.object(usage_evidence_service,'read_task_usage',wraps=usage_evidence_service.read_task_usage)
usage=usage_patch.start()
service=f.Finalizer(repo,task,capture_caller_identity())
registered,lookups=0,[]
register=f.Core.register;lookup=f.Core.collection_registration
def observe_lookup(self,task,submission):
 stage=service.journal.read().registration
 result=lookup(self,task,submission)
 lookups.append([stage,result['status']])
 return result
def interrupted(self,task,submission,**kwargs):
 global registered
 registered+=1
 register(self,task,submission,**kwargs)
 raise OSError('isolated lost core registration acknowledgement')
def forbidden(*args,**kwargs):raise AssertionError('registered source dispatched twice')
with patch.object(f.Core,'register',interrupted if mode=='lose-registration-output' else forbidden),patch.object(f.Core,'collection_registration',observe_lookup):
 result=service.execute(resume_registered=mode!='lose-registration-output')
assert usage.call_count==0,usage.call_count
usage_patch.stop()
print(json.dumps(dict(report=result,registrations=registered,lookups=lookups),ensure_ascii=True))
'''


PREWRITER_FAILURE = r'''
import json,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from task_governance_tool import review_finalization as f,review_answer_registration as registration
from task_governance_tool.review_answer_collection import CollectionService
from task_governance_tool.session_identity import capture_caller_identity
from task_governance_tool.storage import StorageError
repo,task,mode=Path(sys.argv[2]),sys.argv[3],sys.argv[4]
service=f.Finalizer(repo,task,capture_caller_identity())
read=service.core.read
reads=0
def busy(*args,**kwargs):raise StorageError('database_busy','task database is busy')
def preflight_read(*args,**kwargs):
 global reads
 reads+=1
 if reads==2:busy()
 return read(*args,**kwargs)
if mode=='preflight':target,method,value=service.core,'read',preflight_read
# dispatch() saves the outer reservation immediately before marking the first source.
elif mode=='reserved':target,method,value=CollectionService,'mark_registration_locked',busy
elif mode=='dispatched':target,method,value=registration,'connect_initialized',busy
else:raise AssertionError('unexpected injection')
with patch.object(target,method,side_effect=value) as injected:
 result=service.execute()
 if mode=='reserved':injected.assert_called_once()
print(json.dumps(result,ensure_ascii=True))
'''


RESUME_COLLECTED = r'''
import json
import os
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

scripts,repo=map(Path,sys.argv[1:3])
offer=json.loads(sys.argv[3])
bootstrap=runpy.run_path(str(scripts/'review_wait_server.py'),run_name='installed_review_wait_server')
from task_governance_tool import review_handoff_originals,verification_entry
from task_governance_tool.review_finalization import Finalizer
from task_governance_tool.review_session_transport import decode_submission
from task_governance_tool.review_wait_runtime.project_server import ProjectConfig,ProjectReviewWaitSession
from task_governance_tool.review_wait_runtime.review_wait_host import ChildTurn
from task_governance_tool.review_wait_runtime.review_wait_server import _call
from task_governance_tool.session_identity import capture_caller_identity

caller=capture_caller_identity()
parent=caller.require()
call_id=os.environ['CODEX_TOOL_CALL_ID']
turn='25000000-0000-4000-8000-000000000001'
journal=Finalizer(repo,offer['task_id'],caller,generation=offer['target_generation']).journal
intent=journal.read()
_,framed=review_handoff_originals.submission(repo,intent.packet_path,intent.result_paths)
sources={item.session_binding.session_id:item.metadata['source_identity']['turn_id']
         for item in decode_submission(framed).items}
if sys.argv[4] == 'True':
    sources[next(iter(sources))] = '25000000-0000-4000-8000-000000000099'
class Reader:
    def observe_command(self,project,actual,call):
        assert (project,actual,call)==(repo,turn,call_id)
        return ChildTurn(parent,turn,'inProgress','active')
    def _read_status(self,session):
        if sys.argv[5] in ('lost_after_registration', 'busy_after_loss') and journal.read_observation().registration == 'succeeded':
            if sys.argv[5] == 'busy_after_loss':
                from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
                self.busy = patch.object(type(journal), '_update_reviewers',
                                         side_effect=RepositoryError('writer_busy')).start()
            raise OSError('isolated reviewer read failure')
        if sys.argv[5:] == ['notLoaded']:
            return ChildTurn(session,sources[session],'completed','notLoaded')
        return ChildTurn(session,sources[session],'completed','idle')
session=ProjectReviewWaitSession(ProjectConfig(repo,scripts/'fixture-host.mjs',repo,'UTC'),
    runtime_identity=bootstrap['runtime_identity'])
try:
    reader = Reader()
    with patch.object(verification_entry._EntryReader,'from_environment',return_value=reader):
        result=_call(dict(name='review_verification_entry',arguments=dict(event='PostToolUse',
                session_id=parent,turn_id=turn,tool_use_id=call_id),
            _meta=dict(threadId=parent)),session)
    if sys.argv[5] == 'busy_after_loss':
        reader.busy.assert_called_once()
    print(json.dumps(result['structuredContent']))
finally:
    session.close()
'''


REGISTER_EXIT_FAILURE = r'''
import io,json,sys
from contextlib import contextmanager,redirect_stdout
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from task_governance_tool import cli,review_answer_registration as registration
from task_governance_tool.review_answer_preparation import locate
from task_governance_tool.review_answer_handoff import initial_submission,RegistrationAdmission
from task_governance_tool.review_handoff_transport import decode_packet
from task_governance_tool.review_wait_runtime.review_wait_repository import RepositoryError
repo,packet_path=Path(sys.argv[2]),sys.argv[3]
packet_raw=(repo/packet_path).read_bytes()
resolution,root=locate(repo,packet_path,packet_raw,decode_packet(packet_raw))
task,raw=initial_submission(repo,root,resolution,root.result_paths)
admission=registration.registration_admission
actual_confirm=RegistrationAdmission.confirm
confirmations=0
@contextmanager
def failed_exit(*args,**kwargs):
 with admission(*args,**kwargs) as admitted:
  yield admitted
 raise RepositoryError('SENTINEL private lease cleanup detail')
def confirm(self,result):
 global confirmations
 confirmations+=1
 return actual_confirm(self,result)
class Input:
 buffer=io.BytesIO(raw)
output=io.StringIO()
with patch.object(sys,'stdin',Input()),redirect_stdout(output),patch.object(registration,'registration_admission',failed_exit),patch.object(RegistrationAdmission,'confirm',confirm),patch.object(registration,'add_collected_review_results',wraps=registration.add_collected_review_results) as writer:
 code=cli.main(['--repo',str(repo),'review','result','add',task,'--json'])
print(json.dumps(dict(code=code,response=json.loads(output.getvalue()),confirmations=confirmations,writer_calls=writer.call_count)))
'''


REGISTER_OBSERVATION = r'''
import io, json, subprocess, sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
from task_governance_tool import cli, review_handoff_transport as files
from task_governance_tool.review_answer_handoff import initial_submission
from task_governance_tool.review_answer_preparation import locate
from task_governance_tool.review_effect_scope import task_effect_is_held

repo, packet, entrypoint, priority, change_index = Path(sys.argv[2]), *sys.argv[3:]
packet_raw = (repo / packet).read_bytes()
resolution, root = locate(repo, packet, packet_raw, files.decode_packet(packet_raw))
task, raw = initial_submission(repo, root, resolution, root.result_paths)
observe_paths = files.observe_ignored_paths
observations = []

def observe(repo, names, *, observe=None, **options):
    def outside_task():
        assert not task_effect_is_held()
        completed = subprocess.run([sys.executable, '-I', '-S', '-B', entrypoint, '--repo', str(repo),
            'task', 'edit', task, '--priority', priority, '--json'], cwd=repo, capture_output=True, check=True)
        reply = json.loads(completed.stdout)
        observations.append((reply['ok'], reply['data']['task']['priority']))
        observe()

    admitted = observe_paths(repo, names, observe=outside_task if observe is not None else None, **options)
    if observe is not None and change_index == 'change-index':
        subprocess.run(['git', 'update-index', '--force-remove', 'source.py'], cwd=repo, check=True)
    return admitted

class Input:
    buffer = io.BytesIO(raw)

output = io.StringIO()
with patch.object(sys, 'stdin', Input()), redirect_stdout(output), patch.object(files, 'observe_ignored_paths', observe):
    code = cli.main(['--repo', str(repo), 'review', 'result', 'add', task, '--json'])
print(json.dumps(dict(code=code, response=json.loads(output.getvalue()), observations=observations)))
'''


RECOVERY_LEASE_REFUSAL = r'''
import json,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,sys.argv[1])
from task_governance_tool import review_finalization as f,review_handoff_originals
from task_governance_tool.review_answer_handoff import registration_admission
from task_governance_tool.review_session_transport import decode_submission
from task_governance_tool.session_identity import capture_caller_identity
repo,task=Path(sys.argv[2]),sys.argv[3]
service=f.Finalizer(repo,task,capture_caller_identity())
record=service.journal.read()
_,raw=review_handoff_originals.submission(repo,record.packet_path,record.result_paths)
with registration_admission(repo,decode_submission(raw),service.caller):
 with patch.object(service.core,'register',side_effect=AssertionError('competing registration')) as register:
  report=service.execute()
  assert register.call_count==0
print(json.dumps(report))
'''


class InstalledAnswerFinalizationTests(fixtures.PreparationFixture):
    git=fixtures.ReviewerMaterialTests.git
    committed_fixture=fixtures.ReviewerMaterialTests.committed_fixture
    finalize=old_finalization.InstalledFinalizationTests.finalize
    collect=collection_fixture.InstalledAnswerTests.collect
    service=old_finalization.InstalledFinalizationTests.service

    def invoke(self, *args, raw=None, reviewer=None):
        if args[0] == "prepare-finalization":
            return self.invoke_legacy_integrated(*args, raw=raw, reviewer=reviewer)
        return collection_fixture.legacy_invoke(self, *args, raw=raw, reviewer=reviewer)

    def setUp(self):
        super().setUp()
        self.cli('setup','--review-answer-collection','on','--review-wait','off')

    def prepared(self, *, contract=False, manual=False):
        self.committed_fixture()
        if contract:
            task = self.cli('task', 'add', '--title', 'Contract-bearing collected completion',
                '--review-tier', '2', '--status', 'ready',
                '--verification', 'Focused isolated verification')['task']['task_id']
            self.cli('task', 'edit', task, '--contract-scope', 'Implement bounded task',
                '--contract-acceptance', 'Two independent collected passes',
                '--contract-authority-ref', 'user:isolated-completion-regression', '--status', 'in_progress')
            self.cli('task', 'edit', task, '--status', 'review_pending')
        else:
            task=self.task('Focused isolated verification')
        (self.root/'source.py').write_text('value = 2\n',encoding='utf-8')
        self.git('add','source.py')
        operation = 'prepare' if manual else 'prepare-finalization'
        subject = () if manual else ('--commit-message', 'Update the staged fixture')
        targeted=self.invoke(operation,'--repo',str(self.root),'--directory=reviews/g1',
            *subject,'target',task,'--kind=git_snapshot')
        self.assertEqual(targeted.returncode,0,targeted.stdout or targeted.stderr)
        target=json.loads(targeted.stdout)
        self.assertEqual(target['handoff'],{'status':'not_applicable'})
        prepared=self.invoke(operation,'--repo',str(self.root),'--directory=reviews/g1',
            'receipt',task,'--result=pass','--duration-ms=1','--scope-coverage=full',
            '--expected-target-generation='+str(target['source']['review_target']['generation']))
        self.assertEqual(prepared.returncode,0,prepared.stdout or prepared.stderr)
        context=json.loads(prepared.stdout)['handoff']
        if manual:
            self.assertIn('submit_command', context)
        else:
            self.assertEqual(context['finalization']['status'],'prepared')
        self.assertEqual(context['preparation']['route'],'manual' if manual else 'integrated')
        self.assertEqual(context['answer_protocol'],'review-answer-v1')
        return task,context

    def ready(self,mode='collect-parent', *, contract=False, manual=False):
        self.task_id,self.handoff=self.prepared(contract=contract, manual=manual)
        self.packet=self.handoff['packet_path']
        self.results=tuple(row['result_path'] for row in self.handoff['review_requests'])
        observed=self.collect(mode)
        self.assertEqual(observed['publications'],['saved','saved'])
        return {path:hashlib.sha256((self.root/path).read_bytes()).hexdigest() for path in self.results}

    def instrumented(self,mode):
        completed=subprocess.run([sys.executable,'-I','-S','-B','-c',FINALIZE,
            str(self.install.skill_root/'scripts'),str(self.root),self.task_id,mode],cwd=self.root,capture_output=True,check=False)
        self.assertEqual(completed.returncode,0,completed.stdout or completed.stderr)
        return json.loads(completed.stdout)

    def prewriter_failure(self, mode):
        completed = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', PREWRITER_FAILURE,
            str(self.install.skill_root/'scripts'), str(self.root), self.task_id, mode],
            cwd=self.root, capture_output=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stdout or completed.stderr)
        return json.loads(completed.stdout)

    def check_registration_observation(self, classification, states):
        def snapshot():
            return {path.relative_to(self.root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for directory in (self.root/'.taskgov', self.root/'reviews')
                for path in directory.rglob('*') if path.is_file()}
        before = snapshot()
        checked, report = self.finalize(self.task_id, check=True)
        self.assertEqual(checked.returncode, 0, report)
        observation = report['registration_observation']
        self.assertEqual(observation['classification'], classification, observation)
        self.assertEqual(observation['reason'], None)
        self.assertEqual(observation['native']['status'], 'absent')
        self.assertEqual(observation['native']['preparation_id'], observation['preparation_id'])
        self.assertEqual(observation['native']['submission_digest'], observation['submission_digest'])
        self.assertEqual([row['state'] for row in observation['sources']], states)
        self.assertEqual(snapshot(), before, 'check must not write or create state, originals or lease files')
        return report

    def test_resume_worker_renews_git_exclusion_before_terminal_save(self):
        probe = r"""
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from task_governance_tool import review_resume as recovery
from task_governance_tool.review_handoff_scope import resolve
from task_governance_tool.session_identity import CallerIdentity

repo = Path(sys.argv[2])
scope = resolve(repo, writing=True)
scope.paths.review_wait_root.mkdir(parents=True, exist_ok=True)
finalizer = SimpleNamespace(repo=repo, resolution=scope, task_id="tg_task_" + "a"*16,
    caller=CallerIdentity("00000000-0000-4000-8000-000000000100"), generation=1)
worker = recovery.ResumeWorker()
session = SimpleNamespace(closed=False, _worker_scope=nullcontext)
effects = []
for attempt, withdraw in (("a"*64, False), ("b"*64, True)):
    def execute():
        if withdraw:
            with (repo / ".gitignore").open("a", encoding="ascii") as handle:
                handle.write("\n!/.taskgov/\n")
        effects.append(attempt)
        return {"ok": True}

    assert worker.start(session, finalizer, attempt, "basis", execute) == "resume_accepted"
    worker.thread.join(30)
    assert not worker.thread.is_alive()
    assert scope.paths.verification_resume_observation(attempt, terminal=False).exists()
    assert scope.paths.verification_resume_observation(attempt, terminal=True).exists() == (not withdraw)
assert worker.close() and effects == ["a"*64, "b"*64]
"""
        completed = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", probe,
            str(self.helper.parent), str(self.root)], cwd=self.root, capture_output=True, timeout=100)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        attempt = "b" * 64
        inspected = subprocess.run([sys.executable, "-I", "-S", "-B", str(self.helper), "finalize",
            "--repo", str(self.root), "--task-id", "tg_task_" + "a"*16, "--target-generation", "1",
            "--resume-id", attempt], cwd=self.root, capture_output=True, timeout=75)
        self.assertEqual(inspected.returncode, 1, inspected.stderr)
        result = json.loads(inspected.stdout)
        self.assertEqual(result["resume_observation"], dict(resume_id=attempt, outcome="unknown"))
        self.assertIn("next_action", result)
        self.assertNotIn("stages", result)

    def test_busy_before_source_dispatch_preserves_or_recovers_exact_original_intent(self):
        originals = self.ready()
        before = self.git('rev-parse', 'HEAD')
        first = self.prewriter_failure('preflight')
        self.assertEqual(first['blocking_code'], 'database_busy', first)
        self.assertEqual(first['stages']['registration'], 'not_started')
        reserved = self.prewriter_failure('reserved')
        self.assertEqual(reserved['blocking_code'], 'database_busy', reserved)
        self.assertEqual(reserved['stages']['registration'], 'dispatching')
        self.assertEqual(reserved['observed_registered_receipt_ids'], [])
        self.assertEqual([row['state'] for row in self.collect('inspect')['states']], ['not_started']*2)
        report = self.check_registration_observation('not_dispatched', ['not_started']*2)
        self.assertEqual(report['stages']['registration'], 'dispatching')
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assert_preserved(originals, report)

    def test_busy_after_source_dispatch_uses_settled_recovery_once(self):
        originals = self.ready()
        before = self.git('rev-parse', 'HEAD')
        first = self.prewriter_failure('dispatched')
        self.assertEqual(first['blocking_code'], 'database_busy', first)
        self.assertEqual(first['stages']['registration'], 'dispatching')
        self.assertEqual(first['observed_registered_receipt_ids'], [])
        self.assertEqual([row['state'] for row in self.collect('inspect')['states']], ['dispatched']*2)
        self.check_registration_observation('dispatched', ['dispatched']*2)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assert_preserved(originals, report)
        receipt_ids = report['registered_receipt_ids']
        repeated, report = self.finalize(self.task_id)
        self.assertEqual(repeated.returncode, 0, report)
        self.assertEqual(report['registered_receipt_ids'], receipt_ids)
        self.assert_preserved(originals, report)

    def test_competing_source_lease_blocks_recovery_until_the_existing_writer_is_excluded(self):
        originals = self.ready()
        before = self.git('rev-parse', 'HEAD')
        failed = self.prewriter_failure('dispatched')
        self.assertEqual(failed['stages']['registration'], 'dispatching')
        held = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', RECOVERY_LEASE_REFUSAL,
            str(self.install.skill_root/'scripts'), str(self.root), self.task_id],
            cwd=self.root, capture_output=True, check=False)
        self.assertEqual(held.returncode, 0, held.stdout or held.stderr)
        report = json.loads(held.stdout)
        self.assertEqual(report['stages'], dict(registration='dispatching', commit='not_started', completion='not_started'))
        self.assertEqual(report['observed_registered_receipt_ids'], [])
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assert_preserved(originals, report)

    def assert_preserved(self,originals,report):
        self.assertEqual(report['status'],'completed',report)
        self.assertEqual(report['stages'],dict(registration='succeeded',commit='succeeded',completion='succeeded'))
        self.assertEqual(len(report['registered_receipt_ids']),2)
        for row in report['originals']:
            self.assertEqual(row['status'],'available',row)
            self.assertEqual(row['review']['checks'],['Complete assigned material inspected'])
            self.assertEqual(row['review']['limitations'],['Offline public host fixture'])
            self.assertEqual(row['review']['findings'],[])
            self.assertNotIn('provenance',row['review'])
        self.assertEqual({path:hashlib.sha256((self.root/path).read_bytes()).hexdigest() for path in self.results},originals)
        self.assertEqual(self.git('show','HEAD:source.py'),b'value = 2\n')
        shown=self.cli('task','show',self.task_id)
        self.assertEqual(shown['task']['status'],'done')
        self.assertEqual(shown['review_evidence']['counts']['receipts_current_generation'],2)

    def test_existing_finalizer_commits_and_completes_collected_answers_once(self):
        originals=self.ready()
        before=self.git('rev-parse','HEAD')
        checked,check=self.finalize(self.task_id,check=True)
        self.assertEqual(checked.returncode,0,check)
        self.assertEqual(check['stages'],dict(registration='not_started',commit='not_started',completion='not_started'))
        self.assertNotIn('registration_observation', check)
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        completed,report=self.finalize(self.task_id)
        self.assertEqual(completed.returncode,0,report)
        self.assert_preserved(originals,report)
        commit=self.git('rev-parse','HEAD')
        for check_only in (True,False):
            repeated,second=self.finalize(self.task_id,check=check_only)
            self.assertEqual(repeated.returncode,0,second)
            self.assertEqual(second['commit_id'],report['commit_id'])
            self.assertNotIn('registration_observation', second)
            self.assert_preserved(originals,second)
            self.assertEqual(self.git('rev-parse','HEAD'),commit)

    def _submitted_and_published(self):
        originals = self.ready()
        service = self.service(self.task_id)
        intent = service.journal.read()
        self.assertEqual((intent.registration, intent.commit, intent.completion),
                         ("not_started", "not_started", "not_started"))
        submitted = self.invoke("submit", "--repo", str(self.root), "--packet", self.packet, "--", *self.results)
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        self.assertEqual(service.journal.read(), intent)
        self.git("commit", "-m", "Manually publish the collected review target")
        revision = self.git("rev-parse", "HEAD").decode("ascii").strip()
        return service, intent, originals, revision

    def test_recovers_collected_initial_public_submit_and_manual_open_on_first_resume(self):
        from task_governance_tool import review_finalization
        from task_governance_tool.session_identity import CallerIdentity

        service, intent, originals, revision = self._submitted_and_published()
        shown = self.cli("task", "show", self.task_id)
        self.assertEqual(shown["task"]["status"], "review_pending")
        for key in ("review_evidence", "verification_evidence"):
            self.assertTrue(shown[key]["gate"]["satisfied"])
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        native = service.core.collection_registration
        complete = service.core.complete
        authorize = mock.Mock()
        path = self.root / self.results[0]
        other = self.root / self.results[1]
        saved = path.read_bytes()

        def resume():
            return service.execute(resume_registered=True,
                expected_resume_basis=review_finalization.resume_basis_digest(intent),
                authorize_unstarted_registration=authorize)

        def reorder(*args, **kwargs):
            result = native(*args, **kwargs)
            return {**result, "entries": list(reversed(result["entries"]))}

        with (mock.patch.object(service.core, "register") as register,
              mock.patch.object(service.core, "complete", wraps=complete) as completion,
              mock.patch.object(review_finalization.git, "create_candidate") as candidate,
              mock.patch.object(review_finalization.git, "publish_candidate") as publish):
            try:
                path.unlink()
                missing = resume()
                path.write_bytes(other.read_bytes())
                wrong_actor = resume()
            finally:
                path.write_bytes(saved)
            with mock.patch.object(service.core, "collection_registration", side_effect=reorder):
                wrong_order = resume()
            with mock.patch.object(review_finalization.git, "observe_publication", side_effect=
                                   review_finalization.git.FinalizationGitError("finalization_git_outcome_unknown")):
                uncertain_ref = resume()
            with mock.patch.object(service, "caller", CallerIdentity("a0000000-0000-4000-8000-000000000001")):
                with self.assertRaises(review_finalization.FinalizationError) as wrong_owner:
                    resume()
            self.assertEqual(wrong_owner.exception.code, "review_target_mismatch")
            for refused in (missing, wrong_actor, wrong_order, uncertain_ref):
                self.assertEqual(refused["status"], "attention_required", refused)
                self.assertEqual(refused["stages"], dict.fromkeys(("registration", "commit", "completion"), "not_started"), refused)
            self.assertEqual(wrong_order["blocking_code"], "finalization_registration_unknown", wrong_order)
            self.assertEqual(uncertain_ref["blocking_code"], "finalization_git_outcome_unknown", uncertain_ref)
            self.assertEqual(service.journal.read(), intent)
            self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
            for writer in (register, completion, candidate, publish, authorize):
                writer.assert_not_called()

            resumed = resume()
            self.assertEqual((resumed["status"], resumed["commit_id"], resumed["candidate_commit_id"]),
                             ("completed", revision, None), resumed)
            self.assertEqual(sum(not call.kwargs.get("check", False) for call in completion.call_args_list), 1)
            for writer in (register, candidate, publish, authorize):
                writer.assert_not_called()
        self.assertEqual(self.git("reflog", "show", "--format=%H", "HEAD"), before[1])
        self.assertEqual(self.cli("task", "show", self.task_id)["completion_history"]["total"], 1)
        self.assert_preserved(originals, resumed)

    def test_recovers_collected_initial_public_submit_and_manual_done_on_first_resume(self):
        from task_governance_tool import review_finalization

        service, intent, originals, revision = self._submitted_and_published()
        completed = self.cli("task", "complete", self.task_id, "--verification-complete", "--review-complete",
                             "--completion-evidence-kind", "git_commit", "--completion-revision", revision)
        self.assertEqual(completed["task"]["status"], "done")
        done = self.cli("task", "show", self.task_id)["task"]
        self.assertEqual(done["completion_evidence_revision"], revision)
        self.assertEqual(done["ownership"]["execution_id"], intent.basis["execution_id"])
        self.assertEqual((done["ownership"]["state"], done["ownership"]["generation"]),
                         ("none", intent.basis["ownership_generation"] + 1))
        self.assertEqual(service.journal.read(), intent)
        before = self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")
        lookup = service.core.collection_registration
        native_bases = []

        def observe_native(*args, **kwargs):
            result = lookup(*args, **kwargs)
            native_bases.append(result["current_basis"])
            return result

        with (mock.patch.object(service.core, "collection_registration", side_effect=observe_native),
              mock.patch.object(service.core, "register") as register,
              mock.patch.object(service.core, "complete") as complete,
              mock.patch.object(review_finalization.git, "create_candidate") as candidate,
              mock.patch.object(review_finalization.git, "publish_candidate") as publish):
            recovered = service.execute(resume_registered=True)
        for writer in (register, complete, candidate, publish):
            writer.assert_not_called()
        self.assertEqual(native_bases, [False])
        self.assertEqual((recovered["status"], recovered["commit_id"], recovered["candidate_commit_id"]),
                         ("completed", revision, None), recovered)
        self.assertEqual(recovered["registered_receipt_ids"], recovered["observed_registered_receipt_ids"])
        self.assert_preserved(originals, recovered)
        self.assertEqual((self.install.db_path.read_bytes(), self.git("reflog", "show", "--format=%H", "HEAD")), before)
        self.assertEqual(self.cli("task", "show", self.task_id)["completion_history"]["total"], 1)

    def test_contract_bearing_finalizer_writes_completion_after_successful_check(self):
        originals = self.ready(contract=True)
        shown = self.cli('task', 'show', self.task_id)
        self.assertEqual(shown['contract']['revision'], 1)
        checked, check = self.finalize(self.task_id, check=True)
        self.assertEqual(checked.returncode, 0, check)
        completed, report = self.finalize(self.task_id)
        self.assertEqual(completed.returncode, 0, report)
        self.assert_preserved(originals, report)
        repeated, report = self.finalize(self.task_id)
        self.assertEqual(repeated.returncode, 0, report)
        self.assert_preserved(originals, report)

    def test_contract_bearing_public_submit_and_manual_completion_write_same_gate(self):
        originals = self.ready(contract=True, manual=True)
        submitted = self.invoke('submit', '--repo', str(self.root), '--packet', self.packet,
            '--', *self.results)
        self.assertEqual(submitted.returncode, 0, submitted.stdout or submitted.stderr)
        self.git('commit', '-m', 'Complete isolated collected review target')
        commit = self.git('rev-parse', 'HEAD').decode().strip()
        arguments = ('task', 'complete', self.task_id, '--verification-complete', '--review-complete',
            '--completion-evidence-kind', 'git_commit', '--completion-revision', commit)
        checked = self.cli(*arguments, '--check', '--read-only')
        self.assertTrue(checked['ready'], checked)
        completed = self.cli(*arguments)
        self.assertEqual(completed['task']['status'], 'done')
        self.assertEqual({path: hashlib.sha256((self.root/path).read_bytes()).hexdigest()
            for path in self.results}, originals)

    def test_public_registration_keeps_success_when_admission_exit_fails(self):
        originals=self.ready()
        before=self.git('rev-parse','HEAD')
        completed=subprocess.run([sys.executable,'-I','-S','-B','-c',REGISTER_EXIT_FAILURE,
            str(self.install.skill_root/'scripts'),str(self.root),self.packet],
            cwd=self.root,capture_output=True,check=False)
        self.assertEqual(completed.returncode,0,completed.stdout or completed.stderr)
        observed=json.loads(completed.stdout)
        self.assertEqual((observed['code'],observed['confirmations'],observed['writer_calls']),(0,1,1))
        response=observed['response']
        self.assertTrue(response['ok'],response)
        self.assertEqual(response['errors'],[])
        self.assertEqual(len(response['data']['receipts']),2)
        self.assertEqual(response['warnings'],[{
            'code':'collection_registration_acknowledgement_unavailable',
            'message':'Review results were recorded. Collection acknowledgement is unresolved; do not resubmit.'}, {
            'code':'backup_request_deferred',
            'message':'Backup request was deferred; task result is unchanged'}])
        self.assertNotIn(b'SENTINEL',completed.stdout+completed.stderr)
        state=self.collect('inspect')
        self.assertEqual([row['state'] for row in state['states']],['registered','registered'])
        audit=self.cli('task','show',self.task_id,'--audit',
            '--collection-preparation',state['preparation_id'],
            '--collection-submission',state['states'][0]['submission_digest'])['collection_registration']
        self.assertEqual(audit['status'],'recorded')
        self.assertEqual([row['receipt_id'] for row in audit['entries']],
            [row['receipt']['review_receipt_id'] for row in response['data']['receipts']])
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        self.assertEqual({path:hashlib.sha256((self.root/path).read_bytes()).hexdigest() for path in self.results},originals)

    def test_lost_core_output_resumes_only_by_exact_public_inventory(self):
        originals=self.ready()
        before=self.git('rev-parse','HEAD')
        lost=self.instrumented('lose-registration-output')
        self.assertEqual(lost['registrations'],1)
        self.assertEqual(lost['lookups'],[['not_started','absent']])
        self.assertEqual(lost['report']['stages']['registration'],'dispatching')
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        self.assertEqual(self.cli('task','show',self.task_id)['review_evidence']['counts']['receipts_current_generation'],2)
        resumed=self.instrumented('resume-exact')
        self.assertEqual(resumed['registrations'],0)
        self.assertEqual(resumed['lookups'],[['dispatching','recorded']])
        self.assert_preserved(originals,resumed['report'])
        repeated=self.instrumented('already-completed')
        self.assertEqual((repeated['registrations'],repeated['lookups']),(0,[]))
        self.assert_preserved(originals,repeated['report'])

    def test_standard_resume_finishes_saved_initial_answers_without_rerunning_review(self):
        originals = self.ready()
        self.resume_saved_initial_answers(originals, 'not_started')

    def test_standard_resume_reconciles_complete_non_dispatch_after_outer_reservation(self):
        originals = self.ready()
        interrupted = self.prewriter_failure('reserved')
        self.assertEqual(interrupted['blocking_code'], 'database_busy', interrupted)
        self.assertEqual(interrupted['stages']['registration'], 'dispatching', interrupted)
        self.assertEqual([row['state'] for row in self.collect('inspect')['states']], ['not_started'] * 2)
        self.resume_saved_initial_answers(originals, 'dispatching')

    def test_changed_turn_before_registration_blocks_a_later_healthy_retry(self):
        self.ready(contract=True)
        self.prewriter_failure('dispatched')
        self.enable_resume()
        before = self.git('rev-parse', 'HEAD')
        for changed in (True, False):
            report = self.standard_resume(changed_turn=changed)
            self.assertEqual(report['reviewer_blocking_code'], 'finalization_reviewer_mismatch', report)
            self.assertEqual(report['stages']['registration'], 'dispatching')
            self.assertEqual(report['observed_registered_receipt_ids'], [])
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)

    def test_lost_reviewer_after_registration_cannot_publish_on_retry(self):
        self.check_lost_reviewer('lost_after_registration')

    def test_busy_saving_reviewer_loss_leaves_retry_blocked(self):
        self.check_lost_reviewer('busy_after_loss')

    def check_lost_reviewer(self, loss):
        self.ready(contract=True)
        self.enable_resume()
        before = self.git('rev-parse', 'HEAD')
        for state in (loss, 'idle'):
            report = self.standard_resume(reviewer_state=state)
            if state == 'busy_after_loss':
                self.assertEqual(report['blocking_code'], 'writer_busy', report)
            self.assertEqual(report['reviewer_blocking_code'], 'finalization_reviewer_unknown', report)
            self.assertEqual(report['stages'], dict(registration='succeeded', commit='not_started',
                                                    completion='not_started'))
            self.assertEqual(len(report['registered_receipt_ids']), 2)
            self.assertIsNone(report['candidate_commit_id'])
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertEqual(self.cli('task', 'show', self.task_id)['review_evidence']['counts']
                         ['receipts_current_generation'], 2)

    def test_standard_resume_after_busy_dispatch_preserves_negative_review_and_registers_once(self):
        originals = self.ready('collect-unable', contract=True)
        before = self.git('rev-parse', 'HEAD')
        interrupted = self.prewriter_failure('dispatched')
        self.assertEqual(interrupted['blocking_code'], 'database_busy')
        self.check_registration_observation('dispatched', ['dispatched'] * 2)
        self.enable_resume()
        recovered = self.standard_resume(reviewer_state='notLoaded')
        self.assertEqual(recovered['blocking_code'], 'review_unable', recovered)
        self.assertEqual(recovered['stages'], dict(registration='succeeded', commit='not_started',
                                                   completion='not_started'))
        ids = recovered['registered_receipt_ids']
        self.assertEqual(len(set(ids)), 2)
        again = self.standard_resume()
        self.assertEqual(again['registered_receipt_ids'], ids)
        self.assertEqual(again['blocking_code'], 'review_unable')
        self.assertIn('prior_maintenance_warnings', again['unavailable'])
        shown = self.cli('task', 'show', self.task_id)
        self.assertEqual(shown['review_evidence']['counts']['receipts_current_generation'], 2)
        self.assertEqual(shown['review_evidence']['counts']['unable_current_generation'], 1)
        self.assertEqual(self.git('rev-parse', 'HEAD'), before)
        self.assertEqual({path: hashlib.sha256((self.root/path).read_bytes()).hexdigest()
                          for path in self.results}, originals)

    def enable_resume(self):
        (self.root / '.codex').mkdir(exist_ok=True)
        (self.root / '.codex/config.toml').write_text('[mcp_servers.taskgov_review_wait]\ncommand="fixture"\n', encoding='utf-8')
        self.cli('setup', '--review-wait', 'on', '--review-answer-collection', 'on')

    def resume_saved_initial_answers(self, originals, initial_phase):
        self.enable_resume()
        checked, before = self.finalize(self.task_id, check=True)
        self.assertEqual(checked.returncode, 0, before)
        self.assertEqual(before['stages']['registration'], initial_phase)
        head = self.git('rev-parse', 'HEAD')
        result = self.standard_resume()
        self.assertEqual(result['status'], 'completed', result)
        self.assert_preserved(originals, result)
        self.assertEqual(self.git('rev-parse', 'HEAD^'), head)

    def standard_resume(self, *, changed_turn=False, reviewer_state='idle'):
        from uuid import uuid4
        environment = {**os.environ, 'CODEX_TOOL_CALL_ID': 'call_resume_' + uuid4().hex}
        command = [sys.executable, '-I', '-S', '-B', str(self.helper), 'prepare-finalization',
            '--repo', str(self.root), 'resume', self.task_id, '--target-generation', '1']
        reserved = subprocess.run(command, cwd=self.root, env=environment, capture_output=True, check=False)
        self.assertEqual(reserved.returncode, 0, reserved.stdout or reserved.stderr)
        offer = json.loads(reserved.stdout)
        self.assertEqual((offer['status'], offer['parent_may_end']), ('awaiting_host_hook', False))
        result = subprocess.run([sys.executable, '-I', '-S', '-B', '-c', RESUME_COLLECTED,
            str(self.helper.parent), str(self.root), json.dumps(offer), str(changed_turn), reviewer_state], cwd=self.root, env=environment,
            capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout or result.stderr)
        output = json.loads(result.stdout)
        self.assertNotIn('continue', output)
        report = json.loads(output['systemMessage'].removeprefix('Taskgov verification entry '))
        self.assertEqual((report['status'], report['parent_may_end']),
                         (report['finalization']['status'], False), report)
        return report['finalization']

    def test_unable_registers_but_blocks_commit_and_completion(self):
        originals=self.ready('collect-unable')
        before=self.git('rev-parse','HEAD')
        completed,report=self.finalize(self.task_id)
        self.assertNotEqual(completed.returncode,0,report)
        self.assertEqual(report['blocking_code'],'review_unable',report)
        self.assertEqual(report['stages'],dict(registration='succeeded',commit='not_started',completion='not_started'))
        self.assertEqual(len(report['registered_receipt_ids']),2)
        self.assertEqual(self.git('rev-parse','HEAD'),before)
        shown=self.cli('task','show',self.task_id)
        self.assertEqual(shown['task']['status'],'review_pending')
        self.assertEqual(shown['review_evidence']['counts']['receipts_current_generation'],2)
        self.assertEqual(shown['review_evidence']['counts']['unable_current_generation'],1)
        readiness=self.cli('task','complete',self.task_id,'--verification-complete','--review-complete','--commit-not-required','--check','--read-only')
        self.assertEqual(readiness['blocking_codes'],['review_unable'],readiness)
        self.assertEqual({path:hashlib.sha256((self.root/path).read_bytes()).hexdigest() for path in self.results},originals)
