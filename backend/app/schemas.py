"""Pydantic schemas - 请求与响应模型"""
from datetime import datetime
from typing import List, Optional, Any

from pydantic import BaseModel, Field, field_serializer


def _mask_secret(raw: Any) -> str:
    """Mask an upstream secret for API responses.

    Applied through `field_serializer`, so it holds no matter how the model
    instance was built (ORM via response_model, manual model_validate, nested).
    Keeps 4 chars on each end so keys stay identifiable, never the full value.
    """
    s = raw if isinstance(raw, str) else (str(raw) if raw is not None else '')
    if len(s) <= 8:
        return '****'
    return s[:4] + '...' + s[-4:]


# ---------------- Provider ----------------
class ProviderBase(BaseModel):
    name: str
    base_url: str
    api_key: str
    models: List[str] = Field(default_factory=list)
    is_active: bool = True


class ProviderCreate(ProviderBase):
    pass


class ProviderUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    models: Optional[List[str]] = None
    is_active: Optional[bool] = None
    is_paid: Optional[bool] = None


class ProviderOut(ProviderBase):
    id: int
    is_paid: bool = False
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

    @field_serializer('api_key')
    def _serialize_api_key(self, value: Any, _info) -> str:
        return _mask_secret(value)


# ---------------- Platform ----------------
class PlatformBase(BaseModel):
    name: str
    base_url: str
    models: List[str] = Field(default_factory=list)
    is_paid: bool = False
    is_active: bool = True


class PlatformCreate(PlatformBase):
    pass


class PlatformUpdate(BaseModel):
    name: Optional[str] = None
    base_url: Optional[str] = None
    models: Optional[List[str]] = None
    is_paid: Optional[bool] = None
    is_active: Optional[bool] = None


# ---------------- PlatformKey ----------------
class PlatformKeyBase(BaseModel):
    api_key: str
    label: str = ""
    enabled: bool = True


class PlatformKeyCreate(PlatformKeyBase):
    # platform_id comes from the URL path, not the request body
    platform_id: Optional[int] = None


class PlatformKeyUpdate(BaseModel):
    api_key: Optional[str] = None
    label: Optional[str] = None
    enabled: Optional[bool] = None


class PlatformKeyOut(BaseModel):
    id: int
    platform_id: int
    api_key: str
    label: str = ''
    enabled: bool = True
    is_active: bool = True
    created_at: datetime

    class Config:
        from_attributes = True

    # NOTE: masking must live in a field_serializer, not a model_validate
    # override. FastAPI builds response_model instances through the core
    # schema, which never calls model_validate — an override there is silently
    # bypassed and leaks the plaintext upstream key in the JSON response.
    @field_serializer('api_key')
    def _serialize_api_key(self, value: Any, _info) -> str:
        return _mask_secret(value)


# ---------------- PlatformOut (after PlatformKeyOut) ----------------
class PlatformOut(PlatformBase):
    id: int
    created_at: datetime
    updated_at: datetime
    platform_keys: List[PlatformKeyOut] = Field(default_factory=list)

    class Config:
        from_attributes = True


class PlatformDetailOut(PlatformOut):
    # platform_keys inherited from PlatformOut

    class Config:
        from_attributes = True


# ---------------- Pool ----------------
class PoolItemBase(BaseModel):
    # 支持 platform_id（新） 和 provider_id（兼容旧）
    platform_id: Optional[int] = None
    provider_id: Optional[int] = None
    model: str
    priority: int = 1
    weight: int = 1
    is_active: bool = True
    # Note: do NOT specify platform_key_id here, auto-selected from Platform’s Keys at route time


class PoolItemCreate(PoolItemBase):
    pass


class PoolItemOut(PoolItemBase):
    id: int
    pool_id: int
    platform_name: Optional[str] = None  # 来自 join
    provider_name: Optional[str] = None  # 兼容旧
    # Rate: per 1M tokens
    free_input_price: float = 0
    free_output_price: float = 0
    paid_input_price: float = 0
    paid_output_price: float = 0
    created_at: datetime

    class Config:
        from_attributes = True


class PoolItemPriceUpdate(BaseModel):
    """Update a PoolItem's rate config"""
    free_input_price: Optional[float] = None
    free_output_price: Optional[float] = None
    paid_input_price: Optional[float] = None
    paid_output_price: Optional[float] = None


# ---------------- Model-level rates (deduplicated by model name) ----------------
class ModelRateOut(BaseModel):
    """One row per unique model name, aggregated from all platforms."""
    model: str
    input_price: float = 0
    output_price: float = 0
    in_pool: bool = False
    is_paid: bool = False  # True if any platform providing this model is marked is_paid


class ModelRateUpdate(BaseModel):
    """Update price for a model (applied to all its PoolItems)."""
    input_price: float = 0
    output_price: float = 0


class PoolBase(BaseModel):
    name: str
    display_name: Optional[str] = None
    strategy: str = "priority"  # priority/round_robin/weighted/random
    is_active: bool = True


class PoolCreate(PoolBase):
    items: List[PoolItemCreate] = Field(default_factory=list)


class PoolUpdate(BaseModel):
    name: Optional[str] = None
    display_name: Optional[str] = None
    strategy: Optional[str] = None
    is_active: Optional[bool] = None


class PoolOut(PoolBase):
    id: int
    created_at: datetime
    items: List[PoolItemOut] = Field(default_factory=list)

    class Config:
        from_attributes = True


# ---------------- ClientKey ----------------
class ClientKeyCreate(BaseModel):
    name: Optional[str] = None
    pool_id: Optional[int] = None
    allowed_models: List[str] = Field(default_factory=list)
    is_active: bool = True


class ClientKeyUpdate(BaseModel):
    name: Optional[str] = None
    pool_id: Optional[int] = None
    allowed_models: Optional[List[str]] = None
    is_active: Optional[bool] = None


class ClientKeyOut(BaseModel):
    id: int
    key: str
    name: Optional[str] = None
    pool_id: Optional[int] = None
    pool_name: Optional[str] = None
    allowed_models: List[str] = Field(default_factory=list)
    is_active: bool = True
    request_count: int = 0
    total_tokens: int = 0
    created_at: datetime
    last_used_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ---------------- RequestLog ----------------
class RequestLogOut(BaseModel):
    id: int
    client_key_id: Optional[int]
    pool_item_id: Optional[int]
    provider_id: Optional[int]  # 兼容旧数据
    platform_id: Optional[int] = None
    platform_key_id: Optional[int] = None
    # 客户端请求的 model（= pool.name，如 "auto"）
    model: str
    # 上游实际调用的模型名称（来自 PoolItem.model）
    upstream_model: Optional[str] = None
    # 所属模型池名称（来自 Pool.name）
    pool_name: Optional[str] = None
    request_id: str
    status: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    ttft_ms: float
    error_message: str
    ip_address: str
    is_stream: bool
    created_at: datetime

    @classmethod
    def from_orm_with_pool(cls, log, pool_item, pool) -> "RequestLogOut":
        """从 ORM 对象构造，附加 pool_item 和 pool 的字段"""
        upstream = pool_item.model if pool_item else None
        pool_nm = pool.name if pool else None
        return cls(
            id=log.id,
            client_key_id=log.client_key_id,
            pool_item_id=log.pool_item_id,
            provider_id=log.provider_id,
            platform_id=getattr(log, 'platform_id', None),
            platform_key_id=getattr(log, 'platform_key_id', None),
            model=log.model,
            upstream_model=upstream,
            pool_name=pool_nm,
            request_id=log.request_id,
            status=log.status,
            prompt_tokens=log.prompt_tokens,
            completion_tokens=log.completion_tokens,
            total_tokens=log.total_tokens,
            latency_ms=log.latency_ms,
            ttft_ms=log.ttft_ms,
            error_message=log.error_message,
            ip_address=log.ip_address,
            is_stream=log.is_stream,
            created_at=log.created_at,
        )

    class Config:
        from_attributes = True


class RequestLogDetail(RequestLogOut):
    user_agent: str
    request_body: str
    response_body: str


# ---------------- Stats ----------------
class DashboardStats(BaseModel):
    total_requests: int
    success_count: int
    failed_count: int
    success_rate: float
    total_tokens: int
    prompt_tokens: int
    completion_tokens: int
    avg_latency_ms: float
    avg_ttft_ms: float
    active_keys: int
    active_pools: int
    active_providers: int
    # 累计成本（根据 request_logs + pool_items 价格 + provider.is_paid 计算）
    free_cost: float = 0
    paid_cost: float = 0


class TimeSeriesPoint(BaseModel):
    date: str
    requests: int = 0
    success: int = 0
    failed: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    avg_latency_ms: float = 0
    avg_ttft_ms: float = 0


class ModelStatRow(BaseModel):
    model: str
    request_count: int
    success_count: int
    total_tokens: int
    avg_latency_ms: float


class DailyStatsOut(BaseModel):
    date: str
    request_count: int
    success_count: int
    failed_count: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    avg_latency_ms: float
    avg_ttft_ms: float

    class Config:
        from_attributes = True


# ---------------- 通用响应 ----------------
class ListResponse(BaseModel):
    """列表响应包装"""
    total: int
    items: List[Any]


class MessageResponse(BaseModel):
    message: str


# ── PlatformKey Health ──────────────────────────────────────────
class RateLimitWindow(BaseModel):
    """Single time window usage"""
    rpm: int = 0
    rpd: int = 0
    tpm: int = 0
    tpd: int = 0


class KeyHealthItem(BaseModel):
    """Single PlatformKey health status"""
    platform_key_id: int
    key_label: str = ""
    is_active: bool = True
    # Sliding window
    rate_window: RateLimitWindow
    # Cooldown
    cooldown_until: Optional[str] = None
    strike_count: int = 0
    penalty_score: int = 0
    effective_priority: int = 0


class PoolItemHealthItem(BaseModel):
    """Single PoolItem health status (all Keys under the platform)"""
    pool_item_id: int
    platform_id: int
    platform_name: str
    base_url: str
    model: str
    priority: int
    is_active: bool
    available_keys: List[KeyHealthItem] = Field(default_factory=list)


class PoolHealthOut(BaseModel):
    pool_id: int
    pool_name: str
    strategy: str
    items: List[PoolItemHealthItem] = Field(default_factory=list)


class HealthOverview(BaseModel):
    """Provider health overview"""
    pools: List[PoolHealthOut]
    sticky_sessions_active: int


class PlatformHealthKeyItem(BaseModel):
    """平台下的单个 Key 视图（聚合所有模型）"""
    platform_key_id: int
    key_label: str = ""
    is_active: bool = True
    rate_window: RateLimitWindow
    cooldown_until: Optional[str] = None
    strike_count: int = 0
    penalty_score: int = 0


class PlatformHealthItem(BaseModel):
    """Single platform health view"""
    platform_id: int
    platform_name: str
    base_url: str
    keys: List[PlatformHealthKeyItem] = Field(default_factory=list)


class PlatformsHealthOut(BaseModel):
    """Platform-grouped health overview (no model layer)"""
    platforms: List[PlatformHealthItem]
    sticky_sessions_active: int