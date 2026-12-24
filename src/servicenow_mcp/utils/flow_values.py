"""Readable step inputs of Flow Designer flows.

Flow Designer stores the inputs of a flow's trigger, actions, logic and
subflows as gzip-compressed JSON in base64, and the Table API returns that text
as it is. A model can't read it, so it can't say why a flow stops. The read
tools replace it with the decoded inputs.

Only the four fields that hold a flow's design are decoded. Run-time tables
(``*_chunk``) use the same encoding for the data of single runs, or for pieces
that only decode together; they stay as they are.
"""

from __future__ import annotations

import base64
import json
import zlib
from typing import Any, Dict, List, Tuple

FLOW_INPUT_FIELDS: Dict[str, str] = {
    "sys_hub_trigger_instance_v2": "trigger_inputs",
    "sys_hub_action_instance_v2": "values",
    "sys_hub_flow_logic_instance_v2": "values",
    "sys_hub_sub_flow_instance_v2": "subflow_inputs",
}

NOTE = (
    "Read-only view, decoded from the compressed stored value; input definitions "
    "and empty settings are left out. Don't write it back: change a flow in "
    "Flow Designer."
)

_GZIP_BASE64 = "H4sI"  # how a base64 gzip stream starts
# A few kilobytes can expand to gigabytes. Real values seen: up to 30 kB, and
# 0.8 MB on a page of 200.
_MAX_DECODED = 200_000
_MAX_PER_CALL = 5_000_000
# What one value may take of a response, which is cut at 500,000 bytes and holds
# the result twice: as an object, and as text with its quotes escaped again.
_MAX_IN_RESPONSE = 450_000
_MAX_DEPTH = 40

# On every input: its definition and the choices it offers (most of the size),
# and internal ids.
_LEFT_OUT = frozenset(
    {
        "parameter",
        "choiceList",
        "id",
        "actionInstanceSysId",
        "subFlowInstanceId",
        "triggerInstanceSysId",
    }
)


def _is_empty(value: Any) -> bool:
    # Not ``not value``: a 0 is a setting.
    return value is None or value is False or value in ("", [], {})


def _compact(value: Any, depth: int = 0, *, whole: bool = False) -> Any:
    """``value`` without definitions and empty settings; all of it if ``whole``."""
    if depth > _MAX_DEPTH:
        raise ValueError("nested too deeply")
    if isinstance(value, list):
        return [_compact(item, depth + 1, whole=whole) for item in value]
    if not isinstance(value, dict):
        return value
    kept: Dict[str, Any] = {}
    for key, item in value.items():
        if key in _LEFT_OUT and not whole:
            continue
        # What was entered is kept as it is, an object with a false in it too.
        entered = whole or key == "value"
        small = _compact(item, depth + 1, whole=entered)
        # An input without a "value" is one that was left empty, so a stored
        # false is kept there; elsewhere false is a flag that is off.
        if whole or not _is_empty(small) or (entered and small is False):
            kept[key] = small
    if not whole and kept.get("displayValue") == kept.get("value"):
        kept.pop("displayValue", None)
    return kept


def _decode(text: Any, budget: int) -> Tuple[Any, int]:
    """The compact inputs in one stored value, or None, and the bytes it took."""
    if not isinstance(text, str) or not text.lstrip().startswith(_GZIP_BASE64):
        return None, 0
    # Flows installed from XML keep its line breaks and indentation.
    text = "".join(text.split())
    size = 0
    try:
        stream = zlib.decompressobj(wbits=31)  # 31: a gzip header and checksum
        most = min(_MAX_DECODED, budget)
        raw = stream.decompress(base64.b64decode(text, validate=True), most)
        size = len(raw)
        # Cut off, larger than the limit, or followed by something else.
        if not stream.eof or stream.unused_data:
            return None, size
        decoded = json.loads(raw)
        if not isinstance(decoded, (dict, list)):
            return None, size
        compact = _compact(decoded)
        # json.loads takes half an emoji and NaN; a tool result can't hold them.
        plain = json.dumps(compact, allow_nan=False, ensure_ascii=False)
        text_copy = json.dumps(plain, ensure_ascii=False)
        if len(plain.encode()) + len(text_copy.encode()) > _MAX_IN_RESPONSE:
            return None, size
        return compact, size
    except (ValueError, zlib.error, RecursionError):
        return None, size


def decode_flow_inputs(table_name: str, records: List[Any]) -> None:
    """Replace the compressed inputs in ``records`` with ``{decoded, note}``.

    In place. A value that isn't compressed JSON, or is past a size limit,
    stays as it came. With
    display_value="all" a field is ``{display_value, value}``, both compressed.
    """
    field = FLOW_INPUT_FIELDS.get(table_name)
    if not field:
        return
    budget = _MAX_PER_CALL
    for row in records:
        if budget <= 0:
            return  # max_length=0 would mean no limit
        if not isinstance(row, dict):
            continue
        stored = row.get(field)
        text = stored.get("value") if isinstance(stored, dict) else stored
        decoded, size = _decode(text, budget)
        budget -= size
        if decoded is not None:
            row[field] = {"decoded": decoded, "note": NOTE}
