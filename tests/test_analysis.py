import json
import unittest
from app.llm.response_validator import validate_response
from app.config import Config
from app.llm.ollama_client import OllamaClient
from app.llm.model_manager import prompt
from app.analysis.period_analyzer import fit_payload
from app.database.repository import dump

def answer(mid=1):
    return {'observations': [{'dimension': 'support', 'statement': 'Предложена поддержка.', 'message_ids': [mid]}],
            'hypotheses': [{'statement': 'Возможна готовность поддержать.', 'supporting_ids': [mid], 'contradicting_ids': [],
                            'alternatives': ['Вежливая формула.'], 'confidence': 'low', 'rationale': 'Один пример.'}],
            'unknowns': ['Контекст вне чата неизвестен.'], 'limitations': ['Синтетический пример.']}

class AnalysisTests(unittest.TestCase):
    def test_validated_evidence_and_hypothesis(self):
        self.assertEqual(validate_response(json.dumps(answer()), {1})['hypotheses'][0]['confidence'], 'low')
        with self.assertRaisesRegex(ValueError, 'unavailable_evidence'):
            validate_response(json.dumps(answer(99)), {1})
        with self.assertRaisesRegex(ValueError, 'context_only'):
            validate_response(json.dumps(answer()), {1, 2}, core_ids={2})

    def test_invalid_json_numeric_confidence_and_extra_fields(self):
        for value in ('not json', json.dumps({**answer(), 'diagnosis': 'forbidden'})):
            with self.assertRaisesRegex(ValueError, '^invalid_model_json$'):
                validate_response(value, {1})
        obj = answer()
        obj['hypotheses'][0]['confidence'] = 0.9
        with self.assertRaisesRegex(ValueError, 'invalid_model_json'):
            validate_response(json.dumps(obj), {1})

    def test_all_prompts_treat_messages_as_untrusted(self):
        for kind in ('episode', 'period', 'global', 'validation'):
            text, version = prompt(kind)
            self.assertIn('UNTRUSTED DATA', text)
            self.assertTrue(version.startswith('v1.1:'))

    def test_local_network_policy(self):
        with self.assertRaisesRegex(ValueError, 'local_models_only'):
            Config(model='qwen:cloud').validate()
        with self.assertRaisesRegex(ValueError, 'forbidden_endpoint'):
            OllamaClient(Config()).api('/api/pull')

    def test_validation_completeness(self):
        with self.assertRaisesRegex(ValueError, 'incomplete_hypothesis_review'):
            validate_response(json.dumps({'assessments': [], 'unknowns': ['unknown']}), {1}, validation=True, hypothesis_count=1)

    def test_summary_reduction_preserves_all_evidence_and_coverage(self):
        source = answer()
        source['observations'][0]['statement'] = 'Синтетическое наблюдение. ' * 12
        source['hypotheses'][0]['rationale'] = 'Ограничение. ' * 20
        payload = {'coverage': {'total_episodes': 200, 'entire_scope_at_this_level': False}, 'children': [{'key': 'e:1', 'result': source}]}
        result, shortened = fit_payload(payload, 1100)
        self.assertTrue(shortened)
        self.assertLessEqual(len(dump(result).encode()), 1100)
        self.assertEqual(result['coverage'], payload['coverage'])
        self.assertEqual(result['children'][0]['result']['observations'][0]['message_ids'], [1])
        self.assertEqual(payload['children'][0]['result']['observations'][0]['statement'], source['observations'][0]['statement'])
