"""VLM extraction schema, persisted bingo state, and scan diagnostics."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ScreenType = Literal[
    "freestyle", "open_match", "ladder_result", "mission_clear", "not_djmax_result"
]
Mode = Literal["4B", "5B", "6B", "8B"]
Difficulty = Literal["NM", "HD", "MX", "SC"]

# JUDGEMENT DETAILS rows from top to bottom; each note in row N earns N%.
JUDGMENT_PERCENTS = (100, 90, 80, 70, 60, 50, 40, 30, 20, 10, 1)
JUDGMENT_KEYS = (*(str(percent) for percent in JUDGMENT_PERCENTS), "break")


class _Reading(BaseModel):
    model_config = ConfigDict(extra="ignore")

    @field_validator("mode", "difficulty", mode="before", check_fields=False)
    @classmethod
    def upper(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value


class LadderRound(_Reading):
    round: str | None = None
    song_title: str | None = None
    mode: Mode | None = None
    difficulty: Difficulty | None = None
    # The local player's score; None when the round was not played.
    left_score: int | None = None


class Extraction(_Reading):
    """What the VLM reads from one screenshot."""

    screen_type: ScreenType
    song_title: str | None = None
    composer: str | None = None
    mode: Mode | None = None
    difficulty: Difficulty | None = None
    score: int | None = None
    rate: float | None = None
    best_combo: int | None = None
    max_100: int | None = None
    max_1_to_90: int | None = None
    break_count: int | None = None
    judgments: dict[str, int] | None = None
    note_effector: str | None = None
    speed: float | None = None
    mission_group: str | None = None
    mission_name: str | None = None
    ladder_rounds: list[LadderRound] | None = None


class StateModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @classmethod
    def migrate(cls, data: Any) -> Any:
        """Upgrade the JSON of an older state version."""
        return data


class LitCell(StateModel):
    lit_at: datetime
    manual: bool = False


class PlayerState(StateModel):
    # Display name seen when the player last lit a cell.
    name: str | None = None
    cells: dict[str, LitCell] = Field(default_factory=dict)


class SeenImage(StateModel):
    """An accepted screenshot and the player who submitted it first."""

    # `scope:user_id`.
    owner: str
    # Hex SHA-256 of the downloaded bytes.
    sha256: str
    # Hex 256-bit difference hash of a 17x16 greyscale thumbnail.
    dhash: str
    # Canonical JSON of the result fields read from it.
    signature: str
    claimed_at: datetime


class BingoState(StateModel):
    """Boards keyed by `scope:user_id`, and the screenshots already used."""

    state_version: Literal[1] = 1
    players: dict[str, PlayerState] = Field(default_factory=dict)
    # Absent from files written before duplicate checks; empty then.
    seen_images: list[SeenImage] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Fingerprint:
    """What identifies a screenshot's image, exactly and perceptually."""

    sha256: str
    dhash: str


@dataclass(frozen=True, slots=True)
class Analysis:
    """The final verdict on one screenshot."""

    extraction: Extraction | None
    # Why the reading was rejected; None when it passed.
    rejection: str | None
    # Titles that did not resolve to a song in the database.
    unresolved: tuple[str, ...] = ()
    cells: frozenset[str] = frozenset()
    # Set on every reading of a downloaded, decodable image.
    fingerprint: Fingerprint | None = None

    @property
    def accepted(self) -> bool:
        return (
            self.extraction is not None
            and self.extraction.screen_type != "not_djmax_result"
            and self.rejection is None
        )


@dataclass(frozen=True, slots=True)
class LastScanRecord:
    """A player's latest passive scan, kept in memory for `/bingo check`."""

    at: datetime
    analyses: tuple[Analysis, ...]
    new_cells: tuple[str, ...] = field(default=())
