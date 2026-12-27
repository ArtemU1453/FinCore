#!/usr/bin/env python3

from __future__ import annotations

import hashlib
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from s3_attachment_archive import export_s3_attachments, import_s3_attachments


class FakePaginator:
    def __init__(self, objects):
        self.objects = objects

    def paginate(self, **kwargs):
        yield {"Contents": [{"Key": key} for key in self.objects]}


class FakeS3:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})
        self.put_calls = []

    def get_paginator(self, operation):
        assert operation == "list_objects_v2"
        return FakePaginator(self.objects)

    def get_object(self, Bucket, Key):
        data, metadata = self.objects[Key]
        return {
            "Body": BytesIO(data),
            "ContentLength": len(data),
            "Metadata": metadata,
        }

    def put_object(self, **kwargs):
        data = kwargs["Body"].read()
        self.objects[kwargs["Key"]] = (data, kwargs["Metadata"])
        self.put_calls.append({key: value for key, value in kwargs.items() if key != "Body"})

    def head_object(self, Bucket, Key):
        data, metadata = self.objects[Key]
        return {"ContentLength": len(data), "Metadata": metadata}


class S3AttachmentArchiveTests(unittest.TestCase):
    def setUp(self):
        self.key = "a" * 32 + ".pdf"
        self.data = b"%PDF-1.7 FinCore receipt archive test"
        self.digest = hashlib.sha256(self.data).hexdigest()

    def test_export_downloads_only_fin_core_receipt_keys_and_checks_metadata(self):
        client = FakeS3({
            self.key: (self.data, {"sha256": self.digest}),
            "unrelated/readme.txt": (b"ignore", {}),
        })
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            count = export_s3_attachments(client, "private-bucket", directory)
            self.assertEqual(count, 1)
            self.assertEqual((directory / self.key).read_bytes(), self.data)
            self.assertEqual(sorted(path.name for path in directory.iterdir()), [self.key])

    def test_export_fails_when_object_checksum_does_not_match(self):
        client = FakeS3({self.key: (self.data, {"sha256": "0" * 64})})
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                export_s3_attachments(client, "private-bucket", Path(temporary))

    def test_import_uploads_encrypted_object_and_verifies_it(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / self.key).write_bytes(self.data)
            count = import_s3_attachments(client, "private-bucket", directory)
            self.assertEqual(count, 1)
        self.assertEqual(client.objects[self.key][0], self.data)
        self.assertEqual(client.put_calls[0]["ServerSideEncryption"], "AES256")
        self.assertEqual(client.put_calls[0]["ContentType"], "application/pdf")
        self.assertEqual(client.put_calls[0]["Metadata"]["sha256"], self.digest)

    def test_import_rejects_unexpected_archive_entries(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            (directory / "unexpected.txt").write_text("no")
            with self.assertRaisesRegex(RuntimeError, "Unexpected entry"):
                import_s3_attachments(client, "private-bucket", directory)

    def test_import_rejects_symlinked_receipt_files(self):
        client = FakeS3()
        with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as outside:
            directory = Path(temporary)
            external_file = Path(outside) / "outside.pdf"
            external_file.write_bytes(self.data)
            (directory / self.key).symlink_to(external_file)
            with self.assertRaisesRegex(RuntimeError, "Unexpected entry"):
                import_s3_attachments(client, "private-bucket", directory)


if __name__ == "__main__":
    unittest.main()
