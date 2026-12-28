"""Which model answers a request, by what its input is: how long, and with images or files or without.

A super admin gives a model rows such as "up to 24,000 tokens: glm, all that is longer: glm-long". How
long an input is can only be guessed here. When the model says that it is too long, the request goes to
the model of the next row.
"""

import asyncio
import json
from collections.abc import Mapping
from typing import Any, NamedTuple

from app import limit_rules
from app.config import settings
from app.usage import read_json

# Where a request has one input, and an answer to it.
_PATHS = frozenset(("chat/completions", "completions", "messages", "responses"))

# Goes on from an earlier answer. LiteLLM alone knows how long that was, and which model gave it.
_GOES_ON = ("previous_response_id", "conversation")

# The types of the parts of a message that are an image, a sound, a video or a file.
_MEDIA = frozenset(
    """
    image image_url image_file input_image image_generation_call computer_screenshot
    audio audio_url input_audio video video_url input_video file input_file document
    """.split()
)
_NO_TEXT = frozenset(("data", "file_data", "encrypted_content", "signature"))  # base64

# English and code have about 4 characters a token, Korean about 1.1. Measured with the tokenizers of Qwen3
# and DeepSeek. Reading a long input with a real one takes a second.
_ASCII_PER_TOKEN = 4
_OTHERS_PER_TOKEN = 1.1
_TOKENS_PER_FILE = 1000

# Measuring takes up to 0.1 s for 1 MB that is made for it. Larger requests do not hold up the others.
_LARGE = 2**18


def _is_media(part: dict) -> bool:
    kind = part.get("type")
    if not isinstance(kind, str) or kind not in _MEDIA:
        return False
    source = part.get("source")
    # Anthropic's documents may be a text, or parts like those of a message.
    return not (kind == "document" and isinstance(source, dict) and source.get("type") in ("text", "content"))


def _as_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _measure(*values: Any) -> tuple[float, int]:
    """Tokens of text, and how many images and files there are."""
    texts, called_with, numbers, files = [], [], 0, 0
    todo = list(values)
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, list):
            todo += item
        elif isinstance(item, dict):
            if _is_media(item):
                files += 1
            elif item.get("type") == "text" and isinstance(item.get("data"), str):  # of a document
                texts.append(item["data"])
            else:
                for name, value in item.items():
                    if name == "input" and isinstance(value, dict):  # what a tool was called with
                        called_with.append(value)
                    elif name not in _NO_TEXT:
                        todo.append(value)
        elif isinstance(item, int) and not isinstance(item, bool):
            numbers += 1  # input that is tokens already
    # As one: writing each on its own takes thirty times as long, and nobody else is served meanwhile.
    text = "".join([*texts, _as_json(called_with)] if called_with else texts)
    ascii_only = len(text.encode("ascii", "ignore"))
    return ascii_only / _ASCII_PER_TOKEN + (len(text) - ascii_only) / _OTHERS_PER_TOKEN + numbers, files


def measure(payload: dict) -> tuple[int, int]:
    """About how many tokens the input has, and how many images, sounds and files are in it."""
    tools = [_as_json(payload[field]) for field in ("tools", "functions") if isinstance(payload.get(field), list)]
    tokens, files = _measure(*(payload.get(field) for field in ("messages", "input", "system", "instructions")), tools)
    prompt = payload.get("prompt")
    if isinstance(prompt, list):
        # Each is an input of its own. Only the longest is looked at, so that a million of them take no time.
        prompts = [prompt] if prompt and isinstance(prompt[0], int) else prompt
        tokens += max((len(one) for one in prompts if isinstance(one, list)), default=0)
        prompt = max((one for one in prompts if isinstance(one, str)), key=len, default="")
    tokens += _measure(prompt)[0]
    return round(tokens) + files * _TOKENS_PER_FILE, files


class Choice(NamedTuple):
    """Who may answer a request."""

    models: list[str]  # the one for this input, then those for longer ones
    called: str  # the model with the rule
    payload: dict
    raw: bytes

    def body(self, model: str) -> bytes:
        """The request as it goes to ``model``: as it came, but for the name."""
        return self.raw if model == self.called else json.dumps(self.payload | {"model": model}).encode()


async def choose(path: str, in_query: bool, headers: Mapping[str, str], body: bytes) -> Choice | None:
    """None when the request goes on as it is. ``in_query`` says that its query names a model as well."""
    if path not in _PATHS or in_query or not (settings.backend_base_url and settings.backend_api_key):
        return None
    if "form" in headers.get("content-type", "").lower():
        return None
    rules = await limit_rules.current_rules()
    if rules is None or not rules.input_rules:
        return None
    try:
        payload = read_json(body)
        if not isinstance(payload, dict) or not isinstance(name := payload.get("model"), str):
            return None
        found = rules.input_rule(name)
        if found is None or any(payload.get(field) for field in _GOES_ON):
            return None
        called, rule = found
        tokens, files = await asyncio.to_thread(measure, payload) if len(body) > _LARGE else measure(payload)
    except RecursionError:
        return None
    steps = rule.media if files and rule.media else rule.text
    first = next((i for i, (up_to, _) in enumerate(steps) if up_to is None or tokens <= up_to), len(steps))
    models = [model for _, model in steps[first:] if not rules.models or model in rules.models]
    return Choice(list(dict.fromkeys(models)) or [called], called, payload, body)
