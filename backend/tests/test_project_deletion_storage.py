import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.core.database import Base
from app.core.database import get_db
from app.main import app
from app.models import IngestionJob, Project, User
from app.services.project_service import (
    ProjectDeletionNotAllowedError,
    delete_project,
)
from app.services.storage_service import create_project_storage_directory


class ProjectDeletionStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_root = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.temporary_root.name) / "storage"
        self.storage_environment = patch.dict(
            os.environ, {"STORAGE_ROOT": str(self.storage_root)}
        )
        self.storage_environment.start()
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        user = User(
            username="test-user",
            email="test@example.com",
            password_hash="test-hash",
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        self.user_id = user.id

    def tearDown(self) -> None:
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.storage_environment.stop()
        self.temporary_root.cleanup()

    def _create_project(self, *, status: str = "pending") -> Project:
        project = Project(
            user_id=self.user_id,
            name="Project",
            mode="documentation",
            source_type="uploaded_file",
            source_location="storage://reference-only",
            status=status,
        )
        self.db.add(project)
        self.db.commit()
        self.db.refresh(project)
        return project

    def test_deletes_uploaded_and_cloned_files_with_project_storage(self) -> None:
        project = self._create_project()
        project_directory = create_project_storage_directory(
            self.user_id, project.id
        )
        (project_directory / "uploaded.pdf").write_bytes(b"%PDF-test")
        cloned_repository = project_directory / "github-generated"
        cloned_repository.mkdir()
        (cloned_repository / "README.md").write_text(
            "repository", encoding="utf-8"
        )

        delete_project(self.db, self.user_id, project.id)

        self.assertIsNone(self.db.get(Project, project.id))
        self.assertFalse(project_directory.exists())
        self.assertEqual(list(self.storage_root.rglob(".deleting-*")), [])

    def test_deletes_project_without_storage_directory(self) -> None:
        project = self._create_project()

        delete_project(self.db, self.user_id, project.id)

        self.assertIsNone(self.db.get(Project, project.id))

    def test_restores_storage_when_database_commit_fails(self) -> None:
        project = self._create_project()
        project_directory = create_project_storage_directory(
            self.user_id, project.id
        )
        source_file = project_directory / "source.txt"
        source_file.write_text("preserve me", encoding="utf-8")

        def fail_commit(session: Session) -> None:
            raise SQLAlchemyError("simulated commit failure")

        event.listen(self.db, "before_commit", fail_commit)
        try:
            with self.assertRaises(SQLAlchemyError):
                delete_project(self.db, self.user_id, project.id)
        finally:
            event.remove(self.db, "before_commit", fail_commit)

        self.db.expire_all()
        self.assertIsNotNone(self.db.get(Project, project.id))
        self.assertEqual(source_file.read_text(encoding="utf-8"), "preserve me")
        self.assertEqual(list(self.storage_root.rglob(".deleting-*")), [])

    def test_logs_post_commit_storage_cleanup_failure(self) -> None:
        project = self._create_project()
        project_directory = create_project_storage_directory(
            self.user_id, project.id
        )
        (project_directory / "source.txt").write_text(
            "cleanup later", encoding="utf-8"
        )

        with patch(
            "app.services.project_service.permanently_delete_moved_project_storage",
            side_effect=OSError("simulated cleanup failure"),
        ):
            with self.assertLogs(
                "app.services.project_service", level="ERROR"
            ) as captured_logs:
                delete_project(self.db, self.user_id, project.id)

        self.assertIsNone(self.db.get(Project, project.id))
        self.assertTrue(any("storage cleanup failed" in line for line in captured_logs.output))

        for temporary_directory in self.storage_root.rglob(".deleting-*"):
            shutil.rmtree(temporary_directory)

    def test_preserves_storage_when_project_has_ingestion_job(self) -> None:
        project = self._create_project()
        project_directory = create_project_storage_directory(
            self.user_id, project.id
        )
        (project_directory / "source.txt").write_text(
            "preserve me", encoding="utf-8"
        )
        self.db.add(IngestionJob(project_id=project.id, status="queued"))
        self.db.commit()

        with self.assertRaises(ProjectDeletionNotAllowedError):
            delete_project(self.db, self.user_id, project.id)

        self.assertTrue(project_directory.exists())
        self.assertIsNotNone(self.db.scalar(select(Project).where(Project.id == project.id)))

    def test_preserves_storage_for_non_pending_project(self) -> None:
        project = self._create_project(status="processing")
        project_directory = create_project_storage_directory(
            self.user_id, project.id
        )
        (project_directory / "source.txt").write_text(
            "preserve me", encoding="utf-8"
        )

        with self.assertRaises(ProjectDeletionNotAllowedError):
            delete_project(self.db, self.user_id, project.id)

        self.assertTrue(project_directory.exists())

    def test_delete_endpoint_returns_204_and_removes_storage(self) -> None:
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            user = User(
                username="api-user",
                email="api@example.com",
                password_hash="test-hash",
            )
            db.add(user)
            db.flush()
            project = Project(
                user_id=user.id,
                name="API project",
                mode="documentation",
                source_type="uploaded_file",
                source_location="not-a-filesystem-path",
                status="pending",
            )
            db.add(project)
            db.commit()
            db.refresh(user)
            db.refresh(project)
            user_id, project_id = user.id, project.id

        project_directory = create_project_storage_directory(user_id, project_id)
        (project_directory / "uploaded.txt").write_text(
            "document", encoding="utf-8"
        )

        def override_db():
            with Session(engine) as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
            id=user_id
        )
        try:
            with TestClient(app) as client:
                response = client.delete(f"/projects/{project_id}")
        finally:
            app.dependency_overrides.clear()
            Base.metadata.drop_all(engine)
            engine.dispose()

        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b"")
        self.assertFalse(project_directory.exists())


if __name__ == "__main__":
    unittest.main()
