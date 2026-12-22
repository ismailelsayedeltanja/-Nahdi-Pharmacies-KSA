"""Arabic/English-aware recursive document chunker and multi-format file loader."""
## Embeddings
import csv
import io
import json
import re
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from pypdf import PdfReader


@dataclass
class DocumentChunk:
    """A single indexed text chunk with structured metadata."""

    chunk_id: str
    title: str
    content: str
    category: str
    language: str
    metadata: dict[str, Any] = field(default_factory=dict)


def split_text_into_semantic_chunks(
    text: str,
    *,
    chunk_size: int = 650,
    chunk_overlap: int = 100,
) -> list[str]:
    """Split Arabic or English text cleanly along paragraph and sentence boundaries."""
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]

    # Split first by paragraphs, then by Arabic/English sentence punctuation
    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current_buffer = ""

    for paragraph in paragraphs:
        if len(current_buffer) + len(paragraph) + 2 <= chunk_size:
            current_buffer = f"{current_buffer}\n\n{paragraph}".strip()
            continue

        if current_buffer:
            chunks.append(current_buffer)
            overlap_tail = current_buffer[-chunk_overlap:] if chunk_overlap > 0 else ""
            current_buffer = f"{overlap_tail}\n{paragraph}".strip()
        else:
            current_buffer = paragraph

        # Hard-split oversized single paragraphs on sentence boundaries
        while len(current_buffer) > chunk_size:
            split_idx = _find_best_split_index(current_buffer, chunk_size)
            piece = current_buffer[:split_idx].strip()
            if piece:
                chunks.append(piece)
            start_next = max(0, split_idx - chunk_overlap)
            current_buffer = current_buffer[start_next:].strip()
            if split_idx == 0:
                break

    if current_buffer:
        chunks.append(current_buffer)
    return chunks


def _find_best_split_index(text: str, max_len: int) -> int:
    """Locate the nearest Arabic/English sentence boundary before max_len."""
    window = text[:max_len]
    for sep in ("\n", ".", "。", "؟", "!", "؛", "،", " "):
        idx = window.rfind(sep)
        if idx >= int(max_len * 0.5):
            return idx + 1
    return max_len


def build_chunks_from_document(
    *,
    title: str,
    content: str,
    category: str = "general",
    language: str = "ar",
    metadata: dict[str, Any] | None = None,
    chunk_size: int = 650,
    chunk_overlap: int = 100,
) -> list[DocumentChunk]:
    """Convert a single document into enriched DocumentChunk objects."""
    pieces = split_text_into_semantic_chunks(
        content, chunk_size=chunk_size, chunk_overlap=chunk_overlap
    )
    base_meta = dict(metadata or {})
    return [
        DocumentChunk(
            chunk_id=str(uuid4()),
            title=title,
            content=f"{title}\n{piece}" if title and not piece.startswith(title) else piece,
            category=category,
            language=language,
            metadata={**base_meta, "chunk_index": idx, "total_chunks": len(pieces)},
        )
        for idx, piece in enumerate(pieces)
    ]


def parse_uploaded_file_to_chunks(
    filename: str,
    raw_bytes: bytes,
    category: str = "general",
    language: str = "ar",
) -> list[DocumentChunk]:
    """Extract text from PDF, DOCX, JSON, CSV, TXT, or Markdown uploads and chunk them."""
    lower_name = filename.lower()

    if lower_name.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(raw_bytes))
        extracted = "\n\n".join((page.extract_text() or "") for page in reader.pages)
        return build_chunks_from_document(
            title=filename, content=extracted, category=category, language=language
        )

    if lower_name.endswith(".docx"):
        from docx import Document

        doc = Document(io.BytesIO(raw_bytes))
        extracted = "\n\n".join(p.text for p in doc.paragraphs if p.text.strip())
        return build_chunks_from_document(
            title=filename, content=extracted, category=category, language=language
        )

    if lower_name.endswith(".json"):
        payload = json.loads(raw_bytes.decode("utf-8"))
        items = payload if isinstance(payload, list) else [payload]
        all_chunks: list[DocumentChunk] = []
        for idx, item in enumerate(items):
            if isinstance(item, dict):
                all_chunks.extend(
                    build_chunks_from_document(
                        title=str(item.get("title", f"{filename} #{idx + 1}")),
                        content=str(item.get("content", json.dumps(item, ensure_ascii=False))),
                        category=str(item.get("category", category)),
                        language=str(item.get("language", language)),
                        metadata=item.get("metadata", {}),
                    )
                )
        return all_chunks

    if lower_name.endswith(".csv"):
        text_stream = io.StringIO(raw_bytes.decode("utf-8-sig"))
        rows = list(csv.DictReader(text_stream))
        all_chunks = []
        for idx, row in enumerate(rows):
            content = " | ".join(f"{k}: {v}" for k, v in row.items() if v)
            all_chunks.extend(
                build_chunks_from_document(
                    title=str(row.get("title") or row.get("name") or f"{filename} Row {idx + 1}"),
                    content=content,
                    category=str(row.get("category") or category),
                    language=str(row.get("language") or language),
                )
            )
        return all_chunks

    # Plain text / Markdown fallback
    decoded = raw_bytes.decode("utf-8", errors="ignore")
    return build_chunks_from_document(
        title=filename, content=decoded, category=category, language=language
    )
