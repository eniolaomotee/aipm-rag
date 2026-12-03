
import json
from pathlib import Path

revised_rationales = {
    "What is a foundation model?":
        "55 and 216 explain foundation models in the context of pretraining and fine-tuning; 158 provides a direct description of their task-specific use.",

    "What are large language models?":
        "50 and 53 provide substantive explanations of generative and representation-based large language models.",

    "What hardware do I need to run the code examples in this book?":
        "19 and 61 explain the hardware requirements and VRAM considerations; 65 gives general hardware guidance; 68 provides a concrete example of a model with lower VRAM requirements.",

    "What is the bag-of-words approach to representing text?":
        "33 and 34 explain the core bag-of-words representation; 195 and 214 provide substantive explanations of its use; 196 explains document word-frequency representations.",

    "What is quantization and why is it useful for LLMs?":
        "258 and 259 explain quantization and its trade-offs; 449 explains the precision-memory trade-off; 450 and 452 describe the technique; 455 provides a concrete memory-reduction example."
}

def main():
    evaluation_dir = (
        Path(__file__).resolve().parents[1]
        / "data"
        / "evaluation"
    )

    v1_path = evaluation_dir / "retrieval_questions.json"
    v2_path = evaluation_dir / "retrieval_questions_v2.json"
    
    

    # Never overwrite the original dataset.
    with v1_path.open("r", encoding="utf-8") as file:
        evaluation_data = json.load(file)

    revised_labels = {
        "What is a foundation model?": [55, 158, 216],

        "What are large language models?": [50, 53],

        "What hardware do I need to run the code examples in this book?":
            [19, 61, 65, 68],

        "What is the bag-of-words approach to representing text?":
            [33, 34, 195, 196, 214],

        "What is quantization and why is it useful for LLMs?":
            [258, 259, 449, 450, 452, 455],
    }

    updated_questions = set()

    for item in evaluation_data:
        question = item["question"]

        if question in revised_labels:
            item["relevant_chunk_ids"] = revised_labels[question]
            updated_questions.add(question)
            
        if question in revised_rationales:
            item["rationale"] = revised_rationales[question]

    missing_questions = set(revised_labels) - updated_questions

    if missing_questions:
        raise ValueError(
            f"Could not find these questions in V1: {missing_questions}"
        )

    with v2_path.open("w", encoding="utf-8") as file:
        json.dump(
            evaluation_data,
            file,
            indent=4,
            ensure_ascii=False,
        )

    print("V2 DATASET CREATED SUCCESSFULLY")
    print(f"Total questions: {len(evaluation_data)}")
    print(f"Updated questions: {len(updated_questions)}")
    print(f"Unchanged questions: {len(evaluation_data) - len(updated_questions)}")
    print(f"Output: {v2_path}")


if __name__ == "__main__":
    main()
