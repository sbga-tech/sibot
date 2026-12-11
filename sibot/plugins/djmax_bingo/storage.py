"""Bingo boards persisted in one atomically replaced JSON file, and the
claimed screenshots kept as evidence."""

import asyncio
import io
import json
import os
from pathlib import Path
from uuid import uuid4

from PIL import Image, UnidentifiedImageError
from pydantic import ValidationError

from .models import BingoState

# Pillow format names whose usual file extension differs from the name.
_EXTENSIONS = {"JPEG": "jpg", "MPO": "jpg"}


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
        _write_atomic(self._path, payload.encode())


class ImageArchive:
    """Claimed screenshots as `<sha256>.<ext>`, written once and never
    deleted, so a recalled message or a revoked claim leaves its evidence."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    async def keep(self, sha256: str, payload: bytes) -> None:
        await asyncio.to_thread(self._keep_sync, sha256, payload)

    def _keep_sync(self, sha256: str, payload: bytes) -> None:
        if any(self._directory.glob(f"{sha256}.*")):
            return
        _write_atomic(self._directory / f"{sha256}.{_extension(payload)}", payload)


def _extension(payload: bytes) -> str:
    try:
        with Image.open(io.BytesIO(payload)) as image:
            name = image.format
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return "bin"
    if name is None:
        return "bin"
    return _EXTENSIONS.get(name, name.lower())


def _write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _fsync_directory(directory: Path) -> None:
    try:
        directory_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
