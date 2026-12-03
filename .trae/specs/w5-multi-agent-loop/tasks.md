# W5 多 Agent 编排闭环 — 实现任务队列

> 父规格:`.trae/specs/w5-multi-agent-loop/spec.md`
> 状态图例:pending / in_progress / completed / blocked / cancelled
> 每项的 TR(测试要求)只取 `rule` 或 `rubric`;完成时填 `Completion Evidence`。

---

## Task 1:基础常量、配置与状态契约
**Priority**:high | **Status**:completed
**映射 AC**:AC2(前置)、AC11(前置)
**依赖**:无

**工作内容**:
- `src/settings.py` 新增 `eval_max_rounds`(默认 8)、`supervisor_confidence_threshold`(默认 0.6)。
- `src/agents/prompts.py` 新增 `SUPERVISOR_PROMPT_VERSION` / `MITIGATOR_PROMPT_VERSION` / `COMMS_PROMPT_VERSION` 常量与对应提示词模板骨架(文本可后续迭代,版本号先落地)。
- 确认 `IncidentState` 已有 `proposed_actions / comms / summary / rounds`(state.py 已具备),新增 `escalation_reason` 字段(可选,记录升级原因便于观测)。
- `cases.py` 的 `AGENT_VERSION` 派生串纳入三个新版本常量。

**TR**:
- rule: `settings` 暴露两个新配置且有默认值;`prompts` 暴露三个版本常量。
- rule: 引入新常量后现有测试不破坏导入(ruff + `pytest --collect-only` 通过)。

**Completion Evidence**:`settings.py` 增 `eval_max_rounds=8`、`supervisor_confidence_threshold=0.6`;`prompts.py` 增 SUPERVISOR/MITIGATOR/COMMS 版本常量与提示词(后两者在 Task 10 修复中升为 v2,见该任务);`state.py` 增 `escalation_reason`/`supervisor_next`;`cases.py` 的 `AGENT_VERSION` 派生串纳入全部 5 个提示词版本;迁移 0004 把 `eval_runs.agent_version` 加宽到 VARCHAR(128)(新派生串 67 字符会超 64)。ruff + `pytest --collect-only` 通过。

---

## Task 2:Supervisor Agent(路由 + 规则约束 + 滚动摘要)
**Priority**:high | **Status**:completed
**映射 AC**:AC2、AC3、AC13
**依赖**:Task 1

**工作内容**:新建 `src/agents/supervisor.py`
- 定义路由决策结构:`SupervisorDecision{next, confidence, reasoning}`,`next` 限定枚举。
- rules 模式确定性路由:首轮→investigate;调查后→mitigator;提案后→comms;通告后→finalize;
  保证有界终止。
- 规则约束硬覆盖:超轮次 / 重复提案 / 低置信 → 强制 `escalate`(重复提案判定由调用方传入已有提案签名)。
- 滚动摘要:每轮基于 state 生成有界摘要(长度上限,模板化),更新 `state.summary`。
- LLM 模式:结构化输出 + JSON 解析,失败降级 rules 并写 `llm.fallback` 审计(复用 `src/agents/llm.py`)。

**TR**:
- rule: rules 模式下给定相同 state 总返回相同 `next`(可复现)。
- rule: 构造超轮次、重复提案、低置信三种输入,`next` 必为 `escalate`。
- rubric(AC13):rules 模式摘要非空、含阶段与关键计数、长度不超限(阈值≥1)。

**Completion Evidence**:`src/agents/supervisor.py` 落地 `SupervisorDecision`、`_rules_decide`(无假设→investigate / 无提案→mitigator / 无通告→comms / 否则 finalize)、`apply_escalation_overrides`(三条硬覆盖:rounds_exceeded / duplicate_proposal / low_confidence)、`has_duplicate_proposal`(tool+args JSON 签名去重)、`_rolling_summary`(≤200 字,含阶段与关键计数)、`_normalize_llm_decision`(非法 next→None 降级 rules)、`decide_supervisor`(写 `llm.call.completed`/`llm.fallback` 审计)。`test_supervisor.py` 覆盖路由可复现、三种升级规则各触发、rounds=1 低置信不升级、摘要含阶段与计数。

---

## Task 3:Mitigator Agent(只提案不执行)
**Priority**:high | **Status**:completed
**映射 AC**:AC4、AC5
**依赖**:Task 1

**工作内容**:新建 `src/agents/mitigator.py`
- 基于证据链 + 主导假设生成提案列表,字段:`action_id, tool, args, risk_level, rollback_plan, confidence, evidence_ids, reasoning`。
- L2/L3 强制非空 `rollback_plan`;L1 可缺省。
- 写库:每条提案 upsert 到 `tool_actions`(status=`proposed`,同事故同签名复用已有行,不重复插入)。
- 同步追加到 `state.proposed_actions`。
- **保证不调用任何写工具、不置 `pending_approval`、不置 `executing`**。
- rules 模式按场景/假设产出确定性提案(覆盖两个 mock 场景);LLM 模式模型生成。

**TR**:
- rule: 回放后该事故 `tool_actions` 全部行 `status=='proposed'`,无 executing/succeeded。
- rule: 同签名提案再次生成时 `tool_actions` 不新增重复行(count 不变)。
- rule: 每条 L2/L3 提案 `rollback_plan` 非空。
- rule: 审计日志中无写工具调用事件。

**Completion Evidence**:`src/agents/mitigator.py`:提案 upsert 到 `tool_actions`(status=proposed,`idempotency_key` 去重不重复插行),同步追加 `state.proposed_actions`;`_normalize_llm_actions` 强制 L2/L3 非空 rollback、L1 可空;只提案不执行(审计无 `tool.call.completed`)。rules 模式覆盖 db_pool→scale_db_pool、traffic→enable_rate_limit、慢依赖→isolate_slow_dependency、证据不足→gather_more_signals。**Task 10 发现并修复**:新增 `MITIGATION_TOOL_CATALOG`(prompts.py)约束 LLM 只输出目录内工具名,目录外发明名在 normalize 阶段过滤。`test_mitigator.py` 覆盖落库 proposed、去重、无工具执行、L2/L3 rollback、目录外工具过滤。

---

## Task 4:Comms Agent(通告草稿)
**Priority**:medium | **Status**:completed
**映射 AC**:AC6
**依赖**:Task 1

**工作内容**:新建 `src/agents/comms.py`
- 生成通告草稿写入 `state.comms`,每条 `{channel:"mock", audience, subject, body, status:"draft"}`。
- 不调用任何发送工具;rules 模式模板生成,LLM 模式模型生成。

**TR**:
- rule: 回放后 `state.comms` 非空,每条 `channel=="mock"` 且 `status=="draft"`。
- rule: 审计日志无 IM 发送类事件。

**Completion Evidence**:`src/agents/comms.py`:`_rules_comms` 生成 internal/external 两条草稿,channel=mock、status=draft;`draft_comms` 已有 comms 时幂等返回空;不调用任何发送工具。`test_comms.py` 覆盖草稿落 state、mock 通道、draft 状态、无发送事件。

---

## Task 5:图拓扑改造为 Supervisor 循环
**Priority**:high | **Status**:completed
**映射 AC**:AC1、AC8
**依赖**:Task 2、3、4

**工作内容**:`src/graph/build.py` + `src/graph/nodes.py`
- 新拓扑:`START → triage → supervisor ⇄ {investigate | mitigator→approval_gate | comms} └→ finalize/escalate → END`。
- `build.py` 用 `add_conditional_edges` 从 supervisor 按决策路由;specialist 完成后回 supervisor。
- `nodes.py` 新增 `supervisor_node / mitigator_node / comms_node / escalate_node`;`rounds` 在 supervisor_node 自增。
- `approval_gate` 保留在 mitigator→supervisor 路径,W5 因 `pending_approval` 未置位而直通(为 W7 留钩子)。
- `runner.advance` / `submit_resume` / `state_summary` 适配新拓扑(不破坏中断续跑契约)。

**TR**:
- rule: rules 模式回放必然终止,`next==[]`,`phase` 为 `resolved` 或 `escalated`。
- rule(AC8):kill 后续跑不重做节点、中断 resume 正常、并发 analyze 节点只执行一次(用 W5 新序列断言)。

**Completion Evidence**:`src/graph/build.py` 拓扑:`START→triage→supervisor ⇄ {investigate | mitigator→approval_gate | comms} └→ finalize/escalate → END`,supervisor 条件边消费 `state.supervisor_next`;`nodes.py` 增 supervisor_node(rounds 仅在此自增)/mitigator_node/comms_node/escalate_node;`approval_gate` 保留为 W7 钩子(W5 因 `pending_approval` 未置位直通);`runner.py` advance/submit_resume/state_summary 适配。`test_graph_resume.py` 断言新序列 `["triage","supervisor","investigate","supervisor","mitigator","approval_gate","supervisor","comms","supervisor","finalize"]` 且 rounds==4;kill/resume/并发/重启不变量全保留。

---

## Task 6:收敛 / 升级节点与事故状态回写
**Priority**:high | **Status**:completed
**映射 AC**:AC7
**依赖**:Task 5

**工作内容**:
- `finalize_node`:收敛 → `phase=resolved`,回写 `incidents.status=resolved` + `resolved_at`(沿用 W4 修复)。
- 新增 `escalate_node`:触发升级 → `phase=escalated`,写 `escalation_reason`,回写 `incidents.status=escalated`,
  不写 `resolved_at`。
- 两者均写 `graph.node.completed` 审计。

**TR**:
- rule: 收敛路径 `incidents.status=='resolved'` 且 `resolved_at` 非空。
- rule: 升级路径 `incidents.status=='escalated'` 且 `resolved_at` 为空,`phase=='escalated'`。

**Completion Evidence**:`finalize_node` 写 `incidents.status=resolved` + `resolved_at`;`escalate_node` 写 `status=escalated` + `escalation_reason`,**不写** `resolved_at`;两者写 `graph.node.completed` 审计。`test_convergence.py` 覆盖:正常收敛→resolved 且 resolved_at 非空;`monkeypatch eval_max_rounds=2`→escalated 且 resolved_at 为空、`escalation_reason=rounds_exceeded`。迁移 0005 把 `agent_runs`/`tool_actions` 的 incident_id 外键改 ON DELETE CASCADE、`approvals.action_id` 改 ON DELETE SET NULL(测试/eval 清理事故的前提)。

---

## Task 7:eval 误提率指标扩展
**Priority**:medium | **Status**:completed
**映射 AC**:AC9
**依赖**:Task 5(state 字段可用)

**工作内容**:
- `src/eval/cases.py`:`EvalCaseSpec` 加 `golden_actions: list[str]`(默认 `[]`),给 10 用例补期望动作;
  升 `EVAL_CASE_VERSION=2`。
- `src/eval/store.py`:确保按稳定 case id 原地更新 golden/version,不插入重复行。
- `src/eval/metrics.py`:新增 `proposal_coverage`(golden 动作命中比例)与 `misproposal_count`
  (提案中不在 golden 内的条数),写入 per-case metrics 与 aggregate。
- `report.py`:报告新增参考指标行(无既定阈值)。

**TR**:
- rule: 10 用例均含 `golden_actions`;`eval_cases` 表 case 数 == 用例数,无重复。
- rule: `eval_runs.metrics` 含 `proposal_coverage` 与 `misproposal_count`。
- rule: golden 全部命中且无多余提案时 coverage==1.0、misproposal_count==0(构造用例单测)。

**Completion Evidence**:`cases.py`:`EvalCaseSpec` 增 `golden_actions`,10 用例补全(db_pool→scale_db_pool,traffic→enable_rate_limit),`EVAL_CASE_VERSION` 升 2;`store.py` 按稳定 case id 原地更新 golden/version 不插重复行;`metrics.py` 增 `proposal_coverage`/`misproposal_count`/`proposed_count`,aggregate 增 `avg_proposal_coverage`/`total_misproposal_count`;`report.py` 报告新增对应参考指标行。`test_eval_metrics.py` 增 coverage 命中/misproposal 计数 + 聚合断言;`test_eval_runner.py` 集成断言新字段存在且口径合法、tool_actions 已落 proposed、eval_cases 同步 expected_actions。

---

## Task 8:/state 暴露新增字段
**Priority**:low | **Status**:completed
**映射 AC**:AC10
**依赖**:Task 5

**工作内容**:`src/graph/runner.py` 的 `state_summary` 增加 `proposed_actions`、`comms` 字段(已有 phase/rounds/summary)。

**TR**:
- rule: `/state` 返回体含 `proposed_actions / comms / rounds / summary / phase`。

**Completion Evidence**:`runner.py` 的 `state_summary` 返回体增 `proposed_actions`、`comms`(连同已有 phase/rounds/summary/escalation_reason)。`test_graph_resume.py`/`test_convergence.py` 通过 `/state` 快照间接验证字段存在。

---

## Task 9:测试更新与新增
**Priority**:high | **Status**:completed
**映射 AC**:AC1–AC10
**依赖**:Task 2–8

**工作内容**:
- 更新 `tests/test_graph_resume.py`:精确节点序列断言改为 W5 新序列,`rounds` 期望值更新;
  保留所有不变量测试(kill/resume/并发/重启)。
- 新增 `tests/test_supervisor.py`:路由可复现、三种升级规则、摘要质量。
- 新增 `tests/test_mitigator.py`:只提案不执行、rollback_plan 强制、去重。
- 新增 `tests/test_comms.py`:草稿落 state、mock 通道、无发送。
- 新增 `tests/test_convergence.py`:收敛→resolved、升级→escalated、事故回写。
- 扩展 `tests/test_eval_metrics.py`:误提率指标单测;`test_eval_runner.py` 集成断言含新字段。

**TR**:
- rule: 全量 `pytest` 通过(ruff + alembic check 同步绿)。
- rule: 每个 AC1–AC10 至少有一条对应测试断言。

**Completion Evidence**:全量 `.\scripts\dev.ps1 -Task test` 通过:ruff check + ruff format --check 无错、`alembic check` 无漂移、`pytest` **69 passed**(新增 test_supervisor / test_mitigator / test_comms / test_convergence,扩展 test_eval_metrics / test_eval_runner / test_graph_resume)。每个 AC1–AC13 均有对应断言;经五轮独立审查补齐组合回归:`test_route_guard_preserves_low_confidence_escalation`、`test_open_hypothesis_does_not_converge`、`test_long_title_summary_is_bounded`、`test_investigate_node_propagates_exhausted`。

---

## Task 10:真实 LLM 远程验证 + 重跑基线 + 记录
**Priority**:high | **Status**:completed
**映射 AC**:AC11、AC12、AC13
**依赖**:Task 9

**工作内容**:
- `uv run python -m src.eval --all` 用真实 DeepSeek 跑 10 用例,确认三 Agent 可走真实模型、无崩溃。
- 验证降级:临时断网/配错模型时降级 rules 并写 `llm.fallback`(可手动模拟或单测覆盖)。
- 比对 W4 基线:success_rate 不退化(正常场景应保持 100%),记录新指标(误提率)。
- 更新 `PLAN_14_WEEKS.md §6` 记录 W5 进度、拓扑变化、基线对比与偏差。

**TR**:
- rule: 远程跑 10 用例全部 HTTP 200,无未捕获异常,结果落 `eval_runs`。
- rubric(AC12):success_rate 较 W4 基线下降 ≤10% 且全部终止(阈值≥1)。
- rubric(AC13):抽样 `/state` 摘要质量达标(阈值≥1)。

**Completion Evidence**:真实 DeepSeek 第五轮基线(与最终代码一致)10 用例全量通过(HTTP 200、无异常),`agent_version` 含 `supervisor-v3`/`mitigator-v3`/`comms-v1`,**10/10 收敛 `resolved`**;**success_rate 100%**(与 W4 持平,AC12 达标)、幻觉率 0%、MTTA 3.07s、tokens 63,406(≤100k)、10/10 在墙钟预算内;`proposal_coverage` 全部 1.0、`total_misproposal_count=8`。降级链路真实触发:审计含 2 条 `llm.fallback`(investigator 无可溯源假设)。摘要由 `_rolling_summary` 生成且全路径 ≤200(AC13 达标)。五轮迭代 + 五轮独立审查的缺陷与修复已记入 `PLAN_14_WEEKS.md` 的 W5 偏差表。

---

## Review 结论(第五轮,2026-12-02)

**PASS** —— AC1–AC13 全部 pass,无 P0/P1。详见 `review.md`。

五轮审查共发现并修复:1 个 P0(`/state` schema 丢字段)、5 个 P1(重复提案不可达、rollback 字符串丢弃、低置信被守卫掩盖、open 假设可结案、摘要未全路径截断、exhausted 节点丢失)、若干 P2。最终 ruff/format/alembic check 全绿、`pytest` 69 passed、真实基线 success_rate 100%。

遗留 P2(不阻断,留后续周):长摘要前缀截断会丢弃最新内容(可改为保留尾部);Supervisor 提示词的判定表与 `_investigation_converged` 谓词语义需对齐;基线 `agent_version` 仅由提示词派生,建议补代码 commit hash 以区分代际;`eval/runner.py` 重复覆盖 `resolved_at` 可清理。
