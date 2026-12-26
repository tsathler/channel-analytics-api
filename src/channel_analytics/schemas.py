"""Schemas Pydantic v2 para a API FastAPI do Channel Analytics."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=6, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    username: str
    role: Literal["admin", "viewer"]


class UserOut(BaseModel):
    username: str
    role: Literal["admin", "viewer"]


class ChannelIn(BaseModel):
    alias: str = Field(..., pattern=r"^[a-z0-9_]+$", max_length=80)
    name: str = Field(..., min_length=1, max_length=160)
    handle: str = Field(default="", max_length=100)
    niche: str = Field(default="", max_length=200)
    status: Literal["active", "needs_reauth", "planned", "paused"] = "active"
    timezone: str = Field(default="America/Sao_Paulo", max_length=64)
    youtube_channel_id: str | None = Field(default=None, max_length=64)


class ChannelUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    handle: str | None = Field(default=None, max_length=100)
    niche: str | None = Field(default=None, max_length=200)
    status: Literal["active", "needs_reauth", "planned", "paused"] | None = None
    timezone: str | None = Field(default=None, max_length=64)


class ChannelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    alias: str
    youtube_channel_id: str | None = None
    name: str
    handle: str
    niche: str
    status: str
    timezone: str
    updated_at: str


class VideoIn(BaseModel):
    video_id: str = Field(..., min_length=1, max_length=32)
    title: str = Field(..., min_length=1, max_length=300)
    published_at_utc: str
    published_date_local: str
    published_hour_local: int = Field(..., ge=0, le=23)
    published_slot: str
    duration_sec: int = Field(..., ge=0)
    is_short: bool = False
    privacy_status: Literal["public", "unlisted", "private"] = "public"
    description_len: int = Field(default=0, ge=0)
    thumbnail_url: str = ""


class ClassificationIn(BaseModel):
    channel_alias: str
    format_label: str = Field(..., min_length=1, max_length=64)
    packaging_tag: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=500)


class ABTestIn(BaseModel):
    channel_alias: str
    name: str = Field(..., min_length=1, max_length=160)
    dimension: Literal["formato", "horario", "titulo", "thumbnail", "duracao"]
    variant_a_label: str = Field(..., min_length=1, max_length=80)
    variant_a_video_id: str = Field(..., min_length=1, max_length=32)
    variant_b_label: str = Field(..., min_length=1, max_length=80)
    variant_b_video_id: str = Field(..., min_length=1, max_length=32)
    hypothesis: str = Field(..., min_length=1, max_length=500)


class ABTestCloseIn(BaseModel):
    winner: str = Field(..., min_length=1, max_length=80)
    conclusion: str = Field(..., min_length=1, max_length=1000)


class PredictionIn(BaseModel):
    channel_alias: str
    video_id: str | None = None
    metric: str = Field(..., min_length=1, max_length=64)
    target_value: float
    hypothesis: str = Field(..., min_length=1, max_length=500)
    rule_text: str = Field(..., min_length=1, max_length=500)


class PredictionEvaluateIn(BaseModel):
    actual_value: float
    outcome_note: str = Field(..., min_length=1, max_length=500)
    rule_adjustment: str = Field(..., min_length=1, max_length=500)


class PolicyUpdateIn(BaseModel):
    value: Any
    description: str = Field(..., min_length=1, max_length=500)


class MCPCallRequest(BaseModel):
    tool: str = Field(..., min_length=1, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)
