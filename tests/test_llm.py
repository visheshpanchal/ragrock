import base64
import sys
import types
from types import SimpleNamespace

import pytest

from ragrock.llm import (
    DEFAULT_PROMPT,
    AnthropicVisionClient,
    CallableVisionClient,
    LLMResult,
    OpenAICompatibleVisionClient,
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
def fake_anthropic(monkeypatch):
    calls = {}

    class Messages:
        def create(self, **kw):
            calls["create"] = kw
            return SimpleNamespace(
                content=[
                    SimpleNamespace(type="text", text="# Page\n"),
                    SimpleNamespace(type="tool_use"),
                    SimpleNamespace(type="text", text="body\n<<CONFIDENCE: 0.95>>"),
                ],
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
            )

    class Anthropic:
        def __init__(self, **kw):
            calls["init"] = kw
            self.messages = Messages()

    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=Anthropic))
    return calls


def test_anthropic_client(fake_anthropic):
    client = AnthropicVisionClient(model="claude-x", api_key="k", max_tokens=10, timeout=5)
    assert fake_anthropic["init"] == {"api_key": "k", "timeout": 5}

    res = client.transcribe(PNG, "do it")
    kw = fake_anthropic["create"]
    assert kw["model"] == "claude-x" and kw["max_tokens"] == 10 and kw["temperature"] == 0.0
    image, text = kw["messages"][0]["content"]
    assert base64.b64decode(image["source"]["data"]) == PNG
    assert image["source"]["media_type"] == "image/png"
    assert text == {"type": "text", "text": "do it"}

    assert res.markdown == "# Page\nbody"
    assert res.confidence == 0.95
    assert (res.input_tokens, res.output_tokens, res.model) == (100, 20, "claude-x")


@pytest.fixture
def fake_openai(monkeypatch):
    calls = {}

    class Completions:
        def create(self, **kw):
            calls["create"] = kw
            msg = SimpleNamespace(content=calls.get("reply", "text\n<<CONFIDENCE: 0.6>>"))
            return SimpleNamespace(
                choices=[SimpleNamespace(message=msg)],
                usage=calls.get("usage", SimpleNamespace(prompt_tokens=7, completion_tokens=8)),
            )

    class OpenAI:
        def __init__(self, **kw):
            calls["init"] = kw
            self.chat = SimpleNamespace(completions=Completions())

    monkeypatch.setitem(sys.modules, "openai", types.SimpleNamespace(OpenAI=OpenAI))
    return calls


def test_openai_client(fake_openai):
    client = OpenAICompatibleVisionClient(model="gpt", base_url="http://local/v1", api_key="x")
    assert fake_openai["init"] == {"api_key": "x", "base_url": "http://local/v1"}

    res = client.transcribe(PNG, "prompt")
    image, text = fake_openai["create"]["messages"][0]["content"]
    assert image["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert text["text"] == "prompt"
    assert (res.markdown, res.confidence, res.input_tokens, res.output_tokens) == (
        "text",
        0.6,
        7,
        8,
    )


def test_openai_client_handles_missing_content_and_usage(fake_openai):
    fake_openai["reply"] = None
    fake_openai["usage"] = None
    res = OpenAICompatibleVisionClient(model="gpt").transcribe(PNG, "p")
    assert res.markdown == "" and res.input_tokens == 0 and res.output_tokens == 0
