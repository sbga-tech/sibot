"""Screenshot download and preparation, and reading them with an
OpenAI-compatible vision model."""

import asyncio
import base64
import hashlib
import io
import json
import re
from collections import OrderedDict
from dataclasses import replace

import httpx
from nonebot import logger
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import SecretStr

from .claims import dhash
from .formatting import DOWNLOAD_FAILED, MODEL_FAILED
from .models import Analysis, Extraction, Fingerprint
from .rules import evaluate, unresolved_titles
from .songs import SongIndex
from .validate import check

# Benchmarked against 19 labelled screenshots; `speed` was added afterwards.
SYSTEM_PROMPT = """You extract structured JSON from DJMAX RESPECT V result screenshots.
Return ONLY a single valid JSON object (no markdown fences, no commentary).

First classify `screen_type`:
- "freestyle": Single-player Free Style result screen (left column JUDGEMENT DETAILS + EFFECTOR, center big rank ring with SCORE/RATE/BEST COMBO, right side PLAY POINT / CLEAR POINT).
- "open_match": Multiplayer Open Match result screen (song title at top center, ONE large player rank circle on the LEFT, and smaller player cards on the RIGHT).
- "ladder_result": Ladder Match FINAL summary screen with huge red "RESULT" header at top, two player portraits left & right, and ROUND 1 / ROUND 2 / FINAL ROUND stacked in the center.
- "mission_clear": Mission completion screen whose huge top header explicitly reads "MISSION CLEAR" (with "<Group> MISSION" and mission name on the left).
- "not_djmax_result": Anything else — including non-DJMAX games, memes, chat screenshots, Mission "STAGE CLEAR" screens (header says "STAGE CLEAR", NOT "MISSION CLEAR"), Ladder mid-match / in-round screens (showing "SCORE LEAD" ring), song select, or gameplay.

Schema:
{
  "screen_type": "freestyle" | "open_match" | "ladder_result" | "mission_clear" | "not_djmax_result",
  "song_title": string | null,
  "composer": string | null,
  "mode": "4B" | "5B" | "6B" | "8B" | null,
  "difficulty": "NM" | "HD" | "MX" | "SC" | null,
  "score": int | null,
  "rate": float | null,
  "best_combo": int | null,
  "max_100": int | null,
  "max_1_to_90": int | null,
  "break_count": int | null,
  "judgments": {"100": int, "90": int, "80": int, "70": int, "60": int, "50": int, "40": int, "30": int, "20": int, "10": int, "1": int, "break": int} | null,
  "note_effector": string | null,
  "speed": float | null,
  "mission_group": string | null,
  "mission_name": string | null,
  "ladder_rounds": [{"round": string, "song_title": string, "mode": "4B"|"5B"|"6B"|"8B", "difficulty": "NM"|"HD"|"MX"|"SC", "left_score": int | null}] | null
}

Critical extraction rules:
1. If screen_type == "not_djmax_result", set all other fields to null.
2. Map difficulty names: NORMAL->NM, HARD->HD, MAXIMUM->MX, SC->SC. If the difficulty badge is missing/not shown, use null.
3. For "freestyle":
   - `song_title` & `composer`: ALWAYS read from the TOP-CENTER banner right next to the square album jacket thumbnail (white song title on top line, grey composer below it, difficulty pill & stars underneath). Never leave `song_title` null if visible at top center.
   - `judgments`: read all 12 rows in JUDGEMENT DETAILS strictly from top to bottom (100%, 90%, 80%, 70%, 60%, 50%, 40%, 30%, 20%, 10%, 1%, BREAK), even if the left labels are partially cropped.
   - `note_effector`: look ONLY at the EFFECTOR row (directly under JUDGEMENT DETAILS, next to the red SPEED box), 2nd square slot. Transcribe the exact text inside that orange NOTE box (only valid values are things like "MAX RANDOM", "HALF.RANDOM", "MIR.H-RANDOM", "RANDOM", "MIRROR"), or null if the 2nd EFFECTOR slot is dark/empty or cropped. NEVER read from the SKIN row below EFFECTOR (ignore GEAR skin and NOTE skin like "SUMMER", "CAT", "N (CIRCLE)", "NB RANG")!
   - `speed`: the number inside the red SPEED box, the 1st slot of the EFFECTOR row (e.g. 6.7, 1.5, 2.0), or null if that box is cropped or not shown.
   - `score`: the large white SCORE number (6 or 7 digits); do NOT read the smaller red delta underneath.
   - `best_combo`: the yellow number next to BEST COMBO (to the lower-right of the rank ring; MAX COMBO / PERFECT PLAY badge may slightly overlap the word "BEST").
4. For "open_match":
   - `song_title` & `composer`: read from the TOP-CENTER banner next to the square jacket thumbnail (NOT the player's nickname above the left circle!).
   - Extract stats ONLY from the LEFT large circle (local player). Ignore all smaller player cards on the right.
   - `break_count`: ALWAYS read the red integer directly above the dark "BREAK" ribbon at the upper-right of the LEFT large circle (e.g. 0 or 10).
   - Set `judgments`, `note_effector`, `speed` to null.
5. For "ladder_result":
   - Extract each round in `ladder_rounds`. Read `left_score` ONLY from the LEFT side of each jacket (the local player's side, above the ±LP bar). If a round shows "-", set `left_score` to null.
6. For "mission_clear":
   - Extract `mission_group` (small text above mission name, e.g. "Metropolis MISSION") and `mission_name` (exact spelling/digits, e.g. "5inary Box").
"""  # noqa: E501
_USER_PROMPT = "Extract JSON from this screenshot."
_MAX_TOKENS = 4096
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")

_DOWNLOAD_TIMEOUT_SECONDS = 20.0
_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_MIN_IMAGE_SIDE = 200
_MAX_IMAGE_SIDE = 1600
_JPEG_QUALITY = 90
_CACHE_SIZE = 200
_DOWNLOAD_CONCURRENCY = 4


class VLMError(RuntimeError):
    """A model call failed; the message names the failure, never the body."""


class VLMStatusError(VLMError):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")


class Downloader:
    """Size-, time-, and concurrency-bounded downloads over one shared client."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._semaphore = asyncio.Semaphore(_DOWNLOAD_CONCURRENCY)

    async def fetch(
        self, url: str, max_bytes: int, timeout: float, *, attempts: int = 1
    ) -> bytes | None:
        """The body, or None on a failed status, an oversized body, or a
        network error on every one of `attempts` tries."""
        async with self._semaphore:
            for _ in range(attempts):
                payload, network_error = await self._fetch(url, max_bytes, timeout)
                if not network_error:
                    return payload
            return None

    async def _fetch(
        self, url: str, max_bytes: int, timeout: float
    ) -> tuple[bytes | None, bool]:
        """The body or None, and whether the network failed (worth a retry)."""
        if self._client is None:
            # httpx's default `trust_env` keeps HTTP(S)_PROXY and NO_PROXY.
            self._client = httpx.AsyncClient(follow_redirects=True)
        try:
            async with self._client.stream(
                "GET", url, timeout=httpx.Timeout(timeout)
            ) as response:
                if not response.is_success:
                    return None, False
                payload = bytearray()
                async for chunk in response.aiter_bytes():
                    payload += chunk
                    if len(payload) > max_bytes:
                        return None, False
                return bytes(payload), False
        except httpx.HTTPError as error:
            logger.warning("DJMAX Bingo download failed: {}", type(error).__name__)
            return None, True

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


def prepare_image(payload: bytes) -> tuple[str, str] | None:
    """A JPEG data URL for the model, upright, and the image's difference hash;
    or None for animations, tiny images (such as stickers), and undecodable
    data."""
    try:
        with Image.open(io.BytesIO(payload)) as source:
            # Phone cameras save multi-picture JPEGs (MPO), which Pillow reports
            # as animated; their first frame is the photo.
            animated = getattr(source, "is_animated", False) and source.format != "MPO"
            if animated or min(source.size) < _MIN_IMAGE_SIDE:
                return None
            image = ImageOps.exif_transpose(source).convert("RGB")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return None
    perceptual = dhash(image)
    image.thumbnail((_MAX_IMAGE_SIDE, _MAX_IMAGE_SIDE), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}", perceptual


class VLMClient:
    """Concurrency-limited calls to an OpenAI-compatible chat endpoint."""

    def __init__(
        self, base_url: str, api_key: SecretStr, timeout: float, concurrency: int
    ) -> None:
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._api_key = api_key
        self._timeout = timeout
        self._semaphore = asyncio.Semaphore(concurrency)
        self._client: httpx.AsyncClient | None = None

    async def read(self, model: str, image_url: str) -> Extraction:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(self._timeout))
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _USER_PROMPT},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                },
            ],
            "temperature": 0,
            "max_tokens": _MAX_TOKENS,
        }
        key = self._api_key.get_secret_value()
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        async with self._semaphore:
            try:
                response = await self._client.post(
                    self._url, json=payload, headers=headers
                )
            except httpx.HTTPError as error:
                raise VLMError(type(error).__name__) from error
        if not response.is_success:
            raise VLMStatusError(response.status_code)
        try:
            content = response.json()["choices"][0]["message"]["content"] or ""
            return Extraction.model_validate(
                json.loads(_FENCE.sub("", content.strip()))
            )
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
            raise VLMError(type(error).__name__) from error

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


class Scanner:
    """Turn screenshot URLs into verdicts."""

    def __init__(
        self,
        *,
        client: VLMClient,
        downloader: Downloader,
        songs: SongIndex,
        model: str,
    ) -> None:
        self._client = client
        self._downloader = downloader
        self._songs = songs
        self._model = model
        self._cache: OrderedDict[str, Analysis] = OrderedDict()

    async def scan(self, url: str, *, use_cache: bool) -> Analysis | None:
        """The verdict on one image, with its fingerprint and bytes, or None if
        it is not worth reading. Cached verdicts keep their fingerprint, so a
        repost of a screenshot costs no model call yet can still be told
        apart; the bytes are never cached."""
        payload = await self._downloader.fetch(
            url, _MAX_IMAGE_BYTES, _DOWNLOAD_TIMEOUT_SECONDS
        )
        if payload is None:
            return Analysis(extraction=None, rejection=DOWNLOAD_FAILED)
        digest = hashlib.sha256(payload).hexdigest()
        if use_cache and (cached := self._cache.get(digest)) is not None:
            self._cache.move_to_end(digest)
            return replace(cached, image=payload)
        prepared = await asyncio.to_thread(prepare_image, payload)
        if prepared is None:
            return None
        image_url, perceptual = prepared
        analysis = replace(
            await self._analyze(image_url),
            fingerprint=Fingerprint(sha256=digest, dhash=perceptual),
        )
        if analysis.extraction is not None:
            self._cache[digest] = analysis
            self._cache.move_to_end(digest)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
        return replace(analysis, image=payload)

    async def _analyze(self, image_url: str) -> Analysis:
        """Read the image, check the reading, and work out the cells it lights."""
        try:
            extraction = await self._client.read(self._model, image_url)
        except VLMError as error:
            logger.warning("DJMAX Bingo model {} failed: {}", self._model, error)
            return Analysis(extraction=None, rejection=MODEL_FAILED)
        if extraction.screen_type == "not_djmax_result":
            return Analysis(extraction=extraction, rejection=None)
        rejection = check(extraction)
        return Analysis(
            extraction=extraction,
            rejection=rejection,
            unresolved=unresolved_titles(extraction, self._songs),
            cells=(
                evaluate(extraction, self._songs) if rejection is None else frozenset()
            ),
        )

    async def close(self) -> None:
        await self._client.close()
        await self._downloader.close()
