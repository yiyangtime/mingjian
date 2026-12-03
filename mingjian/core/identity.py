"""请求身份上下文：审计署名随登录会话走。

登录中间件校验通过后把展示名写入 ContextVar，`store.add_audit` 默认读它；
后台线程（作业、调度）没有请求上下文，读到空串时再回退到调用方显式传入的
署名，最后才是「业务用户」。这样同一套记录既能标注真实操作人，也不会因为
脱离 HTTP 就写空。
"""
from __future__ import annotations

import contextvars

_actor: contextvars.ContextVar[str] = contextvars.ContextVar("mj_actor", default="")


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
