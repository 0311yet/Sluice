"""代理回退逻辑测试：上游 401/403/5xx 应切换下一个 Key，参数类 4xx 直接返回"""
import json
import pytest

from app.services import proxy as proxy_svc
from app.services import provider_health as ph


class FakeItem:
    def __init__(self, key_id: int, model: str = "test-model"):
        self.platform_key_id = key_id
        self.platform_id = key_id * 10
        self.platform_name = f"platform{key_id}"
        self.key_label = f"key{key_id}"
        self.pool_item_id = key_id
        self.model = model
        self.priority = 1
        self.weight = 1
        self.base_priority = 1
        self.base_url = f"https://upstream{key_id}.example/v1"
        self.api_key = f"sk-upstream-{key_id}"
        self.is_paid = False


class FakeResponse:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {
            "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
        }

    def json(self):
        return self._payload

    async def aread(self):
        return b""

    async def aclose(self):
        pass


class FakeAsyncClient:
    responses: list[FakeResponse] = []
    calls: list[dict] = []

    def __init__(self, timeout=None):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        FakeAsyncClient.calls.append({"url": url, "json": json, "headers": headers})
        return FakeAsyncClient.responses.pop(0)


class FakePool:
    def __init__(self):
        self.id = 1
        self.strategy = "priority"


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    ph.clear_platform_key_states()
    FakeAsyncClient.responses = []
    FakeAsyncClient.calls = []
    monkeypatch.setattr(proxy_svc.httpx, "AsyncClient", FakeAsyncClient)
    yield
    ph.clear_platform_key_states()


def _patch_order(monkeypatch, items):
    async def fake_ordered(pool, strategy, sticky=None):
        return items, 0
    monkeypatch.setattr(proxy_svc, "get_ordered_items", fake_ordered)


@pytest.mark.asyncio
async def test_upstream_401_falls_back_to_next_key(monkeypatch):
    items = [FakeItem(1), FakeItem(2)]
    _patch_order(monkeypatch, items)
    FakeAsyncClient.responses = [FakeResponse(401), FakeResponse(200)]

    code, data, meta = await proxy_svc.proxy_json_request(FakePool(), {"model": "test-model", "messages": []})

    assert code == 200
    assert data["choices"][0]["message"]["content"] == "ok"
    assert meta["platform_key_id"] == 2
    assert len(FakeAsyncClient.calls) == 2
    # 401 的 Key 被记入健康状态：惩罚 + 冷却
    state1 = ph.get_platform_key_state(1)
    assert state1.penalty_score == 2
    assert state1.is_in_cooldown()
    # 下一个请求直接跳过冷却中的 key-1
    _patch_order(monkeypatch, items)
    FakeAsyncClient.responses = [FakeResponse(200)]
    code2, _, meta2 = await proxy_svc.proxy_json_request(FakePool(), {"model": "test-model", "messages": []})
    assert code2 == 200
    assert meta2["platform_key_id"] == 2
    assert len(FakeAsyncClient.calls) == 3


@pytest.mark.asyncio
async def test_upstream_5xx_falls_back_and_penalizes(monkeypatch):
    _patch_order(monkeypatch, [FakeItem(1), FakeItem(2)])
    FakeAsyncClient.responses = [FakeResponse(500), FakeResponse(200)]

    code, _, meta = await proxy_svc.proxy_json_request(FakePool(), {"model": "test-model", "messages": []})

    assert code == 200
    assert meta["platform_key_id"] == 2
    state1 = ph.get_platform_key_state(1)
    assert state1.penalty_score == 1
    assert state1.is_in_cooldown()


@pytest.mark.asyncio
async def test_client_error_400_returned_without_fallback(monkeypatch):
    _patch_order(monkeypatch, [FakeItem(1), FakeItem(2)])
    FakeAsyncClient.responses = [FakeResponse(400, {"error": {"message": "bad request"}})]

    code, data, meta = await proxy_svc.proxy_json_request(FakePool(), {"model": "test-model", "messages": []})

    assert code == 400
    assert "upstream_4xx" in data["error"]["message"]
    assert len(FakeAsyncClient.calls) == 1
    assert meta["platform_key_id"] == 1
    assert not ph.get_platform_key_state(1).is_in_cooldown()


@pytest.mark.asyncio
async def test_all_upstreams_fail_returns_502(monkeypatch):
    _patch_order(monkeypatch, [FakeItem(1), FakeItem(2)])
    FakeAsyncClient.responses = [FakeResponse(401), FakeResponse(503)]

    code, data, meta = await proxy_svc.proxy_json_request(FakePool(), {"model": "test-model", "messages": []})

    assert code == 502
    assert "All upstreams failed" in data["error"]["message"]
    assert meta["prompt_tokens"] == 0


class FakeStreamResponse(FakeResponse):
    def __init__(self, status_code: int, chunks: list[bytes] | None = None):
        super().__init__(status_code)
        self._chunks = chunks or []

    async def aiter_bytes(self):
        for chunk in self._chunks:
            yield chunk


class FakeRequest:
    pass


class FakeStreamClient(FakeAsyncClient):
    def build_request(self, method, url, json=None, headers=None):
        return {"method": method, "url": url, "json": json, "headers": headers}

    async def send(self, request, stream=False):
        FakeAsyncClient.calls.append(request)
        return FakeAsyncClient.responses.pop(0)

    async def aclose(self):
        pass


@pytest.mark.asyncio
async def test_stream_upstream_503_falls_back(monkeypatch):
    monkeypatch.setattr(proxy_svc.httpx, "AsyncClient", FakeStreamClient)
    _patch_order(monkeypatch, [FakeItem(1), FakeItem(2)])
    payload = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\ndata: [DONE]\n\n'
    FakeAsyncClient.responses = [FakeStreamResponse(503), FakeStreamResponse(200, [payload])]

    code, gen, meta = await proxy_svc.proxy_stream_request(FakePool(), {"model": "test-model", "messages": [], "stream": True})
    assert code == 200
    assert meta["model"] == "test-model"
    collected = b"".join([chunk async for chunk in gen])
    assert collected == payload
    assert len(FakeAsyncClient.calls) == 2
    assert ph.get_platform_key_state(1).is_in_cooldown()
    assert ph.get_platform_key_state(2).penalty_score == 0  # 成功后不惩罚
