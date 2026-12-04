"""
持久层。默认连本地 SQLite，可通过 db_url 切到 PostgreSQL / MySQL：
十八张表对应需求文档里"可追溯"的最小集合：

entities    公司实体（一次解析，长期复用）
runs        每次运行的元信息（谁、何时、参数、统计）
documents   采集到的每一份材料（原始 URL、发布时间、正文、证据等级）
facts       从材料中抽出的每一条事实（含证据句、置信度、来源文档）
snapshots   每次运行的事实快照（用于下次做变化比对）
audit       人工操作留痕（确认/修正/驳回）
run_events  执行过程事件（步骤/日志），服务重启后仍能回放
checkpoints 步骤级检查点（断点续跑只重跑未完成的步骤）
schedules   定时任务定义（每天/每周，由 serve 进程执行）
subjects    非上市主体自述档案（我方基线，标注为企业自述）
memory      跨运行记忆（事实摘要、判断口径、偏好），带引用与命中计数
settings    运行期配置（模型接入等），值为 JSON 原文
users       登录用户（角色：只读 / 分析师 / 管理员），口令只存摘要
sessions    登录会话（只存令牌摘要与过期时间，cookie 里才是原文）
watch_targets   页面监控目标（URL / 选择器 / 频率）
watch_snapshots 监控快照（只在建基线或变化时落一条）

关键约束：facts 必须挂 doc_id，documents 必须留 url。没有来源的事实不入库。
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import threading
import time
import uuid
from contextlib import contextmanager

from ..config import DB_PATH, DB_URL
from ..core import identity
from . import db as dbmod
from . import schema as schemadef

_local = threading.local()

# 进程身份：多副本 / 滚动重启时区分“谁在跑”。同一进程内保持不变。
WORKER_ID = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT UNIQUE,               -- 归一化后的查询名
  name TEXT,                     -- 用户输入
  short_name TEXT,
  full_name TEXT,
  code TEXT,
  org_id TEXT,
  market TEXT,
  resolved_by TEXT,
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  id TEXT PRIMARY KEY,
  entity_key TEXT,
  company TEXT,
  status TEXT,                   -- running / done / failed
  started_at TEXT,
  finished_at TEXT,
  params TEXT,
  stats TEXT,
  judgments TEXT,                -- 判断改写留痕：规则版 / 采用版 / 被拒原因
  error TEXT
);

CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  run_id TEXT,
  entity_key TEXT,
  kind TEXT,                     -- announcement / news / web
  title TEXT,
  url TEXT,
  source TEXT,
  published_at TEXT,
  body TEXT,
  evidence_level TEXT,           -- full / snippet / title
  content_hash TEXT,             -- 正文指纹：判断材料是否发生变化
  fetched_at TEXT,
  extra TEXT
);
CREATE INDEX IF NOT EXISTS idx_doc_run ON documents(run_id);
CREATE INDEX IF NOT EXISTS idx_doc_entity ON documents(entity_key);

CREATE TABLE IF NOT EXISTS facts (
  id TEXT PRIMARY KEY,
  run_id TEXT,
  entity_key TEXT,
  doc_id TEXT,
  type TEXT,
  type_label TEXT,
  statement TEXT,
  evidence_quote TEXT,
  quote_start INTEGER,           -- 证据句在正文中的字符区间；无正文时为空
  quote_end INTEGER,
  page_no INTEGER,               -- 页码：仅分页来源（人工上传文件）可得
  amount TEXT,
  event_date TEXT,
  confidence REAL,
  dedupe_key TEXT,
  corroboration INTEGER DEFAULT 1,
  conflict INTEGER DEFAULT 0,     -- 与其它来源口径冲突的条数
  conflict_note TEXT,            -- 冲突说明（金额/规模不一致）
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_fact_run ON facts(run_id);
CREATE INDEX IF NOT EXISTS idx_fact_entity ON facts(entity_key);

CREATE TABLE IF NOT EXISTS snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_key TEXT,
  run_id TEXT,
  run_at TEXT,
  facts TEXT
);
CREATE INDEX IF NOT EXISTS idx_snap_entity ON snapshots(entity_key);

CREATE TABLE IF NOT EXISTS subjects (
  key TEXT PRIMARY KEY,          -- 归一化企业名
  name TEXT,                     -- 展示名
  data TEXT,                     -- JSON：自述档案全字段
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  entity_key TEXT,
  run_id TEXT,
  ts TEXT,
  actor TEXT,
  action TEXT,                   -- confirm / correct / reject / note
  target TEXT,                   -- fact id
  old_value TEXT,
  new_value TEXT,
  reason TEXT
);

CREATE TABLE IF NOT EXISTS run_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  seq INTEGER NOT NULL,          -- 同一次运行内单调递增，前端按 seq 增量拉取
  type TEXT,                     -- step / log / done
  payload TEXT,                  -- 事件原文 JSON
  created_at TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_event_run_seq ON run_events(run_id, seq);

CREATE TABLE IF NOT EXISTS checkpoints (
  run_id TEXT NOT NULL,
  step INTEGER NOT NULL,         -- 已完成到第几步（1～4）
  payload TEXT,                  -- 该步结束时的实体/档案/统计快照
  created_at TEXT,
  PRIMARY KEY (run_id, step)
);

CREATE TABLE IF NOT EXISTS schedules (
  id TEXT PRIMARY KEY,
  name TEXT,
  kind TEXT,                     -- run（企业洞察）/ compare（竞品追踪）/ research（研究任务）
  params TEXT,                   -- JSON：公司、回溯天数、抓取条数；研究任务存模板与参数
  spec TEXT,                     -- JSON：{freq: daily|weekly, weekday: 1-7, time: HH:MM}
  enabled INTEGER DEFAULT 1,
  last_run_at TEXT,
  last_run_id TEXT,
  last_run_mode TEXT,            -- 最近一次运行：scheduled=按计划 / catchup=补跑 / manual=手动
  next_run_at TEXT,              -- 本地时间，格式 YYYY-MM-DD HH:MM:SS
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_sched_next ON schedules(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY,
  scope TEXT NOT NULL DEFAULT 'global',   -- 实体 key 或 global
  key TEXT NOT NULL DEFAULT '',           -- 记忆主题（公司名/口径名）
  kind TEXT NOT NULL DEFAULT 'note',      -- fact/judgment/caliber/preference/note
  content TEXT NOT NULL,
  refs TEXT NOT NULL DEFAULT '[]',        -- JSON：run_id / doc_id / url
  source TEXT NOT NULL DEFAULT '',
  confidence REAL,
  hits INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  used_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_memory_scope ON memory(scope);
CREATE INDEX IF NOT EXISTS idx_memory_kind ON memory(kind);

CREATE TABLE IF NOT EXISTS companies (
  key TEXT PRIMARY KEY,          -- 归一化企业名
  name TEXT,
  credit_code TEXT,              -- 统一社会信用代码
  legal_person TEXT,
  reg_capital TEXT,
  reg_status TEXT,               -- 存续 / 在业 / 注销 / 吊销
  establish_date TEXT,
  location TEXT,                 -- 注册地址
  website TEXT,                  -- 公司官网
  industry TEXT,
  business TEXT,                 -- 经营范围
  source TEXT,                   -- 工商接口标识
  raw TEXT,                      -- 上游原文，便于字段映射排错
  fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_company_name ON companies(name);
CREATE INDEX IF NOT EXISTS idx_company_code ON companies(credit_code);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,          -- 配置键，如 llm（模型接入配置）
  value TEXT NOT NULL,           -- JSON 原文
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS research_tasks (
  id TEXT PRIMARY KEY,           -- 任务编号 RTyyyymmddHHMMSS-XXXX
  template TEXT,                 -- 模板：company_brief / policy_match / competitor_leads
  title TEXT,
  status TEXT,                   -- queued / running / done / failed / cancelled
  params TEXT,                   -- JSON：模板参数
  steps TEXT,                    -- JSON：步骤、输入与每步输出摘要（逐步留痕）
  result TEXT,                   -- JSON：汇总成稿（板块与条目）
  source TEXT,                   -- 来源：schedule=定时任务，空=页面创建
  error TEXT,
  created_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_research_created ON research_tasks(created_at);

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,           -- U + 12 位十六进制
  username TEXT NOT NULL UNIQUE,
  name TEXT,                     -- 展示名，审计里记这个
  avatar TEXT,                   -- 头像 data URL（PNG/JPEG/WebP，≤300KB）
  role TEXT NOT NULL DEFAULT 'analyst',   -- viewer / analyst / admin
  scopes TEXT,                   -- 任务 / 数据源授权（JSON，空=全部）
  password_hash TEXT NOT NULL,   -- pbkdf2_sha256$迭代次数$盐$摘要
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,           -- 令牌的 SHA-256，不存原文
  user_id TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  user_agent TEXT
);
CREATE INDEX IF NOT EXISTS idx_session_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS watch_targets (
  id TEXT PRIMARY KEY,
  entity_key TEXT NOT NULL,
  company TEXT,
  url TEXT NOT NULL,
  selector TEXT,                 -- 可选，CSS 子集：tag / #id / .class
  interval_min INTEGER DEFAULT 1440,
  keywords TEXT,
  enabled INTEGER DEFAULT 1,
  next_run_at TEXT,
  last_run_at TEXT,
  last_status TEXT,              -- baseline / unchanged / changed / error
  last_error TEXT,
  created_at TEXT,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_watch_entity ON watch_targets(entity_key);
CREATE INDEX IF NOT EXISTS idx_watch_next ON watch_targets(enabled, next_run_at);

CREATE TABLE IF NOT EXISTS watch_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target_id TEXT NOT NULL,
  run_at TEXT,
  content_hash TEXT,
  title TEXT,
  excerpt TEXT,
  diff_excerpt TEXT,
  changed INTEGER DEFAULT 0,
  note TEXT
);
CREATE INDEX IF NOT EXISTS idx_watch_snap_target ON watch_snapshots(target_id);
"""


def now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def dialect() -> str:
    """当前库的方言：sqlite / postgres / mysql。"""
    return dbmod.dialect_of(DB_URL)


def target() -> str:
    """当前库的可展示标识；服务端连接串中的密码会被隐去。"""
    return dbmod.target_of(DB_URL, DB_PATH)


def db_size() -> int:
    """SQLite 库文件大小；服务端数据库没有单一文件，返回 0。"""
    if dialect() != dbmod.SQLITE:
        return 0
    path = dbmod.sqlite_path(DB_URL) if DB_URL else str(DB_PATH)
    try:
        return pathlib.Path(path).stat().st_size
    except OSError:
        return 0


def ddl_statements() -> list[str]:
    """建表语句：SQLite 用带中文注释的 SCHEMA，另两种方言由 schema.py 渲染。"""
    if dialect() == dbmod.SQLITE:
        return [s for s in SCHEMA.split(";") if s.strip()]
    return schemadef.ddl(dialect())


# 旧库补列：CREATE TABLE IF NOT EXISTS 不会改动已有表，升级后在这里按需加列
_PATCH_COLUMNS = {
    "companies": (("website", "TEXT"),),
    "runs": (("judgments", "TEXT"),),
    "documents": (("content_hash", "TEXT"),),
    "facts": (("conflict", "INTEGER DEFAULT 0"), ("conflict_note", "TEXT"),
              ("quote_start", "INTEGER"), ("quote_end", "INTEGER"), ("page_no", "INTEGER")),
    "research_tasks": (("source", "TEXT"),),
    "schedules": (("last_run_mode", "TEXT"),),
    "users": (("avatar", "TEXT"), ("scopes", "TEXT")),
}


def _patch_columns(c: dbmod.Conn) -> None:
    for table, cols in _PATCH_COLUMNS.items():
        if c.dialect == dbmod.SQLITE:
            rows = c.execute(f"PRAGMA table_info({table})").fetchall()
            have = {str(r["name"]) for r in rows}
        else:
            rows = c.execute(
                "SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_name=?", (table,)).fetchall()
            have = {str(r["name"]) for r in rows}
        for name, typ in cols:
            if name not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {typ}")


def conn() -> dbmod.Conn:
    c = getattr(_local, "conn", None)
    if c is None:
        c = dbmod.connect(DB_PATH, DB_URL)
        _local.conn = c
    return c


@contextmanager
def tx():
    c = conn()
    c.begin()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise


_ready: tuple[str, str] | None = None


def init(force: bool = False) -> None:
    """建表（幂等）。同一目标只执行一次 DDL，避免每次读写都往返一轮。

    `force=True` 供命令行显式重建；换库或换 test 临时路径时缓存键不匹配，
    会自动重新建表。旧库缺失的新列在这里补齐。
    """
    global _ready
    key = (DB_URL, str(DB_PATH))
    if _ready == key and not force:
        return
    with tx() as c:
        for stmt in ddl_statements():
            c.execute(stmt)
        _patch_columns(c)
    _ready = key


# ---------------- entities ----------------

def upsert_entity(key: str, **fields) -> None:
    ts = now()
    with tx() as c:
        row = c.execute("SELECT id FROM entities WHERE key=?",
                        (key,)).fetchone()
        if row:
            sets = ", ".join(f"{k}=?" for k in fields)
            c.execute(f"UPDATE entities SET {sets}, updated_at=? WHERE key=?",
                      (*fields.values(), ts, key))
        else:
            cols = ", ".join(fields)
            marks = ", ".join("?" for _ in fields)
            c.execute(f"INSERT INTO entities (key,{cols},created_at,updated_at) VALUES (?,{marks},?,?)",
                      (key, *fields.values(), ts, ts))


def get_entity(key: str):
    row = conn().execute("SELECT * FROM entities WHERE key=?", (key,)).fetchone()
    return dict(row) if row else None


# ---------------- runs ----------------

def create_run(run_id: str, entity_key: str, company: str, params: dict) -> None:
    """创建一次运行；同编号重跑时复用原记录（保留首跑时间，供断点续跑）。"""
    payload = json.dumps(params, ensure_ascii=False)
    with tx() as c:
        row = c.execute("SELECT id FROM runs WHERE id=?", (run_id,)).fetchone()
        if row:
            c.execute("UPDATE runs SET entity_key=?, company=?, status='running', params=?, "
                      "finished_at=NULL, error=NULL WHERE id=?",
                      (entity_key, company, payload, run_id))
            return
        c.execute("INSERT INTO runs (id,entity_key,company,status,started_at,params) VALUES (?,?,?,?,?,?)",
                  (run_id, entity_key, company, "running", now(), payload))


def mark_running(run_id: str) -> None:
    """把已有运行重新置为 running（续跑时调用，不重建记录）。"""
    with tx() as c:
        c.execute(
            "UPDATE runs SET status='running', finished_at=NULL, error=NULL WHERE id=?", (run_id,))


def reset_run(run_id: str, keep_events: bool = False) -> None:
    """清空一次运行的过程产物。

    keep_events=True 用于「没有检查点、只能从头跑」的续跑：失败时的日志仍然保留，
    新事件接着原 seq 往后追加，验收时能看出中间失败过。
    """
    tables = ["documents", "facts", "snapshots", "checkpoints"]
    if not keep_events:
        tables.append("run_events")
    with tx() as c:
        for t in tables:
            c.execute(f"DELETE FROM {t} WHERE run_id=?", (run_id,))


def finish_run(run_id: str, status: str, stats: dict | None = None, error: str | None = None) -> None:
    with tx() as c:
        c.execute("UPDATE runs SET status=?, finished_at=?, stats=?, error=? WHERE id=?",
                  (status, now(), json.dumps(stats or {}, ensure_ascii=False), error, run_id))


def interrupt_run(run_id: str, reason: str) -> None:
    """把无主的运行落成失败；只动 queued/running，避免覆盖刚完成的运行。"""
    with tx() as c:
        c.execute("UPDATE runs SET status='failed', finished_at=?, error=? "
                  "WHERE id=? AND status IN ('queued','running')",
                  (now(), reason, run_id))


def save_judgments(run_id: str, payload: dict) -> None:
    """判断留痕入库：规则版、采用版、被拒原因与模型原始输出都存一份。"""
    with tx() as c:
        c.execute("UPDATE runs SET judgments=? WHERE id=?",
                  (json.dumps(payload, ensure_ascii=False), run_id))


def judgments_of_run(run_id: str) -> dict | None:
    row = conn().execute("SELECT judgments FROM runs WHERE id=?", (run_id,)).fetchone()
    if not row or not row["judgments"]:
        return None
    try:
        data = json.loads(row["judgments"])
    except Exception:  # noqa: BLE001
        return None
    return data if isinstance(data, dict) else None


def get_run(run_id: str):
    row = conn().execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def _run_where(q: str = "", status: str = "") -> tuple[str, list]:
    clauses, args = [], []
    if q:
        like = f"%{q}%"
        op = dbmod.like_op(dialect())        # PostgreSQL 用 ILIKE，搜索不分大小写
        clauses.append(f"(company {op} ? OR id {op} ? OR entity_key {op} ?)")
        args += [like, like, like]
    if status:
        clauses.append("status = ?")
        args.append(status)
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def list_runs(limit: int = 30, offset: int = 0, q: str = "", status: str = ""):
    where, args = _run_where(q, status)
    rows = conn().execute(
        f"SELECT * FROM runs{where} ORDER BY started_at DESC LIMIT ? OFFSET ?",
        (*args, max(1, int(limit)), max(0, int(offset))),
    ).fetchall()
    return [dict(r) for r in rows]


def count_runs(q: str = "", status: str = "") -> int:
    where, args = _run_where(q, status)
    row = conn().execute(
        f"SELECT COUNT(*) AS n FROM runs{where}", args).fetchone()
    return int(row["n"] if row else 0)


def reconcile_interrupted_runs() -> int:
    """启动时把无主（进程已不在）的 queued/running 运行标成失败。

    作业线程在进程内存里，进程没了就无法推进；但多副本 / 滚动重启时，别的
    进程可能正在跑，因此只归集租约缺失或已过期的运行，不能一刀切。
    """
    rows = conn().execute("SELECT id FROM runs WHERE status IN ('queued','running')").fetchall()
    dead = [str(r["id"]) for r in rows if not lease_alive("run", str(r["id"]))]
    if not dead:
        return 0
    with tx() as c:
        for rid in dead:
            c.execute(
                "UPDATE runs SET status='failed', finished_at=?, error=? WHERE id=?",
                (now(), "服务重启，运行被中断；可从断点续跑", rid))
    return len(dead)


def table_counts() -> dict:
    """各表行数，供运行治理页展示；单表损坏不影响其它表。"""
    out = {}
    for name in ("entities", "runs", "documents", "facts", "snapshots", "audit",
                 "run_events", "checkpoints", "schedules", "subjects", "memory",
                 "companies", "settings", "users", "sessions"):
        try:
            row = conn().execute(
                f"SELECT COUNT(*) AS n FROM {name}").fetchone()
            out[name] = int(row["n"] if row else 0)
        except Exception:  # noqa: BLE001
            out[name] = 0
    return out


# ---------------- research tasks ----------------


def _research_row(row) -> dict:
    """JSON 字段反序列化；损坏时退回空值，不让一条脏数据拖垮列表。"""
    t = dict(row)
    for f, empty in (("params", {}), ("steps", []), ("result", None)):
        raw = t.get(f)
        if isinstance(raw, str) and raw:
            try:
                t[f] = json.loads(raw)
            except Exception:  # noqa: BLE001
                t[f] = empty
        elif raw is None:
            t[f] = empty
    return t


def create_research_task(task: dict) -> None:
    """落一条研究任务；步骤输出在每一步结束后原位更新。"""
    with tx() as c:
        c.execute(
            "INSERT INTO research_tasks (id,template,title,status,params,steps,result,source,"
            "error,created_at,finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (task["id"], task["template"], task["title"], task["status"],
             json.dumps(task.get("params") or {}, ensure_ascii=False),
             json.dumps(task.get("steps") or [], ensure_ascii=False),
             json.dumps(task.get("result"), ensure_ascii=False) if task.get(
                 "result") is not None else None,
             task.get("source") or "", task.get(
                 "error") or "", task["created_at"],
             task.get("finished_at")),
        )


def save_research_task(task: dict) -> None:
    with tx() as c:
        c.execute(
            "UPDATE research_tasks SET status=?, steps=?, result=?, error=?, finished_at=? WHERE id=?",
            (task["status"], json.dumps(task.get("steps") or [], ensure_ascii=False),
             json.dumps(task.get("result"), ensure_ascii=False) if task.get(
                 "result") is not None else None,
             task.get("error") or "", task.get("finished_at"), task["id"]),
        )


def get_research_task(tid: str):
    row = conn().execute("SELECT * FROM research_tasks WHERE id=?", (tid,)).fetchone()
    return _research_row(row) if row else None


def list_research_tasks(limit: int = 20):
    """列表只取摘要列：steps/result 体积大，详情接口再取。"""
    rows = conn().execute(
        "SELECT id,template,title,status,source,created_at,finished_at,error "
        "FROM research_tasks ORDER BY created_at DESC, id DESC LIMIT ?",
        (max(1, int(limit)),),
    ).fetchall()
    return [dict(r) for r in rows]


def reconcile_interrupted_research_tasks() -> int:
    """只归集无主的研究任务；其它副本仍在跑的任务不动，以便滚动重启。"""
    rows = conn().execute(
        "SELECT id FROM research_tasks WHERE status IN ('queued','running')").fetchall()
    dead = [str(r["id"])
            for r in rows if not lease_alive("research", str(r["id"]))]
    if not dead:
        return 0
    with tx() as c:
        for tid in dead:
            c.execute(
                "UPDATE research_tasks SET status='failed', finished_at=?, error=? WHERE id=?",
                (now(), "服务重启，研究任务被中断；可续跑", tid))
    return len(dead)


# ---------------- companies ----------------

_COMPANY_COLS = ("key", "name", "credit_code", "legal_person", "reg_capital",
                 "reg_status", "establish_date", "location", "website", "industry",
                 "business", "source", "raw", "fetched_at")


def upsert_company(c: dict) -> None:
    """按归一化名称落一条。工商接口按次计费，查过一次就不必再查。"""
    with tx() as cx:
        cx.execute(
            dbmod.upsert_sql("companies", _COMPANY_COLS, ("key",), cx.dialect),
            tuple(str(c.get(k) or "") for k in _COMPANY_COLS[:-1]) + (now(),))


def get_company(key: str):
    row = conn().execute("SELECT * FROM companies WHERE key=?", (key,)).fetchone()
    return dict(row) if row else None


def search_companies(q: str, limit: int = 8):
    """本地工商缓存：名称或信用代码包含即命中，完全同名排最前、短名优先。"""
    like = f"%{q}%"
    op = dbmod.like_op(dialect())
    rows = conn().execute(
        f"SELECT * FROM companies WHERE name {op} ? OR credit_code {op} ? "
        "ORDER BY CASE WHEN name=? THEN 0 ELSE 1 END, length(name) LIMIT ?",
        (like, like, q, max(1, int(limit)))).fetchall()
    return [dict(r) for r in rows]


def company_stats() -> dict:
    """缓存规模与最近抓取时间，供接入中心展示。"""
    row = conn().execute(
        "SELECT COUNT(*) AS n, COALESCE(MAX(fetched_at),'') AS last FROM companies").fetchone()
    return {"total": int(row["n"] if row else 0), "last_at": str(row["last"] if row else "")}


# ---------------- settings ----------------


def get_setting(key: str):
    """读一条配置；不存在或 JSON 坏掉时返回 None。"""
    row = conn().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["value"] or "null")
    except Exception:
        return None


def put_setting(key: str, value) -> None:
    """整条覆盖写。配置量很小，单行 JSON 比逐字段建表更好演进。"""
    with tx() as c:
        c.execute(dbmod.upsert_sql("settings", ("key", "value", "updated_at"), ("key",), c.dialect),
                  (key, json.dumps(value, ensure_ascii=False), now()))


def drop_setting(key: str) -> None:
    """删除一条配置；租约、取消信号这类临时键用完即清。"""
    with tx() as c:
        c.execute("DELETE FROM settings WHERE key=?", (key,))


# ---------------- users / sessions ----------------


def count_users() -> int:
    row = conn().execute("SELECT COUNT(*) AS n FROM users").fetchone()
    return int(row["n"] if row else 0)


def count_admins() -> int:
    """启用的管理员数；降级/停用/删除前用它保证系统里至少还有一个管理员。"""
    row = conn().execute(
        "SELECT COUNT(*) AS n FROM users WHERE role='admin' AND enabled=1").fetchone()
    return int(row["n"] if row else 0)


def create_user(user: dict) -> None:
    ts = now()
    with tx() as c:
        c.execute(
            "INSERT INTO users (id,username,name,role,scopes,password_hash,enabled,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (user["id"], user["username"], user.get("name") or user["username"],
             user.get("role") or "analyst", user.get("scopes") or "",
             user["password_hash"],
             1 if user.get("enabled", True) else 0, ts, ts))


def get_user(username: str):
    row = conn().execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def get_user_by_id(uid: str):
    row = conn().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


def list_users():
    rows = conn().execute(
        "SELECT * FROM users ORDER BY created_at, username").fetchall()
    return [dict(r) for r in rows]


def update_user(uid: str, **fields) -> None:
    allowed = ("name", "role", "enabled", "password_hash", "avatar", "scopes")
    pairs = {k: v for k, v in fields.items() if k in allowed}
    if not pairs:
        return
    sets = ", ".join(f"{k}=?" for k in pairs)
    with tx() as c:
        c.execute(f"UPDATE users SET {sets}, updated_at=? WHERE id=?",
                  (*pairs.values(), now(), uid))


def delete_user(uid: str) -> None:
    """删用户连带删会话，避免删号后旧 cookie 还能用到自然过期。"""
    with tx() as c:
        c.execute("DELETE FROM users WHERE id=?", (uid,))
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))


def touch_login(uid: str) -> None:
    with tx() as c:
        c.execute("UPDATE users SET last_login_at=? WHERE id=?", (now(), uid))


def create_session(sid: str, uid: str, expires_at: str, user_agent: str = "") -> None:
    with tx() as c:
        c.execute("INSERT INTO sessions (id,user_id,created_at,expires_at,user_agent) "
                  "VALUES (?,?,?,?,?)", (sid, uid, now(), expires_at, user_agent))


def get_session(sid: str):
    row = conn().execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    return dict(row) if row else None


def delete_session(sid: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM sessions WHERE id=?", (sid,))


def delete_user_sessions(uid: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM sessions WHERE user_id=?", (uid,))


def purge_expired_sessions(now_text: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM sessions WHERE expires_at<=?", (now_text,))


# ---------------- 跨进程租约与信号 ----------------


def acquire_lease(key: str, holder: str, ttl: int = 60) -> bool:
    """抢占一把以 settings 为载体的租约：同一时刻只有一个持有者。

    通过“读旧值 → 带旧值条件更新”实现比较并交换，SQLite / PostgreSQL / MySQL
    都能保证只有一个进程把行改成功；过期后允许其它进程接管。
    """
    full = f"lease:{key}"
    deadline = time.time() + max(1, int(ttl))
    payload = json.dumps(
        {"holder": holder, "expires_at": deadline}, ensure_ascii=False)
    for _ in range(3):
        row = conn().execute("SELECT value FROM settings WHERE key=?", (full,)).fetchone()
        old = row["value"] if row else None
        if old is not None:
            try:
                cur = json.loads(old) or {}
            except Exception:
                cur = {}
            if cur.get("holder") != holder and float(cur.get("expires_at") or 0) > time.time():
                return False
            with tx() as c:
                res = c.execute(
                    "UPDATE settings SET value=?, updated_at=? WHERE key=? AND value=?",
                    (payload, now(), full, old))
                if int(res.rowcount or 0) == 1:
                    return True
            continue
        try:
            with tx() as c:
                c.execute("INSERT INTO settings (key,value,updated_at) VALUES (?,?,?)",
                          (full, payload, now()))
            return True
        except Exception:  # 另一进程刚插入同一把锁，重试
            continue
    return False


def release_lease(key: str, holder: str) -> None:
    """主动释放；只有持有者能删，避免误删别人刚接管的租约。"""
    full = f"lease:{key}"
    try:
        if str((get_setting(full) or {}).get("holder") or "") == holder:
            drop_setting(full)
    except Exception:  # noqa: BLE001
        pass


def touch_lease(kind: str, ident: str, worker: str, ttl: int = 90) -> None:
    """续约运行 / 研究任务的归属，心跳线程周期性调用。"""
    put_setting(f"lease:{kind}:{ident}",
                {"worker": worker, "expires_at": time.time() + max(1, int(ttl))})


def lease_alive(kind: str, ident: str) -> bool:
    """归属是否仍然有效；没有记录或已过期都算无主。"""
    val = get_setting(f"lease:{kind}:{ident}")
    return bool(isinstance(val, dict) and float(val.get("expires_at") or 0) > time.time())


def drop_lease(kind: str, ident: str) -> None:
    drop_setting(f"lease:{kind}:{ident}")


def request_cancel(ident: str) -> None:
    """跨进程取消信号：工作进程在步骤边界读取，不能只靠内存集合。"""
    put_setting(f"cancel:{ident}", time.time())


def cancel_requested(ident: str) -> bool:
    return bool(get_setting(f"cancel:{ident}"))


def clear_cancel(ident: str) -> None:
    drop_setting(f"cancel:{ident}")


# ---------------- documents ----------------

_DOC_COLS = ("id", "run_id", "entity_key", "kind", "title", "url", "source",
             "published_at", "body", "evidence_level", "content_hash", "fetched_at", "extra")


def _doc_row(row) -> dict | None:
    if not row:
        return None
    d = dict(row)
    try:
        d["extra"] = json.loads(d.get("extra") or "{}")
    except Exception:
        d["extra"] = {}
    return d


def get_document(doc_id: str) -> dict | None:
    """按材料 id 取一行（id 由 URL 哈希而来，跨运行复用同一行）。"""
    if not doc_id:
        return None
    return _doc_row(conn().execute(
        "SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone())


def doc_by_url(url: str) -> dict | None:
    """最近一次抓到正文的同 URL 材料，供指纹比对与证据定位复用。"""
    if not url:
        return None
    return _doc_row(conn().execute(
        "SELECT * FROM documents WHERE url=? AND body<>'' ORDER BY fetched_at DESC LIMIT 1",
        (url,)).fetchone())


def add_document(doc: dict) -> None:
    add_documents([doc])


def add_documents(docs: list[dict]) -> None:
    """批量写入/更新文档：一次事务提交，避免逐条落库。

    第 2、3 步都会整批重写材料清单，逐条事务在数十份文档时会明显拖慢步骤。
    """
    if not docs:
        return
    with tx() as c:
        for doc in docs:
            c.execute(
                dbmod.upsert_sql("documents", _DOC_COLS, ("id",), c.dialect),
                (doc["id"], doc["run_id"], doc["entity_key"], doc["kind"], doc.get("title", ""),
                 doc.get("url", ""), doc.get(
                     "source", ""), doc.get("published_at", ""),
                 doc.get("body", ""), doc.get("evidence_level", "title"),
                 doc.get("content_hash", ""),
                 doc.get("fetched_at", now()),
                 json.dumps(doc.get("extra") or {}, ensure_ascii=False)))


def docs_of_run(run_id: str):
    rows = conn().execute(
        "SELECT * FROM documents WHERE run_id=? ORDER BY published_at DESC", (run_id,)).fetchall()
    # 与 get_document 同口径：extra 在库里是 JSON 文本，读出来统一成字典
    return [d for d in (_doc_row(r) for r in rows) if d]


def clear_documents(run_id: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM documents WHERE run_id=?", (run_id,))


# ---------------- facts ----------------

def facts_of_run(run_id: str):
    rows = conn().execute(
        "SELECT * FROM facts WHERE run_id=? ORDER BY confidence DESC", (run_id,)).fetchall()
    return [dict(r) for r in rows]


_FACT_COLS = ("id", "run_id", "entity_key", "doc_id", "type", "type_label", "statement",
              "evidence_quote", "quote_start", "quote_end", "page_no", "amount",
              "event_date", "confidence", "dedupe_key",
              "corroboration", "conflict", "conflict_note", "created_at")


def save_facts(run_id: str, entity_key: str, facts: list[dict]) -> None:
    """整批替换某次运行的事实。

    断点续跑会重跑第 4 步，整批替换比逐条累加更安全，不会出现重复事实。
    """
    with tx() as c:
        c.execute("DELETE FROM facts WHERE run_id=?", (run_id,))
        for f in facts:
            fid = str(f.get("id") or "")
            if not fid.startswith(run_id + "-"):
                fid = f"{run_id}-{fid}"
            c.execute(
                dbmod.upsert_sql("facts", _FACT_COLS, ("id",), c.dialect),
                (fid, run_id, entity_key, f.get("doc_id", ""), f.get("type", ""),
                 f.get("type_label", ""), f.get(
                     "statement", ""), f.get("evidence_quote", ""),
                 f.get("quote_start") if f.get(
                     "quote_start") is not None else -1,
                 f.get("quote_end") if f.get("quote_end") is not None else -1,
                 f.get("page_no") if f.get("page_no") is not None else 0,
                 f.get("amount", ""), f.get(
                     "event_date", ""), f.get("confidence", 0),
                 f.get("dedupe_key", ""), f.get("corroboration", 1),
                 int(f.get("conflict") or 0), f.get("conflict_note", ""), now()))


def facts_with_doc(limit: int = 200, entity_key: str = ""):
    """事实连同来源文档标题与链接，供人工复核和离线评测集沉淀。

    只做联表读取，不判断事实对错；标准答案必须由人读原文后标注。
    """
    sql = ("SELECT f.id AS fact_id, f.run_id, f.entity_key, f.type, f.type_label, "
           "f.statement, f.evidence_quote, f.confidence, f.created_at, "
           "d.id AS doc_id, d.title AS doc_title, d.url AS url, d.kind AS doc_kind, "
           "d.evidence_level AS evidence_level, d.body AS doc_body "
           "FROM facts f JOIN documents d ON d.id = f.doc_id")
    args: list = []
    if entity_key:
        sql += " WHERE f.entity_key=?"
        args.append(entity_key)
    sql += " ORDER BY f.created_at DESC, f.id LIMIT ?"
    args.append(max(1, int(limit)))
    rows = conn().execute(sql, tuple(args)).fetchall()
    return [dict(r) for r in rows]


def docs_with_fact_state(limit: int = 200, entity_key: str = "",
                         only_blind: bool = True):
    """文档连同事实数与检索词，供召回评测标注。

    only_blind=True 只返回没有产出事实的文档——这是抽取与检索的盲区；
    False 时连已产出事实的文档一起返回，用于检查误报。
    """
    sql = ("SELECT d.id AS doc_id, d.run_id, d.entity_key, d.kind, d.title, d.url, "
           "d.source, d.published_at, d.body, d.evidence_level, d.extra, "
           "(SELECT COUNT(*) FROM facts f WHERE f.doc_id = d.id) AS fact_count, "
           "(SELECT f.type FROM facts f WHERE f.doc_id = d.id ORDER BY f.id LIMIT 1) AS fact_type "
           "FROM documents d")
    where: list[str] = []
    args: list = []
    if entity_key:
        where.append("d.entity_key=?")
        args.append(entity_key)
    if only_blind:
        where.append(
            "NOT EXISTS (SELECT 1 FROM facts f WHERE f.doc_id = d.id)")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.id DESC LIMIT ?"
    args.append(max(1, int(limit)))
    rows = conn().execute(sql, tuple(args)).fetchall()
    return [dict(r) for r in rows]


def clear_facts(run_id: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM facts WHERE run_id=?", (run_id,))


# ---------------- watch ----------------

_WATCH_COLS = ("id", "entity_key", "company", "url", "selector", "interval_min",
               "keywords", "enabled", "next_run_at", "last_run_at", "last_status",
               "last_error", "created_at", "updated_at")
_WATCH_EDITABLE = {"company", "url", "selector", "interval_min", "keywords",
                   "enabled", "next_run_at", "last_run_at", "last_status", "last_error",
                   "updated_at"}


def watch_targets(entity_key: str = "", enabled_only: bool = False):
    sql = "SELECT * FROM watch_targets"
    where: list[str] = []
    args: list = []
    if entity_key:
        where.append("entity_key=?")
        args.append(entity_key)
    if enabled_only:
        where.append("enabled=1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = conn().execute(sql + " ORDER BY created_at DESC", tuple(args)).fetchall()
    return [dict(r) for r in rows]


def get_watch_target(tid: str):
    row = conn().execute(
        "SELECT * FROM watch_targets WHERE id=?", (tid,)).fetchone()
    return dict(row) if row else None


def add_watch_target(t: dict) -> None:
    with tx() as c:
        c.execute(
            dbmod.upsert_sql("watch_targets", _WATCH_COLS, ("id",), c.dialect),
            tuple(t.get(k) for k in _WATCH_COLS))


def update_watch_target(tid: str, fields: dict) -> None:
    cols = [k for k in fields if k in _WATCH_EDITABLE]
    if not cols:
        return
    with tx() as c:
        sets = ", ".join(f"{k}=?" for k in cols)
        c.execute(f"UPDATE watch_targets SET {sets} WHERE id=?",
                  tuple(fields[k] for k in cols) + (tid,))


def delete_watch_target(tid: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM watch_snapshots WHERE target_id=?", (tid,))
        c.execute("DELETE FROM watch_targets WHERE id=?", (tid,))


def due_watch_targets(now_text: str):
    rows = conn().execute(
        "SELECT * FROM watch_targets WHERE enabled=1 AND next_run_at<>'' AND next_run_at<=? "
        "ORDER BY next_run_at LIMIT 20", (now_text,)).fetchall()
    return [dict(r) for r in rows]


def claim_watch_target(tid: str, expect_next: str, next_run: str, now_text: str) -> bool:
    """条件更新领取：多副本同时到期时只有一个进程能推进 next_run_at。"""
    with tx() as c:
        cur = c.execute(
            "UPDATE watch_targets SET next_run_at=?, last_run_at=?, last_status='checking', "
            "updated_at=? WHERE id=? AND next_run_at=?",
            (next_run, now_text, now_text, tid, expect_next))
        return int(getattr(cur, "rowcount", 0) or 0) > 0


def finish_watch_target(tid: str, status: str, error: str = "") -> None:
    with tx() as c:
        c.execute("UPDATE watch_targets SET last_status=?, last_error=?, updated_at=? WHERE id=?",
                  (status, error[:400], now(), tid))


def add_watch_snapshot(s: dict) -> None:
    with tx() as c:
        c.execute(
            "INSERT INTO watch_snapshots (target_id, run_at, content_hash, title, excerpt, "
            "diff_excerpt, changed, note) VALUES (?,?,?,?,?,?,?,?)",
            (s.get("target_id", ""), s.get("run_at", now()), s.get("content_hash", ""),
             s.get("title", ""), s.get(
                 "excerpt", ""), s.get("diff_excerpt", ""),
             int(s.get("changed") or 0), s.get("note", "")))


def watch_snapshots(tid: str, limit: int = 20):
    rows = conn().execute(
        "SELECT * FROM watch_snapshots WHERE target_id=? ORDER BY id DESC LIMIT ?",
        (tid, max(1, int(limit)))).fetchall()
    return [dict(r) for r in rows]


def last_watch_snapshot(tid: str):
    row = conn().execute(
        "SELECT * FROM watch_snapshots WHERE target_id=? ORDER BY id DESC LIMIT 1",
        (tid,)).fetchone()
    return dict(row) if row else None


# ---------------- snapshots ----------------

def last_snapshot(entity_key: str, exclude_run: str | None = None):
    sql = "SELECT * FROM snapshots WHERE entity_key=?"
    args = [entity_key]
    if exclude_run:
        sql += " AND run_id<>?"
        args.append(exclude_run)
    row = conn().execute(sql + " ORDER BY id DESC LIMIT 1", args).fetchone()
    if not row:
        return None
    d = dict(row)
    d["facts"] = json.loads(d["facts"] or "[]")
    return d


def save_snapshot(entity_key: str, run_id: str, facts: list[dict]) -> None:
    slim = [{k: f.get(k) for k in ("id", "type", "statement", "dedupe_key", "confidence", "event_date")}
            for f in facts]
    with tx() as c:
        # 续跑会重跑第 7 步；同一运行只保留一份快照，避免基线重复。
        c.execute("DELETE FROM snapshots WHERE run_id=?", (run_id,))
        c.execute("INSERT INTO snapshots (entity_key,run_id,run_at,facts) VALUES (?,?,?,?)",
                  (entity_key, run_id, now(), json.dumps(slim, ensure_ascii=False)))


# ---------------- subjects ----------------

def save_subject(key: str, name: str, data: dict) -> None:
    ts = now()
    blob = json.dumps(data, ensure_ascii=False)
    with tx() as c:
        row = c.execute("SELECT key FROM subjects WHERE key=?",
                        (key,)).fetchone()
        if row:
            c.execute("UPDATE subjects SET name=?, data=?, updated_at=? WHERE key=?",
                      (name, blob, ts, key))
        else:
            c.execute("INSERT INTO subjects (key,name,data,created_at,updated_at) VALUES (?,?,?,?,?)",
                      (key, name, blob, ts, ts))


def get_subject(key: str):
    row = conn().execute("SELECT * FROM subjects WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["data"] = json.loads(d.get("data") or "{}")
    return d


def list_subjects(limit: int = 50):
    rows = conn().execute("SELECT * FROM subjects ORDER BY updated_at DESC LIMIT ?",
                          (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["data"] = json.loads(d.get("data") or "{}")
        out.append(d)
    return out


# ---------------- audit ----------------

def add_audit(entity_key: str, run_id: str, action: str, target: str,
              old_value: str = "", new_value: str = "", reason: str = "", actor: str = "") -> None:
    # 登录态优先：请求上下文里有人，就以登录用户署名；后台线程没有上下文，回退到显式传入
    actor = identity.actor() or actor or "业务用户"
    with tx() as c:
        c.execute("INSERT INTO audit (entity_key,run_id,ts,actor,action,target,old_value,new_value,reason) "
                  "VALUES (?,?,?,?,?,?,?,?,?)",
                  (entity_key, run_id, now(), actor, action, target, old_value, new_value, reason))


def list_audit(entity_key: str | None = None, limit: int = 100):
    if entity_key:
        rows = conn().execute("SELECT * FROM audit WHERE entity_key=? ORDER BY id DESC LIMIT ?",
                              (entity_key, limit)).fetchall()
    else:
        rows = conn().execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def _audit_where(q: str = "", action: str = "") -> tuple[str, list]:
    clauses, args = [], []
    if q:
        like = f"%{q}%"
        op = dbmod.like_op(dialect())        # PostgreSQL 用 ILIKE，搜索不分大小写
        clauses.append("(" + " OR ".join(
            f"{k} {op} ?" for k in ("entity_key", "run_id", "action", "target", "reason", "actor")) + ")")
        args += [like] * 6
    if action:
        clauses.append("action LIKE ?")
        args.append(f"{action}%")
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", args


def audit_page(limit: int = 50, q: str = "", action: str = ""):
    """审计检索：返回当前页与命中总数，总数不受分页截断影响。"""
    where, args = _audit_where(q, action)
    row = conn().execute(
        f"SELECT COUNT(*) AS n FROM audit{where}", args).fetchone()
    total = int(row["n"] if row else 0)
    rows = conn().execute(
        f"SELECT * FROM audit{where} ORDER BY id DESC LIMIT ?",
        (*args, max(1, int(limit))),
    ).fetchall()
    return [dict(r) for r in rows], total


# ---------------- run events ----------------


_EVENT_COLS = ("run_id", "seq", "type", "payload", "created_at")


def append_event(run_id: str, seq: int, event: dict) -> None:
    """执行事件落库。seq 由服务端分配，保证同一运行内可增量拉取。"""
    with tx() as c:
        c.execute(dbmod.upsert_sql("run_events", _EVENT_COLS, ("run_id", "seq"), c.dialect),
                  (run_id, int(seq), event.get("type", ""),
                   json.dumps(event, ensure_ascii=False), now()))


def events_of_run(run_id: str, since: int = 0, limit: int = 2000):
    rows = conn().execute(
        "SELECT seq,payload FROM run_events WHERE run_id=? AND seq>=? ORDER BY seq LIMIT ?",
        (run_id, int(since), int(limit))).fetchall()
    out = []
    for r in rows:
        try:
            e = json.loads(r["payload"] or "{}")
        except Exception:
            e = {}
        e["seq"] = r["seq"]
        out.append(e)
    return out


def max_event_seq(run_id: str) -> int:
    row = conn().execute("SELECT COALESCE(MAX(seq),0) AS n FROM run_events WHERE run_id=?",
                         (run_id,)).fetchone()
    return int(row["n"] or 0)


# ---------------- checkpoints ----------------


_CKPT_COLS = ("run_id", "step", "payload", "created_at")


def save_checkpoint(run_id: str, step: int, payload: dict) -> None:
    with tx() as c:
        c.execute(dbmod.upsert_sql("checkpoints", _CKPT_COLS, ("run_id", "step"), c.dialect),
                  (run_id, int(step), json.dumps(payload, ensure_ascii=False), now()))


def last_checkpoint(run_id: str):
    row = conn().execute("SELECT step,payload FROM checkpoints WHERE run_id=? ORDER BY step DESC LIMIT 1",
                         (run_id,)).fetchone()
    if not row:
        return None
    try:
        payload = json.loads(row["payload"] or "{}")
    except Exception:
        payload = {}
    return {"step": int(row["step"]), "payload": payload}


# ---------------- schedules ----------------


def _schedule_row(row) -> dict:
    d = dict(row)
    for k in ("params", "spec"):
        try:
            d[k] = json.loads(d.get(k) or "{}")
        except Exception:
            d[k] = {}
    d["enabled"] = bool(d.get("enabled"))
    return d


def list_schedules():
    rows = conn().execute("SELECT * FROM schedules ORDER BY created_at DESC").fetchall()
    return [_schedule_row(r) for r in rows]


def get_schedule(schedule_id: str):
    row = conn().execute("SELECT * FROM schedules WHERE id=?", (schedule_id,)).fetchone()
    return _schedule_row(row) if row else None


def upsert_schedule(s: dict):
    ts = now()
    params = json.dumps(s.get("params") or {}, ensure_ascii=False)
    spec = json.dumps(s.get("spec") or {}, ensure_ascii=False)
    with tx() as c:
        row = c.execute("SELECT id FROM schedules WHERE id=?",
                        (s["id"],)).fetchone()
        if row:
            c.execute("UPDATE schedules SET name=?, kind=?, params=?, spec=?, enabled=?, "
                      "next_run_at=?, updated_at=? WHERE id=?",
                      (s.get("name", ""), s.get("kind", "run"), params, spec,
                       1 if s.get("enabled", True) else 0, s.get("next_run_at", ""), ts, s["id"]))
        else:
            c.execute("INSERT INTO schedules (id,name,kind,params,spec,enabled,next_run_at,created_at,updated_at) "
                      "VALUES (?,?,?,?,?,?,?,?,?)",
                      (s["id"], s.get("name", ""), s.get("kind", "run"), params, spec,
                       1 if s.get("enabled", True) else 0, s.get("next_run_at", ""), ts, ts))
    return get_schedule(s["id"])


def delete_schedule(schedule_id: str) -> None:
    with tx() as c:
        c.execute("DELETE FROM schedules WHERE id=?", (schedule_id,))


def set_schedule_enabled(schedule_id: str, enabled: bool, next_run_at: str = "") -> None:
    with tx() as c:
        c.execute("UPDATE schedules SET enabled=?, next_run_at=?, updated_at=? WHERE id=?",
                  (1 if enabled else 0, next_run_at, now(), schedule_id))


def set_schedule_next(schedule_id: str, next_run_at: str) -> None:
    """先推进下一次时间再执行，避免某次执行异常导致同一时刻反复触发。"""
    with tx() as c:
        c.execute("UPDATE schedules SET next_run_at=?, updated_at=? WHERE id=?",
                  (next_run_at, now(), schedule_id))


def claim_schedule(schedule_id: str, expected_next: str, next_run_at: str) -> bool:
    """原子领取一次到期任务：只有把旧 next_run_at 改成功的一方返回 True。

    调度租约过期交接、或多副本同时 tick 时，靠这条条件更新避免重复触发。
    """
    with tx() as c:
        cur = c.execute(
            "UPDATE schedules SET next_run_at=?, updated_at=? WHERE id=? AND next_run_at=?",
            (next_run_at, now(), schedule_id, expected_next))
        return int(cur.rowcount or 0) == 1


def mark_schedule_run(schedule_id: str, run_id: str, mode: str = "scheduled") -> None:
    """记录最近一次运行；mode 区分按计划、补跑与手动触发，供页面标注。"""
    ts = now()
    with tx() as c:
        c.execute("UPDATE schedules SET last_run_at=?, last_run_id=?, last_run_mode=?, updated_at=? WHERE id=?",
                  (ts, run_id, mode, ts, schedule_id))


def due_schedules(now_text: str, limit: int = 10):
    rows = conn().execute(
        "SELECT * FROM schedules WHERE enabled=1 AND next_run_at<>'' AND next_run_at<=? "
        "ORDER BY next_run_at LIMIT ?", (now_text, int(limit))).fetchall()
    return [_schedule_row(r) for r in rows]
