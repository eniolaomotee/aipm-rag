from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from pgvector.sqlalchemy import Vector

class Base(DeclarativeBase):
    """Base class for all database models"""
    pass

class SourceDocumentDB(Base):
    __tablename__ = "source_documents"
    
    document_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    source: Mapped[str] = mapped_column(String(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    
    versions: Mapped[list["DocumentVersionDB"]] = relationship(
        back_populates="document",
        cascade="all, delete-orphan",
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
        UniqueConstraint(
            "document_id","content_hash",
            name="uq_document_content_hash",
        ),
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
    page: Mapped[int] = mapped_column(Integer, nullable=False)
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