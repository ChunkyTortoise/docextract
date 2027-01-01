"""Two-pass Claude document extraction service."""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any, get_args

import anthropic
import instructor
import structlog
from anthropic import AsyncAnthropic
from pydantic import BaseModel, Field, ValidationError, create_model

from app.config import settings
from app.schemas.citations import CitationGrounding, ExtractionCitation
from app.schemas.document_types import DOCUMENT_TYPE_MAP
from app.services import injection_guard
from app.services.amount_fixes import correct_amounts
from app.services.llm_response import request_kwargs, text_of, tool_instruction
from app.services.prompt_config import config as prompt_config
from app.services.response_validator import validation_messages

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.model_router import ModelRouter

logger = structlog.get_logger(__name__)


class InvalidExtractionError(ValueError):
    """The model's output does not fit the schema of its document type."""


@dataclass
class ExtractionResult:
    data: dict[str, Any]
    confidence: float
    corrections_applied: bool = False
    raw_response: str = ""
    schema_valid: bool = True
    validation_errors: list[str] = field(default_factory=list)
    model_used: str = ""
    grounding: CitationGrounding | None = None
    reflection_applied: bool = False
    # Reasons a person should look at this record even when the data fits the schema.
    review_notes: list[str] = field(default_factory=list)
    # The ones among them that say part of the document was not read.
    cut_notes: list[str] = field(default_factory=list)
    # The ones among them that say an amount was changed after the model's answer.
    amount_notes: list[str] = field(default_factory=list)

    def require_valid(self) -> ExtractionResult:
        """Return self, or raise when the data does not fit the schema.

        For callers that score an extraction and have no review step.
        """
        if not self.schema_valid:
            raise InvalidExtractionError("; ".join(self.validation_errors) or "schema check failed")
        return self


# Field the model fills in on the typed (Instructor) path. Pydantic drops leading-underscore
# names, so a `_confidence` key can never come back through a response model; this one can.
CONFIDENCE_FIELD = "extraction_confidence"


@cache
def with_confidence(schema_class: type[BaseModel]) -> type[BaseModel]:
    """Subclass of *schema_class* with a required, typed 0-1 confidence field.

    The Instructor response model, so the model returns its own confidence and the
    low-confidence correction pass can trigger on the typed path.
    """
    return create_model(  # type: ignore[call-overload]
        f"{schema_class.__name__}WithConfidence",
        __base__=schema_class,
        **{
            CONFIDENCE_FIELD: (
                float,
                Field(
                    ...,
                    ge=0.0,
                    le=1.0,
                    description="Your overall confidence in this extraction, from 0.0 to 1.0.",
                ),
            )
        },
    )


def _retry_failure(error: Exception) -> str | None:
    """Say why every attempt failed validation, or None when *error* is something else.

    Instructor raises InstructorRetryException for output that never validated, but also for
    any API error. Only the first is a bad extraction; the second has to fail the job.
    An answer that reached the output limit is raised as it is, after one attempt.
    TimeoutError comes from the deadline only: the SDK has its own class for a slow connection.
    """
    if isinstance(error, TimeoutError):
        return "The extraction did not finish in time, so nothing was kept"
    if type(error).__name__ == "IncompleteOutputException":
        return "The answer was cut off at the output limit, so none of it was kept"
    if type(error).__name__ not in ("InstructorRetryException", "InstructorRetryError"):
        return None
    attempts = getattr(error, "failed_attempts", None)
    if attempts is None:
        return f"Instructor retry exhausted after 3 attempts: {error}"
    if not attempts or error.__cause__ is not attempts[-1].exception:
        return None
    # str(error) repeats each raw answer, so report the messages only.
    reasons = "; ".join(validation_messages(attempts[-1].exception))
    return f"Instructor retry exhausted after {len(attempts)} attempts: {reasons}"


# Re-exported for backwards compatibility (tests may import these)
EXTRACT_SYSTEM_PROMPT = prompt_config.extract_system_prompt
EXTRACT_PROMPT = prompt_config.extract_prompt


CORRECTION_TOOL = {
    "name": "apply_corrections",
    "description": "Apply corrections to extracted fields that need fixing",
    "input_schema": {
        "type": "object",
        "properties": {
            "corrections": {
                "type": "object",
                "description": "Dictionary of field_name -> corrected_value pairs",
                "additionalProperties": True,
            },
            "reasoning": {
                "type": "string",
                "description": "Brief explanation of what was corrected and why",
            },
        },
        "required": ["corrections"],
    },
}


# Room for the answer. A document over LONG_TEXT_CHARS can list more rows than 4,096 tokens hold.
# Shorter ones keep the request that the recorded runs were made with.
LONG_TEXT_CHARS = 8000
ANSWER_TOKENS = 4096
LONG_ANSWER_TOKENS = 8192  # two answers of this length fit in the time a job has for extraction


def _answer_tokens(text: str) -> int:
    return LONG_ANSWER_TOKENS if len(text) > LONG_TEXT_CHARS else ANSWER_TOKENS


def _time_left(deadline: float | None) -> asyncio.Timeout:
    """Stop the block at *deadline* (time.monotonic) with TimeoutError. None waits for ever."""
    return asyncio.timeout(None if deadline is None else max(0.0, deadline - time.monotonic()))


def _cut_notes(text: str) -> list[str]:
    """Say how much of *text* pass 1 reads, when that is not all of it."""
    limit = prompt_config.params.extract_text_limit
    if not text[limit:].strip():
        return []
    return [
        f"Only the first {limit:,} of {len(text):,} characters were read, "
        "so values after that point may be missing"
    ]


async def extract(
    text: str,
    doc_type: str,
    schema_class: type[BaseModel] | None = None,
    db: AsyncSession | None = None,
    citations: bool = False,
    reflection: bool = False,
    deadline: float | None = None,
) -> ExtractionResult:
    """Two-pass Claude extraction.

    Pass 1: Extract structured data using JSON output format
    Pass 2: Tool-use correction if confidence < threshold

    *deadline* is a time.monotonic() value at which both passes stop. Retries are included, so
    the result says what was read by then instead of the caller's own limit ending it all.
    """
    from app.services.llm_tracer import trace_llm_call
    from app.services.response_validator import validate_extraction
    from app.services.validation_metrics import validation_stats

    if schema_class is None:
        schema_class = DOCUMENT_TYPE_MAP.get(doc_type)
    # Flag known injection markers in the text. Observability
    # only: a hit is logged (pattern names, never document text) and does not
    # block, because the output is sanitized whether or not the scan fires.
    scan_hits = injection_guard.scan(text[: prompt_config.params.extract_text_limit])
    if scan_hits:
        logger.warning(
            "injection_guard scan matched %d pattern(s) for %s: %s",
            len(scan_hits),
            doc_type,
            scan_hits,
        )

    if schema_class is None:
        # There are no fields to ask for, and nothing could check an answer.
        reason = f"No fields were extracted: no schema for document type '{doc_type}'"
        return ExtractionResult(
            data={},
            confidence=0.0,
            schema_valid=False,
            validation_errors=[reason],
        )

    from app.services.model_router import get_shared_router

    cut_notes = _cut_notes(text)
    if cut_notes:
        logger.warning("Text of a %s was cut: %s", doc_type, cut_notes[0])

    # instructor.from_anthropic wraps the client transparently and adds
    # automatic retry on schema validation failure (Pydantic-backed).
    raw_client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    client = instructor.from_anthropic(raw_client)
    # Shared router: breaker cooldowns persist across requests and jobs.
    router = get_shared_router("extract")

    # Inject few-shot correction examples if active learning enabled
    few_shot_prefix = ""
    if settings.active_learning_enabled and db is not None:
        from app.services.correction_store import get_few_shot_examples

        examples = await get_few_shot_examples(db, doc_type, limit=2)
        if examples:
            examples_json = json.dumps(examples, indent=2)
            few_shot_prefix = f"Previous corrections for {doc_type} documents:\n{examples_json}\n\n"

    # Pass 1: Extract using model router with automatic fallback.
    # Instructor handles Pydantic validation and retries (max_retries=3)
    # automatically before raising InstructorRetryException.
    response_model = with_confidence(schema_class)

    async def _extract_call(model: str) -> Any:
        answer_format = tool_instruction(model, response_model.__name__)
        async with trace_llm_call(db, model, "extract") as trace_ctx:
            # Cached system prompt — stable across doc_type calls.
            # claude-3-5+ caches blocks ≥1024 tokens; schema injection by
            # instructor adds ~300-800 tokens, bringing it over the threshold
            # on subsequent calls to the same model.
            system_blocks: list[dict[str, Any]] = [
                {
                    "type": "text",
                    "text": prompt_config.extract_system_prompt
                    + injection_guard.DEFENSE_SYSTEM_CLAUSE
                    + answer_format,
                    "cache_control": {"type": "ephemeral"},
                }
            ]
            # User content: cached few-shot prefix (stable per doc_type session)
            # followed by uncached document text (unique per request).
            doc_prompt = prompt_config.extract_prompt.format(
                doc_type=doc_type,
                text=injection_guard.wrap_untrusted(
                    text[: prompt_config.params.extract_text_limit]
                ),
            )
            if few_shot_prefix:
                user_content: list[dict[str, Any]] = [
                    {
                        "type": "text",
                        "text": few_shot_prefix,
                        "cache_control": {"type": "ephemeral"},
                    },
                    {"type": "text", "text": doc_prompt},
                ]
            else:
                user_content = [{"type": "text", "text": doc_prompt}]

            async with _time_left(deadline):
                response = await client.messages.create(
                    model=model,
                    **request_kwargs(model, max_tokens=_answer_tokens(text), typed=True),
                    system=system_blocks,
                    messages=[{"role": "user", "content": user_content}],
                    response_model=response_model,
                    max_retries=3,
                )
            trace_ctx.record_response(response)
        return response

    try:
        response, model_used = await router.call_with_fallback(
            operation="extract",
            chain=settings.extraction_models,
            call_fn=_extract_call,
        )
    except Exception as e:
        failure = _retry_failure(e)
        if failure is not None:
            logger.warning("%s (%s)", failure, doc_type)
            return ExtractionResult(
                data={},
                confidence=0.0,
                schema_valid=False,
                validation_errors=[failure],
                review_notes=[*cut_notes],
                cut_notes=cut_notes,
            )
        raise

    # Instructor returns a Pydantic model directly when response_model is set;
    # the raw API returns anthropic.types.Message (has .content).
    # In tests, _bypass_instructor makes from_anthropic a no-op so response is
    # always a mock Message — isinstance(BaseModel) is False, raw path is taken.
    if isinstance(response, BaseModel):
        extracted = response.model_dump()
        confidence = float(extracted.pop(CONFIDENCE_FIELD, 0.5))
        raw_text = json.dumps(extracted)
        schema_valid, validation_errors = True, []
        validation_stats.record(True)
    else:
        raw_text = text_of(response)

        # Parse JSON from response
        extracted = _parse_json_response(raw_text)
        confidence = float(extracted.pop("_confidence", 0.5))

        # Validate against Pydantic schema
        outcome = validate_extraction(extracted, doc_type)
        validation_stats.record(outcome.schema_valid)
        schema_valid = outcome.schema_valid
        validation_errors = outcome.validation_errors
        if not outcome.schema_valid:
            logger.warning(
                "Schema validation failed for %s: %s",
                doc_type,
                outcome.validation_errors,
            )

    guard_notes: list[str] = []

    def _sanitize(extracted_data: dict[str, Any]) -> dict[str, Any]:
        cleaned, exfil_keys = injection_guard.sanitize_output(extracted_data)
        if exfil_keys:
            logger.warning("injection_guard stripped exfil keys for %s: %s", doc_type, exfil_keys)
            guard_notes.append(f"injection_guard removed keys: {exfil_keys}")
        return cleaned

    # Indirect prompt-injection defense: strip exfiltration keys regardless of
    # whether the input scan fired (defense-in-depth).
    extracted = _sanitize(extracted)

    # Pass 2: Correction if low confidence
    corrections_applied = False
    review_notes: list[str] = [*cut_notes]
    threshold = settings.confidence_thresholds.get(
        doc_type, settings.extraction_confidence_threshold
    )
    if confidence < threshold:
        # The raw client: Instructor's create() requires a response_model, and this pass has none.
        extracted, corrections_applied = await _apply_corrections_pass(
            raw_client,
            text,
            doc_type,
            extracted,
            confidence,
            db=db,
            router=router,
            review_notes=review_notes,
            deadline=deadline,
        )
        extracted = _sanitize(extracted)

    reflection_applied = False
    if reflection and confidence < 0.8:
        extracted, reflection_applied, confidence = await _reflect_and_revise(
            text=text,
            doc_type=doc_type,
            extracted=extracted,
            confidence=confidence,
            model=model_used or settings.extraction_models[0],
            db=db,
        )
        extracted = _sanitize(extracted)

    # The correction and reflection passes can change any field, so the status from pass 1
    # no longer describes this data. validation_stats keeps counting pass 1 only.
    if corrections_applied or reflection_applied:
        final = validate_extraction(extracted, doc_type)
        # Typed values when valid ("120.00" becomes 120.0); the unchanged data when not.
        extracted = final.validated_data
        schema_valid = final.schema_valid
        validation_errors = final.validation_errors

    amount_notes: list[str] = []
    if schema_valid:
        extracted, amount_notes = correct_amounts(doc_type, extracted, text)
        review_notes.extend(amount_notes)

    grounding: CitationGrounding | None = None
    if citations:
        grounding = await _ground_with_citations(
            text=text,
            doc_type=doc_type,
            extracted=extracted,
            model=model_used or settings.extraction_models[0],
            db=db,
        )

    return ExtractionResult(
        data=extracted,
        confidence=confidence,
        corrections_applied=corrections_applied,
        raw_response=raw_text,
        schema_valid=schema_valid,
        validation_errors=[*validation_errors, *guard_notes],
        model_used=model_used,
        grounding=grounding,
        reflection_applied=reflection_applied,
        review_notes=review_notes,
        cut_notes=cut_notes,
        amount_notes=amount_notes,
    )


def _parse_json_response(text: str) -> dict[str, Any]:
    """Extract JSON from Claude response text."""
    # Try direct parse first
    try:
        return json.loads(text.strip())
    except json.JSONDecodeError:
        pass

    # Try to find JSON block in response
    json_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if json_match:
        try:
            return json.loads(json_match.group(1))
        except json.JSONDecodeError:
            pass

    # Try to find any JSON object
    obj_match = re.search(r"\{.*\}", text, re.DOTALL)
    if obj_match:
        try:
            return json.loads(obj_match.group(0))
        except json.JSONDecodeError:
            pass

    snippet = text[:100]
    if settings.pii_redaction_enabled:
        from app.services.pii_sanitizer import redact_pii

        snippet = redact_pii(snippet)
    logger.warning("Could not parse JSON from response: %s...", snippet)
    return {}


async def _apply_corrections_pass(
    client: AsyncAnthropic,
    text: str,
    doc_type: str,
    original: dict[str, Any],
    confidence: float,
    db: AsyncSession | None = None,
    router: ModelRouter | None = None,
    review_notes: list[str] | None = None,
    deadline: float | None = None,
) -> tuple[dict[str, Any], bool]:
    """Pass 2: Use tool_use to correct low-confidence extractions.

    A correction that is cut off or is not an object, a corrected list that lost content, and
    a value the schema rejects are not used. The reason is added to *review_notes*.
    """
    from app.services.llm_tracer import trace_llm_call
    from app.services.model_router import get_shared_router

    if router is None:
        router = get_shared_router("extract")
    if review_notes is None:
        review_notes = []

    # A corrected list replaces the whole list, so this pass must read at least what pass 1 read.
    # The prompt states the limit, so a text that fits the smaller one is described by that one.
    text_limit = prompt_config.params.correction_text_limit
    if len(text) > text_limit:
        text_limit = max(text_limit, prompt_config.params.extract_text_limit)
    correction_prompt = prompt_config.correction_prompt.format(
        doc_type=doc_type,
        confidence=confidence,
        text_limit=text_limit,
        text=injection_guard.wrap_untrusted(text[:text_limit]),
        extraction_json=json.dumps(original, indent=2),
    )

    try:

        async def _correct_call(model: str) -> anthropic.types.Message:
            async with trace_llm_call(db, model, "correct") as trace_ctx:
                async with _time_left(deadline):
                    response = await client.messages.create(
                        model=model,
                        # As much room as pass 1: a corrected list comes back whole.
                        **request_kwargs(model, max_tokens=_answer_tokens(text)),
                        system=[
                            {
                                "type": "text",
                                "text": prompt_config.extract_system_prompt
                                + injection_guard.DEFENSE_SYSTEM_CLAUSE,
                                "cache_control": {"type": "ephemeral"},
                            }
                        ],
                        messages=[{"role": "user", "content": correction_prompt}],
                        tools=[CORRECTION_TOOL],
                    )
                trace_ctx.record_response(response)
            return response

        response, _ = await router.call_with_fallback(
            operation="correct",
            chain=settings.extraction_models,
            call_fn=_correct_call,
        )

        if response.stop_reason in ("max_tokens", "model_context_window_exceeded"):
            # The tool input may be incomplete, and nothing in it says where it stops.
            logger.warning("Correction pass was cut off for %s", doc_type)
            review_notes.append("The correction was cut off, so the first extraction was kept")
            return original, False

        # Find tool_use block
        for block in response.content:
            if block.type == "tool_use" and block.name == "apply_corrections":
                corrections: Any = block.input.get("corrections", {})
                if not isinstance(corrections, dict):
                    logger.warning("Correction pass returned no field names for %s", doc_type)
                    review_notes.append(
                        "The correction was not a set of fields, so the first extraction was kept"
                    )
                    return original, False
                lost = _lists_that_lost_content(original, corrections, doc_type)
                if lost:
                    logger.warning("Correction pass lost rows for %s: %s", doc_type, lost)
                    review_notes.append(
                        "The correction left out rows or values that the first extraction had, "
                        f"so the first extraction was kept for: {', '.join(lost)}"
                    )
                    corrections = {k: v for k, v in corrections.items() if k not in lost}
                rejected = _rejected_fields(original, corrections, doc_type)
                if rejected:
                    logger.warning("Correction does not fit %s schema: %s", doc_type, rejected)
                    review_notes.append(
                        "The correction had values that do not fit the schema, "
                        f"so the first extraction was kept for: {', '.join(rejected)}"
                    )
                    corrections = {k: v for k, v in corrections.items() if k not in rejected}
                if corrections:
                    merged = apply_corrections(original, corrections)
                    return merged, True

        return original, False

    except TimeoutError:
        logger.warning("Correction pass did not finish in time for %s", doc_type)
        review_notes.append(
            "The correction did not finish in time, so the first extraction was kept"
        )
        return original, False
    except Exception as e:
        logger.warning("Correction pass failed: %s", e)
        return original, False


def _rejected_fields(
    original: dict[str, Any], corrections: dict[str, Any], doc_type: str
) -> list[str]:
    """Names of corrected fields whose new value the schema does not accept.

    An error in a field that was not corrected is left for the final schema check.
    """
    schema = DOCUMENT_TYPE_MAP.get(doc_type)
    if schema is None:
        return []
    try:
        schema.model_validate(apply_corrections(original, corrections))
    except ValidationError as e:
        failed = {err["loc"][0] for err in e.errors() if err["loc"]}
        return [name for name in corrections if name in failed]
    return []


def _lists_that_lost_content(
    original: dict[str, Any], corrections: dict[str, Any], doc_type: str
) -> list[str]:
    """Names of corrected lists that hold less than the list they would replace."""
    schema = DOCUMENT_TYPE_MAP.get(doc_type)
    lost = []
    for name, before in original.items():
        if name not in corrections or not isinstance(before, list):
            continue
        schema_field = schema.model_fields.get(name) if schema else None
        row_types = get_args(schema_field.annotation) if schema_field else ()
        columns = [
            column
            for row_type in row_types
            if isinstance(row_type, type) and issubclass(row_type, BaseModel)
            for column in row_type.model_fields
        ]
        if _lost_content(before, corrections[name], columns):
            lost.append(name)
    return lost


def _lost_content(before: list[Any], after: Any, columns: list[str]) -> bool:
    """True when *after* has fewer rows with content, or omits a column that *before* filled.

    A null is an answer; a missing key is not. *columns* are the keys the schema reads, so a
    value under any other key would be dropped. Rows that are not objects count as filled:
    the schema check rejects them.
    """

    def has_content(row: Any) -> bool:
        if not isinstance(row, dict):
            return row not in (None, "")
        return any(row.get(key) not in (None, "") for key in columns or row)

    if not isinstance(after, list):
        return any(map(has_content, before))
    if sum(map(has_content, after)) < sum(map(has_content, before)):
        return True
    return any(
        sum(not isinstance(row, dict) or column in row for row in after)
        < sum(isinstance(row, dict) and row.get(column) not in (None, "") for row in before)
        for column in columns
    )


def apply_corrections(original: dict[str, Any], corrections: dict[str, Any]) -> dict[str, Any]:
    """Merge corrections into original extraction data."""
    result = original.copy()
    result.update(corrections)
    return result


CITATION_GROUNDING_PROMPT = """You are grounding extracted fields to their source locations in the document.

For each field in the extraction below, find the exact text span in the document that supports the extracted value.
Use the citation feature to quote the relevant text for each field.

Fields to ground:
{field_list}

Extraction:
{extraction_json}

Quote the source span for each field value."""


async def _ground_with_citations(
    text: str,
    doc_type: str,
    extracted: dict[str, Any],
    model: str,
    db: AsyncSession | None = None,
) -> CitationGrounding:
    """Run a citation-grounding pass using Anthropic's native Citations API.

    Passes the document as a "document" content block so the model can
    cite character offsets within the source text for each extracted field.
    """
    from app.services.llm_tracer import trace_llm_call

    # Only ground the top-level string/number fields (skip nested/complex)
    groundable = {k: v for k, v in extracted.items() if isinstance(v, str | int | float) and v}
    if not groundable:
        return CitationGrounding(
            citations=[], grounded_fields=[], ungrounded_fields=list(extracted.keys())
        )

    field_list = "\n".join(f"- {k}: {v}" for k, v in groundable.items())
    prompt_text = CITATION_GROUNDING_PROMPT.format(
        field_list=field_list,
        extraction_json=json.dumps(groundable, indent=2),
    )

    raw_client = AsyncAnthropic(api_key=settings.anthropic_api_key)

    try:
        async with trace_llm_call(db, model, "citations_grounding") as trace_ctx:
            response = await raw_client.messages.create(
                model=model,
                **request_kwargs(model, max_tokens=1024),
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "document",
                                "source": {
                                    "type": "text",
                                    "media_type": "text/plain",
                                    # What pass 1 read, so every value has its source here.
                                    "data": text[: prompt_config.params.extract_text_limit],
                                },
                                "title": f"{doc_type} document",
                                "citations": {"enabled": True},
                            },
                            {"type": "text", "text": prompt_text},
                        ],
                    }
                ],
            )
            trace_ctx.record_response(response)
    except Exception as e:
        logger.warning("Citation grounding failed: %s", e)
        return CitationGrounding(
            citations=[],
            grounded_fields=[],
            ungrounded_fields=list(extracted.keys()),
        )

    # Parse citation blocks from response content
    parsed: list[ExtractionCitation] = []
    grounded_fields: set[str] = set()

    for block in response.content:
        if block.type != "text":
            continue
        block_citations = getattr(block, "citations", []) or []
        for cit in block_citations:
            if cit.type == "char_location":
                # Best-effort: match field by looking for its value in cited_text
                matched_field = _match_citation_to_field(cit.cited_text, groundable)
                if matched_field:
                    grounded_fields.add(matched_field)
                    parsed.append(
                        ExtractionCitation(
                            field_name=matched_field,
                            cited_text=cit.cited_text,
                            start_char_index=cit.start_char_index,
                            end_char_index=cit.end_char_index,
                            document_index=getattr(cit, "document_index", 0),
                        )
                    )

    ungrounded = [k for k in groundable if k not in grounded_fields]
    logger.info(
        "Citation grounding: %d/%d fields grounded for %s",
        len(grounded_fields),
        len(groundable),
        doc_type,
    )
    return CitationGrounding(
        citations=parsed,
        grounded_fields=list(grounded_fields),
        ungrounded_fields=ungrounded,
    )


def _match_citation_to_field(cited_text: str, fields: dict[str, Any]) -> str | None:
    """Return the field name whose value appears in the cited text."""
    cited_lower = cited_text.lower()
    for field_name, value in fields.items():
        if str(value).lower() in cited_lower or cited_lower in str(value).lower():
            return field_name
    return None


REFLECTION_PROMPT = """You previously extracted data from a {doc_type} document with low confidence ({confidence:.0%}).
Review your extraction and the source document, identify errors or missing fields, and provide a corrected extraction.

Source document:
{text}

Your previous extraction:
{extraction_json}

Issues to consider: low confidence score suggests uncertain or missing field values.
Provide a complete, corrected JSON extraction with a revised "_confidence" score."""


async def _reflect_and_revise(
    text: str,
    doc_type: str,
    extracted: dict[str, Any],
    confidence: float,
    model: str,
    db: AsyncSession | None = None,
) -> tuple[dict[str, Any], bool, float]:
    """Reflection pass: show the model its own low-confidence extraction and ask it to revise.

    Only called when confidence < 0.8 and reflection=True is requested.
    Returns (revised_extraction, reflection_applied, revised_confidence).
    """
    from app.services.llm_tracer import trace_llm_call

    reflection_prompt = REFLECTION_PROMPT.format(
        doc_type=doc_type,
        confidence=confidence,
        # The revision replaces the whole answer, so it must read what pass 1 read.
        text=injection_guard.wrap_untrusted(text[: prompt_config.params.extract_text_limit]),
        extraction_json=json.dumps(extracted, indent=2),
    )

    raw_client = AsyncAnthropic(api_key=settings.anthropic_api_key)

    try:
        async with trace_llm_call(db, model, "reflect") as trace_ctx:
            response = await raw_client.messages.create(
                model=model,
                **request_kwargs(model, max_tokens=2048),
                system=[
                    {
                        "type": "text",
                        "text": prompt_config.extract_system_prompt
                        + injection_guard.DEFENSE_SYSTEM_CLAUSE,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[{"role": "user", "content": reflection_prompt}],
            )
            trace_ctx.record_response(response)

        revised_text = text_of(response)
        revised = _parse_json_response(revised_text)
        if revised:
            new_confidence = float(revised.pop("_confidence", confidence))
            logger.info(
                "Reflection pass: confidence %.2f → %.2f for %s",
                confidence,
                new_confidence,
                doc_type,
            )
            return revised, True, new_confidence

    except Exception as e:
        logger.warning("Reflection pass failed: %s", e)

    return extracted, False, confidence
