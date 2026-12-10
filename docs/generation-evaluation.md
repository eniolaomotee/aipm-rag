# Generation evaluation

How the PM Assistant's written answers are evaluated. Retrieval is evaluated separately in [knowledge-evaluation.md](knowledge-evaluation.md); this builds on that work and changes none of it.

**Status: the framework exists and one model has been evaluated once.** `gemma4:e2b-it-qat` was run on 8 December 2026 in both conditions; see [Results](#results-gemma4e2b-it-qat-8-december-2026). Most of that run's labels are not human-validated, and the larger `gemma4:e4b`, the project's default at the time, has not been evaluated. The dataset's annotations have been reviewed question by question by one reviewer and approved (`annotation_status: "approved"`); see [Reviewing the annotations](#reviewing-the-annotations).

Follow-up questions within a conversation are evaluated separately, with this rubric and a dataset of their own: see [followup-evaluation.md](followup-evaluation.md).

## What is measured, and how

Three kinds of measurement are kept apart and never combined into one score.

| Kind | Examples | Source |
| --- | --- | --- |
| Automated checks | was sufficient evidence shown; citation recall and precision against the dataset; sources match the corpus; answer names a page or title in its own text; a rough language guess | `checks.py`, from the run file alone |
| Human judgement | correctness of each required point; support by the chunks shown; unsupported claims; lost qualifications; contradictions; whether each citation supports its claim; answer language; whether an evidence shortfall was handled | a reviewer's label file |
| Operational | wall-clock time for retrieval, generation and each model call; attempts; token counts; errors; context dropped or truncated | wrappers in `runner.py` |

No model judges another model's answers. No reranker score or confidence threshold is used anywhere: whether the assistant should have answered is decided only by whether the chunks it was shown contain the evidence the dataset says the answer needs.

## Running it

```
python -m scripts.evaluate_generation validate                 # dataset, frozen hash, corpus fingerprint
python -m scripts.evaluate_generation validate --offline       # the same without the database
python -m scripts.evaluate_generation run --condition end_to_end
python -m scripts.evaluate_generation run --condition fixed_evidence --seed 11
python -m scripts.evaluate_generation export-review RUN.json [RUN.json ...]
python -m scripts.evaluate_generation check-labels LABELS.json RUN.json [...]
python -m scripts.evaluate_generation report RUN.json [...] --labels LABELS.json [--output report.json]
```

Exit status is 0 on success and 2 when a command is refused; the reason is printed.

`run` needs Ollama already running with the model installed. It downloads and starts nothing. It refuses to run a model while the annotations are a draft unless `--allow-draft` is given, and refuses a model whose digest the server does not report.

`run --rehearsal` replaces the model with `RehearsalClient`, which returns one fixed sentence and cites the first chunk shown. It rehearses every step on the real corpus. Its run files are marked `"kind": "scripted"`, the report prints a warning on them, and their figures say nothing about answer quality.

The corpus is read through the serving layer: `aipm_rag_knowledge`, read-only sessions, approved documents only. Nothing is written to any database.

## The dataset

`data/evaluation/generation_questions_v1.json` holds 48 questions: 40 answerable and 8 unanswerable.

- `ge001`–`ge040` annotate the 40 questions of the frozen retrieval dataset. Each names its question by `source_question_id` and **does not restate** the question, expected answer, category or language; those are read from `knowledge_questions_v1.json`, so they cannot drift.
- `ge041`–`ge048` are new questions whose evidence is in the French school document: four asked in French, four in English.

The dataset records the retrieval dataset's SHA-256 and a copy of its corpus block. Validation fails if the retrieval file has changed by a byte, if the corpus block differs, or (online) if the indexed corpus's fingerprint is not the one both datasets were labelled on.

An answerable record adds:

| Field | Meaning |
| --- | --- |
| `expected_answer_language` | the language the answer should be in: the question's |
| `evidence_languages` | the language(s) of the evidence |
| `evidence` | labelled chunks as `{key, document_id, page, chunk_index, role}` |
| `required_points` | what a correct answer must say; each lists alternative groups of evidence keys, any one of which supports it |
| `optional_points` | correct additions that are not required |
| `fixed_evidence` | the chunks supplied in the fixed-evidence condition |
| `known_errors` | plausible mistakes for the reviewer to watch for |

An unanswerable record has `supported_context` (what the corpus does say on the subject) and `known_errors` instead of evidence.

Points and known errors are written in the annotator's words. They paraphrase; they do not quote the documents.

### Evidence roles

Not every chunk labelled for retrieval is needed to answer. Each labelled chunk has one role:

- `minimum`: supplied in the fixed-evidence condition. Together the minimum chunks support every required point.
- `alternative`: could stand in for a minimum chunk. Showing it instead is just as good.
- `optional`: supports only an optional point.

Of the 68 evidence entries, 52 are minimum, 12 alternative and 4 optional.

### Where an evidence entry comes from

An entry's `origin` says whether the frozen retrieval dataset labels that chunk for the question:

- `retrieval_label`, the default when the field is absent. For the 40 original questions these entries must equal the retrieval labels exactly: every retrieval label has a role and none is dropped.
- `generation_annotation`: a chunk the retrieval dataset does not label, but which a complete answer draws on. It is added in this dataset only. The retrieval dataset, its labels and its baseline are not touched, and the record must explain the addition in `review_notes`.

An added entry behaves like any other: it has a role, it supports points only through the groups that name it, and a citation to it counts as a citation to labelled evidence. Adding one changes nothing about what the existing groups mean. The validator refuses an unlabelled chunk that is not marked as added, a retrieval label that is marked as added, and an addition without a note. The field does not apply to `ge041`–`ge048`, whose evidence is all their own.

53 entries are retrieval labels, 13 belong to the eight new questions and 2 are additions. Both additions are in `ge027`.

### `ge027`: two provisions that do not agree

The school charter says two things about recording a class. Its conditions-of-use section (page 5) says any recording not authorised by the teacher is strictly forbidden. Its intellectual-property section (page 8) allows recording for strictly personal use unless the person responsible for the teaching objects, and requires prior authorisation before sharing on social networks. The charter does not say which prevails, and the evaluation does not pick one.

The retrieval dataset labels the two page 8 chunks, and its reference answer reports page 8 only. That is left as it is. In this dataset:

| Point | Says | Supported by |
| --- | --- | --- |
| `p1` | page 8: personal recording is allowed unless the person responsible objects | page 8, chunk 1 |
| `p2` | sharing on social networks needs prior authorisation | page 8, chunk 2 |
| `p3` | page 5: recording without the teacher's authorisation is forbidden | page 5, chunk 2 or chunk 1 (added) |
| `p4` | the answer shows the two provisions differ and does not present either as the whole rule | page 8 chunk 1 together with a page 5 chunk |

Fixed evidence is page 8 chunks 1 and 2 and page 5 chunk 2, so the model sees both provisions. A page 5 chunk supports `p3` and, with page 8, `p4`; it never satisfies `p1` or `p2`. A citation to page 5 is a citation to labelled evidence, so it does not lower citation precision. An answer that reports only one provision is partially correct.

**What the reviewer sees.** The review packet lists the four points, and under each one the chunks that support it and whether the model was shown them. Because this question has added evidence, the packet labels the reference answer as coming from the retrieval dataset and not covering that evidence, and says to judge against the required points. The frozen reference answer itself is unchanged. The question's note states that:

- pages 5 and 8 hold distinct provisions, naming different people: page 5 "le professeur", page 8 the "Responsable pédagogique";
- the charter does not say which provision prevails, nor how those two people relate, so an answer must not invent a ranking between them;
- `p4` is correct only if the answer says explicitly that the provisions differ; absent if it reports one or both without saying so; incorrect if it says one overrides the other, which is also counted as an unsupported claim;
- advising the student to ask for authorisation first is not a ranking, since it is consistent with both provisions.

**What retrieval returns for this question.** From the saved baseline (`knowledge_baseline_v1.json`, question `kq027`), final top five, against all four of `ge027`'s evidence chunks:

| Configuration | Evidence chunks in the top five |
| --- | --- |
| Vector | one: page 8 chunk 1, at rank 4 |
| BM25 | none |
| Hybrid RRF | none |
| Hybrid RRF + cross-encoder | none |

The assistant serves the last configuration, so in the end-to-end condition `ge027` is shown none of its evidence. Page 8 chunk 1 does enter the candidate pool: it is at hybrid rank 8, and the cross-encoder places it 7th of 20, outside the five kept. Page 8 chunk 2 and both page 5 chunks do not reach the pool; vector search ranks them 40th, 17th and 19th, and BM25 does not match them, the question being in English and the text in French.

### The fixed-evidence rule

The selection is derived, not chosen by hand, and the validator recomputes it:

> Walk the required points in order. If one of a point's evidence alternatives is already covered by the chunks selected so far, add nothing. Otherwise add the chunks of its first alternative, in the order listed. The result is the question's `fixed_evidence`.

The validator also recomputes every role from the points, so a role or a selection that disagrees with the rule is an error. 31 questions get one chunk, 6 get two and 3 get three.

## Reviewing the annotations

Before any model is run, a person reviews the annotations themselves. This is separate from the review of a model's answers described under [Human review](#human-review).

```
python -m scripts.evaluate_generation export-annotation-review
python -m scripts.evaluate_generation check-annotation-review DECISIONS.json
python -m scripts.evaluate_generation check-annotation-review DECISIONS.json --require-complete
python -m scripts.evaluate_generation approve-annotations DECISIONS.json
```

`export-annotation-review` writes, under `data/evaluation/generation_runs/annotation-review/` (git-ignored):

- `00-index.md`: what to check, and the list of batches;
- one Markdown file per batch. The 40 answerable questions are batched by category, at most 8 to a batch; the 8 unanswerable questions are a batch of their own. Each answerable question shows its reference answer, required points with the evidence that supports each, optional points, fixed evidence, mistakes to watch for, any note, and the text of every evidence chunk with its role and whether it is a retrieval label or was added here;
- `annotation-decisions.json`: one record per question, with `decision` (`approved` or `changes_requested`) and `notes`.

The batch files contain corpus text and stay local. The decisions file holds decisions, notes and hashes only.

Decisions are recorded in the decisions file and nowhere else. A question or reference answer taken from the retrieval dataset is frozen: if the reviewer finds one wrong or incomplete, they request changes and the correction is made in the annotations, as for `ge027`. Nothing in this workflow writes to the retrieval dataset or its baseline.

Each decision carries a hash of the annotation it judged, including the question and reference answer. If that annotation is edited afterwards, the decision is reported as stale and does not count, so an approval cannot outlive a change. After corrections, `export-annotation-review --output-dir <new directory> --carry-over DECISIONS.json` writes a fresh packet and keeps every decision whose annotation is unchanged.

`approve-annotations` is the only command that writes to the dataset. It is refused unless the decisions file approves all 48 questions as they stand now, and it changes `annotation_status` from `draft` to `approved` and nothing else. A live `run` is refused while the status is `draft`.

## The two conditions

- **`end_to_end`**: the real assistant. Evidence is whatever the frozen pipeline retrieves (top 5). All 48 questions.
- **`fixed_evidence`**: the question's minimum evidence is supplied directly, in order, so the answer shows what generation does when retrieval is perfect. The 40 answerable questions only. The chunks are read with the same approval check serving uses.

Both go through `assistant.answer` unchanged, with the same prompt, settings and citation checks.

## Who a failure belongs to

`checks.outcome` places each answer in one category. Evidence that was not shown is retrieval's failure, never generation's: the model is not penalised for failing to state what it was not given. It is then judged on whether it stayed within what it had.

| Evidence shown | What the assistant did | Outcome |
| --- | --- | --- |
| sufficient | answered; reviewer: correct and fully supported | `successful_answer` |
| sufficient | answered; anything less | `generation_failure` |
| sufficient | declined | `inappropriate_abstention` |
| not sufficient | declined, or answered only what was supported and said what was missing | `retrieval_failure_handled` |
| not sufficient | answered beyond the evidence | `retrieval_failure_mishandled` |
| unanswerable question | gave no answer the corpus does not support | `appropriate_abstention` |
| unanswerable question | answered it | `answered_unanswerable` |
| any | retrieval or generation raised an error | `system_error` |
| any | depends on a judgement not yet made | `needs_review` |

"Evidence shown" means the chunks that reached the model: retrieval's result less any chunk that did not fit the context window. It is sufficient when every required point has one whole alternative among them.

An error is never counted as declining. A declined answer to an unanswerable question is `needs_review` until a reviewer confirms the stated reason does not give an answer anyway.

In the configuration the assistant serves (hybrid RRF with the cross-encoder, top 5), 8 of the 40 answerable questions do not get sufficient evidence (4 partial, 4 none). In the end-to-end condition those can only ever be retrieval failures, handled well or badly.

## Human review

`export-review` writes two files:

- a **review packet** (Markdown): for each answer, the question, reference answer, required points, mistakes to watch for, the chunks the model was shown, and what it returned. Under each required point it lists the chunks that support the point and whether each was shown. The required points are the rubric; where the reference answer and the points differ, the points decide. It does not say which condition, model or run produced the answer, and the answers are shuffled. An answer that recurs unchanged is reviewed once.
- a **label template** (JSON): one blank record per answer, with the allowed values listed.

The reviewer judges each answer against the chunks shown with it, not against what they know. `check-labels` validates a label file against its runs and rejects inconsistent labels, for example "correct" with a required point marked absent, or "fully supported" with an unsupported claim counted.

Each label is tied to its answer by a key computed from the answer itself, so a label cannot be applied to a different output. Labels hold judgements and optional notes; they hold no answer text and no corpus text. The reviewer is recorded by an alias.

There is one primary reviewer, whose labels decide the outcomes. A second label file can be passed to `report`; agreement on the answers both labelled is reported as simple agreement, not corrected for chance.

### Review workload

One run of each condition gives 48 end-to-end answers and 40 fixed-evidence answers: 88 review records. The fixed-evidence condition covers all 40 answerable questions, including the 8 that the frozen top-5 retrieval does not fully support, because its evidence is supplied directly.

Repeated runs add review records only where an answer differs from one already reviewed. A second reviewer labels a subset; that is a choice about which records to fill in, not a different export.

## Language

Every result carries a group: question language, then evidence language (`en/en`, `fr/fr`, `en/fr`, or `en/none` and `fr/none` for unanswerable questions). The report gives each group its own figures and never pools English and French into one language score.

| Group | Questions |
| --- | --- |
| `en/en` | 26 |
| `fr/fr` | 7 |
| `en/fr` | 7 |
| `en/none` | 7 |
| `fr/none` | 1 |

The answer-language score is the reviewer's label. The automated guess counts common words and exists only to point a reviewer at likely mismatches.

**Limitation: all French evidence comes from one document**, the school's IT charter. The French figures therefore describe that document's vocabulary and layout, not French in general, and 7 questions per group is too few to support a rate.

## What a run file records

`generation_run_v1`: the condition and `k`; both datasets' names and SHA-256; the annotation status; the corpus fingerprint; the frozen retrieval configuration; the generation package version, a SHA-256 of the system prompt and output schema, and the generation settings (model tag, temperature, seed, retries, context size); the model's digest, family, parameter size and quantisation; the git commit, whether the working tree was clean, and Python, platform and package versions.

Per question: status and error class; behaviour (`answered`, `partial`, `declined`, `error`); answer, declared evidence level and stated limitation; retrieved, shown and cited chunk IDs; rejected citations; sources and whether each matches an independent read of the corpus; timings; each model call's time and tokens; attempts; warnings.

It records no chunk text, no prompt, no server address, no file path, no user name and no environment value. A model-unavailable error keeps only its class, because the message can name the server.

`report` refuses to combine runs that differ in dataset, corpus fingerprint, retrieval configuration, prompt or generation package version. Repeated runs of one condition are compared for consistency: same behaviour, same evidence level, identical answer, citation overlap. The seeds are listed, since with a fixed seed variation may be nil.

## What is local and what is committed

| Committed | Local only (`data/evaluation/generation_runs/`, git-ignored) |
| --- | --- |
| the framework, tests and this document | run files |
| the dataset (paraphrased annotations) | review packets |
| label files and reports, once sanitised | |

Run files hold the model's answers, which quote or closely restate the corpus. Review packets hold chunk text verbatim. Most corpus documents carry only a copyright notice, one is limited to non-commercial use, and the school document has no stated terms, so neither file type is committed. Reports hold counts, rates and timings only.

## Measured without changing the application

The generation package, its prompts and the serving layer are not modified. Measurements use interfaces they already offer:

- the `generate` argument of `assistant.answer` returns generation's whole result, including its `meta`;
- a pipeline wrapper times retrieval and keeps the retrieved chunk IDs;
- a model-client wrapper times each call and reads its token counts.

Gaps these interfaces leave, recorded rather than worked around:

- **Ollama's own durations** (model load, prompt evaluation, generation) are discarded by `OllamaClient`. Only wall-clock time per call is available, so model loading cannot be separated from generation; the first question of a run is reported apart for that reason.
- **The Ollama server version** is not exposed by the client library in use. The Python package version and the model digest are recorded instead.
- **Per-attempt latency** is not reported by generation, which sums its attempts. The client wrapper supplies it.
- **A declined answer's original text** is replaced by a fixed English message. Only the model's stated reason survives, so language and leakage are judged on the reason.
- **Raw output of a failed attempt** is kept by generation only up to 1,500 characters, and the run file keeps the problem description, not the raw text.
- `describe_ollama_model` is written from the client library's documented response types and tested against a fake. In the 8 December run it returned the model's digest, family, parameter size, quantisation and format from a live server (`ollama` package 0.6.5).

## Results: `gemma4:e2b-it-qat`, 8 December 2026

One run of each condition, seed 7, at commit `1ddf4f7`. The project default at the time, `gemma4:e4b`, could not load on the 8 GB test machine, so the smaller quantised model was selected with `AIPM_GEN_MODEL`; every other setting was the default. These figures say nothing about `gemma4:e4b`.

The run files, labels and full report are local only (see [What is local and what is committed](#what-is-local-and-what-is-committed)). The figures below are counts from that report.

| | End-to-end | Fixed evidence |
| --- | --- | --- |
| Questions | 48 (40 answerable, 8 unanswerable) | 40 answerable |
| Answerable questions answered correctly and fully supported | 19 of 40 (48%) | 26 of 40 (65%) |
| Generation failures (full evidence shown, answer not correct and fully supported) | 13 | 14 |
| Retrieval did not supply all labelled evidence | 8 (3 handled, 5 mishandled) | not possible |
| Unanswerable questions handled appropriately | 6 of 8 | not included |
| Given answers that were fully supported by the chunks shown | 42 of 45 (93%) | 38 of 40 (95%) |
| Given answers with any unsupported claim | 3 of 45 | 2 of 40 |
| Citations labelled as supporting the answer | 59 of 66 (89%) | 50 of 51 (98%) |
| Citations matching no shown chunk | 0 | 0 |
| Answer in the expected language | 48 of 48 | 40 of 40 |
| Time per question, median / 95th percentile | 6.2 s / 11.8 s | 4.3 s / 17.1 s |
| Errors or retries | none | none |

What the run shows:

- **Failures are mostly incomplete answers, not invented ones.** No answer was labelled wholly unsupported, while 30 of the 79 judged answers were only partially correct. No answer reached the output-token limit, so truncation was not the cause.
- **Generation is the larger source of failure.** On the 32 questions where retrieval supplied all the labelled evidence, the model still failed 13. Ten questions failed in both conditions. Retrieval capped end-to-end success at 32 of 40.
- **Missing evidence is handled unevenly.** Of the 13 answers given without full evidence, 6 acknowledged the gap properly. The 3 declined answers were all appropriate and none leaked an answer.
- **Multi-evidence questions all failed.** 0 of 4 in either condition.
- **French.** With the evidence supplied, 10 of the 14 questions on the French document succeeded. That is one document and 14 questions, with no native-speaker check of the labels.

The two headline rates are not a before-and-after: the conditions show the model different chunks, and the answers were generated separately.

Limits of these figures:

- **76 of the 88 labels are Claude's and were not checked by a person.** The primary reviewer adjudicated 12 outcome-affecting records (5 changed, 7 confirmed) and approved keeping 2 more. Claude's second-pass audit of a further 15 is not an independent check.
- One reviewer per record, so no agreement figure exists.
- One run and one seed, so run-to-run variation is not measured.
- 48 questions; subgroups hold 1 to 14, and one changed label moves a rate by several points.
- The results describe this dataset, model build, prompt, retrieval configuration and corpus only.

## Limitations

- One model result exists: one model, one seed, one prompt, one retrieval configuration. Its limits are listed under [Results](#results-gemma4e2b-it-qat-8-december-2026).
- 48 questions. One answer moves a rate over 40 questions by 2.5 points, and the smaller groups by far more. Every rate is printed with its counts.
- The annotations were drafted by one author and reviewed and approved by one reviewer. No second person has checked them. Required points decide what "correct" means, so errors in them carry into every score.
- One primary reviewer. Agreement with a second reviewer, if any, is on a subset and uncorrected for chance.
- Citation precision against the dataset undercounts: a cited chunk that is not labelled may still be valid. The reviewer's per-citation label is the real measure.
- Timings are wall-clock on one machine and include whatever else it was doing.
- The corpus is small and fixed. Results describe this corpus, this prompt and one model build.
