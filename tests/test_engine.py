import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from swarmbridge.config import phase0_config
from swarmbridge.engine import Engine, validate_plan
from swarmbridge.store import Store


def task(name='alpha', **overrides):
    return dict(dict(id=name, objective='implement module', provider='codex', paths=['alpha.py'], depends_on=[]), **overrides)


class PlanTests(unittest.TestCase):
    def test_dag_and_provider_validation(self):
        plan = [task(), task('beta', provider='gemini', depends_on=['alpha'])]
        self.assertEqual(validate_plan(plan, {'codex','gemini'}), plan)
        for invalid in ([task(depends_on=['alpha'])], [task(depends_on=['missing'])],
                        [task(),task()], [task(provider='invented')],
                        [task(depends_on=['beta']),task('beta',depends_on=['alpha'])]):
            with self.assertRaises(ValueError):
                validate_plan(invalid, {'codex','gemini'})

    def test_unsafe_paths_and_reserved_ids(self):
        for path in ('../file','/tmp/file','.git/config','a\\b','C:file'):
            with self.assertRaises(ValueError):
                validate_plan([task(paths=[path])], {'codex'})
        with self.assertRaises(ValueError):
            validate_plan([task('coordinator')], {'codex'})


class EngineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.store = Store(self.home/'state.db')
        self.config = phase0_config(self.home, self.home, 'image')
        self.engine = Engine(self.config, self.home, self.store)
        self.store.create_run('run', dict(status='running', checks=[['python3','verify.py']], metadata={}))
        self.store.create_task('run', dict(id='coordinator',kind='coordinator'))
        self.engine.locks['run'] = asyncio.Lock()

    async def test_profile_registration_survives_service_restart(self):
        self.store.reserve_profile('codex-coordinator','run','coordinator')
        restarted = Engine(self.config,self.home,self.store)
        self.assertEqual(restarted.store.profile('codex-coordinator')['status'],'RESERVED')

    async def test_submit_plan_once_and_cross_provider_required(self):
        result = await self.engine._tool('run','swarm_submit_plan',{'tasks':[task()]})
        self.assertTrue(result['accepted'])
        self.assertIn('error',await self.engine._tool('run','swarm_submit_plan',{'tasks':[task()]}))
        self.assertEqual(self.store.get_task('run','alpha')['model'],'gpt-6.2-sol')

    async def test_finish_cannot_bypass_review_and_integration(self):
        self.store.create_task('run',dict(task(),status='completed'))
        self.assertFalse((await self.engine._tool('run','swarm_finish',{'summary':'claimed done'}))['ready'])
        self.store.update_task('run','alpha',status='integrated')
        self.assertTrue((await self.engine._tool('run','swarm_finish',{'summary':'done'}))['ready'])

    async def test_steering_does_not_claim_active_native_delivery(self):
        self.store.create_task('run',dict(task(),status='running'))
        result = await self.engine._tool('run','swarm_message',{'task_id':'alpha','text':'change scope'})
        self.assertFalse(result['delivered'])
        await self.engine.control('run','steer',{'text':'coordinator instruction'})
        state = await self.engine._tool('run','swarm_state',{})
        self.assertEqual(state['messages'],['coordinator instruction'])

    async def test_rejected_review_gets_one_repair_then_blocks(self):
        self.store.create_task('run',dict(task(),status='completed',base_commit='a'*40,commit='b'*40,artifact='candidate.bundle'))
        review = dict(id='review-alpha-0',kind='review',provider='gemini',review_of='alpha',objective='review')
        self.store.create_task('run',review)
        self.engine._native = AsyncMock(return_value={'ok':True,'review':{'verdict':'reject','findings':['bug'],'summary':'fix'}})
        await self.engine._execute('run',self.store.get_task('run',review['id']),self.config['profiles'][2])
        self.assertEqual(self.store.get_task('run','repair-alpha')['kind'],'repair')
        self.store.update_task('run','alpha',attempt=1)
        review['id']='review-alpha-1'
        self.store.create_task('run',review)
        await self.engine._execute('run',self.store.get_task('run',review['id']),self.config['profiles'][2])
        self.assertEqual(self.store.get_task('run','alpha')['status'],'blocked')

    async def test_only_accepted_review_can_integrate(self):
        self.store.create_task('run',dict(task(),status='completed',base_commit='a'*40,commit='b'*40,artifact='candidate.bundle'))
        self.store.create_task('run',dict(id='review-alpha',kind='review',provider='gemini',review_of='alpha'))
        self.engine._native=AsyncMock(return_value={'ok':True,'review':{'verdict':'accept','findings':[],'summary':'good'}})
        self.engine._integrate=AsyncMock()
        await self.engine._execute('run',self.store.get_task('run','review-alpha'),self.config['profiles'][2])
        self.engine._integrate.assert_awaited_once()

    async def test_restart_cleans_before_releasing_and_blocks_interrupted_run(self):
        self.store.reserve_profile('codex-coordinator','run','coordinator')
        self.store.record_container('codex-coordinator','run','coordinator','owned')
        self.engine.manager.list_owned=lambda:[{'Id':'owned','Config':{'Labels':dict(run='run',job='coordinator',profile='codex-coordinator')}}]
        def stop(cid):
            self.assertEqual(self.store.profile('codex-coordinator')['status'],'RESERVED')
            return False
        self.engine.manager.stop_owned=stop
        await self.engine.recover()
        self.assertEqual(self.store.profile('codex-coordinator')['status'],'QUARANTINED')
        self.assertEqual(self.store.get_run('run')['status'],'blocked')

    async def test_recovery_never_releases_a_different_container_reservation(self):
        self.store.reserve_profile('codex-coordinator','run','coordinator')
        self.store.record_container('codex-coordinator','run','coordinator','expected-container')
        self.engine.manager.list_owned=lambda:[{'Id':'different-container','Config':{'Labels':dict(run='run',job='coordinator',profile='codex-coordinator')}}]
        self.engine.manager.stop_owned=lambda cid:True
        self.engine.manager._handles['different-container']=object()
        self.engine.manager.remove=lambda handle:None
        await self.engine.recover()
        self.assertEqual(self.store.profile('codex-coordinator')['status'],'QUARANTINED')
        self.assertEqual(self.store.profile('codex-coordinator')['container_id'],'expected-container')

    async def test_wait_excludes_prior_tool_responses_and_advances_cursor(self):
        self.store.event('run','coordinator_response',{'recursive':'must not be reflected'})
        visible=self.store.event('run','worker_started',{'provider':'codex'},task_id='coordinator')
        result=await self.engine._tool('run','swarm_wait',{'after':0})
        self.assertEqual([e['seq'] for e in result['events']],[visible['seq']])
        self.assertEqual(result['after'],visible['seq'])


if __name__=='__main__':
    unittest.main()
