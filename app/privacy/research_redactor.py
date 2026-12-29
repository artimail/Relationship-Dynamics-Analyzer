"""Conservative local screening, not an anonymity guarantee or a semantic NER model."""
import re
from app.privacy.anonymizer import redact_text

DIRECT = re.compile(
    r'https?://\S+|(?:t\.me|telegram\.me)/\S+|www\.\S+|'
    r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|(?<!\w)@[\w]+|'
    r'(?<!\w)\+?\d[\d\s().-]{7,}\d|'
    r'\b\d{4}-\d{2}-\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b|'
    r'\b(?:telegram[ _-]?id|user[ _-]?id|passport|паспорт|ИНН|ЄДРПОУ)\s*[:#=]?\s*\w+|'
    r'\b(?:ул\.|улица|проспект|переулок|вулиця|вул\.|street|avenue)\s+\S+', re.I)
# Quotes with possible proper names/places/organizations are withheld, even at the
# cost of false positives. Lower-case names and unique stories still need a human.
PROPER = re.compile(r'\b[A-ZА-ЯЁІЇЄҐ][a-zа-яёіїєґ]{2,}\b|\b[A-ZА-ЯЁІЇЄҐ]{3,}\b')


class ResearchRedactor:
    def __init__(self, names=(), sensitive_terms=(), level='strict'):
        self.names = [(n, a) for n, a in names if n]
        self.terms = [s.strip() for s in sensitive_terms if s.strip()]
        self.level = level

    def quote(self, text):
        """Never rewrite a quotation. Reject the whole evidence window on risk."""
        if not text or len(text) > 6000:
            return 'empty_or_oversized_message'
        if DIRECT.search(text) or any(n.casefold() in text.casefold() for n, _ in self.names):
            return 'direct_identifier'
        if any(t.casefold() in text.casefold() for t in self.terms):
            return 'reviewer_sensitive_term'
        if self.level == 'strict' and PROPER.search(text):
            return 'possible_name_place_or_organization'
        return None

    def prose(self, text):
        text = str(text)
        for name, alias in sorted(self.names, key=lambda x: len(x[0]), reverse=True):
            text = re.sub(re.escape(name), alias, text, flags=re.I)
        for term in sorted(self.terms, key=len, reverse=True):
            text = re.sub(re.escape(term), '[СВЕДЕНИЯ ИСКЛЮЧЕНЫ]', text, flags=re.I)
        text = DIRECT.sub('[ИДЕНТИФИКАТОР ИСКЛЮЧЁН]', redact_text(text))
        if self.level == 'strict':
            text = PROPER.sub('[ВОЗМОЖНОЕ ИМЯ ИСКЛЮЧЕНО]', text)
        return text
