# Search over whole documents, 60 labelled questions

On 2026-12-27 vector search was changed to index the whole text of a document instead of its first
2,000 characters. This run compares the two indexes and keyword search on 40 synthetic documents.
No model was called and nothing was spent.

**These numbers do not measure the production embeddings.** The app embeds with Gemini. This run
uses a word count hashed into 768 numbers, which sees shared words and nothing else. It shows how
much of a document the index reaches and what cutting a document into pieces costs. It says nothing
about how well Gemini matches meaning. A [later run](../2026-12-28-search-index-gemini/README.md)
asks the same questions with Gemini.

## Result

Right document among the first 3 results (recall@3). An answer is early in the first 2,000
characters, in the middle between 2,000 and 5,000, or late after 5,000. 20 questions each.

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Keyword | 39 | 15 | 16 | 8 |
| Vector, first 2,000 characters (before) | 26 | 16 | 4 | 6 |
| Vector, whole document (now) | 38 | 15 | 12 | 11 |
| Hybrid, first 2,000 characters (before) | 37 | 15 | 13 | 9 |
| Hybrid, whole document (now) | 43 | 15 | 15 | 13 |
| Keyword, if it read the whole text (not in the app) | 46 | 15 | 16 | 15 |

Finding the document is not enough: the passage handed to the model must hold the answer. This
counts the questions where the document was found and the full answer sentence is in the returned
text.

| Search | All 60 | Early | Middle | Late |
|---|---|---|---|---|
| Keyword | 27 | 15 | 12 | 0 |
| Vector, first 2,000 characters (before) | 16 | 16 | 0 | 0 |
| Vector, whole document (now) | 33 | 15 | 10 | 8 |
| Hybrid, first 2,000 characters (before) | 24 | 15 | 9 | 0 |
| Hybrid, whole document (now) | 33 | 15 | 11 | 7 |
| Keyword, if it read the whole text (not in the app) | 38 | 15 | 12 | 11 |

Recall@3 by the kind of question, 15 each:

| Search | Exact | Plain | Paraphrase | Named |
|---|---|---|---|---|
| Keyword | 10 | 12 | 2 | 15 |
| Vector, first 2,000 characters (before) | 6 | 5 | 2 | 13 |
| Vector, whole document (now) | 14 | 15 | 0 | 9 |
| Hybrid, first 2,000 characters (before) | 10 | 9 | 3 | 15 |
| Hybrid, whole document (now) | 13 | 14 | 2 | 14 |
| Keyword, if it read the whole text (not in the app) | 15 | 15 | 1 | 15 |

- **Exact** asks for a code that is printed once.
- **Plain** reuses the words of the answer sentence.
- **Paraphrase** shares no word with the answer sentence, apart from stop words.
- **Named** names a party and asks for a clause that 7 other documents have with another value.

## What it shows

- The whole-document index finds answers the old one could not: 8 late answers came back in the
  text instead of 0, and 10 middle ones instead of 0.
- Vector search alone does not beat keyword search here: 38 against 39 documents found. Hybrid
  search does, with 43.
- Pieces lose the name of the document. A late clause stands in a piece that does not say whose
  contract it is, so vector search found 9 named documents, down from 13. This comes from cutting
  the text, so it is likely with a real embedder too. Hybrid search made up for most of it (14 of 15).
- For 7 of the 15 named questions, hybrid search finds the right document but returns text without the
  clause that was asked for.
- Keyword search reads only the first 5,000 characters of a record. Reading the whole text would
  have found 46 documents, more than any search the app has.

## Where each search fails

- **Keyword:** 13 of the 15 paraphrases, and the codes and plain questions whose answer stands after
  character 5,000 (5 of 5 codes, 3 of 5 plain ones).
- **Vector, first 2,000 characters:** nearly every question about later text. The 10 later documents
  it found came from the names in the opening or from chance.
- **Vector, whole document:** all 15 paraphrases, 6 named questions, and 1 code. That code,
  `AS-7720-Q`, lost to words that hash to the same number, a fault of the stand-in embedder.
- **Hybrid, whole document:** 13 paraphrases, 1 named question, 2 codes and 1 plain question.

The paraphrase column is no result. With no shared word every document is equally far away, so a hit
is chance. That column needs a real embedding model.

## Limits

- 60 questions on synthetic text, written by the same AI agent that wrote the documents and the
  index. A difference of 2 or 3 questions means nothing.
- All documents are 8,063 to 8,331 characters long, 5 pieces each. The collection is 40 documents, 5
  families of 8 with the same clauses. Larger collections are harder.
- Every search ran on the current code. Before this change the agent also cut each result to its
  first 400 or 500 characters, so the rows marked "before" are kinder than the old release was.
- An answer counts only when the whole sentence is in the text. `VTX-90417-K` was found, in a piece
  that ends before the sentence does.
- No answer was generated, so nothing here says whether the agent answers correctly.
- The script's tables have no HNSW index, so this measures exact search, not the approximate search
  of a migrated database.

## Order of work

The questions, labels and documents were committed before the first run and have not changed since.
After the first run, equal scores in hybrid search were given a fixed order in the app, because two
runs differed, and the script gave the records fixed creation times. Hybrid search on the first
2,000 characters went from 38 to 37 documents found and from 25 to 24 answers in the text. The other
totals stayed the same. Three runs after that gave identical files.

## Reproduce

About 7 seconds, on an empty local database with pgvector. Recorded on PostgreSQL 18.7 with pgvector
0.8.7. Everything runs in one transaction that is rolled back. Since 2026-12-28 the script also prints
rows for the [current text format](../2026-12-28-search-format/README.md). The rows here do not change.

```bash
createdb docextract_test_search
python scripts/eval_search_index.py \
  --database-url postgresql+asyncpg://USER@localhost/docextract_test_search \
  --out results.json
```

- [results.json](results.json): the rank of the right document and whether the text holds the answer,
  for every question and search.
- [evals/search_index](../../../evals/search_index): the documents and the questions with their labels.
