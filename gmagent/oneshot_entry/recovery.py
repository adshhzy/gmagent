"""One strict fact-only re-understanding; never salvage invalid work links."""
import json

from ..intent_v65.provider_transport import _mock_v65_result
from ..intent_v65.schema_validation import validate_schema_data
from ..intent_v65.semantic_wire_runtime import semantic_wire_runtime
from ..openai_compatible_chat import StructuredOutputError
from ..structured_llm import run_structured_skill
from ..protocol_compat.journal import invoke_with_compatibility
from .prompt import REFERENCE_CONTRACT


async def invoke_regular_recovery(payload, *, force_mock, model, retry_limit=0):
    if retry_limit != 0:
        raise ValueError("narrow_regular_recovery_is_single_attempt")
    wire = semantic_wire_runtime(payload)

    def parse(raw):
        try:
            # The frozen sparse parser tolerates null context links. Reject
            # before that projection so such output cannot count as recovery.
            validate_schema_data(json.loads(raw), wire.schema,
                                 error_prefix="narrow_regular_recovery_schema")
        except (ValueError, TypeError) as exc:
            raise StructuredOutputError(str(exc), category="narrow_regular_recovery_invalid",
                                        output_text=raw, response_meta={}) from exc
        return wire.parse(raw)

    return await invoke_with_compatibility(
        run_structured_skill, compat_kind="observation",
        payload=wire.provider_payload, instructions=wire.instructions + "\n\n" + REFERENCE_CONTRACT,
        output_name=wire.output_name, output_schema=wire.schema,
        parse_output=parse, model=model, force_mock=force_mock,
        mock_factory=_mock_v65_result,
        tool_description="Return evidence-bound semantic facts for every input group message.",
        retry_limit=0, retry_structured_output=False,
        max_output_tokens=wire.max_output_tokens,
    )
