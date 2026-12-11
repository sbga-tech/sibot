"""NoneBot integration for DJMAX Bingo."""

import asyncio
import time
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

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
from nonebot_plugin_alconna.uniseg import At, Receipt, UniMessage

from .claims import screen
from .commands import BingoCommand, CommandUsageError, parse_bingo_command
from .config import Config
from .formatting import (
    ADMIN_ONLY,
    BANNED,
    FIX_NEEDS_MENTION,
    NO_SCAN_RECORD,
    NO_SUBMISSION,
    QUERY_FAILED_REPLY,
    REVOKE_NEEDS_REPLY,
    format_banned,
    format_check,
    format_fixed,
    format_help_hint,
    format_lit,
    format_record,
    format_revoked,
    help_subtitle,
)
from .models import (
    Analysis,
    BingoState,
    LastScanRecord,
    LitCell,
    PlayerState,
    SeenImage,
    Submission,
)
from .render import render_board, render_help, render_rank
from .rules import CELLS, Standing, completed_lines, places, rank, standing
from .songs import SongIndex
from .storage import ImageArchive, StateStore
from .vlm import Downloader, Scanner, VLMClient

__plugin_meta__ = PluginMetadata(
    name="DJMAX BINGO",
    description="识别群内 DJMAX RESPECT V 结算截图，自动点亮 5x5 BINGO 格并排名。",
    usage=(
        "/bingo [@成员], /bingo rank, /bingo check, /bingo help; "
        "管理员：/bingo fix @成员 <格号> [off], /bingo revoke（回复消息）, "
        "/bingo ban @成员 [off]"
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
_archive = ImageArchive(localstore.get_data_dir("djmax_bingo") / "images")
# Loaded on startup; changed only through _commit, after the save.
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
    """A picture in a target chat from an eligible player while the contest
    runs; banned players are dropped before anything is downloaded."""
    return (
        _in_target_chat(event)
        and not _has_ended()
        and _user_key(event.get_user_id()) not in _state.banned
        and bool(_image_urls(event.get_message()))
    )


def _is_admin(user_id: str) -> bool:
    return user_id in _admins or _user_key(user_id) in _admins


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


# A submission waiting for the id of the bot's reply: owner and source message.
_Pending = tuple[str, str]


async def _commit(**fields: Any) -> None:
    """Save the state with `fields` replaced, then change it in memory; the
    caller holds `_state_lock`."""
    await _state_store.save(_state.model_copy(update=fields))
    for name, value in fields.items():
        setattr(_state, name, value)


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
    key: str, analyses: Sequence[Analysis], *, name: str | None, source: str | None
) -> tuple[list[Analysis], _Change | None]:
    """`analyses` of `key`'s screenshots, with those another player submitted
    first rejected. Given `source`, the message they came in, `key` claims the
    rest, their cells light, the submission is recorded for admins to undo, and
    the claimed images are archived; without it nothing changes."""
    async with _state_lock:
        now = datetime.now(timezone.utc)
        screened, claims = screen(_state.seen_images, analyses, key, now)
        if source is None:
            return screened, None
        change = await _apply(
            key, _accepted_cells(screened), name=name, claims=claims, source=source
        )
    images = {
        item.fingerprint.sha256: item.image
        for item in screened
        if item.fingerprint is not None and item.image is not None
    }
    for claim in claims:
        if (payload := images.get(claim.sha256)) is not None:
            try:
                await _archive.keep(claim.sha256, payload)
            except OSError:
                logger.exception("DJMAX Bingo could not archive {}", claim.sha256)
    return screened, change


async def _apply(  # noqa: PLR0913
    key: str,
    cells: Collection[str],
    *,
    name: str | None,
    revoke: bool = False,
    manual: bool = False,
    claims: Sequence[SeenImage] = (),
    source: str | None = None,
) -> _Change | None:
    """Change cells, record claims and the submission, and save; the caller
    holds `_state_lock`. None if no cell changed."""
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
    fields: dict[str, Any] = {}
    if changed:
        fields["players"] = {**_state.players, key: updated}
    if claims:
        fields["seen_images"] = [*_state.seen_images, *claims]
    if source is not None:
        submission = Submission(
            owner=key,
            source_message_id=source,
            cells=list(changed),
            sha256s=[claim.sha256 for claim in claims],
            submitted_at=now,
        )
        fields["submissions"] = [*_state.submissions, submission]
    await _commit(**fields)
    if not changed:
        return None
    lines_before = len(completed_lines(set(lit)))
    current = standing(key, updated)
    return _Change(
        cells=tuple(changed),
        new_lines=max(0, len(current.lines) - lines_before),
        standing=current,
        rank=_rank_of(key),
    )


async def _record_reply(pending: _Pending, receipt: Receipt) -> None:
    """Note the bot's reply on the submission it announces, so replying to it
    can revoke the submission even after the screenshot is recalled."""
    reply_id = _sent_id(receipt)
    owner, source = pending
    if reply_id is None:
        return
    async with _state_lock:
        waiting = [
            item
            for item in _state.submissions
            if item.owner == owner
            and item.source_message_id == source
            and item.reply_message_id is None
        ]
        if not waiting:
            return
        await _commit(
            submissions=[
                item.model_copy(update={"reply_message_id": reply_id})
                if any(item is entry for entry in waiting)
                else item
                for item in _state.submissions
            ]
        )


def _sent_id(receipt: Receipt) -> str | None:
    """The id of the first message sent; OneBot V11 reports it as
    `{"message_id": N}`."""
    for sent in receipt.msg_ids:
        if isinstance(sent, dict) and "message_id" in sent:
            return str(sent["message_id"])  # pyright: ignore[reportUnknownArgumentType]
        if isinstance(sent, str | int):
            return str(sent)
    return None


def _standings() -> list[Standing]:
    """Ranked eligible players; a banned player's board is already cleared."""
    banned = set(_state.banned)
    return rank(
        {key: item for key, item in _state.players.items() if key not in banned}
    )


def _rank_of(key: str) -> int | None:
    standings = _standings()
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
    source = str(event.message_id)
    try:
        analyses = [
            analysis
            for url in _image_urls(event.get_message())
            if (analysis := await _scanner.scan(url, use_cache=True)) is not None
        ]
        if not analyses:
            return
        analyses, change = await _submit(
            key, analyses, name=_display_name(event), source=source
        )
        _last_scans[key] = LastScanRecord(
            at=datetime.now(timezone.utc),
            analyses=tuple(replace(item, image=None) for item in analyses),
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
        receipt = await (UniMessage.reply(source) + reply).send()
        await _record_reply((key, source), receipt)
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
    pending: _Pending | None = None
    try:
        command = parse_bingo_command(text)
    except CommandUsageError:
        reply = UniMessage.text(format_help_hint(_COMMAND))
    else:
        mentions = [segment.target for segment in uni_argument[At]]
        try:
            reply, pending = await _command_reply(command, bot, event, mentions)
        except Exception:  # noqa: BLE001
            logger.exception("DJMAX Bingo command failed")
            reply = UniMessage.text(QUERY_FAILED_REPLY)
    receipt = await reply.send()
    if pending is not None:
        try:
            await _record_reply(pending, receipt)
        except Exception:  # noqa: BLE001
            logger.exception("DJMAX Bingo could not record a reply id")


async def _command_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> tuple[UniMessage, _Pending | None]:
    """The reply, and for a `/bingo check` that submitted screenshots, the
    submission the reply announces."""
    if command.action == "check":
        return await _check_reply(event, _user_key(event.get_user_id()))
    return await _plain_reply(command, bot, event, mentions), None


async def _plain_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> UniMessage:
    match command.action:
        case "rank":
            return await _rank_reply()
        case "help":
            return UniMessage.image(raw=await _help_image())
        case "fix":
            return await _fix_reply(command, bot, event, mentions)
        case "revoke":
            return await _revoke_reply(event)
        case "ban":
            return await _ban_reply(command, bot, event, mentions)
        case "board" | "check":
            pass
    target_id = mentions[0] if mentions else event.get_user_id()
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
    standings = _standings()
    avatars = await _load_avatars([item.key for item in standings])
    names = [_name_of(item.key) for item in standings]
    positions = places(standings, _admins)
    return UniMessage.image(
        raw=await asyncio.to_thread(render_rank, standings, names, avatars, positions)
    )


async def _check_reply(
    event: GroupMessageEvent, key: str
) -> tuple[UniMessage, _Pending | None]:
    if key in _state.banned:
        return UniMessage.text(BANNED), None
    urls = _image_urls(event.get_message())
    owner = event.get_user_id()
    source = str(event.message_id)
    if not urls and event.reply is not None:
        urls = _image_urls(event.reply.message)
        owner = str(event.reply.sender.user_id)
        source = str(event.reply.message_id)
    if not urls:
        record = _last_scans.get(key)
        text = format_record(record) if record else NO_SCAN_RECORD
        return UniMessage.text(text), None
    scanned = [
        analysis
        for url in urls
        if (analysis := await _scanner.scan(url, use_cache=False)) is not None
    ]
    # Only the player's own screenshot lights their board, and only while the
    # contest runs; anyone's is still checked against earlier submissions.
    ended = _has_ended()
    commits = owner == event.get_user_id() and not ended
    analyses, change = await _submit(
        _user_key(owner),
        scanned,
        name=_display_name(event),
        source=source if commits else None,
    )
    reply = UniMessage.text(
        format_check(analyses, change.cells if change else (), ended=ended)
    )
    if change is not None:
        reply = reply.image(raw=await _board(key, change.cells))
    return reply, (key, source) if commits else None


async def _fix_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> UniMessage:
    if not _is_admin(event.get_user_id()):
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


async def _revoke_reply(event: GroupMessageEvent) -> UniMessage:
    """Undo the submission(s) behind the replied-to message: the screenshot
    message itself or the bot's announcement of it. Archived images stay."""
    if not _is_admin(event.get_user_id()):
        return UniMessage.text(ADMIN_ONLY)
    if event.reply is None:
        return UniMessage.text(REVOKE_NEEDS_REPLY)
    target = str(event.reply.message_id)
    async with _state_lock:
        matched = [
            item
            for item in _state.submissions
            if target in (item.source_message_id, item.reply_message_id)
        ]
        if not matched:
            return UniMessage.text(NO_SUBMISSION)
        owner = matched[0].owner
        matched = [item for item in matched if item.owner == owner]
        revoked = [
            cell for cell in CELLS if any(cell in item.cells for item in matched)
        ]
        players = dict(_state.players)
        if (player := players.get(owner)) is not None:
            updated = player.model_copy(deep=True)
            for cell in revoked:
                updated.cells.pop(cell, None)
            players[owner] = updated
        freed = {(item.owner, sha) for item in matched for sha in item.sha256s}
        await _commit(
            players=players,
            seen_images=[
                image
                for image in _state.seen_images
                if (image.owner, image.sha256) not in freed
            ],
            submissions=[
                item
                for item in _state.submissions
                if not any(item is entry for entry in matched)
            ],
        )
    return UniMessage.text(format_revoked(_name_of(owner), revoked)).image(
        raw=await _board(owner)
    )


async def _ban_reply(
    command: BingoCommand, bot: Bot, event: GroupMessageEvent, mentions: list[str]
) -> UniMessage:
    """Exclude a player, clearing their board, claims, and submissions so that
    screenshots they took from others are free again; or readmit them."""
    if not _is_admin(event.get_user_id()):
        return UniMessage.text(ADMIN_ONLY)
    if not mentions:
        return UniMessage.text(FIX_NEEDS_MENTION)
    target_id = mentions[0]
    key = _user_key(target_id)
    name = _name_of(key, await _member_name(bot, event, target_id))
    async with _state_lock:
        if command.revoke:
            await _commit(banned=[item for item in _state.banned if item != key])
        else:
            await _commit(
                banned=sorted({*_state.banned, key}),
                players={k: v for k, v in _state.players.items() if k != key},
                seen_images=[i for i in _state.seen_images if i.owner != key],
                submissions=[s for s in _state.submissions if s.owner != key],
            )
    if not command.revoke:
        _last_scans.pop(key, None)
    return UniMessage.text(format_banned(name, off=command.revoke))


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
        for name in BingoState.model_fields:
            setattr(_state, name, getattr(loaded, name))


@driver.on_shutdown
async def stop_djmax_bingo() -> None:
    await _scanner.close()
