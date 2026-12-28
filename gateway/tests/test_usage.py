"""Reading models and token usage. The payloads are what LiteLLM 1.102.0 sent in front of a vLLM server."""

import json
import time

import pytest

from app.usage import (
    StreamUsage,
    called_models,
    expected,
    poses_as_a_server,
    tokens_per_call,
    with_stream_usage,
)

DATA = "data:image/png;base64," + "A" * 40_000
CHAT_PATH, MESSAGES_PATH = "chat/completions", "messages"


@pytest.mark.parametrize(
    "part",
    [
        {"type": "image_url", "image_url": {"url": DATA}},
        {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
        {"type": "input_image", "image_url": DATA},
        {"type": "input_file", "file_id": "file-1"},
        {"type": "input_file", "filename": "a.pdf", "file_data": DATA},
        {"type": "file", "file": {"file_data": DATA}},
        {"type": "input_audio", "input_audio": {"data": "A" * 40_000, "format": "wav"}},
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 40_000}},
        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
        {"type": "document", "source": {"type": "file", "file_id": "file-1"}},
    ],
)
def test_an_image_or_a_file_is_expected_to_be_1000_tokens(part):
    asked = {"messages": [{"role": "user", "content": [part, {"type": "text", "text": "x" * 400}]}], "max_tokens": 5}
    found = expected("chat/completions", asked)
    assert found.files == 1 and found.output == 5
    assert found.input - 1000 == found.reserved - 5 < 200


def test_a_link_in_a_text_is_no_file():
    said = [{"role": "user", "content": "see data:x and https://example.com"}, {"url": "https://example.com"}]
    assert expected("chat/completions", {"messages": said}).files == 0


def reserved(path, payload):
    return expected(path, payload).reserved


@pytest.mark.parametrize(
    ("path", "asked", "most"),
    [
        ("chat/completions", {"max_tokens": 5000}, 5000),
        ("chat/completions", {"max_tokens": 300, "max_completion_tokens": 5000}, 5000),
        ("chat/completions", {"max_tokens": 5000, "max_completion_tokens": 300}, 5000),
        ("chat/completions", {"max_tokens": 5000, "n": 3}, 15_000),
        ("chat/completions", {"max_tokens": 5000, "n": None}, 5000),
        ("chat/completions", {"max_tokens": 10**18, "n": 10**18}, 10**9),
        ("chat/completions", {"n": 3}, None),
        ("completions", {"max_tokens": 100, "prompt": "hi"}, 100),
        ("completions", {"max_tokens": 100, "prompt": ["hi", "ho", "hey"], "n": 2}, 600),
        ("completions", {"max_tokens": 100, "prompt": [[1, 2], [3]]}, 200),
        ("completions", {"max_tokens": 100, "prompt": [1, 2, 3]}, 100),
        ("completions", {"max_tokens": 100, "prompt": []}, 100),
        ("chat/completions", {"max_tokens": None}, None),
        # What the gateway cannot read, the model server may. And what is said elsewhere may count instead.
        ("chat/completions", {"max_tokens": 5000, "n": "3"}, None),
        ("chat/completions", {"max_tokens": 5000, "n": 3.0}, None),
        ("chat/completions", {"max_tokens": 5000, "n": 0}, None),
        ("chat/completions", {"max_tokens": 1, "max_completion_tokens": "32000"}, None),
        ("chat/completions", {"max_tokens": -1}, None),
        ("chat/completions", {"max_tokens": True}, None),
        ("chat/completions", {"max_tokens": 1, "extra_body": {"max_tokens": 32_000}}, None),
        ("chat/completions", {"max_tokens": 1, "fallbacks": [{"model": "B", "max_tokens": 32_000}]}, None),
        ("chat/completions", {"max_tokens": 1, "fallbacks": ["B"]}, 1),
        ("completions", {"max_tokens": 1, "best_of": 20}, None),
        ("chat/completions", {"max_tokens": 1, "additional_drop_params": ["max_tokens"]}, None),
        ("chat/completions", {"max_tokens": 1, "nobody_knows": 1}, None),
        ("messages", {"max_tokens": 1, "max_completion_tokens": 32_000}, None),
        ("responses", {"max_output_tokens": 1, "max_tokens": 32_000}, None),
        ("chat/completions", {"max_tokens": 9, "model": "A", "messages": [], "stream": True, "temperature": 0}, 9),
        ("responses", {"max_output_tokens": 700}, 700),
        ("messages", {"max_tokens": 32_000}, 32_000),
        ("embeddings", {"input": "hi"}, 0),
        ("rerank", {"query": "hi", "documents": ["a"]}, 0),
        ("moderations", {"input": "hi"}, 0),
        ("embeddings", None, 0),
        ("responses/compact", {"input": "hi"}, None),
        ("images/generations", {"prompt": "hi", "n": 1}, None),
        ("audio/transcriptions", None, None),
        ("nobody/knows", {"max_tokens": 1}, None),
    ],
)
def test_the_output_a_request_allows(path, asked, most):
    assert expected(path, asked).most == most


# ─── Which models a request calls ─────────────────────────────


@pytest.mark.parametrize(
    ("in_query", "payload", "models"),
    [
        ([], {"model": "A"}, ["A"]),
        ([], {"model": "A, B,A"}, ["A", "B", "A"]),
        ([], {"model": ["A", "B"]}, ["A", "B"]),
        (["A"], {"model": "A"}, ["A"]),
        (["A,B", "A, B"], {"model": ["A", "B"]}, ["A", "B"]),
        (["", " "], {"model": "A"}, ["A"]),
        ([], {"model": "A", "fallbacks": ["B", {"model": "C", "fallbacks": ["D"]}]}, ["A", "B", "C", "D"]),
        ([], {"model": "A", "context_window_fallbacks": [{"A": ["B"]}]}, ["A", "B"]),
        ([], {"model": "A", "router_settings_override": {"fallbacks": [{"A": ["B"]}]}}, ["A", "B"]),
        ([], {"model": "A", "fallbacks": ["A"]}, ["A"]),
        (["B,A,B"], {"fallbacks": ["C"]}, ["B", "A", "B", "C"]),
        # LiteLLM walks over these the way Python does, and takes the names of an object.
        ([], {"model": "A", "fallbacks": {"B": 1}}, ["A", "B"]),
        ([], {"model": "A", "fallbacks": [{"A": {"B": 1}}]}, ["A", "B"]),
        ([], {"model": None}, []),
        ([], {"model": 5, "fallbacks": "B"}, []),
        ([], [], []),
        ([], None, []),
    ],
)
def test_every_model_a_request_may_call_is_found(in_query, payload, models):
    assert called_models(in_query, payload).models == models


def test_a_called_model_may_be_called_instead_of_another_as_well():
    asked = {"model": "A,F,F", "fallbacks": ["B", "A", {"model": "A"}]}
    assert called_models([], asked) == (["A", "F", "F", "B"], 3, ("A",))
    assert called_models([], {"model": "A", "fallbacks": ["B"]}) == (["A", "B"], 1, ())


LONG = [{"content": "x" * 2000}]


@pytest.mark.parametrize(
    "more",
    [
        {"fallbacks": ["B", {"model": "B", "messages": LONG}]},
        {"fallbacks": [{"messages": LONG}]},  # the same model once more
        {"context_window_fallbacks": [{"A": [{"model": "B", "messages": LONG}]}]},
        {"router_settings_override": {"fallbacks": [{"model": "B", "messages": LONG}]}},
        {"fallbacks": [{"model": "C", "fallbacks": [{"model": "B", "messages": LONG}]}]},
        {"extra_body": {"messages": LONG}},
        {"fallbacks": [{"model": "B", "extra_body": {"messages": LONG}}]},
    ],
)
def test_the_input_is_the_largest_a_request_may_send(more):
    """LiteLLM lays these over the request before it calls a model."""
    asked = {"model": "A", "messages": [{"content": "x" * 400}]}
    plain, likely = expected("chat/completions", asked), expected("chat/completions", asked | more)
    assert (plain.input, likely.input) == (100, 500)
    assert likely.reserved == plain.reserved + 400


def test_what_is_laid_over_a_request_adds_up():
    first, second = {"model": "B", "messages": LONG}, {"model": "C", "tools": "x" * 400}
    asked = {"model": "A", "messages": [{"content": "x" * 400}], "system": "x" * 40, "fallbacks": [first, second]}
    assert expected("chat/completions", asked).input == 500 + 100 + 10
    assert expected("chat/completions", asked | {"fallbacks": [{"model": "B", "messages": []}]}).input == 100 + 10


def test_files_only_a_fallback_has_count_as_well():
    picture = {"type": "image_url", "image_url": {"url": "https://x/y.png"}}
    asked = {"model": "A", "messages": [{"content": "x" * 400}]}
    likely = expected("chat/completions", asked | {"fallbacks": [{"messages": [{"content": [picture, picture]}]}]})
    assert (likely.text, likely.files) == (100, 2)


@pytest.mark.parametrize(
    ("model", "fallbacks", "named"),
    [
        ("A", [{"A": ["C"], "model": "B"}], ["A", "B", "C"]),
        ("A", ["X", {"A": [{"model": "C"}], "model": "B"}], ["A", "X", "B", "C"]),
        ("input", [{"input": ["B"]}], ["input", "B"]),
        ("messages", [{"messages": [{"model": "B", "fallbacks": [{"messages": ["C"]}]}]}], ["messages", "B", "C"]),
        ("A", [{"A": [{"C": ["D"], "model": "B"}]}], ["A", "B"]),  # only right below a field for fallbacks
    ],
)
def test_the_first_name_in_an_object_may_be_the_model_that_failed(model, fallbacks, named):
    """LiteLLM looks at nothing else to tell for which model the object lists others."""
    for field in ("fallbacks", "context_window_fallbacks", "content_policy_fallbacks"):
        assert called_models([], {"model": model, field: fallbacks}).models == named
        # The name it looks for may be said elsewhere.
        said = {"model": "Z", "litellm_metadata": {"model_group": model}, field: fallbacks}
        assert called_models([], said).models == ["Z", *named[1:]]


@pytest.mark.parametrize(
    "more",
    [
        {"input": ["C", {"model": "C"}]},
        {"messages": [{"role": "user", "content": ["C", {"type": "text", "model": "C"}]}]},
        {"tags": ["C"], "extra_body": {"C": 1}},
    ],
)
def test_what_a_fallback_sends_names_no_models(more):
    assert called_models([], {"model": "A", "fallbacks": [{"model": "B"} | more]}) == (["A", "B"], 1, ())


@pytest.mark.parametrize("name", ["input", "messages", "data", "file_data"])
def test_an_input_below_the_model_that_failed_counts(name):
    """Where images are is no way to hide one: they are not measured themselves."""
    first = {"model": "input", "messages": LONG[:0], "fallbacks": [{name: [{"model": "B", "input": LONG}]}]}
    second = first | {"fallbacks": [{"input": [{"model": "C"} | first]}]}
    assert expected("chat/completions", first).input >= 500
    assert expected("chat/completions", second).input >= 500


def test_many_fallbacks_are_read_in_no_time():
    began = time.perf_counter()
    called = called_models([], {"model": "A", "fallbacks": [{"model": "B"}] * 100_000})
    assert called.models == ["A", "B"]
    assert time.perf_counter() - began < 1


@pytest.mark.parametrize("names", ["x", "input", "fallbacks", "input messages prompt tools", "input data"])
def test_nested_fallbacks_are_measured_in_no_time(names):
    nested, names = ["B"], names.split()
    for i in range(5000):
        nested = [{names[i % len(names)]: [{"fallbacks": nested}], "query": "x" * 40}]
    began = time.perf_counter()
    asked = {"model": "A", "messages": LONG, "fallbacks": nested}
    assert called_models([], asked).models == ["A", "B"]
    assert expected("chat/completions", asked).input > 500
    assert not poses_as_a_server(asked)
    assert time.perf_counter() - began < 0.5


@pytest.mark.parametrize(
    ("outside", "model"), [(["B"], "A"), (["A,A"], "A"), (["B,A"], "A,B"), (["A", "B"], "B"), (["A", "B"], None)]
)
def test_different_models_in_two_places_cannot_be_told_apart(outside, model):
    """Some of LiteLLM's routes take the query over the body, and some do not look at it."""
    assert called_models(outside, {"model": model}) is None


def test_thousands_of_names_are_read_in_no_time():
    names = [f"m{i}" for i in range(6000)]
    began = time.perf_counter()
    called_models(names, {})
    called_models([",".join(names)] * 10, {"model": names})
    assert time.perf_counter() - began < 0.5


def test_deeply_nested_fallbacks_do_not_break_the_reader():
    nested = ["B"]
    for _ in range(5000):
        nested = [{"x": [{"fallbacks": nested}]}]
    assert called_models([], {"model": "A", "fallbacks": nested}).models == ["A", "B"]


# ─── Estimate ─────────────────────────────────────────────────

TEXT = "x" * 400  # 100 tokens


@pytest.mark.parametrize(
    ("path", "payload", "tokens"),
    [
        ("chat/completions", {"messages": [{"role": "", "content": TEXT}], "max_tokens": 50}, 150),
        ("chat/completions", {"messages": [{"role": "", "content": TEXT}], "max_completion_tokens": 9000}, 1100),
        ("chat/completions", {"messages": [{"role": "", "content": TEXT}]}, 1100),
        ("completions", {"prompt": TEXT, "max_tokens": 7}, 107),
        ("messages", {"system": TEXT, "messages": [{"role": "", "content": TEXT}], "max_tokens": 10}, 210),
        ("responses", {"instructions": TEXT, "input": TEXT, "max_output_tokens": 10}, 210),
        ("embeddings", {"input": [TEXT, TEXT]}, 200),
        ("embeddings", {"input": [[1, 2, 3], [4, 5]]}, 5),
        ("audio/transcriptions", {"model": "whisper"}, 0),
    ],
)
def test_the_tokens_a_request_reserves(path, payload, tokens):
    assert reserved(path, payload) == tokens


def test_images_and_audio_do_not_count_as_text():
    parts = [
        {"type": "", "text": TEXT},
        {"type": "", "image_url": {"url": "data:image/png;base64," + "A" * 100_000}},
        {"type": "", "source": {"type": "", "media_type": "", "data": "A" * 100_000}},
        {"type": "", "file": {"file_data": "A" * 100_000}},
        {"type": "", "encrypted_content": "A" * 100_000},
    ]
    assert reserved("chat/completions", {"messages": [{"role": "", "content": parts}], "max_tokens": 1}) == 101


def test_text_that_looks_like_a_data_url_counts():
    said = {"role": "", "content": "data:" + "A" * 395}
    assert reserved("chat/completions", {"messages": [said], "max_tokens": 1}) == 101
    assert reserved("responses", {"input": "data:" + "A" * 395, "max_output_tokens": 1}) == 101
    picture = {"type": "", "image_url": "data:image/png;base64," + "A" * 100_000}
    assert reserved("responses", {"input": [{"content": [picture]}], "max_output_tokens": 1}) == 1


# ─── Usage in a whole response ────────────────────────────────

CHAT = {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}}
CACHED = {
    "choices": [],
    "usage": {
        "prompt_tokens": 1000,
        "completion_tokens": 7,
        "total_tokens": 1007,
        "prompt_tokens_details": {"cached_tokens": 900},
    },
}
MESSAGES = {
    "type": "message",
    "usage": {
        "input_tokens": 11,
        "output_tokens": 7,
        "cache_creation_input_tokens": 100,
        "cache_read_input_tokens": 1000,
    },
}
RESPONSES = {
    "object": "response",
    "usage": {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18, "input_tokens_details": {"cached_tokens": 4}},
}


@pytest.mark.parametrize(
    ("path", "payload", "calls", "tokens"),
    [
        (CHAT_PATH, CHAT, 1, [18]),
        (CHAT_PATH, {"usage": {"prompt_tokens": 11, "completion_tokens": 7}}, 1, [18]),
        ("embeddings", {"data": [], "usage": {"prompt_tokens": 11, "total_tokens": 11}}, 1, [11]),
        ("audio/transcriptions", {"text": "transcribed"}, 1, [0]),
        (CHAT_PATH, {"usage": None}, 1, [0]),
        (CHAT_PATH, "text", 1, [0]),
        # One answer per model of a comma list, in the order asked.
        (CHAT_PATH, [CHAT, {"usage": {"total_tokens": 5}}], 2, [18, 5]),
        # Which of the named models answered is not known, so each is counted.
        (CHAT_PATH, CHAT, 2, [18, 18]),
        (CHAT_PATH, [CHAT, CHAT], 3, [36, 36, 36]),
        (CHAT_PATH, [CHAT, CACHED], 2, [18, 107]),
    ],
)
def test_tokens_of_a_whole_response(path, payload, calls, tokens):
    assert tokens_per_call(path, payload, calls) == tokens


@pytest.mark.parametrize(
    ("path", "usage", "tokens"),
    [
        (CHAT_PATH, CACHED["usage"], 107),
        ("responses", RESPONSES["usage"], 14),
        # Anthropic's input leaves out what was read from the cache and what was written to it.
        (MESSAGES_PATH, MESSAGES["usage"], 118),
        # A model of Anthropic's on the chat route. LiteLLM says twice what was cached.
        (
            CHAT_PATH,
            {
                "prompt_tokens": 1111,
                "completion_tokens": 7,
                "total_tokens": 1118,
                "cache_read_input_tokens": 1000,
                "cache_creation_input_tokens": 100,
                "prompt_tokens_details": {"cached_tokens": 1000, "cache_creation_tokens": 100},
            },
            118,
        ),
        # A model server that does not say what it read from its cache.
        (CHAT_PATH, {"prompt_tokens": 1000, "completion_tokens": 7, "prompt_tokens_details": None}, 1007),
        (CHAT_PATH, {"prompt_tokens": 1000, "total_tokens": 1007, "completion_tokens": 7}, 1007),
        # One that says it read more than there was.
        (CHAT_PATH, CACHED["usage"] | {"prompt_tokens_details": {"cached_tokens": 5000}}, 7),
        # Tokens that only the total has, such as those of a model's own tools.
        (CHAT_PATH, CACHED["usage"] | {"total_tokens": 1207}, 307),
    ],
)
def test_what_was_read_from_the_cache_does_not_count(path, usage, tokens):
    assert tokens_per_call(path, {"usage": usage}, 1) == [tokens]
    holder = {"response": {"usage": usage}} if path == "responses" else {"usage": usage}
    stream = StreamUsage(path, strip=False)
    stream.feed(sse(holder))
    assert stream.tokens == tokens


def test_a_message_that_says_at_its_start_what_was_cached():
    stream = StreamUsage(MESSAGES_PATH, strip=False)
    started = {"input_tokens": 11, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 100}
    stream.feed(sse({"type": "message_start", "message": {"usage": started | {"output_tokens": 1}}}))
    stream.feed(sse({"type": "message_delta", "usage": {"output_tokens": 7}}))
    assert stream.tokens == 118


# ─── Usage in a stream ────────────────────────────────────────


def sse(*events, eol="\n"):
    out = []
    for e in events:
        name = f"event: {e['type']}{eol}" if isinstance(e, dict) and "type" in e else ""
        out.append(f"{name}data: {e if isinstance(e, str) else json.dumps(e)}{eol}{eol}")
    return "".join(out).encode()


def chat_chunk(delta, finish=None, **more):
    return {
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    } | more


HELLO = chat_chunk({"role": "assistant", "content": "안녕"})
STOP = chat_chunk({}, "stop")
USAGE = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
LITELLM_USAGE = {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": {}}], "usage": USAGE}
VLLM_USAGE = {"object": "chat.completion.chunk", "choices": [], "usage": USAGE}
ANTHROPIC = sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 0, "output_tokens": 0}}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": 'he said "usage"'}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"input_tokens": 11, "output_tokens": 7}},
    {"type": "message_stop"},
)
RESPONSES_STREAM = sse(
    {"type": "response.created", "response": {"usage": None}},
    {"type": "response.output_text.delta", "delta": "hi"},
    {"type": "response.completed", "response": RESPONSES},
)


def relay(stream, body, size):
    out = b"".join(stream.feed(body[i : i + size]) for i in range(0, len(body), size))
    return out + stream.flush()


@pytest.mark.parametrize("size", [1, 2, 7, 10_000])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize("usage", [LITELLM_USAGE, VLLM_USAGE])
def test_usage_nobody_asked_for_is_taken_out_of_the_stream(usage, eol, size):
    stream = StreamUsage(CHAT_PATH, strip=True)
    asked = sse(HELLO, STOP, usage, "[DONE]", eol=eol)
    assert relay(stream, asked, size) == sse(HELLO, STOP, "[DONE]", eol=eol)
    assert stream.tokens == 18


@pytest.mark.parametrize("size", [1, 7, 10_000])
@pytest.mark.parametrize(
    ("path", "body", "tokens"),
    [
        (CHAT_PATH, sse(HELLO, STOP, LITELLM_USAGE, "[DONE]"), 18),
        (MESSAGES_PATH, ANTHROPIC, 18),
        ("responses", RESPONSES_STREAM, 14),
        (CHAT_PATH, sse(HELLO, STOP, "[DONE]"), None),
        (CHAT_PATH, b': keep-alive\n\ndata: not json with "usage"\n\n', None),
    ],
)
def test_other_streams_pass_untouched(path, body, tokens, size):
    stream = StreamUsage(path, strip=False)
    assert relay(stream, body, size) == body
    assert stream.tokens == tokens


@pytest.mark.parametrize("size", [1, 7, 10_000])
@pytest.mark.parametrize(
    ("events", "answered"),
    [
        ([HELLO], False),
        ([HELLO, STOP], True),
        ([chat_chunk({"content": 'it says "finish_reason": "stop"'}, None)], False),
        ([HELLO, {"choices": [{"index": 0, "text": "", "finish_reason": "length"}]}], True),
    ],
)
def test_a_stream_says_when_its_answer_is_over(events, answered, size):
    stream = StreamUsage(CHAT_PATH, strip=True)
    relay(stream, sse(*events), size)
    assert (stream.answered, stream.complete) == (answered, False)


@pytest.mark.parametrize(("body", "pieces"), [(sse(*[HELLO] * 40), 40), (ANTHROPIC, 2), (RESPONSES_STREAM, 1)])
def test_the_pieces_of_an_answer_are_counted(body, pieces):
    stream = StreamUsage(CHAT_PATH, strip=False)
    stream.feed(body)
    assert pieces <= stream.pieces <= pieces + 2, "the first and the last event may be empty"


def test_what_a_stream_used_is_there_before_it_is_complete():
    stream = StreamUsage(CHAT_PATH, strip=False)
    stream.feed(sse({"type": "message_start", "message": {"usage": {"input_tokens": 500, "output_tokens": 1}}}))
    assert (stream.counts, stream.complete) == ({"input_tokens": 500, "output_tokens": 1}, False)
    stream.feed(sse({"type": "message_delta", "usage": {"output_tokens": 40}}))
    assert (stream.counts, stream.complete) == ({"input_tokens": 500, "output_tokens": 40}, True)


def test_chunks_are_not_held_back_unless_an_event_may_have_to_go():
    half = sse(HELLO)[:20]
    assert StreamUsage(CHAT_PATH, strip=False).feed(half) == half
    assert StreamUsage(CHAT_PATH, strip=True).feed(half) == b""


def test_only_a_chunk_that_carries_nothing_else_is_taken_out():
    last = chat_chunk({"content": "!"}, "stop", usage=USAGE)
    stream = StreamUsage(CHAT_PATH, strip=True)
    assert relay(stream, sse(last), 10_000) == sse(last)
    assert stream.tokens == 18


def test_a_stream_cut_in_the_middle_of_an_event_is_passed_on_as_it_is():
    cut = sse(HELLO) + sse(STOP)[:-9]
    stream = StreamUsage(CHAT_PATH, strip=True)
    assert relay(stream, cut, 5) == cut
    assert stream.tokens is None


def test_the_start_of_a_message_is_not_its_final_usage():
    stream = StreamUsage(CHAT_PATH, strip=False)
    start = {"type": "message_start", "message": {"usage": {"input_tokens": 500, "output_tokens": 1}}}
    stream.feed(sse(start))
    assert stream.tokens is None
    # Anthropic itself leaves the input out of the last event.
    stream.feed(sse({"type": "message_delta", "usage": {"output_tokens": 40}}))
    assert stream.tokens == 540


# ─── Asking for usage ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("path", "payload", "options"),
    [
        ("chat/completions", {"stream": True}, {"include_usage": True}),
        ("completions", {"stream": True, "stream_options": None}, {"include_usage": True}),
        (
            "chat/completions",
            {"stream": True, "stream_options": {"include_usage": False, "x": 1}},
            {"include_usage": True, "x": 1},
        ),
        ("chat/completions", {"stream": True, "stream_options": {"include_usage": True}}, None),
        # Not a yes to LiteLLM, which then leaves the usage out of the answer.
        ("chat/completions", {"stream": True, "stream_options": {"include_usage": 1}}, {"include_usage": True}),
        ("chat/completions", {"stream": True, "stream_options": "x"}, {"include_usage": True}),
        ("chat/completions", {"stream": False}, None),
        ("chat/completions", {}, None),
        ("messages", {"stream": True}, None),
        ("responses", {"stream": True}, None),
    ],
)
def test_usage_is_asked_for_only_where_it_would_be_missing(path, payload, options):
    before = json.dumps(payload)
    asked = with_stream_usage(path, payload)
    assert (asked and asked["stream_options"]) == options
    assert json.dumps(payload) == before


def test_a_huge_event_does_not_hold_up_the_gateway():
    event = sse({"choices": [{"index": 0, "delta": {"content": "x" * 10_000_000}}]})
    stream, passed, began = StreamUsage(CHAT_PATH, strip=True), [], time.perf_counter()
    for i in range(0, len(event), 65536):
        passed.append(stream.feed(event[i : i + 65536]))
    assert time.perf_counter() - began < 1
    assert b"".join(passed) == event
