"""Audit the built-in synthetic demo ONLY; never enumerates raw/."""
import json
import sys
from collections import defaultdict
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Config
from app.database.repository import Repository
from app.privacy.export_validator import validate_export

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.anchors = set()
    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if 'id' in attrs:
            self.anchors.add(attrs['id'])
        if tag == 'a':
            self.links.append(attrs.get('href', ''))

def main():
    config = Config()
    if not (config.data_dir / 'synthetic/export/.synthetic-export').is_file():
        raise ValueError('synthetic_fixture_required')
    repo = Repository(config.db)
    try:
        if repo.get_checkpoint('dataset_mode') != 'synthetic':
            raise ValueError('synthetic_database_required')
        counts = repo.counts()
        assert counts['messages'] == 15 and counts['participants'] == 2
        assert counts['episode_results'] == counts['episodes']
        assert set(counts['jobs']) == {'completed'}
        assert repo.get_checkpoint('global_root')
        assert counts['integrity'] == 'ok'
        results = defaultdict(lambda: {'runs': 0, 'seconds': 0, 'output_tokens': 0, 'generation_seconds': 0})
        for row in repo.db.execute("SELECT j.kind,r.seconds,r.metrics FROM model_runs r JOIN analysis_jobs j ON j.id=r.job_id WHERE r.status='completed'"):
            metrics = json.loads(row['metrics'])
            group = results[row['kind']]
            group['runs'] += 1
            group['seconds'] += row['seconds']
            group['output_tokens'] += metrics.get('eval_count', 0)
            group['generation_seconds'] += metrics.get('eval_duration', 0) / 1e9
        for group in results.values():
            group['mean_wall_seconds'] = round(group['seconds'] / group['runs'], 3)
            group['generation_tokens_per_second'] = round(group['output_tokens'] / group['generation_seconds'], 3) if group['generation_seconds'] else None
            group['seconds'] = round(group['seconds'], 3)
            group['generation_seconds'] = round(group['generation_seconds'], 3)
        directory = config.reports_dir / 'private'
        pages = {}
        for path in directory.glob('*.html'):
            parser = Links()
            parser.feed(path.read_text(encoding='utf-8'))
            pages[path.name] = parser
        checked = 0
        source_prefix = (config.data_dir / 'synthetic/export').resolve().as_uri() + '/'
        for page in pages.values():
            for link in page.links:
                if link.startswith('file:'):
                    assert link.startswith(source_prefix), 'unexpected_source_location'
                    continue  # Do not open exported HTML during report-link verification.
                parsed = urlsplit(link)
                assert not parsed.scheme and not parsed.netloc, 'remote_report_link'
                target = pages[unquote(parsed.path)]
                if parsed.fragment:
                    assert parsed.fragment in target.anchors, 'missing_evidence_anchor'
                checked += 1
        validate_export(json.loads((config.reports_dir / 'shareable/DRAFT.shareable.json').read_text(encoding='utf-8')))
        report = {'synthetic_only': True, 'counts': counts, 'global_complete': True,
                  'successful_model_runs': dict(results), 'checked_local_links': checked,
                  'html_pages': len(pages), 'shareable_schema_valid': True,
                  'historical_failed_attempts_retained': repo.db.execute("SELECT count(*) FROM model_runs WHERE status='failed'").fetchone()[0]}
        path = Path(__file__).resolve().parents[1] / 'verification.synthetic.json'
        path.write_text(json.dumps(report, indent=2), encoding='utf-8')
        print(json.dumps(report, indent=2))
    finally:
        repo.close()

if __name__ == '__main__':
    main()
