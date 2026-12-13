import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import app.models
from app.api.dependencies import get_current_user
from app.core.database import Base, get_db
from app.main import app
from app.models import Conversation, IngestionJob, Project, User
from app.services.github_service import (
    GitHubCloneResult,
    GitHubRepositoryUnavailableError,
)
from app.services.project_service import (
    ProjectAlreadyConnectedError,
    ProjectNotFoundError,
    ProjectSyncNotAllowedError,
    sync_github_project,
)


class GitHubProjectSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_root = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.temporary_root.name) / "storage"
        self.environment = patch.dict(
            os.environ, {"STORAGE_ROOT": str(self.storage_root)}
        )
        self.environment.start()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(
            username="sync-user",
            email="sync@example.com",
            password_hash="test-hash",
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)
        self.project = Project(
            user_id=self.user.id,
            name="Repository",
            mode="code",
            source_type="github_repo",
            source_location="https://github.com/owner/repo.git",
            source_revision="a" * 40,
            status="pending",
        )
        self.db.add(self.project)
        self.db.commit()
        self.db.refresh(self.project)
        self.original_revision = self.project.source_revision
        self.original_updated_at = self.project.updated_at
        self.repository_directory = (
            self.storage_root
            / str(self.user.id)
            / str(self.project.id)
            / f"github-{'b' * 32}"
        )
        self.repository_directory.mkdir(parents=True)
        (self.repository_directory / "README.md").write_text(
            "old repository", encoding="utf-8"
        )
        self.conversation = Conversation(
            project_id=self.project.id,
            title="Existing conversation",
        )
        self.db.add(self.conversation)
        self.db.commit()
        self.db.refresh(self.conversation)

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.environment.stop()
        self.temporary_root.cleanup()

    def _create_clone(self, commit_sha: str) -> GitHubCloneResult:
        directory_name = f"github-{uuid4().hex}"
        clone_directory = self.repository_directory.parent / directory_name
        clone_directory.mkdir()
        (clone_directory / "README.md").write_text(
            "new repository", encoding="utf-8"
        )
        return GitHubCloneResult(
            f"storage://{self.user.id}/{self.project.id}/{directory_name}",
            commit_sha,
        )

    def test_unchanged_remote_returns_project_without_cloning(self) -> None:
        with patch(
            "app.services.project_service.get_remote_default_branch_commit",
            return_value=self.original_revision,
        ), patch(
            "app.services.project_service.clone_public_repository"
        ) as clone:
            result = sync_github_project(
                self.db, self.user.id, self.project.id
            )

        clone.assert_not_called()
        self.assertEqual(result.source_revision, self.original_revision)
        self.assertEqual(
            result.source_location, "https://github.com/owner/repo.git"
        )
        self.assertTrue((self.repository_directory / "README.md").exists())

    def test_successful_sync_replaces_repository_and_preserves_conversation(self) -> None:
        new_revision = "c" * 40
        clone_results: list[GitHubCloneResult] = []

        def clone_repository(*args) -> GitHubCloneResult:
            result = self._create_clone(new_revision)
            clone_results.append(result)
            return result

        with patch(
            "app.services.project_service.get_remote_default_branch_commit",
            return_value=new_revision,
        ), patch(
            "app.services.project_service.clone_public_repository",
            side_effect=clone_repository,
        ) as clone:
            result = sync_github_project(
                self.db, self.user.id, self.project.id
            )

        clone.assert_called_once_with(
            "https://github.com/owner/repo.git",
            self.user.id,
            self.project.id,
        )
        clone_result = clone_results[0]
        self.assertEqual(result.source_revision, new_revision)
        self.assertEqual(
            result.source_location, "https://github.com/owner/repo.git"
        )
        self.assertEqual(result.status, "pending")
        self.assertNotEqual(result.updated_at, self.original_updated_at)
        self.assertFalse(self.repository_directory.exists())
        new_directory = (
            self.repository_directory.parent
            / clone_result.storage_reference.rsplit("/", 1)[1]
        )
        self.assertEqual(
            sorted(path.name for path in self.repository_directory.parent.iterdir()),
            [new_directory.name],
        )
        self.assertEqual(
            (new_directory / "README.md").read_text(encoding="utf-8"),
            "new repository",
        )
        self.assertIsNotNone(self.db.get(Conversation, self.conversation.id))

    def test_clone_failure_preserves_existing_repository(self) -> None:
        with patch(
            "app.services.project_service.get_remote_default_branch_commit",
            return_value="d" * 40,
        ), patch(
            "app.services.project_service.clone_public_repository",
            side_effect=GitHubRepositoryUnavailableError("unavailable"),
        ):
            with self.assertRaises(GitHubRepositoryUnavailableError):
                sync_github_project(self.db, self.user.id, self.project.id)

        self.db.refresh(self.project)
        self.assertEqual(self.project.source_revision, self.original_revision)
        self.assertTrue((self.repository_directory / "README.md").exists())
        self.assertEqual(
            list(self.repository_directory.parent.iterdir()),
            [self.repository_directory],
        )

    def test_database_failure_restores_old_repository_and_removes_new_clone(self) -> None:
        new_revision = "e" * 40

        def fail_commit(session: Session) -> None:
            raise SQLAlchemyError("simulated commit failure")

        with patch(
            "app.services.project_service.get_remote_default_branch_commit",
            return_value=new_revision,
        ), patch(
            "app.services.project_service.clone_public_repository",
        ) as clone:
            clone.side_effect = lambda *args: self._create_clone(new_revision)
            event.listen(self.db, "before_commit", fail_commit)
            try:
                with self.assertRaises(SQLAlchemyError):
                    sync_github_project(self.db, self.user.id, self.project.id)
            finally:
                event.remove(self.db, "before_commit", fail_commit)

        self.db.refresh(self.project)
        self.assertEqual(self.project.source_revision, self.original_revision)
        self.assertTrue((self.repository_directory / "README.md").exists())
        self.assertEqual(
            list(self.repository_directory.parent.iterdir()),
            [self.repository_directory],
        )

    def test_sync_checks_ownership_connection_and_eligibility(self) -> None:
        with self.assertRaises(ProjectNotFoundError):
            sync_github_project(self.db, uuid4(), self.project.id)

        self.project.source_revision = None
        self.db.commit()
        with self.assertRaises(ProjectAlreadyConnectedError):
            sync_github_project(self.db, self.user.id, self.project.id)

        self.project.source_revision = self.original_revision
        self.project.status = "processing"
        self.db.commit()
        with self.assertRaises(ProjectSyncNotAllowedError):
            sync_github_project(self.db, self.user.id, self.project.id)

        self.project.status = "pending"
        self.db.commit()
        self.db.add(IngestionJob(project_id=self.project.id, status="queued"))
        self.db.commit()
        with self.assertRaises(ProjectSyncNotAllowedError):
            sync_github_project(self.db, self.user.id, self.project.id)

    def test_sync_endpoint_requires_auth_and_returns_project_response(self) -> None:
        new_revision = "f" * 40
        with patch(
            "app.services.project_service.get_remote_default_branch_commit",
            return_value=new_revision,
        ), patch(
            "app.services.project_service.clone_public_repository",
        ) as clone:
            clone.side_effect = lambda *args: self._create_clone(new_revision)
            app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
                id=self.user.id
            )

            def override_db():
                with Session(self.engine) as db:
                    yield db

            app.dependency_overrides[get_db] = override_db
            with TestClient(app) as client:
                response = client.post(f"/projects/{self.project.id}/sync")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["source_revision"], new_revision)

        app.dependency_overrides.pop(get_current_user)
        with TestClient(app) as client:
            response = client.post(f"/projects/{self.project.id}/sync")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
