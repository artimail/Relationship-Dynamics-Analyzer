"""Explicit identities only. No fuzzy matching or inference from message text."""
import hashlib
from .normalizer import normalize_text
from app.database.repository import dump

HINTS = {
    'more_than_two_sender_names_explicit_mapping_required': 'Обнаружено больше двух имён. Выполните sender-names и самостоятельно задайте все варианты имён в sender_aliases как P1/P2. Импорт отменён.',
    'unknown_sender_name_explicit_mapping_required': 'В экспорте есть имя, отсутствующее в sender_aliases. Выполните sender-names, проверьте локальный список и дополните соответствия. Импорт отменён; имена и сообщения не выведены.',
    'sender_aliases_must_be_mapping': 'sender_aliases должен быть YAML-словарём: точное имя отправителя → P1 или P2.',
    'sender_aliases_invalid_name': 'Ключи sender_aliases должны быть непустыми строками.',
    'sender_aliases_invalid_target': 'Все значения sender_aliases должны быть ровно P1 или P2. Произвольные канонические имена больше не допускаются.',
    'sender_aliases_requires_both_participants': 'Явное соответствие должно содержать варианты имён обоих участников: P1 и P2.',
    'sender_aliases_normalized_name_collision': 'Два ключа sender_aliases совпадают после нормализации Unicode и крайних пробелов. Оставьте один однозначный ключ.',
    'duplicate_yaml_key': 'В YAML повторяется ключ. Удалите повтор; последнее значение не применяется молча.',
    'invalid_yaml_configuration': 'Не удалось прочитать YAML. Проверьте отступы и кавычки локально; значения конфигурации не выводятся.',
    'sender_mapping_changed_use_new_database': 'Соответствие имён отличается от успешно импортированной базы. Не меняйте личности задним числом; используйте новое защищённое хранилище, сохранив старую базу.',
    'legacy_sender_mapping_unverified_use_new_database': 'В непустой старой базе нет отпечатка соответствий. Безопасное применение нового соответствия невозможно; требуется новое защищённое хранилище.',
}


def normalize_mapping(value):
    if not isinstance(value, dict):
        raise ValueError('sender_aliases_must_be_mapping')
    result = {}
    for name, target in value.items():
        if not isinstance(name, str) or not normalize_text(name):
            raise ValueError('sender_aliases_invalid_name')
        if target not in ('P1', 'P2'):
            raise ValueError('sender_aliases_invalid_target')
        normalized = normalize_text(name)
        if normalized in result:
            raise ValueError('sender_aliases_normalized_name_collision')
        result[normalized] = target
    if result and set(result.values()) != {'P1', 'P2'}:
        raise ValueError('sender_aliases_requires_both_participants')
    return result


def signature(mapping):
    return hashlib.sha256(dump(sorted(mapping.items())).encode('utf-8')).hexdigest()
