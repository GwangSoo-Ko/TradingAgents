"""Per-role token and cache usage of one long-term run (``llm_usage.json``).

``LlmUsageRecorder`` is a LangChain callback handed to the graph through the run config only
(``TradingAgentsGraph(run_callbacks=[...])``), never to a client constructor, so it sees one run's
chat-model requests together with their LangGraph node metadata. The role is the graph node
(``metadata["langgraph_node"]``); a call outside any node is ``UNATTRIBUTED``. The recorder only
counts: it never raises, never changes a request, and a reply without usage adds the request and
zero tokens.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from langchain_core.callbacks import BaseCallbackHandler

UNATTRIBUTED: Final = "(unattributed)"
USAGE_FILENAME: Final = "llm_usage.json"
USAGE_SCHEMA: Final = "llm_usage/1"

_COUNTERS: Final = ("requests", "input_tokens", "output_tokens",
                    "cache_read_input_tokens", "cache_creation_input_tokens")


def _count(value: Any) -> int:
    """A token count: a non-negative int (bool is not one); anything else is 0."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _new_row() -> dict[str, Any]:
    return {"model": None, **dict.fromkeys(_COUNTERS, 0)}


class LlmUsageRecorder(BaseCallbackHandler):
    """Sums requests and tokens per graph node for one run; never raises."""

    raise_error = False

    def __init__(self) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._roles: dict[str, dict[str, Any]] = {}
        self._run_roles: dict[Any, str] = {}

    def on_chat_model_start(
        self,
        serialized: Any,
        messages: Any,
        *,
        run_id: Any,
        metadata: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        node = metadata.get("langgraph_node") if isinstance(metadata, Mapping) else None
        role = node if isinstance(node, str) else UNATTRIBUTED
        model = metadata.get("ls_model_name") if isinstance(metadata, Mapping) else None
        with self._lock:
            row = self._roles.setdefault(role, _new_row())
            row["requests"] += 1
            if row["model"] is None and isinstance(model, str) and model:
                row["model"] = model
            self._run_roles[run_id] = role

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        tokens = dict.fromkeys(_COUNTERS[1:], 0)
        try:
            generations = getattr(response, "generations", None) or []
            first = generations[0][0] if generations and generations[0] else None
            usage = getattr(getattr(first, "message", None), "usage_metadata", None)
            if isinstance(usage, Mapping):
                tokens["input_tokens"] = _count(usage.get("input_tokens"))
                tokens["output_tokens"] = _count(usage.get("output_tokens"))
                details = usage.get("input_token_details")
                if isinstance(details, Mapping):
                    tokens["cache_read_input_tokens"] = _count(details.get("cache_read"))
                    tokens["cache_creation_input_tokens"] = _count(details.get("cache_creation"))
        except Exception:  # noqa: BLE001 — usage is best effort, never a failure of the run
            tokens = dict.fromkeys(_COUNTERS[1:], 0)
        with self._lock:
            role = self._run_roles.pop(run_id, UNATTRIBUTED)
            row = self._roles.setdefault(role, _new_row())
            for key, value in tokens.items():
                row[key] += value

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        with self._lock:
            self._run_roles.pop(run_id, None)

    def snapshot(self) -> dict:
        with self._lock:
            roles = {name: dict(row) for name, row in self._roles.items()}
        total = {key: sum(row[key] for row in roles.values()) for key in _COUNTERS}
        return {"schema": USAGE_SCHEMA, "roles": roles, "total": total}


def write_usage(recorder: LlmUsageRecorder, report_dir: Path, *, ticker: str,
                trade_date: str) -> Path:
    """Write the recorder's snapshot to ``report_dir/llm_usage.json`` atomically."""
    document = {**recorder.snapshot(), "ticker": ticker, "trade_date": trade_date}
    target = Path(report_dir) / USAGE_FILENAME
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".llm_usage.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(document, handle, ensure_ascii=False, sort_keys=True, indent=2)
        os.chmod(tmp_name, 0o644)  # mkstemp makes 0600; the other report files are 0644
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    return target
