"""代理路由 - OpenAI 兼容接口 + Anthropic /v1/messages

/v1/chat/completions : 代理聊天请求（流式 + 非流式）
/v1/messages         : Anthropic 格式代理（自动转 OpenAI 发给上游，再转回 Anthropic 响应）
/v1/models           : 列出可用 pool（作为 model 返回，需要客户端 Key）
"""
import asyncio
import json
import uuid

from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session, async_session
from app.services import proxy as proxy_svc
from app.services import provider_health as ph
from app.services.anthropic_compat import (
    AnthropicStreamConverter,
    anthropic_to_openai,
    extract_first_user_text,
    openai_to_anthropic,
)

router = APIRouter(prefix="/v1", tags=["proxy"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def _auth_header(request: Request) -> str:
    """兼容 OpenAI（Authorization: Bearer）与 Anthropic（x-api-key）两种鉴权头。"""
    auth = request.headers.get("authorization", "")
    if auth:
        return auth
    api_key = request.headers.get("x-api-key", "")
    if api_key:
        return f"Bearer {api_key}"
    return ""


def _anthropic_error_type(status_code: int) -> str:
    if status_code in (401, 403):
        return "authentication_error"
    if status_code == 429:
        return "rate_limit_error"
    if status_code == 404:
        return "not_found_error"
    if 400 <= status_code < 500:
        return "invalid_request_error"
    return "api_error"


@router.get("/models")
async def get_models(request: Request, session: AsyncSession = Depends(get_session)):
    """列出所有 active 的 pool 作为可用 model（支持 OpenAI / Anthropic 格式协商）"""
    client_key = await proxy_svc.authenticate_client(session, _auth_header(request))
    if not client_key:
        raise HTTPException(401, "Invalid client key")

    pools = await proxy_svc.list_available_models(session)

    # Anthropic 客户端发 anthropic-version header，返回 Anthropic 格式
    is_anthropic = "anthropic-version" in request.headers
    if is_anthropic:
        return {
            "object": "list",
            "data": [
                {"id": "auto", "display_name": "Auto (router picks the best available model)", "created_at": "2026-01-01T00:00:00Z"},
                *pools,
            ],
            "has_more": False,
            "first_id": "auto",
            "last_id": pools[-1]["id"] if pools else None,
        }
    return {"object": "list", "data": pools}


@router.post("/chat/completions")
async def chat_completions(request: Request, session: AsyncSession = Depends(get_session)):
    client_key = await proxy_svc.authenticate_client(session, _auth_header(request))
    if not client_key:
        raise HTTPException(401, "Invalid client key")

    body = await request.json()
    model = body.get("model")
    if not model:
        raise HTTPException(400, "model is required")
    if not proxy_svc.check_model_allowed(client_key, model):
        raise HTTPException(403, f"Model '{model}' not allowed for this key")

    pool = await proxy_svc.resolve_pool_for_key(session, client_key, model)
    if not pool:
        raise HTTPException(404, f"No active pool matching model '{model}'")

    # Sticky Session：解析
    ip = _client_ip(request)
    first_msg = extract_first_user_text(body)
    is_stream = body.get("stream", False)
    multi_turn = proxy_svc.is_multi_turn(body.get("messages", []))
    session_key = None
    sticky_platform_key_id = None
    if multi_turn and first_msg:
        session_key = proxy_svc.StickySessionManager.make_key(ip, first_msg)
        valid_ids = {item.platform_key_id for item in pool.pool_items if item.is_active and item.platform_key_id}
        resolved = proxy_svc.StickySessionManager.resolve(session_key, valid_ids)
        if resolved:
            sticky_platform_key_id = resolved[0]

    ua = request.headers.get("user-agent", "")
    request_id = str(uuid.uuid4())
    client_key_id = client_key.id
    extra_headers = {}

    if is_stream:
        code, gen, meta_container = await proxy_svc.proxy_stream_request(pool, body, sticky_platform_key_id)
        if code != 200:
            failure_meta = meta_container or {}
            error_message = failure_meta.get("error") or "All upstreams failed"
            log = proxy_svc.make_log(client_key_id, model, request_id, "failed", failure_meta or {
                "latency_ms": 0, "ttft_ms": 0, "error": error_message,
            }, ip=ip, ua=ua, request_body=json.dumps(body), is_stream=True)
            session.add(log)
            await proxy_svc.increment_key_usage(client_key_id, 0)
            await session.commit()
            return JSONResponse(status_code=code, content={"error": {"message": error_message}})

        async def stream_with_log():
            yield_buffer = []
            total_tokens = 0
            try:
                async for chunk in gen:
                    yield_buffer.append(chunk)
                    yield chunk
            finally:
                # 客户端提前断开连接会取消当前任务，导致下面的统计/落库 await
                # 被一并取消而静默丢失（无异常日志）。用 asyncio.shield 保护，
                # 确保这段收尾逻辑不受外层取消信号影响，能跑完。
                async def _finalize():
                    meta = meta_container or {}
                    total_tokens = meta.get("total_tokens", 0)
                    pk_id = meta.get("platform_key_id")
                    resolved_model = meta.get("model", model)
                    if pk_id and total_tokens > 0:
                        await ph.record_request(pk_id, resolved_model, total_tokens)
                    # Sticky Session：成功后绑定
                    if session_key and pk_id:
                        proxy_svc.StickySessionManager.bind(session_key, pk_id, resolved_model)
                    async with async_session() as s:
                        log = proxy_svc.make_log(
                            client_key_id, model, request_id, "success", meta,
                            ip=ip, ua=ua,
                            request_body=json.dumps(body),
                            response_body=b"".join(yield_buffer).decode("utf-8", errors="replace")[:5000],
                            is_stream=True,
                        )
                        s.add(log)
                        await s.commit()
                    await proxy_svc.increment_key_usage(client_key_id, total_tokens)

                await asyncio.shield(_finalize())

        return StreamingResponse(stream_with_log(), media_type="text/event-stream")

    else:
        code, resp_data, meta = await proxy_svc.proxy_json_request(pool, body, sticky_platform_key_id)
        log = proxy_svc.make_log(
            client_key_id, model, request_id,
            "success" if code == 200 else "failed",
            meta, ip=ip, ua=ua,
            request_body=json.dumps(body),
            response_body=json.dumps(resp_data)[:5000] if code == 200 else "",
            is_stream=False,
        )
        session.add(log)
        await session.commit()
        await proxy_svc.increment_key_usage(client_key_id, meta.get("total_tokens", 0))
        # Sticky Session：成功后绑定
        if code == 200 and session_key and meta.get("platform_key_id"):
            proxy_svc.StickySessionManager.bind(session_key, meta["platform_key_id"], model)
        # 注入响应头
        extra_headers = meta.get("headers", {})
        if code == 200:
            return JSONResponse(content=resp_data, headers=extra_headers)
        return JSONResponse(status_code=code, content=resp_data, headers=extra_headers)


# ---------- Anthropic /v1/messages 支持 ----------
# 协议转换逻辑集中在 app/services/anthropic_compat.py

@router.post("/messages")
async def anthropic_messages(request: Request, session: AsyncSession = Depends(get_session)):
    """Anthropic /v1/messages 端点：转换为 OpenAI 格式代理给上游，再转回 Anthropic 响应"""
    client_key = await proxy_svc.authenticate_client(session, _auth_header(request))
    if not client_key:
        raise HTTPException(401, "Invalid client key")

    body = await request.json()
    model = body.get("model")
    if not model:
        raise HTTPException(400, "model is required")
    if not proxy_svc.check_model_allowed(client_key, model):
        raise HTTPException(403, f"Model '{model}' not allowed for this key")

    pool = await proxy_svc.resolve_pool_for_key(session, client_key, model)
    if not pool:
        raise HTTPException(404, f"No active pool matching model '{model}'")

    # Sticky Session：解析
    ip = _client_ip(request)
    first_msg = extract_first_user_text(body)
    is_stream = bool(body.get("stream", False))
    multi_turn = proxy_svc.is_multi_turn(body.get("messages", []))
    session_key = None
    sticky_platform_key_id = None
    if multi_turn and first_msg:
        session_key = proxy_svc.StickySessionManager.make_key(ip, first_msg)
        valid_ids = {item.platform_key_id for item in pool.pool_items if item.is_active and item.platform_key_id}
        resolved = proxy_svc.StickySessionManager.resolve(session_key, valid_ids)
        if resolved:
            sticky_platform_key_id = resolved[0]

    ua = request.headers.get("user-agent", "")
    request_id = str(uuid.uuid4())
    client_key_id = client_key.id
    raw_request_body = json.dumps(body, ensure_ascii=False)
    openai_body = anthropic_to_openai(body)
    extra_headers = {}

    if is_stream:
        code, gen, meta_container = await proxy_svc.proxy_stream_request(pool, openai_body, sticky_platform_key_id)
        if code != 200:
            failure_meta = meta_container or {
                "latency_ms": 0,
                "ttft_ms": 0,
                "error": "upstream_error: all upstreams failed",
            }
            error_message = failure_meta.get("error") or "All upstreams failed"
            log = proxy_svc.make_log(
                client_key_id, model, request_id, "failed", failure_meta,
                ip=ip, ua=ua, request_body=raw_request_body, is_stream=True,
            )
            session.add(log)
            await proxy_svc.increment_key_usage(client_key_id, 0)
            await session.commit()
            return JSONResponse(
                status_code=code,
                content={
                    "type": "error",
                    "error": {"type": _anthropic_error_type(code), "message": error_message},
                },
            )

        async def stream_with_log():
            yield_buffer = []
            converter = AnthropicStreamConverter(model=model, request_id=request_id)
            try:
                start_event = converter.start()
                if start_event:
                    yield_buffer.append(start_event.encode("utf-8"))
                    yield start_event
                async for chunk in gen:
                    converted = converter.feed(chunk)
                    if converted:
                        yield_buffer.append(converted.encode("utf-8"))
                        yield converted
                tail = converter.finish()
                if tail:
                    yield_buffer.append(tail.encode("utf-8"))
                    yield tail
            finally:
                # 见上方 chat_completions 里的同款注释：用 asyncio.shield
                # 防止客户端提前断流时统计/落库被取消信号打断而静默丢失。
                async def _finalize():
                    meta = meta_container or {}
                    total_tokens = meta.get("total_tokens", 0)
                    pk_id = meta.get("platform_key_id")
                    resolved_model = meta.get("model", model)
                    if pk_id and total_tokens > 0:
                        await ph.record_request(pk_id, resolved_model, total_tokens)
                    if session_key and pk_id:
                        proxy_svc.StickySessionManager.bind(session_key, pk_id, resolved_model)
                    async with async_session() as s:
                        combined = b"".join(yield_buffer).decode("utf-8", errors="replace")[:5000]
                        log = proxy_svc.make_log(
                            client_key_id, model, request_id, "success", meta,
                            ip=ip, ua=ua, request_body=raw_request_body,
                            response_body=combined, is_stream=True,
                        )
                        s.add(log)
                        await s.commit()
                    await proxy_svc.increment_key_usage(client_key_id, total_tokens)

                await asyncio.shield(_finalize())

        return StreamingResponse(
            stream_with_log(),
            media_type="text/event-stream",
            headers={"x-request-id": request_id},
        )
    else:
        code, resp_data, meta = await proxy_svc.proxy_json_request(pool, openai_body, sticky_platform_key_id)
        log = proxy_svc.make_log(
            client_key_id, model, request_id,
            "success" if code == 200 else "failed",
            meta, ip=ip, ua=ua,
            request_body=raw_request_body,
            response_body=json.dumps(resp_data)[:5000] if code == 200 else "",
            is_stream=False,
        )
        session.add(log)
        await session.commit()
        await proxy_svc.increment_key_usage(client_key_id, meta.get("total_tokens", 0))
        if code == 200 and session_key and meta.get("platform_key_id"):
            proxy_svc.StickySessionManager.bind(session_key, meta["platform_key_id"], model)
        extra_headers = meta.get("headers", {})
        if code == 200:
            anthropic_resp = openai_to_anthropic(resp_data, model, request_id)
            return JSONResponse(content=anthropic_resp, headers=extra_headers)
        err_msg = (resp_data.get("error") or {}).get("message", "Proxy error")
        return JSONResponse(
            status_code=code,
            content={
                "type": "error",
                "error": {"type": _anthropic_error_type(code), "message": err_msg},
            },
            headers=extra_headers,
        )
