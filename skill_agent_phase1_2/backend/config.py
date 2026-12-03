"""Trusted launcher configuration, never populated by HTTP request fields."""
from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlparse, parse_qsl
import re
from ..runtime_windows import instance_data_root

BASE = Path(__file__).resolve().parents[1]
PROJECT = BASE.parent
PLATFORM_ROOT = instance_data_root(PROJECT)


def rdkit_command(module, *arguments):
    """Resolve an operator-configured CPU environment. Arguments are never shell code."""
    configured=os.environ.get('ASSIGN_RDKIT_PYTHON')
    if configured:
        exe=Path(configured)
        if not exe.is_absolute() or not exe.is_file():
            raise ValueError('LOCAL_RDKIT_ENVIRONMENT_REQUIRED')
        return [str(exe),'-B','-m',module,*arguments]
    raise ValueError('LOCAL_RDKIT_ENVIRONMENT_REQUIRED')


@dataclass(frozen=True)
class Settings:
    dsn: str = 'postgresql://localhost:25432/assign_preview'
    origin: str = 'http://127.0.0.1:19770'
    api_host: str = '127.0.0.1:19771'
    lease_seconds: int = 90
    heartbeat_seconds: int = 15
    instance_mode: str = 'research'

    def __post_init__(self):
        parsed = urlparse(self.dsn)
        # libpq URI query options can override the apparent host (hostaddr,
        # service, etc.). Deployment supports only the explicit local URI.
        options = parse_qsl(parsed.query, keep_blank_values=True)
        safe_options = not options or (len(options) == 1 and options[0][0] == 'options' and re.fullmatch(r'-c search_path=test_platform_[a-f0-9]+', options[0][1]))
        if parsed.scheme not in {'postgresql', 'postgres'} or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'} or not safe_options or parsed.fragment:
            raise ValueError('LOCAL_POSTGRESQL_REQUIRED')
        if os.environ.get('PGSERVICE') or os.environ.get('PGHOSTADDR', '') not in {'', '127.0.0.1', '::1'}:
            raise ValueError('LOCAL_POSTGRESQL_ENVIRONMENT_REQUIRED')
        origin = urlparse(self.origin)
        if origin.scheme != 'http' or origin.hostname not in {'127.0.0.1', 'localhost', '::1'} or origin.path:
            raise ValueError('LOOPBACK_ORIGIN_REQUIRED')
        match=re.fullmatch(r'127\.0\.0\.1:([1-9][0-9]{0,4})',self.api_host)
        if not match or int(match[1])>65535:
            raise ValueError('FIXED_LOOPBACK_API_HOST_REQUIRED')
        if self.instance_mode not in {'research','local-review'}:
            raise ValueError('UNKNOWN_INSTANCE_MODE')
        if (parsed.port, parsed.path) == (15432, '/assign'):
            raise ValueError('ORIGINAL_PRODUCTION_DATABASE_FORBIDDEN_IN_RELEASE')
        if self.instance_mode=='local-review':
            if (not os.environ.get('ASSIGN_INSTANCE_DATA_ROOT') or parsed.port == 15432
                    or parsed.path.strip('/') in {'', 'assign', 'postgres', 'template0', 'template1'}
                    or PLATFORM_ROOT == PROJECT/'assign_runs'/'platform'):
                raise ValueError('ISOLATED_REVIEW_DATABASE_AND_ARTIFACT_ROOT_REQUIRED')

    @classmethod
    def environment(cls):
        return cls(dsn=os.environ.get('ASSIGN_DATABASE_URL', cls.dsn),
                   origin=os.environ.get('ASSIGN_PLATFORM_ORIGIN', cls.origin),
                   api_host='127.0.0.1:'+os.environ.get('ASSIGN_LOOPBACK_API_PORT','19771'),
                   instance_mode=os.environ.get('ASSIGN_INSTANCE_MODE','local-review'))
