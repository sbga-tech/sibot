"""Bingo boards persisted in one atomically replaced JSON file."""

import asyncio
import json
import os
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from .models import BingoState


class StateLoadError(RuntimeError):
    """The persisted state file is unreadable or invalid."""

    def __init__(self) -> None:
        super().__init__("DJMAX Bingo state file is unreadable or invalid")


class StateStore:
    """Serialize access and atomically replace the state file."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = asyncio.Lock()

    async def load(self) -> BingoState:
        async with self._lock:
            return await asyncio.to_thread(self._load_sync)

    async def save(self, state: BingoState) -> None:
        async with self._lock:
            payload = f"{state.model_dump_json(indent=2)}\n"
            await asyncio.to_thread(self._save_sync, payload)

    def _load_sync(self) -> BingoState:
        try:
            payload = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return BingoState()
        except OSError as error:
            raise StateLoadError from error

        try:
            return BingoState.model_validate(BingoState.migrate(json.loads(payload)))
        except (ValidationError, ValueError, KeyError) as error:
            raise StateLoadError from error

    def _save_sync(self, payload: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(f".{self._path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self._path)
            self._fsync_directory()
        finally:
            temporary.unlink(missing_ok=True)

    def _fsync_directory(self) -> None:
        try:
            directory_fd = os.open(self._path.parent, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
