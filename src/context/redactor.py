"""上下文脱敏:纯函数、无外部调用,保证证据摘要不泄露 PII / 凭据。

只脱敏"进入上下文"的文本(摘要、简报),原始 artifact 内容保持原样便于溯源。
命中片段统一替换为 `[REDACTED:<类型>]`,同输入永远得到同输出。
"""

import re
from typing import Any

_PLACEHOLDER = "[REDACTED:{kind}]"

# 顺序有讲究:私钥块 / JWT / Bearer 先于通用凭据,身份证先于银行卡。
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
# 只有 BEGIN 没有 END 的残缺私钥块:吞掉到文本末尾,避免半截密钥泄露
_PRIVATE_KEY_OPEN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*\Z", re.DOTALL)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\b")
_BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
# 键名允许前缀/后缀/驼峰(access_token / client_secret / SECRET_KEY / secretKey /
# private_key / x-api-key 等);不能用 \b,因为 "_" 属于词字符,会吞掉 token 的边界。
# 关键字本身忽略大小写,后缀保持大小写敏感,避免把 tokenizer 这类普通单词误判。
_CREDENTIAL_KEYWORD = (
    r"(?i:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key"
    r"|密码|口令|密钥|令牌)"
)
_CREDENTIAL_SUFFIX = r"(?:(?:[_-][A-Za-z0-9]+)|(?:[A-Z][A-Za-z0-9]*))*s?"
# 值支持带引号(可含空格),避免 password="my secret" 只脱敏到第一个空格前半段
_CREDENTIAL_VALUE = r"(?:['\"][^'\"]*['\"]|[^\s'\",;]+)"
# JSON 形式的键会带闭合引号:{"access_token": "..."},键与分隔符之间要允许一个引号
_CREDENTIAL = re.compile(
    rf"(?<![A-Za-z0-9])(?P<key>(?:[A-Za-z0-9]+[_-])*{_CREDENTIAL_KEYWORD}{_CREDENTIAL_SUFFIX})"
    rf"(?P<keyquote>['\"]?)(?P<sep>\s*[:=]\s*){_CREDENTIAL_VALUE}"
)
_ID_CARD = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_BANK_CARD = re.compile(r"(?<!\d)\d{16,19}(?!\d)")
_SENSITIVE_KEY = re.compile(rf"^(?:[A-Za-z0-9]+[_-])*{_CREDENTIAL_KEYWORD}{_CREDENTIAL_SUFFIX}$")


def redact_text(text: str) -> str:
    """按固定顺序替换敏感片段;非敏感文本原样保留。"""
    if not text:
        return text
    result = _PRIVATE_KEY.sub(_PLACEHOLDER.format(kind="私钥"), text)
    result = _PRIVATE_KEY_OPEN.sub(_PLACEHOLDER.format(kind="私钥"), result)
    result = _JWT.sub(_PLACEHOLDER.format(kind="JWT"), result)
    result = _BEARER.sub(_PLACEHOLDER.format(kind="Bearer"), result)
    # 只替换值,保留键名,便于阅读时知道被脱敏的字段是什么
    result = _CREDENTIAL.sub(
        lambda match: (
            f"{match.group('key')}{match.group('keyquote')}{match.group('sep')}"
            f"{_PLACEHOLDER.format(kind='凭据')}"
        ),
        result,
    )
    result = _ID_CARD.sub(_PLACEHOLDER.format(kind="身份证"), result)
    result = _EMAIL.sub(_PLACEHOLDER.format(kind="邮箱"), result)
    result = _PHONE.sub(_PLACEHOLDER.format(kind="手机号"), result)
    result = _BANK_CARD.sub(_PLACEHOLDER.format(kind="银行卡"), result)
    return result


def redact_value(value: Any) -> Any:
    """递归脱敏 dict / list / tuple 中的字符串,其余类型原样返回。"""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, dict):
        redacted: dict[Any, Any] = {}
        for key, item in value.items():
            # 键名本身就是敏感字段时,值整体视为凭据,不依赖值里是否带 key=value 形式
            if (
                isinstance(key, str)
                and _SENSITIVE_KEY.match(key)
                and isinstance(item, str)
                and item
            ):
                redacted[key] = _PLACEHOLDER.format(kind="凭据")
            else:
                redacted[key] = redact_value(item)
        return redacted
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_value(item) for item in value)
    return value
