import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from app.services.github_service import (
    GitHubCloneTimeoutError,
    GitHubRepositoryUnavailableError,
    GitInstallationError,
    InvalidGitHubRepositoryURLError,
    clone_public_repository,
    get_remote_default_branch_commit,
    normalize_github_repository_url,
)


class GitHubServiceTests(unittest.TestCase):
    def test_normalizes_supported_public_repository_urls(self) -> None:
        self.assertEqual(
            normalize_github_repository_url("https://github.com/owner/repo"),
            "https://github.com/owner/repo.git",
        )
        self.assertEqual(
            normalize_github_repository_url(
                "https://github.com/owner/repo.git/"
            ),
            "https://github.com/owner/repo.git",
        )

    def test_rejects_unsupported_repository_urls(self) -> None:
        invalid_urls = (
            "http://github.com/owner/repo",
            "https://github.com.evil.example/owner/repo",
            "https://user:password@github.com/owner/repo",
            "https://github.com/owner/repo?branch=main",
            "https://github.com/owner/repo?",
            "https://github.com/owner/repo#readme",
            "https://github.com/owner/repo/tree/main",
            "C:\\repositories\\repo",
            "https://github.com/owner/",
        )
        for repository_url in invalid_urls:
            with self.subTest(repository_url=repository_url):
                with self.assertRaises(InvalidGitHubRepositoryURLError):
                    normalize_github_repository_url(repository_url)

    def test_reads_default_branch_sha_with_ls_remote(self) -> None:
        commit_sha = "c" * 40
        command_calls: list[tuple[list[str], dict[str, Any]]] = []

        def fake_run(
            command: list[str], **kwargs: Any
        ) -> subprocess.CompletedProcess[str]:
            command_calls.append((command, kwargs))
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=(
                    "ref: refs/heads/main\tHEAD\n"
                    f"{commit_sha}\tHEAD\n"
                ),
            )

        with patch("app.services.github_service.shutil.which", return_value="git"):
            with patch(
                "app.services.github_service.subprocess.run",
                side_effect=fake_run,
            ):
                result = get_remote_default_branch_commit(
                    "https://github.com/owner/repo"
                )

        self.assertEqual(result, commit_sha)
        command, options = command_calls[0]
        self.assertIn("ls-remote", command)
        self.assertIn("--symref", command)
        self.assertIn("HEAD", command)
        self.assertIn("https://github.com/owner/repo.git", command)
        self.assertFalse(options["shell"])
        self.assertEqual(options["env"]["GIT_TERMINAL_PROMPT"], "0")

    def test_clone_stores_repository_and_returns_commit_without_execution(self) -> None:
        user_id, project_id = uuid4(), uuid4()
        commit_sha = "a" * 40

        with tempfile.TemporaryDirectory() as temporary_root:
            environment = {
                "STORAGE_ROOT": temporary_root,
                "GITHUB_CLONE_TIMEOUT_SECONDS": "15",
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "filter.test.smudge",
                "GIT_CONFIG_VALUE_0": "must-not-be-inherited",
            }
            calls: list[tuple[list[str], dict[str, Any]]] = []

            def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                calls.append((command, kwargs))
                if "clone" in command:
                    destination = Path(command[-1])
                    (destination / "README.md").write_text(
                        "Repository contents", encoding="utf-8"
                    )
                    return subprocess.CompletedProcess(command, 0)
                return subprocess.CompletedProcess(
                    command, 0, stdout=f"{commit_sha}\n"
                )

            with patch.dict(os.environ, environment, clear=False):
                with patch(
                    "app.services.github_service.shutil.which", return_value="git"
                ):
                    with patch(
                        "app.services.github_service.subprocess.run",
                        side_effect=fake_run,
                    ):
                        result = clone_public_repository(
                            "https://github.com/owner/repo",
                            user_id,
                            project_id,
                        )
            self.assertEqual(result.commit_sha, commit_sha)
            self.assertEqual(
                result.storage_reference.rsplit("/", 1)[0],
                f"storage://{user_id}/{project_id}",
            )
            stored_directory = (
                Path(temporary_root)
                / str(user_id)
                / str(project_id)
                / result.storage_reference.rsplit("/", 1)[1]
            )
            self.assertEqual(
                (stored_directory / "README.md").read_text(encoding="utf-8"),
                "Repository contents",
            )
            clone_command, clone_options = calls[0]
            self.assertIn("--depth", clone_command)
            self.assertIn("1", clone_command)
            self.assertIn("--no-recurse-submodules", clone_command)
            self.assertIn(
                "https://github.com/owner/repo.git", clone_command
            )
            self.assertFalse(clone_options["shell"])
            self.assertEqual(clone_options["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(clone_options["env"]["GIT_LFS_SKIP_SMUDGE"], "1")
            self.assertEqual(clone_options["env"]["GIT_CONFIG_NOSYSTEM"], "1")
            self.assertNotIn("GIT_CONFIG_COUNT", clone_options["env"])
            project_contents = list(
                (Path(temporary_root) / str(user_id) / str(project_id)).iterdir()
            )
            self.assertEqual(project_contents, [stored_directory])

    def test_failed_clone_is_cleaned_up(self) -> None:
        user_id, project_id = uuid4(), uuid4()

        with tempfile.TemporaryDirectory() as temporary_root:
            def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                destination = Path(command[-1])
                (destination / "partial").write_text("partial", encoding="utf-8")
                return subprocess.CompletedProcess(command, 128)

            with patch.dict(
                os.environ,
                {
                    "STORAGE_ROOT": temporary_root,
                    "GITHUB_CLONE_TIMEOUT_SECONDS": "120",
                },
            ):
                with patch(
                    "app.services.github_service.shutil.which", return_value="git"
                ):
                    with patch(
                        "app.services.github_service.subprocess.run",
                        side_effect=fake_run,
                    ):
                        with self.assertRaises(GitHubRepositoryUnavailableError):
                            clone_public_repository(
                                "https://github.com/owner/repo",
                                user_id,
                                project_id,
                            )

            project_directory = (
                Path(temporary_root) / str(user_id) / str(project_id)
            )
            self.assertEqual(list(project_directory.iterdir()), [])

    def test_missing_git_and_timeout_raise_custom_errors(self) -> None:
        user_id, project_id = uuid4(), uuid4()

        with tempfile.TemporaryDirectory() as temporary_root:
            with patch.dict(
                os.environ,
                {
                    "STORAGE_ROOT": temporary_root,
                    "GITHUB_CLONE_TIMEOUT_SECONDS": "120",
                },
            ):
                with patch("app.services.github_service.shutil.which", return_value=None):
                    with self.assertRaises(GitInstallationError):
                        clone_public_repository(
                            "https://github.com/owner/repo",
                            user_id,
                            project_id,
                        )

                with patch(
                    "app.services.github_service.shutil.which", return_value="git"
                ):
                    with patch(
                        "app.services.github_service.subprocess.run",
                        side_effect=subprocess.TimeoutExpired("git clone", 120),
                    ):
                        with self.assertRaises(GitHubCloneTimeoutError):
                            clone_public_repository(
                                "https://github.com/owner/repo",
                                user_id,
                                project_id,
                            )

            project_directory = (
                Path(temporary_root) / str(user_id) / str(project_id)
            )
            self.assertEqual(list(project_directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
