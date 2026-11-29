# 未完成事项与迁移清单

本文把两类信息固定在仓库里，避免只留在某台电脑或某次会话中：

1. **未完成事项**：README「已知局限」里属于可改进的部分，按优先级列出目标与验收方式；
2. **迁移到新电脑**：必须带走的数据、重建步骤、验证清单与已知环境坑。

完成一项后，把结果写进 `CHANGELOG.md`，并从本文删除或标注完成。

## 一、未完成事项（按优先级）

### P1 图片型 PDF 与表格抽取

- 现状：没有 OCR，图片型 PDF 只保留链接供人工查阅（`pdftext.py`）；表格型 PDF 退化为数字串。
- 目标：接入可配置的 OCR（本地 tesseract 或云 OCR 二选一），图片页先转文字再走现有抽取；表格输出行列结构。
- 验收：`tools/selftest_samples/` 增加图片 PDF 与表格 PDF 样例并接入 `selftest_all.py`；对应报告不再出现「无正文」。

### P1 记忆检索语义化

- 现状：记忆检索是字面词匹配，同义改写检索不到。
- 目标：语义召回（向量或关键词加权），保留 kind / scope 过滤；模型不可用时降级为字面匹配。
- 验收：记忆模块自测覆盖同义命中样例；无模型与有模型两条路径结果稳定。

### P2 离线优化扩展到规则 / 提示词 / 模板

- 现状：`optimize draft/eval` 只覆盖事件分类词表；检索词可版本化，但暂不参与门禁；规则、提示词与报告模板尚未覆盖。
- 目标：把规则、提示词、报告模板纳入候选草案与离线评测；检索词参与门禁。
- 验收：`docs/optimizer.md` 同步更新；新增自测覆盖候选生成与门禁拒绝。

### P2 召回评测集自动化

- 现状：采集留痕只有标题与链接、没有正文，不能离线重跑相关性过滤；文档级召回集需人工标注 `expected`（fact / none），只能反映已采到的材料。
- 目标：留痕补正文快照；从留痕自动生成候选评测集，人工只做复核。
- 验收：`optimize recall` 支持自动候选；评测流程写入文档。

### P3 深度对照严格化

- 现状：两次运行的时间窗与新闻流不同，候选增量不一定来自翻页加深，只能看边际、不能当因果；`--pages` 也只加深首路公司名查询。
- 目标：按运行快照固定输入重放，或在输出里显式标注「非严格对照」。
- 验收：`optimize depth` 输出可比性标记。

### P3 多进程与滚动重启

- 现状：作业状态与调度线程在进程内存里，服务必须单进程运行，`--workers N` 会重复触发。
- 目标：作业 / 调度状态外置（数据库租约或队列），支持多副本与滚动重启；补跑宽限在多副本下不重复触发。
- 验收：两个 serve 进程同时运行，定时任务只触发一次。

### P3 政府站点可用性

- 现状：31 个省级站点常有 1—3 个不可达（近期为甘肃、海南、安徽），程序记录健康状态，并区分「站点不可达」与「确实没有政策」。
- 目标：失败自动重试 / 降级，运行治理页汇总省级站点健康。
- 验收：健康数据可在页面查看并有自测覆盖。

### P3 跨平台验证

- 现状：日常验证以 Windows 为主；macOS / Linux 只有 CI 冒烟。
- 目标：三个平台定期跑 `selftest_all.py` 与浏览器冒烟。
- 验收：CI 增加矩阵，或按发布节奏手动记录验证结果。

## 二、迁移到新电脑

### 1. 代码与工具链

```bash
git clone https://codeup.aliyun.com/685a629a4eea682c8d80fdc9/LLM-Agent/mingjian.git
# 或 https://github.com/yiyangtime/mingjian.git
cd mingjian
python -m venv .venv
# Windows: .venv\Scripts\activate ；macOS / Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
# 开发与门禁另装：python -m pip install -e ".[dev]"
cd web && npm ci && npm run build && cd ..
```

- Python ≥ 3.10（Dockerfile 用 3.12，CI 跑 3.10 / 3.12）；Node 18+（CI 与 Docker 用 20）。
- `web/dist` 是构建产物、不入库，新机器必须重新 `npm run build`，否则服务没有页面可托管。

### 2. 必须带走的数据（Git 不跟踪）

| 路径 | 内容 | 是否必需 |
|---|---|---|
| `data/mingjian.db`（含 `-wal` / `-shm`） | 全部业务数据：实体、档案、文档、事实、运行与留痕、审计、定时任务、研究任务、记忆，以及 `settings` 表（模型 `llm`、推送 `push`、政策批次 `policy_last_batch`） | 必需 |
| `data/govpolicy.json` | 政策雷达缓存 | 建议 |
| `data/prov_health.json` | 省级站点健康 | 建议 |
| `output/` | 历史报告、`judgments_<run_id>.json`、`collect/` 采集留痕、研究成稿 | 可选 |
| `logs/mingjian.log` | 运行日志 | 可选 |
| `materials/` | 政策原始材料（批量导入用，仓库只保留占位文件） | 可选 |
| `config.json` / `config.local.json` / `.env` | 本地配置；模型与推送以库为准，环境变量只作兜底 | 可选 |

拷贝注意：先停服务再复制，或使用 `sqlite3 data/mingjian.db ".backup backup.db"`，避免 WAL 尚未合并；到新机器后放回同样的相对路径。

### 3. 新机器上的校验

```bash
python -m mingjian db --counts        # 各表行数
python tools/dbinit.py --check        # 14 表 / 23 索引与 schema 一致
python tools/selftest_all.py          # 74 项断言
python -m mingjian serve --no-open    # 或 docker compose up -d
```

- 打开 `http://127.0.0.1:8765` 与 `/api/governance/health`，依次冒烟七个页面。
- 治理页确认定时任务、审计与最近运行随库恢复；停机期间错过的时点按宽限补跑（每天任务 6 小时 / 每周任务 24 小时内只补最近一次，超过宽限跳过并恢复下一次计划）。
- 接入中心确认模型与推送渠道仍在（均存 `settings` 表）；旧库启动时自动补列，无需手工迁移 SQL。
- 可选：用 `MINGJIAN_DB_URL` 切换 MySQL / PostgreSQL，见 `docs/database.md`。

### 4. 已知环境坑

- GitHub 推送被本地代理阻断：`git -c "http.https://github.com.proxy=" push origin main`。
- PowerShell 5.1 发送中文 JSON 请求会乱码：接口冒烟改用 python / urllib 或 curl。
- 服务必须单进程；重启后看 `/api/governance/health` 的 `uptime_sec` 确认是新进程，端口被占用时不要反复启动新实例。
- Docker 方式：`docker compose up -d`，`data/`、`output/`、`logs/` 已挂载为卷，重建容器不丢；镜像内已构建前端，`materials/` 需要批量解析时再挂只读卷。

## 三、维护约定

- 完成一项：在 `CHANGELOG.md` 记条目，并从本文删除或标注完成。
- 新发现的局限：README「已知局限」保留现状描述；若属于可改进项，同时登记到这里。