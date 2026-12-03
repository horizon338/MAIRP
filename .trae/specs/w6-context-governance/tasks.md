# W6 上下文治理完整 — 任务队列

> 执行顺序:redactor → briefer → retriever → token 预算 → 校验补测 → 基线 → 审查。
> 每个任务标注 Priority / Status,完成后填 Completion Evidence。
> 决策已确认:embedding 用确定性本地向量(可插拔,测试不出网);token 预算每 Agent 每轮 8000、每事故全局 80000。

## Task 1:redactor(脱敏)
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/context/redactor.py`:`redact_text` / `redact_value`,正则覆盖手机号、邮箱、身份证、
  银行卡、密码/secret/token/api key、Bearer/JWT、私钥块,替换为 `[REDACTED:<类型>]`。
- 接入点:`record_artifact` 写 summary、briefer 拼接证据摘要。
- 纯函数、无外部调用。

**TR**:
- rule: 各敏感模式命中后被替换为占位符;非敏感文本原样保留。
- rubric(AC1):PII/凭据/token 用例通过(阈值≥1)。

**Completion Evidence**:`src/context/redactor.py` 实现 8 类模式 + `redact_value` 递归(敏感键名整体脱敏);键名支持前缀/后缀/驼峰(`access_token` / `client_secret` / `SECRET_KEY` / `secretKey` / `private_key`)、JSON 引号键、中文键(`密码`/`口令`/`密钥`/`令牌`),引号内含空格的口令整体脱敏,残缺私钥块也整体脱敏;历史未脱敏摘要在幂等复用路径上再脱敏一次;`record_artifact` 写库前与复用路径均使用脱敏摘要。`tests/test_context_governance.py` 覆盖 13 项,全部通过。

---

## Task 2:briefer(角色简报)
**Priority**:high | **Status**:done

**实现**:
- 新建 `src/context/briefer.py`:`build_brief(state, *, role, top_k)`。
- 简报 = 滚动摘要 + top-k 相关证据摘要(已脱敏),不含全量 transcript。
- 各 Agent user prompt 构造迁移到 briefer,保持 LLM/rules 双路径行为不变。

**TR**:
- rule: 简报长度有界,不含其他 Agent 原始输出;构造长历史不膨胀。
- rubric(AC2):Specialist 简报不含全量 transcript(阈值≥1)。

**Completion Evidence**:`build_brief` 按角色 top-k(Supervisor 0 / Triage 5 / Investigator 6 / Mitigator 4 / Comms 2)选证据,超 `llm_round_token_budget` 时"减条数→截断单条(160/80/40/20)→硬截断"逐级压缩;Triage/Investigator/Mitigator/Comms 的 user prompt 已统一走简报(`triage-v2` / `investigator-v2` / `mitigator-v4` / `comms-v2`)。测试覆盖 40 条长历史不含 `FULL_TRANSCRIPT_MARKER`、证据条数受 top-k 约束、60 token 预算下 `compressed=True` 且 `estimate_tokens<=60`、敏感摘要脱敏。

---

## Task 3:retriever(pgvector 检索)
**Priority**:medium | **Status**:done

**实现**:
- Alembic 迁移:启用 `vector` 扩展,新增向量表(runbook 分块/历史事故/故障模式),含 embedding 列与 provenance。
- 新建 `src/context/retriever.py`:`similar(query_text, *, top_k=3)` 返回带 provenance 的摘要。
- embedding 可插拔;测试用确定性本地向量,不出网。
- Investigator 证据不足时可调用检索补充(只读,不改收敛逻辑)。

**TR**:
- rule: 相似查询返回 top-k 且带 provenance;无结果安全降级为空。
- rubric(AC3):检索带 provenance(阈值≥1)。

**Completion Evidence**:迁移 `0006_knowledge_chunks` 建 `knowledge_chunks`(vector(256) + provenance + sha256 唯一),`alembic check` 无漂移;`embed_text` 为 256 维 token 哈希确定性向量(L2 归一化);`similar` 用 `<=>` 余弦距离,`retrieve` 捕获 `SQLAlchemyError` 降级为空;`knowledge.py` 内置 6 条知识并由 bootstrap 幂等同步(第二次新增 0)。Investigator 在规则无 supported 假设时只读检索并写 `context.retrieval.completed` 审计,不进入证据链。`tests/test_retriever.py` 6 项全部通过。

---

## Task 4:token 预算与熔断
**Priority**:high | **Status**:done

**实现**:
- `settings` 新增每轮预算 + 每事故全局预算。
- 在 LLM 调用层统计每轮/累计 token(复用 llm.call.completed 记账)。
- 超每轮预算→强制压缩;超全局预算→escalate 转人工并写审计。
- 预算判定确定性、可单测;正常路径行为不变。

**TR**:
- rule: 超预算用例正确转人工;未超预算不受影响。
- rubric(AC4):超限压缩/再超转人工(阈值≥1)。

**Completion Evidence**:`settings.llm_round_token_budget=8000` / `llm_incident_token_budget=80000`;`src/context/budget.py` 提供确定性估算、`over_incident_budget`、`incident_token_usage`(汇总 `llm.call.completed` 的 prompt+completion);briefer 负责每轮压缩;Supervisor 达全局上限直接 `escalate(token_budget_exceeded)` 并写 `token.budget.exceeded`,不再发起新 LLM 调用。测试覆盖边界判定、审计汇总(非 LLM 事件不计)、超限转人工并落库审计(查询 `audit_log` 验证 `used_tokens`/`budget_tokens`)、未超限正常路由。

---

## Task 5:引用校验边界补测
**Priority**:low | **Status**:done

**实现**:
- 复核 `partition_claims`,补边界单测:空 evidence_ids、跨事故 id、非法 UUID。

**TR**:
- rule: 非法/跨事故/空 evidence_id 的 claim 不进 facts。
- rubric(AC5):引用校验完整(阈值≥1)。

**Completion Evidence**:`tests/test_context_governance.py` 新增 `test_partition_claims_boundaries` 与参数化 `test_partition_claims_drops_bad_ids`,覆盖合法保留、空列表、不存在 UUID、非法 UUID、跨事故 id;全部按预期进入 dropped。

---

## Task 6:真实基线 + 成本对比 + PLAN 更新
**Priority**:high | **Status**:done

**实现**:
- 跑真实 LLM 基线,记录幻觉率(≤2%)、token 成本。
- 产出治理前后 token 成本对比(同用例集)。
- 更新 PLAN_14_WEEKS.md 的 W6 段落与基线数据。

**TR**:
- rule: 幻觉率 ≤2%;成本对比数据落 PLAN。
- rubric(AC6/AC7):幻觉率达标 + 成本对比产出(阈值≥1)。

**Completion Evidence**:2026-12-03 DeepSeek 真实基线(与当前代码一致)10 用例:**10/10 resolved**,`max_hallucination_rate=0.00%`,total_tokens=65,449,`llm.fallback=0`,`token.budget.exceeded=0`;`agent_version` 全部为 `agents-v1+triage-v2+investigator-v2+supervisor-v3+mitigator-v4+comms-v2`;治理前后对比(W5 63,406 → W6 65,449,+3.22%)、9/10 墙钟达标(1 个 131.4s 模型延迟离群)与偏差说明已写入 `PLAN_14_WEEKS.md` W6 段。

---

## Task 7:独立审查
**Priority**:high | **Status**:done

**实现**:
- 派全新只读上下文子 Agent,依据 spec.md/tasks.md 逐条核对 AC1–AC8,生成 review.md。
- fail/有 P1 → 物化为待办修复后新一轮审查。

**TR**:
- rule: 全部 AC pass 且无 P0/P1 → PASS。
- rubric(AC8):CI 全绿 + 不破坏 W5 不变量(阈值≥1)。

**Completion Evidence**:共三轮独立审查。第一轮 FAIL(P1:带前缀凭据键漏脱敏)、第二轮 FAIL(P1:关键字+后缀/驼峰漏脱敏),均已修复并补回归;第三轮由全新只读上下文审查员独立复核源码、真实命令与只读 SQL,**结论 PASS**:AC1–AC8 全 pass,无 P0/P1,`pytest 104 passed`,基线 65,449 与 PLAN 逐格一致,W5 节点序列/resume/收敛断言未削弱;剩余 14 项 P2(不阻断)记录在 `review.md` 第 6 节,建议 W7 优先处理 Supervisor 摘要未脱敏与过度脱敏误伤两项。
