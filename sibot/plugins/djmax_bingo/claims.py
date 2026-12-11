"""Which player first submitted a screenshot, so that a repost of it, even
re-encoded, lights nothing for anyone else."""

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from PIL import Image

from .formatting import DUPLICATE_IMAGE
from .models import Analysis, Extraction, SeenImage
from .songs import normalize

_DHASH_SIZE = 16
# Bits (of 256) that may differ between a screenshot and a re-encoded or
# rescaled copy of it. Only screenshots whose readings also match are compared,
# so two players' different plays of a song never collide.
_DHASH_DISTANCE = 16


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
    """The result fields of a reading as canonical JSON; the composer and
    effector are left out, since they do not tell two plays apart."""
    fields = {
        "screen_type": extraction.screen_type,
        "song_title": normalize(extraction.song_title or ""),
        "mission_name": normalize(extraction.mission_name or ""),
        "mode": extraction.mode,
        "difficulty": extraction.difficulty,
        "score": extraction.score,
        "rate": None if extraction.rate is None else round(extraction.rate, 2),
        "best_combo": extraction.best_combo,
        "max_100": extraction.max_100,
        "max_1_to_90": extraction.max_1_to_90,
        "break_count": extraction.break_count,
        "judgments": extraction.judgments,
        "ladder_rounds": [
            [
                normalize(item.song_title or ""),
                item.mode,
                item.difficulty,
                item.left_score,
            ]
            for item in extraction.ladder_rounds or []
        ],
    }
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def screen(
    seen: Sequence[SeenImage], analyses: Sequence[Analysis], owner: str, now: datetime
) -> tuple[list[Analysis], list[SeenImage]]:
    """`analyses` with screenshots another player submitted first rejected,
    and the new claims `owner` makes on the remaining accepted ones."""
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
        if any(
            image.owner != owner
            and (
                image.sha256 == fingerprint.sha256
                or (
                    image.signature == reading
                    and _distance(image.dhash, fingerprint.dhash) <= _DHASH_DISTANCE
                )
            )
            for image in seen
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


def _distance(first: str, second: str) -> int:
    return (int(first, 16) ^ int(second, 16)).bit_count()
