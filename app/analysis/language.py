"""Conservative offline prose-language checks; never translate evidence or old results."""
import re
import hashlib
from app.llm.response_validator import validate_response

MARKERS = {
    'ru': set('что это участник участница говорит сказал сказала однако поэтому возможно данных неизвестно отношений просьбу поддержку нет'.split()),
    'uk': set('що це учасник учасниця говорить сказав сказала однак тому можливо даних невідомо стосунків прохання підтримку немає'.split()),
    'en': set('the this that participant said says however therefore may evidence unknown relationship support not there is are was were with without cannot enough context data could be and limited'.split()),
}
MARKERS['en'].update('of to in for from it its they their he she as or if has have been can would should an these those does did because but only participants emotional communication behavior feelings contact'.split())
FIELDS = {'statement', 'rationale', 'alternatives', 'unknowns', 'limitations', 'narrative'}

def prose(value, field=None):
    if isinstance(value, dict):
        for k, v in value.items():
            if k == 'context_facts':
                continue  # Verbatim evidence remains in the original language.
            yield from prose(v, k)
    elif isinstance(value, list):
        for v in value:
            yield from prose(v, field)
    elif isinstance(value, str) and field in FIELDS:
        yield value

def check_language(result, language, source_quotes=()):
    uncertain = False
    for text in prose(result):
        for quote in source_quotes:
            if quote and len(quote)>5:text=text.replace(quote,'')
        # Quoted source material is not translated or assessed as model prose.
        text = re.sub(r'«[^»]*»|"[^"]*"', '', text)
        words = re.findall(r'[a-zа-яёіїєґ]+', text.lower())
        if not words:
            uncertain=True
            continue
        if sum(map(len, words)) < 15:
            uncertain = True
            continue
        latin = sum(len(w) for w in words if w.isascii())
        cyrillic = sum(len(w) for w in words if not w.isascii())
        if language == 'en' and cyrillic > max(12, latin * .35):
            raise ValueError('analysis_language_mismatch')
        if language != 'en' and len(words)>=5 and len(set(words)&MARKERS['en'])>=3 and latin > max(20,cyrillic):
            raise ValueError('analysis_language_mismatch')
        if language in ('ru', 'uk'):
            scores = {k: len(set(words) & v) for k, v in MARKERS.items()}
            ru_letters = bool(re.search('[ыэёъ]', text.lower()))
            uk_letters = bool(re.search('[іїєґ]', text.lower()))
            other = 'uk' if language == 'ru' else 'ru'
            if scores[other] >= 2 and scores[other] > scores[language] + 1:
                raise ValueError('analysis_language_mismatch')
            if (language == 'ru' and uk_letters or language == 'uk' and ru_letters) and scores[other] > scores[language]:
                raise ValueError('analysis_language_mismatch')
            if not scores[language] and not (ru_letters if language == 'ru' else uk_letters):
                uncertain = True
    return ['language_check_uncertain_short_or_shared_vocabulary'] if uncertain else []

def generate(client, system, payload, schema, config, allowed, **validation):
    seconds = 0
    totals = {}
    original_system=system
    def quotes(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in ('text','original_author','label','speaker','sender') and isinstance(item,str):yield item
                elif isinstance(item,(list,dict)):yield from quotes(item)
        elif isinstance(value,list):
            for item in value:yield from quotes(item)
    source_quotes=tuple(quotes(payload))
    for attempt in range(3):
        if attempt and hasattr(client,'retry_allowed') and not client.retry_allowed():
            raise ValueError('session_deadline_before_retry')
        text, metrics, elapsed = client.chat(system, payload, schema)
        seconds += elapsed
        for key, value in metrics.items():
            if type(value) in (int, float):
                totals[key] = totals.get(key, 0) + value
            else:
                totals[key] = value
        result = validate_response(text, allowed, version11=True, **validation)
        try:
            warnings = check_language(result, config.analysis_language,source_quotes)
            if not re.search(r'[.!?…][\"»\)\]]*$', result['narrative'].strip()):
                raise ValueError('analysis_narrative_incomplete')
            totals.update(language=config.analysis_language, language_attempts=attempt + 1, effective_prompt_sha256=hashlib.sha256(system.encode()).hexdigest())
            return result, totals, seconds, warnings
        except ValueError as error:
            if str(error)!='analysis_language_mismatch' or attempt==2:
                error.language_metrics={**totals,'language_attempts':attempt+1,'language':config.analysis_language,
                    'effective_prompt_sha256':hashlib.sha256(system.encode()).hexdigest()}
                error.language_seconds=seconds
                raise
            instruction={'ru':'Пиши все аналитические тексты только по-русски. Не переводи цитаты и JSON-ключи.',
                         'uk':'Пиши всі аналітичні тексти лише українською. Не перекладай цитати та JSON-ключі.',
                         'en':'Write all analytical prose in English. Preserve original quotes and JSON keys.'}[config.analysis_language]
            if attempt==1:instruction={'ru':'Строго по-русски. ','uk':'Лише українська. ','en':'English prose only. '}[config.analysis_language]+instruction
            system=instruction+'\n'+re.sub(r'\nOUTPUT LANGUAGE:[^\n]*','',original_system)
    raise ValueError('analysis_language_mismatch')
