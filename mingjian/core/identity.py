"""请求身份上下文：审计署名随登录会话走。

登录中间件校验通过后把展示名写入 ContextVar，`store.add_audit` 默认读它；
后台线程（作业、调度）没有请求上下文，读到空串时再回退到调用方显式传入的
署名，最后才是「业务用户」。这样同一套记录既能标注真实操作人，也不会因为
脱离 HTTP 就写空。
"""
from __future__ import annotations

import contextvars

_actor: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mj_actor", default="")
# 登录用户的任务 / 数据源范围：由鉴权中间件写入，路由与作业参数读取。
# 未登录或关闭鉴权时为空，表示不限。
_scopes: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "mj_scopes", default=None)


def actor() -> str:
    return _actor.get()


def set_actor(name: str) -> contextvars.Token:
    return _actor.set(str(name or "").strip())


def reset_actor(token: contextvars.Token) -> None:
    try:
        _actor.reset(token)
    except (ValueError, RuntimeError):
        # 跨线程重置会报错；上下文本来就随线程结束销毁，忽略即可
        pass


def scopes() -> dict | None:
    """当前请求用户的 {"tasks": [...], "sources": [...]}；None 表示不限。"""
    val = _scopes.get()
    return dict(val) if isinstance(val, dict) else None


def set_scopes(value: dict | None) -> contextvars.Token:
    return _scopes.set(dict(value) if isinstance(value, dict) else None)


def reset_scopes(token: contextvars.Token) -> None:
    try:
        _scopes.reset(token)
    except (ValueError, RuntimeError):
        pass


def sources() -> list[str] | None:
    """当前用户可用的数据源；None 表示不限（未登录 / 关闭鉴权 / 管理员）。"""
    val = scopes()
    if val is None:
        return None
    srcs = val.get("sources")
    return [str(x) for x in srcs] if isinstance(srcs, list) else None
