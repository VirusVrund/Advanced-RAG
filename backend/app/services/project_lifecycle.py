"""Cross-worker exclusion for operations that span multiple transactions."""

from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from uuid import UUID

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from app.core.database import engine

# A dedicated physical session owns the lock until disconnect. It cannot return
# a locked connection to the application pool or hold an inference transaction.
_locks = create_engine(engine.url, poolclass=NullPool, isolation_level="AUTOCOMMIT")


class ProjectBusyError(RuntimeError):
    """The project is being deleted or an incompatible operation is active."""


@contextmanager
def project_activity(user_id: UUID, project_id: UUID, *, deleting: bool = False, update: bool = False, wait: bool = False):
    function = "pg_advisory_lock" if wait else "pg_try_advisory_lock"
    if not (deleting or update):
        function += "_shared"
    namespace = "update" if update else "project"
    with _locks.connect() as connection:
        acquired = connection.scalar(
            text(f"SELECT {function}(hashtextextended(:scope, 0))"),
            {"scope": f"devcontext/{namespace}/{user_id}/{project_id}"},
        )
        if not wait and not acquired:
            raise ProjectBusyError("Another project operation is active. Retry later.")
        yield


_read_scope = ContextVar("project_read_scope", default=None)


@contextmanager
def pinned_revision(user_id, project_id):
    scope = (user_id, project_id)
    if _read_scope.get() == scope:
        yield
        return
    with project_activity(user_id, project_id):
        token = _read_scope.set(scope)
        try:
            yield
        finally:
            _read_scope.reset(token)


def revision_reader(function):
    """Pin the outermost synchronous retrieval call, including all nested searches."""
    @wraps(function)
    def read(*args, user_id, project_id, **kwargs):
        with pinned_revision(user_id, project_id):
            return function(*args, user_id=user_id, project_id=project_id, **kwargs)
    return read
