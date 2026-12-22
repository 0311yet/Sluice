"""鉴权相关单元测试"""
import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.config import settings
from app.middleware import verify_admin, admin_password_matches
from app.routers import auth


def _request(ip: str = "1.2.3.4") -> Request:
    return Request({"type": "http", "method": "POST", "path": "/admin/login", "headers": [], "client": (ip, 12345)})


def test_admin_password_matches(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", "s3cret")
    assert admin_password_matches("s3cret")
    assert not admin_password_matches("wrong")
    assert not admin_password_matches("")


def test_verify_admin_rejects_when_password_unset(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", "")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(verify_admin("anything"))
    assert exc.value.status_code == 401


def test_verify_admin_rejects_wrong_key(monkeypatch):
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", "s3cret")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(verify_admin("wrong"))
    assert exc.value.status_code == 401
    assert asyncio.run(verify_admin("s3cret")) == "s3cret"


def test_login_rate_limits_after_failures(monkeypatch):
    auth.reset_login_failures()
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", "s3cret")
    req = _request("9.9.9.9")
    for _ in range(auth.LOGIN_MAX_FAILURES):
        resp = asyncio.run(auth.login(auth.LoginRequest(password="bad"), req))
        assert resp.ok is False
    with pytest.raises(HTTPException) as exc:
        asyncio.run(auth.login(auth.LoginRequest(password="s3cret"), req))
    assert exc.value.status_code == 429
    # 其他 IP 不受影响
    ok = asyncio.run(auth.login(auth.LoginRequest(password="s3cret"), _request("8.8.8.8")))
    assert ok.ok is True
    assert ok.admin_key == "s3cret"
    auth.reset_login_failures()


def test_login_success_resets_failure_counter(monkeypatch):
    auth.reset_login_failures()
    monkeypatch.setattr(settings, "ADMIN_PASSWORD", "s3cret")
    req = _request("7.7.7.7")
    for _ in range(auth.LOGIN_MAX_FAILURES - 1):
        asyncio.run(auth.login(auth.LoginRequest(password="bad"), req))
    ok = asyncio.run(auth.login(auth.LoginRequest(password="s3cret"), req))
    assert ok.ok is True
    # 成功后计数清空，又能再失败 LOGIN_MAX_FAILURES 次
    for _ in range(auth.LOGIN_MAX_FAILURES):
        assert asyncio.run(auth.login(auth.LoginRequest(password="bad"), req)).ok is False
    auth.reset_login_failures()
