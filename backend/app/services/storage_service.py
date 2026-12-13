import os
import shutil
import tempfile
from pathlib import Path
from typing import NamedTuple
from uuid import UUID
from uuid import uuid4

from dotenv import load_dotenv

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_PROJECT_ROOT = _BACKEND_DIR.parent
load_dotenv(_BACKEND_DIR / ".env")


class StoragePathError(ValueError):
    """Raised when a storage identifier or filename is unsafe."""


class StoredFileNotFoundError(FileNotFoundError):
    """Raised when a requested stored file does not exist."""


class ProjectStorageMove(NamedTuple):
    """Records a reversible move of a project's storage directory."""

    original_path: Path
    temporary_path: Path


def get_storage_root() -> Path:
    """Resolve the configured storage root, defaulting to the project storage directory."""
    configured_root = os.getenv("STORAGE_ROOT")
    root = (
        Path(configured_root).expanduser()
        if configured_root
        else _PROJECT_ROOT / "storage"
    )
    if not root.is_absolute():
        root = _BACKEND_DIR / root
    return root.resolve()


def _validate_identifiers(user_id: UUID, project_id: UUID) -> None:
    """Reject identifiers that are not UUID objects before using them as path components."""
    if not isinstance(user_id, UUID) or not isinstance(project_id, UUID):
        raise StoragePathError("User and project identifiers must be UUID values.")


def _validate_filename(filename: str) -> None:
    """Require a single filename component with no platform-specific path separators."""
    if (
        not filename
        or filename in {".", ".."}
        or "\x00" in filename
        or "/" in filename
        or "\\" in filename
        or ":" in filename
        or Path(filename).is_absolute()
        or Path(filename).name != filename
    ):
        raise StoragePathError("A filename must be a single safe path component.")


def _is_within_root(path: Path, root: Path) -> bool:
    """Check that a resolved path is equal to or nested beneath the storage root."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _ensure_project_directory(
    user_id: UUID, project_id: UUID, *, create: bool
) -> Path | None:
    """Resolve a project directory while rejecting symlinked storage components."""
    _validate_identifiers(user_id, project_id)
    root = get_storage_root()

    if create:
        root.mkdir(parents=True, exist_ok=True)
    elif not root.exists():
        return None

    root = root.resolve()
    if not root.is_dir():
        raise StoragePathError("The configured storage root is not a directory.")

    directory = root
    for component in (str(user_id), str(project_id)):
        directory = directory / component
        if directory.is_symlink():
            raise StoragePathError("Storage directories must not be symbolic links.")
        if not directory.exists():
            if not create:
                return None
            directory.mkdir()
        if not directory.is_dir():
            raise StoragePathError("A storage path component is not a directory.")
        resolved_directory = directory.resolve()
        if not _is_within_root(resolved_directory, root):
            raise StoragePathError(
                "A storage directory resolves outside the storage root."
            )
        directory = resolved_directory

    return directory


def create_project_storage_directory(user_id: UUID, project_id: UUID) -> Path:
    """Create and return the isolated storage directory for a user's project."""
    directory = _ensure_project_directory(user_id, project_id, create=True)
    if directory is None:
        raise StoragePathError("Could not create the project storage directory.")
    return directory


def save_project_file(
    user_id: UUID, project_id: UUID, filename: str, content: bytes
) -> Path:
    """Save bytes under a safe filename in the user's project directory."""
    _validate_filename(filename)
    if not isinstance(content, bytes):
        raise TypeError("File content must be bytes.")

    directory = create_project_storage_directory(user_id, project_id)
    destination = directory / filename
    if destination.is_symlink():
        raise StoragePathError("Stored files must not be symbolic links.")

    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".upload-", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
        os.replace(temporary_path, destination)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()

    return destination


def get_project_file_path(user_id: UUID, project_id: UUID, filename: str) -> Path:
    """Return an existing regular file path without resolving symlinks outside the project."""
    _validate_filename(filename)
    directory = _ensure_project_directory(user_id, project_id, create=False)
    if directory is None:
        raise StoredFileNotFoundError("Stored file was not found.")

    file_path = directory / filename
    if file_path.is_symlink():
        raise StoragePathError("Stored files must not be symbolic links.")
    if not file_path.is_file():
        raise StoredFileNotFoundError("Stored file was not found.")
    resolved_file = file_path.resolve()
    root = get_storage_root().resolve()
    if not _is_within_root(resolved_file, root):
        raise StoragePathError("Stored file resolves outside the storage root.")
    return resolved_file


def delete_project_file(user_id: UUID, project_id: UUID, filename: str) -> None:
    """Delete one regular file from project storage after validating its path and symlinks."""
    get_project_file_path(user_id, project_id, filename).unlink()


def list_project_files(user_id: UUID, project_id: UUID) -> list[Path]:
    """List regular files in a project directory without traversing symbolic links."""
    directory = _ensure_project_directory(user_id, project_id, create=False)
    if directory is None:
        return []

    files: list[Path] = []
    for current_root, directory_names, file_names in os.walk(
        directory, followlinks=False
    ):
        current_path = Path(current_root)
        directory_names[:] = [
            name
            for name in directory_names
            if not (current_path / name).is_symlink()
        ]
        for name in file_names:
            file_path = current_path / name
            if file_path.is_symlink() or not file_path.is_file():
                continue
            resolved_file = file_path.resolve()
            if _is_within_root(resolved_file, directory):
                files.append(resolved_file)
    return sorted(files)


def delete_project_storage(user_id: UUID, project_id: UUID) -> None:
    """Delete the project storage directory without following contained symlinks."""
    directory = _ensure_project_directory(user_id, project_id, create=False)
    if directory is None:
        return
    shutil.rmtree(directory)


def move_project_storage_to_temporary(
    user_id: UUID, project_id: UUID
) -> ProjectStorageMove | None:
    """Atomically move existing project storage aside so deletion can be rolled back."""
    directory = _ensure_project_directory(user_id, project_id, create=False)
    if directory is None:
        return None

    root = get_storage_root()
    user_directory = directory.parent
    if not _is_within_root(user_directory, root):
        raise StoragePathError("The user storage directory is outside storage root.")
    if user_directory.is_symlink():
        raise StoragePathError("The user storage directory must not be a symbolic link.")

    temporary_directory = user_directory / (
        f".deleting-{project_id}-{uuid4().hex}"
    )
    os.replace(directory, temporary_directory)
    return ProjectStorageMove(directory, temporary_directory)


def restore_project_storage(move: ProjectStorageMove) -> None:
    """Restore project storage previously moved aside for a failed deletion."""
    root = get_storage_root()
    original_path = move.original_path
    temporary_path = move.temporary_path
    if (
        not _is_within_root(original_path, root)
        or not _is_within_root(temporary_path, root)
        or original_path.parent != temporary_path.parent
        or not temporary_path.name.startswith(
            f".deleting-{original_path.name}-"
        )
    ):
        raise StoragePathError("The temporary project storage move is invalid.")
    if temporary_path.is_symlink():
        raise StoragePathError("The temporary storage path must not be a symbolic link.")
    if not _is_within_root(temporary_path.resolve(), root):
        raise StoragePathError("The temporary project storage path is outside storage root.")
    if not temporary_path.exists():
        return
    if original_path.exists() or original_path.is_symlink():
        raise FileExistsError("The original project storage path already exists.")
    os.replace(temporary_path, original_path)


def permanently_delete_moved_project_storage(move: ProjectStorageMove) -> None:
    """Permanently remove project storage after the database deletion commits."""
    root = get_storage_root()
    temporary_path = move.temporary_path
    if not _is_within_root(temporary_path, root):
        raise StoragePathError("The temporary project storage path is invalid.")
    if temporary_path.is_symlink():
        raise StoragePathError("The temporary storage path must not be a symbolic link.")
    if temporary_path.exists():
        shutil.rmtree(temporary_path)
