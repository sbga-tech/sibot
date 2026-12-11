"""Cross-field sanity checks that catch misread screenshots."""

from .formatting import (
    BREAK_MISMATCH,
    INCOMPLETE_SCREEN,
    JUDGMENTS_INVALID,
    MAX_1_TO_90_MISMATCH,
    MAX_100_MISMATCH,
    MISSING_BREAK,
    MISSING_MISSION,
    MISSING_SCORE,
    NO_PLAYED_ROUND,
    RATE_IMPOSSIBLE,
    ROUND_SCORE_OUT_OF_RANGE,
    SCORE_OUT_OF_RANGE,
    SCORE_RATE_MISMATCH,
    SPEED_OUT_OF_RANGE,
    WEIGHTED_RATE_MISMATCH,
)
from .models import JUDGMENT_KEYS, JUDGMENT_PERCENTS, Extraction

_MAX_SCORE = 1_000_000
_MAX_RATE = 100.0
# SCORE is RATE x 10000 plus a small combo bonus.
_SCORE_RATE_TOLERANCE = 0.08
# A single misread judgment digit moves the weighted rate further than this.
_WEIGHTED_RATE_TOLERANCE = 0.06
_HIGHEST_PARTIAL_PERCENT = 90
_LOWEST_PARTIAL_PERCENT = 1
# The SPEED setting the game allows.
_SPEED_RANGE = (0.5, 9.9)


def check(extraction: Extraction) -> str | None:
    """Why a reading cannot be trusted, or None if it is consistent."""
    match extraction.screen_type:
        case "freestyle":
            return (
                _check_chart(extraction)
                or _check_score(extraction)
                or _check_judgments(extraction)
                or _check_speed(extraction)
            )
        case "open_match":
            return (
                _check_chart(extraction)
                or _check_score(extraction)
                or _check_open_match(extraction)
            )
        case "ladder_result":
            return _check_ladder(extraction)
        case "mission_clear":
            if not (extraction.mission_name or "").strip():
                return MISSING_MISSION
            return None
        case _:
            return None


def _check_chart(extraction: Extraction) -> str | None:
    """A real screenshot can hide one of the mode and difficulty badges (a tight
    crop, an overlay), but not both: that is a cut-out of the score area."""
    if extraction.mode is None and extraction.difficulty is None:
        return INCOMPLETE_SCREEN
    return None


def _check_score(extraction: Extraction) -> str | None:
    score, rate = extraction.score, extraction.rate
    if score is None or rate is None:
        return MISSING_SCORE
    if not (0 <= score <= _MAX_SCORE and 0.0 <= rate <= _MAX_RATE):
        return SCORE_OUT_OF_RANGE
    if abs(score / 10000.0 - rate) > _SCORE_RATE_TOLERANCE:
        return SCORE_RATE_MISMATCH
    return None


def _check_judgments(extraction: Extraction) -> str | None:
    judgments = extraction.judgments
    if judgments is None:
        return None
    total = sum(judgments.values())
    if (
        set(judgments) != set(JUDGMENT_KEYS)
        or any(count < 0 for count in judgments.values())
        or total <= 0
    ):
        return JUDGMENTS_INVALID
    partial = sum(judgments[str(percent)] for percent in JUDGMENT_PERCENTS[1:])
    weighted = (
        sum(percent * judgments[str(percent)] for percent in JUDGMENT_PERCENTS) / total
    )
    # `rate` is present: _check_score ran first.
    failures = (
        (
            extraction.max_100 is not None and judgments["100"] != extraction.max_100,
            MAX_100_MISMATCH,
        ),
        (
            extraction.max_1_to_90 is not None and partial != extraction.max_1_to_90,
            MAX_1_TO_90_MISMATCH,
        ),
        (
            extraction.break_count is not None
            and judgments["break"] != extraction.break_count,
            BREAK_MISMATCH,
        ),
        (
            abs(weighted - (extraction.rate or 0.0)) > _WEIGHTED_RATE_TOLERANCE,
            WEIGHTED_RATE_MISMATCH,
        ),
    )
    return next((reason for failed, reason in failures if failed), None)


def _check_open_match(extraction: Extraction) -> str | None:
    breaks = extraction.break_count
    if breaks is None or breaks < 0:
        return MISSING_BREAK
    perfect, partial = extraction.max_100, extraction.max_1_to_90
    if perfect is None or partial is None:
        return None
    total = perfect + partial + breaks
    if perfect < 0 or partial < 0 or total <= 0:
        return RATE_IMPOSSIBLE
    rate = extraction.rate or 0.0
    lowest = (100 * perfect + _LOWEST_PARTIAL_PERCENT * partial) / total
    highest = (100 * perfect + _HIGHEST_PARTIAL_PERCENT * partial) / total
    if not (lowest - _SCORE_RATE_TOLERANCE <= rate <= highest + _SCORE_RATE_TOLERANCE):
        return RATE_IMPOSSIBLE
    if rate == _MAX_RATE and (breaks or partial):
        return RATE_IMPOSSIBLE
    return None


def _check_ladder(extraction: Extraction) -> str | None:
    scores = [
        item.left_score
        for item in extraction.ladder_rounds or []
        if item.left_score is not None
    ]
    if not scores:
        return NO_PLAYED_ROUND
    if any(not 0 <= score <= _MAX_SCORE for score in scores):
        return ROUND_SCORE_OUT_OF_RANGE
    return None


def _check_speed(extraction: Extraction) -> str | None:
    low, high = _SPEED_RANGE
    if extraction.speed is not None and not low <= extraction.speed <= high:
        return SPEED_OUT_OF_RANGE
    return None
