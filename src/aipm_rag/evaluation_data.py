import json
from pathlib import Path


def load_evaluation_data() -> list[dict]:
    dataset_path = (
        Path(__file__).resolve().parents[2]
        / "data"
        / "evaluation"
        / "retrieval_questions_v2.json"
    )

    with dataset_path.open("r", encoding="utf-8") as file:
        return json.load(file)