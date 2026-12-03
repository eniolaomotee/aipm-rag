from aipm_rag.identity import calculate_file_hash, identify_file, find_existing_version, create_document_version, get_or_create_document_version
from aipm_rag.models import DocumentVersion

def test_same_file_produces_same_hash(tmp_path):
    file_path = tmp_path / "guide.pdf"
    file_path.write_bytes(b"Example PDF content")
    
    first_hash = calculate_file_hash(str(file_path))
    second_hash = calculate_file_hash(str(file_path))
    
    assert first_hash == second_hash
    
def test_changed_file_content_produces_different_hash(tmp_path):
    file_path = tmp_path / "guide.pdf"
    file_path.write_bytes(b"Original content")
    
    original_hash = calculate_file_hash(str(file_path))
    
    file_path.write_bytes(b"Revisied content")
    
    revised_hash = calculate_file_hash(str(file_path))
    
    assert original_hash != revised_hash
    
    
def test_identify_file_returns_source_file(tmp_path):
    file_path = tmp_path / "guide.pdf"
    file_path.write_bytes(b"Original content")
        
    id_file = identify_file(str(file_path))
    
    assert id_file.source == str(file_path)
    assert id_file.sha256 == calculate_file_hash(str(file_path))
    
    
def test_find_existing_version_returns_matching_version():
    existing = DocumentVersion(
        version_id="version-001",
        document_id="doc-001",
        content_hash="abc123",
        version_number=1,
    )
    
    result =  find_existing_version(
        versions=[existing],
        document_id=existing.document_id,
        content_hash=existing.content_hash,
    )
    
    assert result == existing
    
def test_find_existing_version_returns_none_for_new_content():
    existing = DocumentVersion(
        version_id="version-001",
        document_id="doc-001",
        content_hash="abc123",
        version_number=1,
    )
    
    result = find_existing_version(versions=[existing],
        document_id="doc-001",
        content_hash="xyz789",
    )
    
    assert result is None
    
def test_find_existing_version_does_not_match_another_document():
    existing = DocumentVersion(
        version_id="version-001",
        document_id="doc-001",
        content_hash="abc123",
        version_number=1,
    )
    
    result = find_existing_version(
        versions=[existing],
        document_id="doc-002",
        content_hash="abc123",
    )
    
    assert result is None
    
def test_create_first_document_version():
    version = create_document_version(
        document_id="doc-001",
        content_hash="abc123",
        existing_versions=[],
    )
    
    assert version.document_id == "doc-001"
    assert version.content_hash == "abc123"
    assert version.version_number == 1
    assert version.version_id
    
def test_create_next_document_version():
    existing = [
        DocumentVersion(
            version_id="version-001",
            document_id="doc-001",
            content_hash="abc123",
            version_number=1
        ),
        DocumentVersion(
            version_id="version-002",
            document_id="doc-001",
            content_hash="xyz789",
            version_number=2,
        ),
        DocumentVersion(
            version_id="other-document-version-001",
            document_id="doc-002",
            content_hash="xyz789",
            version_number=1,
        ),
    ]
    
    version = create_document_version(
        document_id="doc-001",
        content_hash="new789",
        existing_versions=existing,
    )
    
    assert version.document_id == "doc-001"
    assert version.content_hash == "new789"
    assert version.version_number == 3
    

def test_get_or_create_resuses_existing_version(tmp_path):
    file_path = tmp_path / "guide.pdf"
    file_path.write_bytes(b"Original content")
    
    content_hash = calculate_file_hash(str(file_path))
    
    existing = DocumentVersion(
        version_id="version-001",
        document_id="doc-001",
        content_hash=content_hash,
        version_number=1,
    )
    
    version, created = get_or_create_document_version(
        document_id="doc-001",
        file_path=str(file_path),
        existing_versions=[existing],
    )
    
    assert version == existing
    assert created is False
    
def test_get_or_create_creates_new_version(tmp_path):
    file_path = tmp_path / "guide.pdf"
    file_path.write_bytes(b"Updated content")

    existing = [
        DocumentVersion(
            version_id="version-001",
            document_id="doc-001",
            content_hash="old-hash",
            version_number=1,
        )
    ]

    version, created = get_or_create_document_version(
        document_id="doc-001",
        file_path=str(file_path),
        existing_versions=existing,
    )

    assert version.document_id == "doc-001"
    assert version.version_number == 2
    assert created is True