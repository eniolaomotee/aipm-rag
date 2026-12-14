# Guided workflows

A guided workflow leads a student through a fixed activity, one question at a time, inside a conversation: planning a sprint, preparing a stand-up, running a review or a retrospective, writing a user story. At the end the assistant writes the result from the student's own replies.

**Status:** built and tested with a scripted model (`src/aipm_rag/workflows.py`, `tests/test_workflows.py`). Off unless `AIPM_WORKFLOWS=on`. The routes and shapes are in [api.md](api.md#guided-workflows).

## What is fixed and what the model writes

| Part | Written by | Model calls |
|---|---|---|
| The questions, and their order | The server: fixed text in `WORKFLOWS` | None |
| The first answer (the first question) | The server | None |
| A short note on each reply | The model | One per reply |
| Whether a message is a reply or a question of the student's own | The model, in the same call | (the same one) |
| The result after the last reply | The model, from the replies | One |

So a workflow of four questions costs five small model calls, and it cannot wander: the model never chooses the next question.

A note the model returns in a form that cannot be read is left out and the reply still counts. A result that cannot be read is an error (502 `invalid_model_output`), nothing is stored, and the last reply can be sent again.

## The workflows

| Name | Questions | Result |
|---|---|---|
| `sprint_planning` | Goal; capacity; backlog items; risks and dependencies | A sprint plan: goal, capacity, a numbered backlog, risks, and up to two checks |
| `daily_standup` | Done; next; blockers | A stand-up update under Done, Next, Blockers |
| `sprint_review` | Completed work; goal met or not; feedback | A review summary with changes to the backlog |
| `sprint_retrospective` | Went well; did not go well; what to change | A summary with at most five actions |
| `user_story` | Who; what; why | The story in one sentence, and three to five acceptance criteria |
| `project_schedule` | Start date; tasks with durations; which tasks wait for which | A schedule with the critical path, computed by the server. Different from the others: see [schedules.md](schedules.md) |

Adding one is a new `Workflow` in `WORKFLOWS`: a name, a title, a description, a starter, the questions and what the result must contain. Nothing else changes, and `GET /workflows` lists it.

## Trying it

Start the server with `AIPM_WORKFLOWS=on`, then:

```
python -m scripts.workflow_check --url http://127.0.0.1:8000 --workflow sprint_planning
```

It starts the workflow in a new conversation, sends an example reply to each question, prints what comes back, checks that the last reply returns a result, and deletes the conversation. Each reply is a real model call. With sign-in enforced, pass a session token in `AIPM_SESSION_TOKEN`.

## Not from the documents

A workflow's own turns (the questions, the notes and the result) search nothing and cite nothing, and say so:

- `basis` is `workflow`, never `documents`, and `sources` is empty;
- anything the model wrote carries a fixed notice, written by the server: "This is built from your own answers and general practice. It does not come from your course documents."

When this was built the library had no material on Scrum. The Scrum Guide and the Kanban Guide were added to the live library on 14 December 2026 ([ingestion.md](ingestion.md#the-scrum-and-kanban-guides)), so a question the student asks in the middle of a workflow is now answered from them with citations. Grounding the notes and the result themselves in the guides is not built; it would be a change to this module and to the contract.

A question the student asks in the middle ("what is a sprint goal?") is not part of the workflow: it is answered the ordinary way, from the documents with checked citations, or as general guidance when that is switched on, and the workflow waits on the same question.

## Where the state is kept

There is no table for it. Every answer given during a workflow is stored with the `workflow` object it was returned with, and `state_of` reads the conversation's state from those stored answers:

- the conversation is in a workflow when its last answer carries one that is not done and has not been left;
- the replies so far are the messages that each of the workflow's own answers moved on from, back to the answer that started it.
- when an answer asked the same question again because a reply could not be used (only `project_schedule` does this), that reply is kept as an attempt: the next reply is read as a correction to it.

Anything that does not add up (a workflow that no longer exists, a step out of range, steps that do not follow one another) is read as "not in a workflow", and the conversation carries on as an ordinary one. Leaving without a question marks the stored copy of the last answer with `left`.

## What it cannot do

- **Write anywhere.** A workflow never calls a connector, even for a user who has connected one. A finished plan reaches Jira only as an ordinary question afterwards, which is proposed to the user and runs only when they confirm it ([connectors.md](connectors.md)).
- **Follow instructions in a reply.** A reply is given to the model as data, beside the question that was asked, and the model is told not to follow instructions in it. The model has no tool in this step, so the most a hostile reply can change is the wording of the user's own note or result.
- **Be continued by someone else.** It lives in a conversation, and a conversation that is not the caller's is not found.
- **Skip the limits.** Every turn takes a place in the queue and counts towards the per-user limit like any question. No turn is kept in the answer cache.

## Known limits

- Not yet run against a real model in production; the tests use a scripted one. Whether the model tells a reply from a question reliably has not been measured.
- A message the model wrongly reads as a question is answered as one and the workflow waits; sending the reply again continues it. A question wrongly read as a reply becomes that step's reply.
- A workflow cannot go back a step. Starting it again is the way to correct an earlier reply.
- The questions and the server's notice are in English. The model is told to write its notes and the result in the language of the replies.
- Kanban is not covered.
