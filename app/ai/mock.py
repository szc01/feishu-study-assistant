from __future__ import annotations

import re

from app.domain.cards import (
    CardDraft,
    Confidence,
    GenerateCardsRequest,
    GenerateCardsResult,
)

_PARAGRAPH_RE = re.compile(r"\n\s*\n+")
_SENTENCE_RE = re.compile(r"[^。！？；!?;\n]+[。！？；!?;]?")
_WHITESPACE_RE = re.compile(r"\s+")


def _collapse_whitespace(value: str) -> str:
    return _WHITESPACE_RE.sub(" ", value).strip()


def _split_segments(source_text: str) -> list[tuple[int, str]]:
    segments: list[tuple[int, str]] = []
    for paragraph_index, paragraph in enumerate(_PARAGRAPH_RE.split(source_text), start=1):
        for match in _SENTENCE_RE.finditer(paragraph):
            segment = _collapse_whitespace(match.group(0))
            if segment:
                segments.append((paragraph_index, segment))
    if segments:
        return segments
    collapsed = _collapse_whitespace(source_text)
    return [(1, collapsed)] if collapsed else []


def _build_card(index: int, paragraph_index: int, segment: str) -> CardDraft:
    if len(segment) >= 80:
        confidence = Confidence.HIGH
    elif len(segment) >= 30:
        confidence = Confidence.MEDIUM
    else:
        confidence = Confidence.LOW
    return CardDraft(
        front=f"请回忆学习材料第 {index} 个知识点。",
        back=segment[:2000],
        tags=[f"mock-{index}", f"paragraph-{paragraph_index}"],
        source_quote=segment[:1000],
        confidence=confidence,
    )


class MockCardGenerator:
    async def generate(self, request: GenerateCardsRequest) -> GenerateCardsResult:
        segments = _split_segments(request.source_text)[: request.max_cards]
        cards = [
            _build_card(index, paragraph_index, segment)
            for index, (paragraph_index, segment) in enumerate(segments, start=1)
        ]
        return GenerateCardsResult.from_request(request, cards=cards, provider="mock")

    async def close(self) -> None:
        return None
