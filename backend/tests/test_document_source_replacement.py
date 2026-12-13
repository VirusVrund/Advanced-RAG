import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models
from app.api.dependencies import get_current_user
from app.core.database import Base, get_db
from app.main import app
from app.models import Conversation, IngestionJob, Project, User


class DocumentSourceReplacementTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_root = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.temporary_root.name) / "storage"
        self.environment = patch.dict(
            os.environ,
            {
                "STORAGE_ROOT": str(self.storage_root),
                "MAX_UPLOAD_SIZE_MB": "1",
            },
        )
        self.environment.start()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        with Session(self.engine) as db:
            owner = User(
                username="owner",
                email="owner@example.com",
                password_hash="test-hash",
            )
            other_user = User(
                username="other",
                email="other@example.com",
                password_hash="test-hash",
            )
            db.add_all([owner, other_user])
            db.flush()
            self.user_id = owner.id
            self.other_user_id = other_user.id

            self.replaceable_project = self._project(
                owner.id, "Replaceable", status="pending"
            )
            self.processing_project = self._project(
                owner.id, "Processing", status="processing"
            )
            self.job_project = self._project(owner.id, "Has job")
            self.code_project = Project(
                user_id=owner.id,
                name="Code",
                mode="code",
                source_type="github_repo",
                source_location="https://github.com/owner/repo.git",
                status="pending",
            )
            db.add_all(
                [
                    self.replaceable_project,
                    self.processing_project,
                    self.job_project,
                    self.code_project,
                ]
            )
            db.flush()
            self.conversation = Conversation(
                project_id=self.replaceable_project.id,
                title="Preserved conversation",
            )
            db.add(self.conversation)
            db.add(
                IngestionJob(
                    project_id=self.job_project.id,
                    status="queued",
                )
            )
            db.commit()
            self.project_id = self.replaceable_project.id
            self.processing_project_id = self.processing_project.id
            self.job_project_id = self.job_project.id
            self.code_project_id = self.code_project.id
            self.conversation_id = self.conversation.id

        self.old_filename = "a" * 32 + ".txt"
        self.old_file = (
            self.storage_root
            / str(self.user_id)
            / str(self.project_id)
            / self.old_filename
        )
        self.old_file.parent.mkdir(parents=True, exist_ok=True)
        self.old_file.write_text("original document", encoding="utf-8")
        with Session(self.engine) as db:
            project = db.get(Project, self.project_id)
            project.source_location = (
                f"storage://{self.user_id}/{self.project_id}/{self.old_filename}"
            )
            db.commit()

        self.active_user_id = self.user_id
        self.fail_commit = False

        def override_db():
            with Session(self.engine) as db:
                if self.fail_commit:
                    def reject_commit(session: Session) -> None:
                        raise SQLAlchemyError("simulated commit failure")

                    event.listen(db, "before_commit", reject_commit)
                yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=self.active_user_id
        )

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.environment.stop()
        self.temporary_root.cleanup()

    @staticmethod
    def _project(user_id: UUID, name: str, *, status: str = "pending") -> Project:
        return Project(
            user_id=user_id,
            name=name,
            mode="documentation",
            source_type="uploaded_file",
            source_location="not-a-filesystem-path",
            source_revision=None,
            status=status,
        )

    def _upload(self, project_id: UUID, filename: str, content: bytes):
        with TestClient(app) as client:
            return client.put(
                f"/projects/{project_id}/source",
                files={"file": (filename, content, "application/octet-stream")},
            )

    def test_replaces_source_and_preserves_project_and_conversations(self) -> None:
        response = self._upload(
            self.project_id, "client-name.txt", b"replacement document"
        )

        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["id"], str(self.project_id))
        self.assertEqual(body["status"], "pending")
        self.assertIsNone(body["source_revision"])
        self.assertTrue(
            body["source_location"].startswith(
                f"storage://{self.user_id}/{self.project_id}/"
            )
        )
        new_filename = body["source_location"].rsplit("/", 1)[1]
        self.assertNotEqual(new_filename, "client-name.txt")
        new_file = self.old_file.parent / new_filename
        self.assertEqual(new_file.read_bytes(), b"replacement document")
        self.assertFalse(self.old_file.exists())
        with Session(self.engine) as db:
            self.assertIsNotNone(db.get(Project, self.project_id))
            conversation = db.scalar(
                select(Conversation).where(
                    Conversation.id == self.conversation_id
                )
            )
            self.assertEqual(conversation.title, "Preserved conversation")

    def test_database_failure_removes_new_file_and_preserves_old_source(self) -> None:
        self.fail_commit = True
        response = self._upload(
            self.project_id, "replacement.txt", b"new source"
        )

        self.assertEqual(response.status_code, 500, response.text)
        self.assertTrue(self.old_file.exists())
        self.assertEqual(self.old_file.read_text(encoding="utf-8"), "original document")
        self.assertEqual(list(self.old_file.parent.iterdir()), [self.old_file])
        with Session(self.engine) as db:
            project = db.get(Project, self.project_id)
            self.assertTrue(project.source_location.endswith(self.old_filename))

    def test_replaces_source_with_pdf(self) -> None:
        pdf_content = b"%PDF-1.7\nreplacement document\n%%EOF"
        response = self._upload(self.project_id, "replacement.pdf", pdf_content)

        self.assertEqual(response.status_code, 200, response.text)
        new_filename = response.json()["source_location"].rsplit("/", 1)[1]
        self.assertTrue(new_filename.endswith(".pdf"))
        self.assertEqual(
            (self.old_file.parent / new_filename).read_bytes(), pdf_content
        )
        self.assertFalse(self.old_file.exists())

    def test_rejects_wrong_owner_project_mode_status_and_ingestion_job(self) -> None:
        self.active_user_id = self.other_user_id
        self.assertEqual(
            self._upload(self.project_id, "new.txt", b"new").status_code,
            404,
        )
        self.active_user_id = self.user_id

        self.assertEqual(
            self._upload(
                self.code_project_id, "new.txt", b"new"
            ).status_code,
            409,
        )
        self.assertEqual(
            self._upload(
                self.processing_project_id, "new.txt", b"new"
            ).status_code,
            409,
        )
        self.assertEqual(
            self._upload(self.job_project_id, "new.txt", b"new").status_code,
            409,
        )
        self.assertTrue(self.old_file.exists())

    def test_reuses_upload_validation_for_type_empty_and_size(self) -> None:
        unsupported = self._upload(self.project_id, "new.bin", b"data")
        empty = self._upload(self.project_id, "new.txt", b"")
        invalid_pdf = self._upload(self.project_id, "new.pdf", b"not a PDF")
        too_large = self._upload(
            self.project_id, "large.txt", b"x" * (1024 * 1024 + 1)
        )

        self.assertEqual(unsupported.status_code, 422)
        self.assertEqual(empty.status_code, 422)
        self.assertEqual(invalid_pdf.status_code, 422)
        self.assertEqual(too_large.status_code, 413)
        self.assertTrue(self.old_file.exists())

    def test_logs_old_file_cleanup_failure_after_commit(self) -> None:
        with patch(
            "app.services.upload_service.delete_project_file",
            side_effect=OSError("simulated old-file cleanup failure"),
        ):
            with self.assertLogs(
                "app.services.upload_service", level="ERROR"
            ) as captured_logs:
                response = self._upload(
                    self.project_id, "replacement.txt", b"new source"
                )

        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(any("old source cleanup failed" in line for line in captured_logs.output))
        self.assertTrue(self.old_file.exists())
        new_filename = response.json()["source_location"].rsplit("/", 1)[1]
        self.assertTrue((self.old_file.parent / new_filename).exists())
        with Session(self.engine) as db:
            project = db.get(Project, self.project_id)
            self.assertTrue(project.source_location.endswith(new_filename))


if __name__ == "__main__":
    unittest.main()
