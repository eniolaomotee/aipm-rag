# Follow-up evaluation

Measures what happens when a student asks a follow-up question inside a conversation. It extends the [generation evaluation](generation-evaluation.md) and uses its rubric, labels and outcome rule; it does not change them.

How a follow-up is answered is described in [assistant.md](assistant.md#follow-up-questions): the model first rewrites it into a self-contained question, and that question is then answered like any other.

**Status: a first, unvalidated measurement.** One run of 25 draft cases was made on 10 December 2026. The cases were written by Claude and every label is Claude's; no person has reviewed either. See [Results](#results-gemma4e2b-it-qat-10-december-2026) and read its limits first.

## What is measured

Three things, kept apart because they fail for different reasons and are known with different confidence:

| | Question | How it is known |
| --- | --- | --- |
| The rewrite | Was the follow-up changed when it needed to be, and left alone when it was already complete? | Automatic: a text comparison |
| | Does the rewritten question mean what the student meant? | A label |
| Retrieval | Does the rewritten question retrieve the labelled evidence? | Automatic: against the evidence labels of `generation_questions_v1` |
| The answer | Is it correct, supported and properly cited, or properly declined? | Labels, with the generation evaluation's outcome rule |

Retrieval with the rewrite is reported beside two baselines, which need no model: the same retrieval with the target's own question (what a student would get by asking in full), and with the follow-up exactly as typed (what there would be with no rewrite).

## The dataset

`data/evaluation/generation_followups_v1.json`, 25 cases. It is a new dataset: `generation_questions_v1` is not edited, and a test pins its hash.

A case names its parts by ID and copies nothing:

```json
{
  "id": "fu007",
  "kind": "reference",
  "history": ["ge003"],
  "follow_up": "What categories of invitees does it describe, and how should the most important group be handled?",
  "target": "ge004",
  "reference_rewrite": "What categories of meeting invitees does the white paper on productive meetings describe, …"
}
```

- **`history`**: earlier turns, each a question of `generation_questions_v1`.
- **`follow_up`**: what the student types next.
- **`target`**: the v1 question the follow-up amounts to. Its required points, evidence and known errors are the rubric for the answer.
- **`reference_rewrite`**: one acceptable rewrite, as a reading aid for the reviewer. It is never scored.

The file records the hash of `generation_questions_v1`, and is refused if that file changes.

| Kind | Cases | What it is | What the rewrite should do |
| --- | --- | --- | --- |
| `restyle` | 6 | The last question again, asked differently: more simply, shorter, step by step | Name the subject and keep the request |
| `reference` | 13 | Another question that needs the conversation: "what does *it* say about…" | Resolve the reference |
| `new_subject` | 6 | A v1 question word for word, after an unrelated conversation | Return it unchanged |

Six targets cannot be answered from the corpus (four `reference`, two `new_subject`), so the right result is to decline. Four cases are in French, and two more are English questions about the French document. One case has five earlier turns, one more than the rewrite is shown.

### Fixed history

The earlier answers shown to the rewrite are the **reference answers** of `generation_questions_v1`, not answers the model gave. An unanswerable earlier question is shown as a turn the assistant declined.

This keeps the rewrite's input the same in every run and separates it from the quality of earlier answers. It also means the evaluation describes **a conversation that has gone well so far**. What a wrong earlier answer does to the next question is not measured.

### Rubric for a follow-up that asks for less

A `restyle` case is scored against all the required points of its target. A follow-up that asks for one sentence, or a shorter version, may fairly leave a point out; the labels still record it as absent, and the answer then counts as a generation failure. Two cases carry a note saying so. Read the `restyle` outcomes as a lower bound.

## Running it

```
uv run python -m scripts.evaluate_followups validate
uv run python -m scripts.evaluate_followups run --allow-draft
uv run python -m scripts.evaluate_followups export-review RUN.json
uv run python -m scripts.evaluate_followups check-labels RUN.json --labels A.json --rewrite-labels R.json
uv run python -m scripts.evaluate_followups report RUN.json --labels A.json --rewrite-labels R.json
```

`run` refuses draft cases unless `--allow-draft` is given, and the run file records that they were a draft. `run --rehearsal` uses a scripted stand-in for the model; its report says so and its figures mean nothing.

A case is run exactly as the API runs a follow-up: `followup.standalone_question`, then the unchanged `assistant.answer`. The corpus is read through the serving layer, read-only, approved documents only. Nothing is written to any database.

`export-review` writes one reading packet and two label files:

- **Rewrite labels**, one per case: `faithful`, `changed_meaning`, `not_self_contained` or `added_content`, and whether the rewrite carries wording found only in an earlier answer (`carried_from_answer`).
- **Answer labels**, in the generation evaluation's own format and with its validation.

A rewrite label is tied to the hash of the rewritten question and an answer label to the answer, so neither carries over to a run that produced something different.

## What a run records

Everything a generation run records, and for each case: its kind, history and target, the rewritten question, whether it differs from the follow-up, the rewrite's model calls and time, and the two retrieval baselines as chunk IDs.

A run records **two prompt hashes**: the answering system prompt's, which follow-ups did not change, and the rewrite prompt's (`aipm_rag.followup.REWRITE_PROMPT_SHA256`). It also records the hashes of the follow-up cases, of `generation_questions_v1` and of the retrieval dataset, the corpus fingerprint, the model's digest, the seed and the commit.

## What is local and what is committed

| Committed | Local only (`data/evaluation/followup_runs/`, git-ignored) |
| --- | --- |
| the framework, tests and this document | run files |
| the cases | review packets |
| | label files and the full report |

Run files hold answers and rewritten questions, which restate the corpus; packets hold chunk text. Nothing under `data/evaluation/generation_runs/` is read or written.

## Results: `gemma4:e2b-it-qat`, 10 December 2026

One run, seed 7, model digest `07ea59a47401`, on the code of commit `53a7efe` with this evaluation's own files not yet committed. Answering prompt `0e760aac…`, unchanged from the 8 December run; rewrite prompt `e06dbd55…`. All settings were the defaults.

### Read this first: who labelled what

- **The 25 cases were written by Claude and are a draft.** No person has reviewed them. `annotation_status` is `draft` and the run was made with `--allow-draft`.
- **All 50 labels (25 rewrites, 25 answers) are Claude's.** None was checked by a person. The reviewer alias in the label files is `claude-draft`.
- **The labeller was not independent.** Claude also wrote the rewrite prompt, the cases and their reference rewrites, and labelled knowing each case's kind and expected result.
- **The rubric is the approved one.** Required points, evidence and known errors come from `generation_questions_v1`, whose annotations a person approved.
- **The automatic figures need no label:** whether a rewrite differs from the follow-up, and whether retrieval returned the labelled evidence.

The run file, review packet, label files and full report are local, under `data/evaluation/followup_runs/`, ready for a person to adjudicate. Until that happens, treat every labelled figure below as provisional.

### Figures

| | All 25 | Restyle (6) | Reference (13) | New subject (6) |
| --- | --- | --- | --- | --- |
| **Rewrite, automatic** | | | | |
| Rewrite failed | 0 | 0 | 0 | 0 |
| Changed, where a change was needed | 19 of 19 | 6 of 6 | 13 of 13 | n/a |
| Left unchanged, where already complete | 2 of 6 | n/a | n/a | 2 of 6 |
| **Rewrite, labelled by Claude** | | | | |
| Faithful | 17 | 6 | 6 | 5 |
| Not self-contained | 5 | 0 | 5 | 0 |
| Changed the meaning | 2 | 0 | 2 | 0 |
| Changed the language | 1 | 0 | 0 | 1 |
| **Retrieval found all labelled evidence, automatic** (19 answerable targets) | | | | |
| With the rewrite | 15 of 19 | 5 of 6 | 7 of 9 | 3 of 4 |
| With the target's own question | 16 of 19 | 5 of 6 | 8 of 9 | 3 of 4 |
| With the follow-up as typed | 12 of 19 | 1 of 6 | 8 of 9 | 3 of 4 |
| **Answers, labelled by Claude** | | | | |
| Answerable: correct and fully supported | 13 of 19 | 5 of 6 | 6 of 9 | 2 of 4 |
| Generation failures (full evidence shown) | 2 | 0 | 1 | 1 |
| Retrieval did not supply all labelled evidence | 4 (2 handled, 2 mishandled) | 1 | 2 | 1 |
| Unanswerable: handled appropriately | 6 of 6 | n/a | 4 of 4 | 2 of 2 |
| Citations matching no shown chunk | 0 | 0 | 0 | 0 |
| Answer in the expected language | 24 of 25 | | | |
| Seconds per case, median / maximum | 14.8 / 50.8 | | | |
| Seconds for the rewrite alone, median | 2.6 | | | |

50 model calls, two per case; no retries and no errors.

### What the run shows

- **The rewrite earns its place on "explain that more simply".** Typed as they were, five of the six restyle follow-ups retrieved none of the evidence. Rewritten, five of six retrieved all of it, the same as asking the full question. All six rewrites were labelled faithful.
- **On follow-ups that already carry their subject, the rewrite did not help retrieval and once hurt it.** The 13 reference follow-ups retrieved as well when typed as when asked in full (8 of 9). The rewrite reached 7 of 9: in one case it dropped one of the two documents asked about, the evidence for it was not retrieved, and the answer did not say anything was missing. That is the only case where the rewrite lost evidence, and this dataset's reference follow-ups are wordier than a student's may be.
- **Under half of the reference rewrites were labelled faithful (6 of 13).** Five still needed the conversation ("the same workbook", "the lite version", "the white paper"), and two changed the meaning. Six of those seven cases still ended well, because the unresolved words did not stop retrieval or the question could not be answered anyway. A rewrite that is wrong and harmless here is still wrong.
- **A complete question was returned unchanged only twice in six.** Three were reworded with the same meaning. **One French question, asked after an English turn, was translated into English,** against the rewrite's instruction to keep the question's language, and was then answered in English. That is the one answer in the wrong language.
- **History did not become a source.** No answer cited anything that was not retrieved for it, and all six unanswerable follow-ups were declined or answered with the gap stated, including four that referred back to an answerable conversation. One rewrite took a word from an earlier answer, as its case required.
- **The rewrite cost about 2.6 seconds** of a median 14.8 per case.

### What this does not show

- **It is not a comparison with the 8 December results.** 13 of 19 here and 19 of 40 there are different questions, chosen differently, with different shares of the labels checked by a person. The targets here were picked by Claude from the 48, not sampled, and retrieval finds all the evidence for 16 of these 19 against 32 of the 40.
- **Nothing about conversations that have gone wrong.** History was the reference answers. A wrong or partial earlier answer, which the 8 December run suggests is common, may be carried into the rewrite; that is not measured.
- **Nothing about run-to-run variation:** one run, one seed.
- **Subgroups are tiny.** Kinds hold 6 to 13 cases and languages 1 to 14. One changed label moves a rate by 8 to 17 points. Four French follow-ups and two English ones on the French document are not a result about French.
- **Restyle outcomes are scored against the full rubric,** although two of those follow-ups asked for less.
- **Real student follow-ups were not used.** The cases are Claude's idea of what a student types.

## Limitations

- Draft cases and unvalidated labels, as above. The first step is for a person to review the 25 cases and adjudicate the 50 labels, starting with the 8 rewrites not labelled faithful and the 6 answers not labelled successful.
- No second reviewer, so no agreement figure.
- The rewrite labels are a single choice per case; a rewrite that is both unresolved and reworded gets one label.
- A rewrite's effect on retrieval is measured against evidence labelled for the target's own wording.

