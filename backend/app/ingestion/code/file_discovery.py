"""Safe, deterministic discovery of relevant files in managed repositories."""

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_FILE_SIZE_BYTES = 1024 * 1024
MAX_FILE_SIZE_ENVIRONMENT_VARIABLE = "MAX_CODE_FILE_SIZE_BYTES"

_EXCLUDED_DIRECTORIES = {
    ".git",
    ".hg",
    ".svn",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".venv",
    "__pycache__",
    "bower_components",
    "build",
    "coverage",
    "dist",
    "node_modules",
    "target",
    "vendor",
}
_SOURCE_EXTENSIONS = {
    ".c": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cs": "csharp",
    ".css": "css",
    ".dart": "dart",
    ".ex": "elixir",
    ".exs": "elixir",
    ".go": "go",
    ".h": "c",
    ".hpp": "cpp",
    ".hs": "haskell",
    ".java": "java",
    ".js": "javascript",
    ".jsx": "javascript",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".lua": "lua",
    ".m": "objective-c",
    ".php": "php",
    ".pl": "perl",
    ".py": "python",
    ".r": "r",
    ".rb": "ruby",
    ".rs": "rust",
    ".scala": "scala",
    ".sh": "shell",
    ".sql": "sql",
    ".swift": "swift",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".vue": "vue",
}
_DOCUMENTATION_EXTENSIONS = {".adoc", ".md", ".rst", ".tex", ".txt"}
_CONFIGURATION_EXTENSIONS = {
    ".cfg",
    ".conf",
    ".ini",
    ".json",
    ".properties",
    ".toml",
    ".xml",
    ".yaml",
    ".yml",
}
_CONFIGURATION_FILENAMES = {
    ".dockerignore",
    ".editorconfig",
    ".gitattributes",
    ".gitignore",
    ".prettierrc",
    "compose.yaml",
    "compose.yml",
    "containerfile",
    "docker-compose.yaml",
    "docker-compose.yml",
    "dockerfile",
    "makefile",
    "package.json",
    "pipfile",
    "pyproject.toml",
    "requirements.txt",
    "setup.cfg",
    "setup.py",
}
_LOCK_FILENAMES = {
    "cargo.lock",
    "composer.lock",
    "gemfile.lock",
    "package-lock.json",
    "pipfile.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "yarn.lock",
}
_BINARY_EXTENSIONS = {
    ".7z",
    ".avi",
    ".bin",
    ".class",
    ".dll",
    ".dmg",
    ".doc",
    ".docx",
    ".exe",
    ".gif",
    ".gz",
    ".ico",
    ".jar",
    ".jpeg",
    ".jpg",
    ".mov",
    ".mp3",
    ".mp4",
    ".o",
    ".pdf",
    ".png",
    ".so",
    ".tar",
    ".wav",
    ".webp",
    ".woff",
    ".woff2",
    ".zip",
}
_GENERATED_SUFFIXES = (".generated.js", ".generated.ts", ".min.css", ".min.js", ".map")
_PRIVATE_KEY_SUFFIXES = {".key", ".pem", ".p12", ".pfx"}


@dataclass(frozen=True)
class RepositoryFile:
    """Metadata for one relevant non-binary file inside a repository."""

    file_path: str
    language: str | None
    file_category: str
    size_bytes: int


class FileDiscoveryConfigurationError(ValueError):
    """Raised when the configured maximum file size is not valid."""


class RepositoryPathError(ValueError):
    """Raised when a supplied repository path is not a safe directory."""


def get_max_file_size_bytes() -> int:
    """Read the maximum discovered file size from the environment."""
    configured_value = os.getenv(
        MAX_FILE_SIZE_ENVIRONMENT_VARIABLE,
        str(DEFAULT_MAX_FILE_SIZE_BYTES),
    )
    try:
        max_file_size = int(configured_value)
    except ValueError as exc:
        raise FileDiscoveryConfigurationError(
            f"{MAX_FILE_SIZE_ENVIRONMENT_VARIABLE} must be a positive integer."
        ) from exc
    if max_file_size <= 0:
        raise FileDiscoveryConfigurationError(
            f"{MAX_FILE_SIZE_ENVIRONMENT_VARIABLE} must be a positive integer."
        )
    return max_file_size


def _is_within_repository(path: Path, repository_root: Path) -> bool:
    try:
        path.relative_to(repository_root)
    except ValueError:
        return False
    return True


def _is_secret_file(relative_path: Path) -> bool:
    filename = relative_path.name.lower()
    return (
        filename == ".env"
        or filename.startswith(".env.")
        or filename in {"id_dsa", "id_ecdsa", "id_ed25519", "id_rsa"}
        or "credential" in filename
        or "secret" in filename
        or relative_path.suffix.lower() in _PRIVATE_KEY_SUFFIXES
    )


def _is_excluded_file(relative_path: Path) -> bool:
    filename = relative_path.name.lower()
    return (
        filename in _LOCK_FILENAMES
        or filename.endswith(".lock")
        or filename.endswith(_GENERATED_SUFFIXES)
        or _is_secret_file(relative_path)
    )


def _is_binary_file(file_path: Path) -> bool:
    if file_path.suffix.lower() in _BINARY_EXTENSIONS:
        return True
    try:
        with file_path.open("rb") as file_handle:
            return b"\x00" in file_handle.read(8192)
    except OSError:
        return True


def _classify_file(relative_path: Path) -> tuple[str, str | None] | None:
    filename = relative_path.name.lower()
    suffix = relative_path.suffix.lower()
    if filename.startswith("readme") or suffix in _DOCUMENTATION_EXTENSIONS:
        return "documentation", None
    if filename in _CONFIGURATION_FILENAMES or suffix in _CONFIGURATION_EXTENSIONS:
        return "configuration", None
    language = _SOURCE_EXTENSIONS.get(suffix)
    if language is not None:
        return "source_code", language
    return None


def discover_repository_files(
    repository_path: Path,
    *,
    max_file_size_bytes: int | None = None,
) -> list[RepositoryFile]:
    """Return relevant repository files in deterministic path order.

    Symbolic links, files outside the resolved repository root, binary content,
    generated artifacts, likely secrets, and oversized files are omitted.
    """
    repository_candidate = Path(repository_path)
    if repository_candidate.is_symlink():
        raise RepositoryPathError("The repository path must not be a symbolic link.")
    try:
        repository_root = repository_candidate.resolve(strict=True)
    except OSError as exc:
        raise RepositoryPathError("The repository directory could not be resolved.") from exc
    if not repository_root.is_dir():
        raise RepositoryPathError("The repository path must be a directory.")

    maximum_size = (
        get_max_file_size_bytes()
        if max_file_size_bytes is None
        else max_file_size_bytes
    )
    if not isinstance(maximum_size, int) or isinstance(maximum_size, bool) or maximum_size <= 0:
        raise FileDiscoveryConfigurationError(
            "max_file_size_bytes must be a positive integer."
        )

    discovered_files: list[RepositoryFile] = []
    for current_directory, directory_names, file_names in os.walk(
        repository_root, topdown=True, followlinks=False
    ):
        current_path = Path(current_directory)
        if not _is_within_repository(current_path.resolve(), repository_root):
            directory_names.clear()
            continue

        directory_names[:] = sorted(
            directory_name
            for directory_name in directory_names
            if directory_name not in _EXCLUDED_DIRECTORIES
            and not (current_path / directory_name).is_symlink()
            and _is_within_repository(
                (current_path / directory_name).resolve(), repository_root
            )
        )
        for filename in sorted(file_names):
            file_path = current_path / filename
            if file_path.is_symlink() or not file_path.is_file():
                continue
            resolved_file_path = file_path.resolve()
            if not _is_within_repository(resolved_file_path, repository_root):
                continue

            relative_path = resolved_file_path.relative_to(repository_root)
            if _is_excluded_file(relative_path):
                continue
            try:
                size_bytes = resolved_file_path.stat().st_size
            except OSError:
                continue
            if size_bytes > maximum_size or _is_binary_file(resolved_file_path):
                continue

            classification = _classify_file(relative_path)
            if classification is None:
                continue
            file_category, language = classification
            discovered_files.append(
                RepositoryFile(
                    file_path=relative_path.as_posix(),
                    language=language,
                    file_category=file_category,
                    size_bytes=size_bytes,
                )
            )
    return sorted(discovered_files, key=lambda file: file.file_path)
