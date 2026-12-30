"""Which model answers by what the input is: how long it is, and whether images or files come with it."""

import json
import threading

import pytest

from app import input_rules, limit_rules
from app.config import settings
from app.input_rules import choose, measure

CHAT_PATH = "chat/completions"
PNG = "data:image/png;base64," + "A" * 4000
TEXT = {"type": "text", "text": "hi"}


def said(*content):
    return {"messages": [{"role": "user", "content": list(content)}]}


def tokens(payload):
    return measure(payload)[0]


# ─── How long it is ───────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "expected"),
    [("a" * 4000, 1000), ("가" * 1100, 1000), ("a" * 2000 + "가" * 550, 1000), ("", 0), ("\ud800" * 11, 10)],
)
def test_the_length_is_guessed_by_the_kind_of_character(text, expected):
    assert abs(tokens({"input": text}) - expected) <= 1


@pytest.mark.parametrize(
    "payload",
    [
        {"messages": [{"role": "user", "content": "a" * 4000}]},
        said({"type": "text", "text": "a" * 4000}),
        {"messages": [], "system": "a" * 4000},
        {"messages": [], "system": [{"type": "text", "text": "a" * 4000}]},
        {"input": "a" * 4000},
        {"input": [{"role": "user", "content": [{"type": "input_text", "text": "a" * 4000}]}]},
        {"input": "", "instructions": "a" * 4000},
        {"input": [{"type": "function_call_output", "call_id": "c", "output": "a" * 4000}]},
        {"prompt": "a" * 4000},
        {"prompt": list(range(1000))},
        said({"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": "a" * 4000}}),
        said({"type": "document", "source": {"type": "content", "content": [{"type": "text", "text": "a" * 4000}]}}),
        said({"type": "tool_use", "id": "t", "name": "f", "input": {"text": "a" * 4000}}),
    ],
)
def test_all_that_goes_to_the_model_is_measured(payload):
    assert 1000 <= tokens(payload) <= 1020


def test_of_several_prompts_the_longest_counts():
    """Each of them is an input of its own."""
    assert tokens({"prompt": ["a" * 400, "a" * 4000, "a" * 40]}) == 1000
    assert tokens({"prompt": [[1, 2, 3], list(range(1000))]}) == 1000


@pytest.mark.parametrize("field", ["tools", "functions"])
def test_tools_are_measured_as_the_model_gets_them(field):
    """Their names and brackets go to the model as well."""
    tool = {"name": "f", "parameters": {"type": "object", "properties": {"a" * 400: {"type": "string"}}}}
    assert abs(tokens({field: [tool] * 3}) - 3 * len(json.dumps(tool)) / 4) <= 2
    assert tokens({field: "nonsense"}) < 5


@pytest.mark.parametrize("field", ["encrypted_content", "signature"])
def test_what_is_no_text_is_not_measured(field):
    assert tokens({"input": [{"type": "reasoning", field: "A" * 4000}]}) < 10


# ─── Images and files ─────────────────────────────────────────


@pytest.mark.parametrize(
    "payload",
    [
        said({"type": "image_url", "image_url": {"url": PNG}}),
        said({"type": "input_audio", "input_audio": {"data": "A" * 4000, "format": "wav"}}),
        said({"type": "video_url", "video_url": {"url": "https://x/v.mp4"}}),
        said({"type": "file", "file": {"file_data": "data:application/pdf;base64,AAAA"}}),
        said({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "A" * 4000}}),
        said({"type": "image", "source": {"type": "url", "url": "https://x/a.png"}}),
        said({"type": "image", "source": {"type": "file", "file_id": "file_1"}}),
        said({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": "AAAA"}}),
        said({"type": "document", "source": {"type": "content", "content": [{"type": "image", "source": {}}]}}),
        said({"type": "tool_result", "tool_use_id": "t", "content": [{"type": "image", "source": {}}]}),
        {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": PNG}]}]},
        {"input": [{"role": "user", "content": [{"type": "input_file", "file_id": "f"}]}]},
        {"input": [{"type": "function_call_output", "output": [{"type": "input_image", "image_url": PNG}]}]},
        {"input": [{"type": "image_generation_call", "result": "A" * 4000}]},
    ],
)
def test_an_image_or_a_file_is_found(payload):
    length, files, *_ = measure(payload)
    assert files == 1
    assert 1000 <= length <= 1020  # and what it is made of is no text


@pytest.mark.parametrize(
    "payload",
    [
        said(TEXT),
        {"input": "hi"},
        said({"type": "document", "source": {"type": "text", "data": "image_url"}}),
        {**said(TEXT), "tools": [{"function": {"parameters": {"properties": {"image_url": {"type": "image"}}}}}]},
        {**said(TEXT), "tools": [{"input_schema": {"properties": {"file_url": {}, "type": "file"}}}]},
        said({"type": "tool_use", "name": "f", "input": {"image_url": "x", "type": "image"}}),
        {"messages": [{"role": "assistant", "content": None, "tool_calls": [{"function": {"arguments": '{"a": 1}'}}]}]},
        said({"type": ["image"]}),
        {},
    ],
)
def test_text_about_images_is_text(payload):
    assert measure(payload)[1] == 0


# ─── The rules ────────────────────────────────────────────────

GLM = {"text": [[1000, "glm"], [2000, "glm-long"], [None, "deepseek"]], "media": [[3000, "glm-vision"], [None, "big"]]}
SERVED = ["glm", "glm-long", "deepseek", "glm-vision", "big", "other"]


@pytest.fixture
def rules(backend):
    backend.names = {"models": SERVED, "by_deployment_id": {"id-1": "glm"}, "by_target": {"hosted_vllm/glm": ["glm"]}}
    backend.input_rules = {"glm": GLM}
    return backend


async def chosen(payload, path=CHAT_PATH, in_query=False, headers=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return await choose(path, in_query, headers or {"content-type": "application/json"}, body, "sk-hong")


def of_length(count, model="glm", **more):
    return {"model": model, "prompt": "a" * 4 * count, **more}


@pytest.mark.parametrize(
    ("length", "models"),
    [
        (1, ["glm", "glm-long", "deepseek"]),
        (1000, ["glm", "glm-long", "deepseek"]),
        (1001, ["glm-long", "deepseek"]),
        (2000, ["glm-long", "deepseek"]),
        (2001, ["deepseek"]),
    ],
)
async def test_the_first_row_that_takes_the_input_answers(rules, length, models):
    assert (await chosen(of_length(length), "completions")).models == models


async def test_requests_with_an_image_have_rows_of_their_own(rules):
    image = {"type": "image_url", "image_url": {"url": PNG}}
    assert (await chosen({"model": "glm", **said(TEXT, image)})).models == ["glm-vision", "big"]
    assert (await chosen({"model": "glm", **said(image, image, image, image)})).models == ["big"]
    rules.input_rules = {"glm": GLM | {"media": None}}
    limit_rules.forget()
    assert (await chosen({"model": "glm", **said(TEXT, image)})).models == ["glm-long", "deepseek"]


async def test_only_the_model_changes(rules):
    payload = {
        "model": "glm",
        "messages": [{"role": "user", "content": "가나다 \ud800"}],
        "seed": 2**70,
        "x": [1.5, None],
    }
    raw = json.dumps(payload, indent=3).encode()
    choice = await chosen(raw)
    assert choice.body("glm") == raw
    assert json.loads(choice.body("glm-long")) == payload | {"model": "glm-long", "seed": float(2**70)}


@pytest.mark.parametrize("name", ["claude-router-" + b"glm".hex(), "glm[1m]", f"claude-router-{b'glm'.hex()}[1m]"])
async def test_the_names_shown_to_claude_code_have_the_rule_too(rules, name):
    choice = await chosen(of_length(1500, name), "completions")
    assert choice.models[0] == "glm-long"
    raw = json.dumps(of_length(1, name)).encode()
    assert (await chosen(raw, "completions")).body("glm") == raw


@pytest.mark.parametrize(
    "name", ["other", "id-1", "hosted_vllm/glm", "glm,other", "glm,", "unknown", "", None, 5, ["glm"]]
)
async def test_other_names_have_no_rule(rules, name):
    assert await chosen(of_length(1500, name), "completions") is None


@pytest.mark.parametrize(
    "path", ["embeddings", "messages/count_tokens", "responses/input_tokens", "images/edits", "models", ""]
)
async def test_other_paths_have_no_rule(rules, path):
    assert await chosen(of_length(1500), path) is None
    assert rules.asked == 0


@pytest.mark.parametrize("path", ["chat/completions", "completions", "messages", "responses"])
async def test_the_paths_with_rules(rules, path):
    assert (await chosen(of_length(1500), path)).models == ["glm-long", "deepseek"]


@pytest.mark.parametrize("field", ["previous_response_id", "conversation"])
async def test_what_goes_on_from_an_earlier_answer_stays_as_it_is(rules, field):
    """Nobody here knows how long that was, or which model gave it."""
    assert await chosen(of_length(1500, **{field: "resp_1"}), "responses") is None
    assert await chosen(of_length(1500, **{field: None}), "responses") is not None


@pytest.mark.parametrize(
    "payload",
    [
        {"tools": [{}] * 5000},
        {"functions": [{}] * 5000},
        said(*[{"type": "tool_use", "id": "1", "name": "f", "input": {}}] * 5000),
    ],
)
def test_many_small_tools_do_not_hold_up_the_others(monkeypatch, payload):
    """Writing each as JSON on its own takes thirty times as long: two seconds for 3 MB, and anybody can send that."""
    asked = []
    dumps = json.dumps
    monkeypatch.setattr(input_rules.json, "dumps", lambda *a, **k: asked.append(1) or dumps(*a, **k))
    assert tokens(payload) >= 2500
    assert len(asked) <= 3


@pytest.mark.parametrize(
    ("prompts", "expected"),
    [
        (["a" * 40] * 5000, 10),
        ([""] * 5000, 0),
        ([[1, 2, 3]] * 5000, 3),
        ([[]] * 5000, 0),
        ([{"input": {}}] * 5000, 0),  # no prompt at all
        ([None, 5, "a" * 40], 10),
    ],
)
def test_many_prompts_do_not_hold_up_the_others(monkeypatch, prompts, expected):
    asked = []
    measured = input_rules._measure
    monkeypatch.setattr(input_rules, "_measure", lambda *values: asked.append(1) or measured(*values))
    assert tokens({"prompt": prompts}) == expected
    assert len(asked) <= 3


@pytest.mark.parametrize(("size", "aside"), [(1000, False), (2**20, True)])
async def test_a_large_request_is_measured_aside(rules, monkeypatch, size, aside):
    """Made of a million empty messages it takes a third of a second, in which nobody else would be served."""
    threads, nothing = [], input_rules.Input(5, 0, "", 0)
    monkeypatch.setattr(input_rules, "measure", lambda payload: threads.append(threading.current_thread()) or nothing)
    assert (await chosen({"model": "glm", "messages": [{}], "x": "a" * size})).models[0] == "glm"
    assert [thread is not threading.main_thread() for thread in threads] == [aside]


async def test_a_model_in_the_query_or_a_form_stays_as_it_is(rules):
    assert await chosen(of_length(1500), "completions", in_query=True) is None
    assert await chosen(of_length(1500), "completions", headers={"content-type": "multipart/form-data"}) is None


@pytest.mark.parametrize(
    "body", [b"", b"{", b"[]", b'"glm"', b"null", b"\xff\xfe", b'{"model": "glm", "input": ' + b"[" * 200_000]
)
async def test_a_body_that_is_no_request_stays_as_it_is(rules, body):
    assert await chosen(body) is None


async def test_the_last_of_two_models_in_a_body_counts(rules):
    """LiteLLM reads it like this."""
    assert await chosen(b'{"model": "glm", "model": "other"}') is None
    assert (await chosen(b'{"model": "other", "model": "glm"}')).called == "glm"


async def test_a_model_that_is_gone_from_litellm_is_left_out(rules):
    rules.names["models"] = ["glm", "deepseek", "other"]
    assert (await chosen(of_length(1), "completions")).models == ["glm", "deepseek"]
    assert (await chosen(of_length(1500), "completions")).models == ["deepseek"]


async def test_when_all_of_them_are_gone_the_called_one_answers(rules):
    rules.names["models"] = ["glm", "other"]
    raw = json.dumps(of_length(1500)).encode()
    choice = await chosen(raw, "completions")
    assert choice.models == ["glm"]
    assert choice.body("glm") == raw


async def test_a_name_that_is_gone_from_litellm_has_no_rule(rules):
    rules.names["models"] = [name for name in SERVED if name != "glm"]
    assert await chosen(of_length(1500), "completions") is None


async def test_as_long_as_nobody_knows_what_litellm_has_all_of_it_is_there(rules):
    rules.names = None
    assert (await chosen(of_length(1500), "completions")).models == ["glm-long", "deepseek"]
    assert (await chosen(of_length(1500, "glm[1m]"), "completions")).models == ["glm-long", "deepseek"]


async def test_no_model_is_tried_twice(rules):
    rules.input_rules = {"glm": {"text": [[10, "glm"], [20, "other"], [None, "glm"]], "media": None}}
    assert (await chosen(of_length(1), "completions")).models == ["glm", "other"]
    assert (await chosen(of_length(15), "completions")).models == ["other", "glm"]


async def test_a_rule_of_the_model_it_goes_to_is_not_followed(rules):
    rules.input_rules["glm-long"] = {"text": [[1, "glm-long"], [None, "other"]], "media": None}
    assert (await chosen(of_length(1500), "completions")).models == ["glm-long", "deepseek"]


async def test_a_backend_from_before_the_rules_has_none(rules):
    rules.input_rules = None
    assert await chosen(of_length(1500), "completions") is None


async def test_where_to_count_stays_known_while_the_backend_does_not_know_it(rules):
    """It has just started, and LiteLLM does not answer it."""

    async def places():
        rules.now += limit_rules._RULES_TTL + 1
        return (await limit_rules.current_rules()).input_rules["glm"].count_at

    place = ["https://glm/v1/messages/count_tokens", "GLM"]
    rules.input_rules = {"glm": GLM | {"count_at": None}}
    assert await places() == ()
    for sent, known in (([place], (tuple(place),)), (None, (tuple(place),)), ([], ()), (None, ())):
        rules.input_rules = {"glm": GLM | {"count_at": sent}}
        assert await places() == known
    rules.input_rules = {"glm": GLM}
    assert await places() == ()


async def test_without_a_backend_there_are_no_rules(rules, monkeypatch):
    monkeypatch.setattr(settings, "backend_api_key", "")
    assert await chosen(of_length(1500), "completions") is None
    assert rules.asked == 0


async def test_rules_are_not_used_when_they_are_too_old(rules):
    assert await chosen(of_length(1500), "completions")
    rules.status = 500
    rules.now += limit_rules._RULES_MAX_AGE + 1
    assert await chosen(of_length(1500), "completions") is None
