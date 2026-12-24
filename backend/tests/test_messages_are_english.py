"""What the API answers is in English: other programs read its errors too, and the gateway passes them on."""

import ast
import re
from pathlib import Path

APP = Path(__file__).parents[1] / "app"
HANGUL = re.compile("[가-힣]")
# Texts for people here, not answers of the API: Slack messages and the names of the first presets.
KOREAN = {"clients/slack.py", "services/benchmark_presets.py"}


def _korean_texts(source: str) -> list[str]:
    """The strings with Korean in them as "line: text", without docstrings."""
    tree = ast.parse(source)
    docstrings = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return [
        f"{node.lineno}: {node.value}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and HANGUL.search(node.value)
    ]


def test_korean_is_found_in_plain_and_formatted_strings():
    source = '"""설명"""\nA = "없음"  # 주석\nB = f"{A} 모델"\n'
    assert _korean_texts(source) == ["2: 없음", "3:  모델"]


def test_no_korean_in_what_the_api_answers():
    found = {str(path.relative_to(APP)): _korean_texts(path.read_text(encoding="utf-8")) for path in APP.rglob("*.py")}
    assert {path: texts for path, texts in found.items() if texts and path not in KOREAN} == {}
