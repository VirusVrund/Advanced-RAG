"""Fingerprint the local repository-to-chunk implementation for exact reuse."""
import hashlib
from functools import lru_cache
from importlib.metadata import version
from pathlib import Path


@lru_cache(maxsize=1)
def repository_profile() -> str:
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for module in ("code/file_discovery.py", "code/parser.py", "code/chunker.py",
                   "code/text_chunker.py", "documents/chunker.py", "../embeddings/embedding_service.py"):
        digest.update((root / module).read_bytes())
    for package in ("tree-sitter", "tree-sitter-python", "tree-sitter-javascript",
                    "tree-sitter-typescript", "langchain-text-splitters", "sentence-transformers", "transformers"):
        digest.update(f"{package}={version(package)}\n".encode())
    return digest.hexdigest()
