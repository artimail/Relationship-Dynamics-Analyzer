import os
import unittest
from .common import Fixture
from app.llm.ollama_client import OllamaClient
from app.analysis.episode_analyzer import analyze
from app.segmentation.episode_builder import build_episodes

@unittest.skipUnless(os.environ.get('RDA_LIVE_TEST') == '1', 'opt-in synthetic local Ollama integration')
class OllamaIntegrationTests(Fixture):
    def test_real_qwen_schema_and_context(self):
        self.config.model = os.environ.get('RDA_LIVE_MODEL', self.config.model)
        self.do_import()
        build_episodes(self.repo, self.config)
        client = OllamaClient(self.config)
        details = client.ensure_local_model()
        self.assertTrue(details['digest'])
        result = analyze(self.repo, 1, self.config, client)
        self.assertIn('observations', result['result'])
        self.assertGreater(result['metrics']['eval_count'], 0)
        print('SYNTHETIC_LIVE_METRICS', result['metrics'], 'seconds', round(result['seconds'], 3))
