# 未完成事项与迁移清单

本文把两类信息固定在仓库里，避免只留在某台电脑或某次会话中：

1. **未完成事项**：README「已知局限」里属于可改进的部分，按优先级列出目标与验收方式；
2. **迁移到新电脑**：必须带走的数据、重建步骤、验证清单与已知环境坑。

完成一项后，把结果写进 `CHANGELOG.md`，并从本文删除或标注完成。

## 一、未完成事项（按优先级）

### P0 人工中断补料（已完成）

- 现状（改前）：自动采集零材料时运行直接结束，或只能取消 / 失败后从头重跑；无法在采集后补来源。
- 目标：采集零材料时停在等待补料，可补充链接后从第 3 步继续；无材料也能继续生成缺口报告。
- 已完成（2026-12-03）：`pipeline` 新增 `NeedInput`——第 2 步采集完成后若材料为 0，运行转 `waiting_input` 并保留第 2 步检查点，不写报告；
  `POST /api/company/run/<id>/input` 接收链接（每行一条，最多 20 条，仅 http/https）与备注，
  落成 `kind=manual` 材料（来源「人工补充」），抓正文后从第 3 步继续；抓到页面后用地页面标题替换占位标题；
  等待态可取消（直接落 cancelled），也可不补料直接续跑（`resume` 放开 `waiting_input`），生成带缺口的报告。
- 确认口径：补料链接排在抓取队列最前且受 `max_fetch` 预算约束；其余材料保留标题级，不伪造正文。
- 补强（2026-12-04）：补料面板支持直接上传本地文件——PDF / DOCX / XLSX / TXT / MD / HTML，单份 40MB、最多 10 份；
  后端复用政策导入的 `read_bytes` 解析正文，落成带 `body` 的 `manual` 材料（不落本机路径），未读入的文件逐条回传原因；
  链接与文件可同时提交，抓取预算只计链接。
- 验收：自测覆盖零材料转等待（检查点停在第 2 步且无报告）、补链接后全文入库并抽到事实、
  无材料直接续跑成稿、jobs 层落 `waiting_input` 不记失败；前端轮询新增等待态与补料面板（已达成）。

### P1 Word 导出与 Excel 批量导入（已完成）

- 已完成（2026-12-03）：Markdown 成稿可导出 Word：`GET /api/company/report/<run_id>/docx`
  用标准库（zipfile + WordprocessingML）渲染，分节标题、要点、引用、表格与分隔线保留，
  空成稿也返回合法包，不引入新的 Python 依赖；企业洞察页报告区新增 Word 导出入口。
  E5-F05 的 PPT 结构化材料尚未实现，待甲方模板与版式确认后再做。
- 已完成（2026-12-03）：政策导入接受 `.xlsx`——按工作表逐行拆成政策记录，表头与单元格
  配对成「字段：值」后走同一套抽取；共享字符串、富文本与日期样式（1899-12-30 纪元）
  都能读；单表最多 200 条，单列或只有表头时回退为整表一份；页面接受类型、`materials/`
  扫描与服务端白名单同步。
- 验收：自测覆盖 docx 包结构 / 标题表格 / 空成稿、xlsx 行拆分与日期还原（已达成）。

### P1 登录与权限（已完成，简化版）

- 已完成（2026-12-03）：`users` / `sessions` 两表（口令 PBKDF2-SHA256 加盐，会话只存
  令牌 SHA-256，12 小时过期）；viewer / analyst / admin 三级角色，鉴权中间件按
  「公开接口 → 读 viewer → 写 analyst → 用户管理与接入配置 admin」拦截，HttpOnly cookie
  与 `Authorization: Bearer` 双支持；首次启动无用户时建 admin（口令取
  `MINGJIAN_ADMIN_PASSWORD`，未配置用内置默认值并写启动日志），`MINGJIAN_AUTH=0` 可关。
- 已完成（2026-12-03）：登录页与路由守卫（401 回跳 `/login`）、页头用户菜单、接入中心
  「用户与权限」卡片（新增 / 编辑 / 停用 / 删除 / 重置口令，禁止自删与移除最后一个
  启用管理员）；审计署名改为登录身份（ContextVar 传递，后台线程回退「业务用户」）。
- 现状：用户级角色 + 写操作审计，加上任务级与数据源级范围（E8-F03 简化落地）：
  `users.scopes` 存 JSON（缺省 = 全部，admin 恒全部），非管理员可限定六个任务域与
  巨潮公告 / 资讯检索 / 政府站点 / 工商登记四类数据源；任务接口按前缀 403，采集与
  取数按数据源跳过或拒绝；范围随作业参数落库，续跑 / 补料 / 定时任务取交集不放大；
  导航、路由守卫与用户卡片同步展示。单点登录（LDAP / OAuth / 门户）未接入，
  账号由管理员在页面维护；研究助理的固定技能步骤不受数据源范围约束。
- 验收：自测覆盖口令摘要、登录 / 退出、过期会话清理、角色门槛、停用与删号、管理员
  保护，以及 scopes 解析 / 生效范围 / 任务拒绝 / 参数注入与采集全禁报错（已达成）；
  HTTP 冒烟覆盖 401 / 403 / 429 与 cookie 属性（已达成）。

### P1 图片型 PDF 与表格抽取（已完成）

- 现状（改前）：没有 OCR，图片型 PDF 只保留链接供人工查阅（`pdftext.py`）；表格型 PDF 退化为数字串。
- 目标：接入可配置的 OCR（本地 tesseract 或云 OCR 二选一），图片页先转文字再走现有抽取；表格输出行列结构。
- 已完成（2026-11-30）：`pdftext.read_document` 收口为唯一入口——文本层优先；表格按 `Tm` / `Td` 坐标聚类还原行列，
  以「【表格】表头 | 值」附在正文后；无文本层时抽内嵌图片（JPEG 原样，Flate 灰度 / RGB 包成 PNG）
  调本机 tesseract。命令走 `MINGJIAN_OCR_CMD`（可带参数，留空自动找 PATH），未装或失败保持降级并写明原因，
  `MINGJIAN_OCR_LANG` / `_TIMEOUT` / `_MAX_PAGES` 可调；政策导入与正文解析共用同一入口。
- 已完成（2026-11-30）：`tools/make_pdf_samples.py` 生成 `tools/selftest_samples/表格样例.pdf`（含小数与百分比的三列表格）
  与 `扫描件样例.pdf`（无文本层）；`selftest_all.py` 覆盖行列还原、扫描件降级、OCR 命令走通三条路径。
- 验收：已达成——两份样例接入自测；表格 PDF 抽出「正文 + 【表格】」，扫描件装 tesseract 时输出 OCR 文本，
  未装时仍按「图片型 PDF」记缺口并保留链接，不会假装读到正文。

### P1 记忆检索语义化（已完成）

- 已完成（2026-11-30）：`memory.recall` 增加同义词组扩展与权重（字面命中 1.0、同义扩展 0.6），
  保留 kind / scope 过滤，命中结果返回 `score` 与 `match` 便于核对；不引入向量库。
- 已完成（2026-12-03）：字面与词表零命中时，用可选模型把查询扩展成近义说法再试一次
  （如「拿地建厂」→「扩产」）：扩展词权重 0.4，8 秒超时、600 秒缓存，非法输出
  （指令句 / 超长 / 标点 / 与查询相同）过滤，失败静默降级；`MINGJIAN_MEMORY_EXPAND=0` 可关，
  无模型路径与纯字面完全一致；技能 `memory.recall` 新增 `expand` 参数，命中项带 `expanded` 标注。
- 现状：词表 + 可选模型扩展；未配置模型时词表外的改写仍可能漏召回。
- 后续（可选）：向量召回或本地嵌入模型；当前用可选模型扩展已覆盖主要场景，不引入向量库。
- 验收：自测覆盖同义命中、字面优先、过滤不变三条路径（已达成），并补词表外改写
  （拿地建厂→扩产）经模型扩展命中、失败降级、缓存与开关（已达成）。

### P2 离线优化扩展到规则 / 提示词 / 模板（已完成）

- 现状（改前）：`optimize draft/eval` 只覆盖事件分类词表；检索词可版本化，但暂不参与门禁；规则、提示词与报告模板尚未覆盖。
- 目标：把规则、提示词、报告模板纳入候选草案与离线评测；检索词参与门禁。
- 已完成（2026-11-30）：新增 `infra/tuning.py` 管理提示词约束与报告模板（八节标题、要点条数 1—6、已知局限），非法字段与放水表述在校验阶段拒绝；`report.render_markdown` 按模板渲染，`llm.polish_judgments` 追加已上线约束，`searchterms.load` 优先读生效档案。
- 已完成（2026-11-30）：`optimize eval/promote` 支持 `search_terms` / `prompt_profile` / `report_template` 三类候选；检索词走文档级召回门禁（命中率不降、噪声不升、保留集、新增词有依据），提示词走护栏与输出契约检查，模板走黄金渲染；上线写完整档案，回滚四段一起恢复。
- 已完成（2026-11-30）：新增文档级样本 `tools/optimizer/doc_cases.jsonl` 与自测 `_optimizer_profile_candidates`，覆盖检索词通过 / 无依据拒绝、提示词放水拒绝、模板标题重复拒绝、分段上线不丢段与回滚。
- 验收：`docs/optimizer.md` 同步更新；新增自测覆盖候选生成与门禁拒绝（已达成）。

### P2 召回评测集自动化（已完成）

- 已完成（2026-11-30）：采集留痕补检索摘要（≤400 字）与采集主体名；
  `optimize recall --from-collect` 从最近留痕生成候选召回集，按现有评测集去重，
  跳过重复候选、例行公告、过短摘要与旧版无主体名条目。
- 已完成（2026-11-30）：`optimize recall --draft` 可按 `hint.proposed` 试跑未复核候选，
  报告与 CLI 标注「未经人工复核」的标签来源；人工填好 `expected` 后照常评测。
- 现状：候选来自“召回了但被主体过滤”的被拒条目，摘要是搜索片段而非全文；
  标签仍需人工复核后才算数。
- 验收：`optimize recall` 支持自动候选；评测流程写入 `docs/optimizer.md`（已达成）。

### P3 深度对照严格化（已完成）

- 现状（改前）：两次运行的时间窗与新闻流不同，候选增量不一定来自翻页加深，只能看边际、不能当因果；`--pages` 也只加深首路公司名查询。
- 已完成（2026-11-30）：采集时把通过相关性判断的候选（含重复项，按路 / 页 / 接口顺序）另存 `output/collect/<run_id>-snapshot.jsonl`，统计新增 `collect.snapshot` / `snapshot_rows`；报告以候选快照为固定输入，按基准页数与候选页数分别重做分页、去重与条数截断，得出严格的入选与新增文档增量，并校验重放 URL 集合与候选运行一致。
- 已完成（2026-11-30）：`optimize depth` 输出可比性标记（同一公司、页数加深、检索词同版本、回溯天数一致、同快照重放可用）；全部满足才为 `strict` / `snapshot_replay`，否则为 `observational` 并逐条给出未满足原因，快照与运行文档对不上时降级并标注差异条数。
- 验收：`optimize depth` 输出可比性标记（已达成）；自测覆盖快照按页记录、页数 / 条数重放、一致与不一致两条降级路径，共 88 项。

### P3 多进程与滚动重启（已完成）

- 现状（改前）：作业状态与调度线程在进程内存里，服务必须单进程运行，`--workers N` 会重复触发。
- 已完成（2026-11-30）：定时调度改为数据库租约（`settings`，60 秒过期，进程退出主动交出），到期任务再用 `next_run_at` 条件更新领取；两个真实进程共用同一 SQLite 库验证，同一到期任务只触发一次。
- 已完成（2026-11-30）：运行与研究任务写入 90 秒归属租约并由心跳线程续约；启动归集与轮询只把无主任务标为失败，滚动重启时别的副本在跑的任务不受影响；取消信号落库跨进程生效。
- 已完成（2026-11-30）：新增 `serve --workers N`，多 worker 以工厂字符串启动，各自建 app、心跳与调度租约；工作进程崩溃后作业不自动迁移，仍需人工续跑。
- 验收：两个 serve / 两个真实进程同时运行，定时任务只触发一次（已达成，自测 88 项含租约、原子领取与归属归集）。

### P3 政府站点可用性（已完成）

- 已完成（2026-11-30）：运行治理页「省级站点健康」卡片接入 `GET /api/governance/prov-health`，
  31 个省站按可用 / 不可达 / 未探测汇总，文件缺失或损坏时返回空列表；自测覆盖存在与缺失两条路径。
- 已完成（2026-11-30）：省站请求失败自动重试一轮（单轮 8s、https / http 互备，
  总耗时压进取数 40s 预算）；仍不可达时回放最近一次成功候选（7 天内），
  诊断带 `degraded` / `cached_at`，取数日志标注为缓存，站点健康仍按实际记为不可达。
- 现状：31 个省级站点常有 1—3 个不可达（近期为甘肃、海南、安徽），属于上游波动；
  程序记录健康状态，并区分「站点不可达」与「确实没有政策」。
- 验收：健康数据可在页面查看，重试成功、缓存回放、缓存过期三条路径已有自测覆盖（已达成）。

### P3 跨平台验证（已完成）

- 现状（改前）：日常验证以 Windows 为主；macOS / Linux 只有 CI 冒烟。
- 已完成（2026-11-30）：CI 新增 `backend-cross` 矩阵，`macos-latest` 与 `windows-latest` 各跑一遍
  `ruff`、`selftest_all.py`（88 项）与 `selftest_arch.py`，Windows 统一 `PYTHONIOENCODING=utf-8`；
  ubuntu 继续保留 Python 3.10 / 3.12 双版本与数据库初始化、自检门禁。
- 验收：三平台定期跑同一套自测（已达成）；浏览器冒烟仍只在 ubuntu 执行，前端构建跨平台未单独覆盖。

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
| --- | --- | --- |
| `data/mingjian.db`（含 `-wal` / `-shm`） | 全部业务数据：实体、档案、文档、事实、运行与留痕、审计、定时任务、研究任务、记忆、用户与会话，以及 `settings` 表（模型 `llm`、推送 `push`、政策批次 `policy_last_batch`） | 必需 |
| `data/govpolicy.json` | 政策雷达缓存 | 建议 |
| `data/prov_health.json` | 省级站点健康 | 建议 |
| `data/prov_policy_cache.json` | 省站最近成功候选（不可达时回放用） | 可选 |
| `output/` | 历史报告、`judgments_<run_id>.json`、`collect/` 采集留痕与候选快照、研究成稿 | 可选 |
| `logs/mingjian.log` | 运行日志 | 可选 |
| `materials/` | 政策原始材料（批量导入用，仓库只保留占位文件） | 可选 |
| `config.json` / `config.local.json` / `.env` | 本地配置；模型与推送以库为准，环境变量只作兜底 | 可选 |

拷贝注意：先停服务再复制，或使用 `sqlite3 data/mingjian.db ".backup backup.db"`，避免 WAL 尚未合并；到新机器后放回同样的相对路径。

### 3. 新机器上的校验

```bash
python -m mingjian db --counts        # 各表行数
python tools/dbinit.py --check        # 16 表 / 27 索引与 schema 一致
python tools/selftest_all.py          # 88 项断言
python -m mingjian serve --no-open    # 或 docker compose up -d
```

- 打开 `http://127.0.0.1:8765` 与 `/api/governance/health`，先登录再依次冒烟七个页面。
- 登录默认开启：旧库首次在新版本启动时会自动补建 `users` / `sessions` 并创建管理员
  `admin`，口令取 `MINGJIAN_ADMIN_PASSWORD`（未配置用内置默认值，见启动日志）；
  用户列表随库恢复，重置口令会作废该用户全部会话。
- 治理页确认定时任务、审计与最近运行随库恢复；停机期间错过的时点按宽限补跑（每天任务 6 小时 / 每周任务 24 小时内只补最近一次，超过宽限跳过并恢复下一次计划）。
- 接入中心确认模型与推送渠道仍在（均存 `settings` 表）；旧库启动时自动补列，无需手工迁移 SQL。
- 可选：用 `MINGJIAN_DB_URL` 切换 MySQL / PostgreSQL，见 `docs/database.md`。

### 4. 已知环境坑

- GitHub 推送被本地代理阻断（`http.https://github.com.proxy` 指向 127.0.0.1）：bash / PowerShell 用
  `git -c "http.https://github.com.proxy=" push origin main`；Windows cmd 会吞掉等号前的引号，
  改用不带引号的 `git -c http.https://github.com.proxy= push origin main`。
- PowerShell 5.1 发送中文 JSON 请求会乱码：接口冒烟改用 python / urllib 或 curl。
- 服务可多副本：共用一个库即可，定时任务靠数据库租约只触发一次；重启后看 `/api/governance/health` 的 `uptime_sec` 确认是新进程。SQLite 写入串行，副本多时换 PostgreSQL / MySQL。
- Docker 方式：`docker compose up -d`，`data/`、`output/`、`logs/` 已挂载为卷，重建容器不丢；镜像内已构建前端，`materials/` 需要批量解析时再挂只读卷。

## 三、维护约定

- 完成一项：在 `CHANGELOG.md` 记条目，并从本文删除或标注完成。
- 新发现的局限：README「已知局限」保留现状描述；若属于可改进项，同时登记到这里。
