"""Which model answers a request, by what its input is: how long, and with images or files or without.

A super admin gives a model rows such as "up to 24,000 tokens: glm, all that is longer: glm-long". How
long an input is can only be guessed here, by its characters. A rule may also ask the server of the called
model, where the guess could be wrong; without an answer it is the guess that counts. When the model says
that the input is too long, the request goes to the model of the next row.
"""

import asyncio
import json
import logging
import random
from collections import Counter
from collections.abc import Mapping
from math import ceil
from time import monotonic
from typing import Any, NamedTuple

import httpx

from app import limit_rules, metering
from app.config import settings
from app.usage import read_json

logger = logging.getLogger(__name__)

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
# Base64, and what the marks around a message say.
_NO_TEXT = frozenset(("data", "file_data", "encrypted_content", "signature", "role", "type"))

# English and code have about 4 characters a token, Korean about 1.1. Measured with the tokenizers of Qwen3
# and DeepSeek. Tables of numbers have four times as many tokens as this says, Chinese half as many.
_ASCII_PER_TOKEN = 4
_OTHERS_PER_TOKEN = 1.1
_TOKENS_PER_FILE = 1000
_TOKENS_PER_MESSAGE = 5  # that say who speaks, and where it ends

# An input that seems this many times as long as the longest limit is longer for sure.
_FAR = 4

# Counting 100,000 tokens takes a model server 0.3 s. One that does not count is left alone for a while.
_COUNT_TIMEOUT = 2.0
_REST = 30.0
# What a server says about one input, and not about itself.
_NOT_THIS_ONE = (400, 413, 422)
# An answer that comes too late may be the fault of a very long input. For so many keys in a row it is the server's.
_LATE_FOR = 3

# Counting comes before the limits, which are those of the model that is called in the end. So it has limits of its own:
# a server has one thread for this and for the requests it answers, and a key over its RPM or budget shall not keep
# that busy.
_AT_ONCE = 4
_PAUSE = 10.0
_MAX_KEYS = 10_000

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


class Input(NamedTuple):
    """What a request brings to the model."""

    tokens: int  # about, all together
    files: int  # images, sounds and videos too
    text: str
    beside: int  # tokens that are not in the text


def _measure(*values: Any) -> tuple[str, int, int]:
    """The text, how much of the input is tokens already, and how many images and files there are."""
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
    return "".join([*texts, _as_json(called_with)] if called_with else texts), numbers, files


def measure(payload: dict) -> Input:
    """Reads the input, and guesses how many tokens it has."""
    tools = [_as_json(payload[field]) for field in ("tools", "functions") if isinstance(payload.get(field), list)]
    talk = [payload.get(field) for field in ("messages", "input")]
    leading = [payload.get(field) for field in ("system", "instructions")]
    messages = sum(len(said) if isinstance(said, list) else bool(said) for said in talk) + sum(map(bool, leading))
    beside = max(messages - 1, 0) * _TOKENS_PER_MESSAGE
    prompt = payload.get("prompt")
    if isinstance(prompt, list):
        # Each is an input of its own. Only the longest is looked at, so that a million of them take no time.
        prompts = [prompt] if prompt and isinstance(prompt[0], int) else prompt
        beside += max((len(one) for one in prompts if isinstance(one, list)), default=0)
        prompt = max((one for one in prompts if isinstance(one, str)), key=len, default="")
    text, numbers, files = _measure(*talk, *leading, tools, prompt)
    beside += numbers + files * _TOKENS_PER_FILE
    ascii_only = len(text.encode("ascii", "ignore"))
    guessed = ascii_only / _ASCII_PER_TOKEN + (len(text) - ascii_only) / _OTHERS_PER_TOKEN
    return Input(ceil(guessed) + beside, files, text, beside)


# ─── Asking the model server ──────────────────────────────────

# The address of a server and its name for the model. One address may have many models behind it.
Place = tuple[str, str]

_rests_until: dict[Place, float] = {}  # for one that did not count
_late: dict[Place, set[str]] = {}  # the hashes of the keys that had no answer in time, since the last count
_asked_now: Counter[str] = Counter()  # by address
_paused_until: dict[str, float] = {}  # by the hash of a key


def forget() -> None:
    """Start over, as in a new process."""
    _rests_until.clear()
    _late.clear()
    _asked_now.clear()
    _paused_until.clear()


def pause(key: str) -> None:
    """Count nothing for this key for a while: what was counted was refused, or took too long."""
    if len(_paused_until) >= _MAX_KEYS:
        _paused_until.clear()
    _paused_until[limit_rules.hash_key(key)] = monotonic() + _PAUSE


def _is_paused(key: str) -> bool:
    return monotonic() < _paused_until.get(limit_rules.hash_key(key), 0.0)


def _is_clear(steps: tuple[tuple[int | None, str], ...], given: Input) -> bool:
    """Whether the guess says which row it is, however wrong it may be. No text has more tokens than bytes."""
    if len(steps) < 2 or not given.text or given.tokens > _FAR * steps[-2][0]:
        return True
    return len(given.text.encode("utf-8", "surrogatepass")) + given.beside <= steps[0][0]


def _question(name: str, text: str) -> bytes:
    asked = {"model": name, "messages": [{"role": "user", "content": text}]}
    return json.dumps(asked, ensure_ascii=False).encode("utf-8", "replace")


async def _count(places: tuple[Place, ...], text: str, key: str) -> int | None:
    """How many tokens a server of the called model finds in ``text``. None when nobody says so in time."""
    # LiteLLM refuses a key that nobody knows, but only later.
    if not key or _is_paused(key) or await limit_rules.owner_of(key) is None:
        return None
    free = [place for place in places if monotonic() >= _rests_until.get(place, 0.0)]
    free = [(url, name) for url, name in free if _asked_now[url] < _AT_ONCE]
    if not free:
        return None
    url, name = random.choice(free)
    _asked_now[url] += 1
    try:
        return await _ask((url, name), text, key)
    finally:
        _asked_now[url] -= 1


def _is_always_late(place: Place, key: str) -> bool:
    keys = _late.setdefault(place, set())
    if len(keys) < _LATE_FOR:
        keys.add(limit_rules.hash_key(key))
    return len(keys) >= _LATE_FOR


async def _ask(place: Place, text: str, key: str) -> int | None:
    url, name = place
    content = await asyncio.to_thread(_question, name, text) if len(text) > _LARGE else _question(name, text)
    # Without a connection in half the time it is not the input that takes long.
    timeout = httpx.Timeout(_COUNT_TIMEOUT, connect=_COUNT_TIMEOUT / 2)
    try:
        async with (
            asyncio.timeout(_COUNT_TIMEOUT),
            httpx.AsyncClient(timeout=timeout, verify=settings.ssl_context) as client,
        ):
            answer = await client.post(url, content=content, headers={"content-type": "application/json"})
        if answer.status_code in _NOT_THIS_ONE:
            return None
        counted = answer.json()["input_tokens"] if answer.status_code == 200 else None
        why = f"status {answer.status_code}"
    except (TimeoutError, httpx.ReadTimeout, httpx.WriteTimeout):
        pause(key)
        if not _is_always_late(place, key):
            return None
        counted, why = None, "no answer in time"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError) as e:
        counted, why = None, type(e).__name__
    if type(counted) is int and counted >= 0:
        _rests_until.pop(place, None)
        _late.pop(place, None)
        return counted
    if place not in _rests_until:  # said once, and not again before it has counted
        logger.warning(
            "%s does not count tokens for %s (%s). The length of inputs is guessed meanwhile", url, name, why
        )
    _rests_until[place] = monotonic() + _REST
    return None


# ─── Choosing ─────────────────────────────────────────────────


class Choice(NamedTuple):
    """Who may answer a request."""

    models: list[str]  # the one for this input, then those for longer ones
    called: str  # the model with the rule
    payload: dict
    raw: bytes
    tokens: int  # of the input
    counted: bool  # by the model server, and not guessed

    def body(self, model: str) -> bytes:
        """The request as it goes to ``model``: as it came, but for the name."""
        return self.raw if model == self.called else json.dumps(self.payload | {"model": model}).encode()


async def choose(path: str, in_query: bool, headers: Mapping[str, str], body: bytes, key: str) -> Choice | None:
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
        given = await asyncio.to_thread(measure, payload) if len(body) > _LARGE else measure(payload)
    except RecursionError:
        return None
    steps = rule.media if given.files and rule.media else rule.text
    counted = None
    if rule.count_at and not _is_clear(steps, given) and not metering.is_mistaken(payload):
        counted = await _count(rule.count_at, given.text, key)
    tokens = given.tokens if counted is None else counted + given.beside
    first = next((i for i, (up_to, _) in enumerate(steps) if up_to is None or tokens <= up_to), len(steps))
    models = [model for _, model in steps[first:] if not rules.models or model in rules.models]
    return Choice(list(dict.fromkeys(models)) or [called], called, payload, body, tokens, counted is not None)
