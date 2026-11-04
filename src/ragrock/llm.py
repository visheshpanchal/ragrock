"""Vision-LLM clients used to transcribe scanned / low-confidence PDF pages.

Any object with a ``transcribe(image_png: bytes, prompt: str) -> LLMResult`` method works,
so you can plug in your own provider. Two ready-made clients are included:

* ``AnthropicVisionClient``  - Claude models via the ``anthropic`` SDK
* ``OpenAICompatibleVisionClient`` - OpenAI, Azure, vLLM, Ollama, LM Studio ... via ``openai`` SDK
"""

from __future__ import annotations

import base64
import re
from typing import Callable, Optional, Protocol, runtime_checkable

from pydantic import BaseModel, Field

DEFAULT_PROMPT = """You are a precise document transcription engine for a RAG pipeline.
Transcribe ALL content of this document page image into clean GitHub-flavoured Markdown.

Rules:
- Preserve reading order. For multi-column layouts read column by column.
- Use #, ##, ### for headings according to visual hierarchy.
- Render tables as Markdown tables; keep every row and column.
- Keep lists as Markdown lists, keep numbering.
- Write math in LaTeX ($...$ inline, $$...$$ display).
- For figures/charts write one line: [Figure: short description].
- Do NOT summarise, translate, correct, or invent text. Copy it exactly.
- Mark unreadable words as [illegible].
- Omit running page headers/footers and page numbers.
- Output only the Markdown, no commentary and no code fences around it.
- On the very last line output exactly: <<CONFIDENCE: X>> where X is 0.00-1.00,
  your honest estimate of the transcription accuracy for this page."""

_CONF_RE = re.compile(r"<<\s*CONFIDENCE\s*:\s*([01](?:\.\d+)?)\s*>>", re.I)
_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(.*?)\n```\s*$", re.S)


class LLMResult(BaseModel):
    markdown: str
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    model: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0


@runtime_checkable
class VisionLLMClient(Protocol):
    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult: ...


def parse_llm_output(
    raw: str, model: Optional[str] = None, in_tok: int = 0, out_tok: int = 0
) -> LLMResult:
    """Strip code fences, pull out the self-reported confidence, penalise [illegible] marks."""
    raw = raw or ""
    conf: Optional[float] = None
    m = _CONF_RE.search(raw)
    if m:
        conf = min(1.0, max(0.0, float(m.group(1))))
        raw = _CONF_RE.sub("", raw)
    fence = _FENCE_RE.match(raw.strip())
    md = fence.group(1) if fence else raw
    md = md.strip()

    illegible = md.lower().count("[illegible]")
    if conf is not None and illegible:
        words = max(len(md.split()), 1)
        conf = max(0.0, conf - min(0.5, 2.0 * illegible / words))
    return LLMResult(
        markdown=md, confidence=conf, model=model, input_tokens=in_tok, output_tokens=out_tok
    )


class AnthropicVisionClient:
    """Claude via the ``anthropic`` SDK (``pip install anthropic``)."""

    def __init__(
        self,
        model: str = "claude-sonnet-5-5",
        api_key: Optional[str] = None,
        max_tokens: int = 8000,
        temperature: float = 0.0,
        **client_kwargs,
    ) -> None:
        import anthropic

        self.client = anthropic.Anthropic(api_key=api_key, **client_kwargs)
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature

    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/png",
                                "data": base64.b64encode(image_png).decode(),
                            },
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        usage = getattr(resp, "usage", None)
        return parse_llm_output(
            text,
            self.model,
            getattr(usage, "input_tokens", 0) or 0,
            getattr(usage, "output_tokens", 0) or 0,
        )


class OpenAICompatibleVisionClient:
    """Any OpenAI-compatible chat endpoint with image input (``pip install openai``).

    Examples:
        OpenAICompatibleVisionClient(model="gpt-4o")
        OpenAICompatibleVisionClient(model="qwen2.5vl", base_url="http://localhost:11434/v1", api_key="ollama")
    """

    def __init__(
        self,
        model: str,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        max_tokens: int = 8000,
        temperature: float = 0.0,
        **client_kwargs,
    ) -> None:
        from openai import OpenAI

        self.client = OpenAI(api_key=api_key, base_url=base_url, **client_kwargs)
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature

    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
        data_url = "data:image/png;base64," + base64.b64encode(image_png).decode()
        resp = self.client.chat.completions.create(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": data_url}},
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        )
        text = resp.choices[0].message.content or ""
        usage = getattr(resp, "usage", None)
        return parse_llm_output(
            text,
            self.model,
            getattr(usage, "prompt_tokens", 0) or 0,
            getattr(usage, "completion_tokens", 0) or 0,
        )


class CallableVisionClient:
    """Wrap a plain function ``fn(image_png, prompt) -> str`` as a client."""

    def __init__(self, fn: Callable[[bytes, str], str], model: str = "custom") -> None:
        self.fn = fn
        self.model = model

    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
        return parse_llm_output(self.fn(image_png, prompt), self.model)
