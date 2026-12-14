"""Compact Chinese wording shared by text messages and rendered images."""

from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .alerts import AlertEvent, ResetGrantChange
from .models import (
    PROVIDERS,
    AccountQuota,
    ClaudeResetGrant,
    CodexAccountResetCredits,
    PoolForecast,
    Provider,
    ProviderHistory,
    RankingMetric,
    RankingResponse,
    UsageProfile,
    UsageRanks,
    UsageTotals,
)
from .quota import PLAN_CAPACITIES, is_login_invalid

DISPLAY_TIMEZONE = ZoneInfo("Asia/Shanghai")
_HOURS_PER_DAY = 24
_SHORT_RUNWAY_HOURS = 48
_THOUSAND = 1_000
_MILLION = 1_000_000
PROVIDER_LABELS: dict[Provider, str] = {"codex": "Codex", "claude": "Claude"}
_UPSTREAM_NAMES: dict[Provider, str] = {"codex": "OpenAI", "claude": "Anthropic"}
_PERIOD_NAMES = {
    "d": "今日",
    "d-1": "昨日",
    "w": "本周",
    "w-1": "上周",
    "m": "本月",
    "m-1": "上月",
}
_PERIOD_UNITS = {"d": "天", "w": "周", "m": "个月"}
RANKING_TITLES: dict[RankingMetric, str] = {
    "tokens": "Token 排名",
    "cost": "Cost 排名",
    "req": "请求排名",
    "cache": "缓存命中排名",
}
OTHER_MODELS_LABEL = "其他"
QUOTA_TITLE = "额度"
RESET_TITLE = "重置机会"
AVAILABLE = "可用"
POOL_REMAINING = "池剩余"
WEEKLY = "周"
FIVE_HOUR = "5h"
USER_SHARE_TITLE = "用户占比"
MODEL_SHARE_TITLE = "模型构成"
CACHE_MODELS_TITLE = "模型构成 · 按 Token"
TOKEN = "Token"
COST = "费用"
REQUESTS = "请求"
_FORECAST_PROBLEMS = {
    "no_accounts": "暂无账号",
    "missing_quota": "额度数据不完整",
    "stale_quota": "额度数据已过期",
    "unsupported_plans": "订阅额度无法换算",
    "missing_routing": "调度状态不完整",
    "unstarted_window": "暂无重置时间",
    "missing_history": "历史数据不足",
}
# Quota windows a Claude reset grant clears, in display order.
_GRANT_CLEARS = {"five_hour": "5h", "seven_day": "周"}
QUERY_FAILED = "查询失败"
QUERY_FAILED_REPLY = "查询失败，请稍后再试。"
NO_QUOTA_ACCOUNTS = "暂无可用账号"
NO_RESET_DATA = "暂无数据"
NO_RESET_GRANTS = "暂无重置机会"


def format_missing_grant_accounts(count: int) -> str:
    return f"{count} 个账号暂无数据"


QUOTA_HISTORY_NOTE = "曲线为各账号周额度剩余，空白为未观测时段。"
NO_OBSERVATIONS = "暂无观测"
HISTORY_TOTAL = "累计消耗"
DAILY_AVERAGE = "日均消耗"
HISTORY_PEAK = "单日峰值"
HISTORY_EXHAUSTED = "曾耗尽"
QUOTA_REMAINING = "剩余"
QUOTA_RESET = "重置"


def format_history_title(days: int) -> str:
    return f"额度历史 · 近 {days} 天"


def format_unit(plan: str) -> str:
    return f"{plan} = 100%"


def history_exclusion(provider: ProviderHistory) -> str | None:
    failed = sum(account.spans is None for account in provider.accounts)
    unknown = sum(
        account.spans is not None
        and account.plan not in PLAN_CAPACITIES[provider.provider]
        for account in provider.accounts
    )
    reasons: list[str] = []
    if failed:
        reasons.append(f"{failed} 个查询失败")
    if unknown:
        reasons.append(f"{unknown} 个套餐无法换算")
    return f"未计入：{'，'.join(reasons)}" if reasons else None


def format_history_day(day: date, *, today: bool) -> str:
    return "今天" if today else f"{day:%m-%d}"


def format_history_used(percent: float) -> str:
    return f"消耗 {format_percent(percent)}"


def format_help(command: str) -> str:
    """`command` is how `/ai` is written on the chat platform."""
    return "\n".join(
        (
            "可用指令：",
            f"{command} rank [模型] [时间] [tokens|cost|req|cache]",
            "  时间：d 今天，w 本周，m 本月",
            "  d-1 昨天，m-1 上月，7d 近 7 天，2m 上月和本月",
            f"{command} usage [@成员|GitHub 用户名] [时间]",
            "  默认查自己近 7 天，需先绑定",
            f"{command} link <GitHub 用户名>，{command} unlink",
            f"{command} quota [7d|30d]",
            "  7d/30d：近 7/30 天额度历史",
            f"{command} reset",
        )
    )


def format_linked(login: str) -> str:
    return f"已绑定 GitHub 用户 {login}。"


UNLINKED = "已解除绑定。"
NOT_LINKED = "当前没有绑定。"
MENTION_NOT_LINKED = "对方还没有绑定 GitHub 用户。"
USAGE_REJECTED = "无法查询：时间需在最近 365 天内。"


USAGE_TITLE = "用量"
USAGE_TREND_TITLE = "Token 趋势"
USAGE_KEYS_TITLE = "API Key"
USAGE_DETAILS = "用量明细"
USAGE_MODELS = "模型用量"
_RANK_LABELS = (("tokens", TOKEN), ("cost", COST), ("req", REQUESTS))


def format_range(period: str, start: date, end: date) -> str:
    label = format_period(period, start, end)
    dates = _format_dates(start, end)
    return label if label == dates else f"{label} · {dates}"


def format_usage_empty(login: str, period: str, start: date, end: date) -> str:
    dates = _format_dates(start, end)
    return f"{login} 在{format_period(period, start, end)}（{dates}）没有用量。"


def format_usage_ranks(ranks: UsageRanks) -> str:
    places = [
        f"{label} 第 {place}"
        for key, label in _RANK_LABELS
        if (place := getattr(ranks, key)) is not None
    ]
    return " · ".join([*places, f"共 {ranks.users} 人"])


def format_usage_stats(totals: UsageTotals) -> list[tuple[str, str]]:
    success = totals.requests - totals.failed_requests
    hit = (
        format_share(totals.cache_read_tokens / totals.input_tokens)
        if totals.input_tokens
        else "-"
    )
    return [
        ("输入", format_tokens(totals.input_tokens)),
        ("输出", format_tokens(totals.output_tokens)),
        ("推理", format_tokens(totals.reasoning_tokens)),
        ("缓存读取", format_tokens(totals.cache_read_tokens)),
        ("缓存写入", format_tokens(totals.cache_creation_tokens)),
        ("缓存命中", hit),
        ("失败请求", f"{totals.failed_requests:,}"),
        ("成功率", format_share(success / totals.requests) if totals.requests else "-"),
    ]


def usage_average(profile: UsageProfile) -> str:
    days = (profile.end_date - profile.start_date).days + 1
    totals = profile.totals
    return (
        f"日均 {format_tokens(totals.total_tokens / days)} Token"
        f" · {format_cost(totals.cost_usd / days)}"
        f" · {totals.requests / days:,.1f} 次请求"
    )


def format_cost(value: float) -> str:
    return f"${value:,.2f}"


def key_suffix(suffix: str, *, revoked: bool) -> str:
    state = " · 已吊销" if revoked else ""
    return f"••••{suffix}{state}"


def usage_peak(start: str, unit: str, tokens: int) -> str:
    time = format_bucket_label(start, unit)
    if unit == "hour":
        time += ":00"
    return f"峰值 {format_tokens(tokens)} · {time}"


def format_bucket_label(start: str, unit: str) -> str:
    """`MM-DD` for days, `HH` for hours."""
    if unit == "hour":
        return start[11:13]
    return start[5:10]


def format_self_not_linked(command: str) -> str:
    return f"你还没有绑定 GitHub 用户，发送 {command} link <GitHub 用户名> 绑定。"


def format_unknown_login(login: str) -> str:
    return f"Portal 中没有 GitHub 用户 {login}。"


def format_period(period: str, start: date, end: date) -> str:
    """Named periods by name, `NX` as a count, others by their dates."""
    if name := _PERIOD_NAMES.get(period):
        return name
    unit = period[-1]
    if period[0].isdigit():
        return f"近 {period[:-1]} {_PERIOD_UNITS[unit]}"
    if period.startswith("m"):
        return f"{start:%Y-%m}"
    return _format_dates(start, end)


def _format_dates(start: date, end: date) -> str:
    return f"{start:%m-%d}" if start == end else f"{start:%m-%d}~{end:%m-%d}"


def format_rank_no_data(ranking: RankingResponse, command: str) -> str:
    """Reply for a ranking with no entries: how the input was read, then help."""
    period = format_period(ranking.period, ranking.start_date, ranking.end_date)
    dates = _format_dates(ranking.start_date, ranking.end_date)
    if period != dates:
        period += f"（{dates}）"
    return _rank_problem(
        "没有匹配的用量数据。", ranking.matcher, period, ranking.metric, command
    )


def format_rank_rejected(
    matcher: str | None, period: str, metric: RankingMetric, command: str
) -> str:
    """Reply for a ranking request Portal refused."""
    return _rank_problem(
        "无法查询：时间需在最近 365 天内，模型名不超过 64 字。",
        matcher,
        period,
        metric,
        command,
    )


def _rank_problem(
    problem: str,
    matcher: str | None,
    period: str,
    metric: RankingMetric,
    command: str,
) -> str:
    return "\n".join(
        (
            problem,
            f"解析为：模型 {matcher or '全部'}，时间 {period}，指标 {metric}",
            format_help(command),
        )
    )


def format_ranking_value(metric: RankingMetric, value: int) -> str:
    """`value` is tokens, micro-USD, requests, or cache-read ppm."""
    if metric == "cost":
        return f"${value / _MILLION:,.2f}"
    if metric == "cache":
        return f"{value / 10_000:.1f}%"
    return f"{value:,}"


def format_user_count(user_count: int) -> str:
    return f"{user_count} 人"


def format_other_users(user_count: int) -> str:
    return f"其余 {user_count} 人"


def rank_total(metric: RankingMetric, total: int) -> str:
    return f"合计 {format_ranking_value(metric, total)}"


def format_share(share: float) -> str:
    """Share of a whole in [0, 1]; tiny non-zero shares stay visible as `<1%`."""
    percent = share * 100
    if 0 < percent < 1:
        return "<1%"
    if share < 1 and round(share, 3) == 1:
        return ">99.9%"
    return f"{percent:.1f}%" if not percent.is_integer() else f"{percent:.0f}%"


def account_status(account: AccountQuota) -> str | None:
    """Short status label, or None when the account has usable quota."""
    if is_login_invalid(account):
        return "登录失效"
    if account.status == "unstarted":
        return "本周未使用"
    if account.status != "completed" or account.weekly is None:
        return "额度暂不可用"
    return None


def subscription_expiry(until: datetime) -> str:
    return f"订阅 {format_short_time(until)} 到期"


def model_weekly(label: str) -> str:
    return f"{label} 周"


def account_details(account: AccountQuota) -> str:
    details = [
        f"{model.label} 剩 {format_percent(model.remaining_percent)}"
        for model in account.models
        if not model.scoped
    ]
    if account.extra_usage_percent is not None:
        details.append(f"额外已用 {format_percent(account.extra_usage_percent)}")
    return " · ".join(details)


def reset_credit_lines(account: CodexAccountResetCredits) -> tuple[str, list[str]]:
    """Headline status and expiry detail lines for one account's reset credits."""
    response = account.response
    if response is None:
        return QUERY_FAILED, []

    count = response.available_count
    status = "可用次数未知" if count is None else f"可用 {count} 次"
    if count == 0:
        return status, []

    available = [credit for credit in response.credits if credit.status == "available"]
    expiries = Counter(
        credit.expires_at.astimezone(DISPLAY_TIMEZONE)
        for credit in available
        if credit.expires_at is not None
    )
    details = [
        f"{format_short_time(expiry)} 到期 {amount} 次"
        for expiry, amount in sorted(expiries.items())
    ]
    known_count = sum(expiries.values())
    if not expiries:
        details.append("过期时间未知")
    elif known_count < len(available) or (count is not None and known_count < count):
        details.append("部分过期时间未知")
    return status, details


def reset_grant_status(grant: ClaudeResetGrant, now: datetime) -> tuple[str, bool]:
    """Per-account state of one Claude grant, and whether it still holds resets."""
    if grant.ends_at is not None and grant.ends_at <= now:
        return "已过期", False
    if grant.resets_left == 0:
        return "已用完", False
    active = not grant.paused and (grant.starts_at is None or grant.starts_at <= now)
    return f"剩 {grant.resets_left}/{grant.resets_total}", active


def reset_grant_details(grant: ClaudeResetGrant, now: datetime) -> str:
    """Expiry and usage conditions shared by every account holding the grant."""
    parts: list[str] = []
    if grant.paused:
        parts.append("已暂停")
    if grant.ends_at is not None:
        parts.append(f"{format_short_time(grant.ends_at)} 到期")
    windows = [label for key, label in _GRANT_CLEARS.items() if key in grant.clears]
    if windows:
        parts.append(f"重置 {'/'.join(windows)}额度")
    if grant.starts_at is not None and grant.starts_at > now:
        parts.append(f"{format_short_time(grant.starts_at)} 起可用")
    if grant.use_requires_limit:
        parts.append("额度用完后可用")
    return " · ".join(parts)


def format_alert_batch(events: list[AlertEvent]) -> str:
    lines: list[str] = []
    for provider in PROVIDERS:
        group = [event for event in events if event.provider == provider]
        if group:
            lines.append(f"{PROVIDER_LABELS[provider]} 提醒")
            lines.extend(map(_format_alert, group))
    return "\n".join(lines)


def _format_alert(event: AlertEvent) -> str:
    if event.kind == "subscription_expiring":
        return (
            f"{event.display_name}：订阅将在{format_time(event.active_until)}到期，"
            f"剩余不超过{event.threshold_hours}小时，记得续费。"
        )
    if event.kind == "weekly_low":
        return (
            f"{event.display_name}：周额度只剩"
            f"{format_percent(event.remaining_percent)}，"
            f"{format_time(event.reset_at)}重置"
        )
    if event.kind == "weekly_exhausted":
        return f"{event.display_name}：周额度已用完，{format_time(event.reset_at)}重置"
    if event.kind == "weekly_reset":
        if event.source == "scheduled":
            action = "周额度已正常重置"
        elif event.source == "reset_credit":
            action = f"已使用重置机会{_grant_suffix(event.grants, with_expiry=False)}"
        else:
            action = f"{_UPSTREAM_NAMES[event.provider]}已重置周额度"
        return (
            f"{event.display_name}：{action}，"
            f"当前剩余{format_percent(event.remaining_percent)}，"
            f"下次{format_time(event.reset_at)}重置"
        )
    if event.kind == "reset_credit_increased":
        return (
            f"{event.display_name}：新增{event.added_count}次重置机会"
            f"{_grant_suffix(event.grants, with_expiry=True)}，"
            f"当前可用{event.available_count}次"
        )
    return f"{event.display_name}：登录已失效"


def _grant_suffix(changes: tuple[ResetGrantChange, ...], *, with_expiry: bool) -> str:
    if not changes:
        return ""
    texts = [
        f"{change.label}，{format_time(change.ends_at)}到期"
        if with_expiry and change.ends_at is not None
        else change.label
        for change in changes
    ]
    return f"（{'；'.join(texts)}）"


def forecast_result(forecast: PoolForecast) -> str:
    if forecast.problem is not None:
        return _FORECAST_PROBLEMS[forecast.problem]
    scenario = forecast.scenario
    if scenario is None:
        return ""
    if scenario.runway_hours is None:
        return "近期无消耗"
    if scenario.runway_hours <= 0:
        return "可用额度已耗尽"
    if scenario.reaches_reset:
        return "预计可撑到重置"
    exhaustion = forecast.generated_at + timedelta(hours=scenario.runway_hours)
    duration = _format_duration(scenario.runway_hours)
    return f"预计 {duration}后耗尽 · {format_short_time(exhaustion)}"


def pool_balance(forecast: PoolForecast) -> str:
    parts: list[str] = []
    if (
        forecast.remaining_points is not None
        and forecast.available_points is not None
        and round(forecast.remaining_points) != round(forecast.available_points)
    ):
        parts.append(f"{POOL_REMAINING} {format_percent(forecast.remaining_points)}")
    if forecast.estimated_tokens is not None:
        parts.append(f"池约剩 {format_tokens(forecast.estimated_tokens)} Token")
    return " · ".join(parts)


def forecast_details(forecast: PoolForecast) -> str:
    parts: list[str] = []
    if forecast.scenario is not None:
        parts.append(f"消耗 {forecast.scenario.burn_points_per_hour:.1f}%/h")
    if forecast.next_reset_at is not None:
        parts.append(f"最早重置 {format_short_time(forecast.next_reset_at)}")
    return " · ".join(parts)


def forecast_source(forecast: PoolForecast) -> str:
    parts: list[str] = []
    if "routing_limited" in forecast.warnings:
        parts.append("部分账号暂不可用")
    if forecast.observed_at is not None:
        parts.append(f"最早采样 {format_short_time(forecast.observed_at)}")
    return " · ".join(parts)


def format_tokens(value: float) -> str:
    if value < _THOUSAND:
        return f"{value:.0f}"
    if value < _MILLION:
        return f"{value / _THOUSAND:.1f}K"
    return f"{value / _MILLION:.1f}M"


def _format_duration(hours: float) -> str:
    if hours < 1:
        return "不到1小时"
    if hours < _SHORT_RUNWAY_HOURS:
        return f"{hours:.0f}小时"
    return f"{hours / _HOURS_PER_DAY:.1f}天"


def format_percent(value: float) -> str:
    return f"{value:.0f}%"


def format_time(value: datetime) -> str:
    local = value.astimezone(DISPLAY_TIMEZONE)
    return f"{local.month}月{local.day}日{local:%H:%M}"


def format_short_time(value: datetime) -> str:
    local = value.astimezone(DISPLAY_TIMEZONE)
    return f"{local:%m-%d %H:%M}"
