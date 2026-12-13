import unittest
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import app.models
from app.core.database import Base
from app.models import Project, User
from app.schemas.project import ProjectCreate
from app.services.project_service import (
    InvalidProjectSourceError,
    create_project,
)


class ProjectSourceTypeTests(unittest.TestCase):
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

    def tearDown(self) -> None:
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def test_create_schema_rejects_uploaded_folder(self) -> None:
        with self.assertRaises(ValidationError):
            ProjectCreate(
                name="Folder",
                mode="code",
                source_type="uploaded_folder",
                source_location="untrusted-reference",
            )

    def test_service_accepts_only_compatible_mode_source_pairs(self) -> None:
        compatible_sources = (
            ("code", "github_repo"),
            ("documentation", "uploaded_file"),
        )
        for mode, source_type in compatible_sources:
            with self.subTest(mode=mode, source_type=source_type):
                project = create_project(
                    self.db,
                    self.user.id,
                    ProjectCreate(
                        name="Project",
                        mode=mode,
                        source_type=source_type,
                        source_location="untrusted-reference",
                    ),
                )
                self.assertEqual(project.mode, mode)
                self.assertEqual(project.source_type, source_type)

    def test_service_rejects_incompatible_mode_source_pair(self) -> None:
        project_data = ProjectCreate(
            name="Project",
            mode="code",
            source_type="uploaded_file",
            source_location="untrusted-reference",
        )
        with self.assertRaises(InvalidProjectSourceError):
            create_project(self.db, self.user.id, project_data)

    def test_database_constraint_rejects_incompatible_pair(self) -> None:
        project = Project(
            id=uuid4(),
            user_id=self.user.id,
            name="Invalid",
            mode="code",
            source_type="uploaded_file",
            source_location="untrusted-reference",
            status="pending",
        )
        self.db.add(project)
        with self.assertRaises(IntegrityError):
            self.db.commit()
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()
