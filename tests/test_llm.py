import base64
import sys
import types
from types import SimpleNamespace

import pytest

from ragrock.llm import (
    DEFAULT_PROMPT,
    CallableVisionClient,
    LLMResult,
    OpenRouterVisionClient,
    VisionLLMClient,
    parse_llm_output,
)

PNG = b"\x89PNG fake"


class TestParseLLMOutput:
    def test_extracts_confidence_and_strips_tag(self):
        res = parse_llm_output(
            "# Title\n\nBody\n<<CONFIDENCE: 0.87>>", model="m", in_tok=3, out_tok=4
        )
        assert res == LLMResult(
            markdown="# Title\n\nBody", confidence=0.87, model="m", input_tokens=3, output_tokens=4
        )

    def test_confidence_tag_is_case_and_space_insensitive(self):
        assert parse_llm_output("x << confidence : 1 >>").confidence == 1.0

    def test_no_confidence(self):
        res = parse_llm_output("plain")
        assert res.confidence is None and res.markdown == "plain"

    def test_none_input(self):
        assert parse_llm_output(None).markdown == ""

    @pytest.mark.parametrize("fence", ["```", "```markdown", "```md"])
    def test_strips_wrapping_code_fence(self, fence):
        res = parse_llm_output(f"{fence}\n# Hi\ntext\n```\n<<CONFIDENCE: 0.9>>")
        assert res.markdown == "# Hi\ntext"

    def test_illegible_penalty(self):
        res = parse_llm_output("one two [illegible] four\n<<CONFIDENCE: 0.9>>")
        # 1 illegible mark in 4 words -> penalty min(0.5, 2 * 1 / 4) = 0.5
        assert res.confidence == pytest.approx(0.4)

    def test_illegible_without_confidence_stays_none(self):
        assert parse_llm_output("[illegible]").confidence is None


def test_default_prompt_asks_for_confidence():
    assert "<<CONFIDENCE: X>>" in DEFAULT_PROMPT


def test_callable_client():
    seen = {}

    def fn(img, prompt):
        seen["args"] = (img, prompt)
        return "hello\n<<CONFIDENCE: 0.5>>"

    client = CallableVisionClient(fn, model="mine")
    assert isinstance(client, VisionLLMClient)
    res = client.transcribe(PNG, "p")
    assert seen["args"] == (PNG, "p")
    assert (res.markdown, res.confidence, res.model) == ("hello", 0.5, "mine")


# ---------------------------------------------------------- SDK-backed clients
@pytest.fixture
def fake_openrouter(monkeypatch):
    calls = {}

    class Chat:
        def send(self, **kw):
            calls["send"] = kw
            msg = SimpleNamespace(content=calls.get("reply", "text\n<<CONFIDENCE: 0.6>>"))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                model=calls.get("model", "vendor/model-2025"),
                usage=calls.get("usage", SimpleNamespace(prompt_tokens=7, completion_tokens=8)),
            )

    class OpenRouter:
        def __init__(self, **kw):
            calls["init"] = kw
            self.chat = Chat()

    monkeypatch.setitem(sys.modules, "openrouter", types.SimpleNamespace(OpenRouter=OpenRouter))
    return calls


def test_openrouter_client(fake_openrouter):
    client = OpenRouterVisionClient(model="vendor/model", api_key="k", max_tokens=10, timeout_ms=5)
    assert isinstance(client, VisionLLMClient)
    assert fake_openrouter["init"] == {"api_key": "k", "timeout_ms": 5}

    res = client.transcribe(PNG, "prompt")
    kw = fake_openrouter["send"]
    assert kw["model"] == "vendor/model" and kw["max_tokens"] == 10 and kw["temperature"] == 0.0
    image, text = kw["messages"][0]["content"]
    assert image["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert text == {"type": "text", "text": "prompt"}
    assert (res.markdown, res.confidence, res.input_tokens, res.output_tokens, res.model) == (
        "text",
        0.6,
        7,
        8,
        "vendor/model-2025",
    )


def test_openrouter_client_joins_text_content_parts(fake_openrouter):
    fake_openrouter["reply"] = [
        SimpleNamespace(type="text", text="# Page\n"),
        SimpleNamespace(type="image_url", image_url=None),
        SimpleNamespace(type="text", text="body\n<<CONFIDENCE: 0.95>>"),
    ]
    res = OpenRouterVisionClient(model="vendor/model").transcribe(PNG, "p")
    assert (res.markdown, res.confidence) == ("# Page\nbody", 0.95)


def test_openrouter_client_handles_missing_content_usage_and_model(fake_openrouter):
    fake_openrouter["reply"] = None
    fake_openrouter["usage"] = None
    fake_openrouter["model"] = None
    res = OpenRouterVisionClient(model="vendor/m").transcribe(PNG, "p")
    assert res.markdown == "" and res.input_tokens == 0 and res.output_tokens == 0
    assert res.model == "vendor/m"
