"""One S3 SDK implementation for AWS and explicitly approved compatible endpoints."""

from __future__ import annotations

import builtins
import hashlib
import io
import ipaddress
import json
import os
import socket
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..core.config import Settings
from ..models import StorageRepository

MAGIC = b"BCENC1\x00"
CHUNK = 1024 * 1024


def endpoint_url(url: str | None, allowed: str) -> str | None:
    if not url:
        return None
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("S3 endpoint must be an HTTPS origin without credentials or paths")
    host = parsed.hostname.lower()
    permitted = {h.strip().lower() for h in allowed.split(",") if h.strip()}
    if host not in permitted:
        raise ValueError("S3 endpoint hostname is not in S3_ALLOWED_ENDPOINTS")
    # Refuse DNS answers for internal or metadata addresses unless the operator
    # explicitly allowed this exact endpoint hostname. Enforce egress at the host
    # firewall too: DNS resolution and connection are not atomic in botocore.
    try:
        addresses = {ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)}
    except socket.gaierror as e:
        raise ValueError("S3 endpoint hostname cannot be resolved") from e
    if not addresses:
        raise ValueError("S3 endpoint hostname has no addresses")
    # Private endpoints require a separate, explicit opt-in. The public allowlist
    # does not by itself grant access to metadata or internal addresses.
    if any(not addr.is_global for addr in addresses) and f"private:{host}" not in permitted:
        raise ValueError("private S3 endpoints require private:hostname in S3_ALLOWED_ENDPOINTS")
    return url.rstrip("/")


def object_root(repo: StorageRepository, installation_id: str, snapshot_id: str) -> str:
    for part in (installation_id, snapshot_id):
        if not part or any(c not in "0123456789abcdef-" for c in part.lower()):
            raise ValueError("invalid installation or snapshot id")
    prefix = repo.prefix.strip("/")
    if any(part in ("", ".", "..") for part in prefix.split("/")) or not all(c.isascii() and (c.isalnum() or c in "-_/.") for c in prefix):
        raise ValueError("invalid object prefix")
    return f"{prefix}/repository-v1/installations/{installation_id}/backups/{snapshot_id}"


def _status(error: Exception) -> str:
    if isinstance(error, ClientError):
        code = str(error.response.get("Error", {}).get("Code", ""))
        if code in ("AccessDenied", "Unauthorized", "403"):
            return "permission_denied"
        if code in ("NotImplemented", "NotSupported", "501"):
            return "unsupported"
        if code in ("NoSuchConfiguration", "NoSuchBucket", "NoSuchLifecycleConfiguration", "ObjectLockConfigurationNotFoundError", "404"):
            return "requires_configuration"
    return "unknown"


class EncryptReader(io.RawIOBase):
    """Authenticated streaming encryption. The final 16 bytes are the GCM tag."""

    def __init__(self, chunks: Iterator[bytes], key: bytes, aad: str, cancel: Callable[[], bool] = lambda: False, max_bps: int = 0):
        if len(key) != 32:
            raise ValueError("offsite key must be 32 bytes")
        nonce = os.urandom(12)
        self.encoder = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
        self.encoder.authenticate_additional_data(aad.encode())
        self.chunks = iter(chunks)
        self.pending = MAGIC + nonce
        self.finished = False
        self.plain_hash = hashlib.sha256()
        self.cipher_hash = hashlib.sha256()
        self.plain_size = self.cipher_size = 0
        self.cancel = cancel
        self.max_bps = max_bps
        self.started = time.monotonic()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        if size == 0:
            return b""
        if size < 0:
            size = CHUNK
        while len(self.pending) < size and not self.finished:
            if self.cancel():
                raise InterruptedError("replication cancelled")
            try:
                part = next(self.chunks)
                self.plain_hash.update(part)
                self.plain_size += len(part)
                self.pending += self.encoder.update(part)
            except StopIteration:
                self.pending += self.encoder.finalize() + self.encoder.tag
                self.finished = True
        out, self.pending = self.pending[:size], self.pending[size:]
        self.cipher_hash.update(out)
        self.cipher_size += len(out)
        if self.max_bps and out:
            while (delay := self.cipher_size / self.max_bps - (time.monotonic() - self.started)) > 0:
                if self.cancel():
                    raise InterruptedError("replication cancelled")
                time.sleep(min(delay, 0.2))
        return out


def decrypt_stream(body, key: bytes, aad: str, sink: Callable[[bytes], object] | None = None,
                   cancel: Callable[[], bool] = lambda: False) -> tuple[str, str, int]:  # noqa: ANN001
    head = body.read(len(MAGIC) + 12)
    if len(head) != len(MAGIC) + 12 or not head.startswith(MAGIC):
        raise ValueError("unknown encrypted artifact format")
    cipher_hash = hashlib.sha256(head)
    plain_hash = hashlib.sha256()
    decoder = Cipher(algorithms.AES(key), modes.GCM(head[len(MAGIC):])).decryptor()
    decoder.authenticate_additional_data(aad.encode())
    held = b""
    size = 0
    while part := body.read(CHUNK):
        if cancel():
            raise InterruptedError("remote transfer interrupted")
        cipher_hash.update(part)
        held += part
        if len(held) <= 16:
            continue
        cipher, held = held[:-16], held[-16:]
        plaintext = decoder.update(cipher)
        plain_hash.update(plaintext)
        size += len(plaintext)
        if sink:
            sink(plaintext)
    if len(held) != 16:
        raise ValueError("truncated encrypted artifact")
    decoder.finalize_with_tag(held)
    return plain_hash.hexdigest(), cipher_hash.hexdigest(), size


class S3StorageProvider:
    def __init__(self, repo: StorageRepository, settings: Settings):
        self.repo = repo
        self.settings = settings
        url = endpoint_url(repo.endpoint, settings.s3_allowed_endpoints) if repo.provider != "aws" else None
        if repo.provider == "aws" and repo.endpoint:
            raise ValueError("AWS profile cannot override the endpoint")
        credentials = json.loads(Path(repo.credentials_path).read_text()) if repo.credentials_path else {}
        session = boto3.Session(
            aws_access_key_id=credentials.get("access_key_id"), aws_secret_access_key=credentials.get("secret_access_key"),
            aws_session_token=credentials.get("session_token"), region_name=repo.region,
        )
        self.client = session.client("s3", endpoint_url=url, config=Config(signature_version="s3v4", s3={"addressing_style": repo.addressing_style},
            connect_timeout=10, read_timeout=60, retries={"mode": "standard", "max_attempts": 4}))
        if url:
            self.client.meta.events.register("before-send.s3", self._guard_request)

    def _guard_request(self, request, **_kwargs) -> None:  # noqa: ANN001
        """Reject redirects and host changes, and recheck DNS on each SDK request."""
        expected = urlsplit(self.repo.endpoint or "")
        actual = urlsplit(request.url)
        host = (actual.hostname or "").lower()
        allowed = {expected.hostname, f"{self.repo.bucket}.{expected.hostname}"}
        if actual.scheme != "https" or host not in allowed or actual.port != expected.port:
            raise ValueError("S3 request escaped configured endpoint")
        # Virtual-host addressing uses bucket.endpoint; it must meet the same
        # private-address policy as the configured origin.
        permitted = {h.strip().lower() for h in self.settings.s3_allowed_endpoints.split(",") if h.strip()}
        try:
            addresses = {ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(host, actual.port or 443, type=socket.SOCK_STREAM)}
        except socket.gaierror as e:
            raise ValueError("S3 request hostname cannot be resolved") from e
        if not addresses or (any(not address.is_global for address in addresses) and f"private:{expected.hostname}" not in permitted):
            raise ValueError("S3 request resolved to an unauthorized private address")

    def capabilities(self) -> dict:
        self.client.head_bucket(Bucket=self.repo.bucket)
        caps: dict[str, str] = {"upload_download": "unknown", "multipart": "unknown", "checksum": "unknown", "versioning": "unknown",
                                "object_lock": "unknown", "governance": "unknown", "compliance": "unknown", "lifecycle": "unknown", "encryption": "unknown",
                                "storage_classes": "unknown", "version_specific_retrieval": "unknown"}
        for name, method in (("versioning", "get_bucket_versioning"), ("object_lock", "get_object_lock_configuration"),
                             ("lifecycle", "get_bucket_lifecycle_configuration"), ("encryption", "get_bucket_encryption")):
            try:
                config = getattr(self.client, method)(Bucket=self.repo.bucket)
                if name == "versioning":
                    caps[name] = "supported" if config.get("Status") == "Enabled" else "requires_configuration"
                elif name == "object_lock":
                    locked = config.get("ObjectLockConfiguration", {})
                    default = locked.get("Rule", {}).get("DefaultRetention", {})
                    caps[name] = "supported" if locked.get("ObjectLockEnabled") == "Enabled" and default.get("Mode") and (default.get("Days") or default.get("Years")) else "requires_configuration"
                    if caps[name] == "supported":
                        caps[default["Mode"].lower()] = "supported"
                else:
                    caps[name] = "supported"
            except (ClientError, BotoCoreError) as e:
                caps[name] = _status(e)
        return caps

    def upload(self, key: str, reader: EncryptReader) -> dict:
        from boto3.s3.transfer import TransferConfig

        self.client.upload_fileobj(reader, self.repo.bucket, key, ExtraArgs=self._upload_options(), Config=TransferConfig(
            multipart_threshold=8 * 1024 * 1024, multipart_chunksize=8 * 1024 * 1024, use_threads=False))
        return self.head(key)

    def _upload_options(self) -> dict:
        options = {}
        if self.repo.storage_class:
            options["StorageClass"] = self.repo.storage_class
        if self.repo.server_side_encryption:
            options["ServerSideEncryption"] = self.repo.server_side_encryption
        if self.repo.kms_key_id:
            options["SSEKMSKeyId"] = self.repo.kms_key_id
        return options

    def put(self, key: str, payload: bytes) -> dict:
        self.client.put_object(Bucket=self.repo.bucket, Key=key, Body=payload, ContentType="application/json", **self._upload_options())
        return self.head(key)

    def head(self, key: str, version: str | None = None) -> dict:
        args = {"Bucket": self.repo.bucket, "Key": key}
        if version:
            args["VersionId"] = version
        r = self.client.head_object(**args)
        return {"bytes": r["ContentLength"], "version_id": r.get("VersionId"), "lock_mode": r.get("ObjectLockMode"),
                "retain_until": r.get("ObjectLockRetainUntilDate")}

    def get(self, key: str, version: str | None = None):  # noqa: ANN201
        args = {"Bucket": self.repo.bucket, "Key": key}
        if version:
            args["VersionId"] = version
        return self.client.get_object(**args)["Body"]

    def list(self, prefix: str) -> Iterator[dict]:
        pages = self.client.get_paginator("list_objects_v2").paginate(Bucket=self.repo.bucket, Prefix=prefix)
        for page in pages:
            yield from page.get("Contents", [])

    def stale_multipart(self, prefix: str, older_than) -> builtins.list[dict]:  # noqa: ANN001
        uploads: builtins.list[dict] = []
        paginator = self.client.get_paginator("list_multipart_uploads")
        for page in paginator.paginate(Bucket=self.repo.bucket, Prefix=prefix):
            uploads.extend({"key": item["Key"], "upload_id": item["UploadId"], "initiated": item["Initiated"]}
                           for item in page.get("Uploads", []) if item["Key"].startswith(prefix) and item["Initiated"] < older_than)
        return uploads

    def abort_multipart(self, key: str, upload_id: str) -> None:
        self.client.abort_multipart_upload(Bucket=self.repo.bucket, Key=key, UploadId=upload_id)
