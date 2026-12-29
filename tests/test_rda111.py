import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app.config import Config
from app.llm.ollama_client import OllamaClient
from tools.copy_ollama_local import copy_models

class RDA111Tests(unittest.TestCase):
    def test_port_override_stays_loopback_and_owner_is_checked_on_that_port(self):
        from dataclasses import replace
        with patch.dict(os.environ,{'RDA_OLLAMA_PORT':'11435'}):
            client=OllamaClient(replace(Config(),mode='private'))
            self.assertEqual(client.BASE,'http://127.0.0.1:11435')
            with patch('app.desktop.ollama_owner.verify_owner',side_effect=ValueError('ollama_wrong_windows_account')) as owner,patch.object(client.opener,'open') as network:
                with self.assertRaises(ValueError):client.api('/api/tags')
                owner.assert_called_once_with(11435);network.assert_not_called()

    def test_copy_only_referenced_blobs_idempotent_and_corruption_rejected(self):
        with tempfile.TemporaryDirectory(prefix='rda_model_fixture_') as temp:
            source=Path(temp)/'source';target=Path(temp)/'target';(source/'blobs').mkdir(parents=True)
            def ref(content):
                digest=hashlib.sha256(content).hexdigest();(source/'blobs'/('sha256-'+digest)).write_bytes(content)
                return {'digest':'sha256:'+digest,'size':len(content),'mediaType':'synthetic'}
            config=ref(b'{"fictional":true}');layer=ref(b'fictional weights only')
            (source/'blobs/unreferenced').write_bytes(b'do not copy')
            manifest=source/'manifests/registry.ollama.ai/library/qwen3/8b';manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({'config':config,'layers':[layer]}))
            first=copy_models(source,target);self.assertEqual(first['blobs'],2)
            self.assertFalse((target/'blobs/unreferenced').exists())
            self.assertEqual(copy_models(source,target),first)
            name=layer['digest'].replace(':','-');(source/'blobs'/name).write_bytes(b'x'*layer['size']);(target/'blobs'/name).unlink()
            with self.assertRaisesRegex(ValueError,'model_blob_hash_mismatch'):copy_models(source,target)
