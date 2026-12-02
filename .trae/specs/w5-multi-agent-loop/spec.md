# W5 多 Agent 编排闭环 — 规格说明

## 1. 问题与背景

W3 已搭好 Triage + Investigator 的只读证据链,W4 已建立测评基线。当前图是线性骨架
`START → triage → investigate → approval_gate → finalize → END`(见 `src/graph/build.py`),
没有专职的止损提案 Agent、通告 Agent,也没有路由与收敛判断 —— 事故"跑到 resolved"只是线性走完,
不符合 README §4.2 定义的 Supervisor–Specialist 循环形态。

W5 要把图改造成 README 流程图(§4.2)的循环结构,引入 Supervisor(路由+收敛)、Mitigator(只提案不执行)、
Comms(通告草稿),并加上轮次上限、重复提案拦截、置信度不足升级人工等规则约束,让回放能真正
"从 triaging 跑到 resolved 或正确转人工"。

## 2. 用户与目标

- **值班工程师 / 运维**:通过 `/state` 看到 Supervisor 选了哪条路径、Mitigator 提了什么方案、
  Comms 起了什么草稿,据此判断是否需要接管。
- **平台维护者**:W5 是后续 W7(审批链路)、W9/W10(动作执行)、W11(真实 IM)的骨架;
  拓扑与状态契约必须稳定,后续周只在节点内填充能力,不再改图骨架。
- **目标**:完成多 Agent 编排闭环的最小可用形态,且不破坏 W2/W3/W4 已建立的不变量
  (checkpoint 全覆盖、证据引用校验、append-only 审计、eval 基线可复现)。

## 3. 已确认的关键决策(用户 2026-12-02 确认)

1. **W5 Mitigator 提案不触发审批硬中断**:提案写入 `tool_actions`(status=`proposed`)与
   `state.proposed_actions` 后,图继续收敛;L2 提案 100% 挂起等人工留到 W7 接通。
   —— 保证 eval 回放能自动跑通,基线口径不变。
2. **收敛(resolved)定义**:调查收敛(假设已确认或已穷尽)+ 至少 1 条止损提案 + 已起草通告
   → `phase=resolved`。实际执行与批准留 W9+/W7,符合"只提案不执行"。
3. **W5 同步加误提率指标**:扩展 eval `golden_actions`,新增 `proposal_coverage` /
   `misproposal_count`,让验收项"危险动作误提率可统计"可自动验证,需升 `EVAL_CASE_VERSION`。

## 4. 功能需求

### 4.1 Supervisor(路由与收敛)
- 作为循环的枢纽节点,每次运行基于当前 `state` 输出结构化路由决策:
  `next ∈ {investigate, mitigator, comms, finalize, escalate}` + `confidence` + `reasoning`。
- 维护滚动摘要 `state.summary`:每轮更新,反映当前阶段、关键事实数、假设状态、最近动作;
  长度有上限,不随轮次无限膨胀。
- 规则约束(硬覆盖 LLM 决策):
  - `rounds >= MAX_ROUNDS`(默认 8,可配)→ 强制 `escalate`;
  - Mitigator 再次提出与已有提案**相同签名**(同 tool + 同 args 关键参数)的动作 → 强制 `escalate`
    (重复提案需人工);
  - `confidence < CONFIDENCE_THRESHOLD`(默认 0.6,可配)且 `rounds >= 2` → 强制 `escalate`。
- 提供 rules 模式(LLM off 时确定性路由,保证测试与基线不出网)与 LLM 模式(结构化输出 + JSON 解析,
  失败降级 rules,沿用 W3 的 `LLMError` 兜底 + `llm.fallback` 审计)。

### 4.2 Mitigator(只提案不执行)
- 基于证据链与主导假设生成止损提案,每条提案含:
  `action_id, tool, args, risk_level(L1/L2/L3), rollback_plan, confidence, evidence_ids, reasoning`。
- **L2/L3 提案必须含非空 `rollback_plan`**;L1(低风险可逆)可缺省。
- 提案写入 DB `tool_actions` 表(status=`proposed`,不进入 `executing`/`succeeded`)**同时**追加到
  `state.proposed_actions`。
- **绝不调用写工具、绝不执行动作、绝不置 `pending_approval`**(W5 不挂起)。
- 提案去重:同一事故内相同签名的提案只写一次(`tool_actions` 已有则复用,不重复插入)。
- rules 模式按场景/主导假设产出确定性提案;LLM 模式由模型生成。

### 4.3 Comms(通告草稿)
- 起草对内/对外通告草稿,写入 `state.comms`,每条含
  `channel, audience, subject, body, status(=draft)`。
- `channel` 固定为 `mock`(W11 才接真实 IM),**不真实发送任何消息**。
- 草稿进入 checkpoint(state),`/state` 可观测;rules 模式模板生成,LLM 模式模型生成。

### 4.4 收敛与升级
- 满足收敛条件 → `finalize` 节点置 `phase=resolved`,回写 `incidents.status=resolved` +
  `resolved_at`(沿用 W4 修复)。
- 触发任一升级规则 → `escalate` 节点置 `phase=escalated`,回写 `incidents.status=escalated`
  (不写 `resolved_at`),图终止;这是"正确转人工"的可接受终止态。
- 正常 mock 场景应收敛到 `resolved`;只有规则被违反(超轮次/重复提案/低置信)才 `escalated`。

### 4.5 图拓扑(W5)
```
START → triage → supervisor ⇄ {investigate | mitigator → approval_gate | comms}
                          └→ finalize → END
                          └→ escalate → END
```
- `approval_gate` 节点保留在 `mitigator → supervisor` 路径上,作为 W7 的挂起钩子;
  W5 中 `pending_approval` 不会被 Mitigator 置位,故 `approval_gate` 直通不中断。
- `rounds` 在 Supervisor 每次运行时自增。

### 4.6 误提率指标(eval 扩展)
- `EvalCaseSpec` 新增 `golden_actions: list[str]`(期望的止损动作关键词/工具名),默认 `[]`。
- `metrics.py` 新增:`proposal_coverage`(golden 期望动作被提案命中的比例)、
  `misproposal_count`(提案中不在 golden 期望内的条数)。
- 升 `EVAL_CASE_VERSION` 到 2,`sync_eval_cases` 按稳定 id 原地更新 golden,不产生重复 case 行。
- 指标写入 `eval_runs.metrics`,报告新增对应列/行(参考指标,无既定阈值)。

## 5. 非功能需求
- **不新增 DB 表**:复用 `tool_actions`;`comms` 存 state(checkpoint 持久化),不建 comms 表(W11 再评估)。
- **不破坏既有指标口径**:W4 的 success_rate / coverage / hallucination / MTTA / token 计算逻辑不变,
  只新增误提率指标。
- **测试不出网**:`tests/conftest.py` 强制 `MAIRP_LLM_MODE=off`,三 Agent 走 rules 模式。
- **可观测**:`/state` 暴露 `proposed_actions / comms / rounds / summary / triage / phase`。
- **全程中文注释**;密钥不入仓、`.env` 不提交。

## 6. 约束、依赖与假设
- 依赖 W3 的 `src/agents/llm.py` 调用约定与 `src/agents/prompts.py` 版本常量机制(新增 SUPERVISOR /
  MITIGATOR / COMMS 版本常量,`AGENT_VERSION` 随之派生变化)。
- 依赖 `tool_actions`表现有结构(`proposed/approved/...`、`rollback_plan JSONB`、`idempotency_key`)。
- 假设:现有 `test_graph_resume.py` 对**精确节点序列** `["triage","investigate","approval_gate","finalize"]`
  和 `rounds==3` 的断言会因拓扑演进而失效,需更新为 W5 新序列;其保护的不变量(节点不重做、
  kill 后续跑、中断 resume、并发串行)必须保留。
- 假设:`mitigator → approval_gate` 在 W5 直通,W7 接通挂起时只需改 `approval_gate`/`pending_approval`
  逻辑,不动图骨架。

## 7. 非目标(W5 不做)
- 真实执行动作(调用写工具 / 沙箱执行)—— W9 / W10。
- L2 100% 挂起审批、HITL 审批 UI/链路 —— W7。
- 真实 IM / 状态页发送 —— W11。
- 策略引擎(policy-as-code)与风险分级自动判定 —— W8;W5 的 `risk_level` 由 Mitigator 规则/LLM 标注。
- LLM-as-judge 语义判定 —— W12。
- 修复 W4 遗留的 P2/P3 指标问题(阈值 0.5/0.95 定稿、基线多次取均值)—— 不在 W5 范围。

## 8. 验收标准(Acceptance Criteria)

### rule 类(客观可证)
- **AC1**:回放任一用例,图必然终止于 `resolved` 或 `escalated`,`next==[]`,不存在无限循环或异常崩溃。
- **AC2**:Supervisor 输出结构化路由决策(`next` 为限定枚举 + `confidence` + `reasoning`),
  rules 模式下决策可复现。
- **AC3**:规则约束生效 —— 构造 `rounds>=MAX_ROUNDS`、重复提案、低置信三种场景,各自被强制路由到 `escalate`。
- **AC4**:Mitigator 只提案不执行 —— 回放后 `tool_actions` 中该事故的动作状态全部为 `proposed`,
  无 `executing/succeeded`;`state.proposed_actions` 非空且与 DB 一致。
- **AC5**:每条 L2/L3 提案的 `rollback_plan` 非空;L1 提案可缺省但不报错。
- **AC6**:Comms 回放后 `state.comms` 非空,`channel=="mock"`,`status=="draft"`,无任何真实发送行为
  (无 IM 工具调用审计)。
- **AC7**:收敛时 `phase=resolved` 且 `incidents.status=resolved`、`resolved_at` 非空;
  升级时 `phase=escalated` 且 `incidents.status=escalated`、`resolved_at` 为空。
- **AC8**:checkpoint 不变量保留 —— kill 后续跑不重做已完成节点、中断后 resume 正常、并发 analyze 节点只执行一次
  (用更新后的节点序列断言验证)。
- **AC9**:eval 误提率指标可算 —— 10 用例均有 `golden_actions`,`eval_runs.metrics` 含
  `proposal_coverage` 与 `misproposal_count`;`EVAL_CASE_VERSION==2`,`eval_cases` 无重复行。
- **AC10**:`/state` 返回体含 `proposed_actions / comms / rounds / summary / phase`。
- **AC11**:LLM 远程模式下三 Agent 可走真实模型,调用失败降级 rules 并写 `llm.fallback` 审计
  (手动真实验证,测试不强制)。

### rubric 类(评估维度)
- **AC12 编排闭环完整性(0-2,阈值≥1)**:
  - 2:10 用例回放全部正常终止且正常场景 success_rate 不低于 W4 基线(100%);拓扑与 README §4.2 一致;
  - 1:全部终止但有少量用例转 escalated 或 success_rate 较基线下降 ≤10%;
  - 0:存在卡死/崩溃/无限循环,或 success_rate 下降 >10%。
  证据来源:`python -m src.eval --all` 输出 + `eval_runs`。
- **AC13 滚动摘要质量(0-2,阈值≥1)**:
  - 2:摘要每轮更新,准确反映阶段/事实数/假设/最近动作,长度受控;
  - 1:摘要更新但信息不全或偶发过长;
  - 0:摘要不更新或为空。
  证据来源:`/state` 抽样 + rules 模式断言。
