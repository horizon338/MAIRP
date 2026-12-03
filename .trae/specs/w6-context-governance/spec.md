# W6 上下文治理完整 — 规格说明

## 1. 问题与背景

W3 落地了证据库(`src/context/evidence_store.py`:artifact 存储 + sha256 + 引用校验),
W5 完成了 Supervisor–Specialist 循环。但 README §5 定义的上下文治理仍缺四块:

- **脱敏缺失**:日志/告警里的 PII、凭据、token 会原样进入模型上下文(证据摘要未过滤)。
- **简报不规范**:Specialist 的上下文构造散在各 Agent 里,没有统一的"角色简报 = 事故摘要 + top-k 相关证据"
  重建机制,存在继承全量 transcript 的风险。
- **无检索层**:runbook、历史事故、已知故障模式无法相似检索,Investigator 只能靠当前事故的固定回放数据。
- **无 token 预算**:三 Agent 多轮调用(W5 基线单事故已达 6 万+ token)没有每轮/全局上限与熔断,
  长链路调查有成本失控风险。

W6 要把这四块补齐,形成完整的上下文治理闭环,且不破坏 W5 已建立的收敛/升级不变量。

## 2. 用户与目标

- **值班工程师**:证据摘要不泄露 PII/凭据;检索能引用相似历史事故辅助定位。
- **平台维护者**:每个 Specialist 的上下文可预测、可审计、有预算上限;token 成本可量化对比。
- **目标**:完成上下文治理的最小可用闭环 —— 脱敏、角色简报、pgvector 检索、token 预算熔断,
  并给出治理前后的成本对比与 PII 用例证据。

## 3. 已确认的关键决策(待用户确认)

> 以下为建议默认值,标注 ❓ 处需用户拍板后填入。

1. **脱敏位置**:在证据写入(`record_artifact` 生成 summary)与简报构造两处统一过 redactor,
   原始 artifact 内容保留原样(便于溯源),**只脱敏进上下文的部分**。
2. **embedding 方案**:测试/回放不出网,采用确定性本地向量(如基于 token 哈希的固定维度向量);
   真实模型 embedding 留待后续接真实检索时替换,接口保持可插拔。❓ 是否接受本地 mock 向量先行?
3. **token 预算默认值**:每 Agent 每轮预算 + 每事故全局预算均走 `settings` 可配;
   超限先强制压缩(截断证据摘要/减少 top-k),再超则 `escalate` 转人工。❓ 具体阈值需定。
4. **pgvector 新表**:W6 允许新增向量表/列(W5 的"不新增表"约束仅适用 W5);
   用 Alembic 迁移启用 `vector` 扩展(pgvector 镜像自带)。

## 4. 功能需求

### 4.1 redactor(脱敏)
- 新建 `src/context/redactor.py`,提供 `redact_text(text) -> str` 与 `redact_value(value)`。
- 覆盖模式(正则 + 占位符):手机号、邮箱、身份证、银行卡、密码/secret/token/api key、
  Bearer/JWT、私钥块。命中替换为 `[REDACTED:<类型>]`。
- 在 `record_artifact` 写 summary、以及 briefer 拼接证据摘要时调用。
- 确定性、无外部调用,纯函数可单测。

### 4.2 briefer(角色简报)
- 新建 `src/context/briefer.py`,提供 `build_brief(state, *, role, top_k) -> str`。
- 简报 = 事故滚动摘要 + 该角色相关的 top-k 证据摘要(evidence_id + 摘要,已脱敏),
  **不含全量 transcript、不含其他 Agent 的原始输出**。
- Supervisor 继续持滚动摘要;Specialist 每次激活重建简报,不继承历史对话。
- 各 Agent 的 user prompt 构造迁移到 briefer,保持现有 LLM/rules 双路径行为不变。

### 4.3 retriever(pgvector 检索)
- 新建 `src/context/retriever.py` + Alembic 迁移:启用 `vector` 扩展,新增向量存储
  (runbook 分块、历史事故摘要、已知故障模式),带 `embedding` 列与 `provenance`(source/fetched_at)。
- 提供 `similar(query_text, *, top_k=3) -> list[RetrievedChunk]`,返回带 provenance 的摘要。
- embedding 走可插拔接口;测试用确定性本地向量,不出网。
- Investigator 可在证据不足时调用检索补充历史相似事故(W6 先接只读检索,不改主流程收敛逻辑)。

### 4.4 token 预算与熔断
- 在 LLM 调用层统计每 Agent 每轮 token 与每事故累计 token(利用现有 `llm.call.completed` 的
  prompt/completion tokens 记账)。
- `settings` 新增每轮预算与全局预算;超每轮预算 → 强制压缩(截断证据/减 top-k)后重试;
  超全局预算 → `escalate` 转人工并写审计。
- 预算判定确定性、可单测;不改变正常路径行为。

### 4.5 引用校验完整(核对 W3 已有)
- 复核 `partition_claims`:无 evidence_id 或 evidence_id 不存在于本事故的 claim 一律不进 facts。
- 补齐边界用例(空 evidence_ids、跨事故 id、非法 UUID)。

## 5. 非功能约束

- 不破坏 W5 收敛/升级/拓扑不变量;`test_graph_resume`/`test_convergence` 序列断言保持。
- 测试不出网(`MAIRP_LLM_MODE=off` 走 rules + 本地向量)。
- ruff check/format + alembic check + pytest 全绿(`.\scripts\dev.ps1 -Task test`)。
- README.md 不可改;`.env` 不提交。

## 6. 验收标准(AC)

| AC | 内容 | 验证方式 |
|---|---|---|
| AC1 | PII/凭据/token 用例经 redactor 后不含原文,替换为占位符 | 单测覆盖各模式 + 端到端 PII 用例 |
| AC2 | Specialist 简报不含全量 transcript,只含滚动摘要 + top-k 脱敏证据 | briefer 单测 + 构造长历史验证简报有界 |
| AC3 | 检索返回 top-k 且每条带 provenance;无结果时安全降级 | retriever 单测 + 相似/无关查询用例 |
| AC4 | 超每轮预算触发压缩;超全局预算转人工并写审计 | 预算判定单测 + 构造超预算场景断言 escalate |
| AC5 | 引用校验:非法/跨事故/空 evidence_id 的 claim 不进 facts | partition_claims 边界单测 |
| AC6 | 幻觉率 ≤ 2%(沿用 eval max_hallucination_rate) | 真实基线报告 |
| AC7 | 产出治理前后 token 成本对比数据(同用例集) | 基线对比记录入 PLAN |
| AC8 | 全量 CI 闸门通过,不破坏 W5 不变量 | dev.ps1 -Task test |
