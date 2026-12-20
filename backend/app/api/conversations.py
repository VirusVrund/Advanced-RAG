import logging
from typing import Annotated, NoReturn
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import get_current_user
from app.core.database import get_db
from app.embeddings.embedding_service import EmbeddingInputTooLongError
from app.embeddings.vector_store import VectorStoreError
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user import User
from app.retrieval.dense_retriever import ProjectNotReadyError
from app.retrieval.reranker import RerankerInputTooLongError
from app.schemas.conversation import (
    BranchCreate,
    ConversationCreate,
    ConversationResponse,
    ConversationUpdate,
)
from app.schemas.message import ChatRequest, MessageResponse
from app.services.chat_service import ChatResponse, InvalidFileScopeError, process_chat_message
from app.services.project_lifecycle import ProjectBusyError
from app.services.conversation_service import (
    ConversationBranchNotAllowedError,
    ConversationNotFoundError,
    ParentMessageNotFoundError,
    create_branch,
    create_conversation,
    delete_conversation,
    get_conversation,
    get_conversation_branches,
    get_project_conversations,
    update_conversation,
)
from app.services.message_service import (
    InvalidMessageError,
    MessageNotFoundError,
    get_conversation_messages,
    get_message,
)
from app.services.project_service import ProjectNotFoundError

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/projects/{project_id}/conversations",
    tags=["conversations"],
)


def _raise_database_error(operation: str) -> NoReturn:
    logger.exception("Database error during conversation %s.", operation)
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Conversation operation could not be completed.",
    ) from None


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_main_conversation(
    project_id: UUID,
    conversation_data: ConversationCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Conversation:
    try:
        return create_conversation(
            db, current_user.id, project_id, conversation_data
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("creation")


@router.get("", response_model=list[ConversationResponse])
def list_main_conversations(
    project_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[Conversation]:
    try:
        return get_project_conversations(db, current_user.id, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("listing")


@router.get(
    "/{conversation_id}",
    response_model=ConversationResponse,
)
def read_conversation(
    project_id: UUID,
    conversation_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Conversation:
    try:
        return get_conversation(
            db, current_user.id, project_id, conversation_id
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("retrieval")


@router.patch(
    "/{conversation_id}",
    response_model=ConversationResponse,
)
def edit_conversation(
    project_id: UUID,
    conversation_id: UUID,
    conversation_data: ConversationUpdate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Conversation:
    try:
        return update_conversation(
            db,
            current_user.id,
            project_id,
            conversation_id,
            conversation_data,
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("update")


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def remove_conversation(
    project_id: UUID,
    conversation_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    try:
        delete_conversation(
            db, current_user.id, project_id, conversation_id
        )
    except ProjectNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("deletion")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{conversation_id}/branches",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_conversation_branch(
    project_id: UUID,
    conversation_id: UUID,
    branch_data: BranchCreate,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Conversation:
    try:
        return create_branch(
            db,
            current_user.id,
            project_id,
            conversation_id,
            branch_data,
        )
    except (ProjectNotFoundError, ConversationNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ParentMessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Parent message not found in the conversation.",
        ) from exc
    except ConversationBranchNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("branch creation")


@router.get(
    "/{conversation_id}/branches",
    response_model=list[ConversationResponse],
)
def list_conversation_branches(
    project_id: UUID,
    conversation_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[Conversation]:
    try:
        return get_conversation_branches(
            db, current_user.id, project_id, conversation_id
        )
    except (ProjectNotFoundError, ConversationNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except ConversationBranchNotAllowedError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("branch listing")


@router.post("/{conversation_id}/chat", response_model=ChatResponse)
def chat(
    project_id: UUID,
    conversation_id: UUID,
    chat_request: ChatRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> ChatResponse:
    """Send a question and return the saved conversation turn."""
    try:
        # Authentication uses this session. Capture the ID before rollback expires the user.
        user_id = current_user.id
        db.rollback()
        return process_chat_message(
            db, user_id, project_id, conversation_id, chat_request.question,
            file_path=chat_request.file_path,
        )
    except (ProjectNotFoundError, ConversationNotFoundError, MessageNotFoundError):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from None
    except ProjectNotReadyError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Project is not ready for chat.",
        ) from None
    except InvalidFileScopeError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    except ProjectBusyError:
        raise
    except VectorStoreError:
        logger.error("Chat vector store operation failed.")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Project index is unavailable.") from None
    except (InvalidMessageError, ConversationBranchNotAllowedError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Chat request could not be processed for this conversation.",
        ) from None
    except (EmbeddingInputTooLongError, RerankerInputTooLongError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Chat input exceeds the supported length.",
        ) from None
    except Exception as exc:
        logger.error("Chat operation failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Chat operation could not be completed.",
        ) from None


@router.get(
    "/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
def list_conversation_messages(
    project_id: UUID,
    conversation_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> list[Message]:
    try:
        return get_conversation_messages(
            db, current_user.id, project_id, conversation_id
        )
    except (ProjectNotFoundError, ConversationNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("message listing")


@router.get(
    "/{conversation_id}/messages/{message_id}",
    response_model=MessageResponse,
)
def read_conversation_message(
    project_id: UUID,
    conversation_id: UUID,
    message_id: UUID,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> Message:
    try:
        return get_message(
            db,
            current_user.id,
            project_id,
            conversation_id,
            message_id,
        )
    except (ProjectNotFoundError, ConversationNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found.",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found.",
        ) from exc
    except SQLAlchemyError:
        _raise_database_error("message retrieval")
