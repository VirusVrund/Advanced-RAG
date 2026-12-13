#this file is for connecting our backend with the postgress
import os
from collections.abc import Generator
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[2]
load_dotenv(_BACKEND_DIR / ".env")

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL or not DATABASE_URL.strip():
    raise RuntimeError(
        "DATABASE_URL is not set. Add it to backend/.env or the environment."
    )

engine = create_engine(DATABASE_URL) #to connect with the database
SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)


class Base(DeclarativeBase): #parent class for all orm modules
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal() #create a session for db operations
    try:
        yield db
    finally:
        db.close()
