import json
from typing import Literal, Annotated
from pydantic import BaseModel, ConfigDict, Field, ValidationError

Dimension = Literal['closeness', 'attachment', 'support', 'initiative', 'conflict', 'boundaries', 'patterns', 'distance', 'change', 'ending']
Confidence = Literal['insufficient', 'low', 'moderate', 'high']
Text = Annotated[str, Field(min_length=1, max_length=300)]

class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

class Observation(StrictModel):
    dimension: Dimension
    statement: str = Field(min_length=1, max_length=300)
    message_ids: list[int] = Field(min_length=1, max_length=12)

class Hypothesis(StrictModel):
    statement: str = Field(min_length=1, max_length=300)
    supporting_ids: list[int] = Field(min_length=1, max_length=12)
    contradicting_ids: list[int] = Field(max_length=12)
    alternatives: list[Text] = Field(min_length=1, max_length=3)
    confidence: Confidence
    rationale: str = Field(min_length=1, max_length=300)

class AnalysisResult(StrictModel):
    observations: list[Observation] = Field(max_length=4)
    hypotheses: list[Hypothesis] = Field(max_length=2)
    unknowns: list[Text] = Field(min_length=1, max_length=5)
    limitations: list[Text] = Field(max_length=5)

class Dynamic(StrictModel):
    statement: Text
    earlier_ids: list[int] = Field(max_length=4)
    current_ids: list[int] = Field(min_length=1, max_length=4)

class ContextFact(StrictModel):
    kind: Literal['participant', 'event', 'organization', 'situation']
    label: str = Field(min_length=1, max_length=80)
    statement: Text
    message_ids: list[int] = Field(min_length=1, max_length=4)

class AnalysisResult11(AnalysisResult):
    observations: list[Observation] = Field(max_length=2)
    hypotheses: list[Hypothesis] = Field(max_length=1)
    unknowns: list[Text] = Field(min_length=1, max_length=2)
    limitations: list[Text] = Field(max_length=2)
    narrative: str = Field(min_length=1, max_length=900)
    dynamics: list[Dynamic] = Field(max_length=1)
    context_facts: list[ContextFact] = Field(max_length=1)

class Assessment(StrictModel):
    hypothesis_index: int = Field(ge=0)
    verdict: Literal['supported_with_limits', 'weakened', 'unsupported']
    supporting_ids: list[int] = Field(max_length=12)
    contradicting_ids: list[int] = Field(max_length=12)
    alternatives: list[Text] = Field(min_length=1, max_length=3)
    confidence: Confidence
    rationale: str = Field(min_length=1, max_length=300)

class ValidationResult(StrictModel):
    assessments: list[Assessment] = Field(max_length=2)
    unknowns: list[Text] = Field(min_length=1, max_length=5)

class ValidationResult11(ValidationResult):
    unknowns: list[Text] = Field(min_length=1, max_length=2)
    narrative: str = Field(min_length=1, max_length=900)
    fact_issues: list[Observation] = Field(max_length=1)

def model_schema(model):
    # Pydantic titles add no validation and consume precious prompt tokens/bytes.
    def strip(value):
        if isinstance(value, dict):
            return {k: strip(v) for k, v in value.items() if k != 'title'}
        if isinstance(value, list):
            return [strip(v) for v in value]
        return value
    return strip(model.model_json_schema())

def references(result):
    refs = set()
    for entry in result.get('observations', []):
        refs.update(entry['message_ids'])
    for entry in result.get('hypotheses', []) + result.get('assessments', []):
        refs.update(entry['supporting_ids'])
        refs.update(entry['contradicting_ids'])
    for entry in result.get('context_facts', []) + result.get('fact_issues', []):
        refs.update(entry['message_ids'])
    for entry in result.get('dynamics', []):
        refs.update(entry['earlier_ids'])
        refs.update(entry['current_ids'])
    return refs

def validate_response(content, allowed_ids, validation=False, hypothesis_count=0, core_ids=None, version11=False):
    try:
        schema = (ValidationResult11 if validation else AnalysisResult11) if version11 else (ValidationResult if validation else AnalysisResult)
        result = schema.model_validate_json(content).model_dump()
    except (ValidationError, ValueError, TypeError):
        # Never propagate Pydantic's errors: they may contain the private input.
        raise ValueError('invalid_model_json') from None
    if not references(result).issubset(set(allowed_ids)):
        raise ValueError('unavailable_evidence_reference')
    if validation:
        indices = [a['hypothesis_index'] for a in result['assessments']]
        if sorted(indices) != list(range(hypothesis_count)):
            raise ValueError('incomplete_hypothesis_review')
        for item in result['assessments']:
            if item['verdict'] == 'supported_with_limits' and not item['supporting_ids']:
                raise ValueError('review_without_support')
    elif core_ids is not None:
        core_ids = set(core_ids)
        for item in result['observations']:
            if not core_ids.intersection(item['message_ids']):
                raise ValueError('context_only_observation')
        for item in result['hypotheses']:
            if not core_ids.intersection(item['supporting_ids']):
                raise ValueError('context_only_hypothesis')
        for item in result.get('context_facts', []):
            if not set(item['message_ids']).issubset(core_ids):
                raise ValueError('context_fact_without_current_evidence')
        for item in result.get('dynamics', []):
            if not core_ids.intersection(item['current_ids']):
                raise ValueError('context_only_observation')
    if len(json.dumps(result).encode()) > 20000:
        raise ValueError('model_result_too_large')
    return result
