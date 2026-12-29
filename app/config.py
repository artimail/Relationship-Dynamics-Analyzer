from dataclasses import dataclass, field
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]

@dataclass
class Config:
    data_dir: Path = ROOT / 'data'
    reports_dir: Path = ROOT / 'reports'
    model: str = 'qwen2.5-coder:7b'
    analysis_language: str = 'ru'
    num_ctx: int = 8192
    num_predict: int = 1200
    temperature: float = 0.1
    seed: int = 42
    request_timeout: float = 300
    session_minutes: float = 15
    gap_hours: float = 6
    overlap_messages: int = 2
    max_episode_bytes: int = 1800
    period: str = 'month'
    timezone: str = 'Europe/Kyiv'
    mode: str = 'synthetic'
    sender_aliases: dict[str, str] = field(default_factory=dict)

    @property
    def db(self):
        return self.data_dir / 'database' / 'rda.sqlite3'

    def validate(self):
        if self.analysis_language not in ('ru', 'uk', 'en'):
            raise ValueError('invalid_analysis_language')
        from .importers.sender_mapping import normalize_mapping
        self.sender_aliases = normalize_mapping(self.sender_aliases)
        if self.mode not in ('synthetic', 'private') or self.period not in ('week', 'month'):
            raise ValueError('invalid_configuration')
        if not 4096 <= self.num_ctx <= 32768 or not 256 <= self.num_predict < self.num_ctx // 2:
            raise ValueError('invalid_context_configuration')
        if not 128 <= self.max_episode_bytes <= self.num_ctx // 2:
            raise ValueError('invalid_episode_size')
        if not 0 <= self.overlap_messages <= 10 or not 0 < self.gap_hours <= 168:
            raise ValueError('invalid_segmentation_configuration')
        if not 0 < self.request_timeout <= 3600 or not 0 < self.session_minutes <= 1440:
            raise ValueError('invalid_time_configuration')
        # Never allow remotely routed/cloud model names, nor URLs.
        if any(x in self.model.lower() for x in ('cloud', '://', '@')):
            raise ValueError('local_models_only')
        return self

    def setup(self):
        for folder in ('raw/Chat Export', 'database', 'processed', 'synthetic'):
            (self.data_dir / folder).mkdir(parents=True, exist_ok=True)
        for folder in ('private', 'shareable'):
            (self.reports_dir / folder).mkdir(parents=True, exist_ok=True)

class UniqueKeyLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                if key in result:
                    raise ValueError('duplicate_yaml_key')
                result[key] = self.construct_object(value_node, deep=deep)
            except TypeError:
                raise ValueError('invalid_yaml_configuration') from None
        return result


def load(path=None):
    file = Path(path).resolve() if path else ROOT / 'config.yaml'
    if not file.exists():
        return Config().validate()
    try:
        values = yaml.load(file.read_text(encoding='utf-8-sig'), Loader=UniqueKeyLoader)
    except yaml.YAMLError:
        raise ValueError('invalid_yaml_configuration') from None
    if values is None:
        values = {}
    if not isinstance(values, dict):
        raise ValueError('invalid_yaml_configuration')
    for key in ('data_dir', 'reports_dir'):
        if key in values:
            values[key] = (file.parent / values[key]).resolve()
    return Config(**values).validate()
