from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.security import (
    create_access_token,
    hash_password,
    verify_password,
)
from app.models.user import User
from app.schemas.user import UserCreate, UserLogin


class EmailAlreadyRegisteredError(ValueError):
    """Raised when a registration email is already in use."""


class AuthenticationError(ValueError):
    """Raised when login credentials are invalid."""


def register_user(db: Session, user_data: UserCreate) -> User:
    email = str(user_data.email)
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None:
        raise EmailAlreadyRegisteredError("Email is already registered.")

    user = User(
        username=user_data.username,
        email=email,
        password_hash=hash_password(user_data.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def login_user(db: Session, user_data: UserLogin) -> dict[str, str]:
    email = str(user_data.email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(
        user_data.password, user.password_hash
    ):
        raise AuthenticationError("Invalid email or password.")

    access_token = create_access_token({"sub": str(user.id)})
    return {"access_token": access_token, "token_type": "bearer"}
