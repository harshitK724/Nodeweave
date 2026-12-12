"""Runs the shared vectors from packages/shared-schema (D1: the Python evaluator is authoritative)."""
import json
from pathlib import Path

import pytest

from nodeweave.core.expressions import ExpressionError, evaluate, render

VECTORS = json.loads(
    (Path(__file__).resolve().parents[3] / "packages/shared-schema/vectors/expressions.json").read_text()
)
CTX = VECTORS["context"]


@pytest.mark.parametrize("case", VECTORS["conditions"], ids=lambda c: c["expr"][:40])
def test_conditions(case):
    if "error" in case:
        with pytest.raises(ExpressionError, match=case["error"]):
            evaluate(case["expr"], CTX)
    else:
        assert evaluate(case["expr"], CTX) is case["expect"]


@pytest.mark.parametrize("case", VECTORS["templates"], ids=lambda c: str(c["input"])[:40])
def test_templates(case):
    if "error" in case:
        with pytest.raises(ExpressionError, match=case["error"]):
            render(case["input"], CTX)
    else:
        assert render(case["input"], CTX) == case["expect"]


def test_length_limit():
    with pytest.raises(ExpressionError, match="longer than"):
        evaluate("true or " * 200 + "true", CTX)
