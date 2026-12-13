"""Frozen result models for a transcription."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Segment:
    """One segment of a transcript, with start and end in seconds."""

    start_s: float
    end_s: float
    text: str


@dataclass(frozen=True)
class Transcript:
    """A complete transcription."""

    text: str
    segments: list[Segment]
    words: list[Segment]
    language: str
    duration_s: float
    model: str = ""
