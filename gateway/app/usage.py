"""Which models a request calls, and how many tokens it is expected to use and did use."""

import json
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from app.cost import MOST_TOKENS, tokens_of

# LiteLLM takes models to fall back to from the request as well.
_FALLBACK_FIELDS = ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks")

# What leaves the limit on the output as it is, beside the limits of the route itself. LiteLLM and the model
# servers know more fields, and some of them drop the limit or say another one: "additional_drop_params",
# "extra_body", "best_of", the limits of other routes and so on.
_HARMLESS_FIELDS = frozenset(
    """
    model messages system tools tool_choice functions function_call parallel_tool_calls input instructions prompt
    n stream stream_options stop stop_sequences suffix echo
    temperature top_p top_k min_p seed frequency_penalty presence_penalty repetition_penalty logit_bias logprobs
    top_logprobs response_format output_format output_config text reasoning reasoning_effort thinking verbosity
    chat_template_kwargs modalities audio user metadata store service_tier prompt_cache_key safety_identifier
    previous_response_id include truncation context_management betas anthropic_version
    """.split()
).union(_FALLBACK_FIELDS)

_OUTPUT_LIMITS = {
    "chat/completions": ("max_completion_tokens", "max_tokens"),
    "completions": ("max_tokens",),
    "messages": ("max_tokens",),
    "responses": ("max_output_tokens",),
}
_WITHOUT_OUTPUT = frozenset(("embeddings", "rerank", "moderations"))
_INPUT_FIELDS = ("messages", "system", "tools", "input", "instructions", "prompt", "query", "documents")
_BINARY_FIELDS = ("data", "file_data", "encrypted_content")  # base64 of an image, a sound or a file
_LINK_FIELDS = ("url", "image_url")  # may hold the same as a data URL
# An image, a sound or a file has one of these fields, or one of these types where Anthropic's formats hold it.
_FILE_FIELDS = {"image_url", "video_url", "audio_url", "input_audio", "file_data", "file_id", "file_url"}
_FILE_TYPES = ("base64", "url")
_TOKENS_PER_FILE = 1000
_CHARS_PER_TOKEN = 4
# Model servers tell each other here how much of the input was cached, and vLLM reports that as its own count.
_BETWEEN_SERVERS = "kv_transfer_params"
_MAX_RESERVED_OUTPUT = 1000


# ─── Requests ─────────────────────────────────────────────────


def _integer(digits: str) -> int | float:
    """LiteLLM's parser reads large integers as floats. Python refuses those with thousands of digits."""
    return int(digits) if len(digits) < 20 else float(digits)


def read_json(body: bytes) -> Any:
    """None when it is none, which LiteLLM refuses. Raises RecursionError for absurd nesting."""
    try:
        return json.loads(body, parse_int=_integer)
    except ValueError:
        return None


def _names(value: Any) -> list[str]:
    """Model names in a ``model`` value. LiteLLM calls every model of a comma list."""
    values = value if isinstance(value, list) else [value]
    return [name for v in values if isinstance(v, str) for part in v.split(",") if (name := part.strip())]


def _fallbacks(payload: dict) -> Iterator[tuple[str | None, dict, frozenset[str]]]:
    """What may be called instead: a model, and the object LiteLLM lays over the request then. None is the same model.

    An object in a field for fallbacks is such a call, or lists what to call instead of the model that is its first
    key: {"A": ["B"]}. Which one it is depends on what failed, so it is read as both. In such a list are only calls.

    Also tells which fields for input it is in itself. What it has in these is measured with them already, and once
    has to be enough, however deep it goes.
    """
    override = payload.get("router_settings_override")
    nothing: frozenset[str] = frozenset()
    todo = [(s.get(f), True, nothing) for s in (payload, override) if isinstance(s, dict) for f in _FALLBACK_FIELDS]
    for value, may_list, within in todo:  # grows on the way
        if not isinstance(value, list | dict):
            continue
        for item in value:  # LiteLLM does the same, which gives the keys of an object
            if isinstance(item, str):
                yield item, {}, nothing
            elif isinstance(item, dict) and item:
                model, first = item.get("model"), next(iter(item))
                yield model if isinstance(model, str) else None, item, within
                todo += [(item[f], True, within) for f in _FALLBACK_FIELDS if f in item]
                if may_list and first not in _FALLBACK_FIELDS:
                    inside = within | {first} if first in _INPUT_FIELDS else within
                    todo.append((item[first], False, nothing if first in _BINARY_FIELDS else inside))


class Called(NamedTuple):
    models: list[str]  # every one the request may call: first those it does, in their order
    calls: int  # how many calls it is. Models beyond that are only called instead of others.
    also: tuple[str, ...] = ()  # those it does call that may be called instead of others as well


def called_models(outside: list[str], payload: Any) -> Called | None:
    """What a request calls. ``outside`` are the ``model`` values in its query and form.

    None when two places name different models: LiteLLM's chat route takes the query over the body, and others do not
    look at it. Nobody could then say what to count.
    """
    body = payload if isinstance(payload, dict) else {}
    models: list[str] = []
    for names in map(_names, (body.get("model"), *outside)):
        if names and models and names != models:
            return None
        models = models or names
    already = set(models)
    fallbacks = dict.fromkeys(n for f, _, _ in _fallbacks(body) for n in _names(f))
    also = tuple(n for n in fallbacks if n in already)
    return Called(models + [n for n in fallbacks if n not in already], max(1, len(models)), also)


def poses_as_a_server(payload: Any) -> bool:
    """Whether a request says what only model servers tell each other, and so could lower what it is counted for.

    LiteLLM passes it on from the body, from ``extra_body`` and from a fallback. What people write is not looked at.
    """
    todo = [payload]
    if isinstance(payload, dict):  # a fallback may be below a model that is called like a field for input
        todo += [item for _, item, _ in _fallbacks(payload)]
    seen = set()
    while todo:
        item = todo.pop()
        if isinstance(item, dict):
            if item.get(_BETWEEN_SERVERS) is not None:
                return True
            if id(item) not in seen:
                seen.add(id(item))
                todo += [v for k, v in item.items() if k not in _INPUT_FIELDS]
        elif isinstance(item, list):
            todo += item
    return False


def _is_data_url(field: str, value: Any) -> bool:
    return field in _LINK_FIELDS and isinstance(value, str) and value.startswith("data:")


def _content(value: Any) -> tuple[int, int]:
    """How long the text is, and how many images, sounds and files come with it."""
    chars = numbers = files = 0
    todo = [value]
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            chars += len(item)
        elif isinstance(item, dict):
            todo += [v for k, v in item.items() if k not in _BINARY_FIELDS and not _is_data_url(k, v)]
            files += not _FILE_FIELDS.isdisjoint(item) or item.get("type") in _FILE_TYPES
        elif isinstance(item, list):
            todo += item
        elif isinstance(item, int) and not isinstance(item, bool):
            numbers += 1  # input that is tokens already
    return chars + numbers * _CHARS_PER_TOKEN, files


def _largest_input(payload: dict) -> tuple[int, int]:
    """Tokens of text and files in the largest input a request may send.

    LiteLLM lays fallbacks that are objects over the request, one after the other, and ``extra_body`` at the end.
    """
    laid = [(payload, frozenset()), *((item, within) for _, item, within in _fallbacks(payload))]
    laid += [(body, within) for x, within in laid if isinstance(body := x.get("extra_body"), dict)]
    text = files = 0
    for field in _INPUT_FIELDS:
        found = [_content(x[field]) for x, within in laid if field in x and field not in within]
        text += max((chars for chars, _ in found), default=0)
        files += max((n for _, n in found), default=0)
    return text // _CHARS_PER_TOKEN, files


class Expected(NamedTuple):
    """What a request looks like it will use, with the largest input it may send."""

    text: int
    files: int
    output: int  # as much as it allows, up to 1,000
    most: int | None = None  # as much as it allows all its answers together, None when it does not say

    @property
    def reserved(self) -> int:
        """Tokens to hold against the limits until the answer says how many there were."""
        return self.text + self.output

    @property
    def input(self) -> int:
        """Input to charge when the answer never says. Files count roughly, as their size tells nothing."""
        return self.text + self.files * _TOKENS_PER_FILE


def expected(path: str, payload: Any) -> Expected:
    if not isinstance(payload, dict):
        return Expected(0, 0, 0, 0 if path in _WITHOUT_OUTPUT else None)
    text, files = _largest_input(payload)
    fields = _OUTPUT_LIMITS.get(path, ())
    asked = [payload[f] for f in fields if isinstance(payload.get(f), int) and payload[f] >= 0]
    output = min([*asked, _MAX_RESERVED_OUTPUT]) if fields else 0
    return Expected(text, files, output, _most_output(path, payload))


def _most_output(path: str, payload: dict) -> int | None:
    """The output a request allows, of all its answers together. None when it does not say, or not clearly."""
    if path not in _OUTPUT_LIMITS:  # images and transcripts are sold by tokens of output too
        return 0 if path in _WITHOUT_OUTPUT else None
    said = [payload[f] for f in _OUTPUT_LIMITS[path] if payload.get(f) is not None]
    each = 1 if payload.get("n") is None else payload["n"]
    if not said or not all(type(x) is int and x > 0 for x in (*said, each)):
        return None
    instead = [x for f in _FALLBACK_FIELDS if isinstance(payload.get(f), list) for x in payload[f]]
    if not payload.keys() <= _HARMLESS_FIELDS.union(_OUTPUT_LIMITS[path]) or any(isinstance(x, dict) for x in instead):
        return None
    prompts = payload.get("prompt") if path == "completions" else None
    if isinstance(prompts, list) and prompts and not isinstance(prompts[0], int):  # numbers are the tokens of one
        each *= len(prompts)
    # Of two different limits some model servers take this one, some that.
    return min(max(said) * each, MOST_TOKENS)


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

_INPUT_DETAILS = ("prompt_tokens_details", "input_tokens_details")  # tell how much of the input was cached


def _counted(path: str, usage: dict[str, int]) -> int:
    """Tokens that count against TPM: all but the input that the model server read from its cache."""
    tokens = tokens_of(path, usage)
    # A total may hold tokens that no part names.
    unnamed = usage.get("total_tokens", 0) - tokens.cache_read
    return max(tokens.input + tokens.output + tokens.cache_write, unnamed)


def _counts(usage: Any) -> dict[str, int]:
    """The numbers of a usage block, with those of OpenAI's input details beside the rest."""
    if not isinstance(usage, dict):
        return {}
    found = [usage, *(d for name in _INPUT_DETAILS if isinstance(d := usage.get(name), dict))]
    return {k: v for part in found for k, v in part.items() if isinstance(v, int) and not isinstance(v, bool)}


def usage_per_answer(payload: Any) -> list[dict[str, int]]:
    """What each answer says it used. LiteLLM sends a list when the request named several models."""
    answers = payload if isinstance(payload, list) else [payload]
    return [_counts(a.get("usage")) if isinstance(a, dict) else {} for a in answers]


def tokens_per_call(path: str, payload: Any, calls: int) -> list[int]:
    """Tokens to count for each of the called models. 0 where the format reports none."""
    tokens = [_counted(path, counts) for counts in usage_per_answer(payload)]
    # Without one answer per model there is no telling which model answered.
    return tokens if len(tokens) == calls else [sum(tokens)] * calls


_EVENT_END = re.compile(rb"\r?\n\r?\n")
_FINISHED = re.compile(rb'"finish_reason"\s*:\s*"')
# After these a client knows that the answer is over. No text of an answer looks like them: JSON keeps it in one line.
_LAST_EVENT = re.compile(
    rb"^(?:data: ?\[DONE\]"
    rb'|(?:event: ?|data: ?\{"type": ?")(?:message_stop|response\.(?:completed|incomplete|failed))\b)',
    re.MULTILINE,
)


class StreamUsage:
    """Reads usage from the server-sent events of a response while they pass.

    With ``strip`` the usage chunk of a chat stream is taken out, because the gateway asked
    for it and the client did not. Events are then passed on whole.
    """

    def __init__(self, path: str, strip: bool):
        self._path = path
        self._strip = strip
        self._pending = b""
        self._searched = 0  # how far the pending bytes hold no end of an event
        self.counts: dict[str, int] = {}  # what it said so far
        self.complete = False  # it said what the whole answer used
        self.answered = False  # a chat answer is over. Only its usage is still to come
        self.over = False  # the last event was there
        self.pieces = 0  # events with a part of the answer, about one token each

    @property
    def tokens(self) -> int | None:
        """Tokens to count for the whole response, or None when it has not said."""
        return _counted(self._path, self.counts) if self.complete else None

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
        """Take what an event tells. True when it carries the usage and nothing else."""
        self.pieces += b'delta"' in event or b'"text"' in event
        if b'"finish_reason"' in event and _FINISHED.search(event):
            self.answered = True
        if _LAST_EVENT.search(event):
            self.over = True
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
            self.counts[name] = max(count, self.counts.get(name, 0))
        if "message" not in payload:
            self.complete = True
        choices = payload.get("choices")
        return isinstance(choices, list) and not any(
            c.get("delta") or c.get("text") or c.get("finish_reason") for c in choices if isinstance(c, dict)
        )
