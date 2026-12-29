import hashlib
import json
from typing import Literal
from pydantic import Field, ValidationError, model_validator
from app.llm.response_validator import StrictModel, Dimension, Confidence

Band = Literal['none', '1-5', '6-20', '21-100', 'over-100']
LIMITATIONS = ['no_verbatim_text', 'no_exact_dates_or_identifiers', 'unique_circumstances_omitted',
              'counts_are_banded', 'model_inferences_not_clinical_facts', 'manual_review_required',
              'anonymity_not_guaranteed', 'dimension_counts_not_behavior_frequency']

class Shareable(StrictModel):
    format: Literal['rda-shareable-v1']
    release: Literal['DRAFT_MANUAL_REVIEW_REQUIRED', 'MANUALLY_REVIEWED_LOCAL_COPY']
    participants: list[Literal['P1', 'P2']]
    coverage: Literal['none', 'partial', 'complete']
    dimension_observation_counts: dict[Dimension, Band]
    hypothesis_confidence_counts: dict[Confidence, Band]
    limitations: list[str]

    @model_validator(mode='after')
    def enforce_closed_content(self):
        if self.participants != ['P1', 'P2'] or self.limitations != LIMITATIONS:
            raise ValueError('closed_allowlist_required')
        return self

def validate_export(data):
    try:
        return Shareable.model_validate(data).model_dump()
    except (ValidationError, ValueError, TypeError):
        raise ValueError('shareable_export_rejected') from None

def digest_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
