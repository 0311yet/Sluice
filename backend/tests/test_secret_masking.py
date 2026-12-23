"""上游密钥必须在 API 响应里脱敏。

回归场景：FastAPI 用 response_model 构造响应时走的是 Pydantic 核心 schema，
不会调用模型上被覆盖的 `model_validate` 类方法。旧写法把脱敏放在
`PlatformKeyOut.model_validate` 里，于是 GET/POST/PUT /admin/platforms* 把
`pool_items` 用的上游 Key 原样回显了出来。脱敏改到 `field_serializer` 后，
不管实例怎么来的，序列化那一刻都会被替换。
"""
from datetime import datetime
from types import SimpleNamespace

from app.schemas import PlatformKeyOut, PlatformOut, ProviderOut

SECRET = "apk-cOXpBQ6rL4SjPssgWhRzWG0i94ujR5NIsaxQwDN6jNwva6di"
MASKED = SECRET[:4] + "..." + SECRET[-4:]


def _key(**over):
    base = dict(
        id=6,
        platform_id=4,
        api_key=SECRET,
        label="agnes-agent-plan",
        enabled=True,
        is_active=True,
        created_at=datetime(2026, 12, 22, 14, 5, 41),
    )
    base.update(over)
    return SimpleNamespace(**base)


def _platform():
    return SimpleNamespace(
        id=4,
        name="agnes",
        base_url="https://apihub.agnes-ai.com/v1",
        models=["agnes-3.0-flash", "agnes-3.0-pro"],
        is_paid=True,
        is_active=True,
        created_at=datetime(2026, 12, 22, 14, 5, 41),
        updated_at=datetime(2026, 12, 23, 12, 22, 9),
        platform_keys=[_key()],
    )


def _provider(**over):
    base = dict(
        id=1,
        name="legacy",
        base_url="https://example.com/v1",
        api_key=SECRET,
        models=[],
        is_active=True,
        is_paid=False,
        created_at=datetime(2026, 12, 1, 0, 0, 0),
        updated_at=datetime(2026, 12, 1, 0, 0, 0),
    )
    base.update(over)
    return SimpleNamespace(**base)


def test_platform_key_out_masks_when_validated_directly():
    out = PlatformKeyOut.model_validate(_key()).model_dump()
    assert out["api_key"] == MASKED
    assert SECRET not in str(out)


def test_platform_out_masks_nested_keys():
    # python 模式和 FastAPI 实际用的 json 模式都要覆盖
    for mode in (None, "json"):
        dumped = PlatformOut.model_validate(_platform()).model_dump(mode=mode)
        assert SECRET not in str(dumped), f"plaintext key leaked in mode={mode}"
        assert dumped["platform_keys"][0]["api_key"] == MASKED


def test_provider_out_masks_api_key():
    out = ProviderOut.model_validate(_provider()).model_dump()
    assert SECRET not in str(out)
    assert out["api_key"] == MASKED


def test_short_or_empty_keys_never_leak():
    for value in ("", "abc", "12345678"):
        out = PlatformKeyOut.model_validate(_key(api_key=value)).model_dump()
        assert out["api_key"] == "****"
        assert value not in out["api_key"] or value == ""


def test_masking_is_idempotent():
    # 已脱敏的值再走一遍不应被继续截断
    once = PlatformKeyOut.model_validate(_key()).model_dump()["api_key"]
    twice = PlatformKeyOut.model_validate(_key(api_key=once)).model_dump()["api_key"]
    assert once == twice == MASKED
