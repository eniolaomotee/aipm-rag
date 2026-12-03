from dataclasses import dataclass

@dataclass
class Document:
    source: str
    page: int
    text: str

# Repr a passage extracted from a particular version
@dataclass
class Chunk:
    chunk_id: str
    source: str
    page: int
    text: str
    
# Repr the logical Identity
@dataclass
class SourceDocument:
    document_id: str
    source: str
    content_hash: str
    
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