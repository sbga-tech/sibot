"""The 5x5 board: which cells a screenshot lights, and line, score and rank math."""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timezone

from .models import JUDGMENT_PERCENTS, Extraction, PlayerState
from .songs import Song, SongIndex, normalize

COLUMNS = "ABCDE"
ROWS = "12345"
CELLS = tuple(f"{column}{row}" for row in ROWS for column in COLUMNS)
LINES: tuple[tuple[str, ...], ...] = (
    *(tuple(f"{column}{row}" for column in COLUMNS) for row in ROWS),
    *(tuple(f"{column}{row}" for row in ROWS) for column in COLUMNS),
    tuple(f"{column}{row}" for column, row in zip(COLUMNS, ROWS, strict=True)),
    tuple(f"{column}{row}" for column, row in zip(COLUMNS, ROWS[::-1], strict=True)),
)
LINE_POINTS = 3
_NEVER = datetime.max.replace(tzinfo=timezone.utc)

_BIG_COMBO = 8000
_SEVENS = 4
_RATE_WINDOW = (95.00, 95.20)
_RATE_EPSILON = 1e-6
_ZERO_BREAK_RATE = 96.00
_MAX_SLOW_SPEED = 2.0
_LIT_TIERS = 9
_SC_LEVEL = 10
_MY_JEALOUSY = 209
_BLACK_SWAN = 305
_TRIPLE_DIGIT = re.compile(r"(\d)\1\1")
_MISSIONS = {
    normalize("Metro Drive"): "B1",
    normalize("iDOL SET"): "D3",
    normalize("Messenger of Fate"): "A4",
}
_SONG_CELLS: tuple[tuple[str, Callable[[Song], bool]], ...] = (
    ("C1", lambda song: song.id == _MY_JEALOUSY),
    ("E3", lambda song: song.id == _BLACK_SWAN),
    ("A2", lambda song: song.bpm_ge_200),
    ("E2", lambda song: song.is_collab),
    ("B3", lambda song: song.is_chinese_artist),
    ("E4", lambda song: song.bpm_le_100),
    ("C5", lambda song: song.is_nb_ranger),
    ("B2", lambda song: song.is_long_version),
)


def evaluate(extraction: Extraction, songs: SongIndex) -> frozenset[str]:
    """Cells an accepted reading lights. Song-property cells hold if any song the
    title can be has the property."""
    match extraction.screen_type:
        case "mission_clear":
            cell = _MISSIONS.get(normalize(extraction.mission_name or ""))
            return frozenset({cell} if cell else ())
        case "ladder_result":
            return _ladder_cells(extraction, songs)
        case "freestyle" | "open_match":
            return _result_cells(extraction, songs)
        case _:
            return frozenset()


def unresolved_titles(extraction: Extraction, songs: SongIndex) -> tuple[str, ...]:
    """Titles in a reading that match no song."""
    if extraction.screen_type == "ladder_result":
        titles = [
            item.song_title or ""
            for item in extraction.ladder_rounds or []
            if item.left_score is not None
        ]
        return tuple(title for title in titles if not songs.resolve(title))
    if extraction.screen_type in {"freestyle", "open_match"}:
        title = extraction.song_title or ""
        return () if songs.resolve(title, extraction.composer) else (title,)
    return ()


def _ladder_cells(extraction: Extraction, songs: SongIndex) -> frozenset[str]:
    played = [
        item for item in extraction.ladder_rounds or [] if item.left_score is not None
    ]
    if not played:
        return frozenset()
    cells = {"D5"}
    for item in played:
        candidates = songs.resolve(item.song_title or "")
        cells.update(_song_cells(candidates))
        cells.update(_score_cells(item.left_score))
        if item.mode == "8B":
            cells.add("B4")
    return frozenset(cells)


def _result_cells(extraction: Extraction, songs: SongIndex) -> frozenset[str]:
    candidates = songs.resolve(extraction.song_title or "", extraction.composer)
    cells = _song_cells(candidates) | _score_cells(extraction.score)
    score, combo = extraction.score, extraction.best_combo
    perfect, partial, breaks = _counts(extraction)
    if extraction.mode == "8B":
        cells.add("B4")
    if extraction.screen_type == "open_match":
        cells.add("C2")
    if (
        score is not None
        and combo is not None
        and perfect is not None
        and f"{score}{combo}{perfect}".count("7") >= _SEVENS
    ):
        cells.add("D1")
    if combo is not None and combo >= _BIG_COMBO:
        cells.add("E1")
    if breaks == 0 and partial == 1:
        cells.add("A1")
    if extraction.rate is not None:
        cells.update(_rate_cells(extraction.rate, breaks))
    if extraction.screen_type == "freestyle":
        cells.update(_freestyle_cells(extraction, candidates))
    return frozenset(cells)


def _counts(extraction: Extraction) -> tuple[int | None, int | None, int | None]:
    """MAX 100%, MAX 1~90% and BREAK counts, from the result summary or, where
    it was not read, the judgment table."""
    perfect, partial = extraction.max_100, extraction.max_1_to_90
    breaks = extraction.break_count
    table = extraction.judgments
    if table is not None:
        if perfect is None:
            perfect = table.get("100")
        if partial is None:
            partial = sum(
                table.get(str(percent), 0) for percent in JUDGMENT_PERCENTS[1:]
            )
        if breaks is None:
            breaks = table.get("break")
    return perfect, partial, breaks


def _rate_cells(rate: float, breaks: int | None) -> set[str]:
    cells: set[str] = set()
    low, high = _RATE_WINDOW
    if low - _RATE_EPSILON <= rate <= high + _RATE_EPSILON:
        cells.add("D2")
    decimals = f"{rate:.2f}".split(".")[1]
    if decimals[0] == decimals[1]:
        cells.add("A3")
    if breaks == 0 and rate < _ZERO_BREAK_RATE:
        cells.add("C4")
    return cells


def _freestyle_cells(extraction: Extraction, candidates: Iterable[Song]) -> set[str]:
    cells: set[str] = set()
    judgments = extraction.judgments or {}
    if extraction.speed is not None and extraction.speed <= _MAX_SLOW_SPEED + (
        _RATE_EPSILON
    ):
        cells.add("C3")
    tiers = sum(1 for percent in JUDGMENT_PERCENTS if judgments.get(str(percent), 0))
    if tiers >= _LIT_TIERS:
        cells.add("B5")
    mode = extraction.mode
    if (
        normalize(extraction.note_effector or "") == "maxrandom"
        and extraction.difficulty == "SC"
        and mode is not None
        and any(song.sc_levels.get(mode, 0) >= _SC_LEVEL for song in candidates)
    ):
        cells.add("E5")
    return cells


def _song_cells(candidates: Iterable[Song]) -> set[str]:
    candidates = tuple(candidates)
    return {
        cell for cell, holds in _SONG_CELLS if any(holds(song) for song in candidates)
    }


def _score_cells(score: int | None) -> set[str]:
    if score is None:
        return set()
    return {"D4"} if _TRIPLE_DIGIT.search(str(score)) else set()


def completed_lines(lit: AbstractSet[str]) -> tuple[tuple[str, ...], ...]:
    return tuple(line for line in LINES if all(cell in lit for cell in line))


@dataclass(frozen=True, slots=True)
class Standing:
    key: str
    name: str | None
    lit: frozenset[str]
    lines: tuple[tuple[str, ...], ...]
    # When the player reached the current score: the latest lit cell, since
    # every lit cell raises the score.
    reached_at: datetime | None

    @property
    def score(self) -> int:
        return len(self.lit) + LINE_POINTS * len(self.lines)


def standing(key: str, player: PlayerState) -> Standing:
    lit = frozenset(player.cells)
    return Standing(
        key=key,
        name=player.name,
        lit=lit,
        lines=completed_lines(lit),
        reached_at=max((cell.lit_at for cell in player.cells.values()), default=None),
    )


def rank(players: Mapping[str, PlayerState]) -> list[Standing]:
    """Players with at least one lit cell, best first: higher score, more lines,
    earlier arrival at that score."""
    standings = [
        standing(key, player) for key, player in players.items() if player.cells
    ]
    return sorted(
        standings,
        key=lambda item: (
            -item.score,
            -len(item.lines),
            item.reached_at or _NEVER,
            item.key,
        ),
    )


def places(
    standings: Sequence[Standing],
    unranked: AbstractSet[str] = frozenset(),
) -> list[int | None]:
    """1-based rank per standing; entries matching `unranked` (full `scope:id`
    or bare user ID) receive None and do not consume a place."""
    result: list[int | None] = []
    place = 0
    for item in standings:
        bare = item.key.partition(":")[2]
        if item.key in unranked or bare in unranked:
            result.append(None)
        else:
            place += 1
            result.append(place)
    return result
