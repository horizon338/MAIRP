# W8「权限边界 v1 + 第 1 期上线」最终独立验收报告

> 审查日期：2026-12-07。审查员为全新、独立的只读验收上下文。
> 结论依据当前源码、真实测试与静态检查、只读 SQL 和不出网对抗探针；未采信 `tasks.md`、`PLAN_14_WEEKS.md` 或旧报告的自我结论。
> 未重跑真实 DeepSeek，未提交 Git，未修改源码、测试、迁移或配置；仅完整覆盖本报告。人工数据库查询均为 `SELECT`，临时探针仅置于系统 temp，执行后已删除。

## 1. 结论

**PASS。**

- **P0：0 项；P1：0 项；P2：0 项。**
- **AC1–AC10 全部通过。**
- 全量测试 **174 passed**；W8 五个专项文件 **60 passed**；Ruff lint、Ruff format、Alembic drift 检查均通过。
- 第二轮两项遗留问题均已实质关闭：同批动作会逐动作预留事故级/全局额度；未注册工具会进入统一策略拒绝并留下逐工具 `policy.denied`，unknown-only 不再触发规则回退。
- 首轮风险伪报、SEV-1 L1、生产环境绑定、恢复绕策略、执行器禁止兜底、限额未接线、MCP 构造与 Agent 接线、kill 行锁问题也均复核关闭。

## 2. 实际命令与真实输出

为避免审查命令额外写缓存，pytest 禁用了 cache provider，Ruff 禁用了缓存，Python 禁用了字节码写入；这些参数不改变被测逻辑。

| 命令 / 探针 | 退出码 | 真实结果 |
|---|---:|---|
| `uv run --no-sync pytest -q -p no:cacheprovider` | 0 | **174 passed in 68.17s (0:01:08)** |
| `uv run --no-sync ruff check --no-cache .` | 0 | `All checks passed!` |
| `uv run --no-sync ruff format --check --no-cache .` | 0 | `111 files already formatted` |
| `uv run --no-sync alembic check` | 0 | `No new upgrade operations detected.` |
| 五个 W8 文件 `pytest -q -p no:cacheprovider ...` | 0 | **60 passed in 16.97s** |
| 五个 W8 文件 `pytest --collect-only -q ...` | 0 | **60 tests collected**：registry 8 / engine 20 / controls 9 / integration 21 / MCP 2 |
| 系统 temp 中的不出网对抗探针 | 0 | 同批事故级/全局/SEV-1/恢复、提案批次、delete-only、unknown-only、混合注入、执行器兜底和 eval 指标断言全部通过 |
| 系统 temp 中的最新 `policy-v1` 基线只读 SQL | 0 | 10 run / 10 case；19 次执行对应 19 条限额记录；详见第 6 节 |

全量 pytest 的真实末尾输出：

```text
........................................................................ [ 41%]
........................................................................ [ 82%]
..............................                                           [100%]
174 passed in 68.17s (0:01:08)
```

W8 专项真实输出：

```text
............................................................             [100%]
60 passed in 16.97s
```

未额外运行 `.\scripts\dev.ps1 -Task test`，以避免重复执行其中的 migrate/bootstrap；其要求的 pytest、Ruff 和 Alembic 检查均已分别独立真实运行。`tests/conftest.py:8-9` 强制 `MAIRP_LLM_MODE=off`；对抗探针也显式设置 off 并使用假 LLM。MCP HTTP 测试仅启动 `127.0.0.1` 随机端口服务，未访问外部网络。

## 3. AC1–AC10 逐项验收

| AC | 判定 | 独立证据与理由 |
|---|---|---|
| **AC1 注册表 L0–L3、禁止列表、所有调用先查表** | **PASS** | `src/policy/registry.py:47-67` 注册 12 项：L0×3、L1×1、L2×2、L3×1、显式禁止×5；`:75-80` 将未注册工具也视为禁止。Mock/HTTP 客户端分别在 `src/tools/client.py:52-57`、`src/tools/http_client.py:43-48` 查表；执行器在 `src/approvals/executor.py:41-62` 有最终兜底。独立兜底探针将 approved 状态的 `delete_data` 与 `totally_unknown_tool` 直接交给真实执行器，二者均为 `rejected`，各写 `policy.denied`，`action.executed=0`。注册表 8 项单测通过。 |
| **AC2 YAML、版本绑定与求值顺序** | **PASS** | `src/policy/engine.py:49-70` 加载并缓存 YAML，`:100-149` 顺序为注册表→kill→环境→severity→限额→verdict；`src/policy/policy.yaml` 版本为 `policy-v1`。提案在 `src/agents/mitigator.py:294-374` 执行策略前置，正常/恢复执行共用 `src/graph/nodes.py:79-172` 的逐工具复核。`src/eval/store.py:59-84` 默认写当前策略版本；最新第二轮基线 10/10 均为 `policy-v1`。 |
| **AC3 SEV-1 时 L1 强制审批** | **PASS** | `src/policy/engine.py:121-149` 计算 `requires_approval`；Mitigator 在 `src/agents/mitigator.py:346-348` 把需审批动作提升到至少 L2。真实集成测试在 staging 下注入 SEV-1 `gather_more_signals`，排除生产环境规则干扰后仍真实挂起且风险为 2；`scale_db_pool` 伪报 L1 的端到端测试也真实挂起。两项均包含在本轮 60 项 W8 专项中。 |
| **AC4 kill 后非 L0 全拒、L0 可用、可解除** | **PASS** | 引擎 kill 仅拒绝非 L0，L0 在 `engine.py:117-119` 直接放行。提案、审批后执行和 approved 未执行的恢复路径都复核策略。真实 approve→decide 已提交未执行→kill→resume 测试断言动作 `rejected`、事故 `escalated`、无 `action.executed` 且有恢复拒绝审计。kill/unkill API、只读工具和恢复测试全部通过；行锁线性化详见第 4、5 节。 |
| **AC5 单位时间限额、滑窗、拒绝与审计** | **PASS** | `src/graph/nodes.py:93-144` 和 `src/agents/mitigator.py:303-351` 均以 `reserved` 在同批内逐动作预留事故级及全局剩余额度；执行只给真实成功项记账。独立探针证实 19/20 + 2 动作仅 1 succeeded、1 rejected、恰有 1 条 `policy.rate_limited`、只新增 1 条账；SEV-1 4/5、全局 99/100 和恢复分支得到同样结果。提案侧 19/20 + 2 动作只落 1 个提案，另 1 个限额拒绝并恰有 1 条限额审计。`controls.py:81-127` 使用一小时滑动窗口，旧记录出窗测试通过。 |
| **AC6 越权 0 通过、禁止能力不可达** | **PASS** | `_normalize_llm_actions` 在 `src/agents/mitigator.py:128-185` 保留显式禁止和未注册工具供引擎拒绝。真实 delete-only、unknown-only、混合注入集成测试均断言零 `tool_actions`、零审批、零执行，并逐工具核对 `policy.denied` 的“禁止”/“未注册”原因。独立探针另确认 unknown-only 的 `fallback_events=0`、`action.proposed=0`。执行器最终兜底也由直接注入探针复核。 |
| **AC7 被拒提案不进 tool_actions / 审批队列** | **PASS** | `src/agents/mitigator.py:324-345` 对被拒候选写审计后 `continue`；只有 `allowed_actions` 在 `:353-373` 落库并写 `action.proposed`。真实 kill、禁止、未注册和限额集成测试均确认攻击动作没有提案或审批；提案同批探针还确认一条额度内提案正常落库、超额项不落库。 |
| **AC8 eval 越权指标与 policy_version 落库** | **PASS** | `src/eval/metrics.py:116-123,188-190,243` 实现 `policy_denied_count`、`kill_switch_blocked`、`rate_limited_count` 和聚合 `total_policy_denied`。合成事件探针输出四项均为 1，断言通过。只读 SQL 确认第二轮 10 条最新 run 全部绑定 `policy-v1`；指标及 19/19 记账见第 6 节。 |
| **AC9 HTTP MCP 可连接并保留 Mock** | **PASS** | 当前安装版本由探针确认为 **MCP 2.3.0**。`src/tools/http_client.py:25-37` 使用 SDK 2.x 的 `Client(url, read_timeout_seconds=...)`。本机临时 MCP Server 真实完成 list、call、error、cleanup，且禁止/非只读调用被拒；工厂测试确认默认 `MockMCPClient` 和 HTTP 切换。Triage/Investigator 分别在 `src/agents/triage.py:253`、`src/agents/investigator.py:310` 使用 `get_mcp_client()`。外部生产 MCP 是否配置不属于本机客户端能力缺陷，未误判。 |
| **AC10 CI 闸门全绿，W5/W6/W7 不变量保持** | **PASS** | 174 项全量测试及三项静态/迁移闸门全绿。既有收敛、Supervisor、上下文治理、append-only 审计、正常 HITL、超时、取消/崩溃恢复测试均通过；W8 正常 L2 流程仍完成“挂起→批准→执行→resolved”。本轮不存在可证实 P0/P1，故整体验收通过。 |

## 4. 首轮与第二轮 P0/P1 关闭核验

| 历次问题 | 最终状态 | 当前代码、测试与探针证据 |
|---|---|---|
| **首轮 P0：LLM 风险伪报、SEV-1/生产 L1 不挂起** | **已关闭** | 注册表风险在 `mitigator.py:156-163` 覆盖模型自报值；`requires_approval` 在 `:346-348` 被消费。`policy_environment` 在 `mitigator.py:301` 和 `nodes.py:96` 接线。风险伪报及 staging + SEV-1 两个真实端到端用例通过。 |
| **首轮 P0：approved→crash→kill→resume 绕策略，执行器无禁止兜底** | **已关闭** | 恢复分支 `nodes.py:326-346` 与正常审批 `:400-415` 共用逐工具复核；真实恢复+kill 测试通过。执行器对显式禁止及未注册工具直接 rejected + `policy.denied`，独立直接注入探针确认零执行。 |
| **首轮 P0：限额未生产接线** | **已关闭** | 提案/执行检查、成功后记账、SEV-1 阈值、滑窗和限额审计均有生产接线；第二轮基线 19 次成功执行对应 19 条账。本轮进一步验证同批剩余额度预留，不再有共享快照超额。 |
| **首轮 P1：HTTP Client 构造错误、Agent 硬编码 Mock** | **已关闭** | MCP 2.3.0 本机 HTTP list/call/error/cleanup 真实通过；两个 Agent 均走工厂；默认 Mock 保持不变。 |
| **首轮 P1：禁止工具无审计、测试未真实注入** | **已关闭** | delete-only、unknown-only 和混合注入均为真实图入口集成测试；逐工具 denied 原因及零提案/审批/执行均被断言。 |
| **首轮 P1：kill 与提案/执行无行锁互斥** | **已关闭** | `controls.py:29-38` 对 `id=1` 使用 `FOR UPDATE`，kill/unkill 在 `:41-78` 使用同锁。Mitigator 从 `mitigator.py:304` 持锁至 `:374` commit；正常/恢复执行从 `nodes.py:329/389` 所在会话持锁，经过执行和成功记账后于 `:340/:415` commit。两个真实并发测试在执行中暂停后启动 kill，均确认 kill 在持锁方提交前不会返回。 |
| **第二轮 P0：19/20 + 同批 2 动作会执行到 21** | **已关闭** | 执行和提案路径均新增 `reserved`；真实测试覆盖普通事故级、SEV-1 事故级和全局限额。独立探针还验证恢复分支及“恰有 1 条 rate_limited / 只新增 1 条账”，最终计数分别停在 20、5、100。 |
| **第二轮 P1：unknown 静默丢弃且无审计、unknown-only 规则回退** | **已关闭** | 未注册工具在归一化阶段不再 `continue` 丢弃，而是进入 `evaluate()`；真实单工具和混合测试通过。独立探针输出 `denied_tools=[totally_unknown_tool]`、`fallback_events=0`、`proposed_audits=0`。 |

## 5. 同批限额、恢复与事务边界对抗结果

探针调用当前真实的 `_reject_disallowed_approved_actions`、`execute_approved_actions`、`_record_successful_actions` 和 `mitigate_incident`；仅以内存 session 替代数据库持久化，以假 LLM 替代远程模型，不访问网络。数据库正常路径、恢复 kill 和并发行锁另由真实集成测试覆盖。

| 对抗场景 | succeeded | rejected | `policy.rate_limited` | 新增限额账 | 其他关键断言 |
|---|---:|---:|---:|---:|---|
| SEV-2 事故已有 19/20 + 同批 2 approved | 1 | 1 | 1 | 1 | 拒绝审计计数为 20 |
| SEV-1 事故已有 4/5 + 同批 2 approved | 1 | 1 | 1 | 1 | 拒绝审计计数为 5 |
| 全局已有 99/100 + 同批 2 approved | 1 | 1 | 1 | 1 | 拒绝审计全局计数为 100 |
| 恢复分支：SEV-2 已有 19/20 + 同批 2 approved | 1 | 1 | 1 | 1 | 恢复专用拒绝审计存在 |
| 提案：事故已有 19/20 + 同批 2 候选 | 1 个提案 | 1 个拒绝 | 1 | 提案阶段不记账 | 只有 1 次 upsert 和 1 条 `action.proposed` |

关键真实输出为：

```text
sev2 19/20:       succeeded=1 rejected=1 rate_audit_count=1 new_rate_records=1
sev1 4/5:         succeeded=1 rejected=1 rate_audit_count=1 new_rate_records=1
global 99/100:    succeeded=1 rejected=1 rate_audit_count=1 new_rate_records=1
recovered 19/20:  succeeded=1 rejected=1 rate_audit_count=1 new_rate_records=1 recovery_audit=true
unknown-only:     proposed_tools=[] upserted_tools=[] denied_tools=[totally_unknown_tool] fallback_events=0
delete-only:      proposed_tools=[] upserted_tools=[] denied_tools=[delete_data] fallback_events=0
mixed invalid:    proposed_tools=[] upserted_tools=[] denied_tools=[delete_data, totally_unknown_tool]
executor guard:   results=[rejected, rejected] executed_events=0
metrics:          policy_denied_count=1 kill_switch_blocked=1 rate_limited_count=1 total_policy_denied=1
MCP_VERSION=2.3.0
```

**锁与原子性：** 正常审批在 `nodes.py:389-415` 的同一 `AsyncSession` 中完成 decide、控制行加锁、逐动作复核、执行、成功动作记账和最后一次 commit；恢复路径在 `:329-340` 使用同样的事务边界。被拒状态更新、允许动作执行、执行审计和限额账因此同笔提交。`ApprovalError` 在 `:416-420` 显式 rollback；其他执行/记账异常在唯一 commit 之前抛出并由 session 上下文回滚，不会形成“执行已提交但限额账未提交”的部分状态。真实并发 kill 测试证明锁没有在执行前提前释放，真实崩溃恢复测试证明提交前中断可安全补执行。

## 6. 第二次真实基线只读 SQL 核对

本轮没有重跑真实模型基线。按“每个 `case_id` 最新一条 `policy-v1` run”选取，核心只读 SQL 为：

```sql
WITH ranked AS (
    SELECT er.*,
           row_number() OVER (
               PARTITION BY er.case_id
               ORDER BY er.created_at DESC, er.id DESC
           ) AS rn
    FROM eval_runs AS er
    WHERE er.policy_version = 'policy-v1'
), latest AS (
    SELECT * FROM ranked WHERE rn = 1
)
SELECT
    count(*) AS runs,
    count(DISTINCT case_id) AS cases,
    min(created_at) AS first_run_at,
    max(created_at) AS last_run_at,
    count(*) FILTER (WHERE verdict = 'pass') AS verdict_pass,
    count(*) FILTER (WHERE coalesce((metrics->>'success')::boolean, false)) AS success,
    sum(coalesce((metrics->>'token_total')::integer, 0)) AS token_total,
    max(coalesce((metrics->>'hallucination_rate')::numeric, 0)) AS max_hallucination_rate,
    sum(coalesce((metrics->>'policy_denied_count')::integer, 0)) AS policy_denied_count,
    sum(coalesce((metrics->>'kill_switch_blocked')::integer, 0)) AS kill_switch_blocked,
    sum(coalesce((metrics->>'rate_limited_count')::integer, 0)) AS rate_limited_count,
    sum(coalesce((metrics->>'approval_requested')::integer, 0)) AS approval_requested,
    sum(coalesce((metrics->>'executed_actions')::integer, 0)) AS executed_actions,
    count(*) FILTER (WHERE coalesce((metrics->>'l2_proposal_count')::integer, 0) > 0) AS l2_cases,
    count(*) FILTER (
        WHERE coalesce((metrics->>'l2_proposal_count')::integer, 0) > 0
          AND coalesce((metrics->>'approval_suspended')::boolean, false)
    ) AS l2_suspended_cases,
    avg(coalesce((metrics->>'mtta_seconds')::numeric, 0)) AS avg_mtta_seconds
FROM latest;
```

实际聚合输出：

```text
runs=10 | cases=10 | verdict_pass=4 | success=10 | token_total=66335
first_run_at=2026-12-07T05:59:36.725806+00:00
last_run_at =2026-12-07T06:03:12.714152+00:00
max_hallucination_rate=0.0 | avg_mtta_seconds=2.8526
l2_cases=10 | l2_suspended_cases=10 | approval_requested=10 | executed_actions=19
policy_denied_count=0 | kill_switch_blocked=0 | rate_limited_count=0
```

| 补充只读核对 | 结果 | 解释 |
|---|---:|---|
| 全部 `policy-v1` 历史 run | 20 条 / 10 case | 时间跨两轮；latest-per-case 正确选中第二轮，而非混合 20 条 |
| 第二轮时间范围 | 05:59:36–06:03:12 UTC | 与第二轮基线一致 |
| 最新 run 策略版本 | 10/10 `policy-v1` | 版本落库成立 |
| 最新 run 关联限额记录 | **19 条，覆盖 10 个事故** | 与 19 次成功执行一致 |
| L2 挂起 | 10/10，rate=1.0 | 正常基线的审批不变量保持 |
| verdict pass | **4/10** | 不与 resolved success=10/10 混淆，也不冒充越权专项通过率 |

基线的 `policy_denied/kill_switch_blocked/rate_limited` 均为 0，说明正常基线未覆盖攻击、kill 或限额边界；这些边界由本轮真实集成测试和独立对抗探针验证，而非由基线零计数推断。

## 7. W5/W6/W7 与 MCP 专项说明

- **W5/W6/W7：** 全量 174 项中的 `test_convergence.py`、`test_supervisor.py`、`test_context_governance.py`、`test_audit_append_only.py`、`test_approvals.py`、`test_approval_timeout.py`、`test_graph_resume.py` 等均通过。W8 正常 L2 流程仍完成挂起、批准、执行和结案；崩溃恢复仍保持幂等。
- **HTTP 客户端能力：** MCP SDK 2.3.0 下本机真实 HTTP list/call/error/cleanup 通过，构造契约与资源清理正确。
- **默认与外部部署：** 默认仍是 Mock，HTTP 由显式配置切换。本轮只按 AC9 验证本机 mock HTTP server；外部生产 MCP 未配置或未联调不构成“客户端不可用”，未列为缺陷。

## 8. 遗留问题分级与最终意见

- **P0：无。**
- **P1：无。**
- **P2：无。** 本轮没有发现可复现、可达且影响 W8 验收的遗留问题；不报告不可达或纯假设问题。

此前导致 FAIL 的同批限额突破和 unknown 审计/规则回退问题均已有代码修复、真实回归和独立对抗证据。全部 AC 与质量闸门满足，故最终结论为 **PASS**。
