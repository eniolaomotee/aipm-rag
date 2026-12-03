
import json
from pathlib import Path

from sqlalchemy import text

from aipm_rag.database import (
    create_database_engine,
    create_session_factory,
)


def main():
    dataset_path = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "evaluation"
        / "retrieval_questions_v2.json"
    )

    with dataset_path.open("r", encoding="utf-8") as file:
        evaluation_data = json.load(file)

    if not isinstance(evaluation_data, list) or not evaluation_data:
        raise ValueError("Evaluation dataset must be a non-empty list.")

    all_relevant_ids = set()

    for index, item in enumerate(evaluation_data, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Question {index} must be a dictionary.")

        if not isinstance(item.get("question"), str) or not item["question"].strip():
            raise ValueError(f"Question {index} has an invalid question.")

        relevant_ids = item.get("relevant_chunk_ids")

        if not isinstance(relevant_ids, list) or not relevant_ids:
            raise ValueError(
                f"Question {index} must have relevant_chunk_ids."
            )

        if len(relevant_ids) != len(set(relevant_ids)):
            raise ValueError(
                f"Question {index} contains duplicate relevant IDs."
            )

        if any(not isinstance(chunk_id, int) for chunk_id in relevant_ids):
            raise ValueError(
                f"Question {index} contains a non-integer chunk ID."
            )

        all_relevant_ids.update(relevant_ids)

    engine = create_database_engine()
    SessionLocal = create_session_factory(engine)

    try:
        with SessionLocal.begin() as session:
            existing_ids = set(
                session.execute(
                    text("SELECT id FROM chunks")
                ).scalars().all()
            )

        missing_ids = all_relevant_ids - existing_ids

        print("\nEVALUATION DATASET VALIDATION")
        print(f"Questions: {len(evaluation_data)}")
        print(f"Unique relevant chunk IDs: {len(all_relevant_ids)}")
        print(f"Existing chunk IDs: {len(all_relevant_ids & existing_ids)}")
        print(f"Missing chunk IDs: {len(missing_ids)}")

        if missing_ids:
            print(f"\nMissing IDs: {sorted(missing_ids)}")
            raise ValueError("Some relevant chunk IDs do not exist.")

        print("\nValidation successful.")

    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
