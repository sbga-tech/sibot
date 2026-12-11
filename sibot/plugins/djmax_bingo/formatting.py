"""Chinese wording for `/bingo` replies, board labels, and scan diagnostics."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from .config import TIMEZONE
from .models import Analysis, Extraction, LastScanRecord, ScreenType
from .rules import Standing
from .songs import Song, SongIndex

CELL_LABELS = {
    "A1": "0 Break 1~90% = 1",
    "B1": "任务 Metro Drive",
    "C1": "游玩 My Jealousy",
    "D1": "含 ≥4 个数字 7",
    "E1": "BEST COMBO ≥ 8000",
    "A2": "BPM ≥ 200",
    "B2": "加长 / 完整版",
    "C2": "Open Match 完赛",
    "D2": "RATE 95.00~ 95.20%",
    "E2": "外部联动 DLC 曲",
    "A3": "RATE 小数叠字",
    "B3": "中国艺术家曲目",
    "C3": "SPEED ≤ 2.0",
    "D3": "任务 iDOL SET",
    "E3": "游玩 Black Swan",
    "A4": "任务 Messenger of Fate",
    "B4": "8B 模式游玩",
    "C4": "0 Break 且 <96%",
    "D4": "SCORE 三连同号",
    "E4": "BPM ≤ 100",
    "A5": "跨游戏 DJMAX 原创",
    "B5": "判定点亮 ≥9 档",
    "C5": "NB RANGER 系列",
    "D5": "完成 Ladder Match",
    # A no-break space keeps "SC 10+" together when the tile label wraps.
    "E5": "MAX RANDOM SC\u00a010+",
}

# Image wording.
BRAND = "DJMAX RESPECT V"
BOARD_TAG = "BINGO BOARD"
RANK_TAG = "BINGO RANKING"
RANK_TITLE = "BINGO 排行榜"
NO_PLAYERS = "暂无玩家，发送结算截图即可加入"
STAT_LABELS = ("RANK", "LIT", "LINES", "PTS")
RANK_COLUMNS = ("#", "PLAYER", "BOARD", "LIT", "LINES", "PTS")
LINES_LABEL = "LINES"
NO_LINES = "尚未连线"
QUERY_FAILED_REPLY = "BINGO 数据读取失败，请稍后再试。"
ADMIN_ONLY = "只有管理员可以修改格子。"
FIX_NEEDS_MENTION = "请 @ 要修改的成员。"
NO_SCAN_RECORD = "还没有你的截图识别记录。"
NO_READABLE_IMAGE = "没有可识别的图片。"
ENDED_NOTE = "活动已截止，不再计入新成绩。"
REVOKE_NEEDS_REPLY = "请回复要撤销的截图消息或 Bot 的点亮回复。"
NO_SUBMISSION = "未找到该消息对应的点亮记录。"
BANNED = "你已被取消本次活动资格。"

# Sanity-check rejections.
MISSING_SCORE = "缺少分数或准确率"
SCORE_OUT_OF_RANGE = "分数或准确率超出范围"
SCORE_RATE_MISMATCH = "分数与准确率不一致"
JUDGMENTS_INVALID = "判定明细不完整或无效"
MAX_100_MISMATCH = "MAX 100% 与判定明细不符"
MAX_1_TO_90_MISMATCH = "MAX 1~90% 与判定明细不符"
BREAK_MISMATCH = "BREAK 与判定明细不符"
WEIGHTED_RATE_MISMATCH = "判定明细与准确率不符"
MISSING_BREAK = "缺少 BREAK 数"
RATE_IMPOSSIBLE = "准确率与判定数不符"
NO_PLAYED_ROUND = "没有已完成的回合"
ROUND_SCORE_OUT_OF_RANGE = "回合分数超出范围"
MISSING_MISSION = "缺少任务名"
SPEED_OUT_OF_RANGE = "SPEED 超出范围"
DUPLICATE_IMAGE = "该截图已由其他玩家提交"
INCOMPLETE_SCREEN = "画面不完整（缺少模式与难度）"
DOWNLOAD_FAILED = "图片下载失败"
MODEL_FAILED = "识别服务暂不可用"

_SCREEN_NAMES: dict[ScreenType, str] = {
    "freestyle": "Free Style",
    "open_match": "Open Match",
    "ladder_result": "Ladder Match 结果",
    "mission_clear": "Mission Clear",
    "not_djmax_result": "非 DJMAX 结算画面",
}


def format_help_hint(label: str) -> str:
    return f"发送 {label} help 查看规则与指令说明"


# ---------------------------------------------------------------- help sheet

HELP_TAG = "BINGO HELP"
HELP_TITLE = "BINGO 说明"
HELP_SECTIONS = ("HOW TO PLAY", "COMMANDS", "CELLS", "SONG LISTS")
HELP_BPM_TITLE = "BPM 说明"
# Each command with what it does.
HELP_COMMANDS = (
    ("/bingo", "查看自己的棋盘；后面 @成员 查看他人。"),
    ("/bingo rank", "排行榜。"),
    ("/bingo check", "查看自己最近一次截图的识别结果。"),
    (
        "/bingo check + 图片",
        "附图或回复一张截图，重新识别这张图；自己的截图会补点亮新格子。",
    ),
    ("/bingo help", "本说明。"),
    ("/bingo fix @成员 <格号> [off]", "管理员手动点亮格子，加 off 为撤销。"),
)

# Which screens can light a cell, shown as a tag beside it.
CellScope = Literal["all", "result", "freestyle", "open", "ladder", "mission", "manual"]
SCOPE_TAGS: dict[CellScope, str] = {
    "all": "全部",
    "result": "FS/OM",
    "freestyle": "FS",
    "open": "OM",
    "ladder": "LD",
    "mission": "任务",
    "manual": "手动",
}
HELP_LEGEND_TITLE = "格子标签"
# What each tag means; FS/OM needs no entry once FS and OM have one.
HELP_LEGEND: tuple[tuple[CellScope, str], ...] = (
    ("freestyle", "Free Style"),
    ("open", "Open Match"),
    ("ladder", "Ladder Match"),
    ("mission", "Mission"),
    ("all", "FS、OM、LD 均可"),
    ("manual", "管理员点亮"),
)
CELL_RULES: dict[str, tuple[CellScope, str]] = {
    "A1": ("result", "BREAK 为 0，且 MAX 1~90% 恰好是 1。"),
    "B1": (
        "mission",
        "通关任务 TECHNIKA 任务组 · 第 1 页 Platinum Mixing · 任务 3 Metro Drive。",
    ),
    "C1": ("all", "游玩 My Jealousy。"),
    "D1": (
        "result",
        "把 SCORE、BEST COMBO、MAX 100% 三个数字连起来，数字 7 至少出现 4 次。",
    ),
    "E1": ("result", "BEST COMBO 达到 8000。"),
    "A2": ("all", "游玩 BPM 不低于 200 的曲目，见下方 BPM 说明。"),
    "B2": ("all", "游玩加长版或完整版曲目，见下方曲目表。"),
    "C2": ("open", "打完一局 Open Match。"),
    "D2": ("result", "RATE 在 95.00% 到 95.20% 之间，含两端。"),
    "E2": ("all", "游玩外部联动 DLC 的曲目，见下方 DLC 表。"),
    "A3": ("result", "RATE 小数点后两位相同，如 98.33%。"),
    "B3": ("all", "游玩中国艺术家的曲目，见下方曲目表。"),
    "C3": ("freestyle", "SPEED 为 2.0 或更低。"),
    "D3": (
        "mission",
        "通关任务 TECHNIKA 2 任务组 · 第 2 页 CLUB MIXING · 任务 1 iDOL SET。",
    ),
    "E3": ("all", "游玩 Black Swan。"),
    "A4": (
        "mission",
        "通关任务 V LIBERTY 5 任务组 · 第 2 页 Lirulu · 任务 1 Messenger of Fate。",
    ),
    "B4": ("all", "用 8B 模式游玩。"),
    "C4": ("result", "BREAK 为 0，但 RATE 低于 96.00%。"),
    "D4": ("all", "SCORE 里有 3 个连续相同的数字，如 987771。"),
    "E4": ("all", "游玩 BPM 不高于 100 的曲目，见下方 BPM 说明。"),
    "A5": (
        "manual",
        "在其他游戏里游玩 DJMAX 原创曲并过关，发图后请管理员用 /bingo fix 点亮。",
    ),
    "B5": (
        "freestyle",
        "JUDGEMENT DETAILS 中 100% 到 1% 共 11 档，至少 9 档不为 0（BREAK 不算）。",
    ),
    "C5": ("all", "游玩 NB RANGER 系列曲目，见下方曲目表。"),
    "D5": ("ladder", "打完一场 Ladder Match，至少完成一轮。"),
    "E5": ("freestyle", "开 MAX RANDOM 游玩 SC 10 及以上谱面。"),
}
_COLLAB_PACKS = (
    "GROOVE COASTER",
    "GUILTY GEAR",
    "CYTUS",
    "DEEMO",
    "CHUNITHM",
    "GIRLS' FRONTLINE",
    "NEXON",
    "MUSE DASH",
    "EZ2ON",
    "MAPLESTORY",
    "FALCOM",
    "TEKKEN",
    "BLUE ARCHIVE",
    "ARCAEA",
    "O.N.G.E.K.I.",
    "DUNGEON & FIGHTER",
)
# Cells whose qualifying songs the sheet lists by name, with list titles and
# whether each song's credit is shown.
_LISTED_SONGS: tuple[tuple[str, str, Callable[[Song], bool], bool], ...] = (
    ("B2", "加长 / 完整版", lambda song: song.is_long_version, False),
    ("B3", "中国艺术家", lambda song: song.is_chinese_artist, True),
    ("C5", "NB RANGER 系列", lambda song: song.is_nb_ranger, False),
)

# Text as (text, names a Chinese artist) runs.
Runs = tuple[tuple[str, bool], ...]


@dataclass(frozen=True, slots=True)
class ListEntry:
    title: Runs
    # Empty when the list shows no credits.
    credit: Runs = ()


@dataclass(frozen=True, slots=True)
class SongList:
    """A reference list on the help sheet."""

    cell: str
    title: str
    # Shown beside the title, e.g. "8 首".
    count: str
    entries: tuple[ListEntry, ...]


def help_subtitle(ends_at: datetime | None) -> str:
    if ends_at is None:
        return ""
    if datetime.now(timezone.utc) >= ends_at:
        return "已截止"
    return f"截止 {_time(ends_at)}"


def help_overview(ends_at: datetime | None) -> list[tuple[str, str]]:
    """How to play, as short labelled facts."""
    facts = [
        ("提交", "发结算截图自动点亮，一图可亮多格。"),
        ("计分", "每格 1 分，每条连线另加 3 分。"),
        ("连线", "横 5、竖 5、斜 2，共 12 条。"),
        ("排名", "同分先比连线数，再比谁先达到。"),
        ("Open Match", "只算左侧自己的成绩。"),
        ("Ladder Match", "只认 RESULT 页，算左侧已打完的轮次。"),
        ("Mission", "只认 MISSION CLEAR 画面。"),
    ]
    if ends_at is not None:
        facts.append(("截止", f"{_full_time(ends_at)}。"))
    return facts


def help_song_lists(songs: SongIndex) -> list[SongList]:
    """The listed cells' songs, A to Z by title, and the collab DLCs."""
    lists: list[SongList] = []
    for cell, title, matches, credited in _LISTED_SONGS:
        listed = sorted(
            (song for song in songs.songs if matches(song)),
            key=lambda song: song.display_name.casefold(),
        )
        entries = tuple(
            ListEntry(
                _marked(song.display_name, song.chinese_artists if credited else ()),
                _marked(song.composer, song.chinese_artists) if credited else (),
            )
            for song in listed
        )
        lists.append(SongList(cell, title, f"{len(entries)} 首", entries))
    collab = sum(1 for song in songs.songs if song.is_collab)
    count = f"{len(_COLLAB_PACKS)} 个 DLC · 共 {collab} 首"
    packs = tuple(ListEntry(_marked(pack, ())) for pack in _COLLAB_PACKS)
    lists.append(SongList("E2", "外部联动 DLC", count, packs))
    return lists


def _marked(text: str, artists: Sequence[str]) -> Runs:
    """`text` split into runs, marking where it names one of `artists`, e.g.
    "Ice" in "Ice vs technoplanet" or "Kinoko" in "Shimmer (feat. Kinoko)"."""
    if not artists:
        return ((text, False),)
    names = sorted(artists, key=len, reverse=True)
    pattern = re.compile("|".join(map(re.escape, names)))
    runs: list[tuple[str, bool]] = []
    start = 0
    for match in pattern.finditer(text):
        if match.start() > start:
            runs.append((text[start : match.start()], False))
        runs.append((match.group(), True))
        start = match.end()
    if start < len(text):
        runs.append((text[start:], False))
    return tuple(runs)


def help_bpm_note(songs: SongIndex) -> str:
    fast = sum(1 for song in songs.songs if song.bpm_ge_200)
    slow = sum(1 for song in songs.songs if song.bpm_le_100)
    return (
        f"A2 共 {fast} 首，E4 共 {slow} 首，按游戏内实际 BPM 判断。"
        "变速曲 A2 看最高、E4 看最低 BPM。游戏按半速计的曲目，A2 看原曲 BPM"
        "（如 Marionette 272），E4 看半速后的值（如 WHY 84）。"
    )


def format_board_summary(standing: Standing | None, rank: int | None) -> str:
    """The board totals; admins have no rank, so theirs is left out."""
    lit, lines, score = (
        (0, 0, 0)
        if standing is None
        else (len(standing.lit), len(standing.lines), standing.score)
    )
    summary = f"已点亮 {lit}/25 · 连线 {lines} 条 · 总分 {score} 分"
    return summary if rank is None else f"{summary} · 第 {rank} 名"


def format_rank_number(rank: int | None) -> str:
    return "-" if rank is None else f"#{rank}"


def format_lit_fraction(lit: int) -> str:
    return f"{lit}/25"


def format_player_count(count: int) -> str:
    return f"共 {count} 人"


def format_updated(moment: datetime | None) -> str:
    return "" if moment is None else f"最近点亮 {_time(moment)}"


def format_line(line: tuple[str, ...]) -> str:
    if len({cell[1] for cell in line}) == 1:
        return f"第 {line[0][1]} 行"
    if len({cell[0] for cell in line}) == 1:
        return f"{line[0][0]} 列"
    return "主对角线" if line[0] == "A1" else "副对角线"


def format_cells(cells: Sequence[str]) -> str:
    return "、".join(f"{cell} {CELL_LABELS[cell]}" for cell in cells)


def format_lit(
    name: str,
    new_cells: Sequence[str],
    new_lines: int,
    standing: Standing,
    rank: int | None,
) -> str:
    parts = [f"{name} 点亮 {format_cells(new_cells)}"]
    if new_lines:
        parts.append(f"新连线 {new_lines} 条")
    parts.append(format_board_summary(standing, rank))
    return "；".join(parts)


def format_fixed(name: str, cell: str, *, revoke: bool) -> str:
    action = "撤销" if revoke else "点亮"
    return f"已为 {name} {action} {cell} {CELL_LABELS[cell]}"


def format_revoked(name: str, cells: Sequence[str]) -> str:
    if not cells:
        return f"已撤销 {name} 该消息的截图记录（未点亮格子）"
    return f"已撤销 {name} 的 {format_cells(cells)}"


def format_banned(name: str, *, off: bool) -> str:
    if off:
        return f"已恢复 {name} 的活动资格。"
    return f"已取消 {name} 的活动资格，棋盘与截图记录已清除。"


def format_record(record: LastScanRecord) -> str:
    header = f"最近一次识别（{_time(record.at)}）"
    if record.new_cells:
        header += f"，新点亮 {format_cells(record.new_cells)}"
    return "\n\n".join((header, *map(format_analysis, record.analyses)))


def format_check(
    analyses: Sequence[Analysis], committed: Sequence[str], *, ended: bool = False
) -> str:
    blocks = [format_analysis(analysis) for analysis in analyses]
    if not blocks:
        blocks.append(NO_READABLE_IMAGE)
    if committed:
        blocks.append(f"已点亮 {format_cells(committed)}")
    if ended:
        blocks.append(ENDED_NOTE)
    return "\n\n".join(blocks)


def format_analysis(analysis: Analysis) -> str:
    extraction = analysis.extraction
    if extraction is None:
        return f"识别失败：{analysis.rejection or MODEL_FAILED}"
    lines = [f"画面：{_SCREEN_NAMES[extraction.screen_type]}"]
    if extraction.screen_type == "not_djmax_result":
        return "\n".join(lines)
    lines.extend(_fields(extraction))
    if analysis.unresolved:
        lines.append(f"未匹配曲目：{'、'.join(analysis.unresolved)}")
    lines.append(
        "校验：通过"
        if analysis.rejection is None
        else f"校验：未通过（{analysis.rejection}）"
    )
    lines.append(f"命中：{format_cells(sorted(analysis.cells)) or '无'}")
    return "\n".join(lines)


def _fields(extraction: Extraction) -> list[str]:
    if extraction.screen_type == "mission_clear":
        group = extraction.mission_group or "-"
        return [f"任务：{extraction.mission_name or '-'}（{group}）"]
    if extraction.screen_type == "ladder_result":
        return [
            f"{item.round or '-'}：{item.song_title or '-'} "
            f"{item.mode or '-'} {item.difficulty or '-'} · {_value(item.left_score)}"
            for item in extraction.ladder_rounds or []
        ]
    song = " / ".join(
        part for part in (extraction.song_title, extraction.composer) if part
    )
    chart = " ".join(part for part in (extraction.mode, extraction.difficulty) if part)
    lines = [
        f"曲目：{song or '-'} · {chart or '-'}",
        f"分数 {_value(extraction.score)} · 准确率 {_value(extraction.rate)}% · "
        f"连击 {_value(extraction.best_combo)} · "
        f"BREAK {_value(extraction.break_count)}",
    ]
    if extraction.screen_type == "freestyle":
        judgments = " ".join(
            f"{key}:{value}" for key, value in (extraction.judgments or {}).items()
        )
        lines.append(f"判定：{judgments or '-'}")
        lines.append(
            f"效果器 {extraction.note_effector or '-'} · "
            f"速度 {_value(extraction.speed)}"
        )
    return lines


def _value(value: object) -> str:
    return "-" if value is None else str(value)


def _time(moment: datetime) -> str:
    return moment.astimezone(TIMEZONE).strftime("%m-%d %H:%M")


def _full_time(moment: datetime) -> str:
    return moment.astimezone(TIMEZONE).strftime("%Y-%m-%d %H:%M")
