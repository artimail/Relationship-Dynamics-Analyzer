import json
import os
import subprocess

def windows_sid():
    if os.name != 'nt':
        raise ValueError('private_windows_isolation_required')
    text = subprocess.check_output(['whoami', '/user', '/fo', 'csv', '/nh'], text=True, creationflags=0x08000000)
    import csv
    return next(csv.reader([text.strip()]))[1]

def authorize_runtime(config):
    if config.mode != 'private':
        return
    # This is a guardrail, not a substitute for Windows ACLs or ending the agent session.
    private_root = config.data_dir.resolve().parent
    if not config.reports_dir.resolve().is_relative_to(private_root):
        raise ValueError('private_reports_must_stay_inside_isolated_root')
    marker = private_root / '.rda-isolation.json'
    try:
        policy = json.loads(marker.read_text(encoding='utf-8-sig'))
        current = windows_sid()
    except (OSError, ValueError, KeyError):
        raise ValueError('private_isolation_not_prepared') from None
    if current != policy.get('processor_sid') or current == policy.get('agent_sid'):
        raise ValueError('private_requires_separate_processor_account')

