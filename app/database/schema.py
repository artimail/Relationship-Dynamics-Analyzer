SCHEMA = '''
CREATE TABLE IF NOT EXISTS participants (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, alias TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS messages (
 id INTEGER PRIMARY KEY, participant_id INTEGER REFERENCES participants(id),
 timestamp TEXT, local_date TEXT, text TEXT NOT NULL, kind TEXT NOT NULL,
 reply_to INTEGER, source_file TEXT NOT NULL, source_anchor TEXT NOT NULL,
 warnings TEXT NOT NULL, fingerprint TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS messages_time ON messages(timestamp,id);
CREATE TABLE IF NOT EXISTS imports (
 source_file TEXT PRIMARY KEY, sha256 TEXT NOT NULL, message_count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS episodes (
 id INTEGER PRIMARY KEY, parent_key TEXT NOT NULL, part INTEGER NOT NULL,
 period_key TEXT NOT NULL, reason TEXT NOT NULL, byte_size INTEGER NOT NULL,
 UNIQUE(parent_key,part)
);
CREATE TABLE IF NOT EXISTS episode_messages (
 episode_id INTEGER REFERENCES episodes(id), message_id INTEGER REFERENCES messages(id),
 span_start INTEGER NOT NULL DEFAULT 0, span_end INTEGER NOT NULL,
 PRIMARY KEY(episode_id,message_id,span_start)
);
CREATE INDEX IF NOT EXISTS episodes_period ON episodes(period_key,id);
CREATE INDEX IF NOT EXISTS episode_messages_message ON episode_messages(message_id,episode_id);
CREATE TABLE IF NOT EXISTS analysis_jobs (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
 error_code TEXT, started_at TEXT, finished_at TEXT,
 UNIQUE(kind,target)
);
CREATE TABLE IF NOT EXISTS model_runs (
 id INTEGER PRIMARY KEY, job_id INTEGER REFERENCES analysis_jobs(id),
 model TEXT NOT NULL, digest TEXT NOT NULL, prompt_version TEXT NOT NULL,
 parameters TEXT NOT NULL, processed_at TEXT NOT NULL, status TEXT NOT NULL,
 seconds REAL NOT NULL, input_bytes INTEGER NOT NULL,
 metrics TEXT NOT NULL, error_code TEXT
);
CREATE INDEX IF NOT EXISTS jobs_ready ON analysis_jobs(kind,status,id);
CREATE INDEX IF NOT EXISTS jobs_status ON analysis_jobs(status);
CREATE INDEX IF NOT EXISTS runs_job ON model_runs(job_id);
CREATE TABLE IF NOT EXISTS episode_results (
 episode_id INTEGER PRIMARY KEY REFERENCES episodes(id), run_id INTEGER REFERENCES model_runs(id),
 result TEXT NOT NULL, message_ids TEXT NOT NULL, warnings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS period_results (
 result_key TEXT PRIMARY KEY, level INTEGER NOT NULL, period_key TEXT NOT NULL,
 run_id INTEGER REFERENCES model_runs(id), result TEXT NOT NULL,
 source_keys TEXT NOT NULL, coverage TEXT NOT NULL, warnings TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hypotheses (
 id INTEGER PRIMARY KEY, run_id INTEGER REFERENCES model_runs(id), statement TEXT NOT NULL,
 details TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evidence (
 hypothesis_id INTEGER REFERENCES hypotheses(id), message_id INTEGER REFERENCES messages(id),
 polarity TEXT NOT NULL, PRIMARY KEY(hypothesis_id,message_id,polarity)
);
CREATE TABLE IF NOT EXISTS checkpoints (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_sessions (
 id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
 status TEXT NOT NULL, model TEXT NOT NULL, minutes REAL NOT NULL,
 scope TEXT NOT NULL, parameters TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0,
 elapsed_seconds REAL NOT NULL DEFAULT 0, stop_reason TEXT, error_code TEXT
);
CREATE TABLE IF NOT EXISTS context_facts (
 id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL REFERENCES model_runs(id),
 episode_id INTEGER NOT NULL REFERENCES episodes(id), kind TEXT NOT NULL,
 label TEXT NOT NULL, statement TEXT NOT NULL, message_ids TEXT NOT NULL,
 last_timestamp TEXT NOT NULL, language TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS context_facts_time ON context_facts(last_timestamp,id);
CREATE TABLE IF NOT EXISTS message_attribution (
 message_id INTEGER PRIMARY KEY REFERENCES messages(id), is_forwarded INTEGER NOT NULL,
 original_author TEXT, attribution_status TEXT NOT NULL, metadata_source TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS attribution_reviews (
 kind TEXT NOT NULL,target TEXT NOT NULL,reason TEXT NOT NULL,status TEXT NOT NULL,
 PRIMARY KEY(kind,target)
);
CREATE TABLE IF NOT EXISTS result_revisions (
 id INTEGER PRIMARY KEY, episode_id INTEGER NOT NULL, run_id INTEGER,
 archived_at TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS result_revisions_episode ON result_revisions(episode_id,id);
PRAGMA user_version=4;
'''
