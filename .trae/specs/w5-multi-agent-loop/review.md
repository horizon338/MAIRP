# W5 多 Agent 编排闭环 — 独立审查报告(第二轮)

> 本轮为**第二轮**独立审查，整体覆盖上一轮结论。审查者不采信任何既有审查结论与 `tasks.md` 的自我声明，
> 全部判定基于代码逐行核对、测试断言、数据库只读查询与四条验证命令的真实输出。
> 未执行 `python -m src.eval`，未写库，未修改除本文件外的任何文件。

审查范围：`spec.md` AC1–AC13、`tasks.md`、README §4.2 / §4.3.2、`src/agents/{supervisor,mitigator,comms,prompts}.py`、
`src/graph/{build,nodes,runner,state}.py`、`src/api/{schemas.py,routes/runs.py}`、`src/eval/{cases,metrics,store,report,runner}.py`、
`src/settings.py`、`src/db/models.py`、迁移 0004/0005、`tests/{test_supervisor,test_mitigator,test_comms,test_convergence,test_graph_resume,test_eval_metrics,test_eval_runner}.py`。

## 结论

**PASS WITH ISSUES**

依据判定标准：AC1–AC13 全部通过（AC11 有实测覆盖缺口，但代码路径与真实调用证据齐备，按 pass 计），**无 P0**，
但有 **2 个 P1**（重复提案升级规则在真实图中仍不可达；LLM 路径的 `rollback_plan` 契约不闭合，L2/L3 回滚方案全部退化为同一句通用文本）。

## 上轮问题复核

| 上轮问题 | 是否已修复 | 证据 |
|---|---|---|
| P0：`/state` 的 `RunState` 缺 `proposed_actions` / `comms` / `escalation_reason`，被 Pydantic 静默丢弃 | **已修复** | `src/api/schemas.py:47-50` 三个字段已声明；`src/graph/runner.py:145-147` 已返回；新增断言 `tests/test_convergence.py:75-88` 直接读 HTTP `/state` 并断言 `proposed_actions[0]["status"]=="proposed"`、`comms[0]["channel"]=="mock"`、`escalation_reason is None`。实测通过 |
| P1：`duplicate_proposal` 升级规则因 Mitigator 先去重而在真实图中不可达 | **未真正修复（换了个不可达原因）** | Mitigator 侧已回写标记（`src/agents/mitigator.py:244-256,285-289`），`tests/test_mitigator.py:74-88` 断言 agent 层返回 `True`；但 ①`src/graph/nodes.py:125-139` 的 `mitigator_node` **没有把 `duplicate_proposal` 写回 state**（全仓 grep：`duplicate_proposal` 只出现在 mitigator 返回值、supervisor 读取、`runner.initial_state` 的 `False`），②本轮新增的 `_inconsistent_route`（`src/agents/supervisor.py:192-193`）在 `proposed_actions` 非空时拦截 LLM 的 `mitigator` 路由，rules 分支同样只在无提案时选 mitigator ⇒ Mitigator 每事故至多执行一次，"重复提案"在真实图中**不可达**。`tests/test_supervisor.py:139-149` 只能靠手工构造 `duplicate_proposal=True` 的 state 触发 |
| P1：LLM 选 `finalize` 无收敛条件硬校验；摘要实际长度超 200 | **部分修复** | 收敛硬校验已加：`src/agents/supervisor.py:196-199`（三要素未齐备却选 `finalize` → 降级 rules），`tests/test_supervisor.py:118-136` 覆盖；三 Agent 写 summary 均已截断（`supervisor.py:178,282`、`mitigator.py:287`、`comms.py:101,129`）。但 `finalize_node` / `escalate_node` 仍是无截断拼接（`src/graph/nodes.py:199-202`、`:212`）：解码 `langgraph.checkpoint_writes` 中 50 个事故的最终 summary，**2 个事故的最终摘要为 227 字**（如 `d3842185-…`："…进入收敛结案结案:证据链 4 条,止损提案 2 条,通告 2 条。"），22/50 超过 200 字（其中多数为 W4 期遗留）。另外 GLM/DeepSeek 输出里出现"结案结案""。。"重复拼接 |

## 验证命令结果

| 命令 | 真实输出 |
|---|---|
| `uv run ruff check .` | `All checks passed!`（退出码 0） |
| `uv run ruff format --check .` | `72 files already formatted`（退出码 0） |
| `uv run alembic check` | `No new upgrade operations detected.`（仅 INFO 日志，退出码 0） |
| `uv run pytest -q` | `62 passed in 69.11s (0:01:09)`（退出码 0） |

补充证据（**读取**仓库中已有的真实 LLM 基线运行日志，未自行执行 eval）：10 用例 `success_rate=100.00%`、`pass_rate=60.00%`、
`avg_proposal_coverage=1.0`、`total_misproposal_count=9`、`total_tokens=63736`、`within_budget_count=10`、`max_hallucination_rate=0.00%`、`avg_mtta_seconds=3.846`。
数据库只读核对：`tool_actions` 共 112 行，**状态全部为 `proposed`**；`audit_log` 中 `tool.call.completed` 2122 条，按 actor 分组只有
`agent:investigator`(1239) 与 `agent:triage`(883)，**没有 `agent:mitigator`**；`eval_cases` 10 行 / 10 个不同 id / 版本全为 2；
`eval_runs` 30 行含 `proposal_coverage` 与 `misproposal_count`，`max(length(agent_version))=71`（迁移 0004 的 128 足够）；
`status='escalated'` 且 `resolved_at IS NOT NULL` 为 0 行，`status='resolved'` 且 `resolved_at IS NULL` 为 0 行。

## AC 逐条判定

| AC | 判定 | 证据（文件:行 或 测试名） | 说明 |
|---|---|---|---|
| AC1 必然终止于 resolved/escalated、`next==[]`、无死循环 | pass | `src/agents/supervisor.py:76-115`（轮次上限硬覆盖）、`src/graph/build.py:57-58`（非法路由保守走 finalize）；`tests/test_graph_resume.py:61-73`（`phase=="resolved"`、`next==[]`）、`tests/test_convergence.py:91-110`（升级路径同样终止） | 上界由 `rounds >= eval_max_rounds` 保证，四个 specialist 均已归一到 supervisor，无环外路径；库内 eval 事故全部为 resolved/escalated |
| AC2 结构化路由决策、rules 可复现 | pass | `src/agents/supervisor.py:34`（`VALID_NEXT`）、`:44-52`（`SupervisorDecision`）、`:141-164`（`_rules_decide`）、`:167-180`（`_normalize_llm_decision`）；`tests/test_supervisor.py:33-55`（四态路由）、`:152-163`（`analyzer=="rules-v1"`） | `next` 非法时返回 None 并降级 rules，不会产生非法节点名 |
| AC3 三条规则各自强制 escalate | pass（构造级） | `src/agents/supervisor.py:85-114`；`tests/test_supervisor.py:58-74`（rounds / duplicate）、`:76-89`（低置信仅 `rounds>=2`）、`:139-149`（duplicate 优先于 finalize） | 规则逻辑与优先级正确；但"重复提案"仅在构造 state 下可达，见 P1-1 |
| AC4 只提案不执行 | pass | `src/agents/mitigator.py:215-289`（只写 `status="proposed"`）；`tests/test_mitigator.py:49-72,90-118`；库：112 行 `tool_actions` 全 `proposed`，无 `agent:mitigator` 的 `tool.call.completed` | 最近一次真实回放事故 `1afcef7a…` 的 state 1 条提案与 DB 1 行一一对应 |
| AC5 L2/L3 `rollback_plan` 非空、L1 可缺省 | pass（形式） | rules 路径 `src/agents/mitigator.py:67-102`；LLM 路径 `:135-140`（空则补 `DEFAULT_ROLLBACK`）；`tests/test_mitigator.py:121-145` | 形式满足，但 LLM 路径实际丢失模型给出的回滚内容，见 P1-2 |
| AC6 comms 非空、`channel=="mock"`、`status=="draft"`、无发送 | pass | `src/agents/comms.py:22-66,96-129`；`tests/test_comms.py:21-40`；`tests/test_convergence.py:75-88` | 无任何 IM/MCP 发送调用，审计中无发送类事件 |
| AC7 收敛写 resolved_at、升级不写 | pass | `src/graph/nodes.py:46-55`（`resolved` 标志控制 `resolved_at`）、`:182-203`、`:206-213`；`tests/test_convergence.py:44-72,91-110` | 库内两条不变式计数均为 0 违例 |
| AC8 checkpoint 不变量（kill/resume/并发/重启） | pass | `tests/test_graph_resume.py:132-158`（重启不重做）、`:167-199`（kill 续跑，未完成节点从 `investigate` 续）、`:202-216`（并发只执行一次）、`:219-254`（审批要求随状态持久化） | 序列已更新为 W5 新序列且 `rounds==4`（`:17-28,69`） |
| AC9 误提率指标可算、版本 2、无重复行 | pass | `src/eval/cases.py:18`（`EVAL_CASE_VERSION=2`）、`:47`（`golden_actions`）、`:69` 等 10 处补齐；`src/eval/metrics.py:90-96,150-153,180-193`；`src/eval/store.py:38-56`（按稳定 id 原地更新）；`tests/test_eval_metrics.py:248-282`、`tests/test_eval_runner.py:77-119` | 口径与 spec §4.6 一致；库中 10 行无重复。测试只用 `>= len(CASES)` 断言，未真正保护"无重复行"，见 P2-6 |
| AC10 `/state` 含 `proposed_actions/comms/rounds/summary/phase` | pass | `src/api/schemas.py:31-50`、`src/graph/runner.py:129-148`、`src/api/routes/runs.py:70-79`；`tests/test_convergence.py:75-88` | 上轮 P0 已真正修复（HTTP 层断言） |
| AC11 远程模式下三 Agent 走真实模型、失败降级并写 `llm.fallback` | pass（有覆盖缺口） | `src/agents/supervisor.py:244-278`、`mitigator.py:220-242`、`comms.py:105-126`；库：`llm.call.completed` 中存在 `agent=supervisor/mitigator/comms` 且 `prompt_version` 为 `supervisor-v3/mitigator-v2/comms-v1`；`llm.fallback` 共 56 条，按 agent 分组只有 `triage`(51) 与 `investigator`(9) | 三个新 Agent 的真实模型调用已实测；但它们的**降级分支从未被实测触发**（无 `llm.fallback` 记录、无对应单测），见 P2-1 |
| AC12 编排闭环完整性（rubric，阈值≥1） | **2** | 回放日志：10/10 收敛、`success_rate=100%`（与 W4 基线持平）、无卡死崩溃；拓扑见 `src/graph/build.py:61-76`，与 README §4.2 一致（`approval_gate` 为 W7 钩子直通） | `pass_rate` 60% 与 W4 完全一致，属 W4 遗留覆盖率问题（spec §7 已声明不在 W5 范围） |
| AC13 滚动摘要质量（rubric，阈值≥1） | **2** | `src/agents/supervisor.py:125-138`（含阶段/事实/假设/提案/通告/下一步，`[:SUMMARY_MAX]`）；`tests/test_supervisor.py:108-115,152-163`；解码 checkpoint 可见每轮均更新且含阶段与计数 | 扣分点：最终态摘要可达 227 字（finalize 追加未截断）、出现"结案结案"重复，属 P2 |

## 发现的问题

### P0（阻断，必须修）

无。

### P1（应修）

**P1-1 重复提案升级规则在真实图中仍不可达（上轮 P1 未真正修好）**

- 三处叠加导致该规则永远不触发：
  1. `src/graph/nodes.py:125-139` 的 `mitigator_node` 只回写 `phase/proposed_actions/summary`，**丢弃**了 `mitigate_incident`
     返回的 `duplicate_proposal`；state 中该键自 `runner.initial_state`（`src/graph/runner.py:80`）置 `False` 后再无人写。
  2. `src/agents/supervisor.py:192-193` 的 `_inconsistent_route` 在 `proposed_actions` 非空时拦截 `mitigator` 路由（降级 rules）。
  3. rules 分支 `src/agents/supervisor.py:149-152` 只在无提案时选 mitigator。
  ⇒ Mitigator 每事故最多执行一次，`existing_sigs` 恒为空，`duplicate_detected` 恒为 `False`；即使手工让 state 出现同签名两条提案，
  `has_duplicate_proposal` 也因 `mitigator` 按签名过滤而永远为 `False`。
- 历史证据：事故 `fc6cd6f6-…`（守卫上线前）曾第二次进入 mitigator（rounds=3，`proposed_count=0`），现行守卫后该场景不再可能。
- 影响：spec §4.1 第 2 条"重复提案 → 强制 escalate"形同虚设；`PLAN_14_WEEKS.md` §W5 的"提案同签名重复 → `duplicate_proposal`"声明与实际行为不符；
  AC3 仅靠构造 state 满足，未覆盖真实链路。
- 建议（择一）：①`mitigator_node` 回写 `duplicate_proposal`，并把守卫的 `mitigator` 分支改为"无提案才拦/有提案放行一次"，让 Mitigator 自己判定重复；
  ②若判定"重复提案在本拓扑下结构性不存在"，则删除该规则并在 spec/README 偏差表中如实记录，避免留下永不生效的分支与测试假象。

**P1-2 LLM 路径 `rollback_plan` 契约不闭合，L2/L3 回滚方案全部退化为同一句通用文本**

- 提示词要求字符串：`src/agents/prompts.py:158` `"rollback_plan": "回滚方案,L2/L3 非空,L1 可为空对象"`；实现只接受 dict：
  `src/agents/mitigator.py:135-140`（非 dict 一律置 `{}`，L2/L3 再补 `DEFAULT_ROLLBACK`）。
- 库中实证：L2(91 行)+L3(11 行)=102 条提案的 `rollback_plan` **全部**为 `{"steps": ["反向执行原动作以恢复服务"]}`，无一条来自模型。
- 影响：AC5 形式通过，但"回滚方案"这一 L2/L3 安全字段在 LLM 模式下无信息量，与 spec §4.2"每条提案含 rollback_plan"的意图不符。
- 建议：`_normalize_llm_actions` 兼容字符串（`{"steps": [text]}`）或统一提示词要求 dict，并补一条 LLM 路径单测。

### P2（建议）

1. **三个新 Agent 的降级分支无任何实测**：`supervisor/mitigator/comms` 的 `LLMError` → `llm.fallback` 分支既无单测（`tests/test_llm_agents.py` 只 monkeypatch 了 triage/investigator），
   库中也无这三者的 `llm.fallback` 记录。AC11 的"降级"部分因此缺少可核验证据，建议补 3 条 FakeLLM 抛错用例。
2. **`finalize`/`escalate` 不截断 summary**：`src/graph/nodes.py:199-202,212`。实测最终摘要 227 字 > `SUMMARY_MAX=200`（`src/graph/state.py:13`），
   而 `PLAN_14_WEEKS.md` 与 `tasks.md` 均声称"≤200 字"。建议对两处同样 `[:SUMMARY_MAX]`（或把"结案/升级"信息移出 summary）。
3. **死常量**：`src/agents/comms.py:16-17`、`src/agents/mitigator.py:32-33` 的 `ANALYZER_RULES/ANALYZER_LLM` 定义了却从未使用（这两者不写 analyzer 字段），建议删除或真正写入 state。
4. **注释与实现不符**：`tests/test_supervisor.py:128` 注释"finalize / escalate 任何时候都不算不一致"与 `src/agents/supervisor.py:196-199`
   （条件不满足时 finalize 会被判定为不一致）相反；同文件 `:135` 的断言才是实现真意。建议修正注释。
5. **state 与 DB 存在一个节点的窗口不一致**：`supervisor_node`（`src/graph/nodes.py:120`）在选 `finalize/escalate` 时**先**把 `phase` 写成
   `resolved/escalated`，`incidents.status` 要等下一个节点才回写。若在此窗口 kill，checkpoint 里 `phase=resolved` 而 `incidents.status='open'`
   （下一次 `advance` 会补齐，属短暂不一致）。建议 phase 由 finalize/escalate 节点写入。
6. **AC9 的"无重复行"没有被测试保护**：`tests/test_eval_runner.py:86-87` 用 `>= len(CASES)`，重复插入也照样通过。建议改为 `==` 或按 id 断言行数。
7. **摘要文本重复拼接**：finalize 追加"结案:…"时若 LLM 摘要已以"进入收敛结案"结尾，会得到"结案结案"；investigate/triage 的旧摘要以"。"结尾再拼接产生"。。"。
   属可读性问题，影响 AC13 的"准确反映"观感。
8. **`src/eval/runner.py:52-60` 重复回写 resolved**：`finalize_node` 已写 `status/resolved_at`，此处再写一次，属冗余逻辑，后续两侧口径漂移会互相掩盖。
9. **完成证据数字漂移**：`tasks.md` Task 9 记 59 passed、`PLAN_14_WEEKS.md:453` 记 60 passed，实际 62 passed（本轮新增用例未同步）。
10. **守卫使调查阶段不可迭代**：`src/agents/supervisor.py:190-191` 一旦有假设就禁止再 `investigate`，每事故最多一次调查，弱于 README §4.2
    "Supervisor ⇄ Investigator"的迭代语义（好处是强制有界终止）。若后续需要多轮取证，应改成"假设全部 open/低置信时放行"。

### 与规格的偏差

1. **摘要长度**：spec §4.1 要求"长度有上限"，代码常量声明 200；实际最终态摘要可达 227 字（finalize 追加未截断）。
2. **重复提案规则**：spec §4.1 要求"强制 escalate"，实际在真实图中不可达（P1-1）；`PLAN_14_WEEKS.md` 的相关表述与实现不符。
3. **`rollback_plan` 内容**：spec §4.2 要求提案含 `rollback_plan`，LLM 路径实际退化为固定通用文本（P1-2）。
4. **AC11 降级验证**：仅 triage/investigator 有实测与单测，新三 Agent 的降级分支无证据。
5. **非功能约束全部满足**：未新增 DB 表（0004 只加宽列、0005 只改外键级联）；W4 指标口径未改（`git diff d325a72..HEAD -- src/eval/metrics.py` 只有新增字段）；
   测试不出网（`tests/conftest.py:9` 强制 `MAIRP_LLM_MODE=off`）；审计 append-only 由 DB 保证不受影响。
6. **W5 未做的部分符合 spec §7**：无真实动作执行、无 L2 挂起、无真实 IM、无 policy 引擎；`approval_gate` 直通属预期（`src/graph/nodes.py:142-165`）。
