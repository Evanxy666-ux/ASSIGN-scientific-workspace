"""Resolve the operator's local SSH settings for a registered compute instance."""
import hashlib
import os
from pathlib import Path
import re


def ssh_client_args():
    argv = ["ssh.exe" if os.name == "nt" else "ssh"]
    setting = os.environ.get("ASSIGN_SSH_CONFIG")
    expected = os.environ.get("ASSIGN_SSH_CONFIG_SHA256")
    if not setting and not expected:
        return argv
    path = Path(setting or "")
    if (not path.is_absolute() or path.resolve() != path or not path.is_file()
            or path.stat().st_size > 65536 or not re.fullmatch("[a-f0-9]{64}",expected or "")):
        raise ValueError("OPERATOR_SSH_CONFIG_AND_DIGEST_REQUIRED")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("OPERATOR_SSH_CONFIG_DIGEST_MISMATCH")
    return [*argv,"-F",str(path)]
