# 架构

本文说明代码怎么分层、数据怎么流动、新增能力应该改哪里。
方法论与判定规则见 [methodology.md](methodology.md)。

## 一、分层与依赖方向

依赖方向只有一条，反向导入会被 `tools/selftest_arch.py` 拦下：

```text
api → runtime → services → infra → core
```

| 层 | 职责 | 只允许依赖 | 典型改动 |
| --- | --- | --- | --- |
| `core` | 与业务无关的基础能力：日志、HTTP、文本清洗、PDF 文本与表格还原（扫描件 OCR 兜底）、上下文预算、登录身份上下文 | 标准库 + `config` | 换 HTTP 客户端、调预算算法 |
| `infra` | 外部世界适配器：数据库（SQLite / PostgreSQL / MySQL）、巨潮 / 东财 / 百度资讯、工商登记接口、模型服务、定时调度 | `core` | 新增数据源、换存储实现 |
| `services` | 领域规则：抽取、分类、归因、成稿、政策解析，不感知 HTTP | `core` + `infra` | 改判定规则、加对比维度 |
| `runtime` | 长流程编排：七步管道、竞品对比、研究任务、作业队列与断点 | 以上全部 | 调步骤顺序、加检查点 |
| `api` | 协议层：路由、参数校验、统一错误形状与缓存头 | 以上全部 | 加接口、改返回形状 |

前端同理：`features → shared`，功能之间互不 import，页面只通过 `shared/api` 访问后端。

## 二、目录

```text
mingjian/                    后端包
├── config.py                运行配置（config.json + 环境变量）
├── core/
│   ├── log.py               日志与轮转
│   ├── net.py               HTTP 会话、重试、限速、字符集处理
│   ├── textproc.py          清洗、截断、句子与标题识别
│   ├── verify.py            判断保真：中文数字归一、否定/方向、子句重合与分指标冲突
│   ├── identity.py          登录身份 ContextVar（审计署名用）
│   ├── pdftext.py           PDF 文本层还原、表格行列聚类、扫描件 OCR 兜底
│   └── context.py           模型上下文预算（中文按字，其它按 4 字符）
├── infra/
│   ├── store.py             各表与全部 SQL（运行期）
│   ├── db.py                连接层：方言识别、占位符转译、事务与行工厂
│   ├── schema.py            表结构的单一来源，渲染 SQLite / PostgreSQL / MySQL 方言
│   ├── llm.py               OpenAI 兼容调用；只装被引用事实，引用逐条对齐与数字/否定/方向校验
│   ├── llmcfg.py            服务商预设、多套配置、连接测试（落 settings 表）
│   ├── registry.py          工商登记接口：预设、鉴权、字段映射、本地缓存（落 settings / companies）
│   ├── push.py              报告推送：五类渠道预设、加签、打码回传与逐渠道失败隔离（落 settings）
│   ├── optstore.py          离线候选版本、评测报告与审计的本地文件存储
│   ├── tuning.py            提示词约束与报告模板：声明式增量、校验与默认回退
│   ├── scheduler.py         每天 / 每周表达式
│   └── sources/
│       ├── cninfo.py        巨潮：实体解析、公告列表与 PDF
│       ├── eastmoney.py     东财：公司档案、主营构成、指标、资讯（检索词可传入）
│       └── baidu.py         百度资讯：东财失败时的首屏回退
├── services/
│   ├── extract.py           事件分类、金额日期抽取、置信度、跨源合并
│   ├── bodytext.py          网页正文抽取：内置规则 / trafilatura 可选后端，失败自动回退
│   ├── watch.py             竞品页面监控：按频率抓取、指纹判变化、选择器降级与推送
│   ├── diff.py              与上一份快照比对
│   ├── report.py            八节成稿
│   ├── policy.py            政策公告字段抽取
│   ├── govpolicy.py         按产业查询部委与省级站点，含健康记录
│   ├── metrics.py           经营指标与主营构成（30 分钟缓存）
│   ├── topic.py             专题四段成稿与归因
│   ├── subject.py           非上市主体自述档案
│   ├── discover.py          品类词反查候选竞品
│   ├── memory.py            跨运行记忆（字面 + 同义词组，零命中可选模型扩展）
│   ├── optimizer.py         离线候选评测（规则/检索词/提示词/模板）、待标注采集、召回评测、深度对照、门禁与回滚
│   ├── searchterms.py       检索词版本：生效档案优先、文件覆盖、基线回退
│   ├── coverage.py          公告覆盖对照：披露事项与资讯的代理匹配
│   ├── auth.py              用户、口令摘要、会话令牌、角色门槛与用户管理
│   ├── avatar.py            AI 头像：模型在固定 JSON 契约内选色 / 图案 / 字形，浏览器绘制
│   └── skills.py            技能注册表
├── runtime/
│   ├── pipeline.py          七步编排 + 事件流 + 检查点
│   ├── compare.py           竞品矩阵与判断
│   ├── research.py          研究任务：固定模板的技能链路、取消与续跑
│   └── jobs.py              作业队列、事件推送、取消 / 续跑 / 调度回调
├── api/
│   ├── app.py               应用装配、鉴权中间件、统一错误形状、SPA 托管
│   ├── deps.py              跨路由共享依赖
│   └── routes/              七个领域接口 + 登录与权限（十个路由模块）
├── cli.py                   命令行
├── server.py                uvicorn 启动器
└── __main__.py              支持 python -m mingjian

web/                         前端工程
├── src/app/                 App.vue 与 router.ts
├── src/shared/              api / components / composables / lib / styles / types
├── src/features/            company / policy / competitor / metrics / agent / system / settings / auth
└── dist/                    构建产物，服务端唯一托管目录
```

## 三、一次企业洞察运行的数据流

```text
用户输入公司名
  → api/routes/runs.py 建作业（runs 表，status=running）
  → runtime/jobs.py 入队，线程池执行
  → runtime/pipeline.py 七步：
      1 实体解析   infra/sources/cninfo.py + eastmoney.py → entities 表 → 检查点 1
      2 多源采集   公告列表 + 资讯检索（检索词版本固定、逐路召回与被拒条目留痕；
                    东财失败时回退百度资讯首屏） → 检查点 2；零材料转 waiting_input，
                    补链接（kind=manual）后从第 3 步继续
      3 正文解析   PDF（文本层 / 表格 / OCR 兜底）与 HTML 正文（services/bodytext.py，
                    内置 / trafilatura 可切；响应哈希未变时沿用上次正文） → 检查点 3
      4 事实抽取   services/extract.py（confidence 计算与合并） → 检查点 4
      5 变化比对   services/diff.py 对 snapshots 上一份快照
      6 报告成稿   services/report.py（可选模型只润色判断段；拦截则整批回退，
                    判断前后版本写入 runs.judgments 与 output/judgments_<run_id>.json）
      7 留痕入库   facts / snapshots / audit / output/*.md + csv
  → 事件逐条落 run_events，前端按 seq 增量拉取
```

失败与取消发生在步骤边界；续跑从最近的检查点恢复，第 5–7 步重算。
采集零材料时运行停在 `waiting_input`（等待补料），页面提交链接 / 文件或「无材料继续」都走
同一套续跑流程：链接在第 3 步抓正文，文件在提交时就用政策导入的解析入口读出正文，
二者都落成 `manual` 材料；后者直接成稿并在缺口清单说明。

### 研究任务

研究助理的「研究任务」不经过七步管道，而是按固定模板串起在册技能：

```text
选择模板（公司速览 / 政策匹配 / 竞品线索）+ 参数
  → runtime/research.py 逐步执行：技能调用（参数校验、副作用声明不变）→ 汇总成稿
  → 每步输入、输出摘要与用时写入 research_tasks.steps
  → 完成：成稿落盘 output/研究任务_<任务号>.md，可导出 Markdown、手动推送摘要
```

取消在步骤边界生效；续跑保留已完成步骤，只补未完成或失败的。模型不参与选工具与规划，
新建、取消、续跑均落审计。

研究任务可设为每天 / 每周定时执行：`schedules` 的 `kind=research` 存 `{template, args}`，
与页面创建同一套校验入口（`research.normalize`），调度线程触发时以 `source=schedule`
启动新任务。定时任务完成后，若接入中心开启了自动推送且有启用渠道，摘要推送到所有渠道
并写审计（`research_push`，actor=Agent）；页面手动创建的任务不主动推送。导出与手动推送
只对已完成任务开放（`GET /api/research-assistant/tasks/<id>/export`、
`POST /api/research-assistant/tasks/<id>/push`）。

### 定时任务

调度线程随 serve 进程启动，每 20 秒检查一次到期任务（`schedules.next_run_at <= now`）；
触发前先把下次时间推进，避免某次执行异常导致同一时刻反复触发。服务停机错过的时点按宽限处理：

- 宽限内（每天 6 小时 / 每周 24 小时）：只补跑最近一次，`last_run_mode` 记 `catchup`，
  审计 `schedule_catchup`，治理页在最近运行旁标注「补跑」；
- 超过宽限或时间无法解析：不补跑，直接把计划推进到下一次，审计 `schedule_missed`；
- 页面「立即运行」记 `manual`，正常触发记 `scheduled`。

`last_run_mode` 落在 `schedules` 表，旧库启动时自动补列。

### 登录与权限

鉴权在 `api/app.py` 的中间件里统一完成，路由不再各自判断；开启后：

```text
公开接口   /api/auth/login | logout | me、/api/governance/health（探针用）
本人操作   POST /api/auth/avatar、/api/auth/avatar/generate → 已登录（含 viewer）
读操作     GET / HEAD / OPTIONS → viewer
写操作     POST / PUT / DELETE → analyst
管理接口   /api/users*、/api/access/* → admin
```

令牌同时支持 HttpOnly cookie（`mj_session`，SameSite=Lax）与 `Authorization: Bearer`，
会话 12 小时过期；数据库只存令牌的 SHA-256，口令用 PBKDF2-SHA256 加盐摘要。
首次启动无用户时自动建 `admin`（口令取 `MINGJIAN_ADMIN_PASSWORD`，未配置用内置默认值
并写启动日志）。登录用户的展示名由 `core/identity.py` 的 ContextVar 传入，
`store.add_audit` 优先取它，后台线程回退到显式 actor 再回退「业务用户」。
`MINGJIAN_AUTH=0` 关闭鉴权，读 / 写全部放行，适合内网演示。

用户管理只能由管理员在接入中心完成：新增 / 编辑 / 停用 / 删除 / 重置口令；
禁止删除或停用当前登录账号，至少保留一个启用的管理员，重置口令会立即作废该用户全部会话。
数据源级与任务级授权同页配置，落在 `users.scopes`（JSON）：

```text
任务域  company / policy / competitor / metrics / research / governance
        → 对应接口前缀 /api/company、/api/policy-radar、/api/competitor-tracking、
          /api/metric-insight、/api/research-assistant、/api/governance，未授权 403
数据源  announcement（巨潮公告）/ news（资讯检索）/ gov（政府站点）/ industry（工商登记）
        → 采集通道、官网取数、线索发现、工商检索按授权跳过或拒绝
```

`scopes` 缺省或为空串表示两层都不限制（旧账号无感）；管理员恒为全部，不落限制。
非管理员至少保留一项任务权限，避免登录后无页可去；企业洞察与竞品追踪在发起、
创建定时任务和手动触发时校验至少一路公告或资讯，不足直接 403 / 400，不让作业跑到采集步才失败。
数据源范围随作业参数（`runs.params`）
落库，续跑 / 补料 / 定时任务沿用发起时的范围，与当前账号授权取交集、不放大。
研究助理的固定技能步骤不受数据源范围约束。前端 `/api/auth/me` 与 `/api/users` 回传
生效范围，页头导航与路由守卫按任务过滤，用户卡片的「范围」列显示配置概要。

### 公司搜索链路

监测对象、竞品名单与档案补全共用 `/api/company/entity/search`，按以下顺序合并并去重：

```text
输入公司名 / 简称
  → 工商登记   companies 缓存 → 已配置的正式接口（按需消耗额度）
  → 证券主体库 巨潮（仅上市）
  → 本地档案   subjects 自述档案 + 历史运行出现过的名称
  → 资讯线索   东财检索，失败时回退百度资讯首屏
  → 按输入名称建档（兜底，保证搜索框本身是入口）
```

上市主体优先展示；名称互含或 3-gram 高度重合视为同一主体，不重复出候选。
工商接口未配置、超时或报错时，后四路仍照常返回，失败原因写入响应的 `notes`。

## 四、存储模型

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `entities` | 实体解析结果（key / 代码 / 全称 / 行业 / 注册地） | `key` 唯一 |
| `companies` | 工商登记缓存（信用代码 / 法人 / 注册资本 / 经营状态 / 经营范围 / 官网） | `key` 唯一；接口按次计费，查过就留档 |
| `subjects` | 非上市主体自述档案 | `key` 唯一，JSON 全字段 |
| `runs` | 每次运行的状态与统计 | 状态机 queued / running / waiting_input / done / failed / cancelled |
| `documents` | 采集到的原文与正文指纹（公告 / 资讯 / 网页） | 证据等级 full / snippet / title；解析后端与原始响应哈希存 `extra` |
| `facts` | 抽取后的事实 | 必须带 `doc_id`；证据句带原文字符区间（`quote_start` / `quote_end`），分页文件另记 `page_no` |
| `snapshots` | 每次运行的事实全量快照 | 变化比对与竞品复用的基础 |
| `audit` | 只追加的操作留痕 | 不覆盖原值 |
| `run_events` | 步骤与日志事件 | 同运行内 `seq` 单调递增 |
| `checkpoints` | 第 1–4 步检查点 | 主键 `(run_id, step)` |
| `schedules` | 定时任务（企业洞察 / 竞品追踪 / 研究任务） | 由 serve 进程的调度线程触发；`kind=research` 存模板与参数；`last_run_mode` 标注补跑 / 手动 |
| `research_tasks` | 研究任务与逐步留痕 | 模板固定；步骤输出 JSON，支持取消与续跑；`source=schedule` 标记定时来源 |
| `memory` | 跨运行记忆（摘要 + 引用） | 只存摘要，不替代 `facts` |
| `settings` | 运行期配置（模型接入、工商数据源） | 键唯一，值为 JSON 原文 |
| `users` | 登录账号（用户名 / 展示名 / 头像 / 角色 / 任务与数据源范围 / 口令摘要 / 启停） | `username` 唯一；口令只存 PBKDF2 摘要；头像存 data URL，服务端限 300 KB；`scopes` 为空表示不限制 |
| `sessions` | 登录会话 | 只存令牌 SHA-256；`expires_at` 过期后按未登录处理 |
| `watch_targets` | 竞品监控页（URL / 选择器 / 频率 / 关注词 / 启用状态） | 每个竞品最多 20 个；后台按 `next_run_at` 条件领取 |
| `watch_snapshots` | 监控快照（指纹 / 正文摘要 / 差异摘要 / 是否变化） | 只存摘要与指纹，不存整页 |

运行期默认连本地 SQLite，也可通过 `db_url` 切到 PostgreSQL / MySQL，业务代码只写一种
SQL。表结构在 `infra/schema.py` 里定义一份，可渲染成三种方言，生成 `sql/` 下的
初始化脚本；运行期 SQLite 建表语句仍写在 `infra/store.py`，两边由
`python tools/dbinit.py --check` 做强一致校验。方言差异与切换步骤见
[database.md](database.md)。

模型接入配置也存在 `settings` 表（键 `llm`）：页面保存即落库，重启由
`llmcfg.bootstrap()` 读回；`config.json` 的 `llm_*` 与 `MINGJIAN_LLM_*` 只在库里
还没有配置时兜底，页面里「停用」会落库，重启后不会被环境变量顶回。

工商数据源同样存在 `settings`（键 `registry`）：端点、鉴权、结果路径与字段映射
都可配，密钥只落库、不回传前端。检索结果写入 `companies` 表并缓存在进程内 300 秒，
同一关键词不会反复消耗接口额度；未配置时整条链路关闭，不影响原有搜索。检索结果里的
官网随 `companies` 一并缓存，旧库启动时自动补列。

报告推送配置也存在 `settings`（键 `push`）：飞书 / 钉钉 / 企业微信 / Telegram /
通用 Webhook 五类渠道可同时启用，Webhook 地址与密钥只回尾号、编辑留空沿用原值。
自动推送默认关闭；开启后七步管道在落库末尾推送摘要，任一渠道失败只记日志与审计，
不影响运行结果，页面也可对历史报告手动推送。

竞品页面监控的目标与频率落 `watch_targets`，变化摘要落 `watch_snapshots`；后台线程
随服务启停，复用 `settings` 里的数据库租约与 `next_run_at` 条件领取，手动检查同样走
条件领取，首次抓取只建基线不告警，变化未命中关注词时只更新基线。

离线优化不新增数据库表：生效档案、版本归档、评测报告与审计都在
`data/optimizer/`。每次运行开始时读取一次规则与检索词版本，版本号写入
`runs.params` 与检查点，保证历史运行和续跑不被后续上线串味；提示词约束与报告
模板在调用时读取，只影响之后的润色与成稿。

生效档案包含四段：事件规则、检索词、提示词约束与报告模板。候选只能是声明式
增量（规则加词、检索词整表、提示词追加约束、模板覆盖标题/要点条数/局限），
不能执行代码；上线只替换本次候选对应的段，回滚四段一起恢复。检索词用文档级
召回代理指标入门禁，提示词与模板走契约检查与黄金渲染；详见 [optimizer.md](optimizer.md)。

资讯检索词的读取优先级：已上线档案 → `data/optimizer/search_terms.json`
（人工编辑，整份覆盖）→ 内置基线。运行起点固定版本，每路召回条数写入
`runs.stats.search_recall`，逐路失败、无结果与被拒条目都有留痕。

采集过滤同时留痕：每路的候选 / 入围 / 重复 / 不相关条数，以及成功 / 空结果 / 失败
状态与耗时写入 `runs.stats.collect`；失败路不计入召回，全部失败记入运行错误。
被丢弃条目的标题、链接、拒因与检索摘要落在 `output/collect/<run_id>.jsonl`
（摘要截 400 字、带采集主体名，不存抓取到的正文），通过相关性判断的候选
另存 `output/collect/<run_id>-snapshot.jsonl`（按路 / 页 / 接口顺序）；
`optimize collect <run_id>`
可回看，`optimize recall --from-collect` 可生成待复核的召回候选。它只能区分
“召回了但被过滤误杀”与“检索失败”，接口正常却没召回的仍不可见。每路还记录实际来源 `via`：东财失败时回退百度
资讯首屏，`fallback_from` 保留主源失败原因；主源正常空结果不换源。

采集完成后还做一次公告覆盖对照：逐条公告找最相近的资讯，按公告核心词被覆盖的
比例打分，缺口清单写入 `output/collect/<run_id>-gap.jsonl`。公告与媒体资讯不是
同一集合，小公告无人报道很正常，因此覆盖比例只供人工抽样，不设门禁。

同一公司的两次运行可用 `optimize depth <浅> <深>` 对照候选 / 入围 / 文档 / 事实
增量；它只读运行记录、文档与采集快照，不联网。报告先给可比性标记（同一公司、
页数加深、检索词同版本、回溯天数一致、同快照重放可用）；候选运行留有快照时，
按两次页数在同一份输入上重放，得出严格的入选与新增文档增量，重放结果与运行
文档对不上或快照缺失时，降级为非严格对照，也不据此自动改页数或检索词。

文档级召回评测用 `optimize harvest --kind docs` 导出未产出事实的文档，人工标
`expected`（fact / none），`optimize recall` 离线回放并比对漏检与误报。它只覆盖
已入库文档，被拒候选虽有留痕但无正文、不能自动回放，因此不设门禁。

## 五、并发模型

- 多进程可用：`serve --workers N` 或多实例共用一个库；作业事件、状态与断点都在数据库，轮询可以打到任意副本。
- 调度单实例：每次 tick 先抢 `settings` 里的调度租约（60 秒过期，进程退出主动交出），
  到期任务再用 `next_run_at` 条件更新领取；租约交接重叠或两个副本同时读到到期列表，也只触发一次。
- 运行归属：接单进程为运行写 90 秒租约并由心跳线程续约；启动归集与轮询只把无主运行标成失败，
  滚动重启时别的副本在跑的任务不受影响。研究任务同一套租约。
- 取消：内存集合负责本进程，`cancel:<id>` 数据库标记负责跨进程，工作进程在步骤边界读取。
- 已知边界：作业线程不迁移——接单进程崩溃后运行只能人工续跑；SQLite 允许跨进程但写入串行，
  副本数多时建议换 PostgreSQL / MySQL（见 [database.md](database.md) 第七节）。

## 六、新增能力改哪里

| 你要做的事 | 落点 | 注意 |
| --- | --- | --- |
| 加接口 | `api/routes/<领域>.py` + `routes/__init__.py` 登记 | 路由路径唯一、按领域打 tag；默认落在鉴权中间件的读 / 写规则上 |
| 改判定规则 | `services/` | 必须同时加断言到 `tools/selftest_all.py`；分类词表、检索词、提示词与模板候选都走 `optimizer` 的 eval / promote 门禁 |
| 改检索词 | `optimize` 候选，或 `data/optimizer/search_terms.json` | 2—8 路、每路不超过 40 字；整份覆盖，非法回退下一层；逐路召回与被拒条目留痕；上线需过文档级召回门禁 |
| 接新数据源 | `infra/sources/<源>.py` | 只做取数与归一化，不写业务判断；失败要可降级 |
| 换工商接口 | 接入中心「工商数据源」，或 `infra/registry.py` 的 `PRESETS` | 只改请求形态与字段映射；密钥不写进代码与文档 |
| 接推送渠道 | 接入中心「报告推送」，或 `infra/push.py` 的 `TYPES` / `_payload` | 新渠道要同步消息体与响应判定；密钥只落库不回传 |
| 加报告节 | `services/report.py` | 同步 `docs/methodology.md` 与前端渲染 |
| 加页面 | `web/src/features/<域>/` | 路由表登记；视图行数预算只降不升 |
| 加技能 | `services/skills.py` | 参数契约 + 白名单；内部步骤只登记不可执行 |
| 加指标 | `services/metrics.py` | 只允许白名单指标 × 报告期，不开放自由 SQL |

## 七、前端约束

- 请求与类型收敛在 `shared/api`、`shared/types.ts`，页面不直接拼 URL。
- 轮询状态机在 `shared/composables/runPolling.ts`，两个运行页共用。
- localStorage 读写收敛在 `shared/lib/storage.ts`。
- 视图体积棘轮：`selftest_arch.py` 记录每个视图的行数上限，只降不升。
  新功能优先抽 composable 或域内组件（`features/<域>/components/`）。
- 页面不出现说明性文字，规则解释写在文档里。
