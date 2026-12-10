# Answers kept for identical questions

Students in one class ask the same things. When a first question has been answered before, word for word, under the same conditions, the stored answer is returned: nothing is searched, no model is called, and the question takes no place in the queue. This is the cheapest way to stretch a small server or a provider's free tier.

Status: built and tested. Not yet measured on real traffic: how often students ask identical questions, and so how much it saves, is unknown.

## What counts as the same question

The key of an entry is a SHA-256 over:

- the question, with case and runs of spaces ignored and nothing else: "what is a charter?" and "What is a  Charter?" are the same; "what is a charter" (no question mark) is not;
- `k`;
- the model's name and the generation settings that shape an answer (temperature, seed, output limit, context size, retries, the decline message);
- the instructions the model is given: the system prompt and the answer schema;
- the searchable corpus: how many approved documents and chunks there are.

Change any of these and the key is different, so nothing made under other conditions is served. Old entries are simply never found again, and expire.

## What is and is not kept

Kept: the answer as it was returned (text, sources, evidence level), when it expires, and how many times it has been given. It passed the citation check when it was made.

Not kept: the question, who asked, or anything from a conversation. The table has no user column, and a test fails if the question's text appears in it.

Declined questions ("the documents do not cover this") are kept too: they cost a model call like any other, and are often the ones a whole class asks.

## What is never answered from the cache

- **Follow-up questions.** What "explain that more simply" means depends on the conversation. Only a question with no earlier turns is looked up.
- **Failed answers.** An error is not kept.
- **Anything, when the cache cannot be used.** If the application database cannot be read or written, the question is answered the ordinary way and the log has `cache: could not be read (…)`. The cache never turns an answer into an error.

## How a bad answer leaves

- **A thumbs-down removes it.** When anyone rates an answer down, the entry it was, or came from, is deleted, so the next person who asks gets a fresh answer. A thumbs-up changes nothing.
- **It expires**, after `AIPM_API_CACHE_TTL_S` seconds (default 86,400, one day; at most 30 days).
- **The corpus changes**: a document approved, withdrawn or re-ingested with a different number of chunks changes the key. The count is re-read at most every 15 seconds.
- **By hand**: `DELETE FROM answer_cache;` in the application database empties it. That is always safe.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `AIPM_API_CACHE_TTL_S` | `86400` | How long an answer is kept, in seconds. `0` turns the cache off. |

The cache needs the application database; without one it is off.

## What a client sees

Nothing new. The response has the same shape, and a kept answer is stored in the asker's conversation as their own message, with its own `message_id`, so history and feedback work as usual. Two things differ and are allowed by the contract:

- On `POST /ask/events`, a kept answer's stream is the `searching` stage followed by `answer`; there is no `reading`, `writing` or `checking_citations`, because none happened.
- A kept answer does not count towards the asker's hourly or daily limit and is never refused as `busy`.

The server log has `cache=hit`, `cache=miss` or `cache=off` on each answer line.

## Known limits

- **Only exact repeats.** A question that means the same in other words is a different key. Matching by meaning would risk giving an answer to a question that was not asked.
- **The corpus is identified by two counts.** A document replaced by another with exactly the same number of chunks, with nothing else changing, is not noticed until entries expire. Empty the table after such an edit, or lower the TTL.
- **A cached answer is the model's answer at the time.** With a fallback provider, an answer the fallback wrote is kept under the first model's name and served until it expires or is rated down.
- **A thumbs-down from one student removes an answer for everyone.** That is the cautious direction; it costs one model call.
- **Savings are not measured yet.** `hits` in the table counts them: `SELECT count(*), sum(hits) FROM answer_cache;`.
