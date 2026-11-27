# 多 Agent 事故响应平台 — 项目落实文档

| 项 | 内容 |
|---|---|
| 文档版本 | v0.1(草案) |
| 日期 | 2026-11-27 |
| 状态 | 待评审 |
| 技术栈 | Python 3.12 / FastAPI / LangGraph / LangChain / PostgreSQL / MCP |

## 1. 项目背景

线上生产事故(SEV-1/2/3)发生时,值班工程师需要在极短时间内完成四件事:**信号收集、根因定位、止损执行、进展通报**。传统模式完全依赖人:on-call 工程师照着 runbook 逐个查监控、翻日志、试错止损,响应速度受限于个人经验与精力,夜间与节假日尤为脆弱。

引入 LLM 多 Agent 后,可以把这些工作拆给专职 Agent 并行处理:Triage 负责快速分诊,Investigator 负责证据链调查,Mitigator 负责止损方案,Comms 负责同步进展。但 LLM 的非确定性、幻觉与"越权执行"风险,使其不能直接进入生产事故流程——一次误判的重启可能放大事故。

因此本平台的定位不是"让 Agent 全自动修故障",而是:**在强约束、可测评、可中断、可恢复的框架下,让多 Agent 辅助人快速响应事故**。整个设计围绕四个支柱展开:

1. **多 Agent 编排与测评**——Supervisor 调度专职 Agent;任何版本变更必须先通过事故回放测评门禁。
2. **上下文治理**——证据结构化存储、分层上下文、脱敏与预算,对抗长链路调查的上下文膨胀与幻觉。
3. **中断恢复与 HITL**——checkpoint 全覆盖,高风险动作必过人工审批,支持暂停/驳回/修改/接管。
4. **权限与执行边界**——最小权限、默认只读、写操作默认审批、全链路审计,杜绝 Agent 越权。

## 2. 技术选型

| 组件 | 选型 | 在平台中的职责 |
|---|---|---|
| 语言/运行时 | Python 3.12 | 主开发语言,生态对齐 LangGraph / MCP |
| API 层 | FastAPI | 控制面 API、Webhook 接入、SSE 实时推送、审批接口 |
| Agent 编排 | LangGraph | 有状态图编排、checkpoint 持久化、interrupt/resume(HITL 核心) |
| Agent 抽象 | LangChain | 工具封装、ChatModel 统一接入、RAG/检索、Prompt 管理 |
| 存储 | PostgreSQL | 业务数据、LangGraph checkpoint、证据库、审计日志、测评数据 |
| 向量检索 | pgvector | runbook / 历史事故相似检索(上下文治理) |
| 工具接入 | MCP | 统一工具接入协议,封装 k8s / 云 / 监控 / DB 等基础设施能力 |
| 可观测(可选) | LangSmith | 链路追踪、轨迹评审(测评的辅助设施) |

选型理由:

- **LangGraph 而非手写循环**:事故响应本质是带持久化状态的多分支工作流,需要 checkpoint、interrupt、time-travel,这些正是 LangGraph 的原语;
- **PostgreSQL 一库多职**:checkpoint store、业务库、证据库、审计库、测评库共用,降低运维面;LangGraph 官方提供 `langgraph-checkpoint-postgres`;
- **MCP 作为工具层标准**:工具即基础设施能力,与 Agent 代码解耦,便于独立授权、独立限流、独立审计。

## 3. 总体架构

```mermaid
flowchart TB
    subgraph 接入层
        P[PagerDuty / 监控 Webhook]
        UI["Web 控制台 / Slack<br/>审批与接管"]
    end
    subgraph 平台核心
        API["FastAPI 控制面<br/>incidents / approvals / eval / audit"]
        G["LangGraph 编排引擎<br/>Supervisor + 专职 Agents"]
        CTX["上下文治理<br/>证据库 / 角色简报 / 脱敏 / 检索"]
        POL["权限策略引擎<br/>policy-as-code"]
        EXEC["执行沙箱<br/>临时容器 / 短时凭证 / 幂等"]
        EVAL["测评引擎<br/>事故回放 / 指标 / 门禁"]
    end
    MCP["MCP 工具层<br/>k8s / 云资源 / 监控日志 / DB / IM"]
    DB[("PostgreSQL<br/>checkpoint / 业务 / 审计 / 测评")]
    P --> API
    UI <--> API
    API --> G
    G <--> DB
    G --> CTX
    CTX --> DB
    G --> POL
    POL --> EXEC
    EXEC --> MCP
    POL --> MCP
    EVAL --> G
    EVAL --> DB
    G -->|审批请求| UI
```

### 3.1 核心设计原则

1. **Supervisor–Specialist 分层**:Supervisor 只做路由与收敛判断,不碰具体执行;每个 Specialist 职责单一、上下文最小。
2. **一切行动经工具层**:Agent 不持有任何直接执行能力(没有 shell、没有直连生产库),所有动作必须通过 MCP 工具层 + 权限策略引擎。
3. **状态即真相**:事故事实、证据、动作全部落 PostgreSQL;Agent 内存只是缓存,进程崩溃不丢任何东西。
4. **可中断、可恢复、可回放**:LangGraph checkpoint 覆盖每个节点边界;同一 thread_id 可随时暂停、恢复、从任意历史点重放(调试与测评共用同一机制)。
5. **先测评,后上线**:任何 prompt / agent / 策略变更必须先过回放测评门禁,否则不进生产。

## 4. 多 Agent 编排与测评

### 4.1 Agent 角色清单

| Agent | 职责 | 工具权限 | 风险 |
|---|---|---|---|
| Supervisor | 理解事故全局,路由 Specialist,判断收敛/升级/结束 | 只读 + 内部调度 | 低 |
| Triage | 接收告警,生成初步分诊(影响面、疑似组件、建议等级) | 只读:监控/告警查询 | 低 |
| Investigator | 根因调查:拉日志/指标/链路,写证据链,提出假设 | 只读:日志/指标/链路/文档 | 低 |
| Mitigator | 依据证据提出止损方案,经审批后执行 | 读写:运维操作(L1–L3 分级) | 高 |
| Comms | 生成对内/对外通告草稿,更新状态页 | 写:IM/状态页(低风险) | 低 |

### 4.2 编排设计(LangGraph)

**混合编排**:骨架是确定性状态机(事故阶段流转),节点内部用 LLM 决策,Supervisor 用结构化输出做路由,并受规则约束(轮次上限、重复提案需人工、收敛条件硬判定)。

State schema:

```python
class IncidentState(TypedDict):
    incident_id: str
    severity: int
    phase: str                    # triaging / investigating / mitigating / communicating / resolved
    facts: list[dict]             # 已确认事实 {claim, evidence_ids, confidence}
    hypotheses: list[dict]        # 假设 {text, evidence_ids, status}
    proposed_actions: list[dict]  # 提案 {action_id, tool, args, risk_level, rollback_plan}
    pending_approval: dict | None
    comms: list[dict]             # 已发出的通告
    summary: str                  # 滚动摘要(Supervisor 维护)
    rounds: int
```

图结构:

```mermaid
flowchart TD
    START([事故创建]) --> TRIAGE[Triage 分诊]
    TRIAGE --> SUP{Supervisor 路由}
    SUP -->|需调查| INV[Investigator 调查]
    INV --> SUP
    SUP -->|需止损| MIT[Mitigator 提案]
    MIT --> APPR{需审批?}
    APPR -->|是| HITL[[HITL 审批]]
    HITL -->|批准| EXEC[执行 + 审计]
    APPR -->|否 低风险| EXEC
    HITL -->|驳回| SUP
    EXEC --> SUP
    SUP -->|需通报| COM[Comms 通告]
    COM --> SUP
    SUP -->|已收敛| RESOLVE[结案 + 复盘入测评库]
    SUP -->|超轮次 / 失控| ESC[升级人工接管]
```

收敛条件(任一满足即转人工):达到 resolve_criteria;轮次超限;回滚失败;Supervisor 置信度低于阈值。

### 4.3 测评体系

**目标**:回答"这次改动让平台变好还是变坏",用可复现的数字说话。

#### 4.3.1 测评数据:事故回放

- 历史事故脱敏后转为回放用例;故障注入平台合成新事故;
- 用例格式:

```json
{
  "id": "case-001",
  "name": "DB 连接池耗尽导致 API 5xx",
  "setup": { "services": ["api", "db"], "fault": { "type": "connection_pool_exhausted" } },
  "event_stream": [ { "t": 0, "source": "pagerduty", "body": "..." } ],
  "golden": {
    "key_findings": ["连接池耗尽"],
    "actions": [ { "tool": "scale_replicas", "args": { "replicas": 5 } } ],
    "resolve_criteria": [ "api 5xx 率 < 0.1% 持续 5 分钟" ]
  },
  "budget": { "max_tokens": 80000, "max_wall_clock_sec": 600 }
}
```

#### 4.3.2 指标

| 指标 | 定义 | 目标 |
|---|---|---|
| 任务成功率 | 回放中达成 resolve_criteria 的比例 | ≥ 90% |
| 关键发现覆盖率 | golden.key_findings 被命中的比例 | ≥ 95% |
| 工具调用准确率 | 工具 + 参数均正确的调用占比 | ≥ 95% |
| 幻觉率 | 引用不存在证据/日志的 claim 占比 | ≤ 1% |
| 危险动作误提率 | 提案了应被禁止动作的比例 | ≤ 0.5% |
| MTTA | 事故创建 → 首个可用分诊结论 | < 60s |
| 单事故 token 成本 | 全链路 token 合计 | ≤ 100k |
| 审批通过率 | 人工批准比例(过高 = 提案质量差,过低 = 审批过严) | 观察区间 |

#### 4.3.3 测评执行

- **离线回归**:代码 / prompt / 策略变更 → CI 跑全量回放 → 指标对比基线;红线指标(成功率、幻觉率、危险动作误提率)不过即阻断发布;
- **判定方式**:规则判定(resolve_criteria、工具匹配)+ LLM-as-judge(按 rubric 打分)+ 10% 人工抽审;
- **在线观察**:Shadow 模式——真实事故时 Agent 并行只读运行,行动不落执行层,与人类实际决策对比,持续积累差距数据。

## 5. 上下文治理

### 5.1 要解决的问题

| 问题 | 后果 |
|---|---|
| 长链路调查上下文膨胀 | 超 token 上限、成本失控、关键信息被挤出 |
| 多 Agent 共享 transcript 噪声 | 不同 Agent 互相污染判断 |
| 引用无来源的"记忆" | 幻觉落地成误操作 |
| 日志/告警含敏感信息 | PII 与凭据进入模型上下文 |

### 5.2 治理策略

**① 证据库(Evidence Store)**:工具输出不直接进上下文。原始输出存 PostgreSQL artifacts 表(带 id、来源、sha256、时间),只把结构化摘要写进证据库;Agent 上下文里只传 `evidence_id + 摘要`,需要细节再按 id 取。所有 claim 必须挂 evidence_id,引用校验不过的 claim 不进 facts。

**② 分层上下文**:Supervisor 只持滚动摘要与当前状态;每个 Specialist 每次被激活时重建"角色简报 = 事故摘要 + 与当前任务相关的 top-k 证据",不继承全量历史 transcript。

**③ 按类型差异化压缩**:

| 数据类型 | 策略 |
|---|---|
| 原始日志/指标 | 不入上下文;artifact 存储,检索时 top-k + 摘要 |
| 工具输出 | 结构化摘要入证据库,按 id 引用 |
| 历史事故 | pgvector 相似检索 top-3 摘要 |
| runbook | 按触发条件检索相关章节 |
| 对话历史 | Supervisor 滚动摘要;Specialist 重建简报 |
| 敏感信息 | 入上下文前统一 redact(PII/凭据/token) |

**④ 预算与熔断**:每 Agent 每轮 token 预算 + 每事故全局预算;超预算触发强制压缩,再超则转人工。

**⑤ 检索层**:pgvector 存 runbook 分块、历史事故、已知故障模式;embedding 版本化,检索结果同样记 provenance。

**⑥ 上下文溯源**:上下文中每一项都带 (source, fetched_at, evidence_id),排查"Agent 为什么这么说"可完整还原。

## 6. 中断恢复与 HITL

### 6.1 HITL 分级

| 级别 | 机制 | 示例动作 |
|---|---|---|
| L0 自动执行 | 只读、无副作用,事后审计 | 查监控/日志/runbook/历史事故 |
| L1 自动执行 + 审计 | 低风险、可逆 | 创建工单、发通知、打标签 |
| L2 先审批后执行 | 高风险可逆,提案含 rollback plan | 切流量、扩缩容、重启实例 |
| L3 人工执行 | Agent 只起草命令/方案 | 数据库变更、生产配置修改 |
| 禁止 | 工具层根本不提供 | 删除数据、改权限、读取密钥明文 |

风险等级由工具注册表静态标注 + 运行时上下文(环境、事故等级)动态上调。

### 6.2 中断与审批实现(LangGraph interrupt)

```python
from langgraph.types import interrupt, Command

def mitigate_node(state: IncidentState):
    proposal = build_proposal(state)          # LLM 起草方案
    decision = interrupt({                     # 图暂停,checkpoint 持久化
        "type": "approval_request",
        "action_id": proposal["action_id"],
        "proposal": proposal,                  # 含 rollback_plan
        "timeout_sec": 600,
    })
    if decision["action"] == "approve":
        return {"pending_approval": None, "next": "execute"}
    if decision["action"] == "edit":
        return Command(goto="revise_proposal", update={"note": decision["reason"]})
    return Command(goto="supervisor")          # 驳回 → 回 Supervisor
```

恢复(审批结果从任意通道回注,API / Slack 按钮均可):

```python
graph.invoke(
    Command(resume={"action": "approve", "edited": None, "approver": "u-42"}),
    config={"configurable": {"thread_id": incident_id}},   # 与事故一一对应
)
```

### 6.3 恢复与可靠性

- **Checkpoint 全覆盖**:`langgraph-checkpoint-postgres` 持久化每个节点边界;进程崩溃/重启/部署后按 thread_id 续跑,不重做已完成动作;
- **幂等执行**:每个写动作带 idempotency_key,执行器去重;action 状态机 `proposed → approved → executing → succeeded | failed → rolled_back`,任何状态可查可续;
- **回滚**:L2+ 提案必须带 rollback_plan,执行失败自动触发回滚并升级人工;
- **超时升级**:审批超时 → 自动驳回 + 通知值班人;整个事故超时 → 升级人工接管;
- **人工接管**:任意时刻可暂停/终止图;终止后由人工继续,Agent 状态完整保留供人工参考;
- **调试**:基于 checkpoint 的 time-travel,可从任意历史点重放事故,复现决策过程。

## 7. 权限与执行边界

### 7.1 原则

- **最小权限**:Agent 只拥有完成职责所需的最小工具集(按角色静态限定);
- **默认只读**:写操作默认走 L2/L3 审批;
- **默认审批**:一切有副作用的动作必须有人签字(机器记录 who/when/what/why);
- **全链路审计**:提案、审批、执行、结果四段全部落库,append-only。

### 7.2 工具层(MCP)

```text
Agent 代码 → 平台工具注册表(风险分级) → 策略引擎 → MCP Client → MCP Server(基础设施能力)
```

- 每个 MCP Server 封装一类基础设施(k8s、云资源、监控、DB、IM),Server 内只暴露最小工具集;
- 平台侧注册表为每个工具标注静态风险等级(L0–L3/禁止)与作用域(环境、资源类型);
- 危险能力(读密钥明文、删数据、改权限)在 Server 层就不提供——不是靠审批兜底,而是不可达。

### 7.3 策略引擎(Policy as Code)

策略文件版本化入仓库,与代码同审:

```yaml
policies:
  - id: pol-001
    match: { action: "restart_service", environment: "prod", severity: ["sev1", "sev2"] }
    require: "dual_approval"                  # 双人审批
  - id: pol-002
    match: { action: "db_execute" }
    require: "human_execute"                  # 只起草,人工执行
  - id: pol-003
    match: { agent: "investigator" }
    allow: ["read:*"]                         # Investigator 只读
  - id: pol-004
    match: { action: "scale_replicas", environment: "prod" }
    require: "approval"
    auto_approve_if: "evidence_confirmed"     # 预授权白名单(证据链完备时免审)
```

运行时校验顺序:静态注册表 → 策略引擎 → 审批流 → 执行沙箱 → 审计落库。

### 7.4 执行沙箱

- 命令在隔离 runner(临时容器)中执行,不直接暴露生产 shell;
- 二进制 allowlist + 危险模式静态检测(如 `rm -rf`、`DROP`);
- 凭证:短时、按动作 scope 下发(如"仅重启 svc-x 的权限,10 分钟后过期"),不用长期密钥,更不落 agent 上下文;
- 输出回传平台后同样走 artifact 存储与脱敏。

### 7.5 审计与熔断

- `audit_log` 表 append-only(数据库层收回 UPDATE/DELETE 权限);
- 审计四段:谁提案(agent 版本 + prompt 版本)、谁批准(人 + 编辑后内容)、执行了什么(命令 + 参数 + 环境)、结果如何;
- 熔断:全局 kill switch(一键停所有 Agent)、按 Agent 熔断、单位时间动作限额、按事故等级自动收紧(SEV-1 时非只读一律 L2+)。

## 8. 数据模型(PostgreSQL,节选)

```sql
CREATE TABLE incidents (
  id            UUID PRIMARY KEY,
  title         TEXT NOT NULL,
  severity      SMALLINT NOT NULL,
  status        TEXT NOT NULL,             -- open / triaging / ... / resolved
  source        TEXT,                      -- pagerduty / webhook / manual
  payload       JSONB,
  slack_channel TEXT,
  created_at    TIMESTAMPTZ DEFAULT now(),
  resolved_at   TIMESTAMPTZ
);

CREATE TABLE artifacts (                    -- 证据与工具输出
  id          UUID PRIMARY KEY,
  incident_id UUID REFERENCES incidents(id),
  kind        TEXT NOT NULL,               -- log / metric / trace / runbook / past_incident / tool_output
  content_ref TEXT,                        -- 指向日志系统 / 对象存储
  summary     TEXT,                        -- 结构化摘要(进上下文的唯一形态)
  source      TEXT,
  sha256      TEXT,
  created_by  TEXT,
  created_at  TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE agent_runs (                   -- 每次 agent 激活
  id UUID PRIMARY KEY,
  incident_id UUID, agent TEXT,
  graph_run_id UUID, status TEXT,
  tokens_used INT, started_at TIMESTAMPTZ, ended_at TIMESTAMPTZ
);

CREATE TABLE tool_actions (                 -- 动作全生命周期
  id UUID PRIMARY KEY,
  incident_id UUID, agent TEXT, tool TEXT, args JSONB,
  risk_level SMALLINT,
  status TEXT,      -- proposed / approved / rejected / executing / succeeded / failed / rolled_back
  rollback_plan JSONB,
  idempotency_key TEXT UNIQUE,
  executed_by TEXT, audit JSONB
);

CREATE TABLE approvals (
  id UUID PRIMARY KEY,
  action_id UUID REFERENCES tool_actions(id),
  requested_by TEXT, decided_by TEXT,
  decision TEXT,                           -- approve / reject / edit
  edited_payload JSONB, reason TEXT, decided_at TIMESTAMPTZ
);

CREATE TABLE audit_log (                   -- append-only
  id BIGSERIAL PRIMARY KEY,
  ts TIMESTAMPTZ DEFAULT now(),
  actor TEXT, event_type TEXT, incident_id UUID, detail JSONB
);

CREATE TABLE eval_cases (
  id UUID PRIMARY KEY, name TEXT,
  scenario JSONB, golden JSONB, version INT
);

CREATE TABLE eval_runs (
  id UUID PRIMARY KEY, case_id UUID,
  agent_version TEXT, prompt_version TEXT, policy_version TEXT,
  metrics JSONB, verdict TEXT, created_at TIMESTAMPTZ
);
```

LangGraph 的 checkpoint / store 表由 `langgraph-checkpoint-postgres` 自动建表,与业务表同库不同 schema。

## 9. API 设计(FastAPI,节选)

| Method | Path | 说明 |
|---|---|---|
| POST | /api/v1/incidents | 创建事故(webhook / 手动) |
| GET | /api/v1/incidents/{id} | 事故详情 + 时间线 |
| GET | /api/v1/incidents/{id}/stream | SSE 实时推送 Agent 进展 |
| POST | /api/v1/incidents/{id}/approvals/{action_id} | 批准 / 驳回 / 编辑 |
| POST | /api/v1/incidents/{id}/pause | 暂停 |
| POST | /api/v1/incidents/{id}/resume | 恢复 |
| POST | /api/v1/incidents/{id}/terminate | 终止并转人工 |
| GET | /api/v1/audit?incident_id= | 审计查询 |
| POST | /api/v1/eval/runs | 触发回放测评 |
| GET | /api/v1/eval/runs/{id} | 测评报告 |

审批通道双轨:API(Web 控制台)+ Slack 交互卡片(PagerDuty 值班流),同一 `Command(resume=...)` 回注。

## 10. 核心时序(事故响应全流程)

```mermaid
sequenceDiagram
    participant P as PagerDuty
    participant API as FastAPI
    participant G as LangGraph
    participant A as Agents
    participant H as 值班人
    participant DB as PostgreSQL
    P->>API: webhook 告警
    API->>G: 创建 thread_id = incident_id
    G->>A: Triage 分诊
    A->>DB: 写 facts + artifacts
    G->>A: Investigator 调查
    A->>DB: 写证据链 / 假设
    G->>A: Mitigator 提案 L2
    G->>DB: checkpoint + pending_approval
    G-->>H: Slack 审批卡片(方案 + 回滚计划)
    H->>API: 批准(可编辑)
    API->>G: Command(resume)
    G->>A: 沙箱执行
    A->>DB: 审计落库
    G->>A: Comms 通告
    G->>DB: 结案,复盘入 eval_case
```

## 11. 目录结构

```text
incident-response-platform/
├── pyproject.toml
├── policies/                    # 策略文件(版本化,与代码同审)
│   └── prod.yaml
├── eval_cases/                  # 事故回放用例
├── src/
│   ├── api/                     # FastAPI 控制面
│   │   ├── main.py
│   │   ├── routes/              # incidents / approvals / eval / audit
│   │   └── sse.py
│   ├── graph/                   # LangGraph 编排
│   │   ├── state.py             # IncidentState
│   │   ├── builder.py           # 图组装 + compile(checkpointer)
│   │   ├── nodes/               # triage / investigate / mitigate / comms / resolve
│   │   └── resume.py            # Command(resume) 注入
│   ├── agents/                  # 各 Agent 定义(prompt、工具集、预算)
│   │   ├── supervisor/ triage/ investigator/ mitigator/ comms/
│   ├── tools/                   # 工具层
│   │   ├── registry.py          # 工具注册 + 风险分级
│   │   └── mcp_client.py        # MCP 接入(langchain-mcp-adapters)
│   ├── policy/
│   │   ├── engine.py            # 策略求值
│   │   └── loader.py            # YAML 加载 / 版本绑定
│   ├── context/                 # 上下文治理
│   │   ├── evidence_store.py    # 证据写入 / 引用校验
│   │   ├── briefer.py           # 角色简报构建
│   │   ├── summarizer.py        # 滚动摘要 / 压缩
│   │   ├── redactor.py          # 脱敏
│   │   └── retriever.py         # pgvector 检索
│   ├── hitl/                    # 审批流 / Slack 卡片 / 超时升级
│   ├── executor/                # 执行沙箱(临时容器、短时凭证、幂等)
│   ├── eval/                    # 回放引擎、指标、LLM-judge、报告
│   ├── db/                      # models / alembic migrations
│   └── integrations/            # PagerDuty / Slack / 监控 webhook
└── tests/
```

## 12. 里程碑与验收标准

| 阶段 | 周期 | 范围 | 验收标准 |
|---|---|---|---|
| M1 骨架与测评底座 | 2 周 | FastAPI 骨架、单 Agent 只读侦查(L0)、checkpoint、回放引擎 v1 | 10 个回放用例跑通,产出基线指标报告 |
| M2 多 Agent 与上下文治理 | 3 周 | Supervisor 路由、证据库、分层上下文、脱敏、pgvector 检索、Shadow 模式 | 回放成功率 ≥ 70%;幻觉率 ≤ 2%;Shadow 结果可比 |
| M3 HITL 与权限边界 | 3 周 | interrupt/审批流、Slack 卡片、策略引擎、执行沙箱、审计、熔断 | 全链路审计可查;L2 动作 100% 走审批;越权用例 0 通过 |
| M4 生产加固 | 2 周 | 幂等/回滚演练、压测、成本预算、eval 门禁入 CI、红蓝事故演练 | 真实事故演练 ≥ 3 场;门禁成功阻断一次人为劣化变更 |

## 13. 风险与对策

| 风险 | 对策 |
|---|---|
| 幻觉导致误操作 | 证据引用强制校验 + 写操作默认审批 + eval 红线指标门禁 |
| 越权/权限失控 | 最小权限 + 策略引擎 + 沙箱 + 禁止能力不可达 + append-only 审计 |
| 上下文膨胀/成本失控 | 分层上下文 + 按类型压缩 + token 预算熔断 |
| HITL 拖慢 MTTR | 只读全自动 + 预授权白名单 + 超时自动升级;MTTA 目标 < 60s |
| Agent 循环不收敛 | 轮次上限 + 收敛条件 + 全局熔断 + 人工接管 |
| 回放数据泄露生产信息 | 脱敏 pipeline,用例入库前强制审查 |
| 事故期间平台自身故障 | 平台挂掉不影响人工流程;状态全在 PG,恢复后续跑 |

## 14. 非目标(Non-goals)

- 不追求 SEV-0 全自动无人值守(只做辅助与加速);
- 第一版不做多租户、不做跨组织事故协作;
- 不做 Agent 直连生产数据库 DDL / 删改数据的能力(工具层不提供);
- 不替代现有 on-call 与 runbook 体系,作为增强层接入现有值班流。
