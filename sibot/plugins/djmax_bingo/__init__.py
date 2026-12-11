"""NoneBot integration for DJMAX Bingo."""

import asyncio
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone

from nonebot import (
    get_driver,
    get_plugin_config,
    logger,
    on_command,
    on_message,
    require,
)
from nonebot.adapters import Bot, Message
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot.adapters.onebot.v11 import Message as OneBotMessage
from nonebot.params import CommandArg
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule

require("nonebot_plugin_alconna")
require("nonebot_plugin_localstore")
import nonebot_plugin_localstore as localstore
from nonebot_plugin_alconna.uniseg import At, UniMessage

from .claims import screen
from .commands import BingoCommand, CommandUsageError, parse_bingo_command
from .config import Config
from .formatting import (
    ADMIN_ONLY,
    FIX_NEEDS_MENTION,
    NO_SCAN_RECORD,
    QUERY_FAILED_REPLY,
    format_check,
    format_fixed,
    format_help_hint,
    format_lit,
    format_record,
    help_subtitle,
)
from .models import (
    Analysis,
    BingoState,
    LastScanRecord,
    LitCell,
    PlayerState,
    SeenImage,
)
from .render import render_board, render_help, render_rank
from .rules import CELLS, Standing, completed_lines, places, rank, standing
from .songs import SongIndex
from .storage import StateStore
from .vlm import Downloader, Scanner, VLMClient

__plugin_meta__ = PluginMetadata(
    name="DJMAX BINGO",
    description="识别群内 DJMAX RESPECT V 结算截图，自动点亮 5x5 BINGO 格并排名。",
    usage=(
        "/bingo [@成员], /bingo rank, /bingo check, /bingo help, "
        "/bingo fix @成员 <格号> [off]"
    ),
    type="application",
    config=Config,
    supported_adapters={"~onebot.v11"},
)

plugin_config = get_plugin_config(Config)
_targets = {target.key: target for target in plugin_config.djmax_bingo_targets}
_admins = frozenset(plugin_config.djmax_bingo_admins)
_downloader = Downloader()
_songs = SongIndex.load()
_scanner = Scanner(
    client=VLMClient(
        str(plugin_config.djmax_bingo_vlm_base_url),
        plugin_config.djmax_bingo_vlm_api_key,
        plugin_config.djmax_bingo_vlm_timeout_seconds,
        plugin_config.djmax_bingo_max_concurrency,
    ),
    downloader=_downloader,
    songs=_songs,
    model=plugin_config.djmax_bingo_vlm_model,
)
_state_store = StateStore(localstore.get_data_file("djmax_bingo", "state.json"))
# Loaded on startup; changed only through _change_cells, after the save.
_state = BingoState()
_state_lock = asyncio.Lock()
_last_scans: dict[str, LastScanRecord] = {}
# The help sheet only changes when the deadline passes, which changes its
# subtitle; keyed by that subtitle.
_help_images: dict[str, bytes] = {}

_SCOPE = "QQClient"
_COMMAND = "/bingo"
# OneBot V11 image `subType` of ordinary pictures; other values are stickers.
_PICTURE_SUBTYPES = (None, 0, "0")
_AVATAR_URL = "https://q1.qlogo.cn/g?b=qq&nk={}&s=0"
_AVATAR_MAX_BYTES = 1024 * 1024
_AVATAR_TIMEOUT_SECONDS = 8.0
# A network error gets one more try before the initial stands in.
_AVATAR_ATTEMPTS = 2
_AVATAR_CACHE_SECONDS = 24 * 60 * 60
_AVATAR_RETRY_SECONDS = 30
# Avatar URL -> (expiry on the monotonic clock, PNG/JPEG bytes or None).
_avatars: dict[str, tuple[float, bytes | None]] = {}


def _user_key(user_id: str) -> str:
    return f"{_SCOPE}:{user_id}"


def _in_target_chat(event: GroupMessageEvent) -> bool:
    return f"{_SCOPE}:{event.group_id}" in _targets


def _has_ended() -> bool:
    """Whether the contest is over: screenshots no longer light cells."""
    ends_at = plugin_config.djmax_bingo_ends_at
    return ends_at is not None and datetime.now(timezone.utc) >= ends_at


def _is_screenshot(event: GroupMessageEvent) -> bool:
    return (
        _in_target_chat(event)
        and not _has_ended()
        and bool(_image_urls(event.get_message()))
    )


def _image_urls(message: Message) -> list[str]:
    """Picture URLs in a message, without stickers, custom emoji, and market
    faces (which NapCat sends as images carrying an `emoji_id`)."""
    if not isinstance(message, OneBotMessage):
        return []
    return [
        str(segment.data["url"])
        for segment in message
        if segment.type == "image"
        and segment.data.get("url")
        and not segment.data.get("emoji_id")
        and segment.data.get("subType", segment.data.get("sub_type"))
        in _PICTURE_SUBTYPES
    ]


def _display_name(event: GroupMessageEvent) -> str | None:
    return event.sender.card or event.sender.nickname


def _name_of(key: str, fallback: str | None = None) -> str:
    player = _state.players.get(key)
    return (player.name if player else None) or fallback or key.partition(":")[2]


async def _member_name(bot: Bot, event: GroupMessageEvent, user_id: str) -> str | None:
    if user_id == event.get_user_id():
        return _display_name(event)
    try:
        info = await bot.call_api(
            "get_group_member_info",
            group_id=event.group_id,
            user_id=int(user_id),
            no_cache=False,
        )
    except Exception:  # noqa: BLE001
        return None
    if isinstance(info, dict):
        return str(info.get("card") or info.get("nickname") or "") or None
    return None


# ---------------------------------------------------------------- state


@dataclass(frozen=True, slots=True)
class _Change:
    cells: tuple[str, ...]
    new_lines: int
    standing: Standing
    rank: int | None


async def _change_cells(
    key: str,
    cells: Collection[str],
    *,
    name: str | None = None,
    revoke: bool = False,
    manual: bool = False,
) -> _Change | None:
    """Light (or revoke) cells on a player's board and save it; None if nothing
    changed."""
    async with _state_lock:
        return await _apply(key, cells, name=name, revoke=revoke, manual=manual)


async def _submit(
    key: str, analyses: Sequence[Analysis], *, name: str | None, light: bool
) -> tuple[list[Analysis], _Change | None]:
    """`analyses` of `key`'s screenshots, with those another player submitted
    first rejected; if `light`, `key` claims the rest and their cells light."""
    async with _state_lock:
        now = datetime.now(timezone.utc)
        screened, claims = screen(_state.seen_images, analyses, key, now)
        if not light:
            return screened, None
        change = await _apply(key, _accepted_cells(screened), name=name, claims=claims)
        return screened, change


async def _apply(  # noqa: PLR0913
    key: str,
    cells: Collection[str],
    *,
    name: str | None,
    revoke: bool = False,
    manual: bool = False,
    claims: Sequence[SeenImage] = (),
) -> _Change | None:
    """Change cells and record claims, saving before memory changes; the
    caller holds `_state_lock`. None if no cell changed."""
    player = _state.players.get(key, PlayerState())
    lit = player.cells
    changed = sorted(
        (cell for cell in cells if (cell in lit) == revoke), key=CELLS.index
    )
    if not changed and not claims:
        return None
    updated = player.model_copy(deep=True)
    now = datetime.now(timezone.utc)
    for cell in changed:
        if revoke:
            del updated.cells[cell]
        else:
            updated.cells[cell] = LitCell(lit_at=now, manual=manual)
    if name:
        updated.name = name
    players = {**_state.players, key: updated} if changed else _state.players
    seen = [*_state.seen_images, *claims]
    await _state_store.save(BingoState(players=players, seen_images=seen))
    _state.seen_images = seen
    if not changed:
        return None
    _state.players[key] = updated
    lines_before = len(completed_lines(set(lit)))
    current = standing(key, updated)
    return _Change(
        cells=tuple(changed),
        new_lines=max(0, len(current.lines) - lines_before),
        standing=current,
        rank=_rank_of(key),
    )


def _rank_of(key: str) -> int | None:
    standings = rank(_state.players)
    return next(
        (
            position
            for item, position in zip(
                standings, places(standings, _admins), strict=True
            )
            if item.key == key
        ),
        None,
    )


async def _board(
    key: str, new_cells: Collection[str] = (), *, name_fallback: str | None = None
) -> bytes:
    player = _state.players.get(key)
    current = standing(key, player) if player and player.cells else None
    (avatar,) = await _load_avatars([key])
    return await asyncio.to_thread(
        render_board,
        _name_of(key, name_fallback),
        current,
        _rank_of(key),
        new_cells,
        avatar,
    )


def _accepted_cells(analyses: Sequence[Analysis]) -> frozenset[str]:
    return frozenset().union(*(item.cells for item in analyses if item.accepted))


# ---------------------------------------------------------------- passive scan

screenshot = on_message(rule=Rule(_is_screenshot), priority=20, block=False)


@screenshot.handle()
async def handle_screenshot(event: GroupMessageEvent) -> None:
    key = _user_key(event.get_user_id())
    try:
        analyses = [
            analysis
            for url in _image_urls(event.get_message())
            if (analysis := await _scanner.scan(url, use_cache=True)) is not None
        ]
        if not analyses:
            return
        analyses, change = await _submit(
            key, analyses, name=_display_name(event), light=True
        )
        _last_scans[key] = LastScanRecord(
            at=datetime.now(timezone.utc),
            analyses=tuple(analyses),
            new_cells=change.cells if change else (),
        )
        if change is None:
            return
        reply = UniMessage.text(
            format_lit(
                _name_of(key),
                change.cells,
                change.new_lines,
                change.standing,
                change.rank,
            )
        ).image(raw=await _board(key, change.cells))
        await (UniMessage.reply(str(event.message_id)) + reply).send()
    except Exception:  # noqa: BLE001
        # Passive scanning never answers with errors.
        logger.exception("DJMAX Bingo screenshot scan failed")


# ---------------------------------------------------------------- /bingo

bingo_command = on_command("bingo", rule=Rule(_in_target_chat), priority=10, block=True)


@bingo_command.handle()
async def handle_bingo_command(
    bot: Bot,
    event: GroupMessageEvent,
    argument: Message = CommandArg(),
) -> None:
    uni_argument = UniMessage.of(argument, bot=bot)
    text = uni_argument.extract_plain_text().strip()
    try:
        command = parse_bingo_command(text)
    except CommandUsageError:
        reply = UniMessage.text(format_help_hint(_COMMAND))
    else:
        mentions = [segment.target for segment in uni_argument[At]]
        try:
            reply = await _command_reply(command, bot, event, mentions)
        except Exception:  # noqa: BLE001
            logger.exception("DJMAX Bingo command failed")
            reply = UniMessage.text(QUERY_FAILED_REPLY)
    await reply.finish()


async def _command_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> UniMessage:
    caller = event.get_user_id()
    if command.action == "rank":
        return await _rank_reply()
    if command.action == "help":
        return UniMessage.image(raw=await _help_image())
    if command.action == "check":
        return await _check_reply(event, _user_key(caller))
    if command.action == "fix":
        return await _fix_reply(command, bot, event, mentions)
    target_id = mentions[0] if mentions else caller
    key = _user_key(target_id)
    fallback = (
        None
        if (_state.players.get(key) and _state.players[key].name)
        else await _member_name(bot, event, target_id)
    )
    return UniMessage.image(raw=await _board(key, name_fallback=fallback))


async def _help_image() -> bytes:
    ends_at = plugin_config.djmax_bingo_ends_at
    key = help_subtitle(ends_at)
    if (image := _help_images.get(key)) is None:
        image = await asyncio.to_thread(render_help, ends_at, _songs)
        _help_images[key] = image
    return image


async def _rank_reply() -> UniMessage:
    standings = rank(_state.players)
    avatars = await _load_avatars([item.key for item in standings])
    names = [_name_of(item.key) for item in standings]
    positions = places(standings, _admins)
    return UniMessage.image(
        raw=await asyncio.to_thread(render_rank, standings, names, avatars, positions)
    )


async def _check_reply(event: GroupMessageEvent, key: str) -> UniMessage:
    urls = _image_urls(event.get_message())
    owner = event.get_user_id()
    if not urls and event.reply is not None:
        urls = _image_urls(event.reply.message)
        owner = str(event.reply.sender.user_id)
    if not urls:
        record = _last_scans.get(key)
        return UniMessage.text(format_record(record) if record else NO_SCAN_RECORD)
    scanned = [
        analysis
        for url in urls
        if (analysis := await _scanner.scan(url, use_cache=False)) is not None
    ]
    # Only the player's own screenshot lights their board, and only while the
    # contest runs; anyone's is still checked against earlier submissions.
    ended = _has_ended()
    analyses, change = await _submit(
        _user_key(owner),
        scanned,
        name=_display_name(event),
        light=owner == event.get_user_id() and not ended,
    )
    reply = UniMessage.text(
        format_check(analyses, change.cells if change else (), ended=ended)
    )
    if change is not None:
        reply = reply.image(raw=await _board(key, change.cells))
    return reply


async def _fix_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> UniMessage:
    caller = event.get_user_id()
    if caller not in _admins and _user_key(caller) not in _admins:
        return UniMessage.text(ADMIN_ONLY)
    if not mentions or command.cell is None:
        return UniMessage.text(FIX_NEEDS_MENTION)
    target_id = mentions[0]
    key = _user_key(target_id)
    member_name = await _member_name(bot, event, target_id)
    change = await _change_cells(
        key,
        (command.cell,),
        name=member_name,
        revoke=command.revoke,
        manual=True,
    )
    new_cells = change.cells if change and not command.revoke else ()
    return UniMessage.text(
        format_fixed(_name_of(key, member_name), command.cell, revoke=command.revoke)
    ).image(raw=await _board(key, new_cells, name_fallback=member_name))


async def _load_avatars(keys: Sequence[str]) -> list[bytes | None]:
    """QQ avatars, cached; the downloader bounds concurrency."""

    async def load(key: str) -> bytes | None:
        url = _AVATAR_URL.format(key.partition(":")[2])
        cached = _avatars.get(url)
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        payload = await _downloader.fetch(
            url,
            _AVATAR_MAX_BYTES,
            _AVATAR_TIMEOUT_SECONDS,
            attempts=_AVATAR_ATTEMPTS,
        )
        lifetime = _AVATAR_CACHE_SECONDS if payload else _AVATAR_RETRY_SECONDS
        _avatars[url] = (time.monotonic() + lifetime, payload)
        return payload

    return list(await asyncio.gather(*(load(key) for key in keys)))


# ---------------------------------------------------------------- lifecycle

driver = get_driver()


@driver.on_startup
async def start_djmax_bingo() -> None:
    if _targets:
        loaded = await _state_store.load()
        _state.players.update(loaded.players)
        _state.seen_images = loaded.seen_images


@driver.on_shutdown
async def stop_djmax_bingo() -> None:
    await _scanner.close()
