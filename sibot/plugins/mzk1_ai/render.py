"""PNG cards for chat replies: white panels on a soft grey page."""

import io
from collections import Counter
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import formatting as fmt
from .models import (
    PROVIDERS,
    AccountHistory,
    AccountQuota,
    ClaudeResetGrant,
    CodexAccountResetCredits,
    ModelWindowQuota,
    PoolForecast,
    Provider,
    ProviderHistory,
    QuotaHistoryOverview,
    RankingEntry,
    RankingMetric,
    RankingResponse,
    RemainingSpan,
    ResetOverview,
    UsageKey,
    UsageModel,
    UsageProfile,
    WindowQuota,
)
from .quota import PLAN_CAPACITIES

_SCALE = 2
_SUPERSAMPLE = 4
_NARROW = 440
_WIDE = 480
_MARGIN = 14
_PAD = 16
_GAP = 12
_RADIUS = 10
_BG = "#F2F4F7"
_PANEL = "#FFFFFF"
_BORDER = "#E3E6EB"
_INK = "#1D2433"
_SOFT = "#475467"
_MUTED = "#667085"
_LINE = "#EAECF0"
_TRACK = "#EDEFF3"
_ACCENT = "#4364DF"
_LIGHT = "#A8BDF2"
_FILL = "#EBF0FD"
_AVATAR_BG = "#E7EDFD"
_WARN = "#B25417"
_WARN_BAR = "#EA8A18"
_ERROR = "#D73431"
_FONT_DIR = Path("/usr/share/fonts/maple")
_FONT_PATH = _FONT_DIR / "MapleMonoNormalNL-NF-CN-Regular.ttf"
_BOLD_FONT_PATH = _FONT_DIR / "MapleMonoNormalNL-NF-CN-Bold.ttf"


@cache
def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    path = _BOLD_FONT_PATH if bold else _FONT_PATH
    return ImageFont.truetype(str(path), size * _SCALE)


@dataclass(frozen=True, slots=True)
class _Text:
    text: str
    size: int = 13
    color: str = _INK
    bold: bool = False

    @property
    def font(self) -> ImageFont.FreeTypeFont:
        return _font(self.size, bold=self.bold)

    @property
    def width(self) -> float:
        return self.font.getlength(self.text) / _SCALE

    def fit(self, width: float, *, middle: bool = False) -> "_Text":
        """Shorten with an ellipsis at the end, or in the middle to keep both ends."""
        if self.width <= width:
            return self

        def cut(keep: int) -> str:
            if not middle:
                return self.text[:keep] + "…"
            head = (keep + 1) // 2
            return self.text[:head] + "…" + self.text[len(self.text) - keep + head :]

        low, high = 0, len(self.text)
        while low + 1 < high:
            mid = (low + high) // 2
            if self.font.getlength(cut(mid)) <= width * _SCALE:
                low = mid
            else:
                high = mid
        return replace(self, text=cut(low))


_Op = Callable[[Image.Image, ImageDraw.ImageDraw], None]


class _Canvas:
    """Queue drawing in logical pixels until the final page height is known.

    `left`/`right` bound the content inside a card; the page title and notes
    sit on the page itself, aligned with the card edges.
    """

    def __init__(
        self, title: str, generated_at: datetime, *, width: int, subtitle: str = ""
    ) -> None:
        self.width = width
        self.left = _MARGIN + _PAD
        self.right = width - _MARGIN - _PAD
        self.span = self.right - self.left
        self._ops: list[_Op] = []
        self.y = 16
        start, end = _MARGIN + 2, width - _MARGIN - 2
        timestamp = _Text(fmt.format_short_time(generated_at), 12, _MUTED)
        heading = _Text(title, 19, bold=True).fit(end - start - timestamp.width - 12)
        self.text(start, heading)
        self.text(end, timestamp, right=True, dy=heading.size - timestamp.size)
        self.y += 26
        if subtitle:
            self.text(start, _Text(subtitle, 12, _MUTED).fit(end - start))
            self.y += 18
        self.y += 6

    def text(
        self, x: float, item: _Text, *, right: bool = False, dy: float = 0
    ) -> None:
        position = (round(x * _SCALE), round((self.y + dy + item.size + 1) * _SCALE))
        anchor = "rs" if right else "ls"
        self._ops.append(
            lambda _, draw: draw.text(
                position, item.text, fill=item.color, font=item.font, anchor=anchor
            )
        )

    def row(self, left: _Text, right: _Text | None = None) -> None:
        size = max(left.size, right.size) if right else left.size
        space = self.span
        if right and right.text:
            self.text(self.right, right, right=True, dy=size - right.size)
            space -= right.width + 8
        self.text(self.left, left.fit(space), dy=size - left.size)
        self.y += size + 6

    def wrap(self, item: _Text) -> None:
        text = item.text
        while text:
            line = replace(item, text=text).fit(self.span)
            if line.text == text:
                self.row(line)
                break
            end = len(line.text) - 1
            split = text.rfind(" · ", 0, end + 1)
            if split < 1:
                split = text.rfind(" ", 0, end + 1)
            if split < 1:
                split = end
            self.row(replace(item, text=text[:split]))
            text = text[split:].removeprefix(" · ").lstrip()

    def rect(  # noqa: PLR0913
        self,
        x: float,
        dy: float,
        width: float,
        height: float,
        color: str,
        *,
        radius: float = 0,
        top: bool = False,
    ) -> None:
        """`radius` rounds every corner, or only the upper two with `top`."""
        left = round(x * _SCALE)
        upper = round((self.y + dy) * _SCALE)
        right = round((x + width) * _SCALE)
        if right <= left:
            return
        box = (left, upper, right - 1, upper + round(height * _SCALE) - 1)
        corners = (True, True, False, False) if top else None
        pixels = round(radius * _SCALE)
        self._ops.append(
            lambda _, draw: draw.rounded_rectangle(
                box, radius=pixels, fill=color, corners=corners
            )
        )

    def paste(self, x: float, source: Image.Image, *, dy: float = 0) -> None:
        position = (round(x * _SCALE), round((self.y + dy) * _SCALE))
        mask = source if source.mode == "RGBA" else None
        self._ops.append(lambda image, _: image.paste(source, position, mask))

    def rule(self, gap: int = 8) -> None:
        self.y += gap
        self.rect(self.left, 0, self.span, 1 / _SCALE, _LINE)
        self.y += gap

    def note(self, item: _Text) -> None:
        """One line on the page below the cards."""
        self.text(_MARGIN + 2, item.fit(self.width - 2 * _MARGIN - 4))
        self.y += item.size + 6 + _GAP

    @contextmanager
    def card(self) -> Generator[None]:
        """Put everything drawn inside the block on one white panel."""
        index = len(self._ops)
        top = self.y
        self.y += _PAD
        yield
        # Text rows already leave a few pixels below their glyphs.
        self.y += _PAD - 4
        box = (_MARGIN, top, self.width - _MARGIN, self.y)
        self._ops.insert(index, lambda image, _: _panel(image, box))
        self.y += _GAP

    def render(self) -> bytes:
        height = self.y - _GAP + _MARGIN
        size = (self.width * _SCALE, round(height * _SCALE))
        image = Image.new("RGB", size, _BG)
        draw = ImageDraw.Draw(image)
        for op in self._ops:
            op(image, draw)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


@cache
def _corner() -> Image.Image:
    """Anti-aliased top-left panel corner, border included, over the page colour."""
    size = _RADIUS * _SCALE * _SUPERSAMPLE
    border = _SCALE * _SUPERSAMPLE // 2
    image = Image.new("RGB", (size * 2, size * 2), _BG)
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, size * 2 - 1, size * 2 - 1), fill=_BORDER)
    draw.ellipse(
        (border, border, size * 2 - 1 - border, size * 2 - 1 - border), fill=_PANEL
    )
    return image.crop((0, 0, size, size)).resize(
        (_RADIUS * _SCALE, _RADIUS * _SCALE), Image.Resampling.LANCZOS
    )


def _panel(image: Image.Image, box: tuple[float, float, float, float]) -> None:
    left, top, right, bottom = (round(value * _SCALE) for value in box)
    border = _SCALE // 2
    draw = ImageDraw.Draw(image)
    draw.rectangle((left, top, right - 1, bottom - 1), fill=_BORDER)
    draw.rectangle(
        (left + border, top + border, right - 1 - border, bottom - 1 - border),
        fill=_PANEL,
    )
    corner = _corner()
    size = corner.width
    image.paste(corner, (left, top))
    flip = Image.Transpose
    image.paste(corner.transpose(flip.FLIP_LEFT_RIGHT), (right - size, top))
    image.paste(corner.transpose(flip.FLIP_TOP_BOTTOM), (left, bottom - size))
    image.paste(corner.transpose(flip.ROTATE_180), (right - size, bottom - size))


_SEGMENT_MIN = 3


def _pill(
    width: float, height: float, parts: Sequence[tuple[str, float]]
) -> Image.Image:
    """A rounded bar filled left to right by (colour, share of the width) parts."""
    size = (max(1, round(width * _SCALE)), round(height * _SCALE))
    bar = Image.new("RGB", size, _TRACK)
    draw = ImageDraw.Draw(bar)
    edge = 0.0
    for color, share in parts:
        start = round(edge)
        edge += share * size[0]
        end = min(size[0], round(edge))
        if end > start:
            draw.rectangle((start, 0, end - 1, size[1] - 1), fill=color)
            if start and end - start >= _SEGMENT_MIN:
                draw.line((start, 0, start, size[1]), fill=_PANEL)
    big = (size[0] * _SUPERSAMPLE, size[1] * _SUPERSAMPLE)
    mask = Image.new("L", big)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, big[0] - 1, big[1] - 1), radius=big[1] // 2, fill=255
    )
    bar.putalpha(mask.resize(size, Image.Resampling.LANCZOS))
    return bar


def _figures(
    canvas: _Canvas, figures: Sequence[tuple[str, str]], *, size: int = 22
) -> None:
    slot = canvas.span / len(figures)
    items = [
        _Text(value, size, _ACCENT if not i else _INK, bold=True)
        for i, (_, value) in enumerate(figures)
    ]
    size = min(size, int(size * (slot - 6) / max(item.width for item in items)))
    for index, ((label, _), item) in enumerate(zip(figures, items, strict=True)):
        x = canvas.left + slot * index
        canvas.text(x, _Text(label, 12, _MUTED))
        canvas.text(x, replace(item, size=size), dy=18)
    canvas.y += size + 25


# ---------------------------------------------------------------- quota

_LOW = 20
_FULL = 100


def render_quota(
    accounts: Sequence[AccountQuota],
    forecasts: Mapping[Provider, PoolForecast],
    window_activity: Mapping[str, bool | None],
    generated_at: datetime,
) -> bytes:
    canvas = _Canvas(fmt.QUOTA_TITLE, generated_at, width=_NARROW)
    if not accounts:
        with canvas.card():
            canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
    for provider in PROVIDERS:
        group = [account for account in accounts if account.provider == provider]
        if group:
            with canvas.card():
                _quota_card(
                    canvas, provider, group, forecasts.get(provider), window_activity
                )
    return canvas.render()


def _quota_card(
    canvas: _Canvas,
    provider: Provider,
    accounts: Sequence[AccountQuota],
    forecast: PoolForecast | None,
    window_activity: Mapping[str, bool | None],
) -> None:
    unit = (
        fmt.format_unit(forecast.unit_plan) if forecast and forecast.unit_plan else ""
    )
    canvas.row(
        _Text(fmt.PROVIDER_LABELS[provider], 16, bold=True), _Text(unit, 12, _MUTED)
    )
    if forecast:
        _forecast(canvas, forecast)
    windows = [
        _windows(account, window_active=window_activity.get(account.credential_id))
        for account in accounts
    ]
    # Labels hug their bars, so each provider only reserves what it uses.
    label_width = min(
        _LABEL_MAX,
        max(
            (_Text(label, 12).width for rows in windows for label, _, _ in rows),
            default=0,
        ),
    )
    if label_width:
        canvas.rule(8)
        percent_right = canvas.right - _RESET_WIDTH
        canvas.text(percent_right, _Text(fmt.QUOTA_REMAINING, 11, _MUTED), right=True)
        canvas.text(canvas.right, _Text(fmt.QUOTA_RESET, 11, _MUTED), right=True)
        canvas.y += 20
    for index, (account, rows) in enumerate(zip(accounts, windows, strict=True)):
        if index or not label_width:
            canvas.rule(8)
        _account(canvas, account, rows, label_width)


def _forecast(canvas: _Canvas, forecast: PoolForecast) -> None:
    points = forecast.available_points
    label = fmt.AVAILABLE
    if points is None:
        points = forecast.remaining_points
        label = fmt.POOL_REMAINING
    verdict = _Text(fmt.forecast_result(forecast), 13, _INK, bold=True)
    if forecast.problem:
        verdict = replace(verdict, color=_MUTED)
    elif forecast.scenario and forecast.scenario.reaches_reset is False:
        verdict = replace(verdict, color=_ERROR)
    elif forecast.scenario and forecast.scenario.reaches_reset:
        verdict = replace(verdict, color=_ACCENT)
    if points is not None:
        canvas.y += 4
        number = _Text(
            fmt.format_percent(points), 26, _ACCENT if points else _ERROR, bold=True
        )
        caption = _Text(label, 13, _SOFT, bold=True)
        canvas.text(canvas.left, number)
        canvas.text(canvas.left + number.width + 6, caption, dy=13)
        used = number.width + caption.width + 18
        if verdict.text and used + verdict.width <= canvas.span:
            canvas.text(canvas.right, verdict, right=True, dy=13)
            verdict = replace(verdict, text="")
        canvas.y += 36
    canvas.wrap(verdict)
    canvas.wrap(_Text(fmt.pool_balance(forecast), 12, _SOFT))
    canvas.wrap(_Text(fmt.forecast_details(forecast), 12, _SOFT))
    canvas.wrap(_Text(fmt.forecast_source(forecast), 11, _MUTED))


_Window = tuple[str, WindowQuota | ModelWindowQuota, bool]


def _windows(account: AccountQuota, *, window_active: bool | None) -> list[_Window]:
    """Label, window and whether its reset time means anything, in display order."""
    rows: list[_Window] = []
    if account.five_hour:
        rows.append((fmt.FIVE_HOUR, account.five_hour, True))
    if weekly := account.weekly:
        # A full, idle weekly window has a rolling reset timestamp.
        active = (
            weekly.exhausted
            or weekly.remaining_percent < _FULL
            or window_active is True
        )
        rows.append((fmt.WEEKLY, weekly, active))
    rows.extend(
        (fmt.model_weekly(model.label), model, True)
        for model in account.models
        if model.scoped
    )
    return rows


def _account(
    canvas: _Canvas,
    account: AccountQuota,
    windows: Sequence[_Window],
    label_width: float,
) -> None:
    note = None
    until = account.subscription_active_until
    if status := fmt.account_status(account):
        note = _Text(status, 12, _MUTED if account.status == "unstarted" else _ERROR)
    elif account.weekly and until is not None and until <= account.weekly.reset_at:
        note = _Text(fmt.subscription_expiry(until), 12, _WARN)
    plan = _Text(account.plan or "", 11, _MUTED).fit(72)
    space = canvas.span - (note.width + 12 if note else 0)
    name = _Text(account.display_name, 13, bold=True).fit(
        space - (plan.width + 8 if plan.text else 0)
    )
    canvas.text(canvas.left, name)
    canvas.text(canvas.left + name.width + 8, plan, dy=2)
    if note:
        canvas.text(canvas.right, note, right=True, dy=1)
    canvas.y += 21
    for label, window, show_reset in windows:
        _window(canvas, label, window, label_width, show_reset=show_reset)
    canvas.wrap(_Text(fmt.account_details(account), 11, _MUTED))


_LABEL_MAX = 72
_RESET_WIDTH = 88
_PERCENT_WIDTH = 40


def _window(
    canvas: _Canvas,
    label: str,
    window: WindowQuota | ModelWindowQuota,
    label_width: float,
    *,
    show_reset: bool,
) -> None:
    exhausted = isinstance(window, WindowQuota) and window.exhausted
    remaining = 0.0 if exhausted else max(0.0, min(window.remaining_percent, _FULL))
    color = _ERROR if not remaining else _WARN_BAR if remaining <= _LOW else _ACCENT
    canvas.text(
        canvas.left + label_width,
        _Text(label, 12, _MUTED).fit(label_width),
        right=True,
    )
    percent_right = canvas.right - _RESET_WIDTH
    start = canvas.left + label_width + 10
    width = percent_right - _PERCENT_WIDTH - start
    canvas.paste(start, _pill(width, 6, [(color, remaining / _FULL)]), dy=6)
    percent = _Text(fmt.format_percent(remaining), 13, _INK)
    if remaining <= _LOW:
        percent = replace(percent, color=_ERROR if not remaining else _WARN, bold=True)
    canvas.text(percent_right, percent, right=True)
    if show_reset and window.reset_at is not None:
        canvas.text(
            canvas.right,
            _Text(fmt.format_short_time(window.reset_at), 11, _MUTED),
            dy=2,
            right=True,
        )
    canvas.y += 21


# ---------------------------------------------------------------- time series

_CHART_HEIGHT = 56
_TICKS = 7
_SPARK_HEIGHT = 28
_WEEK = 7


def _columns(
    canvas: _Canvas, values: Sequence[float], labels: Sequence[str], *, history: bool
) -> None:
    count = len(values)
    slot = canvas.span / count
    peak = max(values)
    show_values = history and count <= _TICKS
    if show_values:
        canvas.y += 17
    canvas.rect(canvas.left, _CHART_HEIGHT, canvas.span, 1 / _SCALE, _BORDER)
    for index, value in enumerate(values):
        center = canvas.left + (index + 0.5) * slot
        height = max(1, round(_CHART_HEIGHT * value / peak)) if value > 0 else 0
        if height:
            width = min(28, max(0.5, slot * 0.62))
            color = _LIGHT if history and index == count - 1 else _ACCENT
            canvas.rect(
                center - width / 2,
                _CHART_HEIGHT - height,
                width,
                height,
                color,
                radius=min(3, width / 3, height),
                top=True,
            )
        if show_values:
            item = _Text(fmt.format_percent(value), 11, _SOFT)
            canvas.text(center - item.width / 2, item, dy=_CHART_HEIGHT - height - 17)
    canvas.y += _CHART_HEIGHT + 5
    ticks = min(count, _TICKS)
    for i in range(ticks):
        index = round(i * (count - 1) / max(1, ticks - 1))
        label = _Text(labels[index], 11, _MUTED)
        x = canvas.left + (index + 0.5) * slot - label.width / 2
        canvas.text(max(canvas.left, min(x, canvas.right - label.width)), label)
    canvas.y += 17


def render_quota_history(overview: QuotaHistoryOverview) -> bytes:
    canvas = _Canvas(
        fmt.format_history_title(overview.days), overview.generated_at, width=_WIDE
    )
    if not overview.providers:
        with canvas.card():
            canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
        return canvas.render()
    labels = [
        fmt.format_history_day(
            (overview.start + timedelta(days=i)).date(), today=i == overview.days - 1
        )
        for i in range(overview.days)
    ]
    for provider in overview.providers:
        with canvas.card():
            _history_card(canvas, overview, provider, labels)
    canvas.note(_Text(fmt.QUOTA_HISTORY_NOTE, 11, _MUTED))
    return canvas.render()


def _history_card(
    canvas: _Canvas,
    overview: QuotaHistoryOverview,
    provider: ProviderHistory,
    labels: Sequence[str],
) -> None:
    title = fmt.PROVIDER_LABELS[provider.provider]
    canvas.row(
        _Text(title, 16, bold=True),
        _Text(fmt.format_unit(provider.unit_plan), 12, _MUTED),
    )
    if any(
        a.spans is not None and a.plan in PLAN_CAPACITIES[provider.provider]
        for a in provider.accounts
    ):
        points = provider.daily_points
        total = sum(points)
        peak = max(points)
        peak_label = fmt.HISTORY_PEAK
        if peak:
            peak_label += f" {labels[points.index(peak)]}"
        canvas.y += 6
        _figures(
            canvas,
            [
                (fmt.HISTORY_TOTAL, fmt.format_percent(total)),
                (fmt.DAILY_AVERAGE, fmt.format_percent(total / overview.days)),
                (peak_label, fmt.format_percent(peak)),
            ],
            size=18,
        )
        canvas.y += 4
        _columns(canvas, points, labels, history=True)
    if note := fmt.history_exclusion(provider):
        canvas.wrap(_Text(note, 11, _WARN))
    for account in provider.accounts:
        canvas.rule(8)
        _history_account(canvas, overview, account)


def _history_account(
    canvas: _Canvas, overview: QuotaHistoryOverview, account: AccountHistory
) -> None:
    tag = None
    if account.spans is None:
        status = _Text(fmt.QUERY_FAILED, 12, _ERROR)
    elif not account.spans:
        status = _Text(fmt.NO_OBSERVATIONS, 12, _MUTED)
    else:
        status = _Text(fmt.format_history_used(account.used_percent), 12)
        if account.exhausted:
            tag = _Text(fmt.HISTORY_EXHAUSTED, 11, _WARN)
    status_width = status.width + (tag.width + 8 if tag else 0)
    plan = _Text(account.plan or "", 11, _MUTED).fit(72)
    name = _Text(account.display_name, 13, bold=True).fit(
        canvas.span - plan.width - status_width - 20
    )
    canvas.text(canvas.left, name)
    canvas.text(canvas.left + name.width + 8, plan, dy=2)
    canvas.text(canvas.right, status, right=True, dy=1)
    if tag:
        canvas.text(canvas.right - status.width - 8, tag, right=True, dy=2)
    canvas.y += 20
    if account.spans:
        canvas.paste(canvas.left, _sparkline(overview, account.spans, canvas.span))
        canvas.y += _SPARK_HEIGHT + 2


def _sparkline(
    overview: QuotaHistoryOverview, spans: Sequence[RemainingSpan], span: int
) -> Image.Image:
    scale = 2 * _SCALE
    width, height = span * scale, _SPARK_HEIGHT * scale
    image = Image.new("RGB", (width, height), _PANEL)
    draw = ImageDraw.Draw(image)
    pixels_per_second = width / (overview.days * 86400)
    steps: list[tuple[RemainingSpan, int, int, int]] = []
    for item in spans:
        left = round((item.start - overview.start).total_seconds() * pixels_per_second)
        right = round((item.end - overview.start).total_seconds() * pixels_per_second)
        y = round(
            (1 - item.remaining_percent / _FULL) * (height - 3 * scale) + 1.5 * scale
        )
        draw.rectangle((left, y, right, height), fill=_FILL)
        steps.append((item, left, right, y))
    # Long ranges mark whole weeks back from today instead of every midnight.
    step = 1 if overview.days <= _TICKS else _WEEK
    for i in range(1, overview.days):
        if (overview.days - i) % step == 0:
            x = round(width * i / overview.days)
            draw.line((x, 0, x, height), fill=_LINE, width=scale // 2)
    previous: RemainingSpan | None = None
    previous_y = 0
    for item, left, right, y in steps:
        if previous and previous.end == item.start:
            draw.line((left, previous_y, left, y), fill=_ACCENT, width=scale)
        color = _ERROR if item.remaining_percent == 0 else _ACCENT
        draw.line((left, y, right, y), fill=color, width=scale * 3 // 2)
        previous, previous_y = item, y
    return image.resize(
        (span * _SCALE, _SPARK_HEIGHT * _SCALE), Image.Resampling.LANCZOS
    )


# ---------------------------------------------------------------- ranking

_AVATAR = 32
_LEGEND_AVATAR = 14
_MODEL_LIMIT = 8
_USER_LIMIT = 9
_DONUT = 112
_DONUT_HOLE = 0.6
_BAR_HEIGHT = 7
_LEGEND_LINE = 22
_USER_DEEP = "#293A9C"
_USER_LIGHT = "#C4D4F6"
# Brand-like hue per vendor, three OKLCH stops each in usage order: primary,
# lighter, deeper; the deeper stop keeps its hue rather than turning black.
_VENDOR_RAMPS = (
    (("gpt", "codex", "chatgpt", "openai"), ("#25966A", "#7ECDB0", "#16644A")),
    (("claude", "anthropic"), ("#DC6E41", "#EEB28E", "#A0422D")),
    (("gemini", "gemma", "google"), ("#3285EC", "#80C3F2", "#2855AD")),
    (("deepseek",), ("#4841C7", "#8C87E8", "#33278D")),
    (("glm", "zhipu"), ("#13A5B2", "#8DD2D6", "#06707E")),
    (("qwen",), ("#9450CE", "#C39AE2", "#623197")),
    (("kimi", "moonshot"), ("#CF3869", "#E796AA", "#8F204C")),
    (("grok", "xai"), ("#4B5361", "#868C99", "#2B3342")),
    (("mimo", "xiaomi"), ("#E49921", "#EDC980", "#A76618")),
    (("muse",), ("#7AAE34", "#B9D888", "#4A7B23")),
)
# Primaries ordered so neighbouring segments differ in hue and lightness.
_CATEGORICAL = tuple(_VENDOR_RAMPS[i][1][0] for i in (1, 2, 0, 5, 8, 3, 4, 6, 9, 7))
_UNKNOWN_RAMP = ("#8E7C6F", "#B9AB9E", "#665448")
_OTHER = "#D0D5DD"
_CACHE_PPM = 1_000_000
_TOP_RANKS = 3


def _avatar(image: Image.Image | None, login: str, size: int) -> Image.Image:
    pixels = size * _SCALE
    if image is None:
        image = Image.new("RGBA", (pixels, pixels), _AVATAR_BG)
        ImageDraw.Draw(image).text(
            (pixels / 2, pixels / 2),
            (login[:1] or "?").upper(),
            font=_font(max(7, round(size * 0.46)), bold=True),
            fill=_ACCENT,
            anchor="mm",
        )
    else:
        image = image.convert("RGBA").resize((pixels, pixels), Image.Resampling.LANCZOS)
        image = Image.alpha_composite(Image.new("RGBA", image.size, _PANEL), image)
    big = pixels * _SUPERSAMPLE
    mask = Image.new("L", (big, big))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, big - 1, big - 1), radius=big // 4, fill=255
    )
    image.putalpha(mask.resize(image.size, Image.Resampling.LANCZOS))
    return image


def render_ranking(
    ranking: RankingResponse, avatars: Sequence[Image.Image | None]
) -> bytes:
    metric = ranking.metric
    entries = ranking.entries
    cache_rate = metric == "cache"
    total = 0 if cache_rate else sum(entry.value for entry in entries)
    scope = [fmt.format_range(ranking.period, ranking.start_date, ranking.end_date)]
    if ranking.matcher:
        scope.append(ranking.matcher)
    if total <= 0:
        scope.append(fmt.format_user_count(len(entries)))
    canvas = _Canvas(
        fmt.RANKING_TITLES[metric],
        ranking.generated_at,
        width=_WIDE,
        subtitle=" · ".join(scope),
    )
    models: Counter[str] = Counter()
    for entry in entries:
        for model in entry.models:
            models[model.model] += model.value
    models = +models
    colors = _model_colors(models)
    if total > 0:
        with canvas.card():
            _user_share(canvas, ranking, avatars, total)
    if models:
        with canvas.card():
            title = fmt.CACHE_MODELS_TITLE if cache_rate else fmt.MODEL_SHARE_TITLE
            _model_share(canvas, title, models, colors)
    with canvas.card():
        for index, (entry, avatar) in enumerate(zip(entries, avatars, strict=True)):
            if index:
                canvas.y += 14
            _rank_row(canvas, entry, avatar, colors, metric=metric, total=total)
        canvas.y += 4
    return canvas.render()


def _user_share(
    canvas: _Canvas,
    ranking: RankingResponse,
    avatars: Sequence[Image.Image | None],
    total: int,
) -> None:
    """A donut of each user's share of the total, largest users first."""
    entries = ranking.entries
    canvas.text(canvas.left, _Text(fmt.USER_SHARE_TITLE, 13, bold=True))
    summary = _Text(fmt.rank_total(ranking.metric, total), 13, _ACCENT, bold=True)
    canvas.text(canvas.right, summary, right=True)
    canvas.y += 30
    shown = list(zip(entries, avatars, strict=True))
    rest: list[RankingEntry] = []
    if len(shown) > _USER_LIMIT + 1:
        rest = [entry for entry, _ in shown[_USER_LIMIT:]]
        shown = shown[:_USER_LIMIT]
    last = max(1, len(shown) - 1)
    items: list[tuple[str, Image.Image | None, str, int]] = [
        (
            _mix(_USER_DEEP, _USER_LIGHT, index / last),
            _avatar(avatar, entry.user.github_login, _LEGEND_AVATAR),
            entry.user.github_login,
            entry.value,
        )
        for index, (entry, avatar) in enumerate(shown)
    ]
    if rest:
        rest_value = sum(entry.value for entry in rest)
        items.append((_OTHER, None, fmt.format_other_users(len(rest)), rest_value))
    canvas.paste(canvas.left, _donut([(color, value) for color, _, _, value in items]))
    count = _Text(fmt.format_user_count(len(entries)), 13, bold=True)
    canvas.text(canvas.left + (_DONUT - count.width) / 2, count, dy=_DONUT / 2 - 9)
    top = canvas.y
    left = canvas.left + _DONUT + 22
    gap = 18
    width = (canvas.right - left - gap) / 2
    rows = -(-len(items) // 2)
    canvas.y += max(0, (_DONUT - rows * _LEGEND_LINE) // 2)
    for index, (color, avatar, label, value) in enumerate(items):
        x = left + index // rows * (width + gap)
        dy = index % rows * _LEGEND_LINE
        canvas.rect(x, dy + 6, 8, 8, color, radius=2)
        name_x = x + 14
        if avatar is not None:
            canvas.paste(name_x, avatar, dy=dy + 3)
            name_x += _LEGEND_AVATAR + 5
        share = _Text(fmt.format_share(value / total), 11, _MUTED)
        canvas.text(x + width, share, right=True, dy=dy + 2)
        name = _Text(label, 11).fit(x + width - share.width - 6 - name_x)
        canvas.text(name_x, name, dy=dy + 2)
    canvas.y = top + max(_DONUT, rows * _LEGEND_LINE) + 4


def _mix(start: str, end: str, amount: float) -> str:
    channels = (
        round(
            int(start[i : i + 2], 16) * (1 - amount) + int(end[i : i + 2], 16) * amount
        )
        for i in (1, 3, 5)
    )
    return "#" + "".join(f"{channel:02X}" for channel in channels)


def _donut(slices: Sequence[tuple[str, int]]) -> Image.Image:
    """Anti-aliased donut starting at 12 o'clock."""
    size = _DONUT * _SCALE * _SUPERSAMPLE
    image = Image.new("RGB", (size, size), _PANEL)
    draw = ImageDraw.Draw(image)
    total = sum(value for _, value in slices)
    start = cumulative = 0.0
    for color, value in slices:
        cumulative += value
        end = 360 * cumulative / total
        if end > start:
            draw.pieslice(
                (0, 0, size - 1, size - 1),
                start - 90,
                end - 90,
                fill=color,
                outline=_PANEL if len(slices) > 1 else None,
                width=_SCALE * _SUPERSAMPLE,
            )
        start = end
    hole = round(size * (1 - _DONUT_HOLE) / 2)
    draw.ellipse((hole, hole, size - 1 - hole, size - 1 - hole), fill=_PANEL)
    pixels = _DONUT * _SCALE
    return image.resize((pixels, pixels), Image.Resampling.LANCZOS)


def _model_share(
    canvas: _Canvas, title: str, models: Counter[str], colors: Mapping[str, str]
) -> None:
    canvas.row(_Text(title, 13, bold=True))
    canvas.y += 2
    grand = models.total()
    items = [(name, color, models[name]) for name, color in colors.items()]
    other = grand - sum(value for _, _, value in items)
    if other:
        items.append((fmt.OTHER_MODELS_LABEL, _OTHER, other))
    parts = [(color, value / grand) for _, color, value in items]
    canvas.paste(canvas.left, _pill(canvas.span, 10, parts))
    canvas.y += 22
    gap = 16
    # Three columns when every name fits whole; long names get two wider ones.
    columns = 3
    width = (canvas.span - 2 * gap) / 3
    if any(_Text(name, 11).width > width - 50 for name, _, _ in items):
        columns = 2
        width = (canvas.span - gap) / 2
    rows = -(-len(items) // columns)
    for index, (name, color, value) in enumerate(items):
        x = canvas.left + index // rows * (width + gap)
        dy = index % rows * 20
        canvas.rect(x, dy + 5, 8, 8, color, radius=2)
        share = _Text(fmt.format_share(value / grand), 11, _MUTED)
        canvas.text(x + width, share, right=True, dy=dy + 1)
        label = _Text(name, 11).fit(width - 14 - share.width - 6, middle=True)
        canvas.text(x + 14, label, dy=dy + 1)
    canvas.y += rows * 20


def _rank_row(  # noqa: PLR0913
    canvas: _Canvas,
    entry: RankingEntry,
    avatar: Image.Image | None,
    colors: Mapping[str, str],
    *,
    metric: RankingMetric,
    total: int,
) -> None:
    login = entry.user.github_login
    name = entry.user.github_name.strip()
    top = entry.rank <= _TOP_RANKS
    rank = _Text(str(entry.rank), 15 if top else 13, _INK if top else _MUTED, bold=top)
    canvas.text(canvas.left + 18, rank, right=True, dy=6 if top else 7)
    canvas.paste(canvas.left + 26, _avatar(avatar, login, _AVATAR))
    x = canvas.left + 26 + _AVATAR + 10
    amount = _Text(fmt.format_ranking_value(metric, entry.value), 14, bold=top)
    canvas.text(canvas.right, amount, right=True)
    login_text = _Text(login, 13, bold=True).fit(canvas.right - x - amount.width - 10)
    canvas.text(x, login_text, dy=1)
    share = _Text(fmt.format_share(entry.value / total) if total else "", 11, _MUTED)
    if share.text:
        canvas.text(canvas.right, share, right=True, dy=19)
    if name and name != login:
        detail = _Text(name, 11, _MUTED).fit(canvas.right - x - share.width - 10)
        canvas.text(x, detail, dy=19)
    canvas.y += 38
    if metric == "cache":
        parts = [(_ACCENT, min(1.0, entry.value / _CACHE_PPM))]
    else:
        values = {model.model: model.value for model in entry.models}
        mixed = sum(values.values())
        parts = [
            (color, values[model] / mixed)
            for model, color in colors.items()
            if values.get(model)
        ]
        other = mixed - sum(values.get(model, 0) for model in colors)
        if other:
            parts.append((_OTHER, other / mixed))
    canvas.paste(x, _pill(canvas.right - x, _BAR_HEIGHT, parts))
    canvas.y += _BAR_HEIGHT


def _model_colors(totals: Mapping[str, int]) -> dict[str, str]:
    families: dict[tuple[str, ...], list[str]] = {}
    shown = 0
    ranked = sorted(totals, key=lambda key: (-totals[key], key))
    for name in ranked:
        vendor, _, model = name.lower().rpartition("/")
        ramp = next(
            (
                colors
                for prefixes, colors in _VENDOR_RAMPS
                if model.startswith(prefixes) or vendor in prefixes
            ),
            _UNKNOWN_RAMP,
        )
        siblings = families.setdefault(ramp, [])
        if len(siblings) < len(ramp):
            siblings.append(name)
            shown += 1
            if shown == _MODEL_LIMIT:
                break
    if len(families) == 1 and len(ranked) > shown:
        primary = next(iter(families))[0]
        palette = [primary, *(color for color in _CATEGORICAL if color != primary)]
        return dict(zip(ranked[:_MODEL_LIMIT], palette, strict=False))
    return {
        name: ramp[index]
        for ramp, names in families.items()
        for index, name in enumerate(names)
    }


# ---------------------------------------------------------------- usage

_USAGE_AVATAR = 36
_NAME_MIN = 72


def render_usage(profile: UsageProfile, avatar: Image.Image | None) -> bytes:
    login = profile.user.github_login
    canvas = _Canvas(
        fmt.USAGE_TITLE,
        profile.generated_at,
        width=_WIDE,
        subtitle=fmt.format_range(profile.period, profile.start_date, profile.end_date),
    )
    with canvas.card():
        canvas.paste(canvas.left, _avatar(avatar, login, _USAGE_AVATAR))
        x = canvas.left + _USAGE_AVATAR + 12
        handle = _Text(login, 15, bold=True).fit(canvas.right - x)
        canvas.text(x, handle, dy=-1)
        name = profile.user.github_name.strip()
        rest = canvas.right - x - handle.width - 8
        # A display name squeezed into a few letters says nothing; drop it.
        if name and name != login and rest >= _NAME_MIN:
            canvas.text(x + handle.width + 8, _Text(name, 12, _MUTED).fit(rest), dy=2)
        ranks = _Text(fmt.format_usage_ranks(profile.ranks), 11, _SOFT)
        canvas.text(x, ranks.fit(canvas.right - x), dy=21)
        canvas.y += _USAGE_AVATAR + 4
    totals = profile.totals
    with canvas.card():
        _figures(
            canvas,
            [
                (fmt.TOKEN, fmt.format_tokens(totals.total_tokens)),
                (fmt.COST, fmt.format_cost(totals.cost_usd)),
                (fmt.REQUESTS, f"{totals.requests:,}"),
            ],
        )
        if profile.end_date != profile.start_date:
            canvas.wrap(_Text(fmt.usage_average(profile), 11, _MUTED))
        canvas.rule(8)
        gap = 28
        width = (canvas.span - gap) / 2
        stats = fmt.format_usage_stats(totals)
        for index, (label, value) in enumerate(stats):
            x = canvas.left + index % 2 * (width + gap)
            canvas.text(x, _Text(label, 12, _MUTED))
            canvas.text(x + width, _Text(value, 13), right=True)
            if index % 2 or index == len(stats) - 1:
                canvas.y += 22
    if profile.series.buckets:
        with canvas.card():
            buckets = profile.series.buckets
            unit = profile.series.unit
            peak = max(buckets, key=lambda b: b.total_tokens)
            subtitle = fmt.usage_peak(peak.start, unit, peak.total_tokens)
            canvas.row(
                _Text(fmt.USAGE_TREND_TITLE, 14, bold=True),
                _Text(subtitle, 11, _MUTED),
            )
            canvas.y += 8
            _columns(
                canvas,
                [b.total_tokens for b in buckets],
                [fmt.format_bucket_label(b.start, unit) for b in buckets],
                history=False,
            )
    if profile.models:
        models = sorted(profile.models, key=lambda model: -model.total_tokens)
        with canvas.card():
            _usage_table(canvas, fmt.USAGE_MODELS, models)
    if profile.keys:
        with canvas.card():
            _usage_table(canvas, fmt.USAGE_KEYS_TITLE, profile.keys)
    return canvas.render()


def _usage_table(
    canvas: _Canvas, title: str, rows: Sequence[UsageKey | UsageModel]
) -> None:
    amounts = [
        (
            fmt.format_tokens(row.total_tokens),
            fmt.format_cost(row.cost_usd),
            f"{row.requests:,}",
        )
        for row in rows
    ]
    widths = [
        max(40, _Text(max(column, key=len), 12).width) + 12
        for column in zip(*amounts, strict=True)
    ]
    right = canvas.right
    columns = (right - widths[1] - widths[2], right - widths[2], right)
    name_width = canvas.span - sum(widths)
    canvas.text(canvas.left, _Text(title, 14, bold=True))
    for x, label in zip(columns, (fmt.TOKEN, fmt.COST, fmt.REQUESTS), strict=True):
        canvas.text(x, _Text(label, 11, _MUTED), right=True, dy=3)
    canvas.y += 18
    canvas.rule(8)
    for row, values in zip(rows, amounts, strict=True):
        if isinstance(row, UsageKey):
            name = row.label
            suffix = fmt.key_suffix(row.suffix, revoked=row.revoked)
            color = _MUTED if row.revoked else _INK
        else:
            name = row.model
            suffix = ""
            color = _INK
        item = _Text(name, 12, color)
        if suffix:
            tail = _Text(suffix, 11, _MUTED)
            item = item.fit(name_width - tail.width - 6)
            canvas.text(canvas.left + item.width + 6, tail, dy=1)
        canvas.text(canvas.left, item.fit(name_width, middle=True))
        for x, value in zip(columns, values, strict=True):
            canvas.text(x, _Text(value, 12, color), right=True)
        canvas.y += 22


# ---------------------------------------------------------------- reset


def render_reset_credits(overview: ResetOverview, generated_at: datetime) -> bytes:
    canvas = _Canvas(fmt.RESET_TITLE, generated_at, width=_NARROW)
    if overview.codex == () and overview.claude == ():
        with canvas.card():
            canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
    if overview.codex != ():
        with canvas.card():
            canvas.row(_Text(fmt.PROVIDER_LABELS["codex"], 16, bold=True))
            if overview.codex is None:
                canvas.row(_Text(fmt.QUERY_FAILED, color=_ERROR))
            else:
                for account in sorted(overview.codex, key=_credit_order):
                    _credits(canvas, account)
    if overview.claude != ():
        with canvas.card():
            canvas.row(_Text(fmt.PROVIDER_LABELS["claude"], 16, bold=True))
            if overview.claude is None:
                canvas.row(_Text(fmt.QUERY_FAILED, color=_ERROR))
            else:
                _grants(canvas, overview.claude, generated_at)
    return canvas.render()


def _credit_order(account: CodexAccountResetCredits) -> tuple[bool, float]:
    response = account.response
    if response is None or response.available_count == 0:
        return True, float("inf")
    expiry = min(
        (
            credit.expires_at.timestamp()
            for credit in response.credits
            if credit.status == "available" and credit.expires_at
        ),
        default=float("inf"),
    )
    return False, expiry


def _credits(canvas: _Canvas, account: CodexAccountResetCredits) -> None:
    canvas.rule(8)
    status, details = fmt.reset_credit_lines(account)
    color = _ERROR if account.response is None else _MUTED
    if account.response and account.response.available_count:
        color = _ACCENT
    canvas.row(
        _Text(account.display_name, 13, bold=True),
        _Text(status, 13, color, bold=True),
    )
    for detail in details:
        canvas.row(_Text(detail, 12, _MUTED))


def _grants(canvas: _Canvas, accounts: Sequence[AccountQuota], now: datetime) -> None:
    groups: dict[str, list[tuple[str, ClaudeResetGrant]]] = {}
    missing = 0
    for account in accounts:
        if account.claude_reset_grants is None:
            missing += 1
            continue
        for grant in account.claude_reset_grants:
            groups.setdefault(grant.grant_id, []).append((account.display_name, grant))
    if missing == len(accounts):
        canvas.row(_Text(fmt.NO_RESET_DATA, color=_MUTED))
        return
    if not groups:
        canvas.row(_Text(fmt.NO_RESET_GRANTS, color=_MUTED))

    def order(holders: list[tuple[str, ClaudeResetGrant]]) -> tuple[bool, float]:
        end = holders[0][1].ends_at
        return end is not None and end <= now, end.timestamp() if end else float("inf")

    for holders in sorted(groups.values(), key=order):
        canvas.rule(8)
        grant = holders[0][1]
        expired = grant.ends_at is not None and grant.ends_at <= now
        canvas.wrap(
            _Text(
                grant.label or grant.grant_id,
                13,
                _MUTED if expired else _INK,
                bold=True,
            )
        )
        canvas.wrap(_Text(fmt.reset_grant_details(grant, now), 12, _MUTED))
        canvas.y += 4
        for name, held in holders:
            status, active = fmt.reset_grant_status(held, now)
            canvas.row(
                _Text(name, 13, _MUTED if expired else _INK),
                _Text(status, 13, _ACCENT if active else _MUTED, bold=active),
            )
    if missing:
        canvas.rule(8)
        canvas.row(_Text(fmt.format_missing_grant_accounts(missing), 12, _WARN))
