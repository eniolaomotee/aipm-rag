from pathlib import Path

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)

from aipm_rag.models import DocumentMetadata
from aipm_rag.persistence import ingest_pdf


def main() -> None:
    # Define the path to the PDF file
    pdf_path = Path("data/samples/Hands-On Large Language Models_ Language Understanding.pdf")
    
    document_id = "hands-on-large-language-models"
    
    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)
    
    try:
        with SessionLocal.begin() as session:
            created, version_id, chunk_count = ingest_pdf(
                session=session,
                pdf_path=pdf_path,
                document_id=document_id,
                metadata=DocumentMetadata(
                    title=pdf_path.name,
                    source_type="general",
                    collection="general",
                    approved=True,
                    project_id=None,
                    user_id=None,
                    attribution=None,
                    usage_conditions=None,
                ),
                chunk_size=300,
                overlap=50,
            )
        
        print(f"Created new version: {created}")
        print(f"Version ID: {version_id}")
        print(f"Chunks persisted: {chunk_count}")
        
    finally:
        engine.dispose()
        
        
if __name__ == "__main__":
    main()