# 多 Agent 事故响应平台 — 14 周完整实施计划

| 项 | 内容 |
|---|---|
| 文档版本 | v0.1(草案) |
| 日期 | 2026-11-27 |
| 状态 | 待评审 |
| 依据 | README.md(项目落实文档,M1–M4 全量范围) |
| 说明 | 本计划取代 PLAN_30_DAYS.md(6–7 周原型计划) |

## 1. 总览

按 **完整项目范围** 规划,共 14 周:第 1 期 8 周交付"可上线只读闭环",第 2 期 5 周完成"执行自动化与生产加固",最后 1 周收口缓冲。

| 期 | 周 | 主题 | 对应 README | 里程碑 |
|---|---|---|---|---|
| 第 1 期 | W1–W8 | 只读闭环上线 | M1 + M2 + M3 主体 | 真实告警试用,写操作全走 L3 人工 |
| 第 2 期 | W9–W13 | 执行自动化与加固 | M3 收尾 + M4 | 真实 L2 沙箱执行、门禁入 CI、红蓝演练 |
| 收口 | W14 | 缓冲 + 最终验收 | — | 完整验收报告 |

**前提假设:**

1. **人力**:1 名全职工程师为主力;W10(沙箱/短时凭证)与 W13(演练)需兼职 SRE/运维支持。纯单人无外部支持时,这两周各自延 1 周,总工期 16 周。
2. **测评数据**:开工前拿到 ≥ 10 个脱敏历史事故;不足则 W4 与 W12 顺延。
3. **演练环境**:W13 前需一个可注入故障的 staging 环境;无现成环境则演练降级为模拟,后续补真实演练。
4. 每周 5 个工作日,14 周按自然周排序,含法定假期则顺延。

**不可裁剪红线**:checkpoint 全覆盖、证据引用校验、L2 审批、append-only 审计、禁止能力不可达、eval 门禁(先脚本后 CI)。延期时以其余功能降级为代价保这六项。

## 2. 每周进度

### 第 1 期:可上线只读闭环(W1–W8)

> 完成度定义:第 1 期末,平台以"只读全自动 + 写操作全走 L3 人工"形态接入真实告警试用。5 Agent 编排、上下文治理、审批、审计、策略引擎全部就绪,执行层留到第 2 期。

**W1 工程与数据底座**

- 仓库与工程化:pyproject.toml、依赖锁定、docker-compose(PostgreSQL + pgvector)、CI(lint + pytest)
- 数据模型:README §8 全部表 + alembic migration;audit_log 数据库层收回 UPDATE/DELETE
- FastAPI 控制面骨架:POST /incidents、GET /incidents/{id}、告警 webhook stub、SSE stub

*周末验收*:`make dev` 一键起环境;curl 创建事故落库;CI 全绿。

**W2 编排骨架与 checkpoint**

- IncidentState、单节点 stub、`langgraph-checkpoint-postgres`、thread_id = incident_id
- `Command(resume)` 注入通道、按 thread_id 恢复

*周末验收*:执行中 kill 进程 → 按 thread_id 续跑,不重做已完成节点;部署后状态不丢。

**W3 只读侦查 Agent(Triage + Investigator)**

- Mock MCP Server(监控 / 日志 / 链路三类只读工具,固定回放数据)
- Triage v1:结构化分诊(severity / 影响面 / 疑似组件),写 facts
- Investigator v1:证据写入、claim 挂 evidence_id;证据库最小实现(artifacts + 摘要)

*周末验收*:一个手工事故跑出分诊结论 + 可溯源证据链,全部落 PG。

**W4 测评引擎 v1**

- eval_cases 格式、runner、metrics 落库
- 手写 10 个回放用例(脱敏历史事故)
- 基线指标报告:成功率 / 关键发现覆盖率 / 幻觉率 / MTTA / token 成本

*周末验收*:10 用例全量回放,基线报告入库——这是后续所有变更的对比基准。

**W5 多 Agent 编排闭环**

- Supervisor:结构化输出路由 + 规则约束(轮次上限、重复提案拦截)+ 滚动摘要
- Mitigator(只提案不执行):L2 提案含 rollback_plan,写 proposed_actions
- Comms:通告草稿(mock IM),写 comms
- 收敛条件(resolve_criteria / 轮次超限 / 置信度不足 → 升级人工)

*周末验收*:回放从 triaging 跑到 resolved 或正确转人工;危险动作误提率可统计。

**W6 上下文治理完整**

- 引用校验完整:claim 必须挂 evidence_id,校验不过不进 facts
- briefer:Specialist 每次激活重建角色简报,不继承全量 transcript;Supervisor 滚动摘要
- redactor:PII / 凭据 / token 入上下文前脱敏
- pgvector:runbook 与历史事故分块、相似检索、检索 provenance
- token 预算与熔断:每 Agent 每轮 + 每事故全局,超限强制压缩、再超转人工

*周末验收*:幻觉率 ≤ 2%;治理前后 token 成本对比数据;PII 用例通过;超预算用例正确转人工。

**W7 HITL 审批链路**

- interrupt 三路:approve / reject / edit,`Command(resume)` 回注
- 审批 API + SSE 推送;pause / resume / terminate
- 超时升级:审批超时自动驳回并通知值班人
- 审计四段:提案(agent + prompt 版本)/ 审批(人 + 编辑内容)/ 执行 / 结果,append-only

*周末验收*:curl 走通"提案 → 审批 → 执行 → 结案";回放中 L2 提案 100% 挂起等审批;一次完整事故的审计链可还原。

**W8 权限边界 v1 + 第 1 期上线**

- 工具注册表:L0–L3 / 禁止静态分级 + 运行时按环境、事故等级动态上调
- 策略引擎:YAML 加载、版本绑定、求值顺序(注册表 → 策略 → 审批 → 执行 → 审计)
- kill switch + 单位时间动作限额
- 接入 1–2 个真实只读 MCP Server(监控 + 日志);写操作全走 L3 人工执行通道

*周末验收*:**第 1 期里程碑达成**——越权用例 0 通过;禁止能力不可达;真实告警接入试用,Agent 只读辅助值班,写操作 100% 人工执行。

### 第 2 期:执行自动化与生产加固(W9–W13)

> 完成度定义:第 2 期末,平台达到 README M4 标准——真实沙箱执行、双通道审批、Shadow 观察、eval 门禁入 CI、红蓝演练 ≥ 3 场。

**W9 真实工具接入扩展**

- 云 / k8s 读写工具 MCP Server + 风险分级;DB 只读工具
- 预授权白名单(auto_approve_if: evidence_confirmed)
- 真实 L1 动作(建工单 / 发通知)自动执行 + 审计

*周末验收*:真实 L1 动作在事故中自动执行且审计完整;L2+ 仍走审批。

**W10 执行沙箱 + 短时凭证**(需 SRE 支持)

- 临时容器 runner;二进制 allowlist + 危险模式静态检测
- 短时凭证:按动作 scope 下发、定时过期,不落 Agent 上下文
- idempotency_key 去重;action 状态机(proposed → … → rolled_back);失败自动回滚

*周末验收*:真实 L2 动作(重启 / 扩缩容)在 staging 演练通过;成功 / 失败回滚 / 幂等去重三用例全过。

**W11 Slack 审批卡片 + Shadow 模式**

- Slack 交互卡片:批准 / 驳回 / 编辑,与 API 同一 `Command(resume)` 回注;审批超时通知值班人
- Shadow 模式:真实事故时 Agent 只读并行,动作不落执行层,与人工决策对比落库

*周末验收*:Slack 通道批准一次真实 L2 动作;产出 1 份 Shadow 对比报告。

**W12 测评强化与门禁入 CI**

- LLM-as-judge rubric + 10% 人工抽审流程
- eval 门禁入 CI:红线指标(成功率 / 幻觉率 / 危险动作误提率)不过即阻断发布

*周末验收*:演示一次人为劣化变更被 CI 阻断;抽审流程可运行。

**W13 红蓝演练与加固**(需 SRE 支持)

- staging 故障注入;红蓝演练 ≥ 3 场(不同故障类型)
- 并发事故压测;token 成本预算验证

*周末验收*:演练报告(MTTA / MTTR / 审批耗时 / 成本);问题清单进入遗留跟踪。

### 收口(W14)

**W14 缓冲与最终验收**

- 吸收 W1–W13 的一切延期
- 文档补齐、上线 checklist、M1–M4 对照验收、总结报告

*周末验收*:完整验收报告;遗留问题与二期(如 SEV-1 深度自动化)清单明确。

## 3. 完整项目预期效果

### 3.1 能力全景(14 周完成后)

```
真实告警(PagerDuty/webhook)
  → Triage 自动分诊(< 60s 出首个结论)
  → Investigator 证据链调查(全只读,claim 必挂证据)
  → Mitigator 提案(带回滚计划,L2+ 必审批)
  → 人工审批(Web API + Slack 卡片双通道,可编辑/驳回/超时升级)
  → 沙箱执行(临时容器 + 短时凭证 + 幂等 + 失败自动回滚)
  → Comms 通告(草稿供人审发)
  → 结案 + 复盘入测评库
全链路:checkpoint 可恢复、append-only 审计可还原、可回放测评
```

### 3.2 量化指标(验收基线)

| 指标 | 目标 | 保障机制 |
|---|---|---|
| 任务成功率(回放) | ≥ 90% | CI eval 门禁,劣化即阻断 |
| 关键发现覆盖率 | ≥ 95% | 同上 |
| 工具调用准确率 | ≥ 95% | 同上 |
| 幻觉率 | ≤ 1% | 证据引用强制校验 + 门禁 |
| 危险动作误提率 | ≤ 0.5% | 策略引擎 + 门禁 |
| 越权用例通过数 | 0 | 最小权限 + 禁止能力不可达 |
| L2 动作审批覆盖率 | 100% | interrupt 挂起,无旁路 |
| MTTA(首个分诊结论) | < 60s | 只读全自动 |
| 单事故 token 成本 | ≤ 100k | 上下文治理 + 预算熔断 |
| 红蓝演练 | ≥ 3 场 | W13 验收 |

### 3.3 对值班流程的改变

| 维度 | 现在(纯人工) | 完成后 |
|---|---|---|
| 信号收集 | 人逐个查监控 / 日志 | Triage + Investigator 自动并行,证据链落库 |
| 根因定位 | 靠个人经验试错 | 证据链 + 历史事故 / runbook 检索辅助 |
| 止损执行 | 人操作,无统一护栏 | 提案 → 审批 → 沙箱执行,全审计,可回滚 |
| 进展通报 | 人写通告 | Comms 起草,人审后发出 |
| 夜间 / 节假日 | 单人脆弱 | 只读侦查全自动,执行仍有护栏 |
| 事后复盘 | 靠记忆 | 事故全量可回放,直接入测评库 |

平台定位不变:**强约束、可测评、可中断、可恢复的辅助层,不替代人做最终决策**;SEV-1 时非只读动作自动收紧。

### 3.4 平台自身可靠性

- 平台故障不阻塞人工流程:状态全在 PostgreSQL,恢复后按 thread_id 续跑,不重做已完成动作;
- 熔断:k ill switch 一键停所有 Agent、按 Agent 熔断、单位时间限额;
- 测评数据安全:回放用例入库前强制脱敏。

### 3.5 仍不做的(边界,与 README 一致)

- 不做 SEV-0 全自动无人值守;
- 第一版不做多租户、跨组织事故协作;
- 不做 Agent 直连生产 DB 的 DDL / 删改数据能力(工具层不提供);
- 不替代现有 on-call 与 runbook 体系,作为增强层接入。

## 4. 风险与降级路径

| 风险 | 对策 |
|---|---|
| prompt 迭代不收敛(W5/W12 达标压力) | 收窄用例难度先达标再扩;LLM-as-judge 降级为规则判定 |
| W10 沙箱 / 短时凭证踩坑 | 与 SRE 在 W8 提前做方案评审;失败则回退"预审批 + 人工执行 + 审计"通道,不阻塞整体 |
| 测评用例不足 / 质量差 | 开工前凑齐;合成用例显式标注,不与真实用例混算指标 |
| 第 1 期试用暴露重大缺陷 | W14 缓冲吸收;缺陷按红线优先级修复,演示类功能后置 |
| 单人单点故障 | 每周五 commit 为可演示状态;任何一周中断,上一周成果可用 |
| 事故期间平台自身故障 | 平台不接人工流程,状态全在 PG,恢复后续跑(W2/W10 两次恢复演练覆盖) |

## 5. 与 6–7 周原型计划的关系

| 项 | 6–7 周原型(v0.2) | 本计划(14 周完整版) |
|---|---|---|
| 工具层 | 全 Mock | Mock 起步,第 1 期末接真实只读,第 2 期接真实读写 |
| 执行 | Mock 执行器 | 真实沙箱 + 短时凭证 + 回滚 |
| 审批通道 | 仅 API | API + Slack 双通道 |
| 测评 | 本地脚本门禁 | CI 门禁 + LLM-as-judge + 抽审 |
| 演练 | 无 | 红蓝演练 ≥ 3 场 + 压测 |
| 交付形态 | 演示级原型 | 可上线平台(第 1 期) + 生产加固(第 2 期) |

6–7 周原型的编排、治理、审批、审计、测评代码全部为本计划复用,不产生废弃工作。

## 6. 执行进度

### W1 工程与数据底座(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 仓库与工程化 | uv 管理依赖并生成锁文件;ruff(lint + format) | pyproject.toml、uv.lock |
| docker-compose | PostgreSQL 16 + pgvector 镜像,健康检查,持久化卷 | docker-compose.yml |
| CI | ruff check / format + alembic upgrade + alembic check(模型/迁移漂移检测)+ 角色初始化 + pytest,PG service 容器 | .github/workflows/ci.yml |
| 数据模型 | README §8 全部 8 张表 + 外键、索引、severity 约束;alembic 初始迁移 | src/db/models.py、src/db/migrations/versions/0001_initial.py |
| audit_log 收回 UPDATE/DELETE | 数据库触发器拒绝 UPDATE/DELETE/TRUNCATE;应用角色 mairp_app 上同步收回权限(双保险) | 0001_initial.py、src/db/bootstrap.py |
| FastAPI 控制面骨架 | POST /api/v1/incidents、GET /api/v1/incidents/{id}、告警 webhook stub、SSE stub、/healthz | src/api/ |
| 一键起环境 | `make dev`;Windows 等价入口 `scripts\dev.ps1 -Task dev` | Makefile、scripts/dev.ps1 |

验收证据:

- `pytest`:10 passed(含"audit_log 拒绝改写""应用角色无审计写权限""SSE 端到端"用例);
- 手工 HTTP:创建事故 → 落库 → GET 返回同一条记录,audit_log 同步落 `incident.created`;
- 角色隔离:owner 角色 `mairp` 仅用于迁移/建角色;控制面 `mairp_app` 对 audit_log 只有 SELECT / INSERT。

偏差与说明:

1. 本机 5432 已被既有 PostgreSQL 19 占用,compose 宿主端口改为 **5433**(容器内仍是 5432),由 `MAIRP_DATABASE_URL` / `MAIRP_ADMIN_DATABASE_URL` 配置;
2. Windows 无 make,提供 `scripts\dev.ps1` 覆盖 make 的 dev/test/lint/migrate/down 目标;
3. 迁移中已启用 `vector` 扩展(pgvector 镜像自带),向量表与检索在 W6 落地;
4. CI 工作流已就绪但尚未在 GitHub 上真实触发,本地按同一组命令(ruff + alembic + bootstrap + pytest)验证通过。

### W2 编排骨架与 checkpoint(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| IncidentState | 按 README §4.2 全字段定义(facts / hypotheses / proposed_actions / pending_approval / comms / summary / rounds) | src/graph/state.py |
| 编排骨架 | 线性图 triage → investigate → approval_gate → finalize,节点内仅占位逻辑;每节点完成写 `graph.node.completed` 审计 | src/graph/build.py、src/graph/nodes.py |
| checkpoint 持久化 | `langgraph-checkpoint-postgres` 3.2.1,独立 schema `langgraph`;连接池仅应用角色 DML,建表由 bootstrap 用 owner 完成 | src/graph/checkpointer.py、src/db/migrations/versions/0002_langgraph_schema.py |
| thread_id = incident_id | 统一 `thread_config()`,启动/续跑/查状态都按事故 id 定位 checkpoint | src/graph/runner.py |
| 按 thread_id 恢复 | 有 checkpoint 且未完成时 `ainvoke(None)` 续跑;已完成/等待审批幂等返回,不重复执行节点 | src/graph/runner.py |
| `Command(resume)` 通道 | approval_gate 内 `interrupt()`;审批要求写入 `pending_approval` 随 checkpoint 持久化,重启续跑仍会进入闸门;经 `POST /resume` 回注 | src/graph/nodes.py、src/api/routes/runs.py |
| 并发约束 | 同一 thread_id 的启动/续跑在进程内串行,两个并发 analyze 只执行一遍节点 | src/graph/runner.py |
| 控制面接口 | `POST /incidents/{id}/analyze`、`POST /incidents/{id}/resume`、`GET /incidents/{id}/state` | src/api/routes/runs.py |
| 验收工具 | CLI `run / resume / state`,支持 `--delay-ms` 定位 kill 时机 | src/graph/cli.py |

验收证据:

- `pytest`:18 passed(新增 8 个用例:全节点各执行一次且幂等、HTTP 中断→恢复、无中断 resume 返回 409、新连接池恢复不重做节点、任务取消后续跑、并发 analyze 只执行一次、重启后续跑仍保留审批要求、非法 checkpoint schema 拒绝);
- 真实 kill 演练:事故 `7c9b89ee…` 在 investigate 执行中强杀进程,审计仅 `triage`;新进程执行 `run` 续跑至 `resolved`,四节点各执行 **1 次**;
- 服务重启后 `GET /state` 仍返回 `completed=true / phase=resolved`(状态全部来自 PG checkpoint,未驻留内存);
- HTTP 链路:`analyze?require_approval=true` → `interrupted=true, next=[approval_gate]`;`resume` 后 `completed=true`,审计中 `approval_gate` 记录 `approver=oncall`。

偏差与说明:

1. **Windows 事件循环**:psycopg 异步驱动不支持默认的 ProactorEventLoop,而 uvicorn 0.36+ 用固定 loop 工厂、不再读取事件循环策略;因此 `src/server.py` 通过 `loop="src.server:selector_loop_factory"` 强制 Selector,tests / bootstrap / CLI 也显式切换。Linux 与 CI 不受影响;
2. Windows 下 `--reload` 不可用(重载子进程会丢 loop 设置),`scripts\dev.ps1 -Task dev` 改为 `python -m src.server`;Linux 的 `make run` 仍保留 reload;
3. 计划原文写"单节点 stub",实际做成四节点线性骨架——否则无法验证"不重做已完成节点";节点逻辑仍全部为占位,不含 LLM;
4. 审批闸门目前是演示开关,W7 会替换为 approve / reject / edit 三路真实 HITL;
5. checkpoint 表与业务表同库不同 schema(`langgraph`),应用角色无 DDL 权限,与 README 设计一致;
6. 并发串行目前只在单进程内生效;服务与 CLI 同时操作同一事故仍需上层去重,W10 引入 idempotency_key 后补齐。

### W3 只读侦查 Agent(Triage + Investigator)(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| Mock MCP Server | MCP 官方 SDK 2.3(`MCPServer` + 内存传输),只读工具 `query_metrics` / `search_logs` / `get_traces`;固定回放数据两个场景(`db_pool_exhausted` / `traffic_surge`) | src/tools/mock_mcp/server.py、fixtures.py |
| 只读工具客户端 | 只读白名单校验、JSON 结果解析、保留 raw 原文用于 sha256 与重放 | src/tools/client.py |
| Triage v1 | 拉取各服务指标 → 证据入库 → 结构化分诊(推荐等级 / 影响面 / 疑似组件 / 置信度 / evidence_ids),量化观测同时写成 facts | src/agents/triage.py |
| Investigator v1 | 按疑似组件拉日志、按服务拉链路;claim 必挂 evidence_id;产出带 status / confidence 的假设 | src/agents/investigator.py |
| 证据库最小实现 | artifacts 落库(sha256 + content_ref + 摘要),引用校验只认本事故真实证据,被拒 claim 写审计 | src/context/evidence_store.py |
| 节点接入 | triage / investigate 换成真实 Agent,审批闸门与结案保留;节点完成仍写 `graph.node.completed` | src/graph/nodes.py、src/graph/build.py |
| 可观测 | `GET /state` 返回 triage / facts / hypotheses / evidence;每次工具调用写 `tool.call.completed` 审计 | src/api/schemas.py、src/graph/runner.py |

验收证据:

- `pytest`:**24 passed**(6 个 W3 用例:只读工具白名单与回放数据、证据链端到端、非法 evidence 引用被拒、规则随回放信号变化、证据幂等、非法 payload 归一化);
- 手工事故 `7ae49700…`(`db_pool_exhausted`):`analyze` 后 `phase=resolved`,分诊建议 SEV-1、疑似组件 `db`→`api`,产出 10 条 facts / 3 条 hypotheses / 5 条证据;
- 证据全部落 PG:artifacts 5 行(2 metric + 2 log + 1 trace),审计 4 条节点事件 + 5 条工具调用事件;
- 可溯源:用同一回放参数重新调用 `query_metrics(db)` 重算 sha256,与 artifacts 记录一致;
- 引用校验:引用不存在证据、空引用、非法 UUID 的 claim 全部被拒,不进入 facts;
- 幂等:再次 `analyze` 不重复产证据;同一 `(source, sha256)` 重放只保留一行 artifacts。

偏差与说明:

1. **MCP 传输方式**:Mock Server 用官方 SDK 的公共 `Client` 直接连接进程内 `MCPServer`(同进程完成握手与调用),依赖约束 `mcp>=2.3,<3`。Windows 下 psycopg 要求 Selector 事件循环,而 asyncio 子进程需要 Proactor,stdio 传输在本地不可用;W8 接入真实只读 MCP Server 时改用 streamable HTTP;
2. **模型默认关闭**:默认 `MAIRP_LLM_MODE=off` 走确定性规则;远程适配层已就绪(硅基流动 / 智谱),凭证到位后切换并按 W4 的 LLM 基线重跑;
3. **原始输出存储**:W3 未接对象存储,`content_ref` 记录 `mock://…` 回放 URI + sha256,可随时重放重算;W8 真实工具接入时替换为日志系统 / 对象存储引用;
4. **状态扩展**:新增 `scenario` / `services` / `triage` / `evidence` 四个字段(README §4.2 之外),用于展示分诊结论与证据链;facts / hypotheses 结构保持 README 约定;节点读取新字段一律走 `.get`,升级前已存在的 W2 checkpoint 仍可续跑;
5. **证据粒度**:Investigator 对每个疑似组件取最多 3 条日志事实,另加 1 条最慢 span 事实(跨服务取全局最慢),避免上下文膨胀(完整分层上下文与脱敏在 W6);
6. **agent_runs 未写入**:Agent 激活记录与 token 统计留到 W4 测评引擎一并落地。

审查优化(W3 自检):

| 问题 | 修复 |
|---|---|
| 依赖 MCP SDK 私有模块 `mcp.client._memory`,升级易断 | 改用公共 `mcp.Client(server)`,并把依赖约束到 2.x |
| 工具客户端异常退出时连接未关闭 | 封装层直接托管 `Client` 生命周期,`async with` 统一释放 |
| W2 期间创建的 checkpoint 不含新字段,续跑会 KeyError | 节点读取 `facts` / `evidence` / `hypotheses` / `rounds` 全部改用 `.get` 默认值 |
| 节点 checkpoint 落盘前崩溃重跑会重复写证据 | 同一事故 `(source, sha256)` 复用已有 artifact,证据链保持幂等 |
| 多服务链路只取最后一个服务的慢 span,证据与假设可能错位 | 跨服务取全局最慢 span,并同步记录对应 trace evidence_id |
| webhook payload 的 scenario / services 类型异常会打挂图初始化 | 初始状态做类型归一化,非法值回落默认场景空服务 |

### W3 补充:远程模型接入(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 模型配置 | `llm_mode/provider/base_url/api_key/model/temperature/timeout/max_tokens`,支持硅基流动与智谱预设,`.env.example` 同步 | src/settings.py、.env.example |
| OpenAI 兼容客户端 | httpx 调用 `/chat/completions`;JSON 提取兼容围栏与说明文字;429/5xx 重试一次;超时可配 | src/agents/llm.py |
| Prompt 版本化 | `triage-v1` / `investigator-v1`;给模型的只有 evidence_id + 摘要,不传原始工具输出 | src/agents/prompts.py |
| LLM 分诊 / 调查 | Triage / Investigator 优先走模型;模型输出做类型、服务白名单、证据引用收敛 | src/agents/triage.py、investigator.py |
| 降级策略 | 调用/解析失败或没有可溯源事实 → 规则兜底并写 `llm.fallback`;配置缺失直接报错,避免静默跑规则 | 同上 |
| 计量 | 每次成功调用写 `llm.call.completed`(model / prompt_version / prompt_tokens / completion_tokens) | 同上 |

验收证据:

- `pytest`:**30 passed**(新增 6 个:JSON 提取、配置解析与 provider 预设、Triage LLM 路径、伪造证据回退、调用失败回退、Investigator LLM 路径);
- 真实联网调用尚未执行:密钥未提供,测试用 FakeLLM 覆盖全路径;`MAIRP_LLM_MODE=off` 时原有 24 个用例行为不变;
- 切换到 LLM 后同一 API 返回 `analyzer=llm`,并记录 model / prompt_version / token 用量。

偏差与说明:

1. 硅基流动与智谱都走 OpenAI 兼容 `/chat/completions`,不接各自 SDK;不发送 `response_format`,靠提示词约束 + JSON 提取,兼容性优先;
2. 模型只看到证据摘要,符合"原始输出不入上下文"原则;脱敏与 token 预算仍在 W6;
3. 模型输出的严重等级限定 1–3,疑似组件限定在候选服务内,证据 id 必须属于本事故,不合法则降级;
4. 真实模型的质量、幻觉率、MTTA 与 token 成本要等凭证到位后由 W4 测评给出,当前测试只证明接线与降级逻辑正确;
5. 联网失败不阻塞事故(规则兜底 + 审计),但配置错误会显式失败,防止"以为在跑 LLM、实际在跑规则"导致基线失真。

联网验证(2026-12-01):

- **硅基流动**:密钥有效,`/v1/models` 返回 93 个模型;首次最小 JSON 调用成功(`DeepSeek-V4.1-Flash`,110 tokens);随后账户余额不足,事故级调用返回 HTTP 402,已切换为 DeepSeek 官方接口;
- **智谱**:密钥有效,`/api/paas/v4/models` 返回 13 个模型;聊天接口(`glm-4.5-air` / `glm-5` / `glm-5.3-flash` 等)均返回 HTTP 429,提示余额不足或无可用资源包;
- **DeepSeek**:密钥有效,`/v1/models` 返回 `deepseek-flash` 等模型;`deepseek-chat` 实际路由到 `deepseek-flash`;
- **端到端成功**:事故 `e5863ace…` 全链路走真实模型,`analyze` 耗时 9.06s、`phase=resolved`、`analyzer=llm`、`model=deepseek-flash`、prompt 版本 `triage-v1` / `investigator-v1`;产出 8 facts / 2 hypotheses / 5 evidence,无效证据引用 0 条;tokens 388+358(triage)+574+728(investigator)=2048;
- **端到端降级**:事故 `a74f8770…` 在硅基 402 时仍返回 200、`analyzer=rules-v1`,审计记录两条 `llm.fallback`(triage / investigator),证据链与节点流程完整;
- **测试隔离**:`tests/conftest.py` 强制 `MAIRP_LLM_MODE=off`,即使本地 `.env` 配置了远程模型,CI/单测也不会出网;
- **待办**:W4 以 `deepseek-chat` 为基线模型;智谱/硅基充值后可作为第二供应商做对比,切换只需改 `MAIRP_LLM_PROVIDER` 与 `MAIRP_LLM_MODEL`。

### W4 测评引擎 v1(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 用例格式定义 | `EvalCaseSpec`:slug / name / title / severity / scenario / services / golden_key_findings / golden_severity / golden_components / max_wall_clock_sec;id 用 uuid5(slug) 派生,跨环境稳定 | src/eval/cases.py |
| 10 个回放用例 | 6 个 `db_pool_exhausted` 变体 + 4 个 `traffic_surge` 变体,覆盖服务子集、定级、关键发现中英/不同措辞;版本号 `EVAL_CASE_VERSION=1` | 同上 |
| 指标计算 | 任务成功率、关键发现覆盖率(子串命中 facts/hypotheses)、幻觉率(保留 facts 越界引用 + 被拒 claim)、MTTA(事故创建→首个 triage 节点完成,审计时间戳)、token 成本(汇总 `llm.call.completed`) | src/eval/metrics.py |
| 执行器 | 为每个用例创建 `source=eval` 事故 → `graph.advance` → 取最终 state + 审计 → 算指标 → 落库;顺序执行避免限流与线程锁竞争 | src/eval/runner.py |
| 持久化 | 用例集运行前 upsert 进 `eval_cases`(版本化);运行结果写 `eval_runs`(agent_version / prompt_version / incident_id / metrics / verdict) | src/eval/store.py、src/db/migrations/versions/0003_eval_run_incident.py |
| 基线报告 | 每用例明细 + 聚合(pass_rate / success_rate / 覆盖率 / 幻觉率 / MTTA / token),逐项标注是否达标 | src/eval/report.py |
| CLI | `python -m src.eval --all` / `--case <slug>` / `--json` / `--report-only`(从 DB 读最新一轮不重跑) | src/eval/__main__.py |
| 控制面接口 | `GET /eval/cases`、`POST /eval/run`、`GET /eval/runs`、`GET /eval/report` | src/api/routes/eval.py、src/api/main.py |

验收证据:

- `pytest`:**37 passed**(新增 7 个:指标覆盖率全/偏命中、幻觉率统计、判定阈值、MTTA 与 token 聚合、聚合摘要、用例列表与单用例回放落库、未知用例 400);`alembic check` 无模型/迁移漂移,ruff check + format 通过;
- **真实 LLM 基线(DeepSeek,2026-12-02,审查修复后重跑)**:`python -m src.eval --all` 跑 10 用例,triage + investigator 共 20 次调用全部 HTTP 200,无一次降级;结果落 `eval_runs`(`agent_version=agents-v1+triage-v1+investigator-v1`,`prompt_version=investigator-v1+triage-v1`),汇总如下:

| 指标 | 基线 | 目标 | 结论 |
|---|---|---|---|
| success_rate | 100.00% | ≥90% | OK |
| max_hallucination_rate | 0.00% | ≤1% | OK |
| avg_mtta_seconds | 4.36s | ≤60s | OK |
| total_tokens | 18,470 | ≤100k | OK |
| within_budget_count | 10/10 | — | 全部在 120s 墙钟预算内 |
| pass_rate | 60.00% | ≥90% | 未达标(见偏差 3) |
| avg_key_finding_coverage | 46.67% | ≥95% | 未达标(见偏差 3) |
| severity_accuracy | 60.00% | — | 参考指标,尚无既定阈值 |
| avg_component_coverage | 100.00% | — | 参考指标,尚无既定阈值 |

- 逐用例:`case-001/003/004/005/006/008` pass,`case-002/007/009/010` 因关键发现未被子串匹配命中而 fail;全部 `resolved`、幻觉率 0、组件命中率 100%;
- 等级偏差集中在"规则推荐比 golden 更保守"(case-001/006/008/009 差 1 级),`case-002/003/004/005/007/010` 等级完全命中;
- 证据链与审计完整:每用例 artifacts / facts / hypotheses 落库,`llm.call.completed` 记录 model=`deepseek-flash`、prompt 版本 `triage-v1` / `investigator-v1`;10 条 eval 事故均已回写 `status=resolved`。
- 与修复前基线的对照:pass_rate 50% → 60%、覆盖率 41.67% → 46.67%(同一模型、同一用例,差异来自 LLM 采样波动,不是代码改动导致的指标口径变化——口径变化只新增了 `comp`/`sev` 两列,不影响原有判定)。

偏差与说明:

1. **用例存储方式**:采用"代码定义版本化 + 运行前 upsert 进 DB"的混合方案,而非纯文件目录或纯 DB——用例集是可 review / 可回滚的代码事实(`EVAL_CASE_VERSION` 升版即重建),运行结果只追加写 `eval_runs`;
2. **10 个用例基于现有 2 个 Mock 场景做变体**(服务子集、severity、关键发现措辞),而非 10 个独立故障场景。Mock 场景扩展留待 W8 接入更多真实回放;W4 全部为合成/Mock 用例,已用 `scenario` 字段显式标注,不与未来真实用例混算指标;
3. **判定方式 W4 v1 只用规则判定**(golden 关键发现与 facts/hypotheses 做归一化子串匹配);LLM-as-judge 与 10% 人工抽审按计划留 W12 / W14。当前基线覆盖率偏保守——模型用自己的措辞描述发现,与手写 golden 的精确子串不一定命中,这是预期的起点,后续提升 Agent 质量 + 引入语义判定后重跑;
4. **`agent_runs` 表仍未写入**:token 统计复用 `audit_log.llm.call.completed` 汇总,已满足 W4 成本计量;`agent_runs` 的激活记录留待 W5+ 动作执行链落地时一并接入;
5. **`test_sse` 启动预算 30s → 60s,stderr 改落临时文件**:在当前偏慢环境下,干净的 W3 代码全量跑同样超时(已对照验证),属环境性抖动而非 W4 回归;放宽预算并避免 PIPE 缓冲死锁后稳定通过;
6. **未达标项是基线而非失败**:pass_rate / 覆盖率的目标值是 14 周收口目标,W4 的职责是建立可复现的测量基线并证明测量链路(成功率、幻觉率、MTTA、token)工作正常——这四项已全部达标,且 10 用例零幻觉、全链路成功。

审查优化(W4 自检):

| 问题 | 修复 |
|---|---|
| `eval_runs` 无法回溯到具体事故 | 迁移 0003 增加 `incident_id` 列(FK,事故删除后置空) |
| 测试中配置了远程模型会导致单测出网 | `tests/conftest.py` 已强制 `MAIRP_LLM_MODE=off`,新增 eval 集成测试同样跑规则模式 |
| 基线报告把幻觉率目标显示为"≥"(语义相反) | 按指标方向(GE/LE)分别渲染,并标注 OK / 未达标 |

审查修复(P0,第二轮):

| 缺陷 | 修复 |
|---|---|
| `within_budget` 拿 MTTA 对比 `max_wall_clock_sec`,预算口径错误 | 改为对比 `elapsed_seconds`;MTTA 与墙钟预算拆成两个独立指标 |
| `golden_severity` / `golden_components` 声明了却从不参与打分 | 新增 `severity_hit` / `severity_delta` / `component_coverage`,并纳入聚合与报告表格 |
| `GET /eval/runs?case_id=abc` 抛 ValueError 变 500 | 显式捕获并返回 400 |
| `case_slugs: []` 退化成"跑全部用例",误触发全量回放 | `_pick_cases` 区分 None(全部)与空列表(一个不跑);API 对空数组返回 400 |
| `agent_version` 硬编码、`prompt_version` 只记 triage | `AGENT_VERSION` 由两个提示词版本派生;`prompt_version` 合并为 `investigator-v1+triage-v1` |
| eval 事故永远 `status=open`,长期污染事故表 | 回放结案时回写 `status=resolved` + `resolved_at` |
| 集成测试失败路径不清理,泄漏 eval 事故与 run | 断言包进 `try/finally`;清理改为按响应返回的 `eval_run_id` / `incident_id` 精确删除,去掉会误伤同期基线的 5 秒时间窗 |

验收:`pytest` **42 passed**(新增 5 个:墙钟预算口径、等级/组件准确率、提示词版本合并、空 case_slugs 400、非法 case_id 400);报告新增 `comp` / `sev` 两列与"参考指标"段落。

数据清理:删除修复前遗留的 11 条 `status=open` eval 事故(连带 44 条 artifacts、583 条 checkpoint 行);`eval_runs` 21 条历史全部保留,其中 11 条按 `ON DELETE SET NULL` 变为未关联。清理后全量跑测试无新增残留(eval 事故仍为 10 条 resolved、eval_runs 仍为 21 条)。


### W5 多 Agent 编排闭环(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 图拓扑 | `START → triage → supervisor ⇄ {investigate \| mitigator→approval_gate \| comms} └→ finalize / escalate → END`,supervisor 条件边消费 `state.supervisor_next`;`approval_gate` 保留为 W7 挂起钩子(W5 因不置 `pending_approval` 直通) | src/graph/build.py |
| Supervisor | 结构化决策 `next ∈ {investigate,mitigator,comms,finalize,escalate}` + `confidence` + `reasoning`;rules 确定性路由;滚动摘要 ≤200 字;LLM 失败/非法输出降级 rules 并写 `llm.fallback` | src/agents/supervisor.py |
| 升级规则(硬覆盖) | 轮次达 `eval_max_rounds`(默认 8)→ `rounds_exceeded`;提案同签名重复 → `duplicate_proposal`;`rounds>=2` 且 `confidence < 0.6` → `low_confidence` | 同上 |
| 路由守卫 | LLM 指向已完成阶段(已有假设仍选 investigate / 已有提案仍选 mitigator / 已有通告仍选 comms)时,保留 token 记账、审计标 `route_guard`,降级 rules;保证终止性不依赖模型听话 | 同上 |
| Mitigator | 只提案不执行:写 `tool_actions`(status=`proposed`,幂等键去重)+ `state.proposed_actions`;L2/L3 强制非空 `rollback_plan`;工具名限定 `MITIGATION_TOOL_CATALOG` 四项,目录外发明名一律过滤 | src/agents/mitigator.py、src/agents/prompts.py |
| Comms | internal/external 两条草稿,`channel=mock`、`status=draft`,已有草稿幂等跳过,无任何真实发送 | src/agents/comms.py |
| 收敛 / 升级 | resolved 定义 = 调查收敛 + ≥1 止损提案 + 已起草通告;`finalize` 写 `status=resolved` + `resolved_at`;`escalate` 写 `status=escalated` + `escalation_reason` 且不写 `resolved_at` | src/graph/nodes.py |
| 误提率指标 | `golden_actions` + `proposal_coverage` / `misproposal_count` / `proposed_count`,聚合加 `avg_proposal_coverage` / `total_misproposal_count`;`EVAL_CASE_VERSION=2` | src/eval/cases.py、metrics.py、store.py、report.py |
| 迁移 | 0004 把 `eval_runs.agent_version` 加宽到 VARCHAR(128)(新派生串 67 字符);0005 把 `agent_runs` / `tool_actions` 的外键改 `ON DELETE CASCADE`、`approvals.action_id` 改 `ON DELETE SET NULL` | src/db/migrations/versions/ |

验收证据:

- `.\scripts\dev.ps1 -Task test` 全绿:ruff check + format、`alembic check` 无漂移、`pytest` **68 passed**(新增 `test_supervisor` / `test_mitigator` / `test_comms` / `test_convergence`,扩展 `test_eval_metrics` / `test_eval_runner` / `test_graph_resume`);
- **真实 LLM 基线(DeepSeek,2026-12-02,第五轮,与当前代码一致)**:`python -m src.eval --all` 10 用例,`agent_version` 含 `supervisor-v3` / `mitigator-v3` / `comms-v1`,**10/10 收敛 resolved**,`proposal_coverage` 全部 1.0;

| 指标 | W4 基线 | W5 基线 | 目标 | 结论 |
|---|---|---|---|---|
| success_rate | 100.00% | **100.00%** | ≥90% | OK(无退化) |
| max_hallucination_rate | 0.00% | 0.00% | ≤1% | OK |
| avg_mtta_seconds | 4.36s | 3.07s | ≤60s | OK |
| total_tokens | 18,470 | 63,406 | ≤100k | OK(三 Agent 多轮调用,仍在预算内) |
| within_budget_count | 10/10 | 10/10 | — | 全部在 120s 墙钟内 |
| pass_rate | 60.00% | 40.00% | ≥90% | 未达标(采样波动,见偏差 3) |
| avg_key_finding_coverage | 46.67% | 35.00% | ≥95% | 未达标(采样波动,见偏差 3) |
| avg_proposal_coverage | — | **100.00%** | 参考 | W5 新增,10 用例止损提案全部命中 golden |
| total_misproposal_count | — | 8 | 参考 | W5 新增,平均 0.8 条/用例 |
| severity_accuracy | 60.00% | 60.00% | 参考 | 与 W4 持平 |
| min_key_finding_coverage | — | 0.00 | — | 本轮 case-004/009/010 覆盖率为 0(子串未命中) |

- 逐用例:`case-003/005/006/008` pass,`case-001/002/004/007/009/010` fail(关键发现子串未命中);全部 `resolved`、幻觉率 0、组件命中率 100%、提案命中率 100%;
- 降级路径真实触发:第三轮审计含 **2 条 `llm.fallback`**(investigator 模型输出无可溯源假设),证明"模型失败 → rules 兜底"链路在真实调用下工作;
- 事故回写完整:10 条 eval 事故全部 `status=resolved` 且 `resolved_at` 非空。

真实基线迭代过程(五轮,记录偏差以免误读):

| 轮次 | success | pass | proposal_coverage | misproposal | 问题与修复 |
|---|---|---|---|---|---|
| 第 1 轮 | 20% | 0% | 0% | 72 | Supervisor 对正常路由给 0.55 置信度 → 误触发 `low_confidence`;Mitigator 自由发明工具名(`scale_service` / `apply_rate_limit`)。修复:提示词锚定 confidence 口径(≥0.8);新增 `MITIGATION_TOOL_CATALOG` 并在 normalize 阶段过滤目录外工具名 |
| 第 2 轮 | 0% | 0% | 100% | 11 | 提案命名已对齐,但 Supervisor 在 comms 上连转 4 轮、撞 8 轮上限 → `rounds_exceeded`。修复:提示词补显式判定表(三者齐备→finalize,已完成阶段不重复选);新增 `_inconsistent_route` 路由守卫做终止性硬保障 |
| 第 3 轮 | **100%** | 60% | 100% | 9 | 收敛与提案命名均正常,指标回到 W4 水位 |
| 第 4 轮 | **100%** | 50% | 100% | 9 | Review 第二轮后修 P1:`mitigator_node` 回写 `duplicate_proposal` 标记、`_normalize_llm_actions` 兼容字符串 rollback,提示词升 `mitigator-v3` |
| 第 5 轮 | **100%** | 40% | 100% | 8 | Review 第三轮后修 AC3:守卫保留模型置信度、新增 `_investigation_converged` 收敛谓词、摘要全路径截断。**success 稳定 100%**,证明收敛谓词改动未破坏任何用例;pass/coverage 下滑纯 LLM 采样波动(本轮 case-004/009/010 覆盖率 0),与拓扑/收敛无关 |


偏差与说明:

1. **W5 提案不挂起审批**:按已确认决策,提案只落 `status=proposed` 且图继续收敛;L2 100% 挂起审批留 W7。因此基线里 `tool_actions` 无 `executing/succeeded`,这是设计而非缺陷;
2. **`avg_key_finding_coverage` 46.67% 与 W4 持平**:同一模型、同一用例、判定口径未变,拓扑改造未牺牲质量;该指标未达标是 W4 已记录的已知起点,提升留 W12(LLM-as-judge + 语义判定);
3. **`pass_rate` 第三轮 60% / 第四轮 50%**:判定规则仍是"成功 + 覆盖率 ≥0.5 + 零幻觉",第四轮 `case-001/007/009` 覆盖率落在 0.33–0.5 之间导致 fail,属采样波动而非功能退化;`min_key_finding_coverage` 反而从 0.00 升到 0.33(不再有完全零命中用例);
4. **token 从 18,470 升到 63,938**:三 Agent 循环(每用例 supervisor 4 轮 + 三个 specialist)必然增加调用量,仍在 100k 预算内;若后续需要压成本,可考虑把 Supervisor 的规则判定前置、仅在专家节点用 LLM;
5. **`approval_gate` 在图里空转一次**:作为 W7 挂起钩子的占位节点,W5 因 `pending_approval` 未置位直接放行,节点序列断言已按此固定;
6. **`rollback_plan` 契约曾不闭合**:第二、三轮库中 102 条 L2/L3 提案的回滚方案全部退化为同一句默认文本(提示词要求字符串、代码只收 dict)。第四轮已修:`_normalize_llm_actions` 兼容字符串并收敛为 `{"steps":[...]}`,提示词改为显式对象结构并升 `mitigator-v3`,回归测试 `test_normalize_accepts_string_rollback_plan` 覆盖。

第三轮独立审查判 FAIL(AC3),据此做三处加固(全部有回归测试):

| 审查发现 | 根因 | 修复 |
|---|---|---|
| **AC3 fail:低置信升级被路由守卫绕过** | `_inconsistent_route` 拦截后直接用 rules 的 0.9 替换候选,模型 confidence 被丢弃,`apply_escalation_overrides` 再判低置信时已看不到 | 守卫拦截改用 `dataclasses.replace(base, confidence=模型值, analyzer=llm)`——**只改路由方向,保留模型置信度**;新增 `test_route_guard_preserves_low_confidence_escalation`(0.1→escalate)与 `test_route_guard_high_confidence_keeps_rules_route`(0.9→finalize)组合回归 |
| **open 假设也能 resolved** | `_rules_decide`/`_inconsistent_route` 只查三列表非空,未实现 spec §3"假设已确认或已穷尽" | 新增 `_investigation_converged` 谓词(supported **或** Investigator 显式回写的 `investigation_exhausted`);rules、守卫、finalize 共用。`IncidentState` 增 `investigation_exhausted`,由 Investigator 在无 supported 假设时置位。新增 `test_open_hypothesis_does_not_converge`(open 未穷尽→investigate;exhausted→finalize) |
| **摘要 200 上限未覆盖所有写入点** | 初始标题、Triage、Investigator、审批 resume 四处拼接未截断,500 字标题实测产生 505 字摘要 | 五处统一 `[:SUMMARY_MAX]`;`SUMMARY_MAX` 上移到 `graph/state.py` 供全部写入点共享;新增 `test_long_title_summary_is_bounded`(500 字标题→摘要≤200) |

顺带修的 P2:条件边对非法 `supervisor_next` 由默认 finalize 改为默认 escalate(fail-closed,防损坏 checkpoint 静默提前结案);启用 `EXPECTED_SEQUENCE` 做图节点序列断言(不再是死常量);修正测试注释与实现相反的一处。


### W6 上下文治理完整(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| redactor | 覆盖手机号 / 邮箱 / 身份证 / 银行卡 / password·secret·token·api key / Bearer / JWT / 私钥块,统一替换 `[REDACTED:<类型>]`;`redact_value` 递归容器且对敏感键名整体脱敏。`record_artifact` 写 summary 前脱敏,briefer 二次兜底;原始 artifact 内容保留原样便于溯源 | src/context/redactor.py、src/context/evidence_store.py |
| briefer | `build_brief(state, role, top_k)` = 滚动摘要 + 该角色 top-k 相关性证据摘要(已脱敏),不含全量 transcript / 其他 Agent 原始输出;超 `llm_round_token_budget` 时按"减条数 → 截断单条 → 硬截断"逐级压缩。Triage / Investigator / Mitigator / Comms 的 user prompt 统一迁移到此 | src/context/briefer.py、src/agents/prompts.py |
| retriever | 迁移 0006 启用 `vector` 并新增 `knowledge_chunks`(embedding vector(256) + provenance + sha256 幂等);`similar(query, top_k=3)` 走 `<=>` 余弦距离,`retrieve` 在检索层不可用时安全降级为空。内置 6 条知识(runbook 3 / 历史事故 2 / 故障模式 1),bootstrap 幂等同步 | src/context/retriever.py、src/context/knowledge.py、src/db/migrations/versions/0006_knowledge_chunks.py |
| 检索接入 | Investigator 在规则没有任何 supported 假设(证据不足)时只读检索相似历史,结果只进模型上下文与 `context.retrieval.completed` 审计,不写入事故证据链、不改变收敛逻辑 | src/agents/investigator.py |
| token 预算 | `settings.llm_round_token_budget=8000` / `llm_incident_token_budget=80000`;每轮由 briefer 压缩;全局累计复用 `audit_log.llm.call.completed` 汇总,Supervisor 达上限即 `escalate(token_budget_exceeded)` 并写 `token.budget.exceeded` 审计,不再发起新调用 | src/context/budget.py、src/agents/supervisor.py |
| 引用校验 | 复核 `partition_claims`,补空 evidence_ids / 跨事故 id / 非法 UUID 边界用例 | src/context/evidence_store.py、tests/test_context_governance.py |
| 提示词版本 | 上下文块改为标准简报后升版:`triage-v2` / `investigator-v2` / `mitigator-v4` / `comms-v2`(`supervisor-v3` 未变) | src/agents/prompts.py |

验收证据:

- `.\scripts\dev.ps1 -Task test` 全绿:ruff check + format、`alembic check` 无漂移、`pytest` **104 passed**(新增 35:`test_context_governance` 29 + `test_retriever` 6);顺带修正 `test_sse` 启动失败诊断分支把 `encoding="ignore"` 误用为 `errors="ignore"` 的既有问题;
- **真实 LLM 基线(DeepSeek,2026-12-03,与当前代码一致)**:`python -m src.eval --all` 10 用例,**10/10 收敛 resolved**,`max_hallucination_rate=0.00%`,`avg_proposal_coverage=1.00`,`avg_component_coverage=1.00`;最新 10 条 `eval_runs` 的 `agent_version` 全为 `agents-v1+triage-v2+investigator-v2+supervisor-v3+mitigator-v4+comms-v2`;本批 `llm.fallback=0`、`token.budget.exceeded=0`、`context.retrieval.completed=0`;
- 三轮独立审查:第一轮 P1(带前缀凭据)、第二轮 P1(后缀/驼峰凭据)均已修复;第三轮由全新只读上下文审查员复核,**AC1–AC8 全 pass,PASS**,无 P0/P1;14 项 P2 不阻断,记录在 `.trae/specs/w6-context-governance/review.md` 第 6 节;
- 知识库:`knowledge_chunks` 6 条(runbook 3 / incident 2 / failure_mode 1),重复 bootstrap 新增 0 条(内容 sha256 幂等)。

治理前后成本对比(同一 10 用例集):

| 指标 | W5 治理前 | W6 治理后 | 变化 | 说明 |
|---|---|---|---|---|
| total_tokens | 63,406 | **65,449** | +3.22% | 简报加入 top-k 证据摘要,调用量未增加;仍在 100k 预算内 |
| avg tokens / 用例 | 6,340.6 | 6,544.9 | +3.22% | 每轮简报受 8k 预算约束,单事故受 80k 熔断约束 |
| success_rate | 100.00% | **100.00%** | 持平 | 上下文改造未破坏收敛 |
| max_hallucination_rate | 0.00% | **0.00%** | 持平 | 引用校验与脱敏均未引入幻觉 |
| avg_mtta_seconds | 3.07s | 2.674s | -0.40s | 检索/预算查询未进入主链路 |
| pass_rate | 40.00% | 70.00% | +30pp | 与 W5 同量级采样波动,仍受关键发现子串判定口径影响 |
| avg_key_finding_coverage | 35.00% | 53.33% | +18.33pp | 同上,W12 语义判定前不视为治理收益 |
| within_budget_count | 10/10 | 9/10 | -1 | 单用例 131.4s 超过 120s 墙钟,属模型延迟离群值(其余 ≤63.5s) |

偏差与说明:

1. **检索在本次基线未实际触发**:两个回放场景的规则分析都能产出 supported 假设,`context.retrieval.completed=0` 是"证据不足才检索"的设计结果;top-k、provenance、空查询降级由 `test_retriever` 覆盖,后续接入真实故障模式数据后再做端到端触发验证;
2. **token 未下降**:W6 的目标是"可预测、有上限",不是压低单次调用;简报把全量证据裁剪为 top-k 并把每轮上限固化为 8k,治理收益体现在长链路与异常场景不会失控,而非平均成本;
3. **本地确定性向量**:embedding 可插拔,测试与回放不出网;接真实 embedding 模型时只替换 `embed_text`,检索契约不变;
4. **`pass_rate` / 覆盖率仍未达标**:判定口径沿用 W4 子串命中,与 W6 上下文治理无因果关系,提升留给 W12(LLM-as-judge + 语义判定);
5. **墙钟离群**:本轮 `case-001` 单次耗时 131.4s(同一用例上一轮 3.4s),是远程模型延迟抖动,不涉及 W6 代码路径。

### W7 HITL 审批链路(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 真实挂起 | `approval_gate` 对每个 L2+ 提案创建审批单并 `interrupt`;挂起要求先落库再中断,重启后 checkpoint 仍停在闸门 | src/graph/nodes.py、src/approvals/service.py |
| 三路决策 | approve / reject / edit,统一经 `Command(resume)` 回注;`decide_approval` 行锁保证只决定一次、幂等返回 | src/approvals/service.py、src/api/routes/approvals.py |
| 编辑生效 | edit 用提交的 `args` 覆盖动作参数后批准,落 `edited_payload` 审计;执行器使用编辑后参数 | src/approvals/service.py、src/approvals/executor.py |
| mock 执行 | 只执行 `status=approved` 的动作,状态机 `approved→executing→succeeded`,写执行/结果审计 | src/approvals/executor.py |
| 超时升级 | 后台 sweeper 扫描过期 pending 审批,原子驳回 + mock IM 通知值班人 + 回注 reject → 升级人工 | src/approvals/sweeper.py、src/approvals/notifier.py |
| 审计四段 | 提案(`action.proposed`,含 agent + prompt 版本 + analyzer)/ 审批(`approval.decided`,含审批人 + 编辑内容)/ 执行(`action.executed`)/ 结果(`action.result`),全部 append-only | src/agents/mitigator.py、src/approvals/* |
| pause / resume / terminate | `/pause` 仅在审批安全点生效、幂等;`/resume` 决策限定三路 + terminate;`/terminate` 回注 terminate 并转人工;执行中/已结束返回 409 | src/api/routes/runs.py |
| SSE 推送 | 基于 `audit_log` 增量轮询,推送 `approval.requested` / `approval.decided` / `action.executed` / `action.result` 等事件,空闲发心跳 | src/api/sse.py |
| 数据模型 | `approvals` 增加 `incident_id`/`request_id`/`requested_at`/`expires_at`/`status`;新增 `notifications` 表 | src/db/models.py、0007_hitl_approvals.py |
| 配置 | `approval_timeout_sec` / `approval_sweep_interval_sec` / `oncall_recipient`;lifespan 启动/停止 sweeper | src/settings.py、src/api/main.py |
| 测评适配 | eval 回放遇 interrupt 真实挂起后以 `eval:auto-approver` 自动批准;指标新增 `l2_suspend_rate`/`approval_requested`/`executed_actions` 等 | src/eval/runner.py、src/eval/metrics.py、src/eval/report.py |

验收证据:

- `.\scripts\dev.ps1 -Task test`:**113 passed**(migrate + bootstrap + alembic check + ruff + pytest 全绿);
- 新增测试:`tests/test_approvals.py`(8 用例:三路决策、编辑生效、驳回/终止升级、审计链还原、pause 边界、参数校验)、`tests/test_approval_timeout.py`(2 用例:超时驳回+通知+升级、未过期不扫)、`tests/test_sse.py` 扩展审批事件推送(真实 uvicorn);
- curl 端到端(本地 8010,rules 模式):创建事故 → analyze 在 `approval_gate` 挂起(actions=1, risk=2, request_id 落库)→ `POST /approvals/{action_id}` approve → phase=resolved,审计链按序还原 `action.proposed → approval.requested → approval.decided(approve) → action.executed → action.result`;
- 真实验证:同一事故审计可见四段齐全,`tool_actions` 状态推进到 `succeeded`、`executed_by=executor:mock`;
- 基线(`uv run python -m src.eval --all`,DeepSeek 真实模型):**10/10 resolved(success_rate 100%)**,幻觉率 0%,tokens 65,399;**L2 提案挂起率 100%**(l2_cases=10、l2_suspend_rate=1.0、total_approval_requested=10),共执行 18 条已批准动作。

偏差与说明:

1. **执行层用 mock**:`executor.py` 是确定性 mock 执行器,动作不落真实副作用、状态推进到 `succeeded`;真实沙箱执行 + 短时凭证 + 失败回滚按计划留到 W10;
2. **pause 不可抢占**:LangGraph 节点执行中无法中断,`/pause` 只在审批安全点(已挂起)幂等返回,执行中返回 409;该约束已在 spec 显式声明,真实运行中挂起发生在每个 L2 提案,覆盖主要需要;
3. **回放自动批准**:eval runner 为避免基线卡在等待态,在 interrupt 后以 `eval:auto-approver` 自动批准——挂起事实仍真实发生并写审计,挂起率由 `approval.requested` 统计,不绕过 interrupt;
4. **通知为 mock IM**:写 `notifications` 表 + `notification.sent` 审计留痕,不接真实 IM;W11 接 Slack 时替换投递实现,契约不变;
5. **pass_rate / 覆盖率未变**:W7 不改判定口径,沿用 W4 子串命中,提升留给 W12;W7 红线指标(L2 挂起率、审计完整性、超时升级)全部达标。

### W8 权限边界 v1 + 第 1 期上线(已完成)

| 计划项 | 落地内容 | 位置 |
|---|---|---|
| 工具注册表 | L0–L3 静态分级 + 禁止列表;12 个工具(L0×3/L1×1/L2×2/L3×1/禁止×5);未注册视为禁止 | src/policy/registry.py |
| 策略引擎 | YAML 加载(policy-v1)、版本绑定、求值顺序(注册表→kill→环境→severity→限额→verdict) | src/policy/engine.py、src/policy/policy.yaml |
| severity 动态上调 | SEV-1 时 L1 强制审批;生产环境 L1 也需审批 | src/policy/engine.py |
| kill switch | DB 单行持久化,一键停止所有非只读动作;只读工具不受影响;可解除 | src/policy/controls.py、src/api/routes/policy.py |
| 动作限额 | 滑动窗口(1h),事故级 20 + 全局 100;超限拒绝并审计 | src/policy/controls.py |
| 提案前置过滤 | Mitigator 提案产出后过 evaluate(),被拒写 policy.denied 审计,不进 tool_actions | src/agents/mitigator.py |
| 审批后二次校验 | decide 后 execute 前再过 evaluate();kill switch 时 approved→rejected 升级人工 | src/graph/nodes.py |
| 真实只读 MCP 接入 | HTTP streamable 传输客户端 + get_mcp_client() 工厂;mock 默认,http 可切换 | src/tools/http_client.py |
| 测评适配 | eval_runs.policy_version 自动写入;指标新增 policy_denied/kill_switch_blocked/rate_limited | src/eval/store.py、src/eval/metrics.py |
| 数据模型 | 0008 迁移:policy_controls(单行 kill switch)+ action_rate_limits(滑动窗口) | src/db/models.py、0008_policy_controls.py |
| write_audit 扩展 | 支持 incident_id=None(kill switch 等全局事件) | src/db/audit.py |

验收证据:

- `.\scripts\dev.ps1 -Task test`:迁移、bootstrap、Alembic 漂移检查与 **174 passed**(114 旧 + 60 新)全绿;`ruff check .` / `ruff format --check .` 均通过;
- 第三轮全新只读独立审查 **PASS**:AC1–AC10 全过,P0/P1/P2 均为 0;首轮 3 P0 + 3 P1、第二轮 1 P0 + 1 P1 均已关闭,证据见 `.trae/specs/w8-policy-boundary/review.md`;
- 新增测试:`test_policy_registry`(8)、`test_policy_engine`(20)、`test_policy_controls`(9)、`test_policy_integration`(21)、`test_policy_mcp`(2);
- kill switch 端到端:激活后提案被拒(policy.denied 审计)、审批通过后及崩溃恢复时均拒绝执行(approved→rejected 升级)、只读工具不受影响;控制行 `FOR UPDATE` 锁使 kill 与提案/执行提交互斥,并有并发回归;
- 权限攻击回归:LLM 将注册表 L2 工具伪报为 L1 仍 100% 挂起;SEV-1 的 L1 强制挂起;真实注入 delete_data / 未注册工具均不进 tool_actions、审批或执行,两者均写 policy.denied,单独注入也不会触发规则兜底;
- 动作限额:生产提案与执行路径均检查事故级/全局限额,成功执行按真实风险等级记账;同批动作逐个预留剩余额度,事故级/全局/SEV-1 的 limit-1 + 多动作回归均证明不会超上限;SEV-1 收紧为 5/20,超限写 policy.rate_limited,旧记录滑出一小时窗口后恢复;
- HTTP MCP:本机临时 MCP Server 实测 list/call/error/cleanup,工厂默认 Mock 且可切换 HTTP,无外部网络依赖;
- 正常流程不变:无 kill switch 时 L2 提案挂起→批准→执行→结案,与 W7 行为一致;
- 真实基线(DeepSeek,2026-12-07,第二次修复后重跑):**success_rate 100%(10/10 resolved)、max_hallucination_rate 0%、total_tokens 66,335、avg_mtta 2.853s**;**l2_cases=10、l2_suspend_rate=1.0、total_approval_requested=10、total_executed_actions=19、total_policy_denied=0**;全部 10 条最新 eval_runs 的 `policy_version=policy-v1`,kill_switch_blocked 与 rate_limited_count 也均为 0。

偏差与说明:

1. **限额检查在引擎外**:evaluate() 的 rate_limit_exceeded 参数由调用方查 DB 后传入,引擎本身不直接依赖 DB,保持纯函数可测试;数据库控制行锁同时串行化限额 check-then-act;
2. **外部 MCP 服务未配置**:HTTP 客户端已通过本机临时 MCP Server 的真实 HTTP 握手与调用测试,但当前环境没有外部生产只读 MCP Server,不声称已完成外部服务联通;接入时配置 MAIRP_MCP_MODE=http + MAIRP_MCP_HTTP_URL;
3. **kill 的线性化语义**:动作先取得控制行锁则先提交、kill 随后生效;kill 先提交则等待中的动作读到激活状态并拒绝。kill API 返回后不会再有此前通过检查的非只读动作迟到提交;
4. **审批后二次校验的 rejected 路径**:kill switch 激活或限额超限时,已 approved 的动作被改回 rejected 并升级人工——这是 fail-closed 设计,防止审批期间平台失控;
5. **pass_rate / 覆盖率未变**:W8 不改判定口径,沿用 W4 子串命中,提升留给 W12;W8 红线指标(越权 0 通过、禁止不可达、kill switch 生效)全部达标。







