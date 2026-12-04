# W7「HITL 审批链路」第四轮独立审查报告

> 审查员:独立只读审查员(第四轮) · 日期:2026-12-04
> 审查范围:核验上一轮(第三轮)发现的 2 个 P1 是否已修复且无回归;逐条复核 AC1–AC10;红线守卫;CI 闸门;基线一致性。
> 审查方式:只读核验(实际跑命令 + 查库 + 代码走查),未修改任何源码 / 测试 / 配置,仅生成本文件。
> 上一轮结论:FAIL(P1-1 CI 红 / P1-2 崩溃恢复丢执行),本轮为修复后的复审。

---

## 1. 结论

**结论:PASS**

- **P0:无。** W7 四条红线(L2+ 提案 100% 挂起、审计 append-only 可还原、超时自动驳回 + 通知值班人、不破坏 W5/W6 收敛与审计不变量)在正常路径与崩溃恢复路径下均成立,未发现绕过审批的旁路。
- **遗留 P1:0 个。** 上一轮的 2 个 P1 均已修复并通过实测:
  - P1-1(CI `ruff format --check` 红):已修复,闸门转绿;
  - P1-2(崩溃恢复永久丢弃已批准未执行动作):已修复(decide+execute 单事务 + 执行不以 applied 门控 + 复用 latest 仅判 pending + 无待审请求补执行分支),并新增回归测试实证。
- **AC1–AC10 全部 PASS。** 全量测试 114 passed(上轮 113 + 新增 1 条崩溃恢复回归),alembic 无漂移,ruff check / format 双绿。
- 遗留 P2 × 2(均非阻塞,详见 §4):`approval_timeout` 图状态死代码;approvals 路由两条 409 边界缺专项单测。P2-1(虚假重挂)已随 P1-2 一并解决。

---

## 2. 本轮修复核验表(上一轮 P1)

### P1-1:`tests/test_eval_runner.py` 混合行尾导致 CI `ruff format --check` 失败 —— **已修复 ✅**

| 核验项 | 命令 | 实际输出 | 结果 |
|--------|------|----------|------|
| 格式闸门 | `uv run ruff format --check .` | `96 files already formatted` | **exit 0** |
| 静态检查 | `uv run ruff check .` | `All checks passed!` | **exit 0** |
| CI Lint 步骤 | [`.github/workflows/ci.yml` L37–L40](file:///D:/1/项目/MAIRP/.github/workflows/ci.yml#L37-L40) | 依次跑 `ruff check .` 与 `ruff format --check .` | 两步均绿 |

- 上一轮失败文件为 [tests/test_eval_runner.py](file:///D:/1/项目/MAIRP/tests/test_eval_runner.py)(W7 新增的 6 行断言混入 LF);本轮 `ruff format --check` 对全项目 96 个文件一次性通过(上轮为 94 文件 + 1 失败),行尾已统一,CI Lint 闸门转绿。
- 说明:`dev.ps1 -Task test` 脚本本身不含 ruff(ruff 在独立的 `lint` 任务),但 CI 的 Lint 步骤独立跑两项,现已全部 exit 0 → AC10 的「CI 闸门全绿」成立。

### P1-2:崩溃恢复窗口永久丢弃已批准未执行的动作 —— **已修复 ✅**

逐条核验声称的 5 项修复(均亲自读代码确认,不只信描述):

| # | 声称修复 | 代码证据 | 核验 |
|---|----------|----------|------|
| 1 | `latest_request` 复用改为仅当 `status=="pending"` 才复用 | [nodes.py L185](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L185):`pending_request = latest if latest and latest["status"] == "pending" else None` | ✅ 已决定请求不再被复用,消除虚假重挂(同时解决 P2-1) |
| 2 | decide + execute 合并到同一 `SessionFactory` 事务内提交 | [nodes.py `_suspend_and_resolve` L254–L268](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L254-L268):单个 session 内 `decide_approval` → `execute_approved_actions` → `commit()`;异常则 `rollback()` | ✅ 消除两提交间的崩溃窗口;执行失败整笔回滚,审批不最终化(fail-closed) |
| 3 | 执行不再以 `outcome.applied` 为门控 | [nodes.py L265–L267](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L265-L267):`execute_approved_actions` 无条件调用;[executor.py L79–L99](file:///D:/1/项目/MAIRP/src/approvals/executor.py#L79-L99) 只 `select status=="approved"`,已 `succeeded` 的动作不会被重选 | ✅ 天然幂等,「批准必执行」 |
| 4 | 新增「无待审请求」恢复分支:latest 已决定但有未执行 approved 动作时不再 `interrupt()`,直接补执行并按 latest 决策路由 | [nodes.py L209–L230](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L209-L230):`pending_request is None` 时执行 approved 动作 → `latest is None` 走 skipped;否则按 `latest.decision` 路由,不调用 interrupt | ✅ resume 值被安全丢弃(LangGraph 1.2.24 下 resume 后节点不调 interrupt 不报错,见回归测试断言 `not snap.interrupts`) |
| 5 | 新增回归测试 `test_approve_crash_then_recover_executes_action` | [tests/test_approvals.py L218–L261](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L218-L261) | ✅ 实测通过(见下) |

**回归测试实测输出:**

```
> uv run pytest tests/test_approvals.py::test_approve_crash_then_recover_executes_action -q
.                                                                        [100%]
1 passed in 2.35s
EXIT=0
```

该测试精确复现上一轮探针的崩溃场景并断言修复生效:挂起后**手动只提交 decide(approve)、不执行** → 动作停在 `approved`、无 `action.executed` 审计 → **resume 后不再挂起**(`assert not snap.interrupts`)→ 动作补执行到 `succeeded`、`executed_by=="executor:mock"` → `action.executed` 审计**恰好 1 条**(幂等)→ 事故 `resolved` → 四段审计链仍在(`proposed/requested/decided/executed`)。

**崩溃窗口消除的逻辑闭环:** 修复后 decide 与 execute 在同一事务提交,进程若在 commit 前被杀,两者**都不提交**(动作仍为 `pending_approval`)→ 重入时 `pending_request` 仍为 pending → 复用 request_id 再次 interrupt → 重新 decide+execute,fail-closed;若 commit 成功,则 approved 与 executed 同时落库,无中间态。回归测试模拟的是「旧代码两事务分离」下 decide 已单独提交的极端态,修复后即便落入该态也能通过恢复分支补执行,双保险。

---

## 3. AC 核验表(AC1–AC10)

| AC | 内容 | 结论 | 证据 |
|----|------|------|------|
| AC1 | L2+ 提案 100% 挂起;重启后仍挂起 | **PASS** | [nodes.py L180–193](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L180-L193) 入口先查 `pending_l2_actions`(过滤 `status=proposed & risk>=2`),有则建单 + interrupt,与 `require_approval` 无关 → 无旁路。测试:`test_l2_proposal_suspends_and_approve_executes`(挂起)、`test_resume_with_new_checkpointer_does_not_redo_nodes`、`test_crashed_run_keeps_approval_requirement`(新 pool 仍挂起)。均在 114 passed 内。 |
| AC2 | approve/reject/edit 三路;edit args 进执行;非法决策 422 | **PASS** | approve [test_approvals L52](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L52)、edit [L104](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L104)(断言 `row.args == edited_args`)、reject [L142](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L142)、terminate [L167](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L167);422 校验 [L203](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L203)(`unknown` 决策、edit 缺 `edited`)。 |
| AC3 | 批准后动作推进到 succeeded + 执行/结果审计(含恢复路径) | **PASS** | 正常路径 [test_approvals L80–L101](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L80-L101):`status=succeeded`、`executed_by=executor:mock`、审计链 ordered。**恢复路径**见 P1-2 回归测试:崩溃后补执行到 succeeded、恰好 1 条 executed 审计。✅ 上一轮此 AC 在恢复路径 FAIL,本轮已转 PASS。 |
| AC4 | 驳回/终止不执行动作,事故 escalated 且 resolved_at 为 None | **PASS** | [test_reject_escalates_without_execution L142](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L142):`phase=escalated`、`escalation_reason=approval_rejected`、动作 `rejected`、无 `action.executed`、`resolved_at is None`;[test_terminate L167](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L167):`approval_terminated` 同样不执行。 |
| AC5 | 超时自动驳回 + 通知值班人 + 图转升级 | **PASS** | [test_expired_approval_is_rejected_notified_and_escalated L33](file:///D:/1/项目/MAIRP/tests/test_approval_timeout.py#L33):过期 → `decision=reject applied=True` → 图 `phase=escalated`;审批 `rejected decided_by=system:timeout`;动作 `rejected`;1 条 notification(`recipient=oncall status=sent`);事故 escalated、resolved_at None;审计含 `approval.decided`(`approver=system:timeout source=timeout`)+ `notification.sent`。超时 sweeper 走恢复分支(已决定 → 不重挂 → 路由 reject → escalate),不丢通知。未过期用例 [L97](file:///D:/1/项目/MAIRP/tests/test_approval_timeout.py#L97) 不扫仍挂起。 |
| AC6 | SSE 推送 approval.requested 事件(真实 uvicorn) | **PASS** | `test_sse_pushes_approval_request_event`(真实 uvicorn + httpx 流式)在 114 passed 内;[sse.py](file:///D:/1/项目/MAIRP/src/api/sse.py) 按 `audit_log.id > last_seen` 增量推送。 |
| AC7 | pause/resume/terminate 语义与 409 边界 | **PASS** | [test_pause_only_at_approval_safe_point L184](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L184):未开始 pause → 409;挂起 pause → 200;重复 pause → 200 幂等。`test_resume_without_interrupt_returns_conflict`:未开始/已结束 resume → 409。terminate 挂起态 → 200 转升级(见 AC4)。 |
| AC8 | 回放 L2 提案 100% 挂起,自动批准后基线跑完(l2_suspend_rate) | **PASS** | `test_eval_runner` 单 case 断言 `l2_suspend_rate==1.0`、`approval_requested>=1`、`executed_actions>=1`;[runner.py `_auto_resume` L89–L105](file:///D:/1/项目/MAIRP/src/graph/runner.py#L89-L105) 仅在 `snapshot.interrupts` 存在时才 `Command(resume=approve)`,挂起事实先于批准落库 → 不绕过 interrupt。真实基线见 §5。 |
| AC9 | 一次完整事故四段审计链可按序还原 | **PASS** | 亲自查库(事故 `4cfee42a-1fd0-449d-a4fb-b5eda8af01b2`):`action.proposed`(15800/15801)→ `approval.requested`(15803)→ `approval.decided`(15804,approve)→ `action.executed`(15805/15807)→ `action.result`(15806/15808),id 严格递增;`action.proposed` 含 agent + prompt_version。单测 [test_approvals L84–L94](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L84-L94) 同样断言顺序。崩溃恢复测试也断言四段链未断。 |
| AC10 | CI 闸门全绿,不破坏 W5/W6 不变量 | **PASS** | `ruff check` / `ruff format --check` 双 exit 0(P1-1 修复);`alembic check` 无漂移;`pytest -q` 114 passed 含 W5 的 `test_graph_resume` / `test_convergence`(EXPECTED_SEQUENCE 不变量保留)与 `test_audit_append_only`(审计 append-only 触发器仍拒改写/删除);conftest 强制 `MAIRP_LLM_MODE=off` 不出网。CI yml Lint 步骤现已全绿。 |

**无回归确认:**
- 正常 approve 结案(AC3):`test_l2_proposal_suspends_and_approve_executes` 通过 ✅
- 多轮提案不虚假重挂:代码 `pending_request` 仅判 pending;查库基线 12 个事故每个 `approval.requested` 恰好 1 条,无重复 ✅
- 超时 sweeper 路径(AC5):通过恢复分支不重挂 → escalated,通知不丢 ✅
- 驳回/终止不执行(AC4):通过 ✅
- 审计链可还原(AC9):通过 ✅

---

## 4. 遗留问题清单(P2 / P3)

### P2-1(上一轮):`approval_gate` 复用已决定 `latest_request` 导致虚假重挂 —— **已解决(随 P1-2)**

[nodes.py L185](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L185) 现仅当 `latest["status"]=="pending"` 才复用;已决定请求走恢复分支,不再 interrupt。基线库无重复 `approval.requested`。**关闭,不再阻塞。**

### P2-2:超时与人工驳回在图状态中不可区分(`approval_timeout` 死代码)—— **仍存在,非阻塞**

- **位置:** [build.py L63–L67](file:///D:/1/项目/MAIRP/src/graph/build.py#L63-L67) 的 `_APPROVAL_ESCALATE_REASONS` 集合含 `"approval_timeout"`,但 [nodes.py `_route_after_gate` L301–L302](file:///D:/1/项目/MAIRP/src/graph/nodes.py#L301-L302) 只产出 `approval_rejected` / `approval_terminated`,从不设置 `approval_timeout`;[sweeper.py L25](file:///D:/1/项目/MAIRP/src/approvals/sweeper.py#L25) 的 `TIMEOUT_REASON="approval_timeout"` 仅用作 notification reason,不进入图状态。
- **证据:** 全仓 grep `approval_timeout` 仅出现在 build.py(集合)、sweeper.py(通知 reason)、settings.py / service.py(`approval_timeout_sec` 配置,合法)。超时测试 [test_approval_timeout L49](file:///D:/1/项目/MAIRP/tests/test_approval_timeout.py#L49) 断言图状态 `escalation_reason == "approval_rejected"`,印证超时在图状态层与人工驳回同值。
- **影响:** 审计层可区分(`approval.decided` 记 `approver=system:timeout source=timeout`),但图状态 `escalation_reason` 无法区分超时与人工驳回;下游若按图状态统计超时会误判。不影响当前功能与测试,build.py 中该集合项为死代码(名实不符)。
- **建议:** sweeper resume 时传入可区分的决策/原因,或在 approval_gate 按 `outcome` 的 `source/approver` 将超时映射为 `approval_timeout`,使 build.py 集合名实一致;或从集合中移除 `approval_timeout` 并在注释中说明「超时复用 approval_rejected,区分靠审计」。**不阻塞合并,记录待清理。**

### P2-3:approvals 路由两条 409 边界缺专项单测 —— **仍存在,非阻塞**

- **位置:** [approvals.py L38–L50](file:///D:/1/项目/MAIRP/src/api/routes/approvals.py#L38-L50) 两条 409 路径:① `find_pending_by_action` 为 None →「该动作没有等待中的审批请求」(L41);② `snapshot.interrupts` 的 request_id 与 DB 审批单不一致 →「审批请求已失效或图不在等待态」(L49)。代码完备,但无对应单测。
- **证据:** grep 测试目录 409 仅命中 [test_approvals L190](file:///D:/1/项目/MAIRP/tests/test_approvals.py#L190)(pause 未开始)与 [test_graph_resume L122/L135](file:///D:/1/项目/MAIRP/tests/test_graph_resume.py#L122)(resume 409),approvals 路由的两条 409 未覆盖。
- **建议:** 补两个轻量单测:对不存在 pending 的动作 POST 决策 → 409;图已推进后对旧 request_id 决策 → 409。**不阻塞合并,记录待补。**

### P3 / 其他
**无。**

---

## 5. 基线一致性核对

按 tasks.md Task 8 与 `PLAN_14_WEEKS.md` W7 段声明的数字,只读查库(`eval_runs`,取 `agent_version` 含 `mitigator-v4` 的最新 10 条)聚合(未重新出网跑 `--all`,仅读库):

| 指标 | 声明值(PLAN / Task 8) | 库内实测(最新 10 条聚合) | 一致 |
|------|-----------------------|---------------------------|------|
| 结案数 / 用例数 | 10 / 10 | runs=10, success=10 | ✅ |
| success_rate | 100% | 10/10 = 100% | ✅ |
| 幻觉率 | 0% | max_hallucination_rate = 0.0 | ✅ |
| 总 tokens | 65,399 | total_tokens = 65,399 | ✅ |
| l2_suspend_rate | 1.0 | l2_cases=10 / l2_suspended=10 = 1.0 | ✅ |
| approval_requested 总数 | 10 | total_approval_requested = 10 | ✅ |
| executed_actions 总数 | 18 | total_executed_actions = 18 | ✅ |
| 时间窗 | W7 基线 | oldest 2026-12-04 02:36 → newest 04:14 | ✅ |

**附加只读核对(无残留/无虚假重挂):**
- `tool_actions` 状态分布:`proposed 198 / rejected 1 / succeeded 19`,**无 `approved`、无 `pending_approval` 残留** → 库内不存在「已批准未执行」的卡住动作,崩溃丢执行问题在持久化数据中无遗留。
- 基线事故(创建于 2026-12-04 02:00 之后)逐个统计 `approval.requested`:12 个事故每个恰好 1 条,**无重复 approval.requested** → 多轮场景无虚假重挂;其中 1 个 escalated 事故(reject)exec=0,符合「驳回不执行」。

---

## 6. 总体评价

本轮复审确认上一轮的两个 P1 均已**正确且完整**修复,无回归:

1. **P1-1(CI 红)** 修复彻底:`ruff format --check` 对 96 文件全过、`ruff check` 全过,CI Lint 闸门由红转绿。属低级行尾问题,修复质量达标。
2. **P1-2(崩溃恢复丢执行)** 修复方案正确且有冗余保障:decide/execute 合单从事务根上消除崩溃窗口;执行去 `applied` 门控 + 执行器按 `status=approved` 过滤保证幂等;`latest` 复用判 `pending` 根除虚假重挂;新增「无待审请求」恢复分支兜底极端残留态,并由回归测试实证「resume 不重挂、补执行恰好 1 次、审计链不断」。这条修复与 W5/W6 一贯强调的 kill/resume 不变量一脉相承,且 fail-closed(执行失败整笔回滚)。

W7 主体工程质量稳固:真实 interrupt 挂起、四态决策、超时 sweeper、SSE 增量推送、审批指标与基线回放均落地并有测试覆盖;AC1–AC10 全绿;四条 HITL 红线在正常与恢复路径下均守得住;基线数字与 PLAN/tasks.md 完全一致。

遗留 P2 × 2 均为非阻塞的清理/补测项(`approval_timeout` 图状态死代码、approvals 409 缺单测),不影响功能正确性与 CI 闸门,可在后续迭代处理。

**最终判定:PASS,无遗留 P0/P1,建议合并。**
