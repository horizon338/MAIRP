# W5 多 Agent 编排闭环 — 独立审查报告(第五轮)

> 本轮为**第五轮**独立审查，整体重写。结论仅依据当前代码、测试断言、本轮真实命令输出、独立内存图探针与只读 SQL；不采信 `tasks.md`、计划文档或历轮报告中的自我声明。
> 本轮未执行 `python -m src.eval`，未做手工业务写库；SQL 均为只读查询。指定测试由其既有夹具创建并清理测试数据。独立穷尽路径探针使用 `MemorySaver` 并替换全部数据库写入函数，未写库。除本报告外未修改源码、测试或规格文件。

## 结论

**PASS**

- 第四轮两项 P1 均已修复：`investigation_exhausted` 已透传，穷尽路径实际走到 `finalize/resolved`；Ruff lint 与 format 门禁均恢复为退出码 0。
- **AC1–AC13 全部 pass**：AC12 为 2/2，AC13 为 1/2（达到阈值 ≥1）；无 P0、无 P1，仅有 P2 改进项。
- 全量测试 **69 passed**，Alembic 无漂移。最新一批 10 个不同用例的既有远程基线全部 `resolved`，success_rate 为 100%，与独立查得的 W4 基线持平。
- 最新远程基线的 verdict 仅为 4 pass / 6 fail，且摘要质量仍有改进空间；这些不改变 W5 AC12/AC13 的判定，但应继续跟踪。

## 历轮问题复核

| 轮次 | 问题 | 是否已修复 | 证据 |
|---|---|---|---|
| 第一轮 | `/state` schema 丢 W5 字段 | **已修复** | `src/graph/runner.py:130-149` 返回提案、通告、轮次、摘要和阶段；`src/api/schemas.py:31-50` 保留字段；`test_state_endpoint_exposes_w5_fields` 本轮通过 |
| 第二轮 | `mitigator_node` 未回写重复提案标记 | **已修复** | `src/agents/mitigator.py:246-290` 产生标记，`src/graph/nodes.py:135-144` 回写，`src/agents/supervisor.py:303-311` 消费；`test_mitigator_node_writes_duplicate_flag`、`test_duplicate_flag_escalates_before_finalize` 通过 |
| 第二轮 | 字符串 `rollback_plan` 被丢弃 | **已修复** | `src/agents/mitigator.py:133-142` 归一为 `{"steps":[...]}`；`test_normalize_accepts_string_rollback_plan` 通过 |
| 第三轮 P1-1 | 路由守卫用 rules 的 0.9 掩盖模型低置信 | **已修复** | `src/agents/supervisor.py:279-289` 用 `replace` 保留模型 confidence，随后 `:303-311` 应用硬覆盖；`test_route_guard_preserves_low_confidence_escalation` 通过 |
| 第三轮 P1-2 | open 假设未穷尽也被判定收敛 | **已修复** | `src/agents/supervisor.py:141-149` 仅接受 supported 或显式 exhausted；`test_open_hypothesis_does_not_converge` 同时覆盖反例和显式穷尽正例 |
| 第三轮 P1-3 | 部分摘要写入点未限长 | **已修复（长度口径）** | 初始摘要 `src/graph/runner.py:72`、Triage `src/agents/triage.py:359-364`、Investigator `src/agents/investigator.py:413-416` 及其余写点均受 `SUMMARY_MAX` 约束；`test_long_title_summary_is_bounded` 通过。内容保留策略另见 P2 |
| 第四轮 P1-1 | `investigate_node` 丢弃 `investigation_exhausted`，穷尽路径误走轮次升级 | **已修复** | `src/graph/nodes.py:92-101` 显式透传；`test_investigate_node_propagates_exhausted` 通过；本轮独立真实图探针得到 `phase=resolved, rounds=4, next=[], exhausted=True, escalation_reason=None`，末节点为 `finalize` |
| 第四轮 P1-2 | Ruff lint/format 失败 | **已修复** | `uv run ruff check .` 输出 `All checks passed!`；`uv run ruff format --check .` 输出 `74 files already formatted`，两者退出码均为 0 |

## 验证命令结果

| 命令 | 退出码 | 本轮真实输出摘要 |
|---|---:|---|
| `uv run ruff check .` | 0 | `All checks passed!` |
| `uv run ruff format --check .` | 0 | `74 files already formatted` |
| `uv run alembic check` | 0 | `No new upgrade operations detected.` |
| `uv run pytest -q` | 0 | `69 passed in 40.51s` |

补充定向回归：

```text
uv run pytest -q \
  tests/test_convergence.py::test_investigate_node_propagates_exhausted \
  tests/test_supervisor.py::test_route_guard_preserves_low_confidence_escalation \
  tests/test_supervisor.py::test_open_hypothesis_does_not_converge \
  tests/test_convergence.py::test_long_title_summary_is_bounded
→ 4 passed in 2.26s
```

独立内存图探针构造“只有 open 假设、但 Investigator 返回 exhausted=True”的完整图路径，实际输出：

```text
phase= resolved
rounds= 4
next= []
exhausted= True
escalation_reason= None
nodes= ['triage', 'supervisor', 'investigate', 'supervisor', 'mitigator',
        'approval_gate', 'supervisor', 'comms', 'supervisor', 'finalize']
```

这直接证明第四轮缺陷不再存在：穷尽路径不是仅通过谓词单测，而是在真实条件边与节点编排中走到了 `finalize`，未误走 `rounds_exceeded`。

### 数据库只读核查

`select agent_version, count(*) from eval_runs group by 1 order by 1;` 的实际结果：

| agent_version | count |
|---|---:|
| `agents-v1` | 11 |
| `agents-v1+triage-v1+investigator-v1` | 10 |
| `agents-v1+triage-v1+investigator-v1+supervisor-v1+mitigator-v1+comms-v1` | 10 |
| `agents-v1+triage-v1+investigator-v1+supervisor-v2+mitigator-v2+comms-v1` | 10 |
| `agents-v1+triage-v1+investigator-v1+supervisor-v3+mitigator-v2+comms-v1` | 10 |
| `agents-v1+triage-v1+investigator-v1+supervisor-v3+mitigator-v3+comms-v1` | 25 |

最新一批 10 条 `mitigator-v3` 记录（2026-12-02 10:27:52–10:32:00+00）核查结果：

- `metrics->>'phase'` 分布仅有 **`resolved: 10`**；对应 **10 个不同 case_id**，success 为 10/10，verdict 为 4 pass / 6 fail。
- `avg_proposal_coverage=1.0`、`total_misproposal_count=8`、`max_hallucination_rate=0`。
- 10 条事故的 DB 状态均为 `resolved` 且 `resolved_at` 非空；10/10 的 state `proposed_count` 与 DB 提案行数一致。
- 对应 `tool_actions` 共 18 条，全部 `proposed`；其中 16 条 L2、2 条 L3，高风险空 rollback 数为 0。
- 审计中 Triage/Investigator/Supervisor/Mitigator/Comms 的 `llm.call.completed` 分别为 10/10/40/10/10 条，另有 2 条 Investigator `llm.fallback`；IM/send/Slack 类发送事件查询为 0 行。
- W4 版本 `agents-v1+triage-v1+investigator-v1` 独立查询也是 10/10 `resolved`、10/10 success，故 AC12 的成功率未下降。
- `eval_cases` 仅有 version=2 的 10 行、10 个不同 id，10 行均有非空 `expected_actions`；按 slug 查重为 0 行。

## AC 逐条判定

| AC | 判定 | 证据（文件:行 或 测试名） | 说明 |
|---|---|---|---|
| AC1 图必然终止于 resolved/escalated、`next==[]` | pass | `src/graph/build.py:62-77`；`src/graph/nodes.py:104-125`；`src/agents/supervisor.py:76-115`；`test_analyze_runs_all_nodes_once`、`test_forced_rounds_limit_escalates_without_resolved_at` | 所有循环边回 Supervisor，rounds 只在该节点自增，达上限强制 escalate；正常、升级和穷尽探针均终止，最新 10 条基线也全部正常结束 |
| AC2 结构化路由、rules 可复现 | pass | `src/agents/supervisor.py:34,44-52,152-190`；`test_rules_routing_state_machine`、`test_decide_supervisor_converges_when_complete` | `next` 限定五值枚举，confidence/reasoning 齐备；相同 state 的 rules 决策确定，非法模型 next 降级 rules |
| AC3 超轮次/重复提案/低置信均强制 escalate | pass | `src/agents/supervisor.py:76-115,245-311`；三个 `test_escalation_*` 测试、两个 route_guard 测试、重复标记测试 | 三条规则在路由和守卫之后统一硬覆盖；低置信仅在 rounds>=2 生效，模型低置信不会被 rules 的 0.9 吞掉 |
| AC4 Mitigator 只提案不执行，state 与 DB 一致 | pass | `src/agents/mitigator.py:164-187,217-290`；`test_proposes_persists_and_marks_proposed`、`test_repeated_generation_does_not_duplicate_row`、`test_mitigator_never_executes_tools` | 只写入或复用 `proposed`，不调用执行工具、不置 `pending_approval`；最新基线 18/18 为 proposed，10/10 state/DB 数量一致 |
| AC5 L2/L3 rollback 非空，L1 可空 | pass | rules：`src/agents/mitigator.py:57-114`；LLM：`:117-154`；`test_normalize_enforces_l2_l3_rollback_nonempty`、字符串 rollback 测试 | 两条生成路径均保证 L2/L3 非空，L1 保持空对象不报错；最新基线 16 条 L2、2 条 L3 均非空 |
| AC6 Comms 草稿为 mock/draft 且不发送 | pass | `src/agents/comms.py:20-64,94-127`；`test_drafts_structure_and_channel_mock`、`test_state_endpoint_exposes_w5_fields` | rules 与 normalize 都强制 channel=mock、status=draft，无发送工具调用；最新基线发送类审计为 0 行，草稿进入 checkpoint 和 `/state` |
| AC7 收敛写 resolved/resolved_at，升级写 escalated 且不写 resolved_at | pass | `src/graph/nodes.py:46-55,92-101,187-218`；正常/升级测试及 `test_investigate_node_propagates_exhausted`；独立完整图探针 | supported 与 exhausted 两条收敛路径都可 finalize；正常回写非空 resolved_at，升级保持为空。穷尽探针实际为 resolved/rounds=4/finalize，而非 rounds_exceeded |
| AC8 checkpoint kill/resume/重启/并发不变量 | pass | `src/graph/runner.py:85-127`；`tests/test_graph_resume.py:61-254` | 精确 W5 节点序列、kill 后续跑、中断 resume、新 checkpointer 重启、审批要求保留、并发 analyze 节点只执行一次均在本轮全量测试中实际通过 |
| AC9 eval 新指标、版本 2、稳定 id 原地更新 | pass | `src/eval/cases.py:18,34-47,57-180`；`src/eval/store.py:38-56`；`src/eval/metrics.py:90-96,151-153,180-193`；两个 proposal 指标测试和 eval 集成测试 | 10 个代码用例均有 golden_actions；coverage 是期望工具命中比例，misproposal_count 是非 golden 提案条数；DB 为 10 行/10 唯一 id/version 2，run 指标包含新字段 |
| AC10 `/state` 暴露 W5 字段 | pass | `src/graph/runner.py:130-149`；`src/api/schemas.py:31-50`；`src/api/routes/runs.py:70-79`；`test_state_endpoint_exposes_w5_fields` | HTTP 响应实际保留 proposed_actions、comms、rounds、summary、phase，未被 Pydantic 丢弃 |
| AC11 三新 Agent 真实 LLM 与失败降级审计 | pass | `src/agents/supervisor.py:254-297`、`src/agents/mitigator.py:222-244`、`src/agents/comms.py:103-124`；最新基线 LLM 审计 | 三新 Agent 各有 10 次真实模型调用记录；三者均有 `LLMError→rules+llm.fallback` 路径，空/非法模型产物也降级。本轮未重新出网逐一故障注入，真实调用证据来自既有数据库基线 |
| AC12 编排闭环完整性（阈值≥1） | pass（2/2） | `src/graph/build.py:62-77`；最新 10 条 `mitigator-v3` 与 W4 只读基线 | 拓扑符合 W5 §4.5；10 个不同用例全部 resolved，success_rate=100%，与 W4 的 100% 持平。4/10 verdict pass 属另一口径，见 P2 |
| AC13 滚动摘要质量（阈值≥1） | pass（1/2） | `src/agents/supervisor.py:125-138,299-303`；`test_rolling_summary_bounded_and_informative`、`test_long_title_summary_is_bounded` | rules 每轮生成含轮次、阶段、事实/假设/提案/通告计数及下一步的有界摘要；但假设状态与“最近动作”表达不完整，长摘要保留前缀会丢失新进展，因此只给 1 分 |

## 发现的问题

### P0（阻断，必须修）

无。

### P1（应修）

无。

### P2（建议）

1. **长摘要仍采用保留前缀的截断，最新动作可能不可见**：Investigator、Mitigator、Comms、finalize/escalate 等先拼接“旧摘要+新内容”再 `[:SUMMARY_MAX]`（如 `src/agents/investigator.py:413-416`、`src/agents/mitigator.py:280-289`、`src/graph/nodes.py:202-217`）。旧摘要达到 200 字后，新增调查、提案或升级原因会首先被截掉。建议优先保留最新关键内容；这也是 AC13 仅 1 分的主要原因。
2. **Supervisor 提示词与代码收敛规则不完全一致**：`src/agents/prompts.py:88-108` 仍写“已有假设即可 mitigator/finalize”，用户提示 `:182-210` 未提供假设状态或 exhausted；代码 `:141-167` 则要求 supported 或 exhausted。`_inconsistent_route`（`src/agents/supervisor.py:193-210`）会拦截提前 finalize，但不拦截未收敛时的 mitigator/comms，真实模型可能多做无效 specialist 调用。建议统一提示词、输入字段与守卫规则。
3. **穷尽修复的仓库测试尚未覆盖完整图链路**：`test_investigate_node_propagates_exhausted`（`tests/test_convergence.py:152-193`）只断言节点透传和合并后的谓词，没有断言后续节点序列、resolved 及非 rounds_exceeded。本轮独立探针已证明当前实现正确，建议把该完整图场景固化为回归测试。
4. **eval 会重复覆盖真实结案时间**：`finalize_node` 已在 `src/graph/nodes.py:187-208` 写入 `resolved_at`，`src/eval/runner.py:52-60` 又对 resolved 的 eval 事故执行一次 `resolved_at=func.now()`，使时间不再代表图实际结案时刻。建议删除第二次时间覆盖。
5. **终态 phase 与 DB 存在短暂不一致窗口**：`supervisor_node` 在 `src/graph/nodes.py:119-125` 已把 phase 写成 resolved/escalated，而 incidents.status 要到下一终止节点才更新。若两节点之间 kill，`/state` 可显示终态 phase、next 仍指向 finalize/escalate，而 DB 仍为旧状态。建议仅由终止节点写终态 phase，或将 Supervisor 字段命名为目标阶段。
6. **Agent 版本无法区分纯代码行为修复**：`src/eval/cases.py:21-24` 的 `AGENT_VERSION` 仅由提示词版本派生。本轮节点与路由行为修复不改变该串，新旧代码的 run 可能共用同一版本；建议额外记录代码 commit/tree hash。
7. **最新基线的 verdict 健康度需单独跟踪**：10/10 resolved 只表示 AC12 的 success_rate 达标；同批仅 4 pass / 6 fail，并有 8 条非 golden 提案。不得把“全部 resolved”表述为“全部 verdict 通过”，后续应分析关键发现覆盖和误提原因。

## 与规格的偏差

1. **第四轮唯一 AC 偏差已消除**：`investigation_exhausted` 从 Investigator 经节点进入共享 state，收敛谓词、条件边和 finalize 全链路均已验证；open 且未穷尽的反例仍不会收敛。
2. **AC13 仅达到 1/2，而非满分**：摘要非空、每轮生成且长度受控，但假设状态/最近动作信息不完整，前缀截断还可能丢弃最新内容；符合规格的 1 分档，不影响阈值通过。
3. **误提率口径符合 W5，而非 README 的百分比红线**：`proposal_coverage` 与 `misproposal_count` 按 spec §4.6 计算并作为参考指标；不能将其解读为已经实现 README §4.3.2 的“危险动作误提率 ≤0.5%”比例门禁。
4. **非功能约束满足**：W5 迁移 0004 仅加宽 `eval_runs.agent_version`，0005 仅调整既有外键，没有新增 DB 表；对 W4 基线提交 `d325a72` 的 metrics/report 差异仅新增提案指标与参考行，success/coverage/hallucination/MTTA/token 公式未变；`tests/conftest.py:8-9` 强制 `MAIRP_LLM_MODE=off`。
5. **W5 非目标未越界**：Mitigator 不执行写工具、不自动置审批，Comms 不真实发送；`approval_gate` 在正常 W5 路径直通，显式 `require_approval` 只用于保留中断恢复契约。
6. **静态质量门已满足**：Ruff lint/format、Alembic 和 69 项测试全绿；未发现未使用导入、宽泛异常静默吞掉或新增无效路由死代码。主要 LLM 异常均进入 fallback 审计，非法 checkpoint 路由 fail-closed 到 escalate。
7. **证据边界**：AC11/AC12 的真实模型证据来自数据库中最新既有基线，本轮遵照要求未重跑 `python -m src.eval`；代码修复后的 exhausted 行为则由本轮不写库的完整内存图探针独立验证。
