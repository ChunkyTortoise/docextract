# Google's search text format for gemini-embedding-2

`gemini-embedding-2` has no `task_type` setting. Google's page asks for the task to be
[written into the text](https://ai.google.dev/gemini-api/docs/embeddings) instead. The app sent plain
text with a `task_type`. Since this change it sends:

- for each piece of a document: `title: {opening} | text: {piece}`. The opening is the first 150
  characters of the stored text on one line, cut at a word. It is taken after redaction.
- for each question: `task: search result | query: {question}`

The stored text of a piece does not change. Only what is embedded does.

**The hybrid numbers are for the agent's search.** It merges vector search with a keyword search over all
records. `GET /records/search?mode=hybrid` works differently: it looks for keywords only in the records
that vector search returned, so it cannot find a document that vector search missed. That route uses
vector search unless a mode is given, and so do the Streamlit page and the MCP server. It returns
records without a passage, so of the tables below only the vector rows for the right document say
something about it.

## Result

The [same 60 questions and 40 synthetic documents](../2026-12-28-search-index-gemini/README.md) as before,
with Gemini embeddings on the free tier. An answer is early in the first 2,000 characters, in the
middle between 2,000 and 5,000, or late after 5,000. 20 questions each.

Questions where the document is in the first 3 results and the full answer sentence is in the
returned text:

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Vector, plain text (before) | 24 | 17 | 0 | 7 |
| Vector, only the question formatted | 26 | 12 | 5 | 9 |
| Vector, title and question format (now) | 37 | 17 | 9 | 11 |
| Hybrid, plain text (before) | 34 | 17 | 11 | 6 |
| Hybrid, only the question formatted | 39 | 16 | 14 | 9 |
| Hybrid, title and question format (now) | 44 | 18 | 15 | 11 |

Right document among the first 3 results (recall@3):

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Vector, plain text (before) | 43 | 19 | 9 | 15 |
| Vector, only the question formatted | 42 | 15 | 11 | 16 |
| Vector, title and question format (now) | 48 | 18 | 14 | 16 |
| Hybrid, plain text (before) | 48 | 19 | 15 | 14 |
| Hybrid, only the question formatted | 53 | 19 | 18 | 16 |
| Hybrid, title and question format (now) | 54 | 19 | 19 | 16 |

Answer in the returned text by the kind of question, 15 each:

| Search | Exact | Plain | Paraphrase | Named |
|---|---|---|---|---|
| Vector, plain text (before) | 7 | 10 | 2 | 5 |
| Vector, only the question formatted | 5 | 12 | 4 | 5 |
| Vector, title and question format (now) | 5 | 14 | 7 | 11 |
| Hybrid, plain text (before) | 11 | 14 | 2 | 7 |
| Hybrid, only the question formatted | 13 | 15 | 4 | 7 |
| Hybrid, title and question format (now) | 11 | 14 | 7 | 12 |

- **Hybrid search returns the answer for 44 questions instead of 34.** 11 were gained and 1 was lost.
- **Most of the gain is in questions about meaning and names.** Paraphrases went from 2 to 7, and
  questions that name a party from 7 to 12.
- **Vector search on exact codes got worse**, from 7 to 5 of 15 for the answer and from 8 to 6 for the
  document. Hybrid search stayed at 11 and 12, through keywords.
- **The title helps with names and costs some codes.** With only the question formatted, hybrid search
  returned 13 answers to exact codes, and 11 once the title was added.

## The rule

Written down before any request was sent: change the app only if hybrid search returns the answer for
at least 5 more questions, loses at most 2 documents, and vector search returns more of the 20 middle
answers. The results were 10 more, 6 more documents, and 9 instead of 0. Four other variants were
measured to see which part works, not to choose from. Hybrid search returned the answer for 39 with only
the question formatted, 41 with only the title, 41 with `title: none` and the question format, and 42
with the title and Google's format for question answering. The gap between 44 and those is too small to
say that the real title beats `title: none`. Only the first of the four is in the files below.

## Documents indexed before this change

They keep the vectors of their plain text. Nothing embeds them again. New questions are in the new
format, so for documents that were indexed in pieces the rows "only the question formatted" apply. The agent's hybrid
search is better than before for them (39 against 34). Vector search is about the same in all (26
against 24), but **returns fewer early answers, 12 against 17**, and finds fewer of their
documents, 15 against 19. `/records/search` depends on vector search in both vector and hybrid mode, and
so do the Streamlit page and the MCP server. A collection that holds both kinds of documents
has not been measured. Neither have new questions against the oldest documents, from before migration
016, which have one vector of their first 2,000 characters. To embed a document in the new format, upload the file again with
`?force=true`, which adds a second document and leaves the first in place.

## Limits

- 60 questions on synthetic text, written by the same AI agent that wrote the documents and the
  index. A difference of 2 or 3 questions means nothing, which includes the loss on exact codes.
- **The documents suit a title.** Each opens with its kind and the names of its parties. A scan that
  opens with a letterhead or a blank form would give a title that says less.
- The questions are the same ones the earlier index was measured on. No new questions were held back.
- The plain vectors were made with the `task_type` the app sent then and under the model's preview
  name. The new ones were made without either.
- The vectors were made once, by a separate script that wrote the format itself, with 50 pieces in a
  request. They were then put through the changed app code without the network: every text the app
  asked for had been embedded, and all 360 results were the same. The changed app has not been run
  against Gemini. A full request of 100 pieces now has up to 216,600 characters, and the largest one
  tried had 199,817.
- Each piece sends up to 166 more characters, about 8% more for a full piece.
- No answer was generated, so nothing here says whether the agent answers correctly.

## With the stand-in embedder

The [offline comparison](../2026-12-27-search-index/README.md) counts shared words. To it the format
is only extra words in every text, so it cannot show the gain, and vector search gets worse:

| Right document in the first 3 | Plain text | Title and question format |
|---|---|---|
| Vector | 38 | 32 |
| Hybrid | 43 | 43 |

With the answer in the returned text, vector search went from 33 to 26 and hybrid search from 33 to 34.

## Reproduce

Without a model call, on an empty local database with pgvector. This gives the stand-in numbers:

```bash
createdb docextract_test_search
python scripts/eval_search_index.py \
  --database-url postgresql+asyncpg://USER@localhost/docextract_test_search \
  --out results.json
```

With `--live` and `GEMINI_API_KEY` it uses Gemini. That sends 838,100 characters in 240 requests and can
cost money. The plain rows may then differ a little, because the script no longer sends the `task_type`
and the preview name they were made with.

- [results.json](results.json): Gemini, the rank of the right document and whether the text holds the
  answer, for every question and search.
- [results-stand-in.json](results-stand-in.json): the same with the stand-in embedder.
