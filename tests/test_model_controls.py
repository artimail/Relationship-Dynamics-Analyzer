import json
import unittest
from unittest.mock import patch
from app.config import Config
from app.llm.ollama_client import OllamaClient

class ThinkingControlsTests(unittest.TestCase):
    def test_supported_thinking_is_disabled_and_recorded(self):
        client=OllamaClient(Config(model='qwen3:8b'))
        calls=[]
        def api(path,payload=None):
            calls.append((path,payload))
            if path=='/api/tags':
                return {'models':[{'name':'qwen3:8b','digest':'synthetic','size':5000000000}]}
            if path=='/api/show':
                return {'model_info':{'test':True},'capabilities':['thinking'],'thinking':{'values':[False,True]}}
            return {'done':True,'done_reason':'stop','message':{'content':'{}'},'prompt_eval_count':10,'eval_count':2}
        with patch.object(client,'api',side_effect=api):
            _,metrics,_=client.chat('synthetic',{}, {'type':'object'})
        self.assertIs(calls[-1][1]['think'],False)
        self.assertIs(metrics['thinking_requested'],False)
        self.assertNotIn('tools',calls[-1][1])

    def test_legacy_model_does_not_receive_thinking_override(self):
        client=OllamaClient(Config())
        client.digest='synthetic'
        with patch.object(client,'api',return_value={'done':True,'done_reason':'stop','message':{'content':'{}'}}) as api:
            client.chat('synthetic',{}, {'type':'object'})
        self.assertNotIn('think',api.call_args.args[1])
