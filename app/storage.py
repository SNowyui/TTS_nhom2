"""Private storage for batch input and generated audio."""
from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit


class StorageUnavailable(OSError):
    pass


class StorageBackend(Protocol):
    def put_file(self, key: str, path: Path, content_type: str) -> None: ...
    def download_file(self, key: str, path: Path) -> None: ...
    def presign_get(self, key: str, expires_seconds: int) -> str: ...
    def delete(self, key: str) -> None: ...


def local_result_url(job_id: str) -> str:
    return f"/api/batch/{job_id}/result"


class LocalStorage:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        path = (self.directory / key).resolve()
        if path == self.directory or not path.is_relative_to(self.directory):
            raise ValueError("invalid local storage key")
        return path

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as staging:
            temporary = Path(staging.name)
        try:
            shutil.copyfile(path, temporary)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def download_file(self, key: str, path: Path) -> None:
        shutil.copyfile(self.path(key), path)

    def presign_get(self, key: str, expires_seconds: int) -> str:
        folder, sep, name = key.partition("/")
        if not sep or not folder.startswith("job-") or not name.startswith("result.") or "/" in name:
            raise ValueError("only local batch results have a download URL")
        return local_result_url(folder[4:])

    def delete(self, key: str) -> None:
        self.path(key).unlink(missing_ok=True)


class S3Storage:
    def __init__(self, endpoint: str, bucket: str, *, public_endpoint: str | None = None):
        import boto3
        from boto3.exceptions import Boto3Error
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError

        for url in (endpoint, public_endpoint or endpoint):
            parts = urlsplit(url)
            if (parts.scheme not in ("http", "https") or not parts.hostname
                    or parts.username or parts.password or parts.query or parts.fragment
                    or parts.path not in ("", "/")):
                raise ValueError("S3 endpoints must be HTTP(S) origins")
        if not bucket:
            raise ValueError("VIENEU_S3_BUCKET must name a bucket")
        self.bucket = bucket
        self._errors = (Boto3Error, BotoCoreError, ClientError)
        config = Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=3,
            read_timeout=15,
            retries={"total_max_attempts": 3},
        )
        options = {"config": config, "region_name": os.getenv("AWS_DEFAULT_REGION") or "us-east-1"}
        self._client = boto3.client("s3", endpoint_url=endpoint, **options)
        self._signer = (
            self._client if not public_endpoint or public_endpoint == endpoint
            else boto3.client("s3", endpoint_url=public_endpoint, **options)
        )

    def put_file(self, key: str, path: Path, content_type: str) -> None:
        try:
            self._client.upload_file(str(path), self.bucket, key, ExtraArgs={"ContentType": content_type})
        except self._errors:
            raise StorageUnavailable("Could not upload batch object") from None
        except OSError:
            raise StorageUnavailable("Could not read batch upload") from None

    def download_file(self, key: str, path: Path) -> None:
        try:
            self._client.download_file(self.bucket, key, str(path))
        except self._errors as exc:
            self._raise_download_error(exc)

    def require_file(self, key: str) -> None:
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
        except self._errors as exc:
            self._raise_download_error(exc)

    @staticmethod
    def _raise_download_error(exc: Exception) -> None:
        response = getattr(exc, "response", {})
        if response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            raise FileNotFoundError("Batch object not found") from None
        raise StorageUnavailable("Could not read batch object") from None

    def presign_get(self, key: str, expires_seconds: int) -> str:
        try:
            return self._signer.generate_presigned_url(
                "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires_seconds,
            )
        except self._errors:
            raise StorageUnavailable("Could not sign batch result URL") from None

    def delete(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except self._errors:
            raise StorageUnavailable("Could not delete batch object") from None
