"""Parse `/bingo` arguments; mentions are read from the message separately."""

from dataclasses import dataclass
from typing import Literal

from .rules import CELLS

BingoAction = Literal["board", "rank", "check", "fix", "help", "revoke", "ban"]
_BARE_ACTIONS: dict[str, BingoAction] = {
    "rank": "rank",
    "check": "check",
    "help": "help",
    "revoke": "revoke",
}


class CommandUsageError(ValueError):
    def __init__(self) -> None:
        super().__init__("invalid /bingo arguments")


@dataclass(frozen=True, slots=True)
class BingoCommand:
    action: BingoAction
    # `fix`: the cell to change. `fix` and `ban`: whether to switch it off.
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
    if action == "ban" and rest in ([], ["off"]):
        return BingoCommand("ban", revoke=bool(rest))
    raise CommandUsageError
