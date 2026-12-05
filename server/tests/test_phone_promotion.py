"""Release invariants for the isolated production calling stack."""

import hashlib
import json
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "phone_artifacts", ROOT / "scripts/phone-artifacts.py"
)
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)


def test_verify_exact_cloud_artifact_rejects_changed_bytes():
    data = b"verified on dev"
    digest = hashlib.sha256(data).hexdigest()
    assert artifacts.verified(data, digest) == data
    with pytest.raises(ValueError):
        artifacts.verified(b"different", digest)


def test_prod_uses_its_own_state_calls_and_existing_shared_number():
    config = (ROOT / "infra/phone-alerts-prod/main.tf").read_text()
    assert "shared-phone-alerts/prod.tfstate" in config
    assert 'environment = "prod"' in " ".join(config.split())
    assert 'resource "aws_connect_phone_number"' not in config
    assert 'resource "aws_connect_instance"' not in config
    common = (ROOT / "infra/phone-alerts-prod/runtime.tf").read_bytes()
    assert common == (ROOT / "infra/phone-alerts/runtime.tf").read_bytes()


def test_provider_reordering_does_not_change_flow_but_a_changed_branch_does():
    sample = {
        "Version": "1",
        "StartAction": "a",
        "Actions": [{"Identifier": "a", "target": "b"}, {"Identifier": "b"}],
    }
    copy = json.loads(json.dumps(sample))
    copy["Actions"].reverse()
    assert artifacts.flow_actions(copy) == artifacts.flow_actions(sample)
    copy["Actions"][1]["target"] = "a"
    assert artifacts.flow_actions(copy) != artifacts.flow_actions(sample)
