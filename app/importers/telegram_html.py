"""Streaming HTML importer: memory is bounded by a single message, not the archive."""
import hashlib
import json
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from .normalizer import normalize_text, parse_timestamp
from app.database.repository import dump
from .sender_mapping import normalize_mapping, signature
from .attribution import extract as extract_attribution, store as store_attribution

VOID = {'br', 'img', 'hr', 'input', 'meta', 'link', 'wbr', 'source', 'area', 'embed'}

@dataclass
class Node:
    tag: str
    attrs: dict
    children: list = field(default_factory=list)

    def has(self, cls):
        return cls in self.attrs.get('class', '').split()

    def find(self, cls, skip_forwarded=False):
        if skip_forwarded and self.has('forwarded'):
            return None
        if self.has(cls):
            return self
        for c in self.children:
            if isinstance(c, Node):
                result = c.find(cls, skip_forwarded)
                if result is not None:
                    return result
        return None

    def text(self):
        if self.tag == 'br':
            return '\n'
        return ''.join(c if isinstance(c, str) else c.text() for c in self.children)

    def links(self):
        if self.tag == 'a':
            yield self.attrs.get('href', '')
        for c in self.children:
            if isinstance(c, Node):
                yield from c.links()

class MessageParser(HTMLParser):
    def __init__(self, callback):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.callback = callback

    def handle_starttag(self, tag, attrs):
        node = Node(tag, dict(attrs))
        if self.stack and tag == 'div' and node.has('message'):
            raise ValueError('nested_or_truncated_html_message')
        if not self.stack:
            if tag == 'div' and node.has('message'):
                self.stack.append(node)
            return
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in VOID or not self.stack:
            return
        indices = [i for i, n in enumerate(self.stack) if n.tag == tag]
        if not indices:
            return
        i = indices[-1]
        root = self.stack[0]
        del self.stack[i:]
        if not self.stack:
            self.callback(root)

    def handle_data(self, data):
        if self.stack:
            self.stack[-1].children.append(data)

def sha_file(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()

def export_files(directory, config):
    directory = Path(directory).resolve()
    if config.mode == 'synthetic':
        base = (config.data_dir / 'synthetic').resolve()
        if not directory.is_relative_to(base) or not (directory / '.synthetic-export').is_file():
            raise ValueError('synthetic_mode_requires_marked_synthetic_directory')
    files = sorted((p for p in directory.glob('messages*.html') if re.fullmatch(r'messages(?:[2-9]|[1-9]\d+)?\.html', p.name)),
                   key=lambda p: int(re.search(r'\d+', p.stem)[0]) if re.search(r'\d+', p.stem) else 1)
    if not files:
        raise ValueError('no_export_html_files')
    return files


def import_export(repo, directory, config):
    mapping = normalize_mapping(config.sender_aliases)
    mapping_signature = signature(mapping)
    previous_mapping = repo.get_checkpoint('sender_mapping_signature')
    if previous_mapping is not None and previous_mapping != mapping_signature:
        raise ValueError('sender_mapping_changed_use_new_database')
    if previous_mapping is None and mapping and repo.db.execute('SELECT 1 FROM messages LIMIT 1').fetchone():
        raise ValueError('legacy_sender_mapping_unverified_use_new_database')
    files = export_files(directory, config)
    numbers = [int(re.search(r'\d+', p.stem)[0]) if re.search(r'\d+', p.stem) else 1 for p in files]
    warnings = {'source_completeness_not_verifiable', 'media_contents_not_analyzed', 'deleted_and_unexported_messages_unknown'}
    if numbers != list(range(1, max(numbers) + 1)):
        warnings.add('missing_export_file_sequence')
    existing_files = {r[0] for r in repo.db.execute('SELECT source_file FROM imports')}
    if existing_files - {p.name for p in files}:
        warnings.add('previously_imported_file_absent_from_current_input_database_retains_it')
    previous_sender = None
    previous_time = None
    inserted = duplicates = total = missing_ids = 0
    participant_cache = {r['name']: r['id'] for r in repo.db.execute('SELECT * FROM participants')}
    locked = repo.db.execute('SELECT count(*) FROM episodes').fetchone()[0] > 0
    with repo.db:
        for path in files:
            digest = sha_file(path)
            old_file = repo.db.execute('SELECT sha256 FROM imports WHERE source_file=?', (path.name,)).fetchone()
            if old_file and old_file[0] != digest:
                raise ValueError('export_file_changed_use_new_database')
            file_count = 0

            def consume(node):
                nonlocal previous_sender, previous_time, inserted, duplicates, total, missing_ids, file_count
                total += 1
                file_count += 1
                anchor = node.attrs.get('id', '')
                match = re.fullmatch(r'message(-?\d+)', anchor)
                if not match:
                    missing_ids += 1
                    warnings.add('message_without_id_skipped')
                    return
                mid = int(match[1])
                kind = 'service' if node.has('service') else 'message'
                sender = node.find('from_name', skip_forwarded=True)
                name = normalize_text(sender.text()) if sender is not None else None
                if kind != 'message':
                    name = None  # A service/forwarded label is not a conversation participant.
                if name and mapping:
                    if name not in mapping:
                        raise ValueError('unknown_sender_name_explicit_mapping_required')
                    name = mapping[name]
                flags = []
                if kind == 'message':
                    if name:
                        previous_sender = name
                    elif node.has('joined') and previous_sender:
                        name = previous_sender
                        flags.append('sender_inherited_from_visual_group')
                    else:
                        flags.append('missing_sender')
                        previous_sender = None
                pid = None
                if name:
                    if name not in participant_cache:
                        if len(participant_cache) >= 2:
                            raise ValueError('more_than_two_sender_names_explicit_mapping_required')
                        alias = name if mapping else 'P' + str(len(participant_cache) + 1)
                        pid = repo.db.execute('INSERT INTO participants(name,alias) VALUES (?,?)', (name, alias)).lastrowid
                        participant_cache[name] = pid
                    pid = participant_cache[name]
                date = node.find('date', skip_forwarded=True)
                stamp, local_date, time_warnings = parse_timestamp(date.attrs.get('title') if date else None, config.timezone)
                flags += time_warnings
                if stamp:
                    if previous_time and stamp < previous_time:
                        warnings.add('source_not_chronological_sorted_in_database')
                    previous_time = stamp
                text_node = node.find('text')
                text = normalize_text(text_node.text()) if text_node else ''
                if not text:
                    flags.append('no_text_or_media_only')
                reply = node.find('reply_to')
                reply_id = None
                if reply:
                    for link in reply.links():
                        m = re.search(r'(?:#|go_to_)message(-?\d+)', link)
                        if m:
                            reply_id = int(m[1])
                            break
                    if reply_id is None:
                        flags.append('unresolved_reply_reference')
                attribution = extract_attribution(node)
                if attribution['is_forwarded']:
                    flags.append('forwarded_content_not_authored_by_sender')
                record = [mid, pid, stamp, local_date, text, kind, reply_id]
                fingerprint = hashlib.sha256(dump(record).encode()).hexdigest()
                existing = repo.db.execute('SELECT fingerprint FROM messages WHERE id=?', (mid,)).fetchone()
                if existing:
                    if existing[0] != fingerprint:
                        raise ValueError('conflicting_message_id_use_new_database')
                    duplicates += 1
                else:
                    if locked:
                        raise ValueError('new_messages_after_segmentation_use_new_database')
                    repo.db.execute('INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?)', (*record, path.name, anchor, dump(flags), fingerprint))
                    inserted += 1
                store_attribution(repo, mid, attribution)

            parser = MessageParser(consume)
            with path.open('r', encoding='utf-8-sig', errors='strict') as stream:
                for chunk in iter(lambda: stream.read(65536), ''):
                    parser.feed(chunk)
            parser.close()
            if parser.stack:
                raise ValueError('truncated_html_message')
            repo.db.execute('INSERT INTO imports VALUES (?,?,?) ON CONFLICT(source_file) DO NOTHING', (path.name, digest, file_count))
        unresolved = repo.db.execute('SELECT count(*) FROM messages m LEFT JOIN messages r ON m.reply_to=r.id WHERE m.reply_to IS NOT NULL AND r.id IS NULL').fetchone()[0]
        result = {'files': len(files), 'seen': total, 'inserted': inserted, 'duplicates': duplicates,
                  'skipped_missing_ids': missing_ids, 'unresolved_replies': unresolved, 'warnings': sorted(warnings)}
        repo.checkpoint('import', result)
        repo.checkpoint('sender_mapping_signature', mapping_signature)
    return result


def inspect_sender_names(directory, config):
    """Explicit user-run private inventory. Never writes message text or names to stdout."""
    mapping = normalize_mapping(config.sender_aliases)
    names = {}
    missing = joined = 0
    def consume(node):
        nonlocal missing, joined
        if node.has('service'):
            return
        sender = node.find('from_name', skip_forwarded=True)
        name = normalize_text(sender.text()) if sender else ''
        if name:
            names[name] = names.get(name, 0) + 1
        elif node.has('joined'):
            joined += 1
        else:
            missing += 1
    files = export_files(directory, config)
    for path in files:
        parser = MessageParser(consume)
        with path.open('r', encoding='utf-8-sig', errors='strict') as stream:
            for chunk in iter(lambda: stream.read(65536), ''):
                parser.feed(chunk)
        parser.close()
        if parser.stack:
            raise ValueError('truncated_html_message')
    unknown = sum(name not in mapping for name in names) if mapping else len(names)
    ready = unknown == 0 if mapping else len(names) <= 2
    summary = {'files': len(files), 'distinct_sender_names': len(names), 'explicit_mapping': bool(mapping),
               'unmapped_names': unknown, 'missing_sender_records': missing, 'joined_without_name': joined,
               'ready_for_import': ready, 'private_name_report': 'sender_names.private.json'}
    report = {**summary, 'privacy': 'PRIVATE_NAMES_ONLY_DO_NOT_SHARE',
              'names': [{'name': name, 'header_occurrences': count, 'participant': mapping.get(name),
                         'status': 'mapped' if name in mapping else 'unmapped'} for name, count in sorted(names.items())],
              'unused_mapping_entries': sum(name not in names for name in mapping)}
    folder = config.data_dir / 'processed'
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / 'sender_names.private.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(target)
    return summary
