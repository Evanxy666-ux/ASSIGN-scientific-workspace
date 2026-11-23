"""Offline checks for an operator-owned deployment profile and SSH client."""
import hashlib
import json
import os
from pathlib import Path

import pytest
from skill_agent_phase1_2.scientific.cloud_deployment import MANIFEST_PATH, load_deployment
from skill_agent_phase1_2.scientific.operator_ssh import ssh_client_args


def test_custom_host_is_bound_to_operator_manifest(tmp_path,monkeypatch):
    path=tmp_path/"deployment.json"
    obj=json.loads(MANIFEST_PATH.read_bytes())
    obj["host_alias"]="lab-gpu-2"
    path.write_text(json.dumps(obj),encoding="utf8")
    monkeypatch.setenv("ASSIGN_CLOUD_DEPLOYMENT_FILE",str(path))
    monkeypatch.setenv("ASSIGN_CLOUD_DEPLOYMENT_SHA256",hashlib.sha256(path.read_bytes()).hexdigest())
    assert load_deployment().host_alias=="lab-gpu-2"
    obj["host_alias"]="-oProxyCommand"
    path.write_text(json.dumps(obj),encoding="utf8")
    with pytest.raises(ValueError, match="DIGEST"):
        load_deployment()
    monkeypatch.setenv("ASSIGN_CLOUD_DEPLOYMENT_SHA256",hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="HOST"):
        load_deployment()


def test_ssh_config_pin_fails_closed(tmp_path,monkeypatch):
    path=tmp_path/"lab-ssh.conf"
    path.write_text("Host lab-gpu-2\n    HostName example.invalid\n",encoding="ascii")
    monkeypatch.delenv("ASSIGN_SSH_CONFIG",raising=False)
    monkeypatch.delenv("ASSIGN_SSH_CONFIG_SHA256",raising=False)
    expected="ssh.exe" if os.name=="nt" else "ssh"
    assert ssh_client_args()==[expected]
    monkeypatch.setenv("ASSIGN_SSH_CONFIG",str(path))
    with pytest.raises(ValueError,match="DIGEST_REQUIRED"):
        ssh_client_args()
    monkeypatch.setenv("ASSIGN_SSH_CONFIG_SHA256",hashlib.sha256(path.read_bytes()).hexdigest())
    assert ssh_client_args()==[expected,"-F",str(path)]
    path.write_text("Host changed\n",encoding="ascii")
    with pytest.raises(ValueError,match="DIGEST_MISMATCH"):
        ssh_client_args()
