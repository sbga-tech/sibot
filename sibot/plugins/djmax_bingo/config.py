"""DJMAX Bingo configuration."""

from datetime import datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
)

# The group's time zone: times are shown in it, and an end time configured
# without an offset is read in it.
TIMEZONE = ZoneInfo("Asia/Shanghai")

# Chat platform as nonebot-plugin-alconna names it (`SupportScope`): only QQ
# through OneBot V11, the one platform with image URLs and group member info.
ChatScope = Literal["QQClient"]


class ChatTarget(BaseModel):
    """A QQ group where screenshots are scanned and `/bingo` answers."""

    model_config = ConfigDict(frozen=True, extra="forbid", coerce_numbers_to_str=True)

    scope: ChatScope
    # QQ group number.
    id: str = Field(min_length=1)

    @property
    def key(self) -> str:
        return f"{self.scope}:{self.id}"


class Config(BaseModel):
    """NoneBot configuration consumed by the DJMAX Bingo plugin. No targets
    leaves the plugin idle."""

    model_config = ConfigDict(validate_default=True, coerce_numbers_to_str=True)

    djmax_bingo_targets: tuple[ChatTarget, ...] = ()
    # Users allowed to `/bingo fix`: a bare QQ number or `QQClient:<number>`.
    djmax_bingo_admins: tuple[str, ...] = ()
    djmax_bingo_vlm_base_url: AnyHttpUrl = AnyHttpUrl("http://cli-proxy-api:8317/v1")
    djmax_bingo_vlm_api_key: SecretStr = SecretStr("")
    djmax_bingo_vlm_model: str = Field(default="claude-sonnet-5-5", min_length=1)
    djmax_bingo_vlm_timeout_seconds: float = Field(default=60.0, gt=0)
    djmax_bingo_max_concurrency: int = Field(default=2, ge=1)
    # After this moment screenshots no longer light cells; None runs forever.
    djmax_bingo_ends_at: datetime | None = None

    @field_validator("djmax_bingo_ends_at", mode="before")
    @classmethod
    def empty_as_none(cls, value: Any) -> Any:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("djmax_bingo_ends_at")
    @classmethod
    def local_end_time(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=TIMEZONE)
        return value
