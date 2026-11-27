"""Object storage for original PDFs.

Production uses any S3-compatible bucket (Supabase Storage, Cloudflare R2, S3)
kept PRIVATE: nobody can read a file without a signed link, and the app only
issues a signed link after the same permission check as opening the PO.

LocalStorage exists only for development and the test suite.
"""
import logging
import os
from pathlib import Path

from app import config

log = logging.getLogger("po.storage")


class StorageError(Exception):
    pass


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)

    def _path(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise StorageError("invalid key")
        return p

    def put(self, key: str, data: bytes, content_type: str) -> None:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        try:
            os.remove(self._path(key))
        except FileNotFoundError:
            pass

    def signed_url(self, key: str, filename: str) -> str | None:
        return None  # local files are streamed by the API instead


class S3Storage:
    def __init__(self):
        import boto3
        from botocore.config import Config

        self.bucket = config.S3_BUCKET
        self.client = boto3.client(
            "s3",
            endpoint_url=config.S3_ENDPOINT_URL,
            region_name=config.S3_REGION,
            aws_access_key_id=config.S3_ACCESS_KEY_ID,
            aws_secret_access_key=config.S3_SECRET_ACCESS_KEY,
            config=Config(signature_version="s3v4", retries={"max_attempts": 3},
                          connect_timeout=5, read_timeout=20),
        )

    def put(self, key: str, data: bytes, content_type: str) -> None:
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType=content_type)
        except Exception as e:  # botocore raises many types
            raise StorageError(str(e)) from e

    def get(self, key: str) -> bytes:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as e:
            raise StorageError(str(e)) from e

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except Exception:
            log.exception("could not delete orphaned object %s", key)

    def signed_url(self, key: str, filename: str) -> str | None:
        return self.client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentType": "application/pdf",
                "ResponseContentDisposition": f'inline; filename="{filename}"',
            },
            ExpiresIn=config.SIGNED_URL_TTL_SECONDS,
        )


_storage = None


def get_storage():
    global _storage
    if _storage is None:
        _storage = S3Storage() if config.STORAGE_BACKEND == "s3" else LocalStorage(config.LOCAL_STORAGE_DIR)
    return _storage


def set_storage(s) -> None:
    """Used by tests to inject a temporary or failing store."""
    global _storage
    _storage = s
