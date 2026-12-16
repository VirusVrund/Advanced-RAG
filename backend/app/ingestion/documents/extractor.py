"""Extract text units from supported documentation sources.

This module deliberately has no FastAPI, database, or embedding dependency.  A
caller resolves a managed source file first, then supplies that path here.
"""

from dataclasses import dataclass
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PdfReadError


@dataclass(frozen=True)
class ExtractedContent:
    """One text unit that can later be chunked and indexed."""

    text: str
    file_path: str
    page_number: int | None = None


class DocumentExtractionError(ValueError):
    """Base error for document sources that cannot be extracted."""


class DocumentNotFoundError(DocumentExtractionError):
    """Raised when the supplied document file does not exist."""


class UnsupportedDocumentTypeError(DocumentExtractionError):
    """Raised for document types that this extractor does not support."""


class CorruptDocumentError(DocumentExtractionError):
    """Raised when a PDF cannot be read as a valid document."""


class EncryptedDocumentError(DocumentExtractionError):
    """Raised when a password-protected PDF cannot be extracted."""


class NoExtractableTextError(DocumentExtractionError):
    """Raised when a supported document contains no extractable text."""


class SourcePathError(DocumentExtractionError):
    """Raised when a document is not located under its declared source root."""


def _get_source_relative_path(document_path: Path, source_root: Path) -> str:
    """Return a portable source-relative identifier without exposing disk paths."""
    try:
        return document_path.relative_to(source_root).as_posix()
    except ValueError as exc:
        raise SourcePathError(
            "The document must be located within the declared source root."
        ) from exc


def _extract_text_file(
    document_path: Path, relative_path: str
) -> list[ExtractedContent]:
    try:
        text = document_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise CorruptDocumentError("The text document is not valid UTF-8.") from exc
    except OSError as exc:
        raise DocumentExtractionError("The text document could not be read.") from exc

    if not text.strip():
        raise NoExtractableTextError("The document contains no extractable text.")
    return [ExtractedContent(text=text, file_path=relative_path)]


def _extract_pdf_file(
    document_path: Path, relative_path: str
) -> list[ExtractedContent]:
    try:
        reader = PdfReader(document_path)
        if reader.is_encrypted:
            raise EncryptedDocumentError(
                "Encrypted PDF documents are not supported."
            )

        extracted_content: list[ExtractedContent] = []
        for page_number, page in enumerate(reader.pages, start=1):
            text = page.extract_text()
            if text and text.strip():
                extracted_content.append(
                    ExtractedContent(
                        text=text,
                        file_path=relative_path,
                        page_number=page_number,
                    )
                )
    except EncryptedDocumentError:
        raise
    except (PdfReadError, OSError, ValueError) as exc:
        raise CorruptDocumentError("The PDF document could not be read.") from exc
    except Exception as exc:
        # pypdf can surface page-level parsing failures from malformed PDFs as
        # lower-level exceptions. Convert them to the public extraction error.
        raise CorruptDocumentError("The PDF document could not be read.") from exc

    if not extracted_content:
        raise NoExtractableTextError("The document contains no extractable text.")
    return extracted_content


def extract_document(
    document_path: Path,
    *,
    source_root: Path | None = None,
) -> list[ExtractedContent]:
    """Extract PDF pages or a UTF-8 text file into source-relative text units.

    PDF page numbers retain their original one-based numbering even when empty
    pages are omitted. A text file produces one unit with ``page_number=None``.
    """
    resolved_document_path = Path(document_path).resolve()
    if not resolved_document_path.is_file():
        raise DocumentNotFoundError("The document file could not be found.")

    resolved_source_root = (
        Path(source_root).resolve()
        if source_root is not None
        else resolved_document_path.parent
    )
    relative_path = _get_source_relative_path(
        resolved_document_path, resolved_source_root
    )
    extension = resolved_document_path.suffix.lower()

    if extension == ".txt":
        return _extract_text_file(resolved_document_path, relative_path)
    if extension == ".pdf":
        return _extract_pdf_file(resolved_document_path, relative_path)
    raise UnsupportedDocumentTypeError(
        "Only PDF and UTF-8 plain text documents are supported."
    )
