from dataclasses import dataclass

@dataclass
class Document:
    source: str
    # Page number (PDF), sheet position (XLSX) or None (DOCX has no pages).
    page: int | None
    text: str

# Repr a passage extracted from a particular version
@dataclass
class Chunk:
    chunk_id: str
    source: str
    page: int | None
    text: str
    
# Repr the logical Identity
@dataclass
class SourceDocument:
    document_id: str
    source: str
    content_hash: str
    
# Descriptive metadata stored once per source document. Every field is
# required: nothing about a document's type, approval or ownership is assumed.
@dataclass(frozen=True, kw_only=True)
class DocumentMetadata:
    title: str
    source_type: str
    collection: str | None
    approved: bool
    project_id: str | None
    user_id: str | None
    # Ownership notice as stated by the source, or None if it states none.
    attribution: str | None
    # The source's stated terms, kept distinct from the project's basis for use.
    usage_conditions: str | None


# Repr the version of the source and links it to it;s stable identity
@dataclass
class DocumentVersion:
    version_id: str
    document_id: str
    content_hash: str
    version_number: int
    
@dataclass(frozen=True)
class ChunkingConfig:
    chunk_size: int = 300
    overlap: int = 50
    algorithm_version: str = "v1"
    
@dataclass
class SourceFile:
    source: str
    sha256: str