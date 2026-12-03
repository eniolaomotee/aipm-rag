import hashlib
from pathlib import Path
from uuid import uuid4

from aipm_rag.models import DocumentVersion, SourceFile


def calculate_file_hash(file_path: str) -> str:
    sha256 = hashlib.sha256()
    
    with Path(file_path).open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            sha256.update(block)
    return sha256.hexdigest()

def identify_file(file_path: str) -> SourceFile:
    file_hash = calculate_file_hash(file_path)
    new_file = SourceFile(source=file_path, sha256=file_hash)
    return new_file

def find_existing_version(versions: list[DocumentVersion], document_id: str, content_hash: str) -> DocumentVersion | None:
    for version in versions:
        if (version.document_id == document_id and version.content_hash == content_hash):
            return version
    return None
    
def create_document_version(document_id: str, content_hash: str, existing_versions: list[DocumentVersion], ) -> DocumentVersion:
    document_version = [version for version in existing_versions if version.document_id == document_id]
    
    next_version_number = max((version.version_number for version in document_version), default=0,) + 1
    
    return DocumentVersion(
        version_id=str(uuid4()),
        document_id=document_id,
        content_hash=content_hash,
        version_number=next_version_number,
    )
    
def get_or_create_document_version(document_id: str,file_path: str,existing_versions: list[DocumentVersion],) -> tuple[DocumentVersion, bool]:
    source_file = identify_file(file_path)
    
    existing_version = find_existing_version(existing_versions, document_id,content_hash=source_file.sha256)
    
    if existing_version is not None:
        return existing_version, False
    
    new_version = create_document_version(
        document_id=document_id,
        content_hash=source_file.sha256,
        existing_versions=existing_versions,
    )
    
    return new_version,True