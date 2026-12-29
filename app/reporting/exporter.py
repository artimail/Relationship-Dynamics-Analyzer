import json
import os
from pathlib import Path
from app.privacy.export_validator import validate_export, digest_file

def atomic_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + '.tmp')
    with temp.open('w', encoding='utf-8') as out:
        json.dump(obj, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)

def write_draft(directory, obj):
    obj = validate_export(obj)
    path = directory / 'DRAFT.shareable.json'
    atomic_json(path, obj)
    return {'draft': str(path), 'sha256': digest_file(path), 'external_transfer': 'manual_review_required_no_transmission_performed'}

def release(directory, expected_sha256, confirmed):
    if not confirmed:
        raise ValueError('manual_review_confirmation_required')
    source = directory / 'DRAFT.shareable.json'
    if digest_file(source) != expected_sha256:
        raise ValueError('draft_changed_review_again')
    data = validate_export(json.loads(source.read_text(encoding='utf-8')))
    data['release'] = 'MANUALLY_REVIEWED_LOCAL_COPY'
    path = directory / 'REVIEWED.shareable.json'
    atomic_json(path, validate_export(data))
    return {'reviewed_copy': str(path), 'sha256': digest_file(path), 'transmitted': False}
