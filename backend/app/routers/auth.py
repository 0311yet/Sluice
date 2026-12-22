"""登录验证路由：校验 admin key"""
import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.config import settings
from app.middleware import admin_password_matches, get_admin_key_optional

router = APIRouter(tags=["auth"])

# ── 登录失败限速（进程内存，单 worker 足够；多 worker 需换成共享存储）──────
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
_login_failures: dict[str, deque] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _prune(ip: str, now: float) -> deque:
    q = _login_failures[ip]
    while q and now - q[0] > LOGIN_WINDOW_SECONDS:
        q.popleft()
    return q


def reset_login_failures() -> None:
    """测试用"""
    _login_failures.clear()


class LoginRequest(BaseModel):
    password: str


class LoginResponse(BaseModel):
    ok: bool
    admin_key: str = ""


@router.post("/admin/login", response_model=LoginResponse)
async def login(data: LoginRequest, request: Request):
    """登录：密码正确返回 admin key（用于前端存 localStorage + 后续 X-Admin-Key header）"""
    ip = _client_ip(request)
    now = time.time()
    failures = _prune(ip, now)
    if len(failures) >= LOGIN_MAX_FAILURES:
        retry_after = int(LOGIN_WINDOW_SECONDS - (now - failures[0])) + 1
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts, try again later",
            headers={"Retry-After": str(max(retry_after, 1))},
        )
    if admin_password_matches(data.password):
        _login_failures.pop(ip, None)
        return LoginResponse(ok=True, admin_key=settings.ADMIN_PASSWORD)
    failures.append(now)
    return LoginResponse(ok=False, admin_key="")


@router.get("/admin/verify", response_model=LoginResponse)
async def verify(admin_key: str = Depends(get_admin_key_optional)):
    """校验已存的 admin key 是否有效（前端启动时调用）"""
    if admin_password_matches(admin_key or ""):
        return LoginResponse(ok=True, admin_key=admin_key)
    return LoginResponse(ok=False)
