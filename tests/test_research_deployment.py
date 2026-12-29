import json
from pathlib import Path
from unittest.mock import patch
from .common import Fixture
from . import test_web as web_tests
from app.web.server import create_app
from app.web.service import ResearchService
from app.segmentation.episode_builder import build_episodes
from tools.research_export_acceptance import prepare, verify_api, synthetic_signature, compatibility


class ResearchDeploymentTests(Fixture):
    def test_mixed_saved_versions_real_API_and_unchanged_synthetic_database(self):
        self.do_import()
        build_episodes(self.repo, self.config)
        prepare(self.config)
        before = synthetic_signature(self.config)
        harness = web_tests.WebTests('runTest')
        harness.cookie = harness.csrf = ''
        harness.app = create_app(self.config, port=18765, boot_key='synthetic-launch-key',
                                 service=ResearchService(self.config), initialize=False)
        self.assertEqual(harness.request('/api/research/forbidden/source/Q'+'0'*16)[0], 403)
        harness.unlock()
        def request(path, data=None):
            status, _, raw = harness.request(path, 'GET' if data is None else 'POST', data)
            self.assertEqual(status, 200)
            return json.loads(raw)
        def fetch(path):
            status, _, raw = harness.request(path)
            self.assertEqual(status, 200)
            return raw
        with patch('app.llm.ollama_client.OllamaClient.api',side_effect=AssertionError('no_model_requests')):
            proof = verify_api(request, fetch)
        self.assertTrue(proof['passed'])
        self.assertEqual(before, synthetic_signature(self.config))

    def test_installed_host_research_branch_never_loads_private_config_or_model(self):
        from tools import installed_host
        from app.config import load as real_load
        state = Path(self.tmp.name) / 'processor-state'
        state.mkdir()
        policy = {'state_dir':str(state),'private_config':'FORBIDDEN_REAL_CONFIG',
                  'processor_sid':'S-1-5-21-101','viewer_sid':'S-1-5-21-102','task':'synthetic-task',
                  'port':8766,'verification_port':18766,'deployment_id':'synthetic','verify_model':True}
        file = Path(self.tmp.name) / 'deployment.json'
        file.write_text(json.dumps(policy),encoding='utf-8')
        (state / 'verify.request.json').write_text(json.dumps({'attempt':'b'*32,'kind':'research_export'}),encoding='utf-8')
        def load(path):
            self.assertNotEqual(str(path),policy['private_config'])
            return real_load(path)
        def web(args,installed_desktop):
            self.assertTrue(installed_desktop['verification'])
            installed_desktop['on_ready']()
            ready=json.loads((state / 'status.json').read_text())
            self.assertTrue(ready['research_export']['prepared'])
            return 0
        with patch.object(installed_host,'load',side_effect=load),patch.object(installed_host,'windows_sid',return_value=policy['processor_sid']),patch.object(installed_host,'authorize_runtime') as guard,patch('web_launcher.main',side_effect=web),patch('tools.verify_local_model.verify',side_effect=AssertionError('no_LLM')):
            self.assertEqual(installed_host.run(file),0)
            guard.assert_not_called()
        finished=json.loads((state / 'status.json').read_text())
        self.assertTrue(finished['research_export']['source_database_unchanged'])

    def test_existing_runtime_compatibility(self):
        self.assertTrue(compatibility(Path(__file__).resolve().parents[1])['compatible'])
