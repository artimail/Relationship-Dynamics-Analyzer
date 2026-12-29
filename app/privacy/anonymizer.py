"""Shareable exports are constructed from an allowlist; no model prose is copied."""
import re

def redact_text(text, known_names=()):
    # An aid for private manual review ONLY. Not used as an anonymity guarantee.
    for name in sorted(known_names, key=len, reverse=True):
        if name:
            text = re.sub(re.escape(name), '[PERSON]', text, flags=re.IGNORECASE)
    patterns = [r'https?://\S+', r'\b[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}\b',
                r'(?<!\w)@[\w]+', r'(?<!\w)\+?\d[\d\s().-]{7,}\d',
                r'\b\d{4}-\d{2}-\d{2}\b', r'\b\d{2}\.\d{2}\.\d{4}\b']
    for pattern in patterns:
        text = re.sub(pattern, '[REDACTED]', text)
    return text

def bucket(n):
    if n == 0:
        return 'none'
    if n <= 5:
        return '1-5'
    if n <= 20:
        return '6-20'
    if n <= 100:
        return '21-100'
    return 'over-100'

def shareable(repo, stats):
    import json
    dimensions = {k: 0 for k in ('closeness', 'attachment', 'support', 'initiative', 'conflict', 'boundaries', 'patterns', 'distance', 'change', 'ending')}
    confidence = {k: 0 for k in ('insufficient', 'low', 'moderate', 'high')}
    for row in repo.db.execute('SELECT result FROM episode_results'):
        result = json.loads(row[0])
        for item in result['observations']:
            dimensions[item['dimension']] += 1
        for item in result['hypotheses']:
            confidence[item['confidence']] += 1
    total = stats['coverage']['total_messages']
    complete = stats['coverage']['fully_analyzed_messages']
    ratio = complete / total if total else 0
    return {'format': 'rda-shareable-v1', 'release': 'DRAFT_MANUAL_REVIEW_REQUIRED',
            'participants': ['P1', 'P2'],
            'coverage': 'complete' if total and ratio == 1 else ('partial' if ratio else 'none'),
            'dimension_observation_counts': {k: bucket(v) for k, v in dimensions.items()},
            'hypothesis_confidence_counts': {k: bucket(v) for k, v in confidence.items()},
            'limitations': ['no_verbatim_text', 'no_exact_dates_or_identifiers', 'unique_circumstances_omitted',
                            'counts_are_banded', 'model_inferences_not_clinical_facts', 'manual_review_required',
                            'anonymity_not_guaranteed', 'dimension_counts_not_behavior_frequency']}
