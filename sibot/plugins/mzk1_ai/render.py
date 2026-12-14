"""Fixed-width PNG briefs for chat replies."""

import io
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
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
_WIDTH = 400
_LEFT = 20
_RIGHT = _WIDTH - _LEFT
_SPAN = _RIGHT - _LEFT
_BG = "#FAFAF7"
_INK = "#202724"
_MUTED = "#626B66"
_LINE = "#D9DED9"
_TRACK = "#E3E8E4"
_ACCENT = "#176B59"
_LIGHT = "#86AFA0"
_FILL = "#E4EEEA"
_WARN = "#A56618"
_ERROR = "#B33C35"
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


class _Canvas:
    """Queue rows in logical pixels until the final page height is known."""

    def __init__(self, title: str, generated_at: datetime) -> None:
        self._ops: list[Callable[[Image.Image, ImageDraw.ImageDraw], None]] = []
        self.y = 16
        heading = _Text(title, 20, bold=True)
        timestamp = _Text(fmt.format_short_time(generated_at), 12, _MUTED)
        if heading.width + timestamp.width + 8 > _SPAN:
            self.row(replace(heading, size=15))
            self.row(timestamp)
        else:
            self.row(heading, timestamp)
        self.rule(10, strong=True)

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
        space = _SPAN
        if right and right.text:
            self.text(_RIGHT, right, right=True, dy=size - right.size)
            space -= right.width + 8
        self.text(_LEFT, left.fit(space), dy=size - left.size)
        self.y += size + 6

    def wrap(self, item: _Text) -> None:
        text = item.text
        while text:
            line = replace(item, text=text).fit(_SPAN)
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

    def rect(
        self, x: float, dy: float, width: float, height: float, color: str
    ) -> None:
        left = round(x * _SCALE)
        top = round((self.y + dy) * _SCALE)
        right = round((x + width) * _SCALE)
        if right > left:
            box = (left, top, right - 1, top + round(height * _SCALE) - 1)
            self._ops.append(lambda _, draw: draw.rectangle(box, fill=color))

    def paste(self, x: int, source: Image.Image) -> None:
        position = (x * _SCALE, self.y * _SCALE)
        mask = source if source.mode == "RGBA" else None
        self._ops.append(lambda image, _: image.paste(source, position, mask))

    def rule(self, gap: int = 8, *, strong: bool = False) -> None:
        self.y += gap
        self.rect(_LEFT, 0, _SPAN, 1.5 if strong else 1, _INK if strong else _LINE)
        self.y += gap + 1

    def render(self) -> bytes:
        image = Image.new("RGB", (_WIDTH * _SCALE, (self.y + 16) * _SCALE), _BG)
        draw = ImageDraw.Draw(image)
        for op in self._ops:
            op(image, draw)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()


def _figures(
    canvas: _Canvas, figures: Sequence[tuple[str, str]], *, size: int = 22
) -> None:
    slot = _SPAN / len(figures)
    items = [
        _Text(value, size, _ACCENT if not i else _INK, bold=True)
        for i, (_, value) in enumerate(figures)
    ]
    size = min(size, int(size * (slot - 6) / max(item.width for item in items)))
    for index, ((label, _), item) in enumerate(zip(figures, items, strict=True)):
        x = _LEFT + slot * index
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
    canvas = _Canvas(fmt.QUOTA_TITLE, generated_at)
    if not accounts:
        canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
    first = True
    for provider in PROVIDERS:
        group = [account for account in accounts if account.provider == provider]
        if not group:
            continue
        if not first:
            canvas.rule(14, strong=True)
        first = False
        forecast = forecasts.get(provider)
        unit = (
            fmt.format_unit(forecast.unit_plan)
            if forecast and forecast.unit_plan
            else ""
        )
        canvas.row(
            _Text(fmt.PROVIDER_LABELS[provider], 17, bold=True), _Text(unit, 12, _MUTED)
        )
        if forecast:
            _forecast(canvas, forecast)
        windows = [
            _windows(account, window_active=window_activity.get(account.credential_id))
            for account in group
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
            canvas.y += 6
            canvas.text(
                _PERCENT_RIGHT, _Text(fmt.QUOTA_REMAINING, 11, _MUTED), right=True
            )
            canvas.text(_RIGHT, _Text(fmt.QUOTA_RESET, 11, _MUTED), right=True)
            canvas.y += 10
        for account, rows in zip(group, windows, strict=True):
            canvas.rule()
            _account(canvas, account, rows, label_width)
    return canvas.render()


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
        canvas.y += 3
        number = _Text(
            fmt.format_percent(points), 26, _ACCENT if points else _ERROR, bold=True
        )
        caption = _Text(label, 13, bold=True)
        canvas.text(_LEFT, number)
        canvas.text(_LEFT + number.width + 6, caption, dy=13)
        if verdict.text and number.width + caption.width + 18 + verdict.width <= _SPAN:
            canvas.text(_RIGHT, verdict, right=True, dy=13)
            verdict = replace(verdict, text="")
        canvas.y += 34
    canvas.wrap(verdict)
    canvas.wrap(_Text(fmt.pool_balance(forecast), 12, _MUTED))
    canvas.wrap(_Text(fmt.forecast_details(forecast), 12, _MUTED))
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
    space = (
        _SPAN - (note.width + 12 if note else 0) - (plan.width + 8 if plan.text else 0)
    )
    name = _Text(account.display_name, 14, bold=True).fit(space)
    canvas.text(_LEFT, name)
    canvas.text(_LEFT + name.width + 8, plan, dy=3)
    if note:
        canvas.text(_RIGHT, note, right=True, dy=2)
    canvas.y += 21
    for label, window, show_reset in windows:
        _window(canvas, label, window, label_width, show_reset=show_reset)
    canvas.wrap(_Text(fmt.account_details(account), 11, _MUTED))


_LABEL_MAX = 72
_PERCENT_RIGHT = 296
_PERCENT_WIDTH = 38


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
    color = _ERROR if not remaining else _WARN if remaining <= _LOW else _ACCENT
    canvas.text(
        _LEFT + label_width,
        _Text(label, 12, _MUTED).fit(label_width),
        right=True,
    )
    start = _LEFT + label_width + 8
    width = _PERCENT_RIGHT - _PERCENT_WIDTH - start
    canvas.rect(start, 7, width, 6, _TRACK)
    canvas.rect(start, 7, width * remaining / _FULL, 6, color)
    percent = _Text(fmt.format_percent(remaining), 13, _INK)
    if color != _ACCENT:
        percent = replace(percent, color=color, bold=True)
    canvas.text(_PERCENT_RIGHT, percent, right=True)
    if show_reset and window.reset_at is not None:
        canvas.text(
            _RIGHT,
            _Text(fmt.format_short_time(window.reset_at), 11, _MUTED),
            dy=2,
            right=True,
        )
    canvas.y += 20


# ---------------------------------------------------------------- time series

_CHART_HEIGHT = 54
_TICKS = 7
_SPARK_HEIGHT = 28


def _columns(
    canvas: _Canvas, values: Sequence[float], labels: Sequence[str], *, history: bool
) -> None:
    count = len(values)
    slot = _SPAN / count
    peak = max(values)
    show_values = history and count <= _TICKS
    if show_values:
        canvas.y += 17
    canvas.rect(_LEFT, _CHART_HEIGHT, _SPAN, 1, _LINE)
    for index, value in enumerate(values):
        center = _LEFT + (index + 0.5) * slot
        height = max(1, round(_CHART_HEIGHT * value / peak)) if value > 0 else 0
        if height:
            width = min(26, max(0.5, slot * 0.68))
            color = _LIGHT if history and index == count - 1 else _ACCENT
            canvas.rect(
                center - width / 2, _CHART_HEIGHT - height, width, height, color
            )
        if show_values:
            item = _Text(fmt.format_percent(value), 11)
            canvas.text(center - item.width / 2, item, dy=_CHART_HEIGHT - height - 17)
    canvas.y += _CHART_HEIGHT + 4
    ticks = min(count, _TICKS)
    for i in range(ticks):
        index = round(i * (count - 1) / max(1, ticks - 1))
        label = _Text(labels[index], 11, _MUTED)
        x = _LEFT + (index + 0.5) * slot - label.width / 2
        canvas.text(max(_LEFT, min(x, _RIGHT - label.width)), label)
    canvas.y += 17


def render_quota_history(overview: QuotaHistoryOverview) -> bytes:
    canvas = _Canvas(fmt.format_history_title(overview.days), overview.generated_at)
    if not overview.providers:
        canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
        return canvas.render()
    labels = [
        fmt.format_history_day(
            (overview.start + timedelta(days=i)).date(), today=i == overview.days - 1
        )
        for i in range(overview.days)
    ]
    for index, provider in enumerate(overview.providers):
        if index:
            canvas.rule(14, strong=True)
        _history_section(canvas, overview, provider, labels)
    canvas.y += 10
    canvas.wrap(_Text(fmt.QUOTA_HISTORY_NOTE, 11, _MUTED))
    return canvas.render()


def _history_section(
    canvas: _Canvas,
    overview: QuotaHistoryOverview,
    provider: ProviderHistory,
    labels: Sequence[str],
) -> None:
    title = fmt.PROVIDER_LABELS[provider.provider]
    canvas.row(
        _Text(title, 17, bold=True),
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
        canvas.y += 8
        _figures(
            canvas,
            [
                (fmt.HISTORY_TOTAL, fmt.format_percent(total)),
                (fmt.DAILY_AVERAGE, fmt.format_percent(total / overview.days)),
                (peak_label, fmt.format_percent(peak)),
            ],
            size=18,
        )
        canvas.y += 6
        _columns(canvas, points, labels, history=True)
    if note := fmt.history_exclusion(provider):
        canvas.wrap(_Text(note, 11, _WARN))
    for account in provider.accounts:
        canvas.rule(6)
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
        _SPAN - plan.width - status_width - 20
    )
    canvas.text(_LEFT, name)
    canvas.text(_LEFT + name.width + 8, plan, dy=2)
    canvas.text(_RIGHT, status, right=True, dy=1)
    if tag:
        canvas.text(_RIGHT - status.width - 8, tag, right=True, dy=2)
    canvas.y += 19
    if account.spans:
        canvas.paste(_LEFT, _sparkline(overview, account.spans))
        canvas.y += _SPARK_HEIGHT


_WEEK = 7


def _sparkline(
    overview: QuotaHistoryOverview, spans: Sequence[RemainingSpan]
) -> Image.Image:
    scale = 2 * _SCALE
    width, height = _SPAN * scale, _SPARK_HEIGHT * scale
    image = Image.new("RGB", (width, height), _BG)
    draw = ImageDraw.Draw(image)
    pixels_per_second = width / (overview.days * 86400)
    steps: list[tuple[RemainingSpan, int, int, int]] = []
    for span in spans:
        left = round((span.start - overview.start).total_seconds() * pixels_per_second)
        right = round((span.end - overview.start).total_seconds() * pixels_per_second)
        y = round(
            (1 - span.remaining_percent / _FULL) * (height - 3 * scale) + 1.5 * scale
        )
        draw.rectangle((left, y, right, height), fill=_FILL)
        steps.append((span, left, right, y))
    # Long ranges mark whole weeks back from today instead of every midnight.
    step = 1 if overview.days <= _TICKS else _WEEK
    for i in range(1, overview.days):
        if (overview.days - i) % step == 0:
            x = round(width * i / overview.days)
            draw.line((x, 0, x, height), fill=_LINE, width=scale // 2)
    previous: RemainingSpan | None = None
    previous_y = 0
    for span, left, right, y in steps:
        if previous and previous.end == span.start:
            draw.line((left, previous_y, left, y), fill=_ACCENT, width=scale)
        color = _ERROR if span.remaining_percent == 0 else _ACCENT
        draw.line((left, y, right, y), fill=color, width=scale * 3 // 2)
        previous, previous_y = span, y
    return image.resize(
        (_SPAN * _SCALE, _SPARK_HEIGHT * _SCALE), Image.Resampling.LANCZOS
    )


# ---------------------------------------------------------------- ranking

_AVATAR = 28
_MODEL_LIMIT = 8
_BAR_HEIGHT = 8
_SEGMENT_MIN = 4
# OKLCH families in usage order: vivid, lighter, deeper. Shift hue within
# each family so the darker stop stays chromatic even at chat thumbnail size.
_VENDOR_RAMPS = (
    (("gpt", "codex", "chatgpt", "openai"), ("#426EDB", "#70A4E6", "#3B41A6")),
    (("claude", "anthropic"), ("#C63C58", "#DF8480", "#911548")),
    (("gemini", "gemma", "google"), ("#01897A", "#2DB7B4", "#00604B")),
    (("grok", "xai"), ("#8957CA", "#A194E2", "#6C2D90")),
    (("deepseek",), ("#986E02", "#CC954C", "#624F02")),
    (("glm", "zhipu"), ("#747E00", "#A8A64D", "#475901")),
    (("qwen",), ("#0B8F28", "#63B682", "#2F5F01")),
    (("kimi", "moonshot"), ("#BD5002", "#D78E5A", "#8F2700")),
    (("mimo", "xiaomi"), ("#0082A5", "#53ACDE", "#015B6A")),
    (("muse",), ("#B34499", "#C788C5", "#8A1B60")),
)
# Alternate warm and cool primaries so adjacent segments stay distinct.
_CATEGORICAL = tuple(_VENDOR_RAMPS[i][1][0] for i in (0, 1, 2, 3, 4, 8, 7, 6, 9, 5))
_UNKNOWN_RAMP = ("#6B7883", "#96A3AF", "#47525D")
_OTHER = "#B8BBB6"
_CACHE_PPM = 1_000_000
_TOP_RANKS = 3


def _avatar(image: Image.Image | None, login: str) -> Image.Image:
    size = _AVATAR * _SCALE
    if image is None:
        image = Image.new("RGB", (size, size), _TRACK)
        draw = ImageDraw.Draw(image)
        draw.text(
            (size / 2, size / 2),
            (login[:1] or "?").upper(),
            font=_font(14, bold=True),
            fill=_ACCENT,
            anchor="mm",
        )
    else:
        image = image.resize((size, size), Image.Resampling.LANCZOS)
    mask = Image.new("L", (size * 2, size * 2))
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, size * 2 - 1, size * 2 - 1), radius=6 * _SCALE, fill=255
    )
    image.putalpha(mask.resize(image.size, Image.Resampling.LANCZOS))
    return image


def render_ranking(
    ranking: RankingResponse, avatars: Sequence[Image.Image | None]
) -> bytes:
    metric = ranking.metric
    canvas = _Canvas(fmt.RANKING_TITLES[metric], ranking.generated_at)
    entries = ranking.entries
    period = fmt.format_range(ranking.period, ranking.start_date, ranking.end_date)
    scope = [period, ranking.matcher] if ranking.matcher else [period]
    meta = _Text(" · ".join([*scope, fmt.format_user_count(len(entries))]), 12, _MUTED)
    cache_rate = metric == "cache"
    total = 0 if cache_rate else sum(entry.value for entry in entries)
    summary = _Text(fmt.rank_total(metric, total), 14, _ACCENT, bold=True)
    if cache_rate:
        canvas.wrap(meta)
    elif meta.width + summary.width + 8 <= _SPAN:
        canvas.row(meta, summary)
    else:
        canvas.wrap(meta)
        canvas.row(summary)
    models: Counter[str] = Counter()
    for entry in entries:
        for model in entry.models:
            models[model.model] += model.value
    models = +models
    colors = _model_colors(models)
    for entry, avatar in zip(entries, avatars, strict=True):
        canvas.rule(7)
        value = fmt.format_ranking_value(metric, entry.value)
        share = fmt.format_share(entry.value / total) if total else ""
        _rank_identity(canvas, entry, avatar, value, share)
        _rank_bar(canvas, entry, colors, rate=cache_rate)
    if models:
        canvas.rule(12, strong=True)
        title = fmt.CACHE_MODELS_TITLE if cache_rate else fmt.MODEL_SHARE_TITLE
        canvas.row(_Text(title, 15, bold=True))
        canvas.y += 4
        grand = models.total()
        if cache_rate:
            _composition(canvas, _LEFT, _SPAN, models, colors)
            canvas.y += _BAR_HEIGHT + 8
        for name, color in colors.items():
            _model_share(canvas, name, color, models[name] / grand)
        other = grand - sum(models[name] for name in colors)
        if other:
            _model_share(canvas, fmt.OTHER_MODELS_LABEL, _OTHER, other / grand)
    return canvas.render()


def _rank_identity(
    canvas: _Canvas,
    entry: RankingEntry,
    avatar: Image.Image | None,
    value: str,
    share: str,
) -> None:
    login = entry.user.github_login
    name = entry.user.github_name.strip()
    top = entry.rank <= _TOP_RANKS
    canvas.text(
        42,
        _Text(str(entry.rank), 14, _INK if top else _MUTED, bold=top),
        right=True,
        dy=6,
    )
    canvas.paste(50, _avatar(avatar, login))
    amount = _Text(value, 14, bold=top)
    canvas.text(_RIGHT, amount, right=True)
    canvas.text(88, _Text(login, 13, bold=True).fit(_RIGHT - 96 - amount.width), dy=1)
    part = _Text(share, 11, _MUTED)
    if name and name != login:
        canvas.text(88, _Text(name, 11, _MUTED).fit(_RIGHT - 96 - part.width), dy=18)
    if share:
        canvas.text(_RIGHT, part, right=True, dy=18)
    canvas.y += 35


def _rank_bar(
    canvas: _Canvas, entry: RankingEntry, colors: Mapping[str, str], *, rate: bool
) -> None:
    """Cache rates fill a 0-100% track; additive metrics show the model mix.

    Heavy-tail rankings span thousands of times from first to last, so the
    amount is left to the number above the bar.
    """
    x = 88
    span = _RIGHT - x
    if rate:
        canvas.rect(x, 0, span, _BAR_HEIGHT, _TRACK)
        canvas.rect(x, 0, span * entry.value / _CACHE_PPM, _BAR_HEIGHT, _ACCENT)
    else:
        values = {model.model: model.value for model in entry.models}
        _composition(canvas, x, span, values, colors)
    canvas.y += _BAR_HEIGHT + 1


def _composition(
    canvas: _Canvas,
    x: float,
    width: float,
    values: Mapping[str, int],
    colors: Mapping[str, str],
) -> None:
    total = sum(values.values())
    canvas.rect(x, 0, width, _BAR_HEIGHT, _OTHER if total else _TRACK)
    if not total:
        return
    end = x + width
    for name, color in colors.items():
        if value := values.get(name):
            length = width * value / total
            canvas.rect(x, 0, length, _BAR_HEIGHT, color)
            x += length
            if length >= _SEGMENT_MIN and end - x >= _SEGMENT_MIN:
                canvas.rect(x - 0.5, 0, 0.5, _BAR_HEIGHT, _BG)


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


def _model_share(canvas: _Canvas, name: str, color: str, share: float) -> None:
    canvas.rect(_LEFT, 6, 8, 8, color)
    canvas.text(_LEFT + 16, _Text(name, 12).fit(_SPAN - 70, middle=True))
    canvas.text(_RIGHT, _Text(fmt.format_share(share), 12), right=True)
    canvas.y += 21


# ---------------------------------------------------------------- usage


def render_usage(profile: UsageProfile, avatar: Image.Image | None) -> bytes:
    login = profile.user.github_login
    canvas = _Canvas(login, profile.generated_at)
    canvas.paste(_LEFT, _avatar(avatar, login))
    period = fmt.format_range(profile.period, profile.start_date, profile.end_date)
    canvas.text(58, _Text(period, 13, bold=True))
    canvas.text(
        58,
        _Text(fmt.format_usage_ranks(profile.ranks), 11, _MUTED).fit(_RIGHT - 58),
        dy=17,
    )
    canvas.y += 46
    totals = profile.totals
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
    if profile.series.buckets:
        canvas.rule(10)
        buckets = profile.series.buckets
        unit = profile.series.unit
        peak = max(buckets, key=lambda b: b.total_tokens)
        subtitle = fmt.usage_peak(peak.start, unit, peak.total_tokens)
        canvas.row(
            _Text(fmt.USAGE_TREND_TITLE, 15, bold=True), _Text(subtitle, 11, _MUTED)
        )
        canvas.y += 8
        _columns(
            canvas,
            [b.total_tokens for b in buckets],
            [fmt.format_bucket_label(b.start, unit) for b in buckets],
            history=False,
        )
    canvas.rule(10)
    canvas.row(_Text(fmt.USAGE_DETAILS, 15, bold=True))
    canvas.y += 4
    for index, (label, value) in enumerate(fmt.format_usage_stats(totals)):
        x = _LEFT + index % 2 * 192
        canvas.text(x, _Text(label, 12, _MUTED))
        canvas.text(x + 168, _Text(value, 13), right=True)
        if index % 2:
            canvas.y += 21
    if profile.models:
        models = sorted(profile.models, key=lambda model: -model.total_tokens)
        _usage_table(canvas, fmt.USAGE_MODELS, models)
    if profile.keys:
        _usage_table(canvas, fmt.USAGE_KEYS_TITLE, profile.keys)
    return canvas.render()


def _usage_table(
    canvas: _Canvas, title: str, rows: Sequence[UsageKey | UsageModel]
) -> None:
    canvas.rule(10)
    amounts = [
        (
            fmt.format_tokens(row.total_tokens),
            fmt.format_cost(row.cost_usd),
            f"{row.requests:,}",
        )
        for row in rows
    ]
    widths = [
        max(40, _Text(max(column, key=len), 12).width) + 10
        for column in zip(*amounts, strict=True)
    ]
    columns = (_RIGHT - widths[1] - widths[2], _RIGHT - widths[2], _RIGHT)
    name_width = _SPAN - sum(widths)
    canvas.text(_LEFT, _Text(title, 15, bold=True))
    for x, label in zip(columns, (fmt.TOKEN, fmt.COST, fmt.REQUESTS), strict=True):
        canvas.text(x, _Text(label, 11, _MUTED), right=True, dy=4)
    canvas.y += 26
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
            canvas.text(_LEFT + item.width + 6, tail, dy=1)
        canvas.text(_LEFT, item.fit(name_width, middle=True))
        for x, value in zip(columns, values, strict=True):
            canvas.text(x, _Text(value, 12, color), right=True)
        canvas.y += 20


# ---------------------------------------------------------------- reset


def render_reset_credits(overview: ResetOverview, generated_at: datetime) -> bytes:
    canvas = _Canvas(fmt.RESET_TITLE, generated_at)
    if overview.codex == () and overview.claude == ():
        canvas.row(_Text(fmt.NO_QUOTA_ACCOUNTS, color=_MUTED))
    if overview.codex != ():
        canvas.row(_Text(fmt.PROVIDER_LABELS["codex"], 17, bold=True))
        if overview.codex is None:
            canvas.row(_Text(fmt.QUERY_FAILED, color=_ERROR))
        else:
            for account in sorted(overview.codex, key=_credit_order):
                canvas.rule(6)
                status, details = fmt.reset_credit_lines(account)
                color = _ERROR if account.response is None else _MUTED
                if account.response and account.response.available_count:
                    color = _ACCENT
                canvas.row(
                    _Text(account.display_name, bold=True),
                    _Text(status, 13, color, bold=True),
                )
                for detail in details:
                    canvas.row(_Text(detail, 12, _MUTED))
    if overview.claude != ():
        if overview.codex != ():
            canvas.rule(14, strong=True)
        canvas.row(_Text(fmt.PROVIDER_LABELS["claude"], 17, bold=True))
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
        canvas.rule()
        grant = holders[0][1]
        expired = grant.ends_at is not None and grant.ends_at <= now
        canvas.wrap(
            _Text(
                grant.label or grant.grant_id,
                14,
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
        canvas.rule()
        canvas.row(_Text(fmt.format_missing_grant_accounts(missing), 12, _WARN))
