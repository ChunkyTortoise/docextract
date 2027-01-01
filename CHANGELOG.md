# Changelog

## [Unreleased]

### Fixed

- **A photo that gave almost no text is read a third time.** Faint print was erased when dark things
  around the paper moved the point at which Tesseract splits ink from paper, and a patterned table
  was taken for text. The third reading uses local contrast and looks for single words. It
  is kept only if it finds at least 30 confident letters, and the record then always goes to review.
  Checked with local OCR only, no model call: 2 of the 30 recorded receipt photos change, and right
  words on them go from 11 to 20 of 41. Both were filed as "unknown" in the second live run. The
  third such receipt prints zeros with a slash, which Tesseract reads as 6 or 8, and is not fixed.
  The published results stay as they were.
- **Two amount mistakes from the live runs are put right where the document proves them.** An invoice
  that prints a net amount due no longer keeps the gross amount as its total when the model exchanged
  the two. A receipt amount printed as `40.000` in rupiah is stored as 40,000, not 40. Each change
  sends the record to review with the rule `AMOUNT_CORRECTED`. Tested on saved answers only: 4 of the
  60 recorded documents change, all four to the total in the answer key. The published results stay
  as they were, and no new live run was made.
- **Agent search tells an outage apart from nothing found.** A model that is down, refuses or replies
  with nothing gives `degraded` with reason `model_unavailable`, not the answer `{}`. A search that
  errors and leaves no passages gives `search_unavailable`, not "nothing found". Passages already
  retrieved are still shown when the model fails. Error text from a failed tool is no longer put in
  the reasoning trace, and the Agent Trace page shows a degraded answer as a warning.

### Added

- **Invoice and purchase order comparison.** `scripts/compare_invoice_po.py` lists price, quantity
  and missing-line differences as CSV, from extracted JSON or from PDFs. It never approves an
  invoice, and undecided invoice lines are marked for a person, including one item code with
  conflicting sizes or descriptions. A PDF that cannot be read into the schema is an error (exit 2).
  Lines that look like cases on one document and pieces on the other (equal line amounts, or a whole
  pack size, billing at most 10% above the order) are marked for a person with both amounts shown.
  The extra billed on a line is never more than its printed total, or than quantity times price when
  the two conflict and that is higher. Notes left by the reader of a PDF are listed as warnings.
- **One-page example of the comparison** in `examples/invoice_po/demo.html`, built from the made-up
  documents by `scripts/render_invoice_po_demo.py`.
- **First live run of the comparison from PDF.** Five made-up pairs in one simple layout all gave
  the expected result ([results and limits](docs/evidence/invoice-po-pdf-check/README.md)).
  Accuracy on real invoices is still not measured.
- **Search measured with Gemini embeddings.** The same 60 questions, asked once with the production
  embedder. Hybrid search found the right document in the first 3 results for 48 of 60, against 45
  with the old index, and returned the text of 6 of 20 late answers, against none
  ([results](docs/evidence/2026-12-28-search-index-gemini/README.md)).
- **Offline search comparison.** 60 labelled questions about 40 synthetic documents, asked through the
  app's keyword, vector and hybrid search with a stand-in embedder and no model calls. Hybrid search
  over whole documents found 43 of 60 in the first 3 results, up from 37
  ([results](docs/evidence/2026-12-27-search-index/README.md)).
- **Second recorded live run.** With the ISO date prompt, Claude Sonnet 5.6 scored 0.9308 on the same
  72 cases, up from 0.9112. One case failed because the correction pass wrote a currency the schema
  rejects ([results](docs/evidence/recorded-sonnet-5-6-iso-dates/README.md)).
- **First recorded live run.** Claude Sonnet 5.6 scored 0.9112 on the 72 lookup cases, with every
  request and response saved in
  [docs/evidence/recorded-sonnet-5-6](docs/evidence/recorded-sonnet-5-6/README.md).
- **Request settings for models that always think** (Sonnet 5.5 and 5.6, Opus 5.5 and 5.6): no
  forced tool call, room for thinking in `max_tokens`, and an explicit effort level.

### Changed

- **A changed extraction prompt, schema or model needs a new recording.** The required `test` check
  replays the 72 recorded cases through the current code and matches each answer to a hash of its
  request. The recorded answers score 0.9357 this way, against 0.9308 in the run itself, because the
  code now refuses the currency that broke one case. That is a replay, not a new model result.
- **The 0.03 drop rule of the fixture replay is gone.** With a baseline of 0.86218 it could only fire
  below 0.8322, and the 0.85 floor fails first.
- **Text is embedded in the format Google recommends for `gemini-embedding-2`.** Each piece is embedded
  with the opening of its document as a title, and each question with its task. On 60 synthetic
  questions the agent's hybrid search returned the answer text for 44, up from 34. Vector search
  alone found exact codes less often, 5 of 15 against 7. Stored text does not change. Documents
  indexed earlier keep their vectors, and vector search returns fewer of their early answers than
  before. `/records/search` depends on vector search in hybrid mode too
  ([results](docs/evidence/2026-12-28-search-format/README.md)).
- **Shorter README with an animated hero.** It opens with what the service does and a link to the
  hosted demo. The full results table, evaluation detail and known limits moved to
  `docs/evidence-and-limits.md`.
- **Dates are asked for as YYYY-MM-DD.** The extraction prompt asked for dates exactly as printed,
  while the date checks read only ISO dates and skipped the rest. A date whose day and month
  cannot be told apart is still copied as printed.

### Fixed

- **Corrected values are what the API returns.** The record list, record search, single record and
  job record responses showed the value from before a review correction. `extracted_data` now has
  the corrections applied, as the JSON export already did. The extraction as it was is in the new
  `original_data` field, which is null for a record with no correction, and the list, search and job
  record responses now carry `corrected_data` too. With PII redaction on, a correction is redacted
  before it is read as a number, in the export as well.
- **The document type chosen at upload is now used.** `document_type_override`, the type menu on the
  upload page and the MCP `doc_type_hint` were saved on the job, but the worker never read them and
  always classified the document itself. A chosen type now decides the schema and skips the
  classifier call. With no choice, or no text in the document, it still classifies. An unrecognized
  type is refused with 422 and the list of valid names; before, it was accepted and ignored.
  Uploading a file that is already stored still returns its existing job, whatever type is chosen,
  unless `force=true` is set.
- **Long documents are read up to 60,000 characters, not 8,000.** Six of the 15 invoices in the held-out
  run were longer than 8,000 characters, and three lost their total that way. The longest had 23,865. A document
  over 8,000 characters also gets room for a longer answer. Shorter documents send the same request as before,
  and all 72 recorded requests still match. Not yet measured on a live model.
- **An answer that reaches the output limit goes to review.** Before, it failed the whole job.
- **An extraction that runs out of time goes to review.** Both passes, with their retries, end at 80% of
  `job_timeout_seconds` (240 of 300 seconds). Before, the job was stopped by its limit, stored nothing,
  and was run and paid for again.
- **An invoice number that may come from another box goes to review.** The number is looked up in the
  document text. The record is flagged when no place that prints it has an invoice-number label, or
  when such a label stands next to a different number. On the 15 invoices of the live run, now used
  for development, this flags the 4 with a wrong number and none of the 11 with a right one.
- **Words on one line of a scan or photo stay in their printed order.** Words were sorted by their top
  edge, so a tall letter or a low comma moved a word forward. The lines Tesseract reports are now
  kept, and a price that stands apart is joined to the line of its item.
- **Photos with shadows or a dark table around the paper lose less text.** Tesseract splits a picture
  into ink and paper at one brightness, and uneven light moves that point. Such a photo is now read a
  second time with the light evened out, and the reading with more confident letters is kept. On the
  15 receipts of the live run, now used for development, 243 of 377 printed words are read, up from
  178, and 3 receipts still give almost no text. No model was called, so accuracy is not measured.
- **A running job shows its stage, and a cancel no longer waits for it.** The worker kept one database
  transaction and the lock on the job row open across every model call. Each stage is now committed on
  its own, and a PostgreSQL advisory lock per job keeps out a second delivery and a delete. A
  cancelled job stores no record, but the model calls of the stage that is running are still paid for.
  Cancelling a job that finished in `needs_review` now answers 409; before, it overwrote the status.
  Traces of failed jobs are now kept. A connection pooler in transaction mode would break the lock.
- **A document that was not read to the end goes to review.** Extraction reads the first 8,000
  characters of the text and 100 pages of a PDF. Before, an invoice whose total came later could be
  stored as `passed` with no total. The record now goes to review, `review_reason` says how much was
  read, and `GET /jobs/{id}/record` (also used by the MCP server) returns that reason. The optional
  reflection pass read 4,000 characters and could replace the whole answer; it now reads what the
  first pass read. `/extract/structured` reports in `review_notes` when a text fills the 5,000
  characters it reads. Records stored earlier are not changed.
- **The eval can now report a wrong total and a wrong confidence.** A number up to 1% off earned full
  credit; it now has to match exactly. The calibration report compared the score with itself, so
  its Brier score was always 0; it now uses the confidence the model gave, or says "not available".
  The 28-file replay score is 0.8622, down from 0.8652, and its baseline is reset to match. The two
  recorded live runs keep 0.9308 and 0.9112
  ([results](docs/evidence/recorded-sonnet-5-6-iso-dates/README.md)).
- **A scan with a little typed text on it is read.** A typed page number, fax header or stamp on a
  scanned PDF page made the whole page count as text, so OCR was skipped and the scan was lost. Such
  a page now goes to OCR and keeps its typed text. The OCR text comes after all typed text, in an
  email after that of every attachment, so it cannot push typed text past the 8,000 characters the
  model reads. A text page with a logo does not go to OCR, and a scan that already has a hidden text
  layer is not read twice. OCR of such a page runs last and only while the page limit in pixels and
  half of the parse time left allow it. A page it cannot read keeps its typed text, and the record
  goes to review with the page numbers in `review_reason`. Documents stored earlier are not changed.
- **A job waits when Gemini's per-minute limit refuses an embedding request.** Before, the job failed
  after its extraction had been paid for. It now waits as long as Gemini asks, up to 90 seconds per
  document and never past its own time limit. A daily limit and a search still fail at once.
- **The embedding model is `gemini-embedding-2`.** Google retired the preview name on 2026-11-06 and
  routes it to this model, so results do not change. Embeddings stored before that date were made by
  the preview, and how they compare with new ones has not been measured.
- **Scanned pages are no longer turned on their side before OCR.** The step that straightens a scan
  turned most upright pages on off-white or dark paper by 90 degrees, and turned pages tilted a few
  degrees further the wrong way, so OCR returned unreadable text. It now measures the tilt of the
  rows of text, corrects 0.5 to 10 degrees, and leaves upright, blank and noisy pages alone. Checked
  on generated pages; not yet measured on real scans. A page scanned sideways is still not corrected.
- **Vector search covers whole documents.** Only the first 2,000 characters of a document were
  embedded, so an answer further down could not be found by meaning. The text is now embedded in
  overlapping pieces, up to 200 per document (about 360,000 characters). Vector, keyword and hybrid
  search return each record once. The agent's search tools give the text that matches with it.
  `/records/search` gives the record and its similarity, with no passage. The agent's graph search
  can return several hits for one record. With `PII_REDACTION_ENABLED` on, SSN, card, phone and
  email patterns are redacted before the text is cut, and the redacted text still goes to the
  embedding provider. When it is off, the whole document's text, up to the 200 pieces, goes to the
  embedding provider and into the stored pieces, where before it was the first 2,000 characters.
  On or off, classification and extraction always send the unredacted text to the model. Migration
  016 lets a record have several embeddings and must be applied before the new worker or search code
  starts. Documents indexed earlier are not embedded again and are still found by their first 2,000
  characters.
- **Answers send more text to the model.** The agent used to read the first 400 or 500 characters of
  a result. Its evaluate, answer and synthesis steps now read the matching text whole, and for vector,
  keyword and hybrid results the first 300 characters of the document too. The evaluation prompt holds
  at most about 32,000 characters of results, up from about 2,000.
- **Long parsed text no longer times out.** A document whose parsed text passed about 64 KB failed
  with "Parsing time budget exhausted". Redacting emails now takes time proportional to the text
  length, where one long unbroken string could freeze the worker.
- **A NUL character in a document's text or tables no longer fails a job.** It is removed from both.
  A NUL in the model's output still fails the job.
- **Hybrid search returns equal scores in a fixed order.** The order of results with the same score
  could change each time the service started.
- **Deleting a processed document works.** It returned 500 after removing the stored file. It now
  deletes the rows in one transaction, then the file, and returns 409 while a worker is on the document.
- **The answer key of the 72 lookup cases fits the schemas and the printed text.** All 72 were
  checked and 63 changed. 45 keys used old
  field names, and others left out printed values. Every change is in
  [docs/evidence/2026-12-24-answer-key](docs/evidence/2026-12-24-answer-key/README.md). The replay
  fixtures did not change and leave out many of those values, so they score 0.8652 against this key,
  down from 0.9551. The baseline is reset to match; the 0.85 floor and the 0.03 tolerance are not.
- **A document with no recognized type goes to review.** Its job used to fail with a `TypeError`,
  because the extraction call had no schema to ask for. Now no extraction call is made, and the
  record is stored with its text and the reason. When classification fails on an API error or a
  broken prompt template, the job fails with that error, because no model has read the document.
  A classifier confidence that is not a number counts as 0.
- **The low-confidence correction pass runs again.** With the installed Instructor client the
  second call raised a `TypeError` that was logged and swallowed, so no correction was applied.
  A test now runs both passes through the real client on a fake transport.
- **A corrected value the schema rejects no longer spoils a valid answer.** The correction pass could
  set a currency to `$`, and the whole answer was then marked invalid. Now only that change is
  dropped, the first extraction is kept for the field, and the record goes to review with the field
  named. Corrections that are not a set of fields are not used either.
- **A bad correction no longer fails the job.** A number returned as text is stored as a number. The
  correction pass now reads the same text as the first pass, so it cannot drop rows it never saw.
  Business rules run only on data that fits the schema, so a wrong type in any field cannot stop
  the job.
- **A correction can no longer remove rows unnoticed.** A correction that was cut off, or a corrected
  list with fewer rows or missing columns, is not used. The first extraction is kept and the record
  goes to review. The correction pass may now write as many tokens as the first pass.
- **The docs now say when extraction uses Haiku.** Classification falls back to Sonnet and the
  correction pass falls back to Haiku; an error in the first extraction pass fails the job. Both
  extraction passes share one breaker, so after repeated correction errors on Sonnet, first passes
  also go to Haiku until the breaker lets Sonnet be tried again.
- **A document that breaks a business rule goes to review.** Its job used to finish as
  completed, with the failure only in the validation errors. Now the message is also in the review
  reason. An invoice with no subtotal is not checked against 0.
- **Receipt totals count tax and tip.** Item prices may leave the tax out or already include it. A
  receipt with a discount still goes to review, because the schema has no field for it.
- **A bank statement is balanced only when both totals were read.** A missing credit or debit total
  counted as 0 and made a correct statement look wrong. A debit total printed as a negative number
  still counts as money out.
- **The JSON export carries reviewer corrections** and the validation status of each record. A
  corrected number typed as text is exported as a number.
- **One record is one search result** when vector and keyword search both find it, with its longest
  text. The two searches number their results differently, so the match was never made.
- **The agent's graph search works with a document scope.** It compared record ids with document
  ids, so a scoped search found nothing. Results now name their document, and the first chunks of
  different documents are no longer dropped as duplicates.
- **A wrong-type invoice date goes to review.** It was turned into text and stored as the date.
- **The benchmark and eval scripts count output that fails the schema as an error.** They no
  longer write a replay fixture for it, and the benchmark does not count it as straight-through.
- **Output that never validates goes to review.** The extractor looked for an exception name that
  Instructor does not use, so the job failed. API errors still fail the job.
- **The recorded run checks its answer key first.** It refuses to start while a perfect answer
  could score below 1.0.
- **A record with a value the document does not print goes to review.** Header identifiers, dates
  and money amounts are looked up in the text. A value that is found may still come from the wrong
  box. An invoice with no number or total, a receipt or purchase order with no total, and an invoice
  whose lines do not add up go to review too. Records stored earlier are not changed
  ([replay and false alarms](docs/evidence/2026-12-29-review-routing/README.md)).

### Changed

- **One price table.** Metrics, the eval comparison table and the cache benchmark read
  `app/services/cost_tracker.py`, checked against the published prices on 2026-12-23.
  Haiku 4.5 is 1.00/5.00 USD per million tokens and Opus 4.6 is 5.00/25.00.
- **A model with no listed price is unpriced, not free.** `/api/v1/metrics/llm` returns null for its
  cost and names it in `unpriced_models`; `total_cost_usd` covers priced models only.
- **Webhook `event` values now derive from final job status.** The success-path
  webhook previously always emitted `"event": "job.completed"`. It now emits
  `"event": "job.<status>"` where `<status>` is the final job status string
  (`job.completed` on success — backward compatible — or `job.needs_review`
  when schema validation, business-rule validation, or guardrails route the
  extraction to the review lifecycle). The payload `status` field changes the
  same way. The `job.failed` status is set by the worker's failure handler and
  is not emitted as a webhook event. Downstream consumers matching exactly
  `job.completed` should also accept `job.needs_review` (and treat any
  `job.*` value as the final job status).
- **The eval scorer now counts invented and missing data as wrong.** List rows match one to one,
  and a missing row, an extra row, an unexpected field or a value where null was expected earns
  nothing. The same 28 fixtures score 0.9551, down from 0.9555.
- **The replay score is described as a regression test for the scorer, on 28 fixture files**, not as
  model accuracy, because the origin of those files is unconfirmed. The replay scripts now print
  "field score" and "unsupported-value rate". No score, floor or fixture file changed.
- **`schema_valid` describes the final extraction.** It is checked again after the correction and
  reflection passes, so a record they break goes to review.
- **The eval gate writes the real `drift_detected` value** instead of always `false`. The alert step
  still needs a workflow change to run after a failed gate.
- **New `scripts/eval_schema_replay.py`** checks stored predictions against the production schemas
  (27 of 28 pass; `invoice_02` is a named known failure).
