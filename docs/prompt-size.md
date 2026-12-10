# How large the prompt is, and whether to shorten it

A hosted provider's free tier is usually limited in tokens per minute. Each question sends the instructions, the retrieved passages and the question to the model, so the number of passages (`k`) decides most of what a question costs. This page records what was measured and what was decided.

## Decision: the prompt is not shortened

The default stays at `k = 5`, the setting the 8 December evaluation was run with ([generation-evaluation.md](generation-evaluation.md)). Reasons:

- No provider and no token limit has been chosen yet, so nothing says a shorter prompt is needed. A model on the server itself has no token limit.
- Fewer passages give the model less evidence. Whether answers get worse at `k = 3` or `k = 4` is not known: no evaluation has been run below 5.

If a provider's limit turns out to bind, the measurement below says what there is to gain, and the last section says what must be done before `k` is lowered.

## Measured

`python -m scripts.prompt_size`, 10 December 2026, on the development laptop's knowledge database: the 48 questions of `generation_questions_v1`, the real retrieval and the real prompt, no model call. Tokens are estimated as the assistant itself budgets them (characters ÷ 3.5, plus 200 for the chat template), which is cautious; a provider's own count will differ somewhat.

| `k` | Prompt, median | Prompt, 95th percentile | Prompt, largest |
|---|---|---|---|
| 1 | 1,324 | 1,445 | 1,497 |
| 2 | 1,758 | 2,049 | 2,098 |
| 3 | 2,221 | 2,556 | 2,630 |
| 4 | 2,733 | 3,084 | 3,186 |
| 5 (default) | 3,150 | 3,682 | 3,743 |

What it says:

- **About 870 tokens are fixed** (the instructions and overhead); each passage adds roughly 450.
- **Going from 5 passages to 3 saves about 30% of the prompt**; it does not halve it, because of the fixed part.
- **Every prompt fits the 8,192-token context with room to spare**, so nothing is being cut off at `k = 5`.

Each model call can also produce up to 700 tokens of reply. An answer is one call, plus one for each retry (at most 2), plus one short call when a follow-up is rewritten.

### Against a token limit

`python -m scripts.prompt_size --tokens-per-minute N` turns the sizes into answers per minute. For an illustrative limit of 30,000 tokens a minute (not any particular provider's):

| `k` | Typical answers per minute | Worst case |
|---|---|---|
| 3 | 10.3 | 9.0 |
| 5 | 7.8 | 6.8 |

"Typical" is the median prompt with a full-length reply and no retry; "worst case" is the largest prompt. Retries and follow-up rewrites lower both.

Cheaper than shortening, and already built: the [answer cache](answer-cache.md) (a repeated question costs no tokens), the queue (a burst waits instead of failing), and a [fallback provider](model-provider.md).

## If the prompt has to be shortened

1. Measure again with the real provider's limit: `python -m scripts.prompt_size --tokens-per-minute <limit>`.
2. Run the generation evaluation at the lower `k` and compare it with the run at 5, with the same care about labels as the existing report. The evaluation script has no option for `k` today; adding one is the first step, and it belongs in its own change.
3. Only then lower the default. `k` is part of every request (`POST /ask` accepts 1 to 20), so the page can also send a lower value without a change to the server.

Lowering `k` on the strength of the token arithmetic alone is not safe: the arithmetic says what is saved, not what is lost.

## Limits of this measurement

- **An estimate, not a tokenizer.** The provider's own count is what is billed.
- **48 evaluation questions,** which are not real students' questions; theirs may retrieve longer or shorter passages.
- **First prompts only.** Retries and follow-up rewrites were not measured.
