"""角色简报:滚动摘要 + top-k 相关证据摘要(已脱敏)。

设计(README §5、W6 spec §4.2):
- Specialist 每次激活都重建简报,不继承全量 transcript;
- 简报只含事故滚动摘要与该角色相关的 top-k 证据摘要,长度受每轮 token 预算约束;
- 证据摘要统一走 redactor,原始 artifact 内容不进上下文。
"""

import re
from dataclasses import dataclass
from typing import Any

from src.context.budget import estimate_tokens, fit_chars
from src.context.redactor import redact_text
from src.settings import get_settings

# 各角色默认证据条数:Supervisor 只做路由,不需要证据正文
ROLE_TOP_K: dict[str, int] = {
    "supervisor": 0,
    "triage": 5,
    "investigator": 6,
    "mitigator": 4,
    "comms": 2,
}
PER_ITEM_CHARS = 160
SUMMARY_CHARS = 200

_WORD = re.compile(r"[a-z0-9_]+")
_CJK = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class Brief:
    text: str
    evidence: list[dict[str, Any]]
    role: str
    top_k: int
    compressed: bool


def _features(text: str) -> set[str]:
    """轻量特征:ASCII 单词 + 中文单字/相邻双字,用于确定性相关性打分。"""
    lowered = (text or "").lower()
    features = set(_WORD.findall(lowered))
    chars = _CJK.findall(lowered)
    features.update(chars)
    features.update(chars[index] + chars[index + 1] for index in range(len(chars) - 1))
    return features


def _role_signals(state: dict[str, Any], role: str) -> str:
    """角色关注点:分诊疑似组件 + 摘要,止损角色再加主导假设。"""
    triage = state.get("triage") or {}
    parts = [
        str(state.get("summary") or ""),
        " ".join(str(item) for item in triage.get("suspected_components") or []),
        str(triage.get("impact_scope") or ""),
    ]
    if role == "mitigator":
        hypotheses = state.get("hypotheses") or []
        top = max(hypotheses, key=lambda item: float(item.get("confidence") or 0), default=None)
        if top:
            parts.append(str(top.get("text") or ""))
    if role == "comms":
        parts.extend(str(item.get("tool") or "") for item in state.get("proposed_actions") or [])
    return " ".join(parts)


def select_evidence(
    state: dict[str, Any],
    *,
    role: str,
    top_k: int | None = None,
    evidence: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """按角色相关性选 top-k 证据,并脱敏、截断单条摘要。

    相同分数保持原始顺序,保证测试与回放确定性。
    """
    items = evidence if evidence is not None else (state.get("evidence") or [])
    limit = ROLE_TOP_K.get(role, 3) if top_k is None else top_k
    if limit <= 0 or not items:
        return []

    signals = _features(_role_signals(state, role))
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for index, item in enumerate(items):
        text = f"{item.get('kind', '')} {item.get('source', '')} {item.get('summary', '')}"
        score = len(signals & _features(text))
        scored.append((float(score), index, item))
    scored.sort(key=lambda row: (-row[0], row[1]))

    picked: list[dict[str, Any]] = []
    for _, _, item in scored[:limit]:
        picked.append(
            {
                **item,
                "summary": redact_text(str(item.get("summary") or ""))[:PER_ITEM_CHARS],
            }
        )
    return picked


def render_evidence(evidence: list[dict[str, Any]]) -> str:
    """统一的证据渲染格式;Agent 提示词只消费这里的输出。"""
    lines = [
        f"- evidence_id={item.get('evidence_id')} kind={item.get('kind')} "
        f"source={item.get('source')}: {item.get('summary')}"
        for item in evidence
    ]
    return "\n".join(lines) or "- 暂无证据"


def _compose(summary: str, evidence: list[dict[str, Any]]) -> str:
    return f"事故摘要:{summary}\n证据:\n{render_evidence(evidence)}"


def build_brief(
    state: dict[str, Any],
    *,
    role: str,
    top_k: int | None = None,
    evidence: list[dict[str, Any]] | None = None,
    max_tokens: int | None = None,
) -> Brief:
    """构造角色简报;超预算时先减证据条数、再截断单条摘要,最后硬截断。"""
    budget = max_tokens if max_tokens is not None else get_settings().llm_round_token_budget
    picked = select_evidence(state, role=role, top_k=top_k, evidence=evidence)
    summary = redact_text(str(state.get("summary") or ""))[:SUMMARY_CHARS]
    total = len(picked)

    # 逐级压缩:单条 160 → 80 → 40 → 20 字,条数同步减半,直到落入预算
    for item_chars in (PER_ITEM_CHARS, 80, 40, 20):
        for count in _shrink_counts(total):
            items = [
                {**item, "summary": str(item.get("summary") or "")[:item_chars]}
                for item in picked[:count]
            ]
            text = _compose(summary, items)
            if estimate_tokens(text) <= budget:
                compressed = item_chars != PER_ITEM_CHARS or count != total
                return Brief(
                    text=text,
                    evidence=items,
                    role=role,
                    top_k=count,
                    compressed=compressed,
                )

    # 兜底:连一两条证据都放不下时,保留截断后的摘要,确保不超预算
    text = fit_chars(_compose(summary, []), budget)
    return Brief(text=text, evidence=[], role=role, top_k=0, compressed=True)


def _shrink_counts(total: int) -> list[int]:
    """待尝试的证据条数序列:原数 → 逐次减半 → 1。"""
    if total <= 0:
        return [0]
    counts: list[int] = []
    current = total
    while current >= 1:
        counts.append(current)
        if current == 1:
            break
        current = max(1, current // 2)
    return counts
