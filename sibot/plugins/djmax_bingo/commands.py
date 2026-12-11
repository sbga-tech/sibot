"""Parse `/bingo` arguments; mentions are read from the message separately."""

from dataclasses import dataclass
from typing import Literal

from .rules import CELLS

BingoAction = Literal["board", "rank", "check", "fix", "help"]
_BARE_ACTIONS: dict[str, BingoAction] = {
    "rank": "rank",
    "check": "check",
    "help": "help",
}


class CommandUsageError(ValueError):
    def __init__(self) -> None:
        super().__init__("invalid /bingo arguments")


@dataclass(frozen=True, slots=True)
class BingoCommand:
    action: BingoAction
    # `fix` only: the cell to change, and whether to switch it off.
    cell: str | None = None
    revoke: bool = False


def parse_bingo_command(text: str) -> BingoCommand:
    words = text.split()
    if not words:
        return BingoCommand("board")
    action, *rest = (word.lower() for word in words)
    if not rest and (bare := _BARE_ACTIONS.get(action)):
        return BingoCommand(bare)
    if action == "fix" and rest:
        cell, *flags = rest
        cell = cell.upper()
        if cell in CELLS and flags in ([], ["off"]):
            return BingoCommand("fix", cell=cell, revoke=bool(flags))
    raise CommandUsageError
