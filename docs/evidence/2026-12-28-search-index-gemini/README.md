# The same 60 questions with Gemini embeddings

The [offline comparison](../2026-12-27-search-index/README.md) used a word count in place of the
production embedder. On 2026-12-28 the same 60 questions were asked once with the embeddings the app
uses in production (Gemini, 768 numbers). The questions, labels and documents had not changed.

Later that day the app changed the text it embeds, so "now" below means before that change. The
[next run](../2026-12-28-search-format/README.md) has the current numbers.

## Result

Right document among the first 3 results (recall@3). An answer is early in the first 2,000
characters, in the middle between 2,000 and 5,000, or late after 5,000. 20 questions each.

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Keyword | 39 | 15 | 16 | 8 |
| Vector, first 2,000 characters (before) | 38 | 19 | 10 | 9 |
| Vector, whole document (now) | 43 | 19 | 9 | 15 |
| Hybrid, first 2,000 characters (before) | 45 | 19 | 16 | 10 |
| Hybrid, whole document (now) | 48 | 19 | 15 | 14 |
| Keyword, if it read the whole text (not in the app) | 46 | 15 | 16 | 15 |

Questions where the document was found and the full answer sentence is in the returned text:

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Keyword | 27 | 15 | 12 | 0 |
| Vector, first 2,000 characters (before) | 19 | 19 | 0 | 0 |
| Vector, whole document (now) | 24 | 17 | 0 | 7 |
| Hybrid, first 2,000 characters (before) | 31 | 19 | 12 | 0 |
| Hybrid, whole document (now) | 34 | 17 | 11 | 6 |
| Keyword, if it read the whole text (not in the app) | 38 | 15 | 12 | 11 |

Recall@3 by the kind of question, 15 each:

| Search | Exact | Plain | Paraphrase | Named |
|---|---|---|---|---|
| Keyword | 10 | 12 | 2 | 15 |
| Vector, first 2,000 characters (before) | 5 | 10 | 8 | 15 |
| Vector, whole document (now) | 8 | 13 | 7 | 15 |
| Hybrid, first 2,000 characters (before) | 10 | 12 | 8 | 15 |
| Hybrid, whole document (now) | 12 | 14 | 7 | 15 |
| Keyword, if it read the whole text (not in the app) | 15 | 15 | 1 | 15 |

## What it shows

- **Late answers are now returned.** Hybrid search gives the answer text for 6 of the 20 late
  questions and vector search for 7. Before, both gave none.
- **The rest is close.** Hybrid search found 48 documents instead of 45. A difference of 2 or 3
  questions on this set means nothing.
- **Vector search alone returns no middle answer.** In 15 of those 20 questions the piece of the
  right document nearest to the question is its opening, which holds the title and the names. The
  piece with the answer was the nearest in 2 of the 20 and the second nearest in 8. Hybrid search
  returns 11 of the 20, through keywords.
- **Meaning is matched, up to a point.** The questions that share no word with the answer find 7 or
  8 of 15 documents. The stand-in embedder found 0 to 3.
- **Keyword search over the whole text still returns the answer most often**, 38 of 60. The app reads
  only the first 5,000 characters of each record for keywords.

## The size of a request

One request with 100 pieces, 199,817 characters in all, was accepted and returned 100 different
vectors. Google's page gives a limit of 8,192 input tokens without saying whether it is for a text or
for a request. This request was well past it in total, so it does not hold for the request as a whole.

The key was on the free tier, which refused further requests with HTTP 429 after 30,000 tokens in a
minute. The missing requests were sent again after the wait that Gemini asked for.

## Limits

- One run, on synthetic text written by the same AI agent that wrote the questions and the index. The
  other limits of the [offline comparison](../2026-12-27-search-index/README.md#limits) hold here too.
- The requests named `gemini-embedding-2-preview`. Google
  [routes that name](https://ai.google.dev/gemini-api/docs/deprecations) to `gemini-embedding-2` since
  2026-11-06, and the refusals named `gemini-embedding-2`. The app now asks for that name.
- The requests were sent by a separate script that called the app's embedder. The vectors were then
  put through `scripts/eval_search_index.py --live` without the network, and every result was the
  same. That mode itself has not been run against Gemini.
- No answer was generated, so nothing here says whether the agent answers correctly.

## Reproduce

Needs `GEMINI_API_KEY` and an empty local database with pgvector. It sends about 840,000 characters in
240 requests, which can cost money. Since the text format changed, the script adds rows for it. The rows
on this page are still made with plain text.

```bash
createdb docextract_test_search
python scripts/eval_search_index.py --live \
  --database-url postgresql+asyncpg://USER@localhost/docextract_test_search \
  --out results.json
```

- [results.json](results.json): the rank of the right document and whether the text holds the answer,
  for every question and search.
