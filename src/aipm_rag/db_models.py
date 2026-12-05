from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from pgvector.sqlalchemy import Vector

SOURCE_TYPES = ("school", "general", "template", "approved_faq", "project_file")
COLLECTIONS = ("school", "general")


class Base(DeclarativeBase):
    """Base class for all database models"""
    pass

class SourceDocumentDB(Base):
    __tablename__ = "source_documents"
    
    document_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    source: Mapped[str] = mapped_column(String(1024), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    # "school" or "general" for shared documents; NULL for project files.
    collection: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Eligible for retrieval within its scope. Deliberately has no default:
    # every writer must state it.
    approved: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Both set for a project file, both NULL for a shared document.
    project_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    user_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Who owns or authored the document, as the document itself states it.
    attribution: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The source's stated terms of use, and the project's basis for using it.
    usage_conditions: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    versions: Mapped[list["DocumentVersionDB"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
    )

    # Together these leave exactly two valid shapes: a shared document (has a
    # collection, no owner) and a project file (has both owners, no collection).
    __table_args__ = (
        # At least one non-whitespace character: rejects empty titles and
        # titles made only of spaces, tabs or newlines.
        CheckConstraint(
            r"title ~ '\S'",
            name="ck_source_documents_title_not_blank",
        ),
        CheckConstraint(
            "source_type IN "
            "('school', 'general', 'template', 'approved_faq', 'project_file')",
            name="ck_source_documents_source_type",
        ),
        CheckConstraint(
            "collection IS NULL OR collection IN ('school', 'general')",
            name="ck_source_documents_collection",
        ),
        CheckConstraint(
            "(project_id IS NULL) = (user_id IS NULL)",
            name="ck_source_documents_owner_pair",
        ),
        CheckConstraint(
            "project_id <> '' AND user_id <> ''",
            name="ck_source_documents_owner_not_blank",
        ),
        CheckConstraint(
            "(source_type = 'project_file') = (project_id IS NOT NULL)",
            name="ck_source_documents_project_file_owned",
        ),
        CheckConstraint(
            "(collection IS NULL) = (project_id IS NOT NULL)",
            name="ck_source_documents_collection_scope",
        ),
        # A title is unique within one user's project. Shared documents are
        # not covered.
        Index(
            "uq_source_documents_project_title",
            "user_id",
            "project_id",
            "title",
            unique=True,
            postgresql_where=text("project_id IS NOT NULL"),
        ),
        Index(
            "ix_source_documents_shared_filter",
            "collection",
            "source_type",
            postgresql_where=text("project_id IS NULL"),
        ),
    )
    
class DocumentVersionDB(Base):
    __tablename__ = "document_versions"
    
    version_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("source_documents.document_id", ondelete="CASCADE"),
        nullable=False,
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    
    document: Mapped["SourceDocumentDB"] = relationship(
        back_populates="versions"
    )
    
    chunks: Mapped[list["ChunkDB"]] = relationship(
        back_populates="version",
        cascade="all, delete-orphan",
    )
    
    __table_args__ = (
        UniqueConstraint(
            "document_id", "version_number",
            name="uq_document_version_number",
        ),
        # Content may repeat across versions: a file reverted to earlier
        # content becomes a new version.
    )

class ChunkDB(Base):
    __tablename__ = "chunks"
    
    # Db generated ID; unlike the current page/chunk labels
    # this is unique across all documents and versions
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id : Mapped[str] = mapped_column(
        ForeignKey("document_versions.version_id", ondelete="CASCADE"),
        nullable=False,
    )
    # Page number (PDF), sheet position (XLSX) or NULL (DOCX has no pages).
    page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    version: Mapped["DocumentVersionDB"] = relationship(
        back_populates="chunks"
    )
    
    embeddings: Mapped[list["ChunkEmbeddingDB"]] = relationship(
        back_populates="chunk",
        cascade="all, delete-orphan",
    )
    
    __table_args__ = (
        UniqueConstraint(
            "version_id", "page", "chunk_index",
            name="uq_version_page_chunk",
            # Without this, chunks with no page would never count as
            # duplicates of each other. Needs PostgreSQL 15 or newer.
            postgresql_nulls_not_distinct=True,
        ),
    )
    
    
class EmbeddingModelDB(Base):
    "The embedding model db, hold info about the embedding model we're using"
    __tablename__ = "embedding_models"
    
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    
    model_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    
    model_revision: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )
    
    dimensions: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )
    
    configuration: Mapped[dict] = mapped_column(JSON, nullable=False,default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    
    embeddings: Mapped[list["ChunkEmbeddingDB"]] = relationship(
        back_populates="model",
        cascade="all, delete-orphan",
    )
    
    __table_args__ = (
        UniqueConstraint(
            "model_name",
            "model_revision",
            name="uq_embedding_model_revision",
        ),
    )
    
class ChunkEmbeddingDB(Base):
    """The chunk embeddingDb - holds information about the chunks that have been embedded
    we can also see they map with the embedding model db and the chunk db as well
    """
    __tablename__ = "chunk_embeddings"
    
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chunk_id: Mapped[int] = mapped_column(ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False,)
    model_id: Mapped[int] = mapped_column(ForeignKey("embedding_models.id", ondelete="CASCADE"), nullable=False,)
    embedding: Mapped[list[float]] = mapped_column(Vector(384), nullable=False,)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),server_default=func.now(),nullable=False,)
    
    chunk: Mapped["ChunkDB"] = relationship(back_populates="embeddings",)
    model: Mapped["EmbeddingModelDB"] = relationship(back_populates="embeddings",)
    
    __table_args__ = (UniqueConstraint("chunk_id","model_id",name="uq_chunk_model_embedding",),)