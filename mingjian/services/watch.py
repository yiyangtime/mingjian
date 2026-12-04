"""竞品页面监控：按频率抓取公开页面，按正文指纹判断变化。

边界：不做登录态、不执行脚本、不引入浏览器池；选择器只支持 tag / #id / .class
这类静态结构，失效时降级整页并记录原因；只存摘要与指纹，不存整页快照。
"""
from __future__ import annotations

import difflib
import logging
import os
import re
import socket
import threading
import uuid
from datetime import datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import urlsplit

from ..core import net
from ..core.textproc import cjk_count, clip, content_hash
from ..infra import push, store
from . import bodytext

LOG = logging.getLogger("mingjian.watch")

MIN_INTERVAL = 60                  # 分钟；低于这个频率对目标站点不礼貌
MAX_INTERVAL = 7 * 24 * 60
MAX_TARGETS = 20                   # 单个竞品可挂的监控页上限
MIN_CJK = 60

LEASE_KEY = "watch"
LEASE_TTL = 60


def validate(data: dict) -> dict:
    """校验并归一化监控目标；不合法直接抛 ValueError（接口转 400）。"""
    url = str((data or {}).get("url") or "").strip()
    if not url or not url.lower().startswith(("http://", "https://")):
        raise ValueError("请提供 http/https 开头的页面地址")
    if len(url) > 500:
        raise ValueError("页面地址过长")
    try:
        interval = int((data or {}).get("interval_min") or 1440)
    except Exception:
        raise ValueError("频率需为分钟数")
    if interval < MIN_INTERVAL:
        raise ValueError(f"检查频率不能高于每 {MIN_INTERVAL} 分钟一次")
    interval = min(interval, MAX_INTERVAL)
    selector = str((data or {}).get("selector") or "").strip()
    if len(selector) > 200:
        raise ValueError("选择器过长")
    if selector and not _PARTS.fullmatch(selector):
        raise ValueError("选择器只支持 tag / #id / .class，可用空格表示层级")
    kws = []
    for raw in str((data or {}).get("keywords") or "").replace("，", ",").split(","):
        w = raw.strip()
        if w and w not in kws and len(w) <= 20:
            kws.append(w)
        if len(kws) >= 10:
            break
    return {"url": url, "selector": selector, "interval_min": interval,
            "keywords": ",".join(kws)}


def add(entity_key: str, company: str, data: dict) -> dict:
    """新增监控目标：首次抓取立即建基线，不告警。"""
    clean = validate(data)
    if len(store.watch_targets(entity_key)) >= MAX_TARGETS:
        raise ValueError(f"每个竞品最多 {MAX_TARGETS} 个监控页")
    now = datetime.now()
    tid = "W" + uuid.uuid4().hex[:10]
    target = {
        "id": tid, "entity_key": entity_key, "company": company,
        "url": clean["url"], "selector": clean["selector"],
        "interval_min": clean["interval_min"], "keywords": clean["keywords"],
        "enabled": 1,
        "next_run_at": _fmt(now + timedelta(minutes=clean["interval_min"])),
        "last_run_at": "", "last_status": "new", "last_error": "",
        "created_at": _fmt(now), "updated_at": _fmt(now),
    }
    store.add_watch_target(target)
    result = run_check(target)
    return {**target, **result}


def update(tid: str, data: dict) -> dict:
    target = store.get_watch_target(tid)
    if not target:
        raise KeyError("找不到该监控目标")
    fields: dict = {}
    if "enabled" in (data or {}):
        fields["enabled"] = 1 if data.get("enabled") else 0
    if any(k in (data or {}) for k in ("url", "selector", "interval_min", "keywords")):
        merged = {**target, **(data or {})}
        clean = validate(merged)
        fields.update(clean)
        if clean["url"] != target["url"] or clean["selector"] != target["selector"]:
            # 地址或选择器变了：旧快照不能当基线，下一轮重新建
            fields["last_status"] = "new"
    if not fields:
        return target
    fields["updated_at"] = _fmt(datetime.now())
    store.update_watch_target(tid, fields)
    return store.get_watch_target(tid) or target


def run_check(target: dict, *, fetcher=None, sender=None) -> dict:
    """抓取一次并判断变化；fetcher / sender 供自测注入，默认走真实网络与推送。"""
    tid = str(target.get("id") or "")
    url = str(target.get("url") or "")
    fetcher = fetcher or (lambda u: net.fetch(u, timeout=20).text)
    sender = sender or push.send_all
    if not url:
        return {"status": "error", "error": "缺少页面地址"}
    try:
        html = fetcher(url)
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        store.finish_watch_target(tid, "error", msg)
        return {"status": "error", "error": msg}
    text, note = page_text(html, str(target.get("selector") or ""))
    if cjk_count(text) < MIN_CJK:
        msg = note or "页面没有读到足够正文"
        store.finish_watch_target(tid, "error", msg)
        return {"status": "error", "error": msg}
    digest = content_hash(text)
    excerpt = _excerpt(text)
    prev = store.last_watch_snapshot(tid)
    now = _fmt(datetime.now())

    if not prev:
        store.add_watch_snapshot({"target_id": tid, "run_at": now, "content_hash": digest,
                                  "title": "", "excerpt": excerpt, "diff_excerpt": "",
                                  "changed": 0, "note": note or "建立基线"})
        store.finish_watch_target(tid, "baseline")
        return {"status": "baseline", "excerpt": excerpt, "note": note}

    if prev.get("content_hash") == digest:
        store.finish_watch_target(tid, "unchanged")
        return {"status": "unchanged", "excerpt": excerpt}

    diff = _diff(prev.get("excerpt") or "", excerpt)
    kws = [k for k in str(target.get("keywords") or "").split(",") if k]
    hit = [k for k in kws if k in text]
    if kws and not hit:
        # 变化未命中关注词：更新基线但不告警，避免导航、时间戳之类噪音
        store.add_watch_snapshot({"target_id": tid, "run_at": now, "content_hash": digest,
                                  "title": "", "excerpt": excerpt, "diff_excerpt": diff,
                                  "changed": 0, "note": "变化未命中关注词"})
        store.finish_watch_target(tid, "unchanged")
        return {"status": "unchanged", "excerpt": excerpt, "note": "变化未命中关注词"}
    store.add_watch_snapshot({"target_id": tid, "run_at": now, "content_hash": digest,
                              "title": "", "excerpt": excerpt, "diff_excerpt": diff,
                              "changed": 1, "note": note})
    title = f"监控变化：{target.get('company') or ''} {_host(url)}".strip()
    body = f"{url}\n\n{diff or clip(text, 400)}"
    try:
        results = sender(title, body) or []
    except Exception as e:  # 推送失败不影响变化落库
        results = [{"ok": False, "error": f"{type(e).__name__}: {e}"}]
    if not results:
        store.finish_watch_target(tid, "changed", "已记录变化；未配置启用中的推送渠道")
    else:
        ok = sum(1 for r in results if r.get("ok"))
        store.finish_watch_target(tid, "changed", "" if ok else "变化已记录；推送全部失败")
    return {"status": "changed", "excerpt": excerpt, "diff": diff, "keywords": hit}


def page_text(html: str, selector: str = "") -> tuple[str, str]:
    """取页面正文：有选择器先按选择器取，未命中降级整页并给出原因。"""
    if selector:
        try:
            text = _select_text(html, selector)
        except Exception:
            text = ""
        if cjk_count(text) >= MIN_CJK:
            return text, "选择器命中"
        fallback, _ = bodytext.extract(html, "")
        return fallback, "选择器未命中，已降级整页"
    text, _ = bodytext.extract(html, "")
    return text, ""


def check_now(target: dict) -> dict | None:
    """手动检查：先推进 next_run_at 再抓一次；返回 None 表示已被别的进程领取。"""
    now = datetime.now()
    nxt = _fmt(now + timedelta(minutes=int(target.get("interval_min") or 1440)))
    expect = str(target.get("next_run_at") or "")
    if not store.claim_watch_target(target["id"], expect, nxt, _fmt(now)):
        return None
    return run_check(target)


def tick(now: datetime | None = None) -> int:
    """检查到期目标，返回本次抓取条数；多副本靠租约与条件更新避免重复。"""
    holder = _HOLDER
    try:
        if not store.acquire_lease(LEASE_KEY, holder, LEASE_TTL):
            return 0
    except Exception as e:
        LOG.warning("监控租约获取失败：%s", e)
        return 0
    now = now or datetime.now()
    now_text = _fmt(now)
    try:
        due = store.due_watch_targets(now_text)
    except Exception as e:
        LOG.warning("读取监控目标失败：%s", e)
        return 0
    fired = 0
    for t in due:
        nxt = _fmt(now + timedelta(minutes=int(t.get("interval_min") or 1440)))
        try:
            if not store.claim_watch_target(t["id"], str(t.get("next_run_at") or ""), nxt, now_text):
                continue
            run_check(t)
            fired += 1
        except Exception as e:
            LOG.warning("监控检查失败 %s：%s", t.get("id"), e)
    return fired


# ---------------- 选择器（std lib 最小实现） ----------------

_PARTS = re.compile(
    r"^(?:[a-zA-Z][\w-]*)?(?:#[\w-]+)?(?:\.[\w-]+)*(?: (?:[a-zA-Z][\w-]*)?(?:#[\w-]+)?(?:\.[\w-]+)*)*$")
_PART = re.compile(
    r"^(?P<tag>[a-zA-Z][\w-]*)?(?:#(?P<id>[\w-]+))?(?P<cls>(?:\.[\w-]+)*)$")
_VOID = {"br", "img", "meta", "link", "input", "hr", "source", "area", "base",
         "col", "embed", "param", "track", "wbr"}
_SKIP = {"script", "style", "noscript", "template", "svg", "head", "title"}


class _El:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag: str, attrs: dict, children: list):
        self.tag, self.attrs, self.children = tag, attrs, children


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _El("#root", {}, [])
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        el = _El(tag, dict(attrs), [])
        self.stack[-1].children.append(el)
        if tag not in _VOID:
            self.stack.append(el)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_El(tag, dict(attrs), []))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        if not data.strip() or any(el.tag in _SKIP for el in self.stack):
            return
        self.stack[-1].children.append(data)


def _parse_part(part: str) -> tuple[str, str, list[str]]:
    m = _PART.match(part)
    if not m:
        raise ValueError("选择器不合法")
    return m.group("tag") or "", m.group("id") or "", \
        [c for c in (m.group("cls") or "").split(".") if c]


def _matches(el: _El, part: str) -> bool:
    tag, ident, classes = _parse_part(part)
    if tag and el.tag != tag.lower():
        return False
    if ident and el.attrs.get("id") != ident:
        return False
    have = set((el.attrs.get("class") or "").split())
    return all(c in have for c in classes)


def _walk_children(el: _El):
    for child in el.children:
        if isinstance(child, _El):
            yield child


def _select(el: _El, parts: list[str]) -> list[_El]:
    if not parts or not _matches(el, parts[0]):
        return []
    if len(parts) == 1:
        return [el]
    out: list[_El] = []
    for child in _walk_children(el):
        out.extend(_select(child, parts[1:]))
    return out


def _find(el: _El, parts: list[str]) -> list[_El]:
    out = _select(el, parts)
    for child in _walk_children(el):
        out.extend(_find(child, parts))
    return out


def _text_of(el: _El) -> str:
    chunks: list[str] = []

    def walk(node: _El) -> None:
        for child in node.children:
            if isinstance(child, str):
                chunks.append(child.strip())
            elif child.tag not in _SKIP:
                walk(child)

    walk(el)
    return "\n".join(c for c in chunks if c)


def _select_text(html: str, selector: str) -> str:
    tree = _Tree()
    tree.feed(html or "")
    parts = selector.split()
    nodes = _find(tree.root, parts)
    return "\n".join(_text_of(n) for n in nodes)


# ---------------- 工具 ----------------

def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _host(url: str) -> str:
    try:
        return urlsplit(url).netloc
    except Exception:
        return ""


def _excerpt(text: str, limit: int = 4000) -> str:
    return (text or "").strip()[:limit]


def _diff(old: str, new: str, limit: int = 8) -> str:
    old_lines = [ln.strip() for ln in (old or "").split("\n") if ln.strip()]
    new_lines = [ln.strip() for ln in (new or "").split("\n") if ln.strip()]
    out: list[str] = []
    for line in difflib.unified_diff(old_lines, new_lines, lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line[:1] in ("+", "-"):
            out.append(line)
        if len(out) >= limit:
            break
    return clip(" / ".join(out), 600)


# ---------------- 后台线程 ----------------

_thread: threading.Thread | None = None
_lock = threading.Lock()
_stop = threading.Event()
_HOLDER = f"{socket.gethostname()}:{os.getpid()}:watch:{uuid.uuid4().hex[:4]}"


def start(interval: int = 30) -> bool:
    global _thread
    with _lock:
        if _thread is not None and _thread.is_alive():
            return False
        _stop.clear()

        def loop() -> None:
            while not _stop.is_set():
                try:
                    tick()
                except Exception as e:  # noqa: BLE001
                    LOG.warning("监控循环异常：%s", e)
                if _stop.wait(max(10, int(interval))):
                    break

        _thread = threading.Thread(
            target=loop, name="mingjian-watch", daemon=True)
        _thread.start()
    return True


def stop() -> None:
    global _thread
    with _lock:
        _stop.set()
        _thread = None
    try:
        store.release_lease(LEASE_KEY, _HOLDER)
    except Exception:  # noqa: BLE001
        pass


def running() -> bool:
    return _thread is not None and _thread.is_alive()
