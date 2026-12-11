"""PNG images for the bingo board, the leaderboard, and the help sheet, laid
out like a printed tournament scoresheet: flat paper, ink, one yellow accent,
red for what is new."""

import io
import math
import re
from collections.abc import Callable, Collection, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from .formatting import (
    BOARD_TAG,
    BRAND,
    CELL_LABELS,
    CELL_RULES,
    HELP_BPM_TITLE,
    HELP_COMMANDS,
    HELP_LEGEND,
    HELP_LEGEND_TITLE,
    HELP_SECTIONS,
    HELP_TAG,
    HELP_TITLE,
    LINES_LABEL,
    NO_LINES,
    NO_PLAYERS,
    RANK_COLUMNS,
    RANK_TAG,
    RANK_TITLE,
    SCOPE_TAGS,
    STAT_LABELS,
    Runs,
    SongList,
    format_line,
    format_lit_fraction,
    format_player_count,
    format_rank_number,
    format_updated,
    help_bpm_note,
    help_overview,
    help_song_lists,
    help_subtitle,
)
from .rules import CELLS, COLUMNS, ROWS, Standing
from .songs import SongIndex

_RGB = tuple[int, int, int]
_Font = ImageFont.FreeTypeFont | ImageFont.ImageFont
_Box = tuple[int, int, int, int]

# Layout is in units. The board and the leaderboard draw at 4 px per unit and
# downsample to 2 px per unit, which smooths the diagonals and round shapes
# Pillow draws without anti-aliasing. The help sheet is large, flat, and
# mostly text, which FreeType already anti-aliases, so it draws at 2 px per
# unit directly. QQ scales the 2x image to the screen. Each render runs in its
# own thread (`asyncio.to_thread`) with its own copy of this variable.
_SUPERSAMPLED = 4
_DELIVERED = 2
_unit: ContextVar[int] = ContextVar("_unit", default=_SUPERSAMPLED)

_PAPER = (244, 241, 233)
_SHEET = (252, 251, 247)
_INK = (24, 24, 28)
_INK_SOFT = (70, 70, 76)
_MUTED = (130, 125, 114)
_HAIRLINE = (214, 208, 195)
_UNLIT_EDGE = (204, 197, 182)
_MINI_UNLIT = (226, 221, 209)
_ACCENT = (255, 198, 0)
_NEW = (232, 62, 34)
_LIT_LABEL = (250, 248, 242)
_LIT_TAG = (146, 144, 138)
_PODIUM: dict[int, _RGB] = {1: (186, 136, 0), 2: (124, 128, 138), 3: (166, 96, 42)}

# Maple Mono Normal NL NF CN is copied into the image by the Dockerfile; the
# other fonts let images render with CJK text on a development machine.
_FONT_DIR = Path("/usr/share/fonts/maple")
_FONT_CANDIDATES: tuple[tuple[Path, Path], ...] = (
    (
        _FONT_DIR / "MapleMonoNormalNL-NF-CN-Regular.ttf",
        _FONT_DIR / "MapleMonoNormalNL-NF-CN-Bold.ttf",
    ),
    (
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ),
    (
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc"),
    ),
    (
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    ),
)

_PAD = 28
_RULE = 2.5


def _px(value: float) -> int:
    return round(value * _unit.get())


def _font(size: float, *, bold: bool = False) -> _Font:
    return _face(_px(size), bold=bold)


@cache
def _face(pixels: int, *, bold: bool) -> _Font:
    for regular, heavy in _FONT_CANDIDATES:
        path = heavy if bold else regular
        if path.is_file():
            return ImageFont.truetype(str(path), pixels)
    return ImageFont.load_default(pixels)


def _width(text: str, size: float, *, bold: bool = False) -> int:
    return int(_font(size, bold=bold).getlength(text))


def _text(  # noqa: PLR0913
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: float,
    color: _RGB,
    *,
    bold: bool = False,
    anchor: str = "la",
) -> None:
    draw.text(xy, text, font=_font(size, bold=bold), fill=color, anchor=anchor)


def _spaced(  # noqa: PLR0913
    draw: ImageDraw.ImageDraw,
    xy: tuple[int, int],
    text: str,
    size: float,
    color: _RGB,
    *,
    right: bool = False,
) -> None:
    """Small bold capitals with letter spacing, for labels; y is the middle."""
    gap = _px(size * 0.2)
    total = sum(_width(char, size, bold=True) + gap for char in text) - gap
    x, y = xy
    if right:
        x -= total
    for char in text:
        _text(draw, (x, y), char, size, color, bold=True, anchor="lm")
        x += _width(char, size, bold=True) + gap


def _truncate(text: str, size: float, width: int, *, bold: bool = False) -> str:
    if _width(text, size, bold=bold) <= width:
        return text
    while text and _width(f"{text}…", size, bold=bold) > width:
        text = text[:-1]
    return f"{text}…"


def _wrap(text: str, size: float, width: int, limit: int, *, bold: bool) -> list[str]:
    """Break at spaces where possible, otherwise between characters."""
    lines: list[str] = []
    current = ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if _width(candidate, size, bold=bold) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = ""
        for char in word:
            if current and _width(current + char, size, bold=bold) > width:
                lines.append(current)
                current = ""
            current += char
    if current:
        lines.append(current)
    if len(lines) > limit:
        rest = " ".join(lines[limit - 1 :])
        lines = [*lines[: limit - 1], _truncate(rest, size, width, bold=bold)]
    return lines


def _rule(draw: ImageDraw.ImageDraw, y: int, width: int, thickness: float) -> None:
    draw.rectangle((_px(_PAD), y, width - _px(_PAD), y + _px(thickness) - 1), fill=_INK)


def _hairline(draw: ImageDraw.ImageDraw, y: int, left: int, right: int) -> None:
    draw.rectangle((left, y, right, y + _px(0.75)), fill=_HAIRLINE)


def _masthead(draw: ImageDraw.ImageDraw, width: int, tag: str) -> int:
    """Brand and sheet name over a heavy rule; returns the next free y."""
    pad = _px(_PAD)
    middle = pad + _px(5)
    _spaced(draw, (pad, middle), BRAND, 9, _INK)
    _spaced(draw, (width - pad, middle), tag, 9, _MUTED, right=True)
    rule = pad + _px(14)
    _rule(draw, rule, width, _RULE)
    return rule + _px(_RULE + 16)


def _avatar(
    image: Image.Image, xy: tuple[int, int], size: int, payload: bytes | None, name: str
) -> None:
    """A square portrait with slightly rounded corners and an ink frame; the
    initial on ink if there is no picture."""
    face: Image.Image | None = None
    if payload is not None:
        try:
            with Image.open(io.BytesIO(payload)) as source:
                face = source.convert("RGB").resize(
                    (size, size), Image.Resampling.LANCZOS
                )
        except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
            face = None
    if face is None:
        face = Image.new("RGB", (size, size), _INK)
        _text(
            ImageDraw.Draw(face),
            (size // 2, size // 2),
            (name[:1] or "?").upper(),
            size / _unit.get() * 0.46,
            _PAPER,
            bold=True,
            anchor="mm",
        )
    radius = _px(3)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius, fill=255)
    image.paste(face, xy, mask)
    ImageDraw.Draw(image).rounded_rectangle(
        (xy[0], xy[1], xy[0] + size - 1, xy[1] + size - 1),
        radius,
        outline=_INK,
        width=_px(1),
    )


def _finish(image: Image.Image, *, palette: bool = False) -> bytes:
    """The PNG, downsampled to the delivered scale if drawn above it. Default
    zlib effort: `optimize` costs a large share of the render for a few KiB.

    `palette` stores 256 indexed colours, for flat sheets without photos: their
    text antialiasing uses about 1400 colours, which an undithered octree keeps
    within a few levels while the file shrinks to a third."""
    factor = _unit.get() // _DELIVERED
    if factor > 1:
        size = (image.width // factor, image.height // factor)
        image = image.resize(size, Image.Resampling.LANCZOS)
    if palette:
        image = image.quantize(
            method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE
        )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


# ---------------------------------------------------------------- board

_BOARD_WIDTH = 480
_AVATAR = 56
_STATS_HEIGHT = 60
_CELL = 74
_CELL_GAP = 6
_AXIS = 18
_CELL_RADIUS = 3
_LABEL_SIZES = (10.5, 9.5, 8.5)
_LABEL_LINES = 3
_LINE_WIDTH = 3
# How far a completed line's bar runs past the grid, ending in a square cap.
_LINE_OVERSHOOT = 8
_LINE_CAP = 7
_FOOTER_HEIGHT = 40
# Each further row of completed line names adds this much.
_FOOTER_ROW = 20
_FOOTER_INDENT = 58
_FOOTER_SIZE = 11
_FOOTER_GAP = 8


@dataclass(frozen=True, slots=True)
class _CellState:
    lit: bool
    in_line: bool
    new: bool


def render_board(
    name: str,
    standing: Standing | None,
    rank: int | None,
    new_cells: Collection[str] = (),
    avatar: bytes | None = None,
) -> bytes:
    lit = standing.lit if standing else frozenset()
    lines = standing.lines if standing else ()
    in_line = {cell for line in lines for cell in line}
    states = {
        cell: _CellState(cell in lit, cell in in_line, cell in new_cells)
        for cell in CELLS
    }
    grid = 5 * _CELL + 4 * _CELL_GAP
    footer = _footer_rows(lines)
    height = (
        _PAD + 14 + _RULE + 16 + _AVATAR + 18 + _STATS_HEIGHT + 22
        + _AXIS + grid + 22 + _FOOTER_HEIGHT + _FOOTER_ROW * (len(footer) - 1)
        + _PAD
    )  # fmt: skip
    width = _px(_BOARD_WIDTH)
    image = Image.new("RGB", (width, _px(height)), _PAPER)
    draw = ImageDraw.Draw(image)

    y = _masthead(draw, width, BOARD_TAG)
    pad = _px(_PAD)
    _avatar(image, (pad, y), _px(_AVATAR), avatar, name)
    left = pad + _px(_AVATAR + 16)
    _text(
        draw,
        (left, y + _px(26)),
        _truncate(name, 22, width - pad - left, bold=True),
        22,
        _INK,
        bold=True,
        anchor="ls",
    )
    updated = format_updated(standing.reached_at if standing else None)
    if updated:
        _text(draw, (left, y + _px(44)), updated, 10, _MUTED, anchor="ls")
    y += _px(_AVATAR + 18)

    _stats(draw, y, width, standing, rank)
    y += _px(_STATS_HEIGHT + 22)

    inner = _px(_BOARD_WIDTH - 2 * _PAD)
    offset = (inner - _px(_AXIS + grid)) // 2
    origin = (pad + offset + _px(_AXIS), y + _px(_AXIS))
    _grid(draw, origin, states, lines)
    y = origin[1] + _px(grid + 22)
    _footer(draw, y, width, footer)
    return _finish(image)


def _stats(
    draw: ImageDraw.ImageDraw,
    top: int,
    width: int,
    standing: Standing | None,
    rank: int | None,
) -> None:
    """Rank, lit cells, lines and points as four columns between hairlines."""
    pad = _px(_PAD)
    values = (
        format_rank_number(rank),
        format_lit_fraction(len(standing.lit) if standing else 0),
        str(len(standing.lines) if standing else 0),
        str(standing.score if standing else 0),
    )
    _hairline(draw, top, pad, width - pad)
    bottom = top + _px(_STATS_HEIGHT)
    _hairline(draw, bottom, pad, width - pad)
    column = (width - 2 * pad) // len(values)
    for index, (label, value) in enumerate(zip(STAT_LABELS, values, strict=True)):
        left = pad + index * column
        if index:
            draw.rectangle(
                (left, top + _px(10), left + _px(0.75), bottom - _px(10)),
                fill=_HAIRLINE,
            )
        x = left + (_px(12) if index else 0)
        _spaced(draw, (x, top + _px(15)), label, 8, _MUTED)
        last = index == len(values) - 1
        _text(
            draw,
            (x, bottom - _px(10)),
            value,
            28 if last else 22,
            _INK,
            bold=True,
            anchor="ls",
        )
        if last:
            # A short accent bar under the points, the one number that ranks.
            bar_top = bottom - _px(6)
            draw.rectangle(
                (x, bar_top, x + _width(value, 28, bold=True), bar_top + _px(2)),
                fill=_ACCENT,
            )


def _cell_box(origin: tuple[int, int], cell: str) -> _Box:
    column, row = COLUMNS.index(cell[0]), ROWS.index(cell[1])
    left = origin[0] + column * _px(_CELL + _CELL_GAP)
    top = origin[1] + row * _px(_CELL + _CELL_GAP)
    return (left, top, left + _px(_CELL), top + _px(_CELL))


def _grid(
    draw: ImageDraw.ImageDraw,
    origin: tuple[int, int],
    states: dict[str, _CellState],
    lines: Sequence[tuple[str, ...]],
) -> None:
    """Completed lines first, as ink bars that show in the gaps between cells
    and past the grid edge; then the axes and the cells over them."""
    for line in lines:
        _line_bar(draw, origin, line)
    complete = set(lines)
    step = _px(_CELL + _CELL_GAP)
    for index, column in enumerate(COLUMNS):
        done = tuple(f"{column}{row}" for row in ROWS) in complete
        center = (origin[0] + index * step + _px(_CELL / 2), origin[1] - _px(_AXIS / 2))
        _axis_label(draw, center, column, done=done)
    for index, row in enumerate(ROWS):
        done = tuple(f"{column}{row}" for column in COLUMNS) in complete
        center = (origin[0] - _px(_AXIS / 2), origin[1] + index * step + _px(_CELL / 2))
        _axis_label(draw, center, row, done=done)
    for cell, state in states.items():
        _cell(draw, _cell_box(origin, cell), cell, state)


def _axis_label(
    draw: ImageDraw.ImageDraw, center: tuple[int, int], text: str, *, done: bool
) -> None:
    """A row or column name; inverted on a yellow square once that row or
    column is a completed line."""
    if done:
        half = _px(6.5)
        x, y = center
        draw.rectangle((x - half, y - half, x + half, y + half), fill=_ACCENT)
        _text(draw, center, text, 9.5, _INK, bold=True, anchor="mm")
    else:
        _text(draw, center, text, 9.5, _MUTED, bold=True, anchor="mm")


def _line_bar(
    draw: ImageDraw.ImageDraw, origin: tuple[int, int], line: tuple[str, ...]
) -> None:
    first, last = _cell_box(origin, line[0]), _cell_box(origin, line[-1])
    start = ((first[0] + first[2]) / 2, (first[1] + first[3]) / 2)
    end = ((last[0] + last[2]) / 2, (last[1] + last[3]) / 2)
    length = ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** 0.5
    # Reach the outer edge of the end cells plus the overshoot, along the line.
    reach = _px(_CELL / 2 + _LINE_OVERSHOOT) / length
    if start[0] != end[0] and start[1] != end[1]:
        reach *= 2**0.5
    dx, dy = (end[0] - start[0]) * reach, (end[1] - start[1]) * reach
    points = (
        (round(start[0] - dx), round(start[1] - dy)),
        (round(end[0] + dx), round(end[1] + dy)),
    )
    draw.line(points, fill=_INK, width=_px(_LINE_WIDTH))
    half = _px(_LINE_CAP / 2)
    for x, y in points:
        draw.rectangle((x - half, y - half, x + half, y + half), fill=_INK)


def _cell(draw: ImageDraw.ImageDraw, box: _Box, cell: str, state: _CellState) -> None:
    left, top, right, bottom = box
    radius = _px(_CELL_RADIUS)
    if state.in_line:
        fill, tag, label = _ACCENT, _INK_SOFT, _INK
        draw.rounded_rectangle(box, radius, fill=fill)
    elif state.lit:
        fill, tag, label = _INK, _LIT_TAG, _LIT_LABEL
        draw.rounded_rectangle(box, radius, fill=fill)
    else:
        tag, label = _MUTED, _MUTED
        draw.rounded_rectangle(
            box, radius, fill=_SHEET, outline=_UNLIT_EDGE, width=_px(1)
        )
    _text(draw, (left + _px(6), top + _px(5)), cell, 8, tag, bold=True)
    if state.new:
        draw.rounded_rectangle(box, radius, outline=_NEW, width=_px(2.5))
        width = _width("NEW", 7, bold=True) + _px(8)
        flag = (right - width, top, right, top + _px(12))
        draw.rounded_rectangle(
            flag, radius, fill=_NEW, corners=(False, True, False, True)
        )
        _text(
            draw,
            ((flag[0] + flag[2]) // 2, (flag[1] + flag[3]) // 2),
            "NEW",
            7,
            _LIT_LABEL,
            bold=True,
            anchor="mm",
        )
    bold = state.lit
    size, texts = _fit_label(CELL_LABELS[cell], _px(_CELL - 12), bold=bold)
    step = _px(size * 1.4)
    middle = (top + bottom) // 2 + _px(4)
    first = middle - step * (len(texts) - 1) // 2
    for index, text in enumerate(texts):
        _text(
            draw,
            ((left + right) // 2, first + index * step),
            text,
            size,
            label,
            bold=bold,
            anchor="mm",
        )


def _fit_label(text: str, width: int, *, bold: bool) -> tuple[float, list[str]]:
    """The largest label size at which no Latin word or number is split."""
    words = [word for word in text.split(" ") if word.isascii()]
    for size in _LABEL_SIZES:
        if all(_width(word, size, bold=bold) <= width for word in words):
            return size, _wrap(text, size, width, _LABEL_LINES, bold=bold)
    size = _LABEL_SIZES[-1]
    return size, _wrap(text, size, width, _LABEL_LINES, bold=bold)


def _footer_rows(lines: Sequence[tuple[str, ...]]) -> list[list[str]]:
    """Names of the completed lines, wrapped into rows that fit the footer."""
    available = _px(_BOARD_WIDTH - 2 * _PAD - _FOOTER_INDENT)
    separator = _width("/", _FOOTER_SIZE, bold=True) + 2 * _px(_FOOTER_GAP)
    rows: list[list[str]] = [[]]
    used = 0
    for line in lines:
        text = format_line(line)
        width = _width(text, _FOOTER_SIZE, bold=True)
        if rows[-1] and used + separator + width > available:
            rows.append([])
        used = (used + separator + width) if rows[-1] else width
        rows[-1].append(text)
    return rows


def _footer(
    draw: ImageDraw.ImageDraw, top: int, width: int, rows: Sequence[Sequence[str]]
) -> None:
    pad = _px(_PAD)
    _hairline(draw, top, pad, width - pad)
    middle = top + _px(_FOOTER_HEIGHT / 2 + 2)
    _spaced(draw, (pad, middle), LINES_LABEL, 8, _MUTED)
    left = pad + _px(_FOOTER_INDENT)
    if not rows[0]:
        _text(draw, (left, middle), NO_LINES, _FOOTER_SIZE, _MUTED, anchor="lm")
        return
    for row in rows:
        x = left
        for index, text in enumerate(row):
            if index:
                _text(
                    draw,
                    (x, middle),
                    "/",
                    _FOOTER_SIZE,
                    _HAIRLINE,
                    bold=True,
                    anchor="lm",
                )
                x += _width("/", _FOOTER_SIZE, bold=True) + _px(_FOOTER_GAP)
            _text(draw, (x, middle), text, _FOOTER_SIZE, _INK, bold=True, anchor="lm")
            x += _width(text, _FOOTER_SIZE, bold=True) + _px(_FOOTER_GAP)
        middle += _px(_FOOTER_ROW)


# ---------------------------------------------------------------- leaderboard

_RANK_WIDTH = 540
_TITLE_HEIGHT = 52
_HEADER_HEIGHT = 24
_ROW_HEIGHT = 58
_ROW_AVATAR = 38
_MINI_CELL = 6
_MINI_GAP = 2
# Right edges of the numeric columns, measured from the right margin.
_PTS_RIGHT = 4
_LINES_RIGHT = 72
_LIT_RIGHT = 122
_BOARD_RIGHT = 176


def render_rank(
    standings: Sequence[Standing],
    names: Sequence[str],
    avatars: Sequence[bytes | None],
    positions: Sequence[int | None],
) -> bytes:
    """Rows in rank order; `names`, `avatars`, and `positions` (None for an
    unranked admin) follow `standings`."""
    body = _ROW_HEIGHT * len(standings) if standings else _ROW_HEIGHT
    height = _PAD + 14 + _RULE + 16 + _TITLE_HEIGHT + _HEADER_HEIGHT + body
    height += 10 + _RULE + _PAD
    width = _px(_RANK_WIDTH)
    image = Image.new("RGB", (width, _px(height)), _PAPER)
    draw = ImageDraw.Draw(image)
    pad = _px(_PAD)

    y = _masthead(draw, width, RANK_TAG)
    baseline = y + _px(30)
    _text(draw, (pad, baseline), RANK_TITLE, 26, _INK, bold=True, anchor="ls")
    _text(
        draw,
        (width - pad, baseline),
        format_player_count(len(standings)),
        11,
        _MUTED,
        anchor="rs",
    )
    y += _px(_TITLE_HEIGHT)

    _column_headers(draw, y, width)
    y += _px(_HEADER_HEIGHT)
    draw.rectangle((pad, y - _px(1.5), width - pad, y), fill=_INK)

    if not standings:
        _text(
            draw, (pad, y + _px(_ROW_HEIGHT / 2)), NO_PLAYERS, 12, _MUTED, anchor="lm"
        )
    for index, (standing, name, avatar, position) in enumerate(
        zip(standings, names, avatars, positions, strict=True)
    ):
        top = y + index * _px(_ROW_HEIGHT)
        if index:
            _hairline(draw, top, pad, width - pad)
        _rank_row(
            image,
            draw,
            top=top,
            position=position,
            standing=standing,
            player=(name, avatar),
        )
    y += _px(body + 10)
    _rule(draw, y, width, _RULE)
    return _finish(image)


def _column_headers(draw: ImageDraw.ImageDraw, top: int, width: int) -> None:
    pad = _px(_PAD)
    right = width - pad
    middle = top + _px(_HEADER_HEIGHT / 2)
    rank, player, board, lit, lines, points = RANK_COLUMNS
    _spaced(draw, (pad + _px(4), middle), rank, 8, _MUTED)
    _spaced(draw, (pad + _px(40), middle), player, 8, _MUTED)
    _spaced(draw, (right - _px(_BOARD_RIGHT), middle), board, 8, _MUTED, right=True)
    _spaced(draw, (right - _px(_LIT_RIGHT), middle), lit, 8, _MUTED, right=True)
    _spaced(draw, (right - _px(_LINES_RIGHT), middle), lines, 8, _MUTED, right=True)
    _spaced(draw, (right - _px(_PTS_RIGHT), middle), points, 8, _MUTED, right=True)


def _rank_row(  # noqa: PLR0913
    image: Image.Image,
    draw: ImageDraw.ImageDraw,
    *,
    top: int,
    position: int | None,
    standing: Standing,
    player: tuple[str, bytes | None],
) -> None:
    name, avatar = player
    pad = _px(_PAD)
    right = image.width - pad
    middle = top + _px(_ROW_HEIGHT / 2)
    _text(
        draw,
        (pad + _px(10), middle),
        "-" if position is None else str(position),
        20,
        _MUTED if position is None else _PODIUM.get(position, _INK),
        bold=True,
        anchor="mm",
    )
    avatar_left = pad + _px(40)
    size = _px(_ROW_AVATAR)
    _avatar(image, (avatar_left, middle - size // 2), size, avatar, name)

    grid = _px(5 * _MINI_CELL + 4 * _MINI_GAP)
    grid_left = right - _px(_BOARD_RIGHT) - grid
    name_left = avatar_left + size + _px(12)
    name_width = grid_left - _px(16) - name_left
    _text(
        draw,
        (name_left, middle - _px(1)),
        _truncate(name, 14, name_width, bold=True),
        14,
        _INK,
        bold=True,
        anchor="ls",
    )
    updated = format_updated(standing.reached_at)
    if updated:
        _text(draw, (name_left, middle + _px(5)), updated, 9, _MUTED, anchor="lt")
    _mini_grid(draw, (grid_left, middle - grid // 2), standing)

    _text(
        draw,
        (right - _px(_LIT_RIGHT), middle),
        format_lit_fraction(len(standing.lit)),
        12,
        _INK_SOFT,
        bold=True,
        anchor="rm",
    )
    _text(
        draw,
        (right - _px(_LINES_RIGHT), middle),
        str(len(standing.lines)),
        14,
        _INK,
        bold=True,
        anchor="rm",
    )
    _text(
        draw,
        (right - _px(_PTS_RIGHT), middle),
        str(standing.score),
        22,
        _INK,
        bold=True,
        anchor="rm",
    )


def _mini_grid(
    draw: ImageDraw.ImageDraw, origin: tuple[int, int], standing: Standing
) -> None:
    in_line = {cell for line in standing.lines for cell in line}
    step = _px(_MINI_CELL + _MINI_GAP)
    for cell in CELLS:
        left = origin[0] + COLUMNS.index(cell[0]) * step
        top = origin[1] + ROWS.index(cell[1]) * step
        if cell in in_line:
            color = _ACCENT
        elif cell in standing.lit:
            color = _INK
        else:
            color = _MINI_UNLIT
        draw.rectangle(
            (left, top, left + _px(_MINI_CELL), top + _px(_MINI_CELL)), fill=color
        )


# ---------------------------------------------------------------- help sheet

# Sizes here are in units; widths become pixels through `_px` at the help
# sheet's own scale.
_HELP_WIDTH = 880
_GUTTER = 28
_CONTENT = _HELP_WIDTH - 2 * _PAD
_COLUMN = (_CONTENT - _GUTTER) / 2
_BODY_SIZE = 13
_NOTE_SIZE = 12
_ITEM_SIZE = 11.5
_COMMAND_SIZE = 12.5
_KEY_SIZE = 12
_CREDIT_SIZE = 10.5
_LIST_TITLE_SIZE = 14
_TAG_SIZE = 9.5
_LIST_TILE = 26
_ENTRY_PAD = 9
_SECTION_HEIGHT = 44
# The cell grid: axis labels, card spacing, and the card's text.
_GRID_AXIS = 18
_GRID_GAP = 8
_GRID_CARD = (_CONTENT - _GRID_AXIS - 4 * _GRID_GAP) / 5
_GRID_PAD = 9
_GRID_HEADER = 22
_GRID_TEXT_SIZE = 11.5
# Latin runs stay whole; any other character may start a line, except closing
# punctuation, which stays with the text before it, and opening brackets end
# no line.
_TOKEN = re.compile(r"[!-~]+|\s|.")
_NO_LINE_START = frozenset("，。、；：？！）」』%")
_NO_LINE_END = frozenset("（「『")

# One horizontal slice of the sheet: its height, and how to draw it with its
# top-left corner at (left, top). Its width is fixed when it is built.
_Paint = Callable[[ImageDraw.ImageDraw, int, int], None]
_Block = tuple[int, _Paint]


def render_help(ends_at: datetime | None, songs: SongIndex) -> bytes:
    """Everything a player needs on one sheet: how to play beside the
    commands, the cells laid out as on the board, then the song lists some
    cells refer to."""
    scale = _unit.set(_DELIVERED)
    try:
        return _draw_help(ends_at, songs)
    finally:
        _unit.reset(scale)


def _draw_help(ends_at: datetime | None, songs: SongIndex) -> bytes:
    how, commands, cells, lists = HELP_SECTIONS
    song_lists: list[_Block] = [_song_list(item) for item in help_song_lists(songs)]
    song_lists.append(_bpm(help_bpm_note(songs)))
    blocks: list[_Block] = [
        _help_title(help_subtitle(ends_at)),
        _pair(
            [
                _section(how, _COLUMN),
                *_ruled([*_facts(help_overview(ends_at)), _legend()]),
            ],
            [
                _section(commands, _COLUMN),
                *_ruled([_command(usage, text) for usage, text in HELP_COMMANDS]),
            ],
        ),
        _section(cells, _CONTENT),
        _cell_grid(),
        _section(lists, _CONTENT),
        _pair(*map(_ruled, _pack(song_lists))),
    ]
    width = _px(_HELP_WIDTH)
    masthead = _px(_PAD + 14 + _RULE + 16)
    height = masthead + sum(block[0] for block in blocks) + _px(_RULE + _PAD)
    image = Image.new("RGB", (width, height), _PAPER)
    draw = ImageDraw.Draw(image)
    y = _masthead(draw, width, HELP_TAG)
    for block_height, paint in blocks:
        paint(draw, _px(_PAD), y)
        y += block_height
    _rule(draw, y, width, _RULE)
    return _finish(image, palette=True)


def _pair(left: Sequence[_Block], right: Sequence[_Block]) -> _Block:
    """Two columns side by side, each a stack of blocks."""
    height = max(sum(block[0] for block in column) for column in (left, right))

    def paint(draw: ImageDraw.ImageDraw, x: int, top: int) -> None:
        for column, column_left in ((left, x), (right, x + _px(_COLUMN + _GUTTER))):
            y = top
            for block_height, paint_block in column:
                paint_block(draw, column_left, y)
                y += block_height

    return height + _px(10), paint


def _pack(blocks: list[_Block]) -> tuple[list[_Block], list[_Block]]:
    """Share blocks whose order does not matter between two columns of nearly
    equal height, keeping their order within each column."""
    total = sum(block[0] for block in blocks)

    def taller(mask: int) -> int:
        left = sum(block[0] for index, block in enumerate(blocks) if mask >> index & 1)
        return max(left, total - left)

    # Odd masks keep the first block on the left.
    mask = min(range(1, 1 << len(blocks), 2), key=taller)
    left = [block for index, block in enumerate(blocks) if mask >> index & 1]
    right = [block for index, block in enumerate(blocks) if not mask >> index & 1]
    return left, right


def _ruled(blocks: list[_Block]) -> list[_Block]:
    """The same column blocks with a hairline between each pair."""

    def with_rule(block: _Block) -> _Block:
        height, paint = block

        def paint_ruled(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
            _hairline(draw, top, left, left + _px(_COLUMN))
            paint(draw, left, top)

        return height, paint_ruled

    return blocks[:1] + [with_rule(block) for block in blocks[1:]]


def _paragraph(text: str, size: float, width: int, *, bold: bool = False) -> list[str]:
    """Greedy line breaking that keeps Latin words and numbers whole."""
    lines: list[str] = []
    current = ""
    for token in _TOKEN.findall(text):
        candidate = current + token
        if (
            not current.strip()
            or token.isspace()
            or token in _NO_LINE_START
            or _width(candidate, size, bold=bold) <= width
        ):
            current = candidate
            continue
        # An opening bracket moves down with the text it opens.
        carry = current[-1] if current[-1] in _NO_LINE_END else ""
        lines.append(current.removesuffix(carry).rstrip())
        current = carry + token
    if current.strip():
        lines.append(current.rstrip())
    return lines


def _line_step(size: float) -> int:
    return _px(size * 1.55)


def _tile(draw: ImageDraw.ImageDraw, xy: tuple[int, int], size: int, text: str) -> None:
    """A cell code printed in paper on an ink square, like a lit board cell."""
    x, y = xy
    draw.rounded_rectangle((x, y, x + size, y + size), _px(3), fill=_INK)
    _text(
        draw,
        (x + size // 2, y + size // 2),
        text,
        size / _unit.get() * 0.36,
        _PAPER,
        bold=True,
        anchor="mm",
    )


def _help_title(subtitle: str) -> _Block:
    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        baseline = top + _px(32)
        _text(draw, (left, baseline), HELP_TITLE, 28, _INK, bold=True, anchor="ls")
        if subtitle:
            right = left + _px(_CONTENT)
            _text(draw, (right, baseline), subtitle, 12, _MUTED, anchor="rs")

    return _px(50), paint


def _section(label: str, width: float) -> _Block:
    """A spaced capital heading over a heavy rule `width` units long."""

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        middle = top + _px(_SECTION_HEIGHT - 16)
        _spaced(draw, (left, middle), label, 9, _INK)
        rule = middle + _px(9)
        draw.rectangle((left, rule, left + _px(width), rule + _px(1.5) - 1), fill=_INK)

    return _px(_SECTION_HEIGHT), paint


def _facts(facts: Sequence[tuple[str, str]]) -> list[_Block]:
    """Labelled facts as table rows: bold labels in one column, values beside."""
    key_width = max(_width(key, _KEY_SIZE, bold=True) for key, _ in facts) + _px(14)
    step = _line_step(_BODY_SIZE)
    pad = _px(7)

    def fact(key: str, value: str) -> _Block:
        lines = _paragraph(value, _BODY_SIZE, _px(_COLUMN) - key_width)

        def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
            middle = top + pad + step // 2
            _text(draw, (left, middle), key, _KEY_SIZE, _INK, bold=True, anchor="lm")
            for index, line in enumerate(lines):
                _text(
                    draw,
                    (left + key_width, middle + index * step),
                    line,
                    _BODY_SIZE,
                    _INK,
                    anchor="lm",
                )

        return 2 * pad + step * len(lines), paint

    return [fact(key, value) for key, value in facts]


def _legend() -> _Block:
    """What the cell tags mean: each tag as drawn on a cell, in two columns."""
    chip = _chip_width(*(SCOPE_TAGS[scope] for scope, _ in HELP_LEGEND))
    title = _px(28)
    step = _px(24)
    rows = math.ceil(len(HELP_LEGEND) / 2)

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        _text(
            draw,
            (left, top + _px(16)),
            HELP_LEGEND_TITLE,
            _KEY_SIZE,
            _INK,
            bold=True,
            anchor="lm",
        )
        for index, (scope, meaning) in enumerate(HELP_LEGEND):
            x = left + (index % 2) * _px(_COLUMN / 2)
            middle = top + title + (index // 2) * step + step // 2
            _tag(draw, (x, middle), chip, SCOPE_TAGS[scope])
            _text(
                draw,
                (x + chip + _px(8), middle),
                meaning,
                _NOTE_SIZE,
                _INK_SOFT,
                anchor="lm",
            )

    return title + rows * step + _px(6), paint


def _chip_width(*tags: str) -> int:
    return max(_width(tag, _TAG_SIZE, bold=True) for tag in tags) + _px(10)


def _tag(draw: ImageDraw.ImageDraw, xy: tuple[int, int], width: int, text: str) -> None:
    """A screen tag whose left edge is at x and middle at y."""
    x, middle = xy
    box = (x, middle - _px(8.5), x + width, middle + _px(8.5))
    draw.rounded_rectangle(box, _px(3), outline=_UNLIT_EDGE, width=_px(1), fill=_SHEET)
    _text(
        draw,
        (x + width // 2, middle),
        text,
        _TAG_SIZE,
        _INK_SOFT,
        bold=True,
        anchor="mm",
    )


def _command(usage: str, text: str) -> _Block:
    """A command in bold, what it does underneath."""
    lines = _paragraph(text, _NOTE_SIZE, _px(_COLUMN))
    usage_step = _line_step(_COMMAND_SIZE)
    step = _line_step(_NOTE_SIZE)
    pad = _px(_ENTRY_PAD)

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        y = top + pad + usage_step // 2
        _text(draw, (left, y), usage, _COMMAND_SIZE, _INK, bold=True, anchor="lm")
        y += (usage_step + step) // 2
        for line in lines:
            _text(draw, (left, y), line, _NOTE_SIZE, _INK_SOFT, anchor="lm")
            y += step

    return 2 * pad + usage_step + step * len(lines), paint


def _cell_grid() -> _Block:
    """Every cell's full condition on a card at its board position, under the
    column letters and beside the row numbers; each row is as tall as its
    longest condition."""
    card = _px(_GRID_CARD)
    pad = _px(_GRID_PAD)
    gap = _px(_GRID_GAP)
    axis = _px(_GRID_AXIS)
    header = _px(_GRID_HEADER)
    step = _line_step(_GRID_TEXT_SIZE)
    lines = {
        cell: _paragraph(CELL_RULES[cell][1], _GRID_TEXT_SIZE, card - 2 * pad)
        for cell in CELLS
    }
    heights = [
        2 * pad
        + header
        + step * max(len(lines[f"{column}{row}"]) for column in COLUMNS)
        for row in ROWS
    ]

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        grid_left = left + axis
        for index, column in enumerate(COLUMNS):
            x = grid_left + index * (card + gap) + card // 2
            _text(
                draw, (x, top + axis // 2), column, 11, _MUTED, bold=True, anchor="mm"
            )
        y = top + axis
        for row, height in zip(ROWS, heights, strict=True):
            _text(
                draw, (left, y + height // 2), row, 11, _MUTED, bold=True, anchor="lm"
            )
            for index, column in enumerate(COLUMNS):
                cell = f"{column}{row}"
                x = grid_left + index * (card + gap)
                draw.rounded_rectangle(
                    (x, y, x + card, y + height),
                    _px(3),
                    fill=_SHEET,
                    outline=_UNLIT_EDGE,
                    width=_px(1),
                )
                middle = y + pad + _px(_GRID_HEADER / 2 - 2)
                _text(draw, (x + pad, middle), cell, 11, _INK, bold=True, anchor="lm")
                tag = SCOPE_TAGS[CELL_RULES[cell][0]]
                tag_width = _chip_width(tag)
                _tag(draw, (x + card - pad - tag_width, middle), tag_width, tag)
                for line_index, line in enumerate(lines[cell]):
                    _text(
                        draw,
                        (x + pad, y + pad + header + line_index * step + step // 2),
                        line,
                        _GRID_TEXT_SIZE,
                        _INK,
                        anchor="lm",
                    )
            y += height + gap

    return axis + sum(heights) + gap * len(ROWS), paint


def _song_list(song_list: SongList) -> _Block:
    """A list's cell code, title and count, then its entries. Credited entries
    take a row each, the credit set right; short uncredited entries share two
    sub-columns, each read top to bottom."""
    tile = _px(_LIST_TILE)
    text_offset = tile + _px(12)
    column_width = _px(_COLUMN)
    width = column_width - text_offset
    gap = _px(14)
    half = (width - gap) // 2
    entries = song_list.entries
    paired = all(
        not entry.credit and _runs_width(entry.title, _ITEM_SIZE) <= half
        for entry in entries
    )
    step = _line_step(_ITEM_SIZE)
    pad = _px(_ENTRY_PAD)
    header = tile + _px(6)
    if paired:
        rows = math.ceil(len(entries) / 2)
        spans = [1] * len(entries)
    else:
        # A credit that does not fit beside its title goes on the row below.
        spans = [
            1
            if _runs_width(entry.title, _ITEM_SIZE)
            + gap
            + _runs_width(entry.credit, _CREDIT_SIZE)
            <= width
            else 2
            for entry in entries
        ]
        rows = sum(spans)

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        _tile(draw, (left, top + pad), tile, song_list.cell)
        middle = top + pad + tile // 2
        _text(
            draw,
            (left + text_offset, middle),
            song_list.title,
            _LIST_TITLE_SIZE,
            _INK,
            bold=True,
            anchor="lm",
        )
        right = left + column_width
        _text(draw, (right, middle), song_list.count, 11, _MUTED, anchor="rm")
        x = left + text_offset
        y = top + pad + header + step // 2
        for index, (entry, span) in enumerate(zip(entries, spans, strict=True)):
            if paired:
                x = left + text_offset + (index // rows) * (half + gap)
                y = top + pad + header + (index % rows) * step + step // 2
            if any(marked for _, marked in entry.title):
                _runs(draw, (x, y), entry.title, _ITEM_SIZE, _INK_SOFT)
            else:
                plain = "".join(text for text, _ in entry.title)
                title = _truncate(plain, _ITEM_SIZE, half if paired else width)
                _text(draw, (x, y), title, _ITEM_SIZE, _INK_SOFT, anchor="lm")
            if entry.credit:
                credit_x = right - _runs_width(entry.credit, _CREDIT_SIZE)
                credit_y = y + (span - 1) * step
                _runs(draw, (credit_x, credit_y), entry.credit, _CREDIT_SIZE, _MUTED)
            y += span * step

    return header + rows * step + 2 * pad, paint


def _runs_width(runs: Runs, size: float) -> int:
    return sum(
        _width(text, size, bold=marked) + (_px(4) if marked else 0)
        for text, marked in runs
    )


def _runs(
    draw: ImageDraw.ImageDraw, xy: tuple[int, int], runs: Runs, size: float, color: _RGB
) -> None:
    """Text starting at x, a Chinese artist's name in bold ink over a yellow
    marker stroke and the rest in `color`."""
    x, middle = xy
    for text, marked in runs:
        if marked:
            width = _width(text, size, bold=True) + _px(4)
            draw.rectangle(
                (x, middle - _px(2), x + width, middle + _px(size * 0.55)),
                fill=_ACCENT,
            )
            _text(draw, (x + _px(2), middle), text, size, _INK, bold=True, anchor="lm")
        else:
            width = _width(text, size)
            _text(draw, (x, middle), text, size, color, anchor="lm")
        x += width


def _bpm(note: str) -> _Block:
    """The BPM rule for A2 and E4, with both cell codes."""
    tile = _px(_LIST_TILE)
    text_offset = 2 * tile + _px(6 + 12)
    lines = _paragraph(note, _NOTE_SIZE, _px(_COLUMN) - text_offset)
    step = _line_step(_NOTE_SIZE)
    pad = _px(_ENTRY_PAD)
    header = tile + _px(6)

    def paint(draw: ImageDraw.ImageDraw, left: int, top: int) -> None:
        _tile(draw, (left, top + pad), tile, "A2")
        _tile(draw, (left + tile + _px(6), top + pad), tile, "E4")
        _text(
            draw,
            (left + text_offset, top + pad + tile // 2),
            HELP_BPM_TITLE,
            _LIST_TITLE_SIZE,
            _INK,
            bold=True,
            anchor="lm",
        )
        for index, line in enumerate(lines):
            _text(
                draw,
                (left + text_offset, top + pad + header + index * step + step // 2),
                line,
                _NOTE_SIZE,
                _INK_SOFT,
                anchor="lm",
            )

    return header + step * len(lines) + 2 * pad, paint
