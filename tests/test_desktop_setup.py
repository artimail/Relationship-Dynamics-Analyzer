import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app.config import Config
from tools import prepare_desktop


class DesktopSetupTests(unittest.TestCase):
    def test_public_batch_chooses_viewer_not_server(self):
        import subprocess,shutil
        with tempfile.TemporaryDirectory(prefix='rda_viewer_batch_synthetic_') as temp:
            root=Path(temp)
            shutil.copyfile(prepare_desktop.ROOT/'Start RDA.bat',root/'Start RDA.bat')
            (root/'desktop.public.json').write_text('{}')
            (root/'desktop_launcher.py').write_text("from pathlib import Path\nPath('viewer-called').write_text('ok')\n")
            result=subprocess.run(['cmd.exe','/d','/c','Start RDA.bat'],cwd=root,stdin=subprocess.DEVNULL,capture_output=True,timeout=30,creationflags=0x08000000)
            self.assertEqual(result.returncode,0)
            self.assertTrue((root/'viewer-called').is_file())
            self.assertFalse((root/'data').exists())

    def test_public_package_contains_pin_not_private_key_and_can_import(self):
        with tempfile.TemporaryDirectory(prefix='rda_setup_synthetic_') as temp:
            root=Path(temp);private=root/'synthetic-private';private.mkdir()
            cfg=Config(data_dir=private/'data',reports_dir=private/'reports',mode='private')
            output=root/'public'
            argv=['prepare_desktop','--config','unused-synthetic.yaml','--viewer-sid','S-1-5-21-101','--public-output',str(output)]
            with patch('sys.argv',argv),patch.object(prepare_desktop,'load',return_value=cfg),patch.object(prepare_desktop,'authorize_runtime'),patch.object(prepare_desktop,'windows_sid',return_value='S-1-5-21-102'):
                prepare_desktop.main()
            secret=json.loads((private/'desktop.broker.json').read_text())
            public=json.loads((output/'desktop.public.json').read_text())
            self.assertNotIn('private_key',public)
            self.assertTrue((output/'RDA_1_1_INSTALL.md').is_file())
            for path in output.rglob('*'):
                if path.is_file():self.assertNotIn(secret['private_key'].encode(),path.read_bytes())
            import subprocess,sys
            result=subprocess.run([sys.executable,'-c',"import sys;sys.path.insert(0,'.');import desktop_launcher;from app.desktop.broker import verify"],cwd=output,capture_output=True)
            self.assertEqual(result.returncode,0)

    def test_incomplete_package_fails_before_writing_private_key(self):
        with tempfile.TemporaryDirectory(prefix='rda_setup_synthetic_') as temp:
            root=Path(temp);cfg=Config(data_dir=root/'data',reports_dir=root/'reports',mode='private')
            argv=['prepare_desktop','--config','unused','--viewer-sid','S-1-5-21-101','--public-output',str(root/'public')]
            with patch('sys.argv',argv),patch.object(prepare_desktop,'load',return_value=cfg),patch.object(prepare_desktop,'authorize_runtime'),patch.object(prepare_desktop,'windows_sid',return_value='S-1-5-21-102'),patch.object(prepare_desktop,'ROOT',root):
                with self.assertRaisesRegex(ValueError,'incomplete_code_package'):prepare_desktop.main()
            self.assertFalse((root/'desktop.broker.json').exists())
            self.assertFalse((root/'public').exists())
