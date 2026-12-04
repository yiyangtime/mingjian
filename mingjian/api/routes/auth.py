"""登录、会话与用户管理。

会话令牌同时支持两种携带方式：
  · 浏览器：HttpOnly cookie（SameSite=Lax），前端不接触令牌原文；
  · 脚本 / OA 调用：Authorization: Bearer <token>。
用户管理接口只允许管理员访问，由 app.py 的鉴权中间件统一拦截。
"""
from __future__ import annotations

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from ...config import CFG
from ...services import auth as authsvc
from ...services import avatar as avatarsvc

router = APIRouter(tags=["登录与权限"])


def _token(request: Request) -> str:
    return authsvc.token_of(request.cookies.get(authsvc.COOKIE_NAME) or "",
                            request.headers.get("authorization") or "")


def _current(request: Request) -> dict:
    user = authsvc.resolve(_token(request))
    if not user:
        raise HTTPException(401, "未登录或登录已过期")
    return user


def _cookie(resp: JSONResponse, token: str) -> JSONResponse:
    resp.set_cookie(
        authsvc.COOKIE_NAME, token, path="/",
        max_age=max(1, int(CFG.auth_session_hours)) * 3600,
        httponly=True, samesite="lax", secure=CFG.auth_cookie_secure)
    return resp


@router.get("/api/auth/me")
def me(request: Request):
    """登录页与路由守卫共用：auth_enabled=false 时前端直接放行。"""
    if not CFG.auth_enabled:
        return {"enabled": False, "user": None}
    token = _token(request)
    return {"enabled": True, "user": authsvc.resolve(token) if token else None}


@router.post("/api/auth/login")
def login(request: Request, data: dict | None = Body(default=None)):
    data = data or {}
    try:
        out = authsvc.login(str(data.get("username") or ""),
                            str(data.get("password") or ""),
                            request.headers.get("user-agent") or "")
    except authsvc.TooManyTries as e:
        raise HTTPException(429, str(e))
    except ValueError as e:
        raise HTTPException(401, str(e))
    return _cookie(JSONResponse({"ok": True, "user": out["user"]}), out["token"])


@router.post("/api/auth/logout")
def logout(request: Request):
    authsvc.logout(_token(request))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(authsvc.COOKIE_NAME, path="/")
    return resp


@router.post("/api/auth/avatar")
def set_avatar(request: Request, data: dict | None = Body(default=None)):
    """本人更换头像；avatar 传空串恢复默认字母头像。"""
    me = _current(request)
    try:
        user = authsvc.set_avatar(me["id"], str(
            (data or {}).get("avatar") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "user": user}


@router.post("/api/auth/avatar/generate")
def generate_avatar(request: Request, data: dict | None = Body(default=None)):
    """按展示名与风格偏好生成头像方案；不落库，确认后由前端上传 JPEG。"""
    me = _current(request)
    try:
        spec = avatarsvc.generate(me, str((data or {}).get("hint") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "spec": spec}


@router.get("/api/users")
def list_users():
    return {"users": authsvc.list_users(),
            "roles": [{"value": r, "label": authsvc.ROLE_LABELS[r]} for r in authsvc.ROLES],
            "tasks": [{"value": k, "label": v} for k, v in authsvc.TASK_SCOPES.items()],
            "sources": [{"value": k, "label": v} for k, v in authsvc.SOURCE_SCOPES.items()]}


@router.post("/api/users")
def save_user(request: Request, data: dict | None = Body(default=None)):
    """action：save（缺省）/ toggle / delete；新建必须带口令。"""
    data = data or {}
    me = _current(request)
    action = str(data.get("action") or "save")
    uid = str(data.get("id") or "").strip()
    try:
        if action == "delete":
            authsvc.delete_user(uid, by_id=me["id"])
            return {"ok": True}
        if action == "toggle":
            if not uid:
                raise ValueError("缺少用户编号")
            return {"ok": True, "user": authsvc.set_enabled(
                uid, bool(data.get("enabled")), by_id=me["id"])}
        if action != "save":
            raise ValueError("不支持的操作")
        return {"ok": True, "user": authsvc.save_user(data, by_id=me["id"])}
    except ValueError as e:
        raise HTTPException(400, str(e))
