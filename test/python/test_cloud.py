from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, MagicMock
from ibm_cloud_sdk_core.api_exception import ApiException
from mlirq_qiskit.experiments import hardware
from mlirq_qiskit.experiments import cloud
from mlirq_qiskit.experiments.budget import Ledger
from mlirq_qiskit.experiments.cloud import GitState, CloudError, recover, new_window_allowed, verify_campaign
from mlirq_qiskit.experiments.common import read_json, write_json
from mlirq_qiskit.experiments.ibm_access import safe_error
import test_hardware_budget as fixtures


class CloudTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(['git', *map(str, args)], stderr=subprocess.DEVNULL, text=True).strip()

    def test_remote_checkpoint_excludes_locks_and_rejects_secrets_and_races(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            remote, local = root/'remote.git', root/'local'
            self.git('init', '--bare', remote)
            self.git('clone', remote, local)
            self.git('-C', local, 'checkout', '-b', 'mlirq-hardware-state')
            self.git('-C', local, 'config', 'user.email', 'test@example.invalid')
            self.git('-C', local, 'config', 'user.name', 'Test')
            (local/'.gitignore').write_text('*.lock\n*.tmp\n')
            (local/'campaign').mkdir()
            write_json(local/'campaign/state.json', {'jobs': []})
            self.git('-C', local, 'add', '.')
            self.git('-C', local, 'commit', '-m', 'initial')
            self.git('-C', local, 'push', 'origin', 'HEAD:refs/heads/mlirq-hardware-state')
            store = GitState(local, secrets=['fake-secret-value'])
            write_json(local/'campaign/state.json', {'jobs': ['reserved']})
            (local/'campaign/budget.json.lock').write_text('')
            store.checkpoint()
            self.assertIn('reserved', self.git('--git-dir', remote, 'show', 'mlirq-hardware-state:campaign/state.json'))
            self.assertNotIn('.lock', self.git('--git-dir', remote, 'ls-tree', '-r', '--name-only', 'mlirq-hardware-state'))
            saved = store.expected
            (local/'campaign/leak.json').write_text('fake-secret-value')
            with self.assertRaisesRegex(CloudError, 'Sensitive'):
                store.checkpoint()
            self.assertEqual(self.git('--git-dir', remote, 'rev-parse', 'mlirq-hardware-state'), saved)
            (local/'campaign/leak.json').unlink()
            store.expected = '0'*40
            with self.assertRaisesRegex(CloudError, 'concurrently'):
                store.checkpoint()

    def test_no_paid_submission_before_successful_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            backend = fixtures.HardwareCampaignTests().plan(output, n=1)
            path = output/'budget.json'
            Ledger.create(path, 100, 10)
            args = SimpleNamespace(output=directory, submit=True, max_jobs=1, budget_file=str(path),
                                   checkpoint=MagicMock(side_effect=CloudError('remote unavailable')))
            with patch.object(hardware, 'service') as connection, patch('qiskit_ibm_runtime.SamplerV2') as sampler:
                connection.return_value.backend.return_value = backend
                with self.assertRaisesRegex(CloudError, 'remote unavailable'):
                    hardware.submit(args)
                sampler.return_value.run.assert_not_called()
            self.assertEqual(read_json(output/'plan.json')['batches'][0]['state'], 'submission_started')
            self.assertEqual(Ledger(path).summary()['pending_reserved_seconds'], 20)

    def test_checkpoint_precedes_paid_call_and_follows_job_id(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            backend = fixtures.HardwareCampaignTests().plan(output, n=1)
            path = output/'budget.json'
            Ledger.create(path, 100, 10)
            events = []
            def checkpoint():
                events.append(('checkpoint', read_json(output/'plan.json')['batches'][0]['state']))
            args = SimpleNamespace(output=directory, submit=True, max_jobs=1, budget_file=str(path), checkpoint=checkpoint)
            def paid(*a, **kw):
                events.append(('paid', None))
                return SimpleNamespace(job_id=lambda: 'cloud-job')
            with patch.object(hardware, 'service') as connection, patch('qiskit_ibm_runtime.SamplerV2') as sampler:
                connection.return_value.backend.return_value = backend
                sampler.return_value.run.side_effect = paid
                hardware.submit(args)
            self.assertEqual(events, [('checkpoint','submission_started'),('paid',None),('checkpoint','submitted')])
            self.assertEqual(Ledger(path).data['jobs']['test-run:0']['job_id'], 'cloud-job')

    def test_uncertain_recovery_requires_one_exact_tag_match(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            fixtures.HardwareCampaignTests().plan(output, n=1)
            plan = read_json(output/'plan.json'); plan['batches'][0]['state']='submission_started'
            write_json(output/'plan.json', plan)
            args=SimpleNamespace(output=directory, checkpoint=MagicMock())
            connection=MagicMock()
            job=SimpleNamespace(tags=['test-run','batch-0'], backend=lambda:SimpleNamespace(name='ibm_fez'), job_id=lambda:'existing')
            with patch.object(hardware,'attach') as attach:
                for found in ([],[job,job]):
                    connection.jobs.return_value=found
                    with self.assertRaisesRegex(CloudError,'uniquely'):
                        recover(args,connection)
                attach.assert_not_called()
                connection.jobs.return_value=[job]
                recover(args,connection)
                self.assertEqual(attach.call_args.args[0].job_id,'existing')

    def test_later_windows_and_budget_cannot_be_reset(self):
        now=datetime.now(timezone.utc)
        campaign={'windows':{'w1':{'status':'complete','prepared_utc':now.isoformat()}}}
        with self.assertRaisesRegex(CloudError,'24 hours'):
            new_window_allowed(campaign, None, 'w2', now)
        new_window_allowed(campaign, None, 'w2', now+timedelta(days=1))
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); (root/'campaign').mkdir()
            ledger=Ledger.create(root/'campaign/budget.json')
            config={'campaign_id':'test','budget_id':ledger.data['budget_id'],'backends':['fez'],
                    'limit_seconds':3600,'reserve_seconds':600}
            write_json(root/'campaign/campaign.json',config)
            verify_campaign(SimpleNamespace(root=root),config)
            altered=dict(config,budget_id='replacement')
            with self.assertRaisesRegex(CloudError,'identity'):
                verify_campaign(SimpleNamespace(root=root),altered)

    def test_safe_diagnostics_never_include_error_message_or_credentials(self):
        inner=ApiException(400,message='BXNIM0415E Provided API key could not be found: FAKE_SECRET')
        outer=RuntimeError('crn:private-account-data')
        outer.__cause__=inner
        encoded=json.dumps(safe_error(outer))
        self.assertNotIn('FAKE_SECRET',encoded)
        self.assertNotIn('private-account-data',encoded)
        self.assertIn('api_key_rejected',encoded)
        self.assertIn('400',encoded)
        error=ValueError('The account does not have access to the instance crn:private-instance')
        encoded=json.dumps(safe_error(error))
        self.assertIn('instance_not_accessible_to_api_key',encoded)
        self.assertNotIn('crn:private-instance',encoded)

    def test_collect_is_read_only_and_pilot_resume_never_buys_a_second_pilot(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); folder=root/'campaign'; folder.mkdir()
            ledger=Ledger.create(folder/'budget.json')
            config={'campaign_id':'test','budget_id':ledger.data['budget_id'],
                    'backends':['ibm_fez','ibm_marrakesh'],'limit_seconds':3600,'reserve_seconds':600}
            campaign={**config,'code_revision':None,'windows':{'w1':{
                'status':'prepared','prepared_utc':datetime.now(timezone.utc).isoformat()}}}
            write_json(folder/'campaign.json',campaign)
            for backend in config['backends']:
                plan={'run_id':backend,'backend':backend,'circuits':[{} for _ in range(20)],
                      'batches':[{'state':'prepared','batch':i,'job_id':None,
                                  'order':['qiskit','qrisk','random','mlirq']} for i in range(40)]}
                write_json(folder/'runs'/f'w1-{backend}'/'plan.json',plan)
            store=SimpleNamespace(root=root,checkpoint=MagicMock())
            args=SimpleNamespace(mode='collect',window='w1',wall_minutes=1,poll_seconds=10)
            available={'backends':[{'backend':b,'operational':True,'catalog_target_supported':True}
                                   for b in config['backends']]}
            accepted=[]
            def submit(run):
                path=Path(run.output)/'plan.json'; plan=read_json(path); n=0
                for batch in plan['batches']:
                    if batch['state']=='prepared' and n<run.max_jobs:
                        key=(run.backend,batch['batch'])
                        self.assertNotIn(key,accepted)
                        accepted.append(key); n+=1
                        batch.update(state='collected',job_id=str(batch['batch']))
                write_json(path,plan)
                return n
            with patch.object(cloud,'readiness',return_value=available), \
                    patch.object(hardware,'collect'),patch.object(hardware,'submit',side_effect=submit) as paid, \
                    patch.object(cloud.time,'sleep'):
                cloud.execute(args,store,MagicMock(),config)
                paid.assert_not_called()
                args.mode='pilot'
                cloud.execute(args,store,MagicMock(),config)
                self.assertEqual(len(accepted),6)
                cloud.execute(args,store,MagicMock(),config)
                self.assertEqual(len(accepted),6)
                args.mode='run'
                cloud.execute(args,store,MagicMock(),config)
                self.assertEqual(len(accepted),80)
                self.assertEqual(read_json(folder/'campaign.json')['windows']['w1']['status'],'complete')
                completed=read_json(folder/'campaign.json')['windows']['w1']['completed_utc']
                args.mode='collect'
                cloud.execute(args,store,MagicMock(),config)
                self.assertEqual(len(accepted),80)
                record=read_json(folder/'campaign.json')['windows']['w1']
                self.assertEqual(record['status'],'complete')
                self.assertEqual(record['completed_utc'],completed)


if __name__ == '__main__':
    unittest.main()
