import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import jwt
from dotenv import load_dotenv
from pwdlib import PasswordHash
from pwdlib.exceptions import PwdlibError
from pwdlib.hashers.argon2 import Argon2Hasher

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")

_PASSWORD_HASHER = PasswordHash((Argon2Hasher(),))
_JWT_ALGORITHM = "HS256"


def _get_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET_KEY")
    if not secret or not secret.strip():
        raise RuntimeError(
            "JWT_SECRET_KEY is not set. Add it to backend/.env or the environment."
        )
    if len(secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be at least 32 bytes long.")
    return secret


def _get_token_expiration() -> timedelta:
    value = os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES")
    if not value:
        raise RuntimeError(
            "ACCESS_TOKEN_EXPIRE_MINUTES is not set. Add it to backend/.env "
            "or the environment."
        )
    try:
        minutes = int(value)
    except ValueError as exc:
        raise RuntimeError(
            "ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer."
        ) from exc
    if minutes <= 0:
        raise RuntimeError(
            "ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer."
        )
    return timedelta(minutes=minutes)


def hash_password(password: str) -> str:
    return _PASSWORD_HASHER.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(plain_password, hashed_password)
    except PwdlibError:
        return False


def create_access_token(
    data: dict[str, Any], expires_delta: timedelta | None = None
) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta if expires_delta is not None else _get_token_expiration()
    )
    to_encode["exp"] = expire
    return jwt.encode(to_encode, _get_jwt_secret(), algorithm=_JWT_ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(
        token,
        _get_jwt_secret(),
        algorithms=[_JWT_ALGORITHM],
        options={"require": ["exp"]},
    )
