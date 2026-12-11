"""Which player first submitted a screenshot, so that a repost of it, even
re-encoded or cropped, lights nothing for anyone else."""

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from PIL import Image

from .formatting import DUPLICATE_IMAGE
from .models import Analysis, Extraction, SeenImage
from .songs import normalize

_DHASH_SIZE = 16
# Bits (of 256) that may differ between a screenshot and a re-encoded or
# rescaled copy of it.
_DHASH_DISTANCE = 16
_PERFECT_SCORE = 1_000_000
_PERFECT_RATE = 100.0
# Fields older signatures carry that a cropped copy may lose.
_UNCOMPARED = ("mode", "difficulty")


def dhash(image: Image.Image) -> str:
    """Whether each pixel of a 17x16 greyscale thumbnail is brighter than its
    right neighbour, as 256 bits in hex."""
    width = _DHASH_SIZE + 1
    pixels = (
        image.convert("L")
        .resize((width, _DHASH_SIZE), Image.Resampling.LANCZOS)
        .tobytes()
    )
    bits = 0
    for row in range(_DHASH_SIZE):
        for column in range(row * width, row * width + _DHASH_SIZE):
            bits = bits << 1 | (pixels[column] > pixels[column + 1])
    return f"{bits:064x}"


def signature(extraction: Extraction) -> str:
    """The result fields of a reading as canonical JSON. Composer, effector,
    mode, and difficulty are left out: they do not tell two plays apart, and a
    crop can hide the mode and difficulty badges."""
    fields = {
        "screen_type": extraction.screen_type,
        "song_title": normalize(extraction.song_title or ""),
        "mission_name": normalize(extraction.mission_name or ""),
        "score": extraction.score,
        "rate": None if extraction.rate is None else round(extraction.rate, 2),
        "best_combo": extraction.best_combo,
        "max_100": extraction.max_100,
        "max_1_to_90": extraction.max_1_to_90,
        "break_count": extraction.break_count,
        "judgments": extraction.judgments,
        "ladder_rounds": [
            [normalize(item.song_title or ""), item.left_score]
            for item in extraction.ladder_rounds or []
        ],
    }
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def screen(
    seen: Sequence[SeenImage], analyses: Sequence[Analysis], owner: str, now: datetime
) -> tuple[list[Analysis], list[SeenImage]]:
    """`analyses` with screenshots another player submitted first rejected,
    and the new claims `owner` makes on the remaining accepted ones.

    Another player's image is a repost when its bytes are the same; when it
    reads as the same imperfect play, which two plays almost never share; or,
    for perfect plays and missions, which honest players can share, when it
    also looks the same."""
    others = [(image, _comparable(image.signature)) for image in seen]
    screened: list[Analysis] = []
    claims: dict[str, SeenImage] = {}
    known = {image.sha256 for image in seen}
    for analysis in analyses:
        fingerprint = analysis.fingerprint
        extraction = analysis.extraction
        if not analysis.accepted or fingerprint is None or extraction is None:
            screened.append(analysis)
            continue
        reading = signature(extraction)
        comparable = _comparable(reading)
        imperfect = _imperfect(extraction)
        if any(
            image.owner != owner
            and (
                image.sha256 == fingerprint.sha256
                or (
                    fields == comparable
                    and (
                        imperfect
                        or _distance(image.dhash, fingerprint.dhash) <= _DHASH_DISTANCE
                    )
                )
            )
            for image, fields in others
        ):
            screened.append(
                replace(analysis, rejection=DUPLICATE_IMAGE, cells=frozenset())
            )
            continue
        screened.append(analysis)
        if fingerprint.sha256 not in known:
            claims[fingerprint.sha256] = SeenImage(
                owner=owner,
                sha256=fingerprint.sha256,
                dhash=fingerprint.dhash,
                signature=reading,
                claimed_at=now,
            )
    return screened, list(claims.values())


def _comparable(reading: str) -> dict[str, Any]:
    """A signature without the fields a crop can hide, so signatures saved
    before they were dropped still match: ladder rounds were then
    [title, mode, difficulty, score], now [title, score]."""
    fields: dict[str, Any] = json.loads(reading)
    for key in _UNCOMPARED:
        fields.pop(key, None)
    fields["ladder_rounds"] = [
        [item[0], item[-1]] for item in fields.get("ladder_rounds") or []
    ]
    return fields


def _imperfect(extraction: Extraction) -> bool:
    """A play short of perfect: its reading identifies it among players."""
    match extraction.screen_type:
        case "freestyle" | "open_match":
            score, rate = extraction.score, extraction.rate
            return (score is not None and score < _PERFECT_SCORE) or (
                rate is not None and rate < _PERFECT_RATE
            )
        case "ladder_result":
            return any(
                item.left_score is not None and item.left_score < _PERFECT_SCORE
                for item in extraction.ladder_rounds or []
            )
        case _:
            return False


def _distance(first: str, second: str) -> int:
    return (int(first, 16) ^ int(second, 16)).bit_count()
