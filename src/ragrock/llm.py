"""Vision-LLM clients used to transcribe scanned / low-confidence PDF pages.

Any object with a ``transcribe(image_png: bytes, prompt: str) -> LLMResult`` method works,
so you can plug in your own provider. Ready-made clients:

* ``OpenRouterVisionClient`` - any vision model on OpenRouter via the ``openrouter`` SDK
* ``CallableVisionClient``   - wrap a plain function (local models, custom endpoints ...)
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable
from typing import Protocol, runtime_checkable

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
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0


@runtime_checkable
class VisionLLMClient(Protocol):
    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult: ...


def parse_llm_output(
    raw: str, model: str | None = None, in_tok: int = 0, out_tok: int = 0
) -> LLMResult:
    """Strip code fences, pull out the self-reported confidence, penalise [illegible] marks."""
    raw = raw or ""
    conf: float | None = None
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


class OpenRouterVisionClient:
    """Any vision model on OpenRouter via the ``openrouter`` SDK (``pip install openrouter``).

    The API key defaults to the ``OPENROUTER_API_KEY`` environment variable.

    Examples:
        OpenRouterVisionClient()
        OpenRouterVisionClient(model="openai/gpt-4o", provider={"sort": "price"})
    """

    def __init__(
        self,
        model: str,
        api_key: str | None = None,
        max_tokens: int = 8000,
        temperature: float = 0.0,
        **client_kwargs,
    ) -> None:
        from openrouter import OpenRouter

        self.client = OpenRouter(api_key=api_key, **client_kwargs)
        self.model = model
        self.max_tokens = max_tokens
        self.temperature = temperature

    def transcribe(self, image_png: bytes, prompt: str) -> LLMResult:
        data_url = "data:image/png;base64," + base64.b64encode(image_png).decode()
        resp = self.client.chat.send(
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
        content = resp.choices[0].message.content if resp.choices else None
        if isinstance(content, list):  # content parts -> keep only the text ones
            content = "".join(getattr(p, "text", None) or "" for p in content)
        usage = getattr(resp, "usage", None)
        return parse_llm_output(
            content or "",
            getattr(resp, "model", None) or self.model,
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
