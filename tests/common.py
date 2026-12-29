import tempfile
import unittest
from pathlib import Path
from app.config import Config
from app.database.repository import Repository
from app.synthetic import create_export
from app.importers.telegram_html import import_export

class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Config(data_dir=Path(self.tmp.name) / 'data', reports_dir=Path(self.tmp.name) / 'reports')
        self.config.setup()
        self.repo = Repository(self.config.db)
        self.addCleanup(self.repo.close)
        self.source = self.config.data_dir / 'synthetic' / 'export'
        create_export(self.source)

    def do_import(self):
        return import_export(self.repo, self.source, self.config)
