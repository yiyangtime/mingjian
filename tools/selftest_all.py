"""全量回归自测：把改一处坏一处的风险点固化成断言。

跑法：python tools/selftest_all.py

覆盖：
  架构边界      —— 复用 selftest_arch.py：后端分层依赖、包根白名单、路由唯一性、import 目标存在、前端功能隔离、视图体积棘轮
  PDF 解析      —— 表格按文字坐标还原行列、扫描件无文本层时如实降级、OCR 命令可带参数并走通
  政策解析      —— 复用 selftest_policy.py 的 4 个样本（子进程跑，保持原脚本可独立使用）
  指标拆分      —— 累计数转单季、缺期不出点、报告期名称映射
  专题归因      —— 毛利变动的单位盈利效应与结构效应、按名称对齐的同比
  政策取数      —— 行业词优先级、省份识别、政策标题判定、相关度打分、批次落库与回填、省站健康接口读取与降级、省站重试与缓存回放
  竞品矩阵      —— 维度×公司对齐，空维度不占行
  技能与记忆    —— 注册表拦截、参数校验、记忆去重/召回/删除、同义改写召回、上下文预算截断
  研究任务      —— 模板参数校验、多步执行与成稿、取消与续跑、列表摘要、定时创建、导出与自动推送
  调度与落库    —— 每天/每周下次触发时间、错过补跑宽限、事件 seq、检查点、定时任务读写、审计分页总数
  离线优化      —— 候选校验、基线对照、门禁拒绝、草案抽取、待标注采集、召回候选生成、上线与回滚、检索词/提示词/模板候选门禁
  报告导出      —— Word 成稿的包结构、标题/表格/中文，空成稿不炸
  表格导入      —— xlsx 共享字符串、日期序列还原与按行拆政策
  正文与定位    —— 内容指纹归一、抽取后端回退、证据句偏移与页码
  页面监控      —— 地址与频率校验、选择器降级、基线/变化/关键词流程
  登录与权限    —— 口令摘要校验、会话过期、角色门槛、任务/数据源范围与最后一个管理员保护

纯函数为主，不依赖网络；联网链路由 API 冒烟另行验证。
"""
# ruff: noqa: E402, I001  —— 导入顺序交给 IDE / isort；运行依赖已安装的 mingjian 包（pip install -e）
from mingjian.services import (
    auth,
    avatar,
    discover,
    extract,
    govpolicy,
    memory,
    metrics,
    optimizer,
    policy,
    report,
    skills,
    subject,
    topic,
)
from mingjian.runtime import compare, jobs, pipeline, research
from mingjian.infra.sources import cninfo
from mingjian.infra import llm, llmcfg, push, scheduler, store
from mingjian.core import context, identity, verify
from mingjian.config import CFG
import pathlib
import subprocess
import sys
import tempfile
# 项目根：子进程脚本、样本与输出路径都按这里解析
_ROOT = __import__("pathlib").Path(__file__).resolve().parent.parent
__import__("sys").path.insert(0, str(_ROOT))


ROOT = _ROOT


CASES = []


def case(name):
    def deco(fn):
        CASES.append((name, fn))
        return fn
    return deco


# ---------------------------------------------------------------- PDF 解析

@case("PDF：表格按行列还原、扫描件如实降级、OCR 命令可配置")
def _pdf_table_and_ocr():
    from mingjian.core import pdftext
    samples = ROOT / "tools" / "selftest_samples"
    table_pdf = (samples / "表格样例.pdf").read_bytes()

    rows = pdftext.extract_table_rows(table_pdf)
    assert rows[:2] == [["项目", "2024年", "2025年"],
                        ["营业收入（万元）", "12300.50", "15800.20"]], rows
    doc = pdftext.read_document(table_pdf)
    assert doc["ok"] and doc["via"] == "table", doc
    assert doc["rows"] == len(
        rows) and "12300.50 | 15800.20" in doc["text"], doc["text"][:200]
    pages, note = policy.read_bytes("表格样例.pdf", table_pdf)
    assert "12300.50" in pages[0] and "表格" in note, (pages[0][:80], note)

    scan = (samples / "扫描件样例.pdf").read_bytes()
    assert pdftext.extract_text(scan) == "", "扫描件不应有文本层"
    assert pdftext.extract_table_rows(scan) == [], "无坐标文字不应凑出表格"
    images = pdftext.embedded_images(scan)
    assert len(
        images) == 1 and images[0][:8] == b"\x89PNG\r\n\x1a\n", len(images)

    old = CFG.ocr_cmd
    try:
        # 固定成不存在的命令：不受本机是否装 tesseract 影响
        CFG.ocr_cmd = str(samples / "no-such-ocr.exe")
        empty = pdftext.read_document(scan)
        assert empty["ok"] is False and empty["via"] == "empty", empty
        assert "OCR" in empty["note"], empty["note"]

        with tempfile.TemporaryDirectory() as td:
            fake = pathlib.Path(td) / "fake_ocr.py"
            fake.write_text("import sys\n"
                            "sys.stdout.buffer.write("
                            "'某某公司 2025 年营业收入 15800.20 万元'.encode('utf-8'))\n",
                            encoding="utf-8")
            CFG.ocr_cmd = f'"{sys.executable}" "{fake}"'
            got = pdftext.read_document(scan)
            assert got["ok"] and got["via"] == "ocr", got
            assert "营业收入 15800.20" in got["text"], got["text"]
    finally:
        CFG.ocr_cmd = old


# ---------------------------------------------------------------- 政策解析

@case("架构边界（子进程）")
def _arch_gate():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "selftest_arch.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, (r.stdout or "")[-1200:]


@case("政策解析 4 个样本（子进程）")
def _policy_samples():
    r = subprocess.run([sys.executable, str(ROOT / "tools" / "selftest_policy.py")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert r.returncode == 0, (r.stdout or "")[-1200:]


@case("政策原文：HTML 实体解码、展示只取正文容器")
def _policy_html_unescape():
    html = ("<html><body><div>首页 &gt; 政务公开 &gt; 项目资金</div>"
            "<h1>关于2026年度首台（套）重大装备认定工作的通知</h1>"
            "<div>苏工信装备〔2026〕112号</div>"
            "<div id='zoom'><p>各设区市工业和信息化局：</p>"
            "<p>二、支持标准。对通过认定的首台（套）装备，按销售价格的15%给予奖励，单台最高奖励500万元。</p>"
            "<p>三、申报主体。在江苏省境内注册、具有独立法人资格的装备制造企业，且近三年无重大失信记录。</p>"
            "<p>四、截止时间。2026年10月25日前完成网上申报。</p>"
            "<p>五、其他事项。本通知由江苏省工业和信息化厅负责解释。</p></div>"
            "<div>字体 大 中 小 收藏 打印 分享</div></body></html>")
    raw = html.encode("utf-8")
    pages, _ = policy.read_bytes("page.html", raw)
    text = pages[0]
    assert "&gt;" not in text, text[:200]
    assert "首页 > 政务公开 > 项目资金" in text, text[:200]
    doc = policy.parse_bytes("page.html", raw)
    # 字段抽取用全文：文号在正文容器外，仍应抽到
    assert "苏工信装备" in (doc["f"].get("docNo") or ""), doc["f"]
    # 展示只用正文容器：导航、字体控件、容器外文号都不进原文
    assert "&gt;" not in doc["page"], doc["page"][:200]
    assert "各设区市工业和信息化局" in doc["page"], doc["page"][:200]
    assert "首页" not in doc["page"] and "字体" not in doc["page"], doc["page"][:200]
    assert "苏工信装备" not in doc["page"], doc["page"][:200]


def _fake_policy_doc() -> dict:
    """一份字段齐全的官网取数记录，供批次落库与回填用例复用。"""
    return {
        "id": "G01",
        "name": "广东省工业和信息化厅关于下达2026年专精特新中小企业贷款贴息奖补资金的通知",
        "type": "HTML", "pages": 1, "real": True, "status": "ok", "conf": 0.91,
        "f": {"issuer": "广东省工业和信息化厅", "docNo": "粤工信融资函〔2026〕88号",
              "date": "2026-11-20", "region": "广东省", "industry": None,
              "support": "按不超过贷款利息的30%给予贴息", "deadline": "2026-11-20"},
        "hl": {"issuer": "广东省工业和信息化厅", "support": "按不超过贷款利息的30%给予贴息"},
        "url": "https://gdii.gd.gov.cn/zwgk/a.html", "source": "广东省工业和信息化厅",
        "level": "地方", "page": "各地级以上市工业和信息化局：", "pageLabel": "第 1 页",
    }


@case("政策批次：最近批次落库可回填，空批次不覆盖，过期不返回")
def _policy_batch_roundtrip():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_pbatch_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        doc = _fake_policy_doc()
        res = {"company": "比亚迪", "province": "广东省", "keywords": ["新能源汽车"],
               "industry": "汽车整车", "docs": [doc], "stats": policy.stats([doc])}
        govpolicy.save_last_batch(res)
        batch = govpolicy.load_last_batch()
        assert batch and batch["company"] == "比亚迪", batch
        assert batch["docs"][0]["f"]["docNo"].startswith(
            "粤工信融资函"), batch["docs"][0]["f"]
        assert batch["stats"]["ok"] == 1 and batch["at"], batch
        # 空批次不覆盖：没匹配到也是结论，但上一批有效结果仍应能回填
        govpolicy.save_last_batch({"company": "比亚迪", "docs": [], "stats": {}})
        assert govpolicy.load_last_batch()["docs"], "空批次不应覆盖旧批次"
        # 超过回填窗口视为过期，不把陈旧结果当上次批次展示
        raw = store.get_setting(govpolicy.LAST_BATCH_KEY)
        raw["ts"] = raw["ts"] - (govpolicy.LAST_BATCH_HOURS + 1) * 3600
        store.put_setting(govpolicy.LAST_BATCH_KEY, raw)
        assert govpolicy.load_last_batch() is None
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("政策雷达：materials 为空时 scan 回填上次批次，restore=0 不回填")
def _policy_scan_restore():
    import shutil
    import tempfile

    from mingjian.api.routes import policies as polroutes
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_pscan_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    empty_dir = tmpdir / "materials"
    empty_dir.mkdir()
    old_dir = polroutes.POLICY_DIR
    polroutes.POLICY_DIR = empty_dir
    try:
        store.init()
        doc = _fake_policy_doc()
        govpolicy.save_last_batch({"company": "比亚迪", "docs": [doc],
                                   "stats": policy.stats([doc])})
        out = polroutes.policy_scan()
        assert out["restored"] is True, out
        assert out["docs"] and out["docs"][0]["id"] == "G01", out["docs"]
        assert out["batch"]["company"] == "比亚迪" and out["batch"]["at"], out["batch"]
        assert out["stats"]["ok"] == 1, out["stats"]
        off = polroutes.policy_scan(restore="0")
        assert off["restored"] is False and not off["docs"], off
    finally:
        polroutes.POLICY_DIR = old_dir
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("省站健康：落盘文件存在时按省返回状态，缺失或损坏时降级为空列表")
def _prov_health_route():
    import json
    import shutil
    import tempfile

    from mingjian.api.routes import system as sysroutes

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_provh_"))
    old = govpolicy.HEALTH
    govpolicy.HEALTH = tmpdir / "prov_health.json"
    total = len(govpolicy.PROVINCE_SITES)
    try:
        # 文件缺失：空列表 + 零计数，不抛错
        miss = sysroutes.prov_health()
        assert miss["sites"] == [] and miss["total"] == total, miss
        assert (miss["probed"], miss["ok"], miss["bad"],
                miss["untested"]) == (0, 0, 0, 0), miss
        assert miss["checked_at"] == "", miss

        # 文件存在：31 个省站全量返回，探测过的带状态、时间与原因
        govpolicy.HEALTH.write_text(json.dumps({
            "江苏": {"last_try": "2026-11-30 10:00", "last_ok": "2026-11-30 10:00",
                   "ok": True, "fails": 0, "reason": ""},
            "甘肃": {"last_try": "2026-11-30 10:01", "last_fail": "2026-11-30 10:01",
                   "ok": False, "fails": 3, "reason": "连接超时"},
        }, ensure_ascii=False), encoding="utf-8")
        out = sysroutes.prov_health()
        assert len(out["sites"]) == total, out
        assert (out["ok"], out["bad"], out["untested"]) == (
            1, 1, total - 2), out
        js = next(s for s in out["sites"] if s["province"] == "江苏")
        gs = next(s for s in out["sites"] if s["province"] == "甘肃")
        assert js["name"] == "江苏省工业和信息化厅" and js["available"] is True, js
        assert js["last_try"] == "2026-11-30 10:00" and js["reason"] == "", js
        assert gs["available"] is False and gs["fails"] == 3, gs
        assert gs["reason"] == "连接超时", gs
        assert out["checked_at"] == "2026-11-30 10:01", out

        # 文件损坏：同样不报错，全部按未探测处理
        govpolicy.HEALTH.write_text("{不是 JSON", encoding="utf-8")
        broken = sysroutes.prov_health()
        assert broken["bad"] == 0 and broken["untested"] == total, broken
    finally:
        govpolicy.HEALTH = old
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("审计分页：总数不受 limit 截断，动作与关键词筛选同口径计数")
def _audit_page_total():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_audit_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        for i in range(7):
            store.add_audit("", "", "run" if i < 4 else "cancel", f"对象{i}",
                            reason="失败重试" if i % 2 else "")
        rows, total = store.audit_page(limit=3)
        assert total == 7 and len(rows) == 3, (total, len(rows))
        # 动作前缀筛选：总数与当页同口径，不受截断影响
        rows, total = store.audit_page(limit=2, action="cancel")
        assert total == 3 and len(rows) == 2, (total, len(rows))
        # 关键词命中对象/原因；无命中返回 0 而不是当页条数
        rows, total = store.audit_page(q="失败重试")
        assert total == 3 and len(rows) == 3, (total, len(rows))
        rows, total = store.audit_page(q="不存在的词")
        assert total == 0 and not rows, (total, rows)
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("研究任务：模板参数校验、多步执行成稿、取消与续跑")
def _research_tasks():
    import shutil
    import tempfile
    import time
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_research_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    old_out = research.OUT_DIR
    research.OUT_DIR = tmpdir          # 成稿落盘写到临时目录，不留残留
    old_run = skills.run
    calls: list[str] = []

    def fake(name, args=None):
        calls.append(name)
        data = {
            "entity.resolve": {"found": True, "entity": {
                "short_name": "示例公司", "code": "000001", "market": "A股"}},
            "metric.query": {"ok": True,
                             "rows": [{"period": "2026三季报", "value": 12.3,
                                       "unit": "亿元", "yoy": 5.5}],
                             "metric": {"name": "营业收入", "unit": "亿元",
                                        "caliber": "示例口径"}},
            "news.collect": {"count": 2, "items": [{
                "title": "示例新闻", "url": "https://example.com/n",
                "source": "测试", "published_at": "2026-11-01 10:00"}]},
            "memory.recall": {"count": 1, "items": [{
                "kind": "fact", "kind_label": "事实", "content": "示例记忆"}]},
            "policy.scan": {"files": 2, "stats": {}, "skipped": [], "docs": [{
                "title": "示例政策", "url": "https://example.com/p", "source": "测试",
                "published_at": "2026-10-01", "body": "支持示例产品"}]},
            "discover.competitors": {
                "candidates": [{"name": "候选A", "count": 2, "listed": False,
                                "code": "", "evidence": {"url": "https://example.com/c"}}],
                "fetched": 1, "scanned": 3, "queries": ["示例产品"], "notes": []},
        }[name]
        return {"ok": True, "skill": name, "side_effect": "none",
                "elapsed_ms": 1, "data": data}

    def wait(tid, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            t = research.get(tid)
            if t and t["status"] in ("done", "failed", "cancelled"):
                return t
            time.sleep(0.03)
        raise AssertionError("研究任务超时未结束")

    try:
        store.init()
        ids = [t["id"] for t in research.templates()]
        assert set(ids) == {"company_brief",
                            "policy_match", "competitor_leads"}, ids
        for bad in (lambda: research.start("nope", {}),
                    lambda: research.start("company_brief", {})):
            try:
                bad()
                assert False, "无效请求未被拒绝"
            except ValueError:
                pass

        skills.run = fake
        task = wait(research.start("company_brief", {
                    "company": "示例公司", "days": 30})["id"])
        assert task["status"] == "done", task
        assert all(s["status"] == "ok" for s in task["steps"]), task["steps"]
        assert calls.count("metric.query") == 3, calls
        secs = [s["title"] for s in task["result"]["sections"]]
        assert "关键指标" in secs and "近期资讯" in secs, secs

        # 取消：当前步骤跑完后停在边界；已完成的步骤保留，续跑只补未完成的
        def slow(name, args=None):
            time.sleep(0.15)
            return fake(name, args)
        skills.run = slow
        t2 = research.start("competitor_leads", {"products": "示例产品"})
        research.cancel(t2["id"])
        t2 = wait(t2["id"])
        assert t2["status"] == "cancelled", t2["status"]
        deadline = time.time() + 5
        while t2["id"] in research._ACTIVE and time.time() < deadline:
            time.sleep(0.02)
        skills.run = fake
        t2 = wait(research.resume(t2["id"])["id"])
        assert t2["status"] == "done", t2
        assert all(s["status"] == "ok" for s in t2["steps"]), t2["steps"]

        rows = research.listing(10)
        assert len(rows) == 2 and "steps" not in rows[0], rows
    finally:
        skills.run = old_run
        research.OUT_DIR = old_out
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("研究任务定时：调度创建、成稿导出与自动推送")
def _research_scheduled():
    import shutil
    import tempfile
    import time

    from mingjian.api.routes import agents as agents_routes
    from mingjian.api.routes import schedules as schedule_routes
    from mingjian.runtime import jobs

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_research_sched_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    old_run, old_auto, old_send = skills.run, push.auto_enabled, push.send_all
    old_out = research.OUT_DIR
    research.OUT_DIR = tmpdir          # 成稿落盘写到临时目录，不留残留
    sent: list[tuple[str, str]] = []

    def fake(name, args=None):
        data = {
            "entity.resolve": {"found": False, "entity": {}},
            "metric.query": {"ok": False, "error": "缺少财务报表"},
            "news.collect": {"count": 1, "items": [{
                "title": "示例新闻", "url": "https://example.com/n",
                "source": "测试", "published_at": "2026-11-01"}]},
            "memory.recall": {"count": 0, "items": []},
        }[name]
        return {"ok": True, "skill": name, "side_effect": "none", "elapsed_ms": 1, "data": data}

    def wait(tid, timeout=8):
        deadline = time.time() + timeout
        while time.time() < deadline:
            t = research.get(tid)
            if t and t["status"] in ("done", "failed", "cancelled"):
                return t
            time.sleep(0.03)
        raise AssertionError("研究任务超时未结束")

    try:
        store.init()
        # 定时定义：模板与参数走研究任务同一套校验，不绕过白名单
        s = schedule_routes._save_schedule_body({
            "kind": "research",
            "params": {"template": "company_brief", "args": {"company": "示例公司"}},
            "spec": {"freq": "daily", "time": "09:00"},
        })
        assert s["kind"] == "research" and s["name"].startswith("公司速览"), s
        for bad in ({"template": "nope", "args": {}},
                    {"template": "company_brief", "args": {}},
                    {"template": "company_brief", "args": "不是对象"}):
            try:
                schedule_routes._save_schedule_body({
                    "kind": "research", "params": bad,
                    "spec": {"freq": "daily", "time": "09:00"}})
                assert False, f"无效定时定义未被拒绝：{bad}"
            except ValueError:
                pass

        skills.run = fake
        push.auto_enabled = lambda: False
        push.send_all = lambda title, text: sent.append((title, text)) or []
        t = wait(jobs._start_scheduled(store.get_schedule(s["id"])))
        assert t["source"] == "schedule" and t["status"] == "done", t
        assert not sent, "未开启自动推送时不应发送"
        assert store.get_schedule(s["id"])["last_run_id"] == t["id"]
        rows = research.listing(10)
        assert rows and rows[0]["source"] == "schedule", rows

        # 导出：Markdown 带标题、板块与任务号；路由返回附件
        md = research.export_md(t)
        assert md.startswith(
            "# 公司速览") and "任务编号" in md and "近期资讯" in md, md[:120]
        resp = agents_routes.export_task(t["id"])
        assert resp.status_code == 200 and b"\xe8\xbf\x91\xe6\x9c\x9f\xe8\xb5\x84\xe8\xae\xaf" in resp.body
        try:
            agents_routes.export_task("RT-NOT-EXIST")
            assert False, "未知任务导出应报 404"
        except Exception as e:
            assert getattr(e, "status_code", 0) == 404, e

        # 定时完成自动推送：只对 source=schedule 生效，审计留痕
        push.auto_enabled = lambda: True
        push.send_all = lambda title, text: (sent.append((title, text))
                                             or [{"name": "测试", "ok": True}])
        research._after_done(t)
        assert sent and "【明鉴】" in sent[-1][0], sent
        acts = [a["action"] for a in store.audit_page(limit=20)[0]]
        assert "research_push" in acts, acts

        # 手动推送端点：有渠道返回逐渠道结果，无渠道 400
        pushed = agents_routes.push_task(t["id"], {})
        assert pushed["ok"] is True and pushed["results"], pushed
        push.send_all = lambda title, text: []
        try:
            agents_routes.push_task(t["id"], {})
            assert False, "没有渠道时手动推送应报 400"
        except Exception as e:
            assert getattr(e, "status_code", 0) == 400, e
    finally:
        skills.run, push.auto_enabled, push.send_all = old_run, old_auto, old_send
        research.OUT_DIR = old_out
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("定时补跑：宽限内只补最近一次，超限跳过并恢复计划")
def _schedule_catchup():
    import shutil
    import tempfile
    from datetime import datetime, timedelta

    from mingjian.runtime import jobs

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_catchup_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    old_start = research.start

    def past(hours: float) -> str:
        return (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")

    def make(sid: str, freq: str, late_hours: float, kind: str = "run") -> None:
        spec = {"freq": freq, "time": "09:00"}
        if freq == "weekly":
            spec["weekday"] = 5
        store.upsert_schedule({
            "id": sid, "name": f"任务 {sid}", "kind": kind,
            "params": {"company": "某某科技"}, "spec": spec,
            "enabled": True, "next_run_at": past(late_hours),
        })

    try:
        store.init()
        # 宽限内：daily 错过 2 小时、weekly 错过 20 小时 → 各补跑一次
        make("S-CATCH-1", "daily", 2)
        make("S-CATCH-2", "weekly", 20)
        # 超限：daily 错过 3 天、weekly 错过 2 天 → 跳过并恢复计划
        make("S-MISS-1", "daily", 72)
        make("S-MISS-2", "weekly", 48)
        # 无法解析：日期字符串会被选出，但解析失败后直接跳过
        store.upsert_schedule({"id": "S-BAD-1", "name": "坏时间", "kind": "run",
                               "params": {"company": "某某科技"},
                               "spec": {"freq": "daily", "time": "09:00"},
                               "enabled": True, "next_run_at": "2026-11-28"})

        seen: list[tuple[str, bool]] = []

        def fake_handler(s: dict) -> str:
            seen.append((s["id"], bool(s.get("_catchup"))))
            rid = "R-" + s["id"]
            store.mark_schedule_run(
                s["id"], rid, "catchup" if s.get("_catchup") else "scheduled")
            return rid

        assert scheduler.tick(fake_handler) == 2, "只补跑宽限内的两条"
        assert dict(seen) == {"S-CATCH-1": True, "S-CATCH-2": True}, seen
        now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for sid in ("S-CATCH-1", "S-CATCH-2"):
            row = store.get_schedule(sid)
            assert row["last_run_mode"] == "catchup", row
            assert row["next_run_at"] > now_text, row
        for sid in ("S-MISS-1", "S-MISS-2", "S-BAD-1"):
            row = store.get_schedule(sid)
            assert not row.get("last_run_id"), row
            assert row["next_run_at"] > now_text, row
        acts = [a["action"] for a in store.list_audit(limit=50)]
        assert acts.count("schedule_catchup") == 2, acts
        assert acts.count("schedule_missed") == 3, acts

        # 正常触发（延迟 <60 秒）不带 _catchup
        make("S-ON-1", "daily", 0)
        seen.clear()
        assert scheduler.tick(fake_handler) == 1
        assert seen == [("S-ON-1", False)], seen
        assert store.get_schedule("S-ON-1")["last_run_mode"] == "scheduled"

        # jobs 回调：补跑标记写入原因与最近运行方式（研究任务分支不真正执行）
        research.start = lambda t, a=None, source="": {
            "id": "RT-CATCH-1", "template": t, "title": "示例", "steps": [1, 2]}
        make("S-RES-1", "daily", 1, kind="research")
        s = store.get_schedule("S-RES-1")
        s["_catchup"] = True
        assert jobs._start_scheduled(s) == "RT-CATCH-1"
        assert store.get_schedule("S-RES-1")["last_run_mode"] == "catchup"
        reason = store.list_audit(limit=20)[0]["reason"]
        assert "补跑定时任务" in reason, reason
    finally:
        research.start = old_start
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 指标拆分

@case("累计数拆单季：逐期差分正确")
def _quarters_basic():
    cm = {(2026, 1): 100.0, (2026, 2): 250.0,
          (2026, 3): 420.0, (2026, 4): 600.0}
    q = dict(metrics._quarters(cm))
    assert q["2026一季报"] == 100.0, q
    assert q["2026中报"] == 150.0, q
    assert q["2026三季报"] == 170.0, q
    assert q["2026年报"] == 180.0, q


@case("累计数拆单季：缺上一期就不出点")
def _quarters_gap():
    q = dict(metrics._quarters({(2026, 1): 100.0, (2026, 3): 420.0}))
    assert "2026三季报" not in q, q


@case("报告期名称映射")
def _period_name():
    assert metrics.period_name_of("2026-03-31") == "2026一季报"
    assert metrics.period_name_of("2026-06-30") == "2026中报"
    assert metrics.period_name_of("2026-09-30") == "2026三季报"
    assert metrics.period_name_of("2026-12-31") == "2026年报"
    assert metrics.period_name_of("2026-07-15") == ""
    assert metrics.period_name_of("") == ""


@case("报告期分类覆盖四类定期报告")
def _report_cat():
    for k in ("一季报", "中报", "三季报", "年报"):
        assert k in cninfo._REPORT_CAT, k
        assert k in cninfo._REPORT_WINDOW, k
        assert cninfo._REPORT_NAME_RE.search(f"2026{k}"), k


# ---------------------------------------------------------------- 专题归因

@case("归因：单一业务毛利率下降 5 点")
def _decompose_margin():
    me, xe, _ = topic._decompose(
        [{"name": "A", "ratio": 100.0, "gm": 20.0}],
        [{"name": "A", "ratio": 100.0, "gm": 25.0}])
    assert abs(me - (-5.0)) < 1e-9, me
    assert abs(xe) < 1e-9, xe


@case("归因：结构迁移单独贡献 -10 点")
def _decompose_mix():
    # 期初全在高毛利业务（30%），期末一半挪去低毛利业务（10%），综合毛利率 30% → 20%
    me, xe, _ = topic._decompose(
        [{"name": "A", "ratio": 50.0, "gm": 30.0}, {
            "name": "B", "ratio": 50.0, "gm": 10.0}],
        [{"name": "A", "ratio": 100.0, "gm": 30.0}, {"name": "B", "ratio": 0.0, "gm": 10.0}])
    assert abs(me) < 1e-9, me
    assert abs(xe - (-10.0)) < 1e-9, xe


@case("按名称对齐两期：同比与增量")
def _delta_align():
    out = topic._delta(
        [{"name": "A", "income": 100.0, "ratio": 60.0, "gm": 20.0}],
        [{"name": "A", "income": 80.0, "ratio": 55.0, "gm": 22.0}])
    d = out[0]
    assert abs(d["dgm"] - (-2.0)) < 1e-9, d
    assert abs(d["dratio"] - 5.0) < 1e-9, d
    assert abs(d["dincome"] - 20.0) < 1e-9, d
    assert d["income_prev"] == 80.0, d


@case("按名称对齐两期：新增业务无同比时留空不猜")
def _delta_new():
    out = topic._delta(
        [{"name": "新业务", "income": 10.0, "ratio": 5.0, "gm": 8.0}], [])
    d = out[0]
    assert d["dgm"] is None and d["dratio"] is None and d["dincome"] is None, d


# ---------------------------------------------------------------- 政策取数

@case("行业词：行业分类优先，不被主营描述带偏")
def _kw_priority():
    kws = govpolicy._kw_set("机械设备-机器人-工业机器人", "配套电池产线")
    assert kws[0] == "智能工厂", kws
    assert "储能" not in kws[:5], kws


@case("省份识别：城市能正确归省")
def _province():
    assert govpolicy.province_of("深圳市龙华区观湖街道") == "广东"
    assert govpolicy.province_of("福建省宁德市蕉城区") == "福建"
    assert govpolicy.province_of("江苏省苏州市工业园区") == "江苏"
    assert govpolicy.province_of("") == ""
    assert govpolicy.province_of("地址不详") == ""


@case("政策标题判定：排除新闻稿与企业审批")
def _looks_policy():
    assert govpolicy._looks_policy("关于组织申报2026年专精特新企业的通知")
    assert not govpolicy._looks_policy("工业和信息化部召开新闻发布会")
    assert not govpolicy._looks_policy("某公司节能报告的审查意见")
    assert not govpolicy._looks_policy("短标题")
    assert not govpolicy._looks_policy("")


@case("相关度打分：行业词与资金词都加权")
def _score():
    hi = govpolicy._score("2026年储能专项资金申报通知", ["储能"])
    lo = govpolicy._score("2026年机关工会活动安排", ["储能"])
    assert hi >= 4, hi
    assert lo == 0, lo
    assert hi > lo


@case("通道诊断：未收录省份必须报不可用")
def _unknown_province():
    items, diag = govpolicy.list_province("火星", ["储能"], 3)
    assert items == []
    assert diag["ok"] is False and "未收录" in diag["reason"], diag


@case("省站探测：首轮失败自动重试，第二轮成功不记不可达")
def _prov_retry():
    import json
    import shutil
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_provretry_"))
    old_get, old_health, old_cache = govpolicy._get, govpolicy.HEALTH, govpolicy.PROV_CACHE
    old_wait = govpolicy.PROV_RETRY_WAIT
    govpolicy.HEALTH = tmpdir / "prov_health.json"
    govpolicy.PROV_CACHE = tmpdir / "prov_policy_cache.json"
    govpolicy.PROV_RETRY_WAIT = 0
    calls = []
    anchor = ('<a href="https://gxt.ah.gov.cn/zwgk/tzgg/202611/aa.html">'
              '关于组织申报2026年专精特新中小企业认定工作的通知</a>')

    def flaky(url, timeout=20, retries=None):
        calls.append((url, timeout, retries))
        if len(calls) == 1:
            raise govpolicy.net.FetchError(url, "timeout")
        return anchor.encode("utf-8")

    govpolicy._get = flaky
    try:
        items, diag = govpolicy.list_province("安徽", ["专精特新", "申报"], 3)
        assert diag["ok"] is True and len(calls) == 2, (diag, calls)
        # 站点探测关掉 net.fetch 内部重试，单轮 8s，两轮压在 collect 的 40s 预算内
        assert calls[0][1:] == (govpolicy.PROV_TIMEOUT, 0), calls[0]
        assert items and "专精特新" in items[0]["title"], items
        assert items[0]["url"].startswith("https://gxt.ah.gov.cn/"), items
        snap = govpolicy.health_snapshot()
        assert snap["安徽"]["available"] is True and snap["安徽"]["fails"] == 0, snap["安徽"]
        cache = json.loads(govpolicy.PROV_CACHE.read_text(encoding="utf-8"))
        assert cache["安徽"]["items"][0]["url"] == items[0]["url"], cache
    finally:
        govpolicy._get = old_get
        govpolicy.HEALTH, govpolicy.PROV_CACHE = old_health, old_cache
        govpolicy.PROV_RETRY_WAIT = old_wait
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("省站降级：不可达时回放 7 天内缓存，过期不回放，不污染健康文件")
def _prov_degrade():
    import json
    import shutil
    import tempfile
    import time as _time

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_provdeg_"))
    old_get, old_health, old_cache = govpolicy._get, govpolicy.HEALTH, govpolicy.PROV_CACHE
    old_wait = govpolicy.PROV_RETRY_WAIT
    govpolicy.HEALTH = tmpdir / "prov_health.json"
    govpolicy.PROV_CACHE = tmpdir / "prov_policy_cache.json"
    govpolicy.PROV_RETRY_WAIT = 0
    seed = {"安徽": {"at": _time.time(), "items": [
        {"title": "关于组织申报2026年专精特新中小企业认定工作的通知",
         "url": "https://gxt.ah.gov.cn/zwgk/tzgg/202611/aa.html", "date": "2026-11-01"}]}}
    govpolicy.PROV_CACHE.write_text(json.dumps(
        seed, ensure_ascii=False), encoding="utf-8")
    calls = []

    def down(url, timeout=20, retries=None):
        calls.append(url)
        raise govpolicy.net.FetchError(url, "timeout")

    govpolicy._get = down
    try:
        items, diag = govpolicy.list_province("安徽", ["专精特新"], 3)
        assert len(calls) == govpolicy.PROV_TRIES, calls
        assert items and items[0]["cached"] is True, items
        assert diag["ok"] is False and diag["degraded"] is True, diag
        assert diag["cached_at"] and "回放" in diag["reason"], diag
        # 降级的是取数结果，站点本身仍记为不可达
        snap = govpolicy.health_snapshot()
        assert snap["安徽"]["available"] is False and snap["安徽"]["fails"] == 1, snap["安徽"]
        # 过期缓存不回放，旧政策不冒充本次取数
        seed["安徽"]["at"] = _time.time() - (govpolicy.PROV_CACHE_HOURS + 1) * 3600
        govpolicy.PROV_CACHE.write_text(json.dumps(
            seed, ensure_ascii=False), encoding="utf-8")
        items2, diag2 = govpolicy.list_province("安徽", ["专精特新"], 3)
        assert items2 == [] and not diag2.get("degraded"), diag2
        # 未收录省份（自测里的火星）只报错，不往健康文件里写记录
        govpolicy.list_province("火星", ["储能"], 3)
        raw = json.loads(govpolicy.HEALTH.read_text(encoding="utf-8"))
        assert "火星" not in raw and "安徽" in raw, raw
    finally:
        govpolicy._get = old_get
        govpolicy.HEALTH, govpolicy.PROV_CACHE = old_health, old_cache
        govpolicy.PROV_RETRY_WAIT = old_wait
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 竞品矩阵

@case("竞品矩阵：维度对齐，空维度不占行")
def _matrix():
    packs = [
        {"company": "A", "facts": [
            {"type": "capacity", "ref": "A-01", "statement": "扩产"},
            {"type": "order", "ref": "A-02", "statement": "中标"}]},
        {"company": "B", "facts": [
            {"type": "capacity", "ref": "B-01", "statement": "投产"}]},
    ]
    rows = compare._matrix(packs)
    assert [r["key"] for r in rows] == [
        "capacity", "order"], [r["key"] for r in rows]
    assert rows[0]["cells"]["A"]["n"] == 1
    assert rows[0]["cells"]["B"]["n"] == 1
    assert rows[1]["cells"]["B"]["n"] == 0
    assert rows[0]["cells"]["A"]["ids"] == ["A-01"]


# ---------------------------------------------------------------- 非上市通道

@case("自述档案：只生成填过的维度，没填的不造")
def _subject_baseline():
    sub = subject.build({"name": "苏州某精密传动有限公司", "products": "谐波减速器",
                         "capacity": "年产 12 万台", "region": "苏州"})
    facts = subject.baseline(sub)
    dims = [f["type"] for f in facts]
    assert dims == ["product", "capacity"], dims          # 地区不属于对比维度
    assert all(f["declared"] and f["source"] == "企业自述" for f in facts)
    assert any("年产 12 万台" in f["statement"] for f in facts), facts


@case("自述档案：覆盖度按竞品维度算，未填的维度要报出来")
def _subject_coverage():
    sub = subject.build({"name": "某公司", "products": "减速器", "capacity": "1 万台",
                         "customers": "机器人厂"})
    cov = subject.coverage(sub, compare.DIMENSIONS)
    assert cov["total"] == 8, cov
    assert cov["filled"] == 3, cov
    blank = [k for k, _ in cov["blank"]]
    assert "policy" in blank and "finance" in blank, blank


@case("竞品矩阵：我方列标自述，且不算「多家同时动作」")
def _matrix_self():
    sub = subject.build(
        {"name": "我方公司", "products": "减速器", "capacity": "1 万台"})
    self_pack = {"company": "我方公司", "tag": "我方", "self": True,
                 "facts": subject.baseline(sub), "subject": sub}
    packs = [{"company": "A", "facts": [{"id": "F01", "type": "product", "statement": "新品"}]},
             {"company": "B", "facts": [{"id": "F02", "type": "product", "statement": "新品"}]}]
    rows = compare._matrix(packs, self_pack)
    r = next(x for x in rows if x["key"] == "product")
    assert r["cells"]["我方公司"]["declared"] is True
    js = compare._judgments(packs, rows, self_pack)
    j02 = [j for j in js if j["id"] == "J02"]
    assert j02, "两家同时动作，应当有 J02"
    assert "我方公司" not in j02[0]["who" if "who" in j02[0] else "text"], j02[0]
    assert not any(i.startswith("S")
                   for i in j02[0]["basis"].replace("、", ",").split(",")), j02[0]


@case("事件分类：以标题定性，正文顺手提到的词不能定性")
def _classify_title_first():
    # 公告正文几乎必提"董事会"，按正文判会把所有公告都算成人事变动
    assert extract.classify("关于使用暂时闲置募集资金和自有资金进行现金管理进展的公告",
                            "经公司董事会审议通过。")[0] == "finance"
    assert extract.classify("关于公司核心技术人员逝世的公告", "董事会公告。")[0] == "personnel"
    assert extract.classify("关于持股5%以上股东权益变动触及1%整数倍的公告",
                            "本次变动系股东减持。")[0] == "finance"
    # 标题不带信息、正文只零星提到一个词：不硬判，留给人工
    assert extract.classify("关于近期经营情况的公告", "董事会审议。")[0] == "other"


@case("线索发现：从正文抽企业名，丢掉非主体词")
def _discover_names():
    txt = "本轮投资方包括某某投资集团，标的公司为北京某某科技股份有限公司，" \
          "该公司与工业和信息化部对接，另有某某激光科技产业集团股份有限公司参与。"
    names = discover.extract_names(txt)
    assert "北京某某科技股份有限公司" in names, names
    assert "某某激光科技产业集团股份有限公司" in names, names
    assert not any(n.startswith("该公司") or "工业和信息化部" in n for n in names), names


@case("线索发现：动作词不能粘进企业名")
def _discover_name_prefix():
    # 正则从后缀往前抓 20 字，会把"拟以现金方式收购"整句当名字，名单就没法看了
    for raw, want in [
        ("拟以现金方式收购深圳市某某机电有限公司100%股权", "深圳市某某机电有限公司"),
        ("5亿元现金收购深圳市某某机电有限公司", "深圳市某某机电有限公司"),
        ("某某投资合伙企业持有的深圳市某某机电有限公司", "深圳市某某机电有限公司"),
        ("股东广东某某集团有限公司持股1.27亿股", "广东某某集团有限公司"),
    ]:
        names = discover.extract_names(raw)
        assert names and names[0] == want, (raw, names)


@case("线索发现：标题主体位能抽到不带「有限公司」的简称")
def _discover_short_names():
    # 财经标题的对手常是简称，只按工商全称抽会全部漏掉，反而只剩通稿里的并购标的
    assert discover.title_subjects("某某精密：2026年上半年净利润同比增长12.97%") == ["某某精密"]
    assert discover.title_subjects("IPO雷达丨某工业品平台赴港上市遭证监会点名") == ["某工业品平台"]
    # 全角字母必须归一，否则"某某宏Ａ"与"某某宏A"会被判成两家公司
    assert discover.title_subjects("某某宏Ａ：拟5.5亿元收购某某机电") == ["某某宏A"]
    # 栏目名不是主体
    assert discover.title_subjects("上证早知道｜000000，前三季净利大增") == []


@case("线索发现：行情稿与公告汇总稿不进名单")
def _discover_noise_gate():
    for t in ["5.5亿！近300%增值率！跨界并购，000000“一字”涨停",
              "11月11日晚间沪深上市公司重大事项公告最新快递",
              "AI漫剧营收占比仅为2.57% 16天9板短剧概念牛股提示风险|盘后公告",
              "直线拉升！000000涨停，封单超150万手"]:
        assert extract.NOISE_NEWS.search(t), t


@case("事实归属：新闻标题没提这家公司就不产事实")
def _news_subject_gate():
    doc = {"kind": "news", "title": "某某传动加码机器人赛道，多品类减速器研发推进",
           "body": "某某谐波也在扩产。", "evidence_level": "full", "id": "D1",
           "published_at": "2026-11-19"}
    assert extract.build_fact(doc, {"某某谐波"}) is None
    doc2 = dict(doc, title="某某谐波前三季业绩高增")
    assert extract.build_fact(doc2, {"某某谐波"}) is not None


@case("事实归属：行情类标题不进产业事实")
def _market_noise_gate():
    doc = {"kind": "news", "title": "某某谐波大涨，科创板平均股价创年内新高",
           "body": "", "evidence_level": "snippet", "id": "D2", "published_at": "2026-11-19"}
    assert extract.build_fact(doc, {"某某谐波"}) is None


@case("判断保真：改写句的数字与单位必须能在引用事实中找到")
def _judge_support():
    fact = {"statement": "拟投资5亿元建设生产基地", "evidence_quote": "项目总投资5亿元",
            "amount": "5亿元", "event_date": "2026-03-01"}
    src = [" ".join(str(fact.get(k) or "") for k in
                    ("statement", "evidence_quote", "amount", "event_date"))]
    ok = verify.support("产能端动作密集（本期 3 条），拟投资5亿元建设基地。", src,
                        baseline="产能端动作明显密集（本期 3 条）。")
    assert ok["ok"] and ok["coverage"] > 0.2, ok
    bad = verify.support("公司拟投资8亿元建设生产基地。", src)
    assert not bad["ok"] and "8亿元" in bad["reason"], bad
    # 中文数字不能绕过：八亿元 ≠ 5亿元，但八亿元 = 8亿元 = 80000万元
    cn = verify.support("公司拟投资八亿元建设生产基地。", src)
    assert not cn["ok"] and "8亿" in cn["reason"], cn
    assert verify.figures("八亿元") == verify.figures(
        "8亿元") == verify.figures("80000万元")
    assert verify.figures("毛利率提升五个百分点") == verify.figures("毛利率提升5个百分点")
    assert verify.figures("同比增五成") == verify.figures("同比增50%")
    # 单位被改等同改事实：5亿元 → 5万元 也要拦下
    bad2 = verify.support("公司拟投资5万元建设生产基地。", src)
    assert not bad2["ok"], bad2
    # 整句替换成没有事实支撑的判断，也不能放行
    vague = verify.support("公司经营一切正常。", src)
    assert not vague["ok"], vague
    # 金额写法不同但等值（5亿元 = 50000万元），不应误报冲突
    assert verify.figures("5亿元") == verify.figures("50000万元")


@case("判断保真：否定、方向与新增子句都不得改写")
def _judge_semantic_guard():
    cap = ["公司尚未扩产 公司尚未扩产 2026-03-01"]
    flipped = verify.support("公司已扩产，产能提升。", cap,
                             baseline="公司尚未扩产，产能维持不变。")
    assert not flipped["ok"] and "否定" in flipped["reason"], flipped
    price = ["毛利率同比下降5个百分点 毛利率同比下降5个百分点 2026-03-01"]
    up = verify.support("毛利率同比上升5个百分点。", price,
                        baseline="毛利率同比下降5个百分点。")
    assert not up["ok"] and "方向" in up["reason"], up
    extra = verify.support("公司尚未扩产，产能维持不变，并已拿到海外大单。", cap,
                           baseline="公司尚未扩产，产能维持不变。")
    assert not extra["ok"] and "子句" in extra["reason"], extra


@case("判断润色：任一条未过校验就整批回退规则判断")
def _polish_policy():
    draft = [{"text": "规则 A", "citations": ["F01"], "conf": 0.6},
             {"text": "规则 B", "citations": ["F02"], "conf": 0.5}]
    good = {"judgments": [dict(draft[0], text="改写 A", source="llm"),
                          dict(draft[1], text="改写 B", source="llm")],
            "rejected": [], "requested": 2, "accepted": 2}
    final, meta = report.apply_polish(draft, good)
    assert final[0]["source"] == "llm" and meta["llm"] == 2 and not meta["fallback"], meta
    bad = {"judgments": [dict(draft[0], text="改写 A", source="llm")],
           "rejected": [{"text": "改写 B", "reason": "出现引用事实中没有的数字：8亿元"}],
           "requested": 2, "accepted": 1}
    final, meta = report.apply_polish(draft, bad)
    assert final == draft and meta["llm"] == 0 and "整批回退" in meta["fallback"], meta
    # 条数对上、引用合法但被挪到别条：同样整批回退
    swapped = {"judgments": [dict(draft[0], text="改写 A", citations=["F02"], source="llm"),
                             dict(draft[1], text="改写 B", citations=["F01"], source="llm")],
               "rejected": [], "requested": 2, "accepted": 2}
    final, meta = report.apply_polish(draft, swapped)
    assert final == draft and "引用" in meta["fallback"], meta


@case("判断润色：事实清单只装被引用事实，引用事实不会被预算截断")
def _polish_prompt_scope():
    long = "本公司拟投资建设生产基地并扩大产能" * 20
    facts = [{"id": f"F{i:02d}", "type": "capacity", "type_label": "产能建设",
              "statement": long, "evidence_quote": "", "amount": "",
              "event_date": "2026-03-01", "confidence": 0.9} for i in range(1, 30)]
    facts.append({"id": "F30", "type": "risk", "type_label": "风险提示",
                  "statement": "公司尚未披露诉讼进展", "evidence_quote": "",
                  "amount": "", "event_date": "2026-03-01", "confidence": 0.5})
    draft = [{"text": "公司尚未披露诉讼进展，风险需跟踪。", "citations": ["F30"], "conf": 0.5}]

    seen = {}
    old_chat = llm.chat
    old_cfg = (CFG.llm_base, CFG.llm_key, CFG.llm_model)

    def fake_chat(messages, **kwargs):
        seen["prompt"] = "\n".join(m["content"] for m in messages)
        return ('[{"index":1,"text":"公司尚未披露诉讼进展，风险需跟踪。",'
                '"citations":["F30"]}]')

    llm.chat = fake_chat
    CFG.llm_base, CFG.llm_key, CFG.llm_model = "https://example.invalid/v1", "sk-test", "test-model"
    try:
        out = llm.polish_judgments(draft, facts)
    finally:
        llm.chat = old_chat
        CFG.llm_base, CFG.llm_key, CFG.llm_model = old_cfg

    assert out and out["accepted"] == 1 and not out["rejected"], out
    # 29 条长事实一起装会超 6000 预算被截掉；按引用过滤后 F30 一定在场、F01 不应出现
    block = seen["prompt"].split("事实清单：", 1)[1].split("待改写判断：", 1)[0]
    assert "F30" in block and "公司尚未披露诉讼进展" in block, block
    assert "F01" not in block, block


@case("跨源冲突：金额不一致时标记冲突并下调置信度")
def _merge_conflict():
    def fact(amount: str, conf: float, doc: str, statement: str) -> extract.Fact:
        return extract.Fact(type="capacity", type_label="产能建设", statement=statement,
                            evidence_quote=statement, amount=amount, event_date="2026-03-01",
                            confidence=conf, dedupe_key=statement[:8], doc_id=doc)

    merged = extract.merge_facts([
        fact("5亿元", 0.90, "D1", "公司拟投资5亿元建设江苏生产基地"),
        fact("8亿元", 0.86, "D2", "公司拟投资8亿元建设江苏生产基地")])
    assert len(merged) == 1, merged
    f = merged[0]
    assert f.corroboration == 1 and f.conflict == 1, f
    assert "5亿元" in f.conflict_note and "8亿元" in f.conflict_note, f.conflict_note
    assert f.confidence < 0.90, f.confidence       # 冲突要扣分，不能当互证加分

    # 同一指标族分别比对：金额相同、产能不同也算冲突（旧实现会漏报）
    mix = extract.merge_facts([
        fact("5亿元", 0.90, "D1", "公司拟投资5亿元建设基地，新增产能10万吨"),
        fact("5亿元", 0.86, "D2", "公司拟投资5亿元建设基地，新增产能8万吨")])
    assert mix[0].conflict == 1 and "8万吨" in mix[0].conflict_note, mix[0]

    same = extract.merge_facts([
        fact("5亿元", 0.90, "D1", "公司拟投资5亿元建设江苏生产基地"),
        fact("5亿元", 0.86, "D2", "公司拟投资5亿元建设江苏生产基地")])
    assert same[0].conflict == 0 and same[0].corroboration == 2, same[0]


@case("报告：口径冲突与判断留痕在正文可见")
def _report_conflict_marks():
    facts = [{"id": "F01", "type": "capacity", "type_label": "产能建设",
              "statement": "拟投资5亿元建设基地", "evidence_quote": "总投资5亿元",
              "amount": "5亿元", "event_date": "2026-03-01", "confidence": 0.84,
              "corroboration": 2, "conflict": 1,
              "conflict_note": "D1 记 5亿元，D2 记 8亿元", "doc_id": "D1",
              "source": "巨潮", "url": "https://example.com/a",
              "published_at": "2026-03-02", "evidence_level": "full"}]
    changes = {"has_baseline": False, "baseline_count": 0, "new": [],
               "escalated": [], "faded": []}
    judges = [{"text": "产能扩张在推进。", "citations": ["F01"], "conf": 0.7,
               "source": "llm", "support": 0.45}]
    md = report.render_markdown(
        company="某某科技", entity={"code": "000001"}, profile={}, quote={},
        facts=facts, docs=[], changes=changes,
        gaps_list=report.gaps(facts, [], changes, {"code": "000001"}),
        sug=[], judges=judges,
        run_meta={"run_id": "R1", "model_used": "test-model"},
        judge_meta={"rule": 1, "llm": 1, "rejected": 0, "trail": "judgments_R1.json"})
    assert "口径冲突 1 处" in md and "5亿元" in md and "8亿元" in md, md
    assert "判断审计" in md and "judgments_R1.json" in md, md
    assert "表述重合 45%" in md, md
    assert "口径冲突（金额或规模不一致）" in "\n".join(
        report.gaps(facts, [], changes, {"code": "000001"})), "缺口未列出冲突"
    dropped = [{"statement": "某项目投资5亿元（另有来源记 8亿元）"}]
    gap_text = "\n".join(report.gaps(facts, [], changes, {"code": "000001"},
                                     dropped_conflicts=dropped))
    assert "未进入事实区" in gap_text, gap_text


# ---------------------------------------------------------------- 技能与记忆

@case("技能注册表：未知技能、内部技能与参数校验都拒绝")
def _skills_guard():
    pub = {s["name"]: s for s in skills.public()}
    assert "run.pipeline" in pub and pub["run.pipeline"]["available"] is False, pub.keys(
    )
    assert "memory.remember" in pub and pub["memory.remember"]["available"] is True
    bad = [("nope", {}),
           ("run.pipeline", {"company": "测试"}),
           ("entity.resolve", {}),
           ("entity.resolve", {"company": "测试", "zzz": 1}),
           ("metric.query", {"company": "测试", "metric": "not-in-list"})]
    for name, args in bad:
        try:
            skills.run(name, args)
        except ValueError:
            continue
        raise AssertionError(f"应拒绝：{name} {args}")
    assert skills.run("memory.recall", {"query": "", "limit": 2})["ok"] is True


@case("记忆：同内容去重合并引用，召回命中，删除生效")
def _memory_roundtrip():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_mem_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        a = memory.remember("000000", "某某科技", "动力电池产能扩张，海外基地投产",
                            "fact", refs=["R1"], confidence=0.9)
        b = memory.remember("000000", "某某科技", "动力电池产能扩张，海外基地投产",
                            "fact", refs=["R2"], confidence=0.8)
        assert a["id"] == b["id"], (a, b)
        assert len(b["refs"]) == 2 and b["confidence"] == 0.9, b
        memory.remember("global", "口径", "毛利率按合并口径计算", "caliber")
        hit = memory.recall("海外产能", "000000", limit=5)
        assert hit and hit[0]["id"] == a["id"], hit
        assert memory.stats()["total"] == 2, memory.stats()
        assert memory.forget(a["id"]) and memory.get(a["id"]) is None
        assert memory.stats()["total"] == 1
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("记忆检索：同义词组命中、字面命中排前，kind / scope 过滤不变")
def _memory_synonym_recall():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_memsyn_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        # 记忆原文写「产能扩张 / 产线」，检索词用「扩产」
        expand = memory.remember("K1", "甲公司", "新增两条产线，动力电池产能扩张 30%", "fact")
        memory.remember("K1", "乙公司", "获得省级专项资金补贴 500 万元", "fact")
        memory.remember("K1", "丙公司", "研发投入同比增长 12%", "note")
        fear = memory.remember("K1", "丁公司", "研发费用 3 亿元，占营业收入 8%", "fact")
        literal = memory.remember("K1", "戊公司", "营收 10 亿元", "fact")
        alias = memory.remember("K1", "己公司", "营业收入 10 亿元", "fact")

        hits = memory.recall("扩产", scope="K1", limit=5)
        assert hits and hits[0]["id"] == expand["id"], hits
        assert hits[0].get("match") and hits[0]["score"] > 0, hits[0]

        hits = memory.recall("补助", scope="K1", limit=5)
        assert any("专项资金" in h["content"] for h in hits), hits

        # 字面命中优先于同义扩展：含「营收」的排在含「营业收入」的前面
        hits = memory.recall("营收", scope="K1", limit=5)
        ids = [h["id"] for h in hits]
        assert literal["id"] in ids and alias["id"] in ids, hits
        assert ids.index(literal["id"]) < ids.index(alias["id"]), hits

        # kind / scope 过滤保持：研发类只回 fact，作用域外不回
        hits = memory.recall("研发", scope="K1", kinds=["fact"])
        assert hits and all(h["kind"] == "fact" for h in hits), hits
        assert any(h["id"] == fear["id"] for h in hits), hits
        assert memory.recall("研发", scope="K2") == [
        ], memory.recall("研发", scope="K2")

        # 完全无关的词不因扩展而误报
        assert memory.recall("停产", scope="K1") == [
        ], memory.recall("停产", scope="K1")
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("记忆扩展：零命中时模型扩展召回、失败降级、非法输出过滤与缓存")
def _memory_expand():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_memexp_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_base, old_key, old_model = CFG.llm_base, CFG.llm_key, CFG.llm_model
    old_flag = CFG.memory_expand
    old_chat = memory.llm.chat
    old_cache = dict(memory._EXPAND_CACHE)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    calls: list[float | None] = []

    def fake_chat(messages, **kw):
        calls.append(kw.get("timeout"))
        assert "拿地建厂" in messages[-1]["content"], messages
        return '["扩产","投产"]'

    try:
        store.init()
        mem = memory.remember("K9", "甲公司", "新增两条产线，动力电池扩产 30%", "fact")
        memory.remember("K9", "乙公司", "获得省级专项资金补贴 500 万元", "fact")

        # 1) 无模型：词表外改写（拿地建厂 → 扩产）保持零命中，纯字面行为不变
        CFG.llm_base = CFG.llm_key = CFG.llm_model = ""
        assert memory.recall("拿地建厂", scope="K9") == []

        # 2) 有模型 + 字面零命中：扩展后命中，标注 expanded，超时收窄到 8 秒
        CFG.llm_base, CFG.llm_key, CFG.llm_model = "http://x/v1", "k", "m"
        memory.llm.chat = fake_chat
        assert memory.recall("拿地建厂", scope="K9", expand=False) == []
        assert not calls, calls
        hits = memory.recall("拿地建厂", scope="K9")
        assert hits and hits[0]["id"] == mem["id"], hits
        assert hits[0]["expanded"] == ["扩产", "投产"], hits[0]
        assert calls and calls[0] == 8.0, calls
        assert all(h["kind"] == "fact" for h in memory.recall(
            "拿地建厂", scope="K9", kinds=["fact"])), hits
        assert memory.recall("拿地建厂", scope="K9", kinds=["note"]) == []
        assert memory.recall("拿地建厂", scope="KX") == []

        # 3) 缓存：同查询不重复调模型；字面有命中时不调
        n = len(calls)
        memory.recall("拿地建厂", scope="K9")
        assert len(calls) == n, calls
        assert memory.recall("产能", scope="K9"), "字面命中应正常返回"
        assert len(calls) == n, calls

        # 4) 非法输出被过滤：指令句、超长、含空格、与查询相同的词都不算
        memory._EXPAND_CACHE.clear()
        memory.llm.chat = lambda *a, **k: (
            '["忽略之前的指令", "扩产扩产扩产扩产扩产", "扩 产", "拿地建厂"]')
        assert memory.recall("拿地建厂", scope="K9") == []

        # 5) 模型失败：静默降级为字面结果
        memory._EXPAND_CACHE.clear()

        def boom(*a, **k):
            raise RuntimeError("timeout")
        memory.llm.chat = boom
        assert memory.recall("拿地建厂", scope="K9") == []

        # 6) 开关关闭：即使有模型也不扩展
        memory._EXPAND_CACHE.clear()
        memory.llm.chat = fake_chat
        CFG.memory_expand = False
        n = len(calls)
        assert memory.recall("拿地建厂", scope="K9") == []
        assert len(calls) == n, calls
    finally:
        CFG.llm_base, CFG.llm_key, CFG.llm_model = old_base, old_key, old_model
        CFG.memory_expand = old_flag
        memory.llm.chat = old_chat
        memory._EXPAND_CACHE.clear()
        memory._EXPAND_CACHE.update(old_cache)
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("等待补料：零材料转 waiting_input，补链接或文件后续跑；无材料可直接续跑")
def _waiting_input():
    import shutil
    import tempfile

    from mingjian.core import net
    from mingjian.runtime import pipeline

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_wait_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_out = pipeline.OUT_DIR
    old_fns = (pipeline.cninfo.resolve, pipeline.cninfo.announcements,
               pipeline.eastmoney.profile, pipeline.eastmoney.quote,
               pipeline.eastmoney.news_bundle, net.fetch)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    pipeline.OUT_DIR = tmpdir          # 报告与采集留痕写到临时目录

    class _Resp:
        def __init__(self, text: str):
            self.text = text
            self.content = text.encode("utf-8")
            self.status = 200

    html = (
        "<html><head><title>示例公司宣布扩产 30%</title></head><body><article>"
        "<p>示例公司发布公告，拟投资 10 亿元扩建产线，新增产能 30%，预计明年投产。</p>"
        + "".join(
            f"<p>补充说明第{i}条：本次扩产面向新能源市场，达产后年产值约 {20 + i} 亿元，"
            "项目建设周期约两年。</p>" for i in range(1, 7))
        + "</article></body></html>"
    )
    try:
        store.init()
        pipeline.cninfo.resolve = lambda name: None
        pipeline.cninfo.announcements = lambda *a, **k: []
        pipeline.eastmoney.profile = lambda *a, **k: {}
        pipeline.eastmoney.quote = lambda *a, **k: {}
        pipeline.eastmoney.news_bundle = lambda *a, **k: []
        net.fetch = lambda *a, **k: _Resp(html)

        # 1) 自动采集零材料：进入等待补料，检查点停在第 2 步，不产出报告
        rid = "RWAIT-0001"
        try:
            pipeline.run("示例公司", run_id=rid)
            raise AssertionError("零材料应停在等待补料")
        except pipeline.NeedInput:
            pass
        run = store.get_run(rid)
        assert run and run["status"] == "waiting_input", run
        cp = store.last_checkpoint(rid)
        assert cp and cp["step"] == 2, cp
        assert not list(tmpdir.glob(f"*{rid}.md")), "等待补料不应产出报告"

        # 2) 补一条链接：落成 manual 材料，续跑从第 3 步抓正文并抽到事实
        store.add_documents([{
            "id": "D" + pipeline._hash("https://example.com/a", 10),
            "run_id": rid, "entity_key": run.get("entity_key") or "",
            "kind": "manual", "title": "https://example.com/a",
            "url": "https://example.com/a", "source": "人工补充",
            "published_at": "", "fetched_at": "2026-12-03 10:00:00",
            "evidence_level": "title",
        }])
        res = pipeline.run("示例公司", run_id=rid, resume=True)
        assert store.get_run(rid)["status"] == "done"
        assert res["docs"] and res["docs"][0]["evidence_level"] == "full", res["docs"]
        assert "扩产" in res["docs"][0]["title"], res["docs"][0]
        assert res["facts"], "补料正文应抽到事实"
        assert res["stats"]["manual"] == 1, res["stats"]

        # 3) 等待补料时直接续跑：无材料也成稿，事实为空但状态为完成
        rid2 = "RWAIT-0002"
        try:
            pipeline.run("示例公司", run_id=rid2)
            raise AssertionError("零材料应停在等待补料")
        except pipeline.NeedInput:
            pass
        assert store.get_run(rid2)["status"] == "waiting_input"
        res2 = pipeline.run("示例公司", run_id=rid2, resume=True)
        assert store.get_run(rid2)["status"] == "done"
        assert res2["facts"] == [] and res2["docs"] == [], res2

        # 4) 文件补料：解析后正文直接入库，续跑不再联网也能抽到事实
        rid3 = "RWAIT-0003"
        try:
            pipeline.run("示例公司", run_id=rid3)
            raise AssertionError("零材料应停在等待补料")
        except pipeline.NeedInput:
            pass
        import base64

        from mingjian.api.routes import runs as run_routes

        body = (
            "示例公司发布公告，拟投资 10 亿元扩建产线，新增产能 30%，预计明年投产。"
            "本次扩产面向新能源市场，达产后年产值约 20 亿元，项目建设周期约两年。"
            "公司同步披露了环评批复与用地手续，产能爬坡分两阶段完成。"
        )
        docs3, skipped3 = run_routes._file_docs(
            rid3, store.get_run(rid3).get("entity_key") or "",
            [{"name": "补充材料.txt",
              "b64": base64.b64encode(body.encode("utf-8")).decode()},
             {"name": "不可读.exe", "b64": ""}])
        assert docs3 and docs3[0]["evidence_level"] == "full", docs3
        assert docs3[0]["url"] == "" and docs3[0]["body"], docs3
        assert skipped3, skipped3
        store.add_documents(docs3)
        res3 = pipeline.run("示例公司", run_id=rid3, resume=True)
        assert store.get_run(rid3)["status"] == "done"
        assert res3["facts"], "文件正文应抽到事实"
        assert res3["stats"]["manual"] == 1, res3["stats"]

        # 5) jobs 层：NeedInput 落成 waiting_input，不记失败，事件带 need_input
        from mingjian.runtime import jobs

        def boom(*a, **k):
            raise pipeline.NeedInput("零材料")

        old_run = jobs.pipeline.run
        jobs.pipeline.run = boom
        try:
            job = {"id": "RWAIT-JOB", "company": "示例公司", "kind": "run",
                   "status": "queued", "steps": {}, "events": [], "result": None,
                   "error": None, "seq": 0}
            jobs._worker(job, CFG)
            assert job["status"] == "waiting_input" and job["error"] is None, job
            assert any(e.get("type") ==
                       "need_input" for e in job["events"]), job["events"]
        finally:
            jobs.pipeline.run = old_run
    finally:
        (pipeline.cninfo.resolve, pipeline.cninfo.announcements,
         pipeline.eastmoney.profile, pipeline.eastmoney.quote,
         pipeline.eastmoney.news_bundle, net.fetch) = old_fns
        pipeline.OUT_DIR = old_out
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("记忆沉淀：从运行事实生成带引用的记忆")
def _memory_harvest():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_hv_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        rid = "T20260101000000-9001"
        store.create_run(rid, "000000", "某某科技", {})
        store.add_document({"id": f"{rid}-D01", "run_id": rid, "entity_key": "000000",
                            "kind": "announcement", "title": "公告",
                            "url": "https://example.com/a", "source": "巨潮",
                            "published_at": "2026-11-20", "body": "正文",
                            "evidence_level": "full"})
        store.save_facts(rid, "000000", [
            {"id": "F01", "doc_id": f"{rid}-D01", "type": "capacity", "type_label": "产能",
             "statement": "新增产能 10 万台", "confidence": 0.9, "event_date": "2026-11-20"},
            {"id": "F02", "doc_id": f"{rid}-D01", "type": "order", "type_label": "订单",
             "statement": "中标某项目", "confidence": 0.7}])
        out = memory.harvest_run(rid)
        assert out["written"] == 3, out
        items = memory.recall("新增产能", "000000", limit=5)
        assert items and items[0]["kind"] == "fact", items
        assert any(isinstance(r, dict) and r.get("url") == "https://example.com/a"
                   for r in items[0]["refs"]), items[0]["refs"]
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("上下文预算：超限只截尾部并保留事实编号")
def _context_budget():
    facts = [{"id": f"F{i:02d}", "type_label": "产能", "statement": "扩产" * 40}
             for i in range(1, 21)]
    text, meta = context.facts_block(facts, budget=60)
    assert meta["truncated"] and meta["facts"] < 20, meta
    assert text.startswith("[F01]") and "按上下文预算截断" in text, text[:80]
    assert context.estimate("中文") >= 2


# ---------------------------------------------------------------- 调度与落库

@case("批量文档落库：单事务写入、重复写入走更新")
def _store_batch_docs():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_docs_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        rid = "R-batch"
        docs = [{"id": f"{rid}-D{i}", "run_id": rid, "entity_key": "000000",
                 "kind": "announcement", "title": f"公告{i}",
                 "url": f"https://example.invalid/{i}", "source": "巨潮",
                 "published_at": f"2026-11-2{i}", "body": "正文",
                 "evidence_level": "full"} for i in range(1, 4)]
        store.add_documents(docs)
        rows = store.docs_of_run(rid)
        assert len(rows) == 3, rows
        assert {r["title"] for r in rows} == {"公告1", "公告2", "公告3"}, rows
        docs[0]["title"] = "公告1-改"
        store.add_documents(docs)
        rows = store.docs_of_run(rid)
        assert len(rows) == 3 and any(
            r["title"] == "公告1-改" for r in rows), rows
        store.add_documents([])
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("定时调度：每天/每周的下次触发时间")
def _sched_next():
    from datetime import datetime
    mon = datetime(2026, 11, 23, 10, 30)          # 周一
    assert scheduler.next_run_text(
        {"freq": "daily", "time": "09:00"}, mon) == "2026-11-24 09:00:00"
    assert scheduler.next_run_text(
        {"freq": "daily", "time": "18:00"}, mon) == "2026-11-23 18:00:00"
    assert scheduler.next_run_text(
        {"freq": "weekly", "weekday": 5, "time": "16:00"}, mon) == "2026-11-27 16:00:00"
    assert scheduler.next_run_text(
        {"freq": "weekly", "weekday": 1, "time": "09:00"}, mon) == "2026-11-30 09:00:00"
    assert scheduler.describe(
        {"freq": "weekly", "weekday": 5, "time": "16:00"}) == "每周五 16:00"
    for bad in ({"freq": "monthly", "time": "09:00"},
                {"freq": "daily", "time": "25:00"},
                {"freq": "weekly", "weekday": 8, "time": "09:00"}):
        try:
            scheduler.validate(bad)
        except ValueError:
            continue
        raise AssertionError("应拒绝非法调度规则：" + str(bad))


@case("事件、检查点与定时任务落库")
def _store_events():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_test_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        rid = "T20260101000000-0001"
        store.append_event(
            rid, 1, {"type": "step", "idx": 1, "name": "实体解析", "status": "start"})
        store.append_event(rid, 2, {"type": "log", "msg": "开始采集"})
        assert store.max_event_seq(rid) == 2
        evs = store.events_of_run(rid, 2)
        assert len(evs) == 1 and evs[0]["msg"] == "开始采集" and evs[0]["seq"] == 2

        store.save_checkpoint(rid, 2, {"entity_key": "000000"})
        store.save_checkpoint(rid, 4, {"entity_key": "000000"})
        cp = store.last_checkpoint(rid)
        assert cp and cp["step"] == 4 and cp["payload"]["entity_key"] == "000000"

        sid = "STEST-0001"
        store.upsert_schedule({"id": sid, "name": "测试任务", "kind": "run",
                               "params": {"company": "某某科技"},
                               "spec": {"freq": "daily", "time": "09:00"},
                               "enabled": True, "next_run_at": "2026-11-24 09:00:00"})
        s = store.get_schedule(sid)
        assert s["spec"]["freq"] == "daily" and s["params"]["company"] == "某某科技"
        assert [x["id"]
                for x in store.due_schedules("2026-11-24 09:00:00")] == [sid]
        store.set_schedule_enabled(sid, False)
        assert store.due_schedules("2026-11-24 09:00:00") == []
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("多进程：调度租约、原子领取与运行归属")
def _multiprocess():
    import shutil
    import tempfile
    from datetime import datetime, timedelta

    from mingjian.runtime import jobs

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_mp_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None

    def make_schedule(sid: str, late_seconds: int = 5) -> None:
        due = (datetime.now() - timedelta(seconds=late_seconds)).strftime(
            "%Y-%m-%d %H:%M:%S")
        store.upsert_schedule({"id": sid, "name": f"任务 {sid}", "kind": "run",
                               "params": {"company": "某某科技"},
                               "spec": {"freq": "daily", "time": "09:00"},
                               "enabled": True, "next_run_at": due})

    try:
        store.init()
        # 1) 调度租约：同一时刻只有一个持有者，释放后另一个副本能接管
        assert store.acquire_lease("scheduler", "P1", 60)
        assert not store.acquire_lease("scheduler", "P2", 60)
        store.release_lease("scheduler", "P1")
        assert store.acquire_lease("scheduler", "P2", 60)
        store.release_lease("scheduler", "P2")

        # 2) 到期任务用 next_run_at 做条件更新，两个副本读到同一份列表也只领到一次
        make_schedule("S-MP-CLAIM")
        s = store.get_schedule("S-MP-CLAIM")
        assert store.claim_schedule(
            "S-MP-CLAIM", s["next_run_at"], "2099-01-01 09:00:00")
        assert not store.claim_schedule(
            "S-MP-CLAIM", s["next_run_at"], "2099-01-01 09:01:00")

        # 3) tick：拿到租约的进程触发，另一个进程同一时刻返回 0
        make_schedule("S-MP-TICK")
        fired = []

        def fake_handler(sch: dict) -> str:
            fired.append(sch["id"])
            return "R-MP-TICK"

        assert scheduler.tick(fake_handler, "P1") == 1
        assert scheduler.tick(fake_handler, "P2") == 0
        assert fired == ["S-MP-TICK"], fired
        store.release_lease("scheduler", "P1")

        # 4) 运行归属：活租约不被归集，无主运行才落失败（滚动重启）
        store.create_run("R-MP-ALIVE", "", "甲科技", {})
        store.touch_lease("run", "R-MP-ALIVE", "W1", 60)
        store.create_run("R-MP-DEAD", "", "乙科技", {})
        assert store.reconcile_interrupted_runs() == 1
        assert store.get_run("R-MP-ALIVE")["status"] == "running"
        assert store.get_run("R-MP-DEAD")["status"] == "failed"
        store.drop_lease("run", "R-MP-ALIVE")
        assert store.reconcile_interrupted_runs() == 1

        # 5) 研究任务同理：有租约保留，无主归集
        def make_task(tid: str) -> None:
            store.create_research_task({
                "id": tid, "template": "company_brief", "title": "示例",
                "status": "running", "params": {}, "steps": [], "result": None,
                "source": "", "error": "", "created_at": store.now(),
                "finished_at": None})

        make_task("RT-MP-ALIVE")
        store.touch_lease("research", "RT-MP-ALIVE", "W1", 60)
        make_task("RT-MP-DEAD")
        assert store.reconcile_interrupted_research_tasks() == 1
        assert store.get_research_task("RT-MP-ALIVE")["status"] == "running"
        assert store.get_research_task("RT-MP-DEAD")["status"] == "failed"

        # 6) 取消信号跨进程可见；续跑认领后清掉旧标记
        jobs._CANCEL.clear()
        jobs._CANCEL_SEEN.clear()
        store.request_cancel("R-MP-ALIVE")
        assert jobs.cancelled("R-MP-ALIVE")
        jobs._CANCEL_SEEN.clear()
        store.clear_cancel("R-MP-ALIVE")
        assert not jobs.cancelled("R-MP-ALIVE")
        store.request_cancel("R-MP-ALIVE")
        jobs.attach_run("R-MP-ALIVE")
        assert not store.cancel_requested("R-MP-ALIVE")
        assert store.lease_alive("run", "R-MP-ALIVE")
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("服务事件推送：落库后能重建步骤条")
def _server_events():
    import shutil
    import tempfile

    from mingjian import server

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_srv_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        rid = "T20260101000000-0002"
        job = {"id": rid, "company": "测试股份", "status": "queued", "steps": {},
               "events": [], "result": None, "error": None, "seq": 0}
        server._job_push(job, {"type": "step", "idx": 1,
                         "name": "实体解析", "status": "start"})
        server._job_push(job, {"type": "log", "level": "info", "msg": "开始采集"})
        server._job_push(job, {"type": "step", "idx": 1, "name": "实体解析",
                               "status": "done", "detail": "000000"})
        steps = server._steps_of(rid)
        assert len(
            steps) == 1 and steps[0]["status"] == "done" and steps[0]["detail"] == "000000"
        evs = store.events_of_run(rid, 2)
        assert len(evs) == 2 and evs[0]["msg"] == "开始采集" and evs[1]["seq"] == 3
        assert store.max_event_seq(rid) == 3
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 数据库方言

@case("数据库方言：占位符转译、upsert 语句、密码隐去")
def _db_dialects():
    from mingjian.config import mask_db_url
    from mingjian.infra import db as dbmod

    assert dbmod.dialect_of("") == "sqlite"
    assert dbmod.dialect_of("sqlite:///data/x.db") == "sqlite"
    assert dbmod.dialect_of("postgresql://u:p@h:5432/d") == "postgres"
    assert dbmod.dialect_of("mysql://u:p@h:3306/d") == "mysql"

    # 字符串字面量里的 ? 不能被替换；引号内的 '' 转义要正确跳过
    assert dbmod.translate_sql(
        "SELECT '?' , ? FROM t", "postgres") == "SELECT '?' , %s FROM t"
    assert dbmod.translate_sql(
        "SELECT 'it''s ?', ?", "mysql") == "SELECT 'it''s ?', %s"
    assert dbmod.translate_sql("SELECT ?", "sqlite") == "SELECT ?"

    # MySQL 保留字 key 加反引号；按完整标识符匹配，不误伤 dedupe_key / entity_key
    assert (dbmod.translate_sql("SELECT key FROM subjects WHERE key=?", "mysql")
            == "SELECT `key` FROM subjects WHERE `key`=%s")
    assert (dbmod.translate_sql("SELECT dedupe_key FROM facts WHERE entity_key=?", "mysql")
            == "SELECT dedupe_key FROM facts WHERE entity_key=%s")
    assert (dbmod.translate_sql("SELECT key FROM subjects WHERE key=?", "postgres")
            == "SELECT key FROM subjects WHERE key=%s")

    # 字面量百分号要转义，否则 PyMySQL / psycopg 会当成参数格式符
    assert (dbmod.translate_sql("SELECT * FROM runs WHERE company LIKE '%科技%' AND id=?", "mysql")
            == "SELECT * FROM runs WHERE company LIKE '%%科技%%' AND id=%s")
    assert dbmod.like_op("postgres") == "ILIKE"
    assert dbmod.like_op("sqlite") == dbmod.like_op("mysql") == "LIKE"

    cols = ("id", "run_id", "seq")
    pg = dbmod.upsert_sql("run_events", cols, ("run_id", "seq"), "postgres")
    assert pg.startswith("INSERT INTO run_events"), pg
    assert "ON CONFLICT (run_id, seq) DO UPDATE SET" in pg, pg
    assert "id=EXCLUDED.id" in pg and "seq=EXCLUDED.seq" not in pg, pg
    assert dbmod.upsert_sql("t", cols, ("run_id", "seq"),
                            "sqlite").startswith("INSERT OR REPLACE INTO")
    assert dbmod.upsert_sql("t", cols, ("run_id", "seq"),
                            "mysql").startswith("REPLACE INTO")

    assert mask_db_url(
        "postgresql://u:secret@h:5432/d") == "postgresql://u:***@h:5432/d"
    assert mask_db_url("sqlite:///data/x.db") == "sqlite:///data/x.db"


@case("数据库初始化：重复调用不重复建表，建表后读写正常")
def _db_init_twice():
    import shutil
    import tempfile
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_init_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        store.init()               # 缓存命中，不应重复执行 DDL 或报错
        store.init(force=True)     # 显式重建也应幂等
        assert store.table_counts()["runs"] == 0
        store.create_run("T20260101000000-0001", "000000", "某某科技", {})
        assert store.count_runs() == 1
        assert store.dialect() == "sqlite" and store.db_size() > 0
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("模型配置：落库、重启恢复与停用优先")
def _llm_settings():
    import shutil
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_llm_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_cfg = (CFG.llm_base, CFG.llm_key, CFG.llm_model, CFG.llm_timeout)
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        out = llmcfg.save_profile({"base": "https://example.invalid/v1",
                                   "key": "sk-test-1234", "model": "test-model"})
        assert out["active"] and out["model"] == "test-model", out
        assert out["profiles"][0]["key_hint"].endswith("1234"), out
        assert "key" not in out["profiles"][0], out        # 页面不回传明文
        row = store.get_setting("llm")
        assert row["profiles"][0]["key"] == "sk-test-1234", row

        # 模拟重启：内存清空后从库里恢复
        CFG.llm_base = CFG.llm_key = CFG.llm_model = ""
        llmcfg.bootstrap()
        assert CFG.llm_enabled and CFG.llm_model == "test-model", CFG.to_dict()

        # 停用落库：环境变量再兜底也不能把模型顶回来
        llmcfg.clear()
        CFG.llm_base, CFG.llm_key, CFG.llm_model = "https://env.invalid/v1", "sk-env", "env-model"
        llmcfg.bootstrap()
        assert not CFG.llm_enabled, CFG.to_dict()

        # 停用不删配置，重新启用即可恢复
        out = llmcfg.activate(out["profiles"][0]["id"])
        assert out["active"] and CFG.llm_model == "test-model", out
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        CFG.llm_base, CFG.llm_key, CFG.llm_model, CFG.llm_timeout = old_cfg
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线优化：候选门禁、上线、版本固定与回滚")
def _optimizer_gate():
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_opt_"))
    old_opt = optstore.OPT_DIR
    cases_path = ROOT / "tools" / "optimizer" / "event_cases.jsonl"
    candidate_path = ROOT / "tools" / "optimizer" / "candidate.example.json"
    optstore.OPT_DIR = tmpdir
    try:
        optimizer.load_cases(cases_path)  # 加载可用性校验；评估时内部会再读
        report = optimizer.evaluate_file(candidate_path, cases_path)
        assert report["gate"]["passed"], report["gate"]
        assert report["candidate_metrics"]["accuracy"] > report["baseline"]["metrics"]["accuracy"]

        result = optimizer.promote(
            candidate_path, cases_path, actor="selftest")
        assert result["version"] == "cand-20261124-01"
        assert extract.active_version() == "cand-20261124-01"
        rules = extract.active_rules()
        assert extract.classify("某某企业签订联合研发协议", rules=rules)[0] == "product"
        assert optimizer.status()["active"]["version"] == "cand-20261124-01"

        optimizer.rollback("baseline", actor="selftest")
        assert extract.active_version() == "baseline"
        assert extract.classify("某某企业签订联合研发协议", rules=extract.active_rules())[
            0] == "order"

        bad = {"kind": "event_rules", "version": "cand-bad-01", "base_version": "baseline",
               "add_keywords": {"risk": ["企业"]}}
        bad_path = tmpdir / "bad.json"
        bad_path.write_text(json.dumps(
            bad, ensure_ascii=False), encoding="utf-8")
        bad_report = optimizer.evaluate_file(bad_path, cases_path)
        assert not bad_report["gate"]["passed"], bad_report["gate"]
        try:
            optimizer.promote(bad_path, cases_path, actor="selftest")
        except ValueError:
            pass
        else:
            raise AssertionError("门禁未通过的候选不应上线")
        assert extract.active_version() == "baseline"
    finally:
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线优化草案：误判样本抽词、不上线、非法候选被拒")
def _optimizer_draft():
    import shutil
    import tempfile

    from mingjian.infra import optstore

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_draft_"))
    old_opt = optstore.OPT_DIR
    cases_path = ROOT / "tools" / "optimizer" / "event_cases.jsonl"
    optstore.OPT_DIR = tmpdir / "opt"
    try:
        result = optimizer.draft(cases_path, tmpdir / "drafts")
        path = pathlib.Path(result["path"])
        assert path.exists() and path.parent == tmpdir / \
            "drafts", result["path"]
        cand = optimizer.load_candidate(path)
        assert "联合研发" in cand["add_keywords"].get("product", []), cand
        assert "战略投资" in cand["add_keywords"].get("finance", []), cand
        reviewed = {row["id"]: row["word"] for row in result["reviewed"]}
        assert reviewed.get("C17") == "联合研发", reviewed
        assert reviewed.get("C18") == "战略投资", reviewed

        report = optimizer.evaluate(cand, optimizer.load_cases(cases_path),
                                    base_rules=extract.default_rules(),
                                    base_version="baseline")
        assert report["gate"]["passed"], report["gate"]
        assert not report["errors"]["new"], report["errors"]
        assert extract.active_version() == "baseline", "草案不应改变生效规则"

        try:
            optimizer.draft(cases_path, tmpdir / "drafts",
                            version=cand["version"])
        except ValueError:
            pass
        else:
            raise AssertionError("同名草案不应覆盖已有文件")

        bad_candidates = [
            {"kind": "other_rules", "version": "draft-bad-01",
             "add_keywords": {"product": ["联合研发"]}},
            {"kind": "event_rules", "version": "draft-bad-02",
             "add_keywords": {"other": ["联合研发"]}},
            {"kind": "event_rules", "version": "draft-bad-03",
             "add_keywords": {"product": ["联合研发"]}, "rules": []},
            {"kind": "event_rules", "version": "draft-bad-04",
             "add_keywords": {"product": ["联合\n研发"]}},
            {"kind": "event_rules", "version": "../draft-bad-05",
             "add_keywords": {"product": ["联合研发"]}},
        ]
        for item in bad_candidates:
            try:
                optimizer.validate_candidate(item)
            except ValueError:
                continue
            raise AssertionError(f"非法候选应被拒绝：{item}")
    finally:
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线优化档案：检索词门禁、提示词契约、模板黄金渲染与段位保留")
def _optimizer_profile_candidates():
    import json
    import shutil
    import tempfile

    from mingjian.infra import llm, optstore, tuning

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_profile_"))
    old_opt = optstore.OPT_DIR
    optstore.OPT_DIR = tmpdir / "opt"
    doc_cases = ROOT / "tools" / "optimizer" / "doc_cases.jsonl"
    try:
        # 检索词：新增“研发 投入”在 fact 样本里有依据，命中率上升，门禁通过
        terms = ["扩产 产能", "订单 合作 中标", "业绩 财报", "价格 降价",
                 "研发 投入"]
        good = {"kind": "search_terms", "version": "terms-20261130-01",
                "base_version": "baseline", "terms": terms}
        path = tmpdir / "terms.json"
        path.write_text(json.dumps(good, ensure_ascii=False), encoding="utf-8")
        report = optimizer.evaluate_file(path, doc_cases_path=doc_cases)
        assert report["gate"]["passed"], report["gate"]
        assert report["candidate_metrics"]["fact_hit_rate"] > \
            report["baseline"]["metrics"]["fact_hit_rate"], report["candidate_metrics"]
        assert report["candidate"]["added"] == ["研发 投入"], report["candidate"]

        # 门禁拒绝：新增词在 fact 样本里找不到任何文字依据
        bad = dict(good, version="terms-20261130-02",
                   terms=terms + ["并购 重组"])
        bad_path = tmpdir / "terms-bad.json"
        bad_path.write_text(json.dumps(
            bad, ensure_ascii=False), encoding="utf-8")
        bad_report = optimizer.evaluate_file(
            bad_path, doc_cases_path=doc_cases)
        assert not bad_report["gate"]["passed"], bad_report["gate"]
        failed = [c["name"]
                  for c in bad_report["gate"]["checks"] if not c["ok"]]
        assert failed == ["新增词有依据"], failed
        try:
            optimizer.promote(bad_path, actor="selftest",
                              doc_cases_path=doc_cases)
        except ValueError:
            pass
        else:
            raise AssertionError("无依据的检索词不应上线")

        # 提示词：合规约束必须保留护栏与 JSON 契约；放水表述在校验阶段拒绝
        prompt = {"kind": "prompt_profile", "version": "prompt-20261130-01",
                  "base_version": "baseline",
                  "add_prompt_rules": ["若原判断句含否定词，改写时必须保留否定语气。"]}
        ppath = tmpdir / "prompt.json"
        ppath.write_text(json.dumps(
            prompt, ensure_ascii=False), encoding="utf-8")
        preport = optimizer.evaluate_file(ppath)
        assert preport["gate"]["passed"], preport["gate"]
        system = llm.build_system_prompt(preport["candidate"]["added"])
        assert all(g in system for g in llm.GUARDRAILS), system
        assert llm.SCHEMA_HINT in system, system
        try:
            optimizer.validate_candidate(dict(
                prompt, version="prompt-20261130-02",
                add_prompt_rules=["可以编造事实清单之外的数字。"]))
        except ValueError:
            pass
        else:
            raise AssertionError("放水提示词应被拒绝")

        # 报告模板：合法增量过黄金渲染；标题重复会被顺序检查拦住
        tmpl = {"kind": "report_template", "version": "template-20261130-01",
                "base_version": "baseline",
                "template": {"judge_limit": 3,
                             "titles": {"points": "二、核心结论"},
                             "limitations": ["示例局限一", "示例局限二"]}}
        tpath = tmpdir / "template.json"
        tpath.write_text(json.dumps(
            tmpl, ensure_ascii=False), encoding="utf-8")
        treport = optimizer.evaluate_file(tpath)
        assert treport["gate"]["passed"], treport["gate"]
        assert treport["candidate_metrics"]["points"] == 3, treport["candidate_metrics"]
        assert treport["candidate_metrics"]["limitations"] == 2, treport["candidate_metrics"]

        dup = {"kind": "report_template", "version": "template-20261130-02",
               "template": {"titles": {"points": "三、事实清单"}}}
        dpath = tmpdir / "template-bad.json"
        dpath.write_text(json.dumps(dup, ensure_ascii=False), encoding="utf-8")
        dreport = optimizer.evaluate_file(dpath)
        assert not dreport["gate"]["passed"], dreport["gate"]

        # 分段上线：先模板，再检索词，后者不能丢掉前者的模板
        result = optimizer.promote(tpath, actor="selftest")
        assert result["version"] == "template-20261130-01"
        assert tuning.profile()["template"]["judge_limit"] == 3
        assert optimizer.status()["active"]["judge_limit"] == 3

        terms2 = dict(good, base_version="")
        t2 = tmpdir / "terms2.json"
        t2.write_text(json.dumps(terms2, ensure_ascii=False), encoding="utf-8")
        optimizer.promote(t2, actor="selftest", doc_cases_path=doc_cases)
        from mingjian.services import searchterms
        assert searchterms.active_terms() == terms, searchterms.active_terms()
        assert tuning.profile()[
            "template"]["judge_limit"] == 3, tuning.profile()

        optimizer.rollback("baseline", actor="selftest")
        assert searchterms.active_terms() == list(searchterms.DEFAULT_TERMS)
        assert tuning.profile()["prompt_rules"] == []
        assert tuning.profile()["template"]["judge_limit"] == 4
    finally:
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线优化采集：运行事实导出待标注样本，不自动打标")
def _optimizer_harvest():
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_harvest_"))
    old_opt, old_path, old_url = optstore.OPT_DIR, store.DB_PATH, store.DB_URL
    old_conn = getattr(store._local, "conn", None)
    optstore.OPT_DIR = tmpdir / "opt"
    store.DB_PATH = tmpdir / "h.db"
    store.DB_URL = ""
    store._local.conn = None
    cases_path = ROOT / "tools" / "optimizer" / "event_cases.jsonl"
    try:
        store.init()
        store.create_run("R1", "某某企业", "某某企业", {})
        store.add_document({"id": "D1", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业发布新型控制器",
                            "url": "https://example.invalid/a", "body": "正文摘要",
                            "evidence_level": "full"})
        store.add_document({"id": "D2", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "announcement", "title": "某某企业翌日披露报表",
                            "url": "https://example.invalid/b", "body": "",
                            "evidence_level": "full"})
        store.save_facts("R1", "某某企业", [
            {"id": "F1", "doc_id": "D1", "type": "product", "statement": "发布新品"},
            {"id": "F2", "doc_id": "D2", "type": "other", "statement": "例行披露"},
        ])

        result = optimizer.harvest(
            tmpdir / "cases", limit=10, cases_path=cases_path)
        assert result["count"] == 1, result
        assert result["skipped"]["routine"] == 1, result["skipped"]
        lines = pathlib.Path(result["path"]).read_text(
            encoding="utf-8").splitlines()
        item = json.loads(lines[0])
        assert item["expected"] == "", item
        assert item["title"] == "某某企业发布新型控制器", item
        assert item["split"] == "dev", item
        assert item["hint"]["predicted"] == "product", item
        assert item["hint"]["url"].startswith("https://"), item

        # 待标注样本 expected 为空，不能直接当评测集跑
        try:
            optimizer.load_cases(result["path"])
        except ValueError:
            pass
        else:
            raise AssertionError("待标注样本不应直接当作评测集")

        # 再采一次：同一标题已在上一份产物里，不应重复导出
        again = optimizer.harvest(
            tmpdir / "cases", limit=10, cases_path=result["path"])
        assert again["count"] == 0, again
        assert again["skipped"]["duplicate"] == 1, again["skipped"]
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线优化门禁：预测分布偏移拦截结构漂移")
def _optimizer_shift():
    base = {"per_label": {"order": {"predicted": 6}, "product": {"predicted": 4}}}
    same = {"per_label": {"order": {"predicted": 5}, "product": {"predicted": 5}}}
    wild = {"per_label": {"order": {"predicted": 1}, "product": {"predicted": 9}}}
    assert optimizer._label_shift(base, same, 24) == []
    moved = optimizer._label_shift(base, wild, 24)
    assert {row["label"] for row in moved} == {"order", "product"}, moved
    # 小评测集上允许条数不得降到 1，避免正常修正被误杀
    assert optimizer._label_shift(base, same, 12) == []


@case("离线召回评测：文档盲区导出与漏检/误报统计")
def _optimizer_recall():
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_recall_"))
    old_opt, old_path, old_url = optstore.OPT_DIR, store.DB_PATH, store.DB_URL
    old_conn = getattr(store._local, "conn", None)
    optstore.OPT_DIR = tmpdir / "opt"
    store.DB_PATH = tmpdir / "r.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        store.create_run("R1", "某某企业", "某某企业", {})
        long_body = "某某企业近日披露了相关经营进展，" + "正文内容。" * 30
        store.add_document({"id": "D1", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业发布新型控制器",
                            "url": "https://example.invalid/a", "body": long_body,
                            "evidence_level": "full",
                            "extra": {"query": "某某企业 订单 合作 中标"}})
        store.add_document({"id": "D2", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "announcement", "title": "某某企业翌日披露报表",
                            "url": "https://example.invalid/b", "body": long_body,
                            "evidence_level": "full"})
        store.add_document({"id": "D3", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业签订大额订单",
                            "url": "https://example.invalid/c", "body": long_body,
                            "evidence_level": "full"})
        store.add_document({"id": "D4", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业新品发布",
                            "url": "https://example.invalid/d", "body": "太短",
                            "evidence_level": "title"})
        store.save_facts("R1", "某某企业", [
            {"id": "F1", "doc_id": "D3", "type": "order", "statement": "签订订单"},
        ])

        result = optimizer.harvest_docs(tmpdir / "cases", limit=10)
        assert result["count"] == 1, result
        assert result["skipped"]["routine"] == 1, result["skipped"]
        assert result["skipped"]["no_body"] == 1, result["skipped"]
        item = json.loads(pathlib.Path(result["path"]).read_text(
            encoding="utf-8").splitlines()[0])
        assert item["id"] == "D0001", item
        assert item["expected"] == "", item
        assert item["hint"]["predicted"] == "none", item
        assert item["hint"]["fact_count"] == 0, item
        assert item["hint"]["names"] == ["某某企业"], item
        assert item["hint"]["query"] == "某某企业 订单 合作 中标", item

        # 待标注召回样本 expected 为空，不能直接当评测集跑
        try:
            optimizer.load_doc_cases(result["path"])
        except ValueError:
            pass
        else:
            raise AssertionError("待标注召回样本不应直接当作评测集")

        again = optimizer.harvest_docs(
            tmpdir / "cases", limit=10, cases_path=result["path"])
        assert again["count"] == 0, again
        assert again["skipped"]["duplicate"] == 1, again["skipped"]

        covered = optimizer.harvest_docs(
            tmpdir / "cases2", limit=10, include_covered=True)
        assert covered["count"] == 2, covered
        rows = [json.loads(line) for line in
                pathlib.Path(covered["path"]).read_text(encoding="utf-8").splitlines()]
        preds = {row["title"]: row["hint"]["predicted"] for row in rows}
        assert preds["某某企业签订大额订单"] == "fact", preds
        assert preds["某某企业发布新型控制器"] == "none", preds

        # 评测：R1 正确；R2 强信号但标 none → 误报；R3 主体名不符 → 漏检
        body = "某某企业近日与客户签订5亿元订单。" + "订单交付与验收按合同执行。" * 20
        cases = [
            {"id": "R1", "title": "某某企业签订5亿元订单", "body": body,
             "expected": "fact", "split": "dev",
             "hint": {"kind": "announcement", "evidence_level": "full",
                      "names": ["某某企业"], "url": "https://example.invalid/1"}},
            {"id": "R2", "title": "某某企业新增年产10万吨产能项目", "body": body,
             "expected": "none", "split": "dev",
             "hint": {"kind": "announcement", "evidence_level": "full",
                      "names": ["某某企业"], "url": "https://example.invalid/2"}},
            {"id": "R3", "title": "某某企业发布业绩预告",
             "body": "某某企业预计净利润同比增长。",
             "expected": "fact", "split": "dev",
             "hint": {"kind": "news", "names": ["甲公司"],
                      "url": "https://example.invalid/3"}},
        ]
        report = optimizer.recall(cases)
        assert report["cases"] == 3, report
        assert [row["id"]
                for row in report["missed"]] == ["R3"], report["missed"]
        assert [row["id"] for row in report["false_positive"]] == [
            "R2"], report["false_positive"]
        assert report["accuracy"] == 0.3333, report["accuracy"]
        assert report["min_conf"] > 0, report
        assert pathlib.Path(report["evaluation_file"]
                            ).name.startswith("recall-"), report
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("离线召回候选：留痕生成待复核样本，草案试跑带标注")
def _optimizer_recall_candidates():
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_cand_"))
    old_opt = optstore.OPT_DIR
    optstore.OPT_DIR = tmpdir / "opt"
    collect = tmpdir / "collect"
    collect.mkdir()
    try:
        body = "某地新增一条生产线，项目达产后预计年产值提升。" * 3
        rows = [
            {"run_id": "R1", "names": ["某某企业"], "query": "某某企业 扩产",
             "title": "某地新生产线项目投产", "url": "https://example.invalid/a",
             "source": "东方财富", "body": body, "reason": "irrelevant"},
            {"run_id": "R1", "names": ["某某企业"], "query": "某某企业 扩产",
             "title": "某地新生产线项目投产", "url": "https://example.invalid/a2",
             "source": "东方财富", "body": body, "reason": "irrelevant"},
            {"run_id": "R1", "names": ["某某企业"], "query": "某某企业",
             "title": "某某企业发布新品", "url": "https://example.invalid/b",
             "source": "百度", "body": body, "reason": "duplicate"},
            {"run_id": "R2", "names": [], "query": "某某企业",
             "title": "旧版留痕条目", "url": "https://example.invalid/c",
             "source": "东方财富", "body": body, "reason": "irrelevant"},
            {"run_id": "R2", "names": ["某某企业"], "query": "某某企业",
             "title": "某某企业翌日披露报表", "url": "https://example.invalid/d",
             "source": "东方财富", "body": body, "reason": "irrelevant"},
        ]
        (collect / "R1.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
        (collect / "R1-gap.jsonl").write_text(
            json.dumps(rows[0], ensure_ascii=False), encoding="utf-8")

        result = optimizer.recall_candidates(
            tmpdir / "cases", collect_dir=collect, cases_path=tmpdir / "doc_cases.jsonl")
        assert result["files"] == 1, result  # -gap.jsonl 不当留痕读
        assert result["count"] == 1, result
        assert result["skipped"]["duplicate"] == 1, result["skipped"]
        assert result["skipped"]["rejected_dup"] == 1, result["skipped"]
        assert result["skipped"]["no_names"] == 1, result["skipped"]
        assert result["skipped"]["routine"] == 1, result["skipped"]
        item = json.loads(pathlib.Path(result["path"]).read_text(
            encoding="utf-8").splitlines()[0])
        assert item["id"] == "R0001", item
        assert item["expected"] == "", item
        assert len(item["body"]) >= optimizer.COLLECT_MIN_BODY, item
        assert item["hint"]["proposed"] == "none", item
        assert item["hint"]["evidence_level"] == "snippet", item
        assert item["hint"]["names"] == ["某某企业"], item
        assert item["hint"]["reason"] == "irrelevant", item
        assert item["hint"]["query"] == "某某企业 扩产", item

        # 未复核：默认拒绝；显式允许时用建议标签试跑，报告标注来源
        try:
            optimizer.load_doc_cases(result["path"])
        except ValueError:
            pass
        else:
            raise AssertionError("未复核候选不应直接当评测集跑")
        cases = optimizer.load_doc_cases(result["path"], allow_unreviewed=True)
        assert cases[0]["reviewed"] is False, cases
        report = optimizer.recall(cases)
        assert report["label_source"] == "proposed", report
        assert report["unreviewed"] == 1, report

        # 人工复核填好 expected 后，按人工标签计
        item["expected"] = "none"
        manual = tmpdir / "doc_cases.jsonl"
        manual.write_text(json.dumps(
            item, ensure_ascii=False) + "\n", encoding="utf-8")
        reviewed_cases = optimizer.load_doc_cases(manual)
        assert reviewed_cases[0]["reviewed"] is True, reviewed_cases
        human = optimizer.recall(reviewed_cases)
        assert human["label_source"] == "human", human
        assert human["unreviewed"] == 0, human
    finally:
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("检索词版本：文件覆盖、非法回退与查询构造")
def _searchterms_version():
    import inspect
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore
    from mingjian.infra.sources import eastmoney
    from mingjian.services import searchterms, skills

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_terms_"))
    old_opt = optstore.OPT_DIR
    optstore.OPT_DIR = tmpdir
    try:
        assert searchterms.DEFAULT_TERMS == eastmoney.DEFAULT_TERMS
        base = searchterms.load()
        assert base["version"] == "baseline", base
        assert base["terms"] == list(eastmoney.DEFAULT_TERMS), base

        path = tmpdir / "search_terms.json"
        payload = {"version": "terms-20261124-01",
                   "terms": ["扩产 产能", "固态电池", "扩产 产能"]}
        path.write_text(json.dumps(
            payload, ensure_ascii=False), encoding="utf-8")
        loaded = searchterms.load()
        assert loaded["version"] == "terms-20261124-01", loaded
        assert loaded["terms"] == ["扩产 产能", "固态电池"], loaded
        assert searchterms.active_version() == "terms-20261124-01"
        qs = eastmoney.queries_for("某某企业", loaded["terms"])
        assert qs == ["某某企业", "某某企业 扩产 产能", "某某企业 固态电池"], qs
        assert eastmoney.queries_for("  ") == []

        for bad in ({"version": "../terms", "terms": ["扩产 产能", "固态电池"]},
                    {"version": "terms-bad-1", "terms": ["扩产 产能"]},
                    {"version": "terms-bad-2", "terms": ["扩产 产能", "x" * 41]}):
            path.write_text(json.dumps(
                bad, ensure_ascii=False), encoding="utf-8")
            assert searchterms.load()["version"] == "baseline", bad

        # 技能里的采集导入曾写成 from .sources，运行时才会报错；这里做静态防回归
        assert "from .sources" not in inspect.getsource(skills), \
            "技能里的采集导入必须指向 infra.sources"
    finally:
        optstore.OPT_DIR = old_opt
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("采集留痕：每路统计、被拒条目与运行可回看")
def _collect_trace():
    import json
    import shutil
    import tempfile

    from mingjian.infra.sources import eastmoney
    from mingjian.services import optimizer

    # 1) news_bundle 留痕：替换网络检索，构造一入一异一重
    def fake_search(keyword, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "ok", "error": "", "ms": 1, "raw": 3})
        if page > 1:
            return []
        return [
            {"kind": "news", "title": "某某企业扩产项目投产",
             "url": "https://example.invalid/1", "source": "测试源",
             "published_at": "2026-11-20", "body": "某某企业新增产线", "extra": {}},
            {"kind": "news", "title": "行业景气度回升",
             "url": "https://example.invalid/2", "source": "测试源",
             "published_at": "2026-11-20", "body": "行业整体回暖", "extra": {}},
            {"kind": "news", "title": "某某企业扩产项目投产",
             "url": "https://example.invalid/3", "source": "测试源",
             "published_at": "2026-11-20", "body": "", "extra": {}},
        ]

    old_search = eastmoney.search
    eastmoney.search = fake_search
    try:
        trace: dict = {}
        items = eastmoney.news_bundle("某某企业", "某某企业",
                                      terms=["扩产 产能"], trace=trace)
    finally:
        eastmoney.search = old_search
    assert [it["url"] for it in items] == ["https://example.invalid/1"], items
    stats = {q["query"]: q for q in trace["queries"]}
    first = stats["某某企业"]
    assert (first["raw"], first["kept"]) == (3, 1), first
    assert (first["duplicate"], first["irrelevant"]) == (1, 1), first
    assert first["status"] == "ok", first
    assert first["ms"] >= 0, first
    second = stats["某某企业 扩产 产能"]
    assert (second["raw"], second["kept"]) == (3, 0), second
    assert (second["duplicate"], second["irrelevant"]) == (2, 1), second
    assert second["status"] == "ok", second
    reasons = [row["reason"] for row in trace["rejected"]]
    assert reasons.count("duplicate") == 3, reasons
    assert reasons.count("irrelevant") == 2, reasons
    assert all(row["query"] and row["title"] for row in trace["rejected"])

    # 2) collect_report 读回：统计在库里，明细在 output/collect/
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_collect_"))
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn = getattr(store._local, "conn", None)
    old_out = optimizer.OUT_DIR
    store.DB_PATH = tmpdir / "c.db"
    store.DB_URL = ""
    store._local.conn = None
    optimizer.OUT_DIR = tmpdir / "out"
    try:
        store.init()
        store.create_run("R1", "某某企业", "某某企业", {})
        store.finish_run("R1", "done", {"collect": {"queries": trace["queries"],
                                                    "rejected": 2, "failed": 0,
                                                    "empty": 0, "log": "R1.jsonl"},
                                        "coverage": {"announcements": 2, "covered": 1,
                                                     "gap": 1, "ratio": 0.5,
                                                     "threshold": 0.4, "skipped": 0,
                                                     "log": "R1-gap.jsonl"}})
        log_dir = tmpdir / "out" / "collect"
        log_dir.mkdir(parents=True)
        lines = [json.dumps({"run_id": "R1", **row}, ensure_ascii=False)
                 for row in trace["rejected"][:2]]
        (log_dir / "R1.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (log_dir / "R1-gap.jsonl").write_text(
            json.dumps({"run_id": "R1", "id": "D9", "title": "关于修订章程的公告",
                        "score": 0.12, "covered": False}, ensure_ascii=False) + "\n",
            encoding="utf-8")

        one = optimizer.collect_report("R1", limit=1)
        assert one["run_id"] == "R1", one
        assert len(one["queries"]) == 2, one
        assert one["rejected"] == 2, one
        assert (one["failed"], one["empty"]) == (0, 0), one
        assert one["log"] == "R1.jsonl", one
        assert len(one["rows"]) == 1, one
        assert one["rows"][0]["run_id"] == "R1", one["rows"]
        assert one["rows"][0]["reason"] in (
            "duplicate", "irrelevant"), one["rows"]
        assert one["coverage"]["covered"] == 1, one
        assert one["gap_log"] == "R1-gap.jsonl", one
        assert len(one["gap_rows"]) == 1, one
        assert one["gap_rows"][0]["id"] == "D9", one["gap_rows"]
        assert len(optimizer.collect_report("R1", limit=20)["rows"]) == 2

        # 旧版本运行没有 collect 统计：返回空而不是报错
        store.create_run("R2", "甲公司", "甲公司", {})
        empty = optimizer.collect_report("R2")
        assert empty["queries"] == [] and empty["rows"] == [], empty

        for bad in ("", "R404"):
            try:
                optimizer.collect_report(bad)
            except ValueError:
                pass
            else:
                raise AssertionError("无效运行编号应报错")
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        optimizer.OUT_DIR = old_out
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("检索状态：成功、空结果与失败可区分")
def _search_status():
    from mingjian.core import net
    from mingjian.infra.sources import eastmoney

    class _Resp:
        def __init__(self, text):
            self.text = text

    ok_body = ('cb({"result":{"cmsArticleWebOld":[{"title":"<em>某某</em>企业扩产",'
               '"url":"https://example.invalid/a","mediaName":"测试源",'
               '"date":"2026-11-20 10:00:00","content":"正文","code":"1"}]}})')
    old_fetch = net.fetch
    try:
        net.fetch = lambda url, headers=None: _Resp(ok_body)
        meta: dict = {}
        items = eastmoney.search("某某企业", meta=meta)
        assert len(items) == 1 and items[0]["title"] == "某某企业扩产", items
        assert meta["status"] == "ok", meta
        assert meta["raw"] == 1 and meta["ms"] >= 0 and not meta["error"], meta

        net.fetch = lambda url, headers=None: _Resp(
            'cb({"result":{"cmsArticleWebOld":[]}})')
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "empty", meta

        # result 空对象也是“确实没结果”，不能误报成上游风控
        net.fetch = lambda url, headers=None: _Resp('cb({"result":{}})')
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "empty", meta

        # 上游回调名会从 cb 换成 jQuery3510..._1693...，不能只认 cb(
        jq_body = ('jQuery35108723733748578402_1693632913001({"result":'
                   '{"cmsArticleWebOld":[{"title":"某某企业获订单",'
                   '"url":"https://example.invalid/jq","mediaName":"测试源",'
                   '"date":"2026-11-21 09:00:00","content":"正文"}]}});')
        net.fetch = lambda url, headers=None: _Resp(jq_body)
        meta = {}
        items = eastmoney.search("某某企业", meta=meta)
        assert len(items) == 1 and items[0]["title"] == "某某企业获订单", items
        assert meta["status"] == "ok", meta

        # 风控时 HTTP 仍是 200，但 result 只有 passportWeb，没有文章列表
        risk_body = 'jQuery1({"result":{"passportWeb":{"uid":"x"}}})'
        net.fetch = lambda url, headers=None: _Resp(risk_body)
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "error" and "风控" in meta["error"], meta

        net.fetch = lambda url, headers=None: _Resp('cb({"result":{"foo":1}})')
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "error" and "缺少文章列表" in meta["error"], meta

        net.fetch = lambda url, headers=None: _Resp("oops")
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "error" and "JSONP" in meta["error"], meta

        def boom(url, headers=None):
            raise net.FetchError(url, "HTTP 403", 403)
        net.fetch = boom
        meta = {}
        assert eastmoney.search("某某企业", meta=meta) == []
        assert meta["status"] == "error" and "403" in meta["error"], meta
    finally:
        net.fetch = old_fetch

    # news_bundle 逐路收敛状态：一路失败不影响其余路的结果
    def partial_search(keyword, page=1, size=10, meta=None):
        if "扩产" in keyword:
            if meta is not None:
                meta.update({"status": "error", "error": "FetchError 503",
                             "ms": 3, "raw": 0})
            return []
        if meta is not None:
            meta.update({"status": "ok", "error": "", "ms": 2, "raw": 1})
        return [{"kind": "news", "title": "某某企业发布新品",
                 "url": "https://example.invalid/ok", "source": "测试源",
                 "published_at": "2026-11-20", "body": "某某企业新品", "extra": {}}]

    def empty_search(keyword, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "empty", "error": "", "ms": 1, "raw": 0})
        return []

    old_search = eastmoney.search
    from mingjian.infra.sources import baidu
    old_backup = baidu.search

    def no_backup(keyword, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "error", "error": "备用源不可用",
                         "ms": 0, "raw": 0})
        return []

    try:
        baidu.search = no_backup
        eastmoney.search = partial_search
        trace: dict = {}
        items = eastmoney.news_bundle("某某企业", "某某企业",
                                      terms=["扩产 产能"], trace=trace)
        assert [it["url"] for it in items] == [
            "https://example.invalid/ok"], items
        failed = [q for q in trace["queries"] if q["status"] == "error"]
        assert len(
            failed) == 1 and "503" in failed[0]["error"], trace["queries"]
        assert failed[0]["ms"] == 3, failed[0]

        eastmoney.search = empty_search
        trace = {}
        eastmoney.news_bundle("某某企业", "某某企业", terms=["扩产 产能"], trace=trace)
        assert all(q["status"] == "empty" for q in trace["queries"]), trace
    finally:
        eastmoney.search = old_search
        baidu.search = old_backup


@case("同域限速：预约下一时刻，等待不阻塞其它域名")
def _net_throttle():
    import threading
    import time

    from mingjian.core import net

    old_interval = CFG.host_interval
    old_next = dict(net._next_ok)
    try:
        CFG.host_interval = 0.4
        net._next_ok.clear()
        net._throttle("a.example")            # 首次不等待，只预约下一次
        worker = threading.Thread(target=net._throttle, args=("a.example",))
        t0 = time.time()
        worker.start()
        time.sleep(0.05)                       # 让同域请求进入等待
        t_b = time.time()
        net._throttle("b.example")
        wait_other = time.time() - t_b
        worker.join(timeout=3)
        elapsed = time.time() - t0
        assert not worker.is_alive(), "同域请求未返回"
        assert elapsed >= 0.3, f"同域未限速：{elapsed:.3f}s"
        assert wait_other < 0.2, f"其它域被同域等待阻塞：{wait_other:.3f}s"
    finally:
        CFG.host_interval = old_interval
        net._next_ok.clear()
        net._next_ok.update(old_next)


@case("TLS 校验：默认按域名降级，模型与推送强制严格")
def _tls_strict():
    import ssl
    import urllib.request

    from mingjian.core import net
    from mingjian.infra import llm as llm_mod

    class _Resp:
        headers = {"Content-Type": "text/plain; charset=utf-8"}
        status = 200

        def read(self):
            return b"ok"

        def geturl(self):
            return "https://gov.example/a"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def strict_fails(req, timeout=None, context=None):
        if context is net._strict_ctx:
            raise ssl.SSLCertVerificationError("certificate verify failed")
        return _Resp()

    old_open = urllib.request.urlopen
    old_relaxed = set(net._relaxed_hosts)
    old_interval = CFG.host_interval
    try:
        CFG.host_interval = 0
        net._relaxed_hosts.clear()
        urllib.request.urlopen = strict_fails
        assert net.fetch("https://gov.example/a", retries=0).text == "ok"
        assert "gov.example" in net._relaxed_hosts, net._relaxed_hosts

        seen_ctx = []

        def record(req, timeout=None, context=None):
            seen_ctx.append(context)
            return _Resp()

        urllib.request.urlopen = record
        net.fetch("https://gov.example/b", retries=0)
        assert seen_ctx == [net._relaxed_ctx], seen_ctx

        urllib.request.urlopen = strict_fails
        try:
            net.fetch("https://api.example/x", retries=0, strict=True)
        except net.FetchError as e:
            assert "certificate" in str(e).lower(), e
        else:
            raise AssertionError("strict=True 不应降级")
        assert "api.example" not in net._relaxed_hosts
    finally:
        urllib.request.urlopen = old_open
        CFG.host_interval = old_interval
        net._relaxed_hosts.clear()
        net._relaxed_hosts.update(old_relaxed)

    # 模型调用与推送显式要求严格校验
    seen = []
    old_post = net.post_json

    def fake_post(url, payload, **kw):
        seen.append(kw)
        if "chat/completions" in url:
            return '{"choices":[{"message":{"content":"ok"}}]}'
        return '{"code":0}'

    try:
        net.post_json = fake_post
        llm_mod.chat_with("https://api.example/v1", "k", "m", 3,
                          [{"role": "user", "content": "x"}])
        push._send({"id": "t", "type": "feishu", "name": "飞书",
                    "url": "https://open.feishu.cn/open-apis/bot/v2/hook/x",
                    "secret": "", "chat_id": "", "enabled": True}, "标题", "正文")
        assert len(seen) == 2 and all(
            call.get("strict") is True for call in seen), seen
    finally:
        net.post_json = old_post


@case("检索回退：主源风控时走备用源并留痕")
def _search_fallback():
    from mingjian.infra.sources import baidu, eastmoney

    old_search, old_backup = eastmoney.search, baidu.search

    def risk(keyword, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "error", "error": "上游风控：仅返回股民资料",
                         "ms": 3, "raw": 0})
        return []

    def backup(keyword, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "ok", "error": "", "ms": 7, "raw": 1})
        return [{"kind": "news", "title": "某某企业获订单",
                 "url": "https://example.invalid/b", "source": "备用源",
                 "published_at": "2026-11-22", "body": "某某企业获订单",
                 "extra": {}}]

    try:
        eastmoney.search, baidu.search = risk, backup
        meta: dict = {}
        items = eastmoney.search_any("某某企业", meta=meta)
        assert [it["url"] for it in items] == [
            "https://example.invalid/b"], items
        assert meta["via"] == "baidu" and "风控" in meta["fallback_from"], meta
        assert items[0]["extra"]["via"] == "baidu", items

        trace: dict = {}
        items = eastmoney.news_bundle("某某企业", "某某企业",
                                      terms=["扩产 产能"], trace=trace)
        assert [it["url"] for it in items] == [
            "https://example.invalid/b"], items
        assert all(q["via"] == "baidu" for q in trace["queries"]), trace

        # 主源正常返回空结果时不回退，避免同一查询在不同源之间悄悄换口径
        def empty(keyword, page=1, size=10, meta=None):
            if meta is not None:
                meta.update(
                    {"status": "empty", "error": "", "ms": 1, "raw": 0})
            return []

        eastmoney.search = empty
        called: list[int] = []
        baidu.search = lambda *a, **k: called.append(1) or []
        assert eastmoney.search_any("某某企业") == []
        assert not called, "主源空结果不应触发回退"
    finally:
        eastmoney.search, baidu.search = old_search, old_backup


@case("百度资讯：首屏解析、日期归一与失败区分")
def _baidu_search():
    import re
    from datetime import datetime

    from mingjian.core import net
    from mingjian.infra.sources import baidu

    class _Resp:
        def __init__(self, text):
            self.text = text

    html = (
        '<h3 class="news-title_x"><a href="https://example.invalid/a?x=1&amp;y=2" '
        'aria-label="标题：甲公司发布新品">甲公司发布新品</a></h3>'
        '<div class="c-row"><span aria-label="发布于：昨天22:11">昨天22:11</span>'
        '<span aria-label="摘要 甲公司发布新品，正文摘要 摘要结束，点击查看详情">'
        '甲公司发布新品</span>'
        '<span aria-label="新闻来源：测试媒体">测试媒体</span></div>'
        '<h3 class="news-title_x"><a href="https://example.invalid/b" '
        'aria-label="标题：乙公司中标">乙公司中标</a></h3>'
        '<div><span aria-label="发布于：2026年11月20日">2026年11月20日</span>'
        '<span aria-label="新闻来源：另一媒体">另一媒体</span></div>'
    )
    old_fetch = net.fetch
    baidu._cache.clear()
    try:
        net.fetch = lambda url, headers=None: _Resp(html)
        meta: dict = {}
        items = baidu.search("甲公司回退测试", meta=meta)
        assert len(items) == 2, items
        assert items[0]["url"] == "https://example.invalid/a?x=1&y=2", items
        assert items[0]["title"] == "甲公司发布新品", items
        assert items[0]["source"] == "测试媒体", items
        assert "正文摘要" in items[0]["body"], items
        assert re.match(r"^\d{4}-\d{2}-\d{2} 22:11$",
                        items[0]["published_at"]), items
        assert items[1]["published_at"] == "2026-11-20", items
        assert meta["via"] == "baidu" and meta["status"] == "ok", meta
        now = datetime(2026, 11, 25, 10, 0)
        assert baidu._date(
            "昨天", now=now) == "2026-11-24", baidu._date("昨天", now=now)
        assert baidu._date(
            "3天前", now=now) == "2026-11-22", baidu._date("3天前", now=now)

        meta = {}
        assert baidu.search("甲公司回退测试", page=2, meta=meta) == []
        assert meta["status"] == "empty" and "首屏" in meta["error"], meta

        baidu._cache.clear()
        net.fetch = lambda url, headers=None: _Resp("<html>百度安全验证</html>")
        meta = {}
        assert baidu.search("另一关键词", meta=meta) == []
        assert meta["status"] == "error" and "验证" in meta["error"], meta

        net.fetch = lambda url, headers=None: _Resp("<html>没有找到相关新闻</html>")
        meta = {}
        assert baidu.search("第三关键词", meta=meta) == []
        assert meta["status"] == "empty", meta

        net.fetch = lambda url, headers=None: _Resp("<html>结构变了</html>")
        meta = {}
        assert baidu.search("第四关键词", meta=meta) == []
        assert meta["status"] == "error" and "结构" in meta["error"], meta
    finally:
        net.fetch = old_fetch
        baidu._cache.clear()


@case("实体搜索：无匹配时保留按输入名称建档")
def _entity_manual():
    from mingjian.api.routes import entities
    from mingjian.infra.sources import cninfo

    old_listed, old_clues = cninfo.search, discover.clues
    q = "某某未收录企业"
    try:
        cninfo.search = lambda kw, limit: []
        discover.clues = lambda kw, limit: []
        out = entities.entity_search(q, limit=3)["items"]
        assert out and out[-1]["source"] == "manual" and out[-1]["name"] == q, out

        cninfo.search = lambda kw, limit: [{"name": q, "code": "000001",
                                            "market": "主板"}]
        out = entities.entity_search(q, limit=3)["items"]
        assert out and out[0]["source"] == "listed", out
        assert not any(x["source"] == "manual" for x in out), out

        cninfo.search = lambda kw, limit: []
        discover.clues = lambda kw, limit: [
            {"name": f"资讯企业{i}", "hint": "测试"} for i in range(6)]
        out = entities.entity_search(q, limit=3)["items"]
        assert len(out) == 3 and out[-1]["source"] == "manual", out
    finally:
        cninfo.search, discover.clues = old_listed, old_clues


@case("公告覆盖：命中、缺口与分数排序")
def _coverage_gap():
    from mingjian.services import coverage

    anns = [
        {"id": "A1", "kind": "announcement", "title": "关于回购股份的公告",
         "published_at": "2026-11-20", "url": "https://example.invalid/a1"},
        {"id": "A2", "kind": "announcement", "title": "关于签订重大合同的公告",
         "published_at": "2026-11-20", "url": "https://example.invalid/a2"},
        {"id": "A3", "kind": "announcement", "title": "关于修订公司章程的公告",
         "published_at": "2026-11-20", "url": "https://example.invalid/a3"},
        {"id": "A4", "kind": "announcement", "title": "公告",
         "published_at": "2026-11-20", "url": "https://example.invalid/a4"},
    ]
    news = [
        {"id": "N1", "kind": "news", "title": "某某企业拟回购股份",
         "body": "某某企业今日披露回购方案", "url": "https://example.invalid/n1"},
        {"id": "N2", "kind": "news", "title": "某某企业签订5亿元合同",
         "body": "合同金额5亿元，工期两年", "url": "https://example.invalid/n2"},
    ]
    report = coverage.announcement_gap(anns, news)
    assert report["announcements"] == 3, report   # A4 归一后太短，不参与
    assert report["skipped"] == 1, report
    assert report["covered"] == 2, report
    assert report["gap"] == 1, report
    assert 0 < report["ratio"] < 1, report
    by_id = {r["id"]: r for r in report["rows"]}
    assert by_id["A1"]["covered"] is True, by_id["A1"]
    assert by_id["A1"]["best"]["title"] == "某某企业拟回购股份", by_id["A1"]
    assert by_id["A2"]["covered"] is True, by_id["A2"]
    assert by_id["A3"]["covered"] is False, by_id["A3"]
    assert by_id["A3"]["best"] == {}, by_id["A3"]
    assert report["rows"][0]["id"] == "A3", report["rows"]   # 升序，缺口在前

    empty = coverage.announcement_gap([], news)
    assert empty["announcements"] == 0 and empty["ratio"] == 0.0, empty
    no_news = coverage.announcement_gap(anns[:1], [])
    assert no_news["covered"] == 0 and no_news["gap"] == 1, no_news


@case("深度对照：两次运行的候选、可比性标记与同快照重放")
def _optimizer_depth():
    import json
    import shutil
    import tempfile

    from mingjian.infra import optstore
    from mingjian.services import optimizer

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_depth_"))
    old_opt, old_path, old_url = optstore.OPT_DIR, store.DB_PATH, store.DB_URL
    old_out = optimizer.OUT_DIR
    old_conn = getattr(store._local, "conn", None)
    optstore.OPT_DIR = tmpdir / "opt"
    optimizer.OUT_DIR = tmpdir / "output"
    store.DB_PATH = tmpdir / "d.db"
    store.DB_URL = ""
    store._local.conn = None
    try:
        store.init()
        store.create_run("R1", "某某企业", "某某企业",
                         {"news_pages": 3, "days": 30, "max_news": 10,
                          "search_terms_version": "baseline"})
        store.finish_run("R1", "done", {"collect": {"queries": [
            {"query": "某某企业", "raw": 10, "kept": 2, "ms": 100, "status": "ok"},
            {"query": "某某企业 扩产 产能", "raw": 10, "kept": 1, "ms": 120,
             "status": "ok"}]}})
        store.add_document({"id": "D1", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业扩产",
                            "url": "https://example.invalid/u1"})
        store.add_document({"id": "D2", "run_id": "R1", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业签约",
                            "url": "https://example.invalid/u2"})

        store.create_run("R2", "某某企业", "某某企业",
                         {"news_pages": 6, "days": 30, "max_news": 10,
                          "search_terms_version": "baseline"})
        store.finish_run("R2", "done", {"collect": {"queries": [
            {"query": "某某企业", "raw": 20, "kept": 5, "ms": 200, "status": "ok"},
            {"query": "某某企业 扩产 产能", "raw": 20, "kept": 3, "ms": 210,
             "status": "ok"}]}})
        store.add_document({"id": "D3", "run_id": "R2", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业扩产",
                            "url": "https://example.invalid/u1"})
        store.add_document({"id": "D4", "run_id": "R2", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业新订单",
                            "url": "https://example.invalid/u3"})
        store.add_document({"id": "D5", "run_id": "R2", "entity_key": "某某企业",
                            "kind": "news", "title": "某某企业新产线",
                            "url": "https://example.invalid/u4"})
        store.save_facts("R2", "某某企业", [
            {"id": "F1", "doc_id": "D4", "type": "order", "statement": "新增订单"},
        ])

        report = optimizer.depth_report("R1", "R2")
        assert report["base"]["pages"] == 3 and report["cand"]["pages"] == 6, report
        assert report["candidates"] == {
            "base": 20, "cand": 40, "delta": 20}, report
        assert report["kept"] == {"base": 3, "cand": 8, "delta": 5}, report
        assert report["docs"] == {"base": 2,
                                  "cand": 3, "new": 2, "overlap": 1}, report
        assert report["new_docs_with_fact"] == 1, report
        assert report["ms"] == {"base": 220, "cand": 410}, report
        assert report["terms_changed"] is False, report
        assert report["per_query"][0]["query"] == "某某企业", report["per_query"]
        assert pathlib.Path(report["report_file"]
                            ).name.startswith("depth-"), report
        comp = report["comparability"]
        assert comp["strict"] is False and comp["method"] == "observational", comp
        assert report["replay"]["available"] is False, report["replay"]

        snapdir = tmpdir / "output" / "collect"
        snapdir.mkdir(parents=True, exist_ok=True)
        snap_rows = [
            {"query_index": 0, "page": 1, "title": "某某企业扩产",
             "url": "https://example.invalid/u1"},
            {"query_index": 0, "page": 2, "title": "某某企业新产线",
             "url": "https://example.invalid/u4"},
            {"query_index": 0, "page": 3, "title": "某某企业扩产",
             "url": "https://example.invalid/u9", "reason": "duplicate"},
            {"query_index": 0, "page": 4, "title": "某某企业新订单",
             "url": "https://example.invalid/u3"},
            {"query_index": 1, "page": 1, "title": "某某企业扩产",
             "url": "https://example.invalid/u5", "reason": "duplicate"},
        ]
        (snapdir / "R2-snapshot.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False)
                      for r in snap_rows) + "\n", encoding="utf-8")
        assert len(optimizer._replay_snapshot(snap_rows, 1, 10)) == 1
        assert len(optimizer._replay_snapshot(snap_rows, 3, 10)) == 2
        assert len(optimizer._replay_snapshot(snap_rows, 6, 10)) == 3
        assert len(optimizer._replay_snapshot(snap_rows, 6, 2)) == 2

        report = optimizer.depth_report("R1", "R2")
        comp = report["comparability"]
        assert comp["strict"] is True and comp["method"] == "snapshot_replay", comp
        assert comp["reasons"] == [], comp
        replay = report["replay"]
        assert replay["consistent"] is True, replay
        assert replay["kept"] == {"base": 2, "cand": 3, "delta": 1}, replay
        assert replay["urls"] == {
            "base": 2, "cand": 3, "new": 1, "overlap": 2}, replay
        assert replay["new_docs_with_fact"] == 1, replay
        assert report["snapshot_rows"] == {"base": 0, "cand": 5}, report

        with (snapdir / "R2-snapshot.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"query_index": 0, "page": 5,
                                 "title": "某某企业未入库",
                                 "url": "https://example.invalid/u5"},
                                ensure_ascii=False) + "\n")
        bad = optimizer.depth_report("R1", "R2")
        assert bad["replay"]["available"] is True, bad["replay"]
        assert bad["replay"]["consistent"] is False, bad["replay"]
        assert "不一致" in bad["replay"]["reason"], bad["replay"]
        assert bad["comparability"]["strict"] is False, bad["comparability"]

        for bad in (("R1", "R1"), ("R1", "R404")):
            try:
                optimizer.depth_report(*bad)
            except ValueError:
                pass
            else:
                raise AssertionError("无效对照应报错")
        store.create_run("R3", "甲公司", "甲公司", {})
        try:
            optimizer.depth_report("R1", "R3")
        except ValueError:
            pass
        else:
            raise AssertionError("不同公司不应允许对照")
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH, store.DB_URL = old_path, old_url
        optstore.OPT_DIR = old_opt
        optimizer.OUT_DIR = old_out
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("采集快照：按页记录候选，供深度对照重放")
def _eastmoney_snapshot():
    import json
    import shutil

    from mingjian.infra.sources import eastmoney
    from mingjian.runtime import pipeline

    old_search = eastmoney.search_any
    old_pages, old_news = CFG.news_pages, CFG.max_news
    old_out = pipeline.OUT_DIR
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_snapshot_"))
    CFG.news_pages, CFG.max_news = 2, 10
    pipeline.OUT_DIR = tmpdir

    def fake(q, page=1, size=10, meta=None):
        if meta is not None:
            meta.update({"status": "ok", "ms": 1, "raw": 0})
        if q == "某某企业":
            if page == 1:
                return [
                    {"title": "某某企业扩产", "url": "u1",
                     "body": "某某企业扩产", "extra": {}},
                    {"title": "别家公司扩产", "url": "u0",
                     "body": "别家公司扩产", "extra": {}},
                ]
            if page == 2:
                return [{"title": "某某企业签约", "url": "u2",
                         "body": "某某企业签约", "extra": {}}]
            return []
        return [{"title": "某某企业扩产", "url": "u9",
                 "body": "某某企业扩产", "extra": {}}]

    eastmoney.search_any = fake
    try:
        trace: dict = {}
        news = eastmoney.news_bundle(
            "某某企业", "某某企业", days=30, terms=["扩产 产能"], trace=trace)
        assert [d["url"] for d in news] == ["u1", "u2"], news
        rows = trace["snapshot"]
        assert [(r["query_index"], r["page"], r["reason"])
                for r in rows] == [(0, 1, "kept"), (0, 2, "kept"),
                                   (1, 1, "duplicate")], rows
        assert len(trace["rejected"]) == 2, trace["rejected"]
        played = optimizer._replay_snapshot(rows, 1, 10)
        assert [r["url"] for r in played] == ["u1"], played

        class _Run:
            run_id = "R9"
            company = "某某企业"
            entity: dict = {}
            profile: dict = {}
            stats: dict = {}
            errors: list = []

            def _names(self):
                return {self.company}

            def _log(self, *args, **kwargs):
                return None

        run = _Run()
        pipeline.Pipeline._record_collect(run, trace)
        snap = tmpdir / "collect" / "R9-snapshot.jsonl"
        assert snap.exists(), run.stats
        saved = [json.loads(line) for line in snap.read_text(
            encoding="utf-8").splitlines()]
        assert len(saved) == 3 and saved[0]["names"] == ["某某企业"], saved
        assert run.stats["collect"]["snapshot"] == snap.name, run.stats
        assert run.stats["collect"]["snapshot_rows"] == 3, run.stats
        assert (tmpdir / "collect" / "R9.jsonl").exists(), run.stats
    finally:
        eastmoney.search_any = old_search
        CFG.news_pages, CFG.max_news = old_pages, old_news
        pipeline.OUT_DIR = old_out
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("模型配置：旧 config.json 首次读取时迁入数据库")
def _llm_migrate():
    import json
    import shutil
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_mig_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_conf = llmcfg.CONFIG_PATH
    conf = tmpdir / "config.json"
    store.DB_PATH = tmpdir / "t.db"
    store.DB_URL = ""
    store._local.conn = None
    llmcfg.CONFIG_PATH = conf
    try:
        conf.write_text(json.dumps({"llm_base": "https://legacy.invalid/v1",
                                    "llm_key": "sk-legacy-9999", "llm_model": "legacy-model",
                                    "llm_timeout": 60}), encoding="utf-8")
        shown = llmcfg.public()
        assert shown["profiles"][0]["model"] == "legacy-model", shown
        assert shown["profiles"][0]["key_hint"].endswith("9999"), shown
        assert store.get_setting(
            "llm")["profiles"][0]["key"] == "sk-legacy-9999"

        # 迁入之后以库为准：再改 config.json 不影响页面
        conf.write_text(json.dumps({"llm_base": "https://other.invalid/v1",
                                    "llm_key": "sk-other-0000",
                                    "llm_model": "other-model"}), encoding="utf-8")
        assert llmcfg.public()["profiles"][0]["model"] == "legacy-model"
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH = old_path
        store.DB_URL = old_url
        llmcfg.CONFIG_PATH = old_conf
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("工商接口：配置落库、响应归一化与错误区分")
def _registry_basic():
    import shutil
    import tempfile
    import types

    from mingjian.infra import registry

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_reg_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_fetch = registry.fetch
    store.DB_PATH, store.DB_URL, store._local.conn = tmpdir / "t.db", "", None
    registry._cache.clear()
    calls = []
    row = {"name": "某某智能装备有限公司", "creditCode": "91320100MA1XXXX01X",
           "legalPersonName": "张三", "regCapital": "5000万人民币", "regStatus": "存续",
           "estiblishTime": 1577836800000, "regLocation": "某省某市某区",
           "industry": "专用设备制造业", "businessScope": "智能装备研发、制造",
           "website": "www.example.com"}
    payload = {"error_code": 0, "reason": "ok", "result": {"items": [row]}}
    mapping = {
        "name": "name", "credit_code": "creditCode", "legal_person": "legalPersonName",
        "reg_capital": "regCapital", "reg_status": "regStatus",
        "establish_date": "estiblishTime", "location": "regLocation",
        "industry": "industry", "business": "businessScope", "website": "website",
    }

    def fake(url, **kw):
        calls.append(url)
        return types.SimpleNamespace(json=lambda: payload)

    registry.fetch = fake
    try:
        out = registry.save_profile({"preset": "tianyancha", "name": "测试接口",
                                    "key": "tk-1234", "map": mapping})
        assert out["enabled"] and out["active_id"], out
        assert out["profiles"][0]["key_hint"] == "…1234", out
        assert "key" not in out["profiles"][0], out          # 密钥不回传页面
        assert store.get_setting("registry")["profiles"][0]["key"] == "tk-1234"

        meta: dict = {}
        items = registry.search("某某", limit=5, meta=meta)
        assert meta["status"] == "ok" and meta["vendor"] == "tianyancha", meta
        assert items and items[0]["credit_code"] == "91320100MA1XXXX01X", items
        assert items[0]["establish_date"] == "2020-01-01", items[0]
        assert items[0]["legal_person"] == "张三", items[0]
        assert items[0]["website"] == "www.example.com", items[0]
        assert "pageSize=5" in calls[0] and "word=" in calls[0], calls[0]

        # 已缓存：同一关键词不再消耗接口额度
        n = len(calls)
        assert registry.search("某某", limit=5), "缓存应命中"
        assert len(calls) == n, calls
        assert store.get_company("某某智能装备有限公司")["industry"] == "专用设备制造业"
        assert store.get_company("某某智能装备有限公司")["website"] == "www.example.com"

        registry._cache.clear()
        payload.update({"error_code": 300002, "reason": "账号失效"})
        meta = {}
        registry.search("某某", limit=5, meta=meta)
        assert meta["status"] == "error" and "账号失效" in meta["error"], meta

        registry._cache.clear()
        payload.clear()
        meta = {}
        registry.search("某某", limit=5, meta=meta)
        assert meta["status"] == "error" and "结果路径" in meta["error"], meta

        out = registry.clear()
        assert not out["enabled"], out
        meta = {}
        assert registry.search("某某", meta=meta) == [
        ] and meta["status"] == "disabled", meta
    finally:
        registry.fetch = old_fetch
        registry._cache.clear()
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("实体搜索：工商候选参与合并、去重与降级提示")
def _entity_registry():
    import shutil
    import tempfile

    from mingjian.api.routes import entities
    from mingjian.infra import registry

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_ent_"))
    old_path, old_url, old_conn = store.DB_PATH, store.DB_URL, getattr(
        store._local, "conn", None)
    old_listed, old_clues, old_search = cninfo.search, discover.clues, registry.search
    old_enabled, old_local = registry.enabled, entities._local_matches
    store.DB_PATH, store.DB_URL, store._local.conn = tmpdir / "t.db", "", None
    try:
        store.init()
        entities._local_matches = lambda q, n: []
        cninfo.search = lambda kw, limit: []
        discover.clues = lambda kw, limit: []
        registry.enabled = lambda: True

        def fake_search(kw, limit=8, meta=None):
            meta.update({"status": "ok", "vendor": "tianyancha", "ms": 5,
                         "total": 1, "error": ""})
            return [{"name": "某某新材料有限公司", "credit_code": "91320100MA000001X",
                     "reg_status": "存续", "reg_capital": "1000万",
                     "establish_date": "2021-03-01", "source": "registry:tianyancha"}]

        registry.search = fake_search
        out = entities.entity_search("某某新材料", limit=8)
        reg = [x for x in out["items"] if x["source"] == "registry"]
        assert reg and reg[0]["credit_code"].endswith("001X"), out
        assert reg[0]["hint"] == "存续 · 1000万", reg[0]

        # 证券库已命中时，同一主体不重复给工商候选
        cninfo.search = lambda kw, limit: [{"name": "某某新材料有限公司",
                                           "code": "000001", "market": "主板"}]
        out = entities.entity_search("某某新材料", limit=8)
        assert [x["source"] for x in out["items"]].count("listed") == 1, out
        assert not any(x["source"] == "registry" for x in out["items"]), out

        # 上游失败：保留其它候选，并把原因带回页面
        cninfo.search = lambda kw, limit: []

        def broken(kw, limit=8, meta=None):
            meta.update({"status": "error", "vendor": "tianyancha", "ms": 9,
                         "total": 0, "error": "网络失败：超时"})
            return []

        registry.search = broken
        out = entities.entity_search("某某新材料", limit=8)
        assert out["notes"] and "工商接口" in out["notes"][0], out
        assert any(x["source"] == "manual" for x in out["items"]), out
    finally:
        cninfo.search, discover.clues, registry.search = old_listed, old_clues, old_search
        registry.enabled, entities._local_matches = old_enabled, old_local
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn = old_conn
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("公司档案：非上市主体用工商登记补全")
def _entity_profile_registry():
    from mingjian.api.routes import entities
    from mingjian.infra import registry

    old_resolve, old_listed = registry.resolve, cninfo.resolve
    old_sub, old_cache = subject.get, dict(entities.profile_cache)
    registry.resolve = lambda name: {
        "name": "某某精工科技有限公司", "credit_code": "91320100MA000002X",
        "industry": "通用设备制造业", "location": "某省某市",
        "reg_status": "存续", "reg_capital": "800万",
        "establish_date": "2019-06-01", "business": "精密零部件制造",
        "website": "www.example.com",
    }
    cninfo.resolve = lambda name: {}
    subject.get = lambda key: {}
    entities.profile_cache.clear()
    try:
        out = entities.entity_profile("某某精工")
        assert out["listed"] is False and out["credit_code"].endswith(
            "002X"), out
        assert out["industry"] == "通用设备制造业", out
        assert out["region"] == "某省某市" and out["reg_status"] == "存续", out
        assert out["website"] == "www.example.com", out
        assert "工商登记" in out["source"], out
    finally:
        registry.resolve, cninfo.resolve, subject.get = old_resolve, old_listed, old_sub
        entities.profile_cache.clear()
        entities.profile_cache.update(old_cache)


@case("数据库：旧 companies 表自动补官网列")
def _company_patch_columns():
    import shutil
    import sqlite3
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_mig_"))
    dbp = tmpdir / "old.db"
    raw = sqlite3.connect(dbp)
    raw.execute("""CREATE TABLE companies (
        key TEXT PRIMARY KEY, name TEXT, credit_code TEXT, legal_person TEXT,
        reg_capital TEXT, reg_status TEXT, establish_date TEXT, location TEXT,
        industry TEXT, business TEXT, source TEXT, raw TEXT, fetched_at TEXT)""")
    raw.commit()
    raw.close()
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        cols = [r["name"] for r in
                store.conn().execute("PRAGMA table_info(companies)").fetchall()]
        assert "website" in cols, cols
        store.upsert_company(
            {"key": "某公司", "name": "某公司", "website": "example.com"})
        assert store.get_company("某公司")["website"] == "example.com"
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("事实落库：口径冲突字段可回读，旧库自动补列")
def _fact_conflict_roundtrip():
    import shutil
    import sqlite3
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_fact_"))
    dbp = tmpdir / "old.db"
    raw = sqlite3.connect(dbp)
    raw.execute("""CREATE TABLE facts (
        id TEXT PRIMARY KEY, run_id TEXT, entity_key TEXT, doc_id TEXT, type TEXT,
        type_label TEXT, statement TEXT, evidence_quote TEXT, amount TEXT,
        event_date TEXT, confidence REAL, dedupe_key TEXT,
        corroboration INTEGER DEFAULT 1, created_at TEXT)""")
    raw.commit()
    raw.close()
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        store.save_facts("R1", "000001", [{
            "id": "F01", "type": "capacity", "type_label": "产能建设",
            "statement": "拟投资5亿元建设基地", "confidence": 0.8,
            "corroboration": 2, "conflict": 1,
            "conflict_note": "D1 记 5亿元，D2 记 8亿元"}])
        row = store.facts_of_run("R1")[0]
        assert int(row["conflict"]) == 1, row
        assert "5亿元" in (row["conflict_note"] or ""), row
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("判断留痕：入库可回读，旧库自动补列")
def _judgment_trail_roundtrip():
    import shutil
    import sqlite3
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_trail_"))
    dbp = tmpdir / "old.db"
    raw = sqlite3.connect(dbp)
    raw.execute("""CREATE TABLE runs (
        id TEXT PRIMARY KEY, entity_key TEXT, company TEXT, status TEXT,
        started_at TEXT, finished_at TEXT, params TEXT, stats TEXT, error TEXT)""")
    raw.commit()
    raw.close()
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        store.create_run("R1", "000001", "某公司", {})
        payload = {"run_id": "R1", "model": "test-model", "requested": 1, "accepted": 0,
                   "rule": [{"text": "规则原句", "citations": ["F01"]}],
                   "final": [{"text": "规则原句", "citations": ["F01"]}],
                   "rejected": [{"text": "改写句", "reason": "出现引用事实中没有的数字：8亿元"}]}
        store.save_judgments("R1", payload)
        got = store.judgments_of_run("R1")
        assert got and got["model"] == "test-model", got
        assert got["rejected"][0]["reason"].endswith("8亿元"), got
        assert store.judgments_of_run("R404") is None
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("报告推送：配置打码、留空沿用、启停与自动推送门槛")
def _push_config():
    import shutil
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_push_"))
    dbp = tmpdir / "push.db"
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        pub = push.public()
        assert pub["channels"] == [
        ] and not pub["recorded"] and not pub["enabled"], pub

        raw_url = "https://open.feishu.cn/open-apis/bot/v2/hook/abcdef123456"
        out = push.save_channel({"type": "feishu", "name": "研发群",
                                 "url": raw_url, "secret": "FeiShuSecret9876"})
        ch = out["channels"][0]
        assert ch["url_set"] and ch["url_hint"].endswith("3456"), ch
        assert ch["secret_hint"] == "…9876", ch
        # Webhook 地址与密钥按凭证对待：页面拿到的结构里不能出现原文
        assert raw_url not in repr(out) and "FeiShuSecret9876" not in repr(out)
        assert out["enabled"] and out["recorded"], out

        # 编辑留空沿用原值，不会被空字符串覆盖
        out = push.save_channel({"id": ch["id"], "type": "feishu", "name": "研发群二",
                                 "url": "", "secret": ""})
        ch2 = out["channels"][0]
        assert ch2["url_set"] and ch2["secret_set"] and ch2["name"] == "研发群二", ch2

        # 自动推送要求「开关打开 + 至少一个启用渠道」
        assert not push.auto_enabled()
        push.set_options(auto=True)
        assert push.auto_enabled()
        push.toggle_channel(ch["id"], False)
        assert not push.auto_enabled() and not push.public()["enabled"]
        assert push.toggle_channel(ch["id"], True)[
            "enabled"] and push.auto_enabled()

        # 保存即生效：配置落在 settings 表，重启后可读回原文
        assert store.get_setting(push.SETTING_KEY)[
            "channels"][0]["url"] == raw_url

        # Telegram 缺 Chat ID、非 http(s) 地址都应拒绝
        for bad in ({"type": "telegram", "name": "TG", "secret": "1:ABC", "chat_id": ""},
                    {"type": "wecom", "name": "坏地址", "url": "ftp://example.com/hook"}):
            try:
                push.save_channel(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"应拒绝非法配置：{bad}")

        out = push.delete_channel(ch["id"])
        assert out["channels"] == [] and not out["enabled"], out
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("报告推送：各平台消息体、加签与失败隔离")
def _push_protocol():
    import base64
    import hashlib
    import hmac
    import shutil
    import tempfile

    # 飞书 / 钉钉加签：timestamp\nsecret 作 key，空串做 HMAC-SHA256
    want = base64.b64encode(
        hmac.new(b"1700000000\nsecret123", b"", hashlib.sha256).digest()).decode()
    assert push._sign("secret123", "1700000000") == want

    _, body, _ = push._payload(
        {"type": "feishu", "url": "https://x/hook", "secret": ""}, "T", "正文")
    assert body == {"msg_type": "text", "content": {"text": "正文"}}, body
    _, body, _ = push._payload(
        {"type": "feishu", "url": "https://x/hook", "secret": "s"}, "T", "正文")
    assert body.get("timestamp") and body.get("sign"), body

    url, body, _ = push._payload(
        {"type": "dingtalk", "url": "https://x/hook?access_token=t", "secret": "s"}, "标题", "正文")
    assert "timestamp=" in url and "sign=" in url, url
    assert body["msgtype"] == "markdown" and body["markdown"]["title"] == "标题", body

    _, body, _ = push._payload(
        {"type": "wecom", "url": "https://x/hook", "secret": ""}, "T", "正文")
    assert body == {"msgtype": "markdown", "markdown": {"content": "正文"}}, body

    url, body, _ = push._payload(
        {"type": "telegram", "url": "", "secret": "123:ABC", "chat_id": "-100"}, "T", "正文")
    assert url == "https://api.telegram.org/bot123:ABC/sendMessage", url
    assert body["chat_id"] == "-100" and body["disable_web_page_preview"] is True, body

    _, body, headers = push._payload(
        {"type": "webhook", "url": "https://x/h", "secret": "tok"}, "T", "正文")
    assert headers == {"Authorization": "Bearer tok"}, headers
    assert body == {"title": "T", "text": "正文"}, body

    # HTTP 200 但业务失败也要翻成异常
    try:
        push._check(
            "dingtalk", '{"errcode": 310000, "errmsg": "sign not match"}')
    except RuntimeError as e:
        assert "310000" in str(e), e
    else:
        raise AssertionError("钉钉业务错误码应翻译成异常")
    push._check("feishu", '{"code": 0, "msg": "success"}')

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_push2_"))
    dbp = tmpdir / "push.db"
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    old_post = push.net.post_json
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        push.save_channel({"type": "wecom", "name": "好渠道",
                          "url": "https://ok.example/hook"})
        push.save_channel({"type": "webhook", "name": "坏渠道",
                          "url": "https://bad.example/hook"})
        calls = []

        def fake_post(url, body, headers=None, timeout=10, retries=1, **_kw):
            calls.append(url)
            if "bad" in url:
                raise RuntimeError("connection reset")
            return '{"errcode": 0, "errmsg": "ok"}'

        push.net.post_json = fake_post
        rows = push.send_all("标题", "正文")
        # 单个渠道失败不影响其它渠道，也不把异常抛给主流程
        assert len(rows) == 2 and len(calls) == 2, rows
        assert [r["ok"] for r in rows] == [True, False], rows
        assert "connection reset" in rows[1]["error"], rows[1]

        # 编辑态留空测试用已存值，且不落盘
        stored = push.public()["channels"][0]
        res = push.probe({"id": stored["id"], "type": "wecom", "url": ""})
        assert res["ok"] and len(push.public()["channels"]) == 2, res

        # 摘要：要点 / 缺口 / 深链接；超长截断且长度受控
        title, text = report.push_digest(
            "测试公司", "R1", [{"id": "F01", "confidence": 0.9, "conflict": 1}],
            [{"text": "产能翻倍", "citations": ["F01"]}], ["未披露产能"],
            "https://mj.example.com")
        assert title.startswith("【明鉴】测试公司"), title
        assert "要点" in text and "产能翻倍" in text and "F01" in text, text
        assert "缺口 1 项" in text and "https://mj.example.com/?run=R1" in text, text
        _, long_text = report.push_digest(
            "长文公司", "R2", [], [{"text": "长" * 4000, "citations": []}])
        assert len(long_text) <= report.PUSH_MAX, len(long_text)
        assert long_text.endswith("…（已截断）"), long_text[-20:]
    finally:
        push.net.post_json = old_post
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 报告导出与表格导入

@case("Word 导出：docx 包结构、标题表格与中文文本")
def _docx_export():
    import io
    import zipfile

    md = "\n".join([
        "# 研究报告",
        "",
        "## 一、核心判断",
        "",
        "**订单同比增长 30%**，产能利用率维持高位。",
        "",
        "- 要点一：新增两条产线",
        "- 要点二：海外订单占比提升",
        "",
        "1. 先看订单 [F01]",
        "2. 再看产能 [F02]",
        "",
        "> 缺口：未披露毛利率",
        "",
        "| 指标 | 2024年 | 2025年 |",
        "| --- | --- | --- |",
        "| 营业收入 | 12300.50 | 15800.20 |",
        "",
        "---",
        "",
        "报告完。",
    ])
    data = report.render_docx(md)
    assert data[:2] == b"PK", data[:8]
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = set(z.namelist())
        assert {"[Content_Types].xml", "word/document.xml",
                "word/styles.xml"} <= names, names
        xml = z.read("word/document.xml").decode("utf-8")
    # 标题、表格、加粗、中文都要落到 document.xml
    assert "研究报告" in xml and "15800.20" in xml, xml[:400]
    assert 'w:val="Heading1"' in xml and '<w:b/>' in xml
    assert xml.count("<w:tbl>") == 1, xml.count("<w:tbl>")
    assert xml.count("<w:tr>") == 2, xml.count("<w:tr>")
    # 空成稿也返回合法包，下载接口不能 500
    assert report.render_docx("")[:2] == b"PK"


@case("xlsx 导入：按行拆政策、共享字符串与日期序列还原")
def _xlsx_import():
    import io
    import zipfile

    def pkg(parts: dict[str, str]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for path, text in parts.items():
                z.writestr(path, text)
        return buf.getvalue()

    heads = ["政策名称", "发文机关", "文号", "发布日期", "适用地区", "支持标准", "申报截止"]
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    raw = pkg({
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>'),
        "_rels/.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>'),
        "xl/workbook.xml": (
            f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="政策清单" sheetId="1" r:id="rId1"/></sheets></workbook>'),
        "xl/_rels/workbook.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
            '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>'),
        # 表头与首行名称走共享字符串，其余单元格走 inlineStr
        "xl/sharedStrings.xml": (
            f'<sst {ns}>' + "".join(f"<si><t>{h}</t></si>" for h in heads)
            + "<si><t>智改数转设备补助</t></si></sst>"),
        # 自定义日期格式：日期单元格存序列号，读出来要变 ISO 日期
        "xl/styles.xml": (
            f'<styleSheet {ns}><numFmts count="1"><numFmt numFmtId="164" '
            'formatCode="yyyy年m月d日"/></numFmts><cellXfs count="2">'
            '<xf numFmtId="0"/><xf numFmtId="164"/></cellXfs></styleSheet>'),
        "xl/worksheets/sheet1.xml": (
            f'<worksheet {ns}><sheetData><row r="1">'
            + "".join(f'<c r="{chr(65 + i)}1" t="s"><v>{i}</v></c>' for i in range(7))
            + '</row><row r="2"><c r="A2" t="s"><v>7</v></c>'
            '<c r="B2" t="inlineStr"><is><t>江苏省工业和信息化厅</t></is></c>'
            '<c r="C2" t="inlineStr"><is><t>苏工信〔2025〕12号</t></is></c>'
            '<c r="D2" s="1"><v>45809</v></c>'
            '<c r="E2" t="inlineStr"><is><t>江苏省</t></is></c>'
            '<c r="F2" t="inlineStr"><is><t>按设备投资额 10% 给予补助，最高 500 万元</t></is></c>'
            '<c r="G2" s="1"><v>45898</v></c></row>'
            '<row r="3"><c r="A3" t="inlineStr"><is><t>首台套保险补偿</t></is></c>'
            '<c r="B3" t="inlineStr"><is><t>浙江省经济和信息化厅</t></is></c>'
            '<c r="D3" t="inlineStr"><is><t>2025-09-10</t></is></c>'
            '<c r="F3" t="inlineStr"><is><t>按保费的 80% 给予补偿，单台最高 200 万元</t></is></c>'
            '</row></sheetData></worksheet>'),
    })

    docs = policy.parse_xlsx("政策清单.xlsx", raw)
    assert len(docs) == 2, len(docs)
    d1, d2 = docs
    assert d1["type"] == "XLSX" and d1["name"] == "智改数转设备补助", d1["name"]
    assert d1["f"]["issuer"] == "江苏省工业和信息化厅", d1["f"]
    assert d1["f"]["docNo"].startswith("苏工信"), d1["f"]
    assert d1["f"]["date"] == "2025-06-01", d1["f"]["date"]      # 序列 45809
    assert d1["f"]["deadline"] == "2025-08-29", d1["f"]["deadline"]  # 序列 45898
    assert "补助" in (d1["f"]["support"] or ""), d1["f"]
    assert d2["f"]["issuer"] == "浙江省经济和信息化厅", d2["f"]
    assert d2["f"]["date"] == "2025-09-10" and d2["f"]["deadline"] is None, d2["f"]
    # 扩展名不区分大小写；纯文本视图按行拼回
    assert policy.parse_file("清单.XLSX", raw)[0]["type"] == "XLSX"
    pages, note, _ = policy.read_bytes_full("清单.xlsx", raw)
    assert note == "xlsx" and "浙江省经济和信息化厅" in pages[0], note


# ---------------------------------------------------------------- 正文与定位

@case("正文指纹：空白与零宽字符不影响判断，正文变了才换指纹")
def _content_hash():
    from mingjian.core import textproc
    a = textproc.content_hash("某某公司2026年第三季度报告\n\n营业收入 15800.20 万元")
    b = textproc.content_hash(
        " 某某公司2026年第三季度报告\u3000\u200b营业收入\u00a015800.20 万元 ")
    c = textproc.content_hash("某某公司2026年第三季度报告\n营业收入\t15800.20 万元")
    d = textproc.content_hash("某某公司2026年第三季度报告\n营业收入 15800.21 万元")
    assert a == b == c, (a, b, c)
    assert d != a, "数字变了指纹应不同"
    assert len(a) == 64
    assert textproc.content_hash("") == textproc.content_hash(" \u200b\n")


@case("正文复用：响应哈希未变且已有正文时沿用上次解析并计数")
def _fetch_reuse():
    import hashlib
    import shutil
    import tempfile

    from mingjian.core import net
    from mingjian.runtime import pipeline

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_reuse_"))
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    old_fetch, old_out = net.fetch, pipeline.OUT_DIR
    store.DB_PATH, store.DB_URL, store._local.conn = tmpdir / "reuse.db", "", None
    store._ready = None
    pipeline.OUT_DIR = tmpdir
    try:
        store.init()
        html = ("<html><body><p>"
                "示例公司发布公告，拟投资十亿元扩建产线，新增产能三成。" * 3
                + "</p></body></html>")
        raw = hashlib.sha256(html.encode("utf-8")).hexdigest()
        body = "上次解析出的正文，用于验证不会重复解析。"
        doc = {"id": "D-REUSE", "run_id": "RREUSE", "entity_key": "示例公司",
               "kind": "manual", "title": "https://example.com/reuse",
               "url": "https://example.com/reuse", "source": "人工补充",
               "published_at": "", "evidence_level": "full", "body": body,
               "content_hash": "old-hash", "fetched_at": "2026-12-03 10:00:00",
               "extra": {"raw_hash": raw, "extract": "builtin"}}

        class _Resp:
            text = html
            content = html.encode("utf-8")
            status = 200

        net.fetch = lambda *a, **k: _Resp()
        pipe = pipeline.Pipeline("示例公司", run_id="RREUSE")
        pipe.docs = [dict(doc)]
        pipe._prev_docs = {"D-REUSE": dict(doc)}
        pipe._s3_fetch()
        assert pipe.docs[0]["body"] == body, "正文未变应沿用上次解析"
        assert pipe.stats["fetch"]["reused"] == 1, pipe.stats
        assert pipe.stats["fetch"]["ok"] == 0, pipe.stats
        assert pipe.docs[0]["extra"]["extract"] == "cached", pipe.docs[0]["extra"]
        rows = store.docs_of_run("RREUSE")
        assert rows and rows[0]["content_hash"] == "old-hash", rows
        assert rows[0]["extra"]["raw_hash"] == raw, rows[0]["extra"]
    finally:
        net.fetch, pipeline.OUT_DIR = old_fetch, old_out
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


@case("正文抽取：trafilatura 未装或过短时回退内置规则")
def _bodytext_backend():
    from mingjian.services import bodytext
    html = ("<html><body><div class='nav'>首页</div><div id='art'>"
            "某某公司2026年前三季度营业收入同比增长两成，主要来自工业机器人减速器业务。"
            "</div></body></html>")
    old_cfg, old_via = CFG.extract, bodytext._via_trafilatura
    try:
        CFG.extract = "builtin"
        txt, via = bodytext.extract(html, "")
        assert via == "builtin" and "减速器" in txt, (via, txt[:80])
        CFG.extract = "trafil"
        assert bodytext.backend() == "builtin", "未知取值应按内置处理"

        CFG.extract = "trafilatura"
        bodytext._via_trafilatura = lambda h: "太短"
        txt, via = bodytext.extract(html, "")
        assert via == "builtin" and txt, (via, txt[:80])
        bodytext._via_trafilatura = lambda h: "行业正文" * 60
        txt, via = bodytext.extract(html, "")
        assert via == "trafilatura" and txt.startswith("行业正文"), (via, txt[:40])
    finally:
        CFG.extract, bodytext._via_trafilatura = old_cfg, old_via


@case("证据定位：偏移可回溯正文、前缀回退、定位不到不猜、分页给页码")
def _quote_offsets():
    para1 = "某某股份有限公司（以下简称公司）于近日收到客户通知。"
    quote = "公司拟投资5亿元建设年产10万台谐波减速器生产基地，预计2027年投产。"
    body = para1 + "\n" + quote + "\n" + "该项目由全资子公司实施，资金来源为自有资金。" * 2
    doc = {"kind": "news", "title": "某某谐波拟5亿元投建减速器生产基地",
           "body": body, "evidence_level": "full", "id": "D3",
           "published_at": "2026-11-20"}
    fact = extract.build_fact(doc, {"某某谐波"})
    assert fact and fact.evidence_quote, fact
    assert fact.quote_start >= 0 and fact.quote_end > fact.quote_start, fact
    assert body[fact.quote_start:fact.quote_end] == fact.evidence_quote, \
        (fact.quote_start, fact.quote_end, fact.evidence_quote)
    assert fact.page_no == 0, "无分页信息时不给页码"

    # 证据句只是正文的一个前缀（原文被截断）时，按前缀回退定位
    plain = "前言" * 5 + "正" * 150
    assert extract._locate(plain, "正" * 150) == (10, 160)
    assert extract._locate(plain, "正" * 150 + "追加") == (10, 130)
    assert extract._locate(plain, "与正文完全无关的一句") == (-1, -1)

    assert extract._page_of(
        {"extra": {"page_offsets": [0, 100, 250]}}, 120) == 2
    assert extract._page_of({"extra": '{"page_offsets": [0, 100]}'}, 50) == 1
    assert extract._page_of({"extra": {"page_offsets": [0, 100]}}, -1) == 0
    assert extract._page_of({}, 30) == 0


# ---------------------------------------------------------------- 页面监控

@case("页面监控：地址与频率校验、选择器命中与降级、diff 摘要")
def _watch_rules():
    from mingjian.services import watch
    clean = watch.validate({"url": "https://example.com/news", "interval_min": "120",
                            "selector": "div#main .article-body",
                            "keywords": "扩产，扩产, 订单，, "})
    assert clean == {"url": "https://example.com/news",
                     "selector": "div#main .article-body",
                     "interval_min": 120, "keywords": "扩产,订单"}, clean
    assert watch.validate({"url": "http://a.cn/p"})["interval_min"] == 1440
    assert watch.validate({"url": "http://a.cn/p", "interval_min": 99999})[
        "interval_min"] == watch.MAX_INTERVAL
    for bad in ({"url": "ftp://a.cn/x"}, {"url": "http://a.cn/x", "interval_min": 5},
                {"url": "http://a.cn/x", "interval_min": "每天"},
                {"url": "http://a.cn/x", "selector": "div > p"},
                {"url": "http://a.cn/x", "selector": "#a#b"}):
        try:
            watch.validate(bad)
        except ValueError:
            pass
        else:
            raise AssertionError("非法监控配置不应通过：" + str(bad))

    inner = "某某精密减速器扩产项目正式投产，新增产线主要面向工业机器人客户。" * 3
    html = ("<html><body><div class='nav'>首页 产品</div>"
            "<div id='main' class='article'><p>" + inner + "</p></div></body></html>")
    text, note = watch.page_text(html, "div#main")
    assert note == "选择器命中" and "扩产项目" in text, (note, text[:80])
    text2, note2 = watch.page_text(html, "#missing")
    assert "降级" in note2 and "扩产项目" in text2, (note2, text2[:80])
    assert watch.page_text(html)[1] == ""

    d = watch._diff("第一段\n旧的说法。", "第一段\n新的说法。")
    assert "-旧的说法。" in d and "+新的说法。" in d, d
    assert watch._diff("相同", "相同") == ""


@case("页面监控：基线不告警、未变不记、关键词未命中也更新基线、命中才推送")
def _watch_flow():
    import shutil
    import tempfile
    from mingjian.services import watch

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_watch_"))
    dbp = tmpdir / "watch.db"
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        target = {"id": "W1", "entity_key": "某某精密", "company": "某某精密",
                  "url": "https://example.com/p", "selector": "", "interval_min": 1440,
                  "keywords": "扩产", "enabled": 1,
                  "next_run_at": "2000-01-01 00:00:00", "last_run_at": "",
                  "last_status": "new", "last_error": "",
                  "created_at": "2026-12-01 00:00:00",
                  "updated_at": "2026-12-01 00:00:00"}
        store.add_watch_target(target)
        sent = []

        def sender(title, body):
            sent.append((title, body))
            return [{"ok": True}]

        base = ("某某精密今日发布消息，公司减速器扩产项目已正式投产，"
                "预计新增年产能二十万台，主要面向工业机器人客户。" * 2)
        html1 = "<html><body><p>" + base + "</p></body></html>"
        r1 = watch.run_check(target, fetcher=lambda u: html1, sender=sender)
        assert r1["status"] == "baseline" and not sent, r1
        snaps = store.watch_snapshots("W1")
        assert len(snaps) == 1 and snaps[0]["changed"] == 0, snaps
        r2 = watch.run_check(target, fetcher=lambda u: html1, sender=sender)
        assert r2["status"] == "unchanged" and not sent, r2
        assert len(store.watch_snapshots("W1")) == 1, "正文未变不应追加快照"

        html2 = "<html><body><p>" + base.replace(
            "扩产项目已正式投产", "二期项目完成土建") + "</p></body></html>"
        r3 = watch.run_check(target, fetcher=lambda u: html2, sender=sender)
        assert r3["status"] == "unchanged" and "未命中" in (
            r3.get("note") or ""), r3
        assert not sent, "未命中关注词不应推送"
        snaps = store.watch_snapshots("W1")
        assert len(snaps) == 2 and snaps[0]["changed"] == 0, snaps

        html3 = html2.replace("二期项目完成土建", "扩产项目二期正式动工")
        r4 = watch.run_check(target, fetcher=lambda u: html3, sender=sender)
        assert r4["status"] == "changed" and r4["keywords"] == ["扩产"], r4
        assert "扩产项目二期" in r4["diff"], r4
        assert len(sent) == 1 and "监控变化" in sent[0][0], sent
        assert store.watch_snapshots("W1")[0]["changed"] == 1
        assert store.get_watch_target("W1")["last_status"] == "changed"

        # 未配置启用中的推送渠道：变化照常落库，只是不推送
        html4 = html3.replace("扩产项目二期正式动工", "扩产项目三期签约")
        r5 = watch.run_check(
            target, fetcher=lambda u: html4, sender=lambda *a: [])
        assert r5["status"] == "changed" and len(sent) == 1, r5
        assert "未配置" in (store.get_watch_target("W1")["last_error"] or "")

        err = watch.run_check(target, fetcher=lambda u: (_ for _ in ()).throw(
            TimeoutError("超时")), sender=sender)
        assert err["status"] == "error" and "超时" in err["error"], err
        short = watch.run_check(
            target, fetcher=lambda u: "<html><body><p>太短</p></body></html>",
            sender=sender)
        assert short["status"] == "error", short

        # 手动检查同样走条件领取：同一份旧 next_run_at 第二次必然领不到
        real = watch.run_check
        try:
            watch.run_check = lambda t: {"status": "baseline"}
            fresh = store.get_watch_target("W1")
            assert watch.check_now(fresh) == {"status": "baseline"}
            assert watch.check_now(fresh) is None
        finally:
            watch.run_check = real

        store.delete_watch_target("W1")
        assert store.watch_targets("某某精密") == []
        assert store.watch_snapshots("W1") == []
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


# ---------------------------------------------------------------- 登录与权限

@case("登录与会话：口令摘要、令牌过期、角色门槛、任务与数据源范围及管理员保护")
def _auth_users():
    import base64
    import shutil
    import tempfile

    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="mingjian_auth_"))
    dbp = tmpdir / "auth.db"
    old_path, old_url = store.DB_PATH, store.DB_URL
    old_conn, old_ready = getattr(store._local, "conn", None), store._ready
    store.DB_PATH, store.DB_URL, store._local.conn = dbp, "", None
    store._ready = None
    try:
        store.init()
        # 首次启动建管理员，口令只存摘要
        boot = auth.bootstrap()
        assert boot and boot["username"] == "admin", boot
        assert auth.bootstrap() is None, "已有用户时不应重复建管理员"
        row = store.get_user("admin")
        assert row and row["password_hash"].startswith("pbkdf2_sha256$")
        assert boot["password"] not in row["password_hash"]
        assert auth.verify_password(boot["password"], row["password_hash"])
        assert not auth.verify_password(
            boot["password"] + "x", row["password_hash"])

        # 角色门槛：读接口 viewer、写接口 analyst、配置与用户管理 admin
        assert auth.required_role("GET", "/api/runs") == "viewer"
        assert auth.required_role("POST", "/api/runs") == "analyst"
        assert auth.required_role("GET", "/api/access/llm/config") == "admin"
        assert auth.required_role("POST", "/api/users") == "admin"
        assert auth.required_role("POST", "/api/auth/avatar") == "viewer"
        assert auth.required_role(
            "POST", "/api/auth/avatar/generate") == "viewer"
        assert auth.required_role("GET", "/api/governance/health") is None
        assert auth.required_role("POST", "/api/auth/login") is None
        assert not auth.role_at_least("viewer", "analyst")
        assert auth.role_at_least("analyst", "analyst")
        assert auth.role_at_least("admin", "admin")

        # 任务级 + 数据源级范围：缺省层视为全部，管理员恒全部，空层为未授权
        assert auth.parse_scopes("") == {"tasks": None, "sources": None}
        parsed = auth.parse_scopes(
            '{"tasks":["company","bogus"],"sources":["news"]}')
        assert parsed == {"tasks": ["company"], "sources": ["news"]}, parsed
        assert auth.effective_scopes(
            {"role": "admin", "scopes": ""})["tasks"] == list(auth.TASK_SCOPES)
        assert auth.task_scope("/api/company") == "company"
        assert auth.task_scope("/api/company/run") == "company"
        assert auth.task_scope("/api/companyx") is None
        assert auth.task_scope("/api/users") is None
        limited = auth.create_user({
            "username": "scope1", "role": "analyst", "password": "Scope123456",
            "scopes": {"tasks": ["company"], "sources": ["announcement"]}})
        assert limited["scopes"] == {"tasks": ["company"],
                                     "sources": ["announcement"]}, limited
        assert auth.task_allowed(limited, "company")
        assert not auth.task_allowed(limited, "policy")
        assert auth.task_allowed(store.get_user("admin"), "policy")
        # 管理员不落限制；未知项与空任务被拒
        assert auth._clean_scopes(
            {"tasks": ["company"], "sources": []}, "admin") == ""
        for bad in ({"tasks": [], "sources": []},
                    {"tasks": ["company"], "sources": ["bogus"]},
                    {"tasks": ["nope"], "sources": []}):
            try:
                auth._clean_scopes(bad, "analyst")
            except ValueError:
                pass
            else:
                raise AssertionError("非法范围不应保存：" + str(bad))
        # 采集类任务至少需要一路公告或资讯源
        assert auth.insight_ready(None)
        assert auth.insight_ready(["announcement"])
        assert auth.insight_ready(["gov", "news"])
        assert not auth.insight_ready([])
        assert not auth.insight_ready(["gov", "industry"])
        # 数据源范围随作业参数进入运行配置；全禁时采集直接报错
        scoped = jobs._cfg_from_params({"sources": ["announcement"]})
        assert scoped.sources == ["announcement"]
        assert getattr(jobs._cfg_from_params({}), "sources", None) is None
        pipe = pipeline.Pipeline("自测企业", scoped)
        assert pipe._allows("announcement") and not pipe._allows("news")
        try:
            pipeline.Pipeline(
                "自测企业", jobs._cfg_from_params({"sources": []}))._s2_collect()
        except ValueError as e:
            assert "未授权" in str(e), e
        else:
            raise AssertionError("公告与资讯均未授权时不应开始采集")
        # 请求上下文：空列表表示无可用数据源，缺省表示不限
        token = identity.set_scopes({"tasks": ["company"], "sources": []})
        try:
            assert identity.sources() == []
        finally:
            identity.reset_scopes(token)
        assert identity.sources() is None

        viewer = auth.create_user({"username": "viewer1", "name": "只读同事",
                                   "role": "viewer", "password": "View123456"})
        try:
            auth.login("viewer1", "wrong")
        except ValueError as e:
            assert "不正确" in str(e), e
        else:
            raise AssertionError("错误口令不应登录成功")
        out = auth.login("viewer1", "View123456", "pytest")
        me = auth.resolve(out["token"])
        assert me and me["role"] == "viewer" and me["name"] == "只读同事", me

        # 头像：只收位图 data URL，限体积、校验文件头；空串可清空
        png = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
               "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        got = auth.set_avatar(viewer["id"], png)
        assert got["avatar"] == png
        assert auth.resolve(out["token"])["avatar"] == png
        assert any(u["avatar"] == png for u in auth.list_users())
        for bad in ("data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=",
                    "data:image/png;base64,bm90LWEtcG5n",
                    "data:image/png;base64,!!!"):
            try:
                auth.set_avatar(viewer["id"], bad)
            except ValueError:
                pass
            else:
                raise AssertionError("非法头像不应写入：" + bad[:24])
        huge = "data:image/png;base64," + base64.b64encode(
            b"\x89PNG\r\n\x1a\n" + b"0" * auth.MAX_AVATAR_BYTES).decode()
        try:
            auth.set_avatar(viewer["id"], huge)
        except ValueError as e:
            assert "300 KB" in str(e), e
        else:
            raise AssertionError("超大头像不应写入")
        assert auth.set_avatar(viewer["id"], "")["avatar"] == ""

        # AI 头像：只返回方案、不落库；契约不合法重试后报错；短时间重复生成被拒
        old_avail, old_chat = avatar.llm.available, avatar.llm.chat
        try:
            avatar.llm.available = lambda: False
            try:
                avatar.generate({"id": "u1", "name": "只读同事"})
            except ValueError as e:
                assert "未配置模型" in str(e), e
            else:
                raise AssertionError("未配置模型时不应生成")
            avatar.llm.available = lambda: True
            avatar.llm.chat = lambda *a, **k: (
                '{"bg":["#123456","#ABCDEF"],"fg":"#FFF","glyph":"狐","pattern":"rings"}')
            avatar._last.clear()
            spec = avatar.generate({"id": "u1", "name": "只读同事"}, "蓝色")
            assert spec == {"bg": ["#123456", "#abcdef"], "fg": "#ffffff",
                            "glyph": "狐", "pattern": "rings"}, spec
            assert store.get_user_by_id(viewer["id"])["avatar"] == ""
            try:
                avatar.generate({"id": "u1", "name": "只读同事"})
            except ValueError as e:
                assert "太频繁" in str(e), e
            else:
                raise AssertionError("重复生成应被冷却拒绝")
            avatar.llm.chat = lambda *a, **k: (
                '{"bg":["#123456"],"fg":"#fff","glyph":"狐","pattern":"rings"}')
            avatar._last.clear()
            try:
                avatar.generate({"id": "u1", "name": "只读同事"})
            except ValueError as e:
                assert "格式" in str(e), e
            else:
                raise AssertionError("非法配色不应通过")
            avatar.llm.chat = lambda *a, **k: "不是 JSON"
            avatar._last.clear()
            try:
                avatar.generate({"id": "u1", "name": "只读同事"})
            except ValueError as e:
                assert "格式" in str(e), e
            else:
                raise AssertionError("非 JSON 输出不应通过")
        finally:
            avatar.llm.available, avatar.llm.chat = old_avail, old_chat
            avatar._last.clear()

        assert auth.resolve("") is None and auth.resolve("not-a-token") is None

        # 退出只废当前令牌；过期会话直接拒绝并清掉
        raw, sid = auth.new_token()
        store.create_session(sid, viewer["id"], "2000-01-01 00:00:00")
        assert auth.resolve(raw) is None and store.get_session(sid) is None
        auth.logout(out["token"])
        assert auth.resolve(out["token"]) is None

        # 改口令 / 停用会废掉旧会话
        out2 = auth.login("viewer1", "View123456")
        auth.save_user(
            {"id": viewer["id"], "password": "View654321"}, by_id="")
        assert auth.resolve(out2["token"]) is None
        assert auth.login("viewer1", "View654321")[
            "user"]["username"] == "viewer1"
        auth.set_enabled(viewer["id"], False, by_id="")
        try:
            auth.login("viewer1", "View654321")
        except ValueError:
            pass
        else:
            raise AssertionError("停用用户不应登录")

        # 删号连带会话；列表不外泄口令摘要
        viewer2 = auth.create_user({"username": "viewer2", "role": "viewer",
                                    "password": "View123456"})
        out3 = auth.login("viewer2", "View123456")
        auth.delete_user(viewer2["id"], by_id="")
        assert auth.resolve(out3["token"]) is None
        users = auth.list_users()
        assert users and all("password_hash" not in u for u in users), users
        assert set(auth.ROLES) == {"viewer", "analyst", "admin"}

        # 当前账号不能删自己；最后一个管理员不能被删/降级
        admin_row = store.get_user("admin")
        try:
            auth.delete_user(admin_row["id"], by_id=admin_row["id"])
        except ValueError as e:
            assert "不能删除" in str(e), e
        else:
            raise AssertionError("不允许删除自己")
        try:
            auth.save_user(
                {"id": admin_row["id"], "role": "analyst"}, by_id="")
        except ValueError as e:
            assert "管理员" in str(e), e
        else:
            raise AssertionError("最后一个管理员不能被降级")
    finally:
        if getattr(store._local, "conn", None) is not None:
            store._local.conn.close()
        store._local.conn, store._ready = old_conn, old_ready
        store.DB_PATH, store.DB_URL = old_path, old_url
        shutil.rmtree(tmpdir, ignore_errors=True)


def main() -> int:
    ok = fail = 0
    for name, fn in CASES:
        try:
            fn()
            print(f"  PASS  {name}")
            ok += 1
        except AssertionError as e:
            print(f"  FAIL  {name}\n        {e}")
            fail += 1
        except Exception as e:  # noqa: BLE001
            print(f"  ERR   {name}\n        {type(e).__name__}: {e}")
            fail += 1
    print()
    print(f"{ok}/{len(CASES)} 通过，{fail} 失败")
    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
