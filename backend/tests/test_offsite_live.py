"""Opt-in, write-based provider compatibility tests. Require dedicated test bucket/prefix."""

import hashlib
import json
import os
import uuid

import pytest

from backup_center.models import StorageRepository
from backup_center.storage.s3 import EncryptReader, S3StorageProvider, decrypt_stream


@pytest.mark.parametrize("profile", ["AWS", "PARSPACK"])
def test_real_provider(env, tmp_path, profile):
    label = f"BC_{profile}_TEST"
    if os.getenv("BC_OFFSITE_TEST_ALLOW_WRITE") != "yes":
        pytest.skip("explicit test-write authorization required")
    required = ("BUCKET", "REGION", "PREFIX") if profile == "AWS" else ("BUCKET", "REGION", "PREFIX", "ENDPOINT", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
    missing = [field for field in required if not os.getenv(f"{label}_{field}")]
    if missing:
        pytest.skip(f"dedicated {profile} test configuration missing: {', '.join(missing)}")
    prefix = os.environ[f"{label}_PREFIX"].strip("/")
    if not prefix.startswith("backup-center-test/"):
        pytest.fail("test prefix must begin with backup-center-test/ to isolate writes")
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"access_key_id": os.getenv(f"{label}_ACCESS_KEY_ID"),
                                       "secret_access_key": os.getenv(f"{label}_SECRET_ACCESS_KEY")}, sort_keys=True))
    credentials.chmod(0o600)
    repo = StorageRepository(provider="aws" if profile == "AWS" else "parspack", bucket=os.environ[f"{label}_BUCKET"],
                             region=os.environ[f"{label}_REGION"], endpoint=os.getenv(f"{label}_ENDPOINT"),
                             prefix=prefix, credentials_path=str(credentials) if profile == "PARSPACK" or os.getenv(f"{label}_ACCESS_KEY_ID") else None)
    provider = S3StorageProvider(repo, env)
    capabilities = provider.capabilities()
    data = b"opt-in test" * 1024
    key = f"{prefix}/{uuid.uuid4()}/artifact.bcenc"
    reader = EncryptReader(iter((data,)), b"s" * 32, key)
    info = provider.upload(key, reader)
    with provider.get(key, info["version_id"]) as body:
        plain, _, size = decrypt_stream(body, b"s" * 32, key)
    assert size == len(data) and plain == hashlib.sha256(data).hexdigest()
    print(f"{profile} capabilities: {capabilities}; verified isolated object: {key}")
