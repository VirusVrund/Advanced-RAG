import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from dotenv import load_dotenv

from app.services.storage_service import (
    create_project_storage_directory,
    get_storage_root,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")

_OWNER_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
_REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9._-]+\Z")
_COMMIT_PATTERN = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DEFAULT_CLONE_TIMEOUT_SECONDS = 120
logger = logging.getLogger(__name__)


class GitHubCloneError(RuntimeError):
    """Raised when a public GitHub repository cannot be cloned safely."""


class InvalidGitHubRepositoryURLError(ValueError):
    """Raised when a repository URL is not a supported public GitHub URL."""


class GitInstallationError(GitHubCloneError):
    """Raised when Git is not installed or cannot be started."""


class GitHubRepositoryUnavailableError(GitHubCloneError):
    """Raised when a public repository cannot be reached or cloned."""


class GitHubCloneTimeoutError(GitHubCloneError):
    """Raised when cloning or resolving the commit exceeds the timeout."""


class GitHubCloneConfigurationError(GitHubCloneError):
    """Raised when the configured clone timeout is invalid."""


class GitHubCloneResult(NamedTuple):
    """Contains the managed storage reference and shallow-cloned commit SHA."""

    storage_reference: str
    commit_sha: str


class GitHubRepositoryMove(NamedTuple):
    """Records a reversible move of a stored repository directory."""

    original_path: Path
    temporary_path: Path


class GitHubStoredRepositoryError(GitHubCloneError):
    """Raised when the connected repository cannot be identified in managed storage."""


def normalize_github_repository_url(repository_url: str) -> str:
    """Validate a public GitHub repository URL and normalize it to its HTTPS .git URL."""
    if not isinstance(repository_url, str) or not repository_url:
        raise InvalidGitHubRepositoryURLError("A GitHub repository URL is required.")
    if repository_url != repository_url.strip() or any(
        character.isspace() or ord(character) < 32 for character in repository_url
    ):
        raise InvalidGitHubRepositoryURLError("The repository URL is malformed.")

    try:
        parsed_url = urlsplit(repository_url)
        port = parsed_url.port
    except ValueError as exc:
        raise InvalidGitHubRepositoryURLError(
            "The repository URL is malformed."
        ) from exc

    if (
        parsed_url.scheme.lower() != "https"
        or parsed_url.hostname is None
        or parsed_url.hostname.lower() != "github.com"
        or parsed_url.username is not None
        or parsed_url.password is not None
        or port not in (None, 443)
        or "?" in repository_url
        or "#" in repository_url
        or parsed_url.query
        or parsed_url.fragment
    ):
        raise InvalidGitHubRepositoryURLError(
            "Only public HTTPS GitHub repository URLs are supported."
        )

    path = parsed_url.path[1:] if parsed_url.path.startswith("/") else parsed_url.path
    if path.endswith("/"):
        path = path[:-1]
    parts = path.split("/")
    if len(parts) != 2:
        raise InvalidGitHubRepositoryURLError(
            "Use a GitHub repository URL in the form /owner/repository."
        )

    owner, repository = parts
    if repository.endswith(".git"):
        repository = repository[:-4]
    if (
        not _OWNER_PATTERN.fullmatch(owner)
        or not repository
        or not _REPOSITORY_PATTERN.fullmatch(repository)
        or repository in {".", ".."}
    ):
        raise InvalidGitHubRepositoryURLError(
            "The GitHub owner or repository name is invalid."
        )

    return f"https://github.com/{owner}/{repository}.git"


def _get_clone_timeout() -> float:
    """Read the positive clone timeout in seconds, defaulting to 120 seconds."""
    configured_timeout = os.getenv(
        "GITHUB_CLONE_TIMEOUT_SECONDS", str(_DEFAULT_CLONE_TIMEOUT_SECONDS)
    )
    try:
        timeout = float(configured_timeout)
    except ValueError as exc:
        raise GitHubCloneConfigurationError(
            "GITHUB_CLONE_TIMEOUT_SECONDS must be a positive number."
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise GitHubCloneConfigurationError(
            "GITHUB_CLONE_TIMEOUT_SECONDS must be a positive number."
        )
    return timeout


def _validate_commit_sha(commit_sha: str) -> bool:
    """Check that a Git commit identifier has a full SHA-1 or SHA-256 form."""
    return bool(_COMMIT_PATTERN.fullmatch(commit_sha))


def _git_environment(global_config: Path) -> dict[str, str]:
    """Build a non-interactive Git environment without inherited Git overrides."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }
    environment.update(
        {
            "GIT_CONFIG_GLOBAL": str(global_config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_LFS_SKIP_SMUDGE": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GCM_INTERACTIVE": "never",
        }
    )
    return environment


def _git_prefix(git_executable: str, hooks_directory: Path) -> list[str]:
    """Return Git options that disable hooks, credential helpers, and non-HTTPS protocols."""
    return [
        git_executable,
        "-c",
        f"core.hooksPath={hooks_directory}",
        "-c",
        "credential.helper=",
        "-c",
        "protocol.allow=never",
        "-c",
        "core.longpaths=true",
        "-c",
        "protocol.https.allow=always",
    ]


def _remove_temporary_path(path: Path | None, *, directory: bool) -> None:
    """Remove a temporary clone artifact and log cleanup failures."""
    if path is None or not path.exists():
        return
    try:
        if directory:
            shutil.rmtree(path)
        else:
            path.unlink()
    except OSError:
        logger.exception("Failed to remove a temporary Git clone artifact.")


def clone_public_repository(
    repository_url: str, user_id: UUID, project_id: UUID, *, generation: UUID | None = None, branch: str | None = None
) -> GitHubCloneResult:
    """Shallow-clone a public GitHub repository into managed storage without running its code."""
    normalized_url = normalize_github_repository_url(repository_url)
    timeout = _get_clone_timeout()
    git_executable = shutil.which("git")
    if git_executable is None:
        raise GitInstallationError("Git is not installed or is not available on PATH.")

    project_directory = create_project_storage_directory(user_id, project_id)
    if generation is not None:
        project_directory = project_directory / f"update-{generation.hex}"
        project_directory.mkdir(exist_ok=False)
    staging_directory: Path | None = None
    global_config: Path | None = None
    hooks_directory: Path | None = None
    try:
        staging_directory = Path(
            tempfile.mkdtemp(prefix=".github-clone-", dir=project_directory)
        )
        with tempfile.NamedTemporaryFile(
            dir=project_directory, prefix=".github-config-", delete=False
        ) as config_file:
            global_config = Path(config_file.name)
        hooks_directory = Path(
            tempfile.mkdtemp(prefix=".github-hooks-", dir=project_directory)
        )
        environment = _git_environment(global_config)
        git_prefix = _git_prefix(git_executable, hooks_directory)
        deadline = time.monotonic() + timeout

        try:
            clone_result = subprocess.run(
                [
                    *git_prefix,
                    "clone",
                    "--depth",
                    "1",
                    "--no-recurse-submodules",
                    *(["--branch", branch] if branch else []),
                    "--",
                    normalized_url,
                    str(staging_directory),
                ],
                cwd=project_directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                shell=False,
                check=False,
                timeout=max(deadline - time.monotonic(), 0.001),
            )
        except subprocess.TimeoutExpired as exc:
            raise GitHubCloneTimeoutError(
                "Cloning the GitHub repository exceeded the configured timeout."
            ) from exc
        except FileNotFoundError as exc:
            raise GitInstallationError(
                "Git could not be started. Confirm Git is installed."
            ) from exc
        except OSError as exc:
            raise GitInstallationError("Git could not be started.") from exc

        if clone_result.returncode != 0:
            raise GitHubRepositoryUnavailableError(
                "The public GitHub repository is unavailable or could not be cloned."
            )

        try:
            revision_result = subprocess.run(
                [*git_prefix, "rev-parse", "HEAD"],
                cwd=staging_directory,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                shell=False,
                check=False,
                timeout=max(deadline - time.monotonic(), 0.001),
            )
        except subprocess.TimeoutExpired as exc:
            raise GitHubCloneTimeoutError(
                "Resolving the repository commit exceeded the configured timeout."
            ) from exc
        except FileNotFoundError as exc:
            raise GitInstallationError(
                "Git could not be started. Confirm Git is installed."
            ) from exc
        except OSError as exc:
            raise GitInstallationError("Git could not be started.") from exc

        commit_sha = revision_result.stdout.strip()
        if revision_result.returncode != 0 or not _validate_commit_sha(commit_sha):
            raise GitHubCloneError("The cloned repository did not provide a valid commit.")

        stored_directory_name = "repository" if generation else f"github-{uuid4().hex}"
        stored_directory = project_directory / stored_directory_name
        storage_reference = (
            f"storage://{user_id}/{project_id}/" + (f"update-{generation.hex}/" if generation else "") + stored_directory_name
        )
        os.replace(staging_directory, stored_directory)
        staging_directory = None
        return GitHubCloneResult(storage_reference, commit_sha)
    except GitHubCloneError:
        raise
    except OSError as exc:
        raise GitHubCloneError("The repository could not be stored.") from exc
    finally:
        _remove_temporary_path(staging_directory, directory=True)
        _remove_temporary_path(global_config, directory=False)
        _remove_temporary_path(hooks_directory, directory=True)


def get_remote_default_branch_commit(repository_url: str, *, branch: str | None = None) -> str:
    """Retrieve the public repository's default-branch commit SHA using git ls-remote."""
    normalized_url = normalize_github_repository_url(repository_url)
    timeout = _get_clone_timeout()
    git_executable = shutil.which("git")
    if git_executable is None:
        raise GitInstallationError("Git is not installed or is not available on PATH.")

    temporary_root = Path(tempfile.mkdtemp(prefix="devcontext-git-lookup-"))
    try:
        global_config = temporary_root / "gitconfig"
        global_config.touch()
        hooks_directory = temporary_root / "hooks"
        hooks_directory.mkdir()
        environment = _git_environment(global_config)
        command = [
            *_git_prefix(git_executable, hooks_directory),
            "ls-remote",
            "--symref",
            "--",
            normalized_url,
            f"refs/heads/{branch}" if branch else "HEAD",
        ]
        try:
            result = subprocess.run(
                command,
                cwd=temporary_root,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                shell=False,
                check=False,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitHubCloneTimeoutError(
                "Checking the GitHub repository exceeded the configured timeout."
            ) from exc
        except FileNotFoundError as exc:
            raise GitInstallationError(
                "Git could not be started. Confirm Git is installed."
            ) from exc
        except OSError as exc:
            raise GitInstallationError("Git could not be started.") from exc

        if result.returncode != 0:
            raise GitHubRepositoryUnavailableError(
                "The public GitHub repository is unavailable."
            )
        commit_sha = ""
        for line in result.stdout.splitlines():
            fields = line.split("\t")
            if (
                len(fields) == 2
                and fields[1] == (f"refs/heads/{branch}" if branch else "HEAD")
                and _validate_commit_sha(fields[0])
            ):
                commit_sha = fields[0]
                break
    finally:
        _remove_temporary_path(temporary_root, directory=True)

    if not _validate_commit_sha(commit_sha):
        raise GitHubRepositoryUnavailableError(
            "The repository's default branch commit could not be resolved."
        )
    return commit_sha


def _get_stored_repository_directory(
    user_id: UUID, project_id: UUID, storage_reference: str
) -> Path:
    """Resolve one generated GitHub repository reference inside managed project storage."""
    reference_prefix = f"storage://{user_id}/{project_id}/"
    if not storage_reference.startswith(reference_prefix):
        raise GitHubStoredRepositoryError(
            "The repository storage reference does not match the project."
        )
    directory_name = storage_reference[len(reference_prefix) :]
    if not re.fullmatch(r"github-[0-9a-f]{32}", directory_name):
        raise GitHubStoredRepositoryError("The repository storage reference is invalid.")

    project_directory = create_project_storage_directory(user_id, project_id)
    repository_directory = project_directory / directory_name
    if repository_directory.is_symlink() or not repository_directory.is_dir():
        raise GitHubStoredRepositoryError(
            "The connected repository directory was not found in storage."
        )
    return repository_directory


def find_stored_repository_reference(user_id: UUID, project_id: UUID) -> str:
    """Find the single generated repository directory for a connected project."""
    project_directory = create_project_storage_directory(user_id, project_id)
    repositories = [
        path
        for path in project_directory.iterdir()
        if re.fullmatch(r"github-[0-9a-f]{32}", path.name)
        and not path.is_symlink()
        and path.is_dir()
    ]
    if len(repositories) != 1:
        raise GitHubStoredRepositoryError(
            "The connected repository directory could not be identified uniquely."
        )
    return f"storage://{user_id}/{project_id}/{repositories[0].name}"


def move_stored_repository_to_temporary(
    user_id: UUID, project_id: UUID, storage_reference: str
) -> GitHubRepositoryMove:
    """Move a stored repository to a reversible sibling backup directory."""
    repository_directory = _get_stored_repository_directory(
        user_id, project_id, storage_reference
    )
    temporary_directory = repository_directory.parent / (
        f".github-backup-{repository_directory.name}-{uuid4().hex}"
    )
    os.replace(repository_directory, temporary_directory)
    return GitHubRepositoryMove(repository_directory, temporary_directory)


def _validate_repository_move(move: GitHubRepositoryMove) -> None:
    """Validate a backup move's generated names and containment before restore or deletion."""
    root = get_storage_root().resolve()
    original_path = move.original_path
    temporary_path = move.temporary_path
    if not re.fullmatch(r"github-[0-9a-f]{32}", original_path.name):
        raise GitHubStoredRepositoryError("The repository backup path is invalid.")
    if (
        original_path.parent != temporary_path.parent
        or not temporary_path.name.startswith(
            f".github-backup-{original_path.name}-"
        )
        or not re.fullmatch(
            r"\.github-backup-github-[0-9a-f]{32}-[0-9a-f]{32}",
            temporary_path.name,
        )
    ):
        raise GitHubStoredRepositoryError("The repository backup path is invalid.")
    try:
        original_path.parent.resolve().relative_to(root)
        temporary_path.resolve().relative_to(root)
    except ValueError as exc:
        raise GitHubStoredRepositoryError(
            "The repository backup path is outside managed storage."
        ) from exc
    if temporary_path.is_symlink():
        raise GitHubStoredRepositoryError(
            "The repository backup must not be a symbolic link."
        )


def restore_stored_repository(move: GitHubRepositoryMove) -> None:
    """Restore a repository directory moved aside for a failed synchronization."""
    _validate_repository_move(move)
    if not move.temporary_path.is_dir():
        raise GitHubStoredRepositoryError("The repository backup directory is missing.")
    if move.original_path.exists() or move.original_path.is_symlink():
        raise GitHubStoredRepositoryError(
            "The original repository directory already exists."
        )
    os.replace(move.temporary_path, move.original_path)


def permanently_delete_stored_repository(move: GitHubRepositoryMove) -> None:
    """Delete the old repository backup after the synchronization transaction commits."""
    _validate_repository_move(move)
    if move.temporary_path.exists():
        shutil.rmtree(move.temporary_path)


def delete_cloned_repository(user_id: UUID, project_id: UUID, storage_reference: str) -> None:
    """Remove one generated repository directory without deleting other project storage."""
    reference_prefix = f"storage://{user_id}/{project_id}/"
    if not storage_reference.startswith(reference_prefix):
        raise ValueError("The repository storage reference does not match the project.")

    directory_name = storage_reference[len(reference_prefix) :]
    if not re.fullmatch(r"github-[0-9a-f]{32}", directory_name):
        raise ValueError("The repository storage reference is invalid.")

    project_directory = create_project_storage_directory(user_id, project_id)
    repository_directory = project_directory / directory_name
    if repository_directory.is_symlink():
        raise GitHubCloneError("The repository storage path must not be a symbolic link.")
    if repository_directory.exists():
        shutil.rmtree(repository_directory)
