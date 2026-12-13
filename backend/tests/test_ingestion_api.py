import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dependencies import get_current_user
from app.core.database import Base, get_db
from app.main import app
from app.models import IngestionJob, Project, User


class IngestionJobApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(
            username="api-user",
            email="api-ingestion@example.com",
            password_hash="test-hash",
        )
        self.other_user = User(
            username="other-api-user",
            email="other-api-ingestion@example.com",
            password_hash="test-hash",
        )
        self.db.add_all([self.user, self.other_user])
        self.db.flush()
        self.project = self._project(self.user.id, "Project")
        self.other_project = self._project(self.user.id, "Other project")
        self.private_project = self._project(self.other_user.id, "Private project")
        self.db.add_all(
            [
                IngestionJob(
                    project_id=self.project.id,
                    status="queued",
                    created_at=datetime.now(timezone.utc) - timedelta(minutes=1),
                ),
                IngestionJob(
                    project_id=self.project.id,
                    status="processing",
                    total_files=4,
                    processed_files=2,
                    started_at=datetime.now(timezone.utc),
                    created_at=datetime.now(timezone.utc),
                ),
                IngestionJob(
                    project_id=self.other_project.id,
                    status="completed",
                ),
                IngestionJob(
                    project_id=self.private_project.id,
                    status="failed",
                ),
            ]
        )
        self.db.commit()
        self.db.refresh(self.project)
        self.db.refresh(self.other_project)
        self.db.refresh(self.private_project)
        self.jobs_by_project = {
            project.id: list(
                self.db.query(IngestionJob)
                .filter(IngestionJob.project_id == project.id)
                .all()
            )
            for project in (self.project, self.other_project, self.private_project)
        }

        app.dependency_overrides.clear()
        app.dependency_overrides[get_current_user] = lambda: self.user

        def override_db():
            yield self.db

        app.dependency_overrides[get_db] = override_db

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()

    def _project(self, user_id: UUID, name: str) -> Project:
        project = Project(
            user_id=user_id,
            name=name,
            mode="documentation",
            source_type="uploaded_file",
            source_location="storage://source",
            status="pending",
        )
        self.db.add(project)
        self.db.flush()
        return project

    def test_lists_job_history_newest_first_with_response_schema(self) -> None:
        with TestClient(app) as client:
            response = client.get(
                f"/projects/{self.project.id}/ingestion-jobs"
            )

        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(len(result), 2)
        self.assertEqual(
            [job["status"] for job in result],
            ["processing", "queued"],
        )
        self.assertEqual(
            set(result[0]),
            {
                "id",
                "project_id",
                "status",
                "total_files",
                "processed_files",
                "error_message",
                "started_at",
                "completed_at",
                "created_at",
            },
        )
        self.assertEqual(result[0]["total_files"], 4)
        self.assertEqual(result[0]["processed_files"], 2)

    def test_reads_job_only_when_project_and_job_belong_to_request(self) -> None:
        job = self.jobs_by_project[self.project.id][0]
        with TestClient(app) as client:
            valid_response = client.get(
                f"/projects/{self.project.id}/ingestion-jobs/{job.id}"
            )
            mismatched_project_response = client.get(
                f"/projects/{self.other_project.id}/ingestion-jobs/{job.id}"
            )
            unauthorized_project_response = client.get(
                f"/projects/{self.private_project.id}/ingestion-jobs/"
                f"{self.jobs_by_project[self.private_project.id][0].id}"
            )
            missing_job_response = client.get(
                f"/projects/{self.project.id}/ingestion-jobs/"
                "00000000-0000-0000-0000-000000000000"
            )

        self.assertEqual(valid_response.status_code, 200, valid_response.text)
        self.assertEqual(valid_response.json()["id"], str(job.id))
        self.assertEqual(mismatched_project_response.status_code, 404)
        self.assertEqual(unauthorized_project_response.status_code, 404)
        self.assertEqual(missing_job_response.status_code, 404)
        self.assertEqual(
            mismatched_project_response.json()["detail"],
            "Ingestion job not found.",
        )

    def test_job_endpoints_require_authentication(self) -> None:
        app.dependency_overrides.pop(get_current_user)
        with TestClient(app) as client:
            history_response = client.get(
                f"/projects/{self.project.id}/ingestion-jobs"
            )
            job_response = client.get(
                f"/projects/{self.project.id}/ingestion-jobs/"
                f"{self.jobs_by_project[self.project.id][0].id}"
            )

        self.assertEqual(history_response.status_code, 401)
        self.assertEqual(job_response.status_code, 401)
