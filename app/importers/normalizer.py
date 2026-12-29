import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

def normalize_text(value):
    return unicodedata.normalize('NFC', value.replace('\r\n', '\n').replace('\r', '\n')).strip()

def parse_timestamp(value, zone):
    if not value:
        return None, None, ['missing_timestamp']
    match = re.fullmatch(r'(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2})(?: UTC([+-])(\d{2}):(\d{2}))?', value.strip())
    if not match:
        return None, None, ['invalid_timestamp']
    try:
        naive = datetime.strptime(match[1], '%d.%m.%Y %H:%M:%S')
        warnings = []
        if match[2]:
            delta = timedelta(hours=int(match[3]), minutes=int(match[4]))
            tz = timezone(delta if match[2] == '+' else -delta)
        else:
            tz = ZoneInfo(zone)
            warnings.append('timezone_assumed_from_config')
            if naive.replace(tzinfo=tz, fold=0).utcoffset() != naive.replace(tzinfo=tz, fold=1).utcoffset():
                # Preserve uncertainty instead of assigning one of two possible instants.
                return None, naive.date().isoformat(), warnings + ['ambiguous_or_nonexistent_local_time']
        aware = naive.replace(tzinfo=tz)
        return aware.astimezone(timezone.utc).isoformat(), naive.date().isoformat(), warnings
    except (ValueError, OverflowError):
        return None, None, ['invalid_timestamp']
