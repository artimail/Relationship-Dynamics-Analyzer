import json
import unittest
from unittest.mock import patch
from tools.final_update_acceptance import verify


class FinalAcceptanceTests(unittest.TestCase):
    def test_protected_port_and_absent_external_models_do_not_affect_synthetic_tests(self):
        events=[]
        with patch.dict('os.environ',{'RDA_OLLAMA_PORT':'11435',
                         'RDA_OLLAMA_EXE':'synthetic-do-not-open.exe',
                         'RDA_OLLAMA_MODELS':'synthetic-do-not-open-models'}):
            result=verify(on_progress=events.append)
        self.assertTrue(result['passed'])
        self.assertEqual(result['tests'],22)
        self.assertEqual(result['network_policy'],'forbidden')
        self.assertTrue(any(e['current_test'] and 'selective_CLI' in e['current_test'] for e in events))
        self.assertFalse(result['failures'])

    def test_failure_diagnostics_never_include_exception_messages_or_file_arguments(self):
        class Injected(unittest.TestCase):
            def runTest(self):raise FileNotFoundError(2,'synthetic_sensitive_message','synthetic_secret_file.key')
        events=[]
        with self.assertRaisesRegex(ValueError,'final_synthetic_regressions_failed'):
            verify(events.append,suite=unittest.TestSuite([Injected()]))
        value=events[-1]
        text=json.dumps(value)
        self.assertFalse(value['passed'])
        self.assertNotIn('synthetic_sensitive_message',text)
        self.assertNotIn('synthetic_secret_file',text)
        self.assertEqual(value['failures'][0]['exception_type'],'builtins.FileNotFoundError')
        self.assertEqual(value['failures'][0]['errno'],2)
        self.assertTrue(value['failures'][0]['frames'][-1]['line']>0)

    def test_assertion_and_skipped_or_empty_suite_cannot_pass(self):
        class Failing(unittest.TestCase):
            def runTest(self):self.assertEqual(2,0,'synthetic_sensitive_assertion')
        class Skipped(unittest.TestCase):
            def runTest(self):self.skipTest('synthetic_sensitive_skip')
        for cases in ([Failing()],[Skipped()],[]):
            events=[]
            with self.assertRaisesRegex(ValueError,'final_synthetic_regressions_failed'):
                verify(events.append,suite=unittest.TestSuite(cases))
            self.assertFalse(events[-1]['passed'])
            self.assertNotIn('synthetic_sensitive',json.dumps(events[-1]))

    def test_unmocked_http_fails_closed(self):
        import urllib.request
        class Network(unittest.TestCase):
            def runTest(self):urllib.request.urlopen('http://127.0.0.1:11435/api/tags')
        events=[]
        with self.assertRaisesRegex(ValueError,'final_synthetic_regressions_failed'):
            verify(events.append,suite=unittest.TestSuite([Network()]))
        self.assertEqual(events[-1]['failures'][0]['exception_type'],'builtins.ValueError')
