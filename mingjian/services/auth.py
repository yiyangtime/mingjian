"""登录与权限：用户、口令、会话与角色判定。

设计约束：
  · 口令用 PBKDF2-SHA256 加盐摘要存储，库里没有明文，日志里也不打印；
  · 会话只存令牌的 SHA-256，浏览器 cookie / Bearer 里才是原文，
    数据库被拷走也拿不到可用会话；
  · 角色由低到高：viewer（只读）< analyst（发起任务、写入）< admin（配置与用户管理）；
  · 首次启动没有用户时自动建 admin，初始口令取 MINGJIAN_ADMIN_PASSWORD，
    未配置则用内置默认值并在启动日志里提示尽快修改；
  · 连续输错口令会短暂锁定，避免内网被顺手撞库；
  · 头像只收 PNG/JPEG/WebP 的 data URL 且限制体积，避免把库撑大。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta

from ..config import CFG
from ..infra import store

ROLES = ("viewer", "analyst", "admin")
ROLE_LABELS = {"viewer": "只读", "analyst": "分析师", "admin": "管理员"}
ROLE_RANK = {"viewer": 1, "analyst": 2, "admin": 3}

# 任务级授权：任务域与 API 前缀一一对应；空列表 = 未授权，scopes 缺省 = 全部
TASK_SCOPES = {
    "company": "企业洞察",
    "policy": "政策雷达",
    "competitor": "竞品追踪",
    "metrics": "指标透视",
    "research": "研究助理",
    "governance": "运行治理",
}
_TASK_PREFIXES = (
    ("/api/company", "company"),
    ("/api/policy-radar", "policy"),
    ("/api/competitor-tracking", "competitor"),
    ("/api/metric-insight", "metrics"),
    ("/api/research-assistant", "research"),
    ("/api/governance", "governance"),
)

# 数据源级授权：采集通道与外部接口；空列表 = 不可用，scopes 缺省 = 全部
SOURCE_SCOPES = {
    "announcement": "巨潮公告",
    "news": "资讯检索",
    "gov": "政府站点",
    "industry": "工商登记",
}

# 采集类任务（企业洞察 / 竞品追踪）至少需要一路公告或资讯通道
INSIGHT_SOURCES = ("announcement", "news")


def insight_ready(srcs) -> bool:
    """数据源范围是否足以发起采集类任务；None 表示不限。"""
    return srcs is None or any(s in srcs for s in INSIGHT_SOURCES)


DEFAULT_ADMIN = "admin"
DEFAULT_ADMIN_PASSWORD = "mingjian@2026"
COOKIE_NAME = "mj_session"

_ITER = 120_000
MAX_FAILS = 5
FAIL_WINDOW = 300          # 秒；窗口内连续失败达到上限就暂时拒绝
MAX_AVATAR_BYTES = 300_000
_AVATAR_RE = re.compile(
    r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/]+={0,2})")
_fails: dict[str, list[float]] = {}

# 无需登录即可访问的接口：登录页要读会话状态，健康检查给探针用
_PUBLIC_PATHS = {
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/governance/health",
}


class TooManyTries(ValueError):
    """连续输错口令过多，暂时锁定。"""


# ---------------------------------------------------------------- 口令与会话

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), bytes.fromhex(salt), _ITER)
    return f"pbkdf2_sha256${_ITER}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, want = (stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac(
            "sha256", (password or "").encode("utf-8"), bytes.fromhex(salt), int(iterations))
        return hmac.compare_digest(got.hex(), want)
    except (TypeError, ValueError):
        return False


def new_token() -> tuple[str, str]:
    """返回（cookie 原文, 入库摘要）。摘要用 SHA-256 足够，令牌本身是随机 256 位。"""
    raw = secrets.token_urlsafe(32)
    return raw, session_token(raw)


def session_token(raw: str) -> str:
    return hashlib.sha256((raw or "").encode("utf-8")).hexdigest()


def token_of(cookie: str = "", authorization: str = "") -> str:
    """从 Authorization: Bearer 或 cookie 取令牌原文；两者都有时以 Bearer 为准。"""
    auth = (authorization or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return (cookie or "").strip()


def public_user(row: dict) -> dict:
    role = str(row.get("role") or "viewer")
    return {
        "id": row.get("id", ""),
        "username": row.get("username", ""),
        "name": row.get("name") or row.get("username", ""),
        "avatar": row.get("avatar") or "",
        "role": role,
        "role_label": ROLE_LABELS.get(role, role),
        "scopes": effective_scopes(row),
        "enabled": bool(row.get("enabled", 1)),
        "last_login_at": row.get("last_login_at") or "",
    }


# ---------------------------------------------------------------- 任务与数据源授权

def parse_scopes(raw) -> dict:
    """容错读取：返回 {"tasks": list|None, "sources": list|None}，None 表示该层未限制。"""
    if isinstance(raw, dict):
        data = raw
    else:
        try:
            data = json.loads(str(raw or "") or "{}")
        except (TypeError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    out: dict = {}
    for key, allowed in (("tasks", TASK_SCOPES), ("sources", SOURCE_SCOPES)):
        val = data.get(key)
        out[key] = ([str(x) for x in val if str(x) in allowed]
                    if isinstance(val, list) else None)
    return out


def effective_scopes(row: dict) -> dict:
    """用户对外可见的权限范围：管理员恒为全部；未配置的层视为全部。"""
    if str(row.get("role") or "") == "admin":
        return {"tasks": list(TASK_SCOPES), "sources": list(SOURCE_SCOPES)}
    parsed = parse_scopes(row.get("scopes"))
    return {
        "tasks": parsed["tasks"] if parsed["tasks"] is not None else list(TASK_SCOPES),
        "sources": (parsed["sources"] if parsed["sources"] is not None
                    else list(SOURCE_SCOPES)),
    }


def task_scope(path: str) -> str | None:
    """API 路径 → 任务域；配置类接口不由任务级授权管。"""
    p = str(path or "")
    for prefix, task in _TASK_PREFIXES:
        if p == prefix or p.startswith(prefix + "/"):
            return task
    return None


def task_allowed(user: dict, task: str) -> bool:
    if str(user.get("role") or "") == "admin":
        return True
    return task in effective_scopes(user)["tasks"]


def _clean_scopes(value, role: str) -> str:
    """校验并规范化权限范围；管理员不落限制（恒为全部）。"""
    if role == "admin":
        return ""
    data = value if isinstance(value, dict) else {}
    out: dict = {}
    for key, allowed, label in (("tasks", TASK_SCOPES, "任务权限"),
                                ("sources", SOURCE_SCOPES, "数据源权限")):
        raw = data.get(key)
        if not isinstance(raw, list):
            raise ValueError(f"{label}格式不合法")
        unknown = [str(x) for x in raw if str(x) not in allowed]
        if unknown:
            raise ValueError(f"未知的{label}：{'、'.join(unknown[:3])}")
        picked = {str(x) for x in raw}
        out[key] = [k for k in allowed if k in picked]
    if not out["tasks"]:
        raise ValueError("至少保留一项任务权限")
    return json.dumps(out, ensure_ascii=False)


# ---------------------------------------------------------------- 角色

def role_at_least(role: str, need: str) -> bool:
    return ROLE_RANK.get(role or "", 0) >= ROLE_RANK.get(need or "", 99)


def required_role(method: str, path: str) -> str | None:
    """按方法与路径给出最低角色；None 表示公开接口。"""
    if path in _PUBLIC_PATHS:
        return None
    if path in ("/api/auth/avatar", "/api/auth/avatar/generate"):
        # 本人换头像 / 生成方案：只读也能操作自己的
        return "viewer"
    if path == "/api/users" or path.startswith("/api/users/") or path.startswith("/api/access/"):
        return "admin"
    if str(method or "").upper() in ("GET", "HEAD", "OPTIONS"):
        return "viewer"
    return "analyst"


# ---------------------------------------------------------------- 初始化

def bootstrap() -> dict | None:
    """没有用户时建管理员；返回初始口令信息供启动日志提示，已有用户则返回 None。"""
    if store.count_users():
        return None
    password = os.environ.get(
        "MINGJIAN_ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
    create_user({"username": DEFAULT_ADMIN, "name": "系统管理员",
                 "role": "admin", "password": password})
    return {"username": DEFAULT_ADMIN, "password": password,
            "default": not bool(os.environ.get("MINGJIAN_ADMIN_PASSWORD"))}


# ---------------------------------------------------------------- 登录 / 会话

def _throttle(username: str) -> None:
    now = time.time()
    recent = [t for t in _fails.get(username, []) if now - t < FAIL_WINDOW]
    _fails[username] = recent
    if len(recent) >= MAX_FAILS:
        raise TooManyTries("登录尝试过多，请 5 分钟后再试")


def _note_fail(username: str) -> None:
    _fails.setdefault(username, []).append(time.time())


def login(username: str, password: str, user_agent: str = "") -> dict:
    name = (username or "").strip().lower()
    _throttle(name)
    row = store.get_user(name)
    if not row or not int(row.get("enabled") or 0) or not verify_password(
            password, row.get("password_hash") or ""):
        _note_fail(name)
        raise ValueError("用户名或口令不正确")
    _fails.pop(name, None)
    raw, sid = new_token()
    expires = (datetime.now() + timedelta(hours=max(1, int(CFG.auth_session_hours)))
               ).strftime("%Y-%m-%d %H:%M:%S")
    store.purge_expired_sessions(store.now())
    store.create_session(sid, row["id"], expires, (user_agent or "")[:200])
    store.touch_login(row["id"])
    row["last_login_at"] = store.now()
    return {"token": raw, "expires_at": expires, "user": public_user(row)}


def resolve(raw: str) -> dict | None:
    """令牌原文 → 用户；过期、停用、删号都按未登录处理。"""
    if not raw:
        return None
    session = store.get_session(session_token(raw))
    if not session:
        return None
    if str(session.get("expires_at") or "") <= store.now():
        store.delete_session(session["id"])
        return None
    row = store.get_user_by_id(str(session.get("user_id") or ""))
    if not row or not int(row.get("enabled") or 0):
        return None
    return public_user(row)


def logout(raw: str) -> None:
    if raw:
        store.delete_session(session_token(raw))


# ---------------------------------------------------------------- 用户管理

def _clean_username(value: str) -> str:
    name = (value or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9._-]{3,32}", name):
        raise ValueError("用户名需 3-32 位，仅限小写字母、数字、点、下划线或短横线")
    return name


def _clean_password(value: str) -> str:
    if len(value or "") < 6:
        raise ValueError("口令至少 6 位")
    return value


def _clean_role(value: str) -> str:
    role = (value or "").strip().lower()
    if role not in ROLES:
        raise ValueError("角色只能是 viewer / analyst / admin")
    return role


def _clean_avatar(value: str) -> str:
    """校验 data URL：只收位图、大小受限、文件头与声明类型一致；空串表示清空。"""
    raw = (value or "").strip()
    if not raw:
        return ""
    m = _AVATAR_RE.fullmatch(raw)
    if not m:
        raise ValueError("头像需为 PNG / JPEG / WebP 的 data URL")
    try:
        data = base64.b64decode(m.group(2), validate=True)
    except ValueError:
        raise ValueError("头像编码不合法") from None
    if len(data) > MAX_AVATAR_BYTES:
        raise ValueError("头像不能超过 300 KB")
    kind = m.group(1)
    if kind == "png" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("图片内容与格式不一致")
    if kind == "jpeg" and not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("图片内容与格式不一致")
    if kind == "webp" and not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        raise ValueError("图片内容与格式不一致")
    return raw


def create_user(data: dict) -> dict:
    username = _clean_username(str(data.get("username") or ""))
    if store.get_user(username):
        raise ValueError("用户名已存在")
    password = _clean_password(str(data.get("password") or ""))
    role = _clean_role(str(data.get("role") or "analyst"))
    scopes = _clean_scopes(
        data.get("scopes"), role) if "scopes" in data else ""
    row = {
        "id": "U" + uuid.uuid4().hex[:12],
        "username": username,
        "name": str(data.get("name") or "").strip() or username,
        "role": role,
        "scopes": scopes,
        "password_hash": hash_password(password),
        "enabled": bool(data.get("enabled", True)),
    }
    store.create_user(row)
    return public_user({**row, "last_login_at": ""})


def list_users() -> list[dict]:
    return [public_user(r) for r in store.list_users()]


def save_user(data: dict, by_id: str = "") -> dict:
    """新增或修改用户；当前登录账号不能被停用或降级，避免把自己锁在门外。"""
    uid = str(data.get("id") or "").strip()
    if not uid:
        return create_user(data)
    row = store.get_user_by_id(uid)
    if not row:
        raise ValueError("用户不存在")
    role = _clean_role(str(data.get("role") or row.get("role") or "analyst"))
    enabled = bool(data.get("enabled", row.get("enabled", True)))
    if uid == by_id and (role != "admin" or not enabled):
        raise ValueError("不能停用或降级当前登录账号")
    if row.get("role") == "admin" and int(row.get("enabled") or 0):
        if (role != "admin" or not enabled) and store.count_admins() <= 1:
            raise ValueError("至少保留一个启用的管理员")
    name = str(data.get("name") or row.get("name")
               or row.get("username") or "").strip()
    fields: dict = {"name": name or row["username"], "role": role,
                    "enabled": 1 if enabled else 0}
    if "scopes" in data:
        fields["scopes"] = _clean_scopes(data.get("scopes"), role)
    elif role == "admin":
        fields["scopes"] = ""          # 提为管理员即恢复全部权限，避免降级后残留旧限制
    password = str(data.get("password") or "")
    if password:
        fields["password_hash"] = hash_password(_clean_password(password))
    store.update_user(uid, **fields)
    if password:
        store.delete_user_sessions(uid)       # 重置口令后旧会话全部失效
    return public_user(store.get_user_by_id(uid) or row)


def set_enabled(uid: str, enabled: bool, by_id: str = "") -> dict:
    return save_user({"id": uid, "enabled": enabled}, by_id=by_id)


def set_avatar(uid: str, value: str) -> dict:
    """本人更换头像；传空串恢复默认字母头像。"""
    row = store.get_user_by_id(uid)
    if not row:
        raise ValueError("用户不存在")
    store.update_user(uid, avatar=_clean_avatar(value))
    return public_user(store.get_user_by_id(uid) or row)


def delete_user(uid: str, by_id: str = "") -> None:
    row = store.get_user_by_id(uid)
    if not row:
        raise ValueError("用户不存在")
    if uid == by_id:
        raise ValueError("不能删除当前登录账号")
    if row.get("role") == "admin" and int(row.get("enabled") or 0) and store.count_admins() <= 1:
        raise ValueError("至少保留一个启用的管理员")
    store.delete_user(uid)
