import pytest

from app.services import engine_record as er


def rec(image="vllm:v1", command=(), args=()):
    return {"container": "vllm", "image": image, "command": list(command), "args": list(args)}


def test_equivalent_spellings_are_equal():
    a = rec(args=["--model", "/m", "--max-num-seqs=64", "--enable_prefix_caching", "--tp", "2"])
    b = rec(args=["--tp", "2", "--enable-prefix-caching", "--model", "/m", "--max-num-seqs", "64"])
    assert er.diff_records(a, b) is None


def test_changes_are_grouped_by_kind():
    base = rec(args=["--model", "/m", "--max-num-seqs", "64", "--enforce-eager"])
    live = rec(image="vllm:v2", args=["--model", "/m", "--max-num-seqs", "128", "--gpu-memory-utilization", "0.85"])
    assert er.diff_records(base, live) == {
        "image": {"portal": "vllm:v1", "cluster": "vllm:v2"},
        "added": {"gpu-memory-utilization": ["0.85"]},
        "removed": {"enforce-eager": [None]},
        "changed": {"max-num-seqs": {"portal": ["64"], "cluster": ["128"]}},
    }


def test_repeated_flags_compare_count_order_and_value():
    base = rec(args=["--max-model-len", "8192", "--max-model-len", "16384"])
    assert er.diff_records(base, rec(args=["--max-model-len", "8192", "--max-model-len", "16384"])) is None
    assert er.diff_records(base, rec(args=["--max-model-len", "8192", "--max-model-len", "32768"]))["changed"] == {
        "max-model-len": {"portal": ["8192", "16384"], "cluster": ["8192", "32768"]}
    }
    assert "changed" in er.diff_records(base, rec(args=["--max-model-len", "16384"]))


def test_command_and_other_tokens():
    base = rec(command=["python3", "-m", "sglang.launch_server"], args=["-tp", "2", "--x", "-1"])
    assert er.diff_records(base, rec(command=base["command"], args=["--x", "-1", "-tp", "2"])) is None
    live = rec(command=["python3", "-m", "sglang.launch_server", "--debug"], args=["-tp", "4", "--x", "-1"])
    assert er.diff_records(base, live) == {
        "command": {"portal": base["command"], "cluster": live["command"]},
        "others": {"portal": ["-tp", "2"], "cluster": ["-tp", "4"]},
    }
    assert er.diff_records(base, live, compare_command=False, compare_others=False) is None


def test_ignored_keys_and_a_missing_container():
    base = rec(args=["--port", "8000", "--a", "1"])
    assert er.diff_records(base, rec(args=["--a", "1"]), ignore_keys=frozenset({"port"})) is None
    assert er.diff_records(rec(args=["--a", "1"]), {}) == {
        "image": {"portal": "vllm:v1", "cluster": None},
        "removed": {"a": ["1"]},
    }


def test_record_round_trip():
    r = er.engine_record({"name": "vllm", "image": "i", "args": ["--a", 1]})
    assert r == {"container": "vllm", "image": "i", "command": [], "args": ["--a", "1"]}
    assert er.parse_record(er.record_json(r)) == r
    assert er.parse_record(None) is None and er.parse_record("{") is None
    assert er.parse_record('{"image": "x"}') is None


def test_without_record_strips_only_the_record_and_its_hash():
    stamp = er.metadata_for({"container": "vllm", "image": "i", "command": [], "args": []})
    metadata = {"annotations": {**stamp["annotations"], "keep": "1"}, "labels": {**stamp["labels"], "app": "x"}}
    m = {"kind": "Deployment", "metadata": metadata}
    assert er.without_record([m]) == [
        {"kind": "Deployment", "metadata": {"annotations": {"keep": "1"}, "labels": {"app": "x"}}}
    ]
    assert er.ANNOTATION in m["metadata"]["annotations"] and er.LABEL in m["metadata"]["labels"]


def test_the_hash_names_one_record_and_fits_a_label():
    record = {"container": "vllm", "image": "i", "command": [], "args": ["--a", "1"]}
    stamp = er.metadata_for(record)
    assert stamp == {
        "annotations": {er.ANNOTATION: er.record_json(record)},
        "labels": {er.LABEL: er.record_hash(record)},
    }
    assert len(er.record_hash(record)) == 16 and er.record_hash(record).isalnum()
    assert er.record_hash(er.parse_record(er.record_json(record))) == er.record_hash(record)
    assert er.record_hash({**record, "image": "j"}) != er.record_hash(record)


@pytest.mark.parametrize(
    "args, groups",
    [
        (["--model", "/m", "--lora-modules", "a=/a", "b=/b", "--port", "8000"], [("--lora-modules", ("b=/b",))]),
        (["--a", "1", "-tp", "4", "-v", "--b=2", "x"], [("-tp", ("4",)), ("-v", ()), ("--b", ("x",))]),
        (["serve", "/m", "--port", "8000"], [("", ("serve", "/m"))]),
        (["--a", "1", "--", "x", "--y"], [("--", ("x", "--y"))]),
        (["--temp", "-1", "-tp", "-2"], [("-tp", ("-2",))]),
        ([], []),
    ],
)
def test_tokens_outside_flags_are_grouped_with_what_they_follow(args, groups):
    assert er.loose_groups(args) == groups
