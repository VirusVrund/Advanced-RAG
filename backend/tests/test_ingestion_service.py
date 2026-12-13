import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import IngestionJob, Project, User
from app.services.github_service import GitHubStoredRepositoryError
from app.services.ingestion_service import (
    ActiveIngestionJobExistsError,
    IngestionJobNotFoundError,
    IngestionProgressError,
    IngestionProjectNotFoundError,
    IngestionSourceNotFoundError,
    InvalidIngestionJobTransitionError,
    complete_ingestion_job,
    create_ingestion_job,
    fail_ingestion_job,
    get_ingestion_job,
    get_project_ingestion_jobs,
    start_ingestion_job,
    update_ingestion_progress,
)
from app.services.storage_service import create_project_storage_directory


class IngestionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_root = tempfile.TemporaryDirectory()
        self.storage_root = Path(self.temporary_root.name) / "storage"
        self.storage_environment = patch.dict(
            os.environ, {"STORAGE_ROOT": str(self.storage_root)}
        )
        self.storage_environment.start()
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.user = User(
            username="ingestion-user",
            email="ingestion@example.com",
            password_hash="test-hash",
        )
        self.db.add(self.user)
        self.db.commit()
        self.db.refresh(self.user)

    def tearDown(self) -> None:
        self.db.close()
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()
        self.storage_environment.stop()
        self.temporary_root.cleanup()

    def _create_document_project(self, *, source_exists: bool = True) -> Project:
        project = Project(
            user_id=self.user.id,
            name="Document project",
            mode="documentation",
            source_type="uploaded_file",
            source_location="pending",
            status="ready",
        )
        self.db.add(project)
        self.db.flush()
        filename = f"{uuid4().hex}.txt"
        project.source_location = (
            f"storage://{self.user.id}/{project.id}/{filename}"
        )
        if source_exists:
            directory = create_project_storage_directory(
                self.user.id, project.id
            )
            (directory / filename).write_text("source", encoding="utf-8")
        self.db.commit()
        self.db.refresh(project)
        return project

    def _create_user(self) -> User:
        user = User(
            username="other-user",
            email="other@example.com",
            password_hash="test-hash",
        )
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def test_create_job_requires_existing_source_and_syncs_project_status(self) -> None:
        project = self._create_document_project()

        job = create_ingestion_job(self.db, project.id)

        self.assertEqual(job.status, "queued")
        self.assertEqual(job.project_id, project.id)
        self.assertEqual(project.status, "pending")
        self.assertIsNone(job.started_at)
        self.assertIsNone(job.completed_at)

        missing_source_project = self._create_document_project(source_exists=False)
        with self.assertRaises(IngestionSourceNotFoundError):
            create_ingestion_job(self.db, missing_source_project.id)
        self.assertEqual(
            self.db.scalars(
                select(IngestionJob).where(
                    IngestionJob.project_id == missing_source_project.id
                )
            ).all(),
            [],
        )

    def test_create_job_accepts_an_existing_connected_github_source(self) -> None:
        project = self._create_document_project()
        project.mode = "code"
        project.source_type = "github_repo"
        project.source_location = "https://github.com/example/repo.git"
        project.source_revision = "a" * 40
        self.db.commit()

        with patch(
            "app.services.ingestion_service.find_stored_repository_reference",
            return_value=f"storage://{self.user.id}/{project.id}/github-{uuid4().hex}",
        ):
            job = create_ingestion_job(self.db, project.id)

        self.assertEqual(job.status, "queued")

    def test_rejects_missing_github_clone(self) -> None:
        project = self._create_document_project()
        project.mode = "code"
        project.source_type = "github_repo"
        project.source_location = "https://github.com/example/repo.git"
        project.source_revision = "a" * 40
        self.db.commit()

        with patch(
            "app.services.ingestion_service.find_stored_repository_reference",
            side_effect=GitHubStoredRepositoryError("missing"),
        ):
            with self.assertRaises(IngestionSourceNotFoundError):
                create_ingestion_job(self.db, project.id)

    def test_only_one_active_job_can_be_queued_per_project(self) -> None:
        project = self._create_document_project()
        queued_job = create_ingestion_job(self.db, project.id)

        with self.assertRaises(ActiveIngestionJobExistsError):
            create_ingestion_job(self.db, project.id)

        start_ingestion_job(self.db, queued_job.id)
        with self.assertRaises(ActiveIngestionJobExistsError):
            create_ingestion_job(self.db, project.id)

    def test_start_progress_and_complete_follow_legal_transitions(self) -> None:
        project = self._create_document_project()
        job = create_ingestion_job(self.db, project.id)

        with self.assertRaises(InvalidIngestionJobTransitionError):
            complete_ingestion_job(self.db, job.id)

        started = start_ingestion_job(self.db, job.id)
        self.assertEqual(started.status, "processing")
        self.assertIsNotNone(started.started_at)
        self.assertEqual(project.status, "processing")

        updated = update_ingestion_progress(self.db, job.id, 4, 2)
        self.assertEqual((updated.total_files, updated.processed_files), (4, 2))
        completed = complete_ingestion_job(self.db, job.id)
        self.assertEqual(completed.status, "completed")
        self.assertIsNotNone(completed.completed_at)
        self.assertEqual(project.status, "ready")

        with self.assertRaises(InvalidIngestionJobTransitionError):
            start_ingestion_job(self.db, job.id)
        with self.assertRaises(InvalidIngestionJobTransitionError):
            update_ingestion_progress(self.db, job.id, 4, 2)

    def test_progress_rejects_negative_counts_and_processed_over_total(self) -> None:
        project = self._create_document_project()
        job = create_ingestion_job(self.db, project.id)
        start_ingestion_job(self.db, job.id)

        for total_files, processed_files in (
            (1, 2),
            (-1, 0),
            (1, -1),
            (True, 0),
            (1.5, 1),
        ):
            with self.subTest(total_files=total_files, processed_files=processed_files):
                with self.assertRaises(IngestionProgressError):
                    update_ingestion_progress(
                        self.db, job.id, total_files, processed_files
                    )

    def test_failure_is_allowed_from_queued_and_processing_only(self) -> None:
        queued_project = self._create_document_project()
        queued_job = create_ingestion_job(self.db, queued_project.id)
        failed_queued = fail_ingestion_job(
            self.db, queued_job.id, "worker unavailable"
        )
        self.assertEqual(failed_queued.status, "failed")
        self.assertEqual(failed_queued.error_message, "worker unavailable")
        self.assertIsNotNone(failed_queued.completed_at)
        self.assertEqual(queued_project.status, "failed")

        processing_project = self._create_document_project()
        processing_job = create_ingestion_job(self.db, processing_project.id)
        start_ingestion_job(self.db, processing_job.id)
        failed_processing = fail_ingestion_job(
            self.db, processing_job.id, "processing error"
        )
        self.assertEqual(failed_processing.status, "failed")
        self.assertEqual(processing_project.status, "failed")

        with self.assertRaises(InvalidIngestionJobTransitionError):
            fail_ingestion_job(self.db, processing_job.id, "again")

    def test_reads_verify_ownership_and_return_newest_history_first(self) -> None:
        project = self._create_document_project()
        older_job = IngestionJob(project_id=project.id, status="completed")
        newer_job = IngestionJob(project_id=project.id, status="failed")
        self.db.add_all([older_job, newer_job])
        self.db.flush()
        older_job.created_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        newer_job.created_at = datetime.now(timezone.utc)
        self.db.commit()

        self.assertEqual(
            get_ingestion_job(self.db, self.user.id, older_job.id).id,
            older_job.id,
        )
        self.assertEqual(
            [job.id for job in get_project_ingestion_jobs(
                self.db, self.user.id, project.id
            )],
            [newer_job.id, older_job.id],
        )

        other_user = self._create_user()
        with self.assertRaises(IngestionJobNotFoundError):
            get_ingestion_job(self.db, other_user.id, older_job.id)
        with self.assertRaises(IngestionProjectNotFoundError):
            get_project_ingestion_jobs(self.db, other_user.id, project.id)
        with self.assertRaises(IngestionJobNotFoundError):
            get_ingestion_job(self.db, self.user.id, uuid4())

    def test_create_rolls_back_project_state_when_commit_fails(self) -> None:
        project = self._create_document_project()

        def fail_commit(session: Session) -> None:
            raise SQLAlchemyError("simulated commit failure")

        event.listen(self.db, "before_commit", fail_commit)
        try:
            with self.assertRaises(SQLAlchemyError):
                create_ingestion_job(self.db, project.id)
        finally:
            event.remove(self.db, "before_commit", fail_commit)

        self.db.expire_all()
        self.assertEqual(self.db.get(Project, project.id).status, "ready")
        self.assertEqual(
            self.db.scalars(
                select(IngestionJob).where(
                    IngestionJob.project_id == project.id
                )
            ).all(),
            [],
        )

    def test_transition_rolls_back_job_and_project_on_commit_failure(self) -> None:
        project = self._create_document_project()
        job = create_ingestion_job(self.db, project.id)

        def fail_commit(session: Session) -> None:
            raise SQLAlchemyError("simulated commit failure")

        event.listen(self.db, "before_commit", fail_commit)
        try:
            with self.assertRaises(SQLAlchemyError):
                start_ingestion_job(self.db, job.id)
        finally:
            event.remove(self.db, "before_commit", fail_commit)

        self.db.expire_all()
        self.assertEqual(self.db.get(Project, project.id).status, "pending")
        self.assertEqual(self.db.get(IngestionJob, job.id).status, "queued")
        self.assertIsNone(self.db.get(IngestionJob, job.id).started_at)
