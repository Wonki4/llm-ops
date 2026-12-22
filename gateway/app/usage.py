"""Which models a request calls, and how many tokens it is expected to use and did use."""

import json
import re
from collections.abc import Iterator
from typing import Any

# LiteLLM takes models to fall back to from the request as well.
_FALLBACK_FIELDS = ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks")

_OUTPUT_LIMITS = {
    "chat/completions": ("max_completion_tokens", "max_tokens"),
    "completions": ("max_tokens",),
    "messages": ("max_tokens",),
    "responses": ("max_output_tokens",),
}
_INPUT_FIELDS = ("messages", "system", "tools", "input", "instructions", "prompt", "query", "documents")
_BINARY_FIELDS = ("data", "file_data", "encrypted_content")  # base64 of an image, a sound or a file
_LINK_FIELDS = ("url", "image_url")  # may hold the same as a data URL
_CHARS_PER_TOKEN = 4
_MAX_RESERVED_OUTPUT = 1000


# ─── Requests ─────────────────────────────────────────────────


def _names(value: Any) -> list[str]:
    """Model names in a ``model`` value. LiteLLM calls every model of a comma list."""
    values = value if isinstance(value, list) else [value]
    return [name for v in values if isinstance(v, str) for part in v.split(",") if (name := part.strip())]


def _fallbacks(payload: dict) -> Iterator[str]:
    override = payload.get("router_settings_override")
    todo = [s.get(f) for s in (payload, override) if isinstance(s, dict) for f in _FALLBACK_FIELDS]
    while todo:
        # LiteLLM iterates over these, which gives the keys of an object.
        value = todo.pop(0)
        if not isinstance(value, list | dict):
            continue
        for item in value:
            if isinstance(item, str):
                yield item
            elif isinstance(item, dict) and isinstance(item.get("model"), str):
                yield item["model"]
                todo += [item.get(f) for f in _FALLBACK_FIELDS]
            elif isinstance(item, dict):
                todo += item.values()


def called_models(in_query: list[str], payload: Any) -> list[str]:
    """Every model the request may call, once per call.

    ``in_query`` are the ``model`` query parameters, which LiteLLM's chat route prefers over
    the body.
    """
    body = payload if isinstance(payload, dict) else {}
    models = _names(body.get("model"))
    others = [*_names(in_query), *(n for f in _fallbacks(body) for n in _names(f))]
    already = set(models)
    return models + [n for n in dict.fromkeys(others) if n not in already]


def _is_data_url(field: str, value: Any) -> bool:
    return field in _LINK_FIELDS and isinstance(value, str) and value.startswith("data:")


def _text_tokens(value: Any) -> int:
    chars = numbers = 0
    todo = [value]
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            chars += len(item)
        elif isinstance(item, dict):
            todo += [v for k, v in item.items() if k not in _BINARY_FIELDS and not _is_data_url(k, v)]
        elif isinstance(item, list):
            todo += item
        elif isinstance(item, int) and not isinstance(item, bool):
            numbers += 1  # input that is tokens already
    return chars // _CHARS_PER_TOKEN + numbers


def estimate(path: str, payload: Any) -> int:
    """Tokens to reserve: the input by its length, and the output up to 1,000."""
    if not isinstance(payload, dict):
        return 0
    tokens = _text_tokens([payload.get(f) for f in _INPUT_FIELDS])
    if fields := _OUTPUT_LIMITS.get(path):
        asked = [payload[f] for f in fields if isinstance(payload.get(f), int) and payload[f] >= 0]
        tokens += min([*asked, _MAX_RESERVED_OUTPUT])
    return tokens


def with_stream_usage(path: str, payload: Any) -> dict | None:
    """The request with usage switched on, or None when the answer reports it anyway."""
    if path not in ("chat/completions", "completions") or not isinstance(payload, dict) or not payload.get("stream"):
        return None
    options = payload.get("stream_options")
    options = options if isinstance(options, dict) else {}
    # LiteLLM takes nothing but true for a yes, and leaves the usage out of the answer otherwise.
    if options.get("include_usage") is True:
        return None
    return payload | {"stream_options": options | {"include_usage": True}}


# ─── Responses ────────────────────────────────────────────────


def _total(usage: dict[str, int]) -> int:
    if total := usage.get("total_tokens"):
        return total
    # Anthropic counts cached input apart from input_tokens.
    parts = (
        "prompt_tokens",
        "completion_tokens",
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    )
    return sum(usage.get(p, 0) for p in parts)


def _counts(usage: Any) -> dict[str, int]:
    if not isinstance(usage, dict):
        return {}
    return {k: v for k, v in usage.items() if isinstance(v, int) and not isinstance(v, bool)}


def tokens_per_call(payload: Any, calls: int) -> list[int]:
    """Tokens used by each of the called models. 0 where the format reports none."""
    answers = payload if isinstance(payload, list) else [payload]
    tokens = [_total(_counts(a.get("usage"))) if isinstance(a, dict) else 0 for a in answers]
    # Without one answer per model there is no telling which model answered.
    return tokens if len(tokens) == calls else [sum(tokens)] * calls


_EVENT_END = re.compile(rb"\r?\n\r?\n")


class StreamUsage:
    """Reads usage from the server-sent events of a response while they pass.

    With ``strip`` the usage chunk of a chat stream is taken out, because the gateway asked
    for it and the client did not. Events are then passed on whole.
    """

    def __init__(self, strip: bool):
        self._strip = strip
        self._pending = b""
        self._searched = 0  # how far the pending bytes hold no end of an event
        self._usage: dict[str, int] = {}
        self._final = False

    @property
    def tokens(self) -> int | None:
        """Tokens of the whole response, or None when it has not said."""
        return _total(self._usage) if self._final else None

    def feed(self, chunk: bytes) -> bytes:
        self._pending += chunk
        kept = []
        start = 0
        for end in _EVENT_END.finditer(self._pending, self._searched):
            event = self._pending[start : end.end()]
            if not self._read(event):
                kept.append(event)
            start = end.end()
        self._pending = self._pending[start:]
        self._searched = max(0, len(self._pending) - 3)  # the end may arrive in two parts
        return b"".join(kept) if self._strip else chunk

    def flush(self) -> bytes:
        """What is left when the stream ended in the middle of an event."""
        rest, self._pending = self._pending, b""
        return rest if self._strip else b""

    def _read(self, event: bytes) -> bool:
        """Take the usage from an event. True when the event carries nothing else."""
        if b'"usage"' not in event:
            return False
        data = b"\n".join(line[5:] for line in event.splitlines() if line.startswith(b"data:"))
        try:
            payload = json.loads(data)
        except ValueError:
            return False
        if not isinstance(payload, dict):
            return False
        holder = payload
        for name in ("message", "response"):  # Anthropic's first event, and the Responses API
            if isinstance(payload.get(name), dict):
                holder = payload[name]
        counts = _counts(holder.get("usage"))
        if not counts:
            return False
        for name, count in counts.items():
            self._usage[name] = max(count, self._usage.get(name, 0))
        if "message" not in payload:
            self._final = True
        choices = payload.get("choices")
        return isinstance(choices, list) and not any(
            c.get("delta") or c.get("text") or c.get("finish_reason") for c in choices if isinstance(c, dict)
        )
