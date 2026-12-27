import pytest

from minicpmvocr.postprocess.markdown import split_text_block


@pytest.mark.parametrize(
    "block",
    [
        "```python\nfirst\n\n\nsecond\n```",
        "~~~python\nif flag:\n    print(1)\n~~~~",
        "````md\n```python\n    x = 1\n    y = 2\n```\n````",
        "  ```md\n~~~\n```more\n    example\n  ```\t",
    ],
)
def test_split_text_keeps_fenced_lines_literal(block):
    assert split_text_block(f"before\n{block}\nafter\nlast") == f"before\n\n{block}\n\nafter\n\nlast"


def test_unclosed_fence_protects_the_rest_of_the_block():
    content = "~~~~\n~~~\n  keep\n  both\n\n"
    assert split_text_block(content, protect_inline_math=True) == content


def test_blank_lines_outside_code_still_collapse():
    assert split_text_block("before\n\n\nafter") == "before\n\nafter"


def test_pipeline_keeps_code_literal_before_whitespace_and_formula_cleanup():
    from minicpmvocr.pipeline._text import _normalize_and_dedupe_blocks

    code = "~~~python\nif ok:\n    print(r'\\(x\\)')\n\n\n    done()\n~~~"
    content = "before   text\n" + code + "\nafter   text"
    for label in ("text", "inline_formula"):
        block = {"label": label, "content": content, "inline_formula_mixed": True}
        result, = _normalize_and_dedupe_blocks([block])
        assert result["content"] == "before text\n\n" + code + "\n\nafter text"
