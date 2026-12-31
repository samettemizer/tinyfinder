"""Run: python -m unittest discover -s tests -t ."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("ALLOWED_ORIGINS", "*")

from fastapi.testclient import TestClient

from app import config, db, main


class UploadTypeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.uploads = self.root / "uploads"
        for folder in ("uploads/img", "uploads/file", "outside"):
            (self.root / folder).mkdir(parents=True)
        for patch in (
            mock.patch.object(config, "UPLOADS_DIR", self.uploads),
            mock.patch.object(config, "SQLITE_PATH", self.root / "test.sqlite"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        db.init_db()
        self.client = TestClient(main.app)

    def upload(self, file_type, content=b"hello"):
        return self.client.post("/file/upload", params={"type": file_type}, files={"upload": ("a.txt", content)})

    def test_other_types_are_refused_and_nothing_is_written(self):
        for file_type in ("../outside", str(self.root / "outside"), "img/thumb1", "IMG", ""):
            with self.subTest(file_type):
                self.assertEqual(self.upload(file_type).status_code, 422)
                for method, path in (
                    ("POST", "/file/upload/remote"), ("POST", "/file/manager/filter"),
                    ("GET", "/file/manager"), ("GET", "/file/manager/basic"),
                ):
                    self.assertEqual(self.client.request(method, path, params={"type": file_type}).status_code, 422)
        self.assertEqual([p for p in self.root.rglob("*") if p.suffix == ".txt"], [])

    def test_file_type_still_uploads_into_its_folder(self):
        basename = self.upload("file").json()["tinyfinder"]["basename"]
        self.assertEqual((self.uploads / "file" / basename).read_bytes(), b"hello")


if __name__ == "__main__":
    unittest.main()
