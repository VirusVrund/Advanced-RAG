"""Conservative cleanup for extracted documentation content.

This module operates only on extracted text units. It does not read source
files, persist data, create chunks, or depend on an application framework.
"""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from app.ingestion.documents.extractor import ExtractedContent

_REPLACEMENT_CHARACTER = "\ufffd"
_MAX_CONSECUTIVE_BLANK_LINES = 2


@dataclass(frozen=True)
class UnicodeReplacementCharacterReport:
    """Records replacement characters found without attempting to repair them."""

    file_path: str
    page_number: int | None
    count: int


@dataclass(frozen=True)
class PreprocessingResult:
    """Contains cleaned content and non-destructive extraction-quality reports."""

    content_units: tuple[ExtractedContent, ...]
    replacement_character_reports: tuple[UnicodeReplacementCharacterReport, ...]


def _is_current_page_label(line: str, page_number: int | None) -> bool:
    """Match only a standalone label that explicitly names the current page."""
    if page_number is None:
        return False
    pattern = rf"page\s*(?::|-)?\s*{re.escape(str(page_number))}"
    return re.fullmatch(pattern, line.strip(), flags=re.IGNORECASE) is not None


def _limit_blank_lines(lines: list[str]) -> list[str]:
    """Keep paragraph separation while collapsing unusually large blank runs."""
    normalized_lines: list[str] = []
    consecutive_blank_lines = 0
    for line in lines:
        if line:
            consecutive_blank_lines = 0
            normalized_lines.append(line)
            continue
        consecutive_blank_lines += 1
        if consecutive_blank_lines <= _MAX_CONSECUTIVE_BLANK_LINES:
            normalized_lines.append(line)
    return normalized_lines


def _clean_text(text: str, page_number: int | None) -> str:
    """Apply formatting-safe normalization without merging meaningful lines."""
    normalized_text = unicodedata.normalize("NFC", text)
    normalized_text = normalized_text.replace("\r\n", "\n").replace(
        "\r", "\n"
    )
    normalized_text = normalized_text.replace("\x00", "")
    lines = [line.rstrip(" \t") for line in normalized_text.split("\n")]
    lines = [
        line for line in lines if not _is_current_page_label(line, page_number)
    ]
    return "\n".join(_limit_blank_lines(lines)).rstrip("\n")


def preprocess_extracted_content(
    content_units: Sequence[ExtractedContent],
) -> PreprocessingResult:
    """Return cleaned copies of extract units and report replacement characters.

    Empty units are discarded after cleanup. Source paths and page numbers are
    copied unchanged into every retained unit and quality report.
    """
    preprocessed_units: list[ExtractedContent] = []
    replacement_reports: list[UnicodeReplacementCharacterReport] = []

    for content_unit in content_units:
        replacement_count = content_unit.text.count(_REPLACEMENT_CHARACTER)
        if replacement_count:
            replacement_reports.append(
                UnicodeReplacementCharacterReport(
                    file_path=content_unit.file_path,
                    page_number=content_unit.page_number,
                    count=replacement_count,
                )
            )

        cleaned_text = _clean_text(
            content_unit.text, content_unit.page_number
        )
        if not cleaned_text.strip():
            continue
        preprocessed_units.append(
            ExtractedContent(
                text=cleaned_text,
                file_path=content_unit.file_path,
                page_number=content_unit.page_number,
            )
        )

    return PreprocessingResult(
        content_units=tuple(preprocessed_units),
        replacement_character_reports=tuple(replacement_reports),
    )
