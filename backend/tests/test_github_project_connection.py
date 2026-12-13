import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import app.models
from app.core.database import Base
from app.models import Project, User
from app.services.github_service import GitHubCloneResult
from app.services.project_service import (
    InvalidProjectSourceError,
    ProjectAlreadyConnectedError,
    ProjectNotFoundError,
    connect_github_project,
)


class GitHubProjectConnectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(
            username="test-user",
            email="test@example.com",
            password_hash="test-hash",
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)
        self.project = Project(
            user_id=self.user.id,
            name="Code",
            mode="code",
            source_type="github_repo",
            source_location="https://github.com/owner/repo",
            source_revision=None,
            status="processing",
        )
        self.db.add(self.project)
        self.db.commit()
        self.db.refresh(self.project)

    def tearDown(self) -> None:
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_connection_normalizes_url_and_saves_commit_reference(self) -> None:
        clone_result = GitHubCloneResult(
            storage_reference=(
                f"storage://{self.user.id}/{self.project.id}/github-"
                f"{'a' * 32}"
            ),
            commit_sha="b" * 40,
        )
        with patch(
            "app.services.project_service.clone_public_repository",
            return_value=clone_result,
        ) as clone:
            project = connect_github_project(
                self.db, self.user.id, self.project.id
            )

        clone.assert_called_once_with(
            "https://github.com/owner/repo.git",
            self.user.id,
            self.project.id,
        )
        self.assertEqual(project.source_location, "https://github.com/owner/repo.git")
        self.assertEqual(project.source_revision, "b" * 40)
        self.assertEqual(project.status, "pending")
        self.assertIsNotNone(project.updated_at)

    def test_rejects_wrong_owner_project_type_and_reconnection(self) -> None:
        with self.assertRaises(ProjectNotFoundError):
            connect_github_project(
                self.db, uuid4(), self.project.id
            )

        documentation_project = Project(
            user_id=self.user.id,
            name="Docs",
            mode="documentation",
            source_type="uploaded_file",
            source_location="storage://pending",
            source_revision=None,
            status="pending",
        )
        self.db.add(documentation_project)
        self.db.commit()
        self.db.refresh(documentation_project)
        with self.assertRaises(InvalidProjectSourceError):
            connect_github_project(
                self.db, self.user.id, documentation_project.id
            )

        self.project.source_revision = "c" * 40
        self.db.commit()
        with self.assertRaises(ProjectAlreadyConnectedError):
            connect_github_project(self.db, self.user.id, self.project.id)

    def test_database_failure_rolls_back_and_cleans_cloned_directory(self) -> None:
        with tempfile.TemporaryDirectory() as storage_root:
            self._assert_database_failure_cleans_clone(Path(storage_root))

    def _assert_database_failure_cleans_clone(self, storage_root: Path) -> None:
        clone_result = GitHubCloneResult(
            storage_reference=(
                f"storage://{self.user.id}/{self.project.id}/github-"
                f"{'d' * 32}"
            ),
            commit_sha="e" * 40,
        )

        def clone_repository(
            repository_url: str, user_id: UUID, project_id: UUID
        ) -> GitHubCloneResult:
            repository_directory = (
                storage_root
                / str(user_id)
                / str(project_id)
                / clone_result.storage_reference.rsplit("/", 1)[1]
            )
            repository_directory.mkdir(parents=True)
            (repository_directory / "README.md").write_text(
                "cloned repository", encoding="utf-8"
            )
            return clone_result

        def fail_commit(session: Session) -> None:
            raise SQLAlchemyError("simulated database failure")

        with patch.dict(os.environ, {"STORAGE_ROOT": str(storage_root)}):
            with patch(
                "app.services.project_service.clone_public_repository",
                side_effect=clone_repository,
            ):
                event.listen(self.db, "before_commit", fail_commit)
                try:
                    with self.assertRaises(SQLAlchemyError):
                        connect_github_project(
                            self.db, self.user.id, self.project.id
                        )
                finally:
                    event.remove(self.db, "before_commit", fail_commit)

        project_storage = (
            storage_root / str(self.user.id) / str(self.project.id)
        )
        self.assertEqual(list(project_storage.iterdir()), [])

        self.db.refresh(self.project)
        self.assertIsNone(self.project.source_revision)
        self.assertEqual(
            self.project.source_location, "https://github.com/owner/repo"
        )


if __name__ == "__main__":
    unittest.main()
