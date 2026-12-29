from .common import Fixture
from app.segmentation.episode_builder import build_episodes
from app.segmentation.context_manager import episode_payload

class SegmentationTests(Fixture):
    def test_unique_ownership_overlap_and_resume(self):
        self.do_import()
        count = build_episodes(self.repo, self.config)
        self.assertGreater(count, 3)
        self.assertEqual(build_episodes(self.repo, self.config), count)
        self.assertEqual(self.repo.db.execute('SELECT count(*) FROM episode_messages').fetchone()[0], 15)
        payload = episode_payload(self.repo, 2, self.config)
        own = {m['id'] for m in payload['messages']}
        self.assertTrue(payload['neighbor_context'])
        self.assertFalse(own.intersection(m['id'] for m in payload['neighbor_context']))

    def test_large_episode_linkage(self):
        self.do_import()
        self.config.max_episode_bytes = 150
        build_episodes(self.repo, self.config)
        parts = list(self.repo.db.execute('SELECT * FROM episodes WHERE parent_key="message-1" ORDER BY part'))
        self.assertGreaterEqual(len(parts), 3)
        self.assertEqual([r['part'] for r in parts], list(range(len(parts))))
        for mid in range(1, 16):
            original = self.repo.db.execute('SELECT text FROM messages WHERE id=?', (mid,)).fetchone()[0]
            spans = list(self.repo.db.execute('SELECT span_start,span_end FROM episode_messages WHERE message_id=? ORDER BY span_start', (mid,)))
            self.assertEqual(''.join(original[a:b] for a, b in spans), original)
