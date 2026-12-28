"""Turn a runtime failure into a short reason the person can act on. Never echoes raw exceptions."""

from __future__ import annotations

import re

_STATUS_429 = re.compile(r"(?:http|status|error|code|返回|[（(])\s*429\b|\b429\s*(?:too many|rate|quota|error)", re.I)
_STATUS_UPSTREAM = re.compile(
    r"(?:http|status|error|code|返回|[（(])\s*(?:500|502|503|504|529)\b|\b(?:500|502|503|504|529)\s*(?:internal|bad gateway|service unavailable|gateway|overloaded|error)",
    re.I,
)
_STATUS_AUTH = re.compile(
    r"(?:http|status|error|code|返回|[（(])\s*(?:401|403)\b|\b(?:401|403)\s*(?:unauthorized|forbidden|invalid|error)",
    re.I,
)

# Only match unambiguous upstream quota/billing error codes and phrases—never generic words
# like "insufficient", "balance", or "credit" that match disk/load-balancer/business errors.
QUOTA = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "quota exceeded",
    "quota_exceeded",
    "insufficient_balance",
    "insufficient balance",
    "account balance is insufficient",
    "credit balance is too low",
    "out of credits",
    "billing_hard_limit_reached",
    "额度不足",
    "额度用完",
    "额度已用完",
    "余额不足",
    "账户余额不足",
    "欠费",
)

NETWORK = (
    "timed out",
    "timeout",
    "econnreset",
    "connection dropped",
    "connection refused",
    "connection reset",
    "connection aborted",
    "connection closed",
    "socket hang up",
    "broken pipe",
    "remote protocol",
    "stream closed",
    "disconnected",
    "connecterror",
    "connect error",
    "network",
    "unreachable",
    "dns",
    "name or service",
    "temporarily unavailable",
    "eof occurred",
    "ssl",
    "name resolution",
    "nodename nor servname",
    "failed to resolve",
    "连接超时",
    "连不上",
    "域名解析",
    "连接被拒绝",
)
AUTH = (
    "unauthorized",
    "forbidden",
    "invalid api key",
    "invalid_api_key",
    "authentication_error",
    "authentication",
    "api key",
    "incorrect api key",
    "invalid key",
    "expired key",
    "密钥无效",
    "还没有填写密钥",
    "http 401",
    "http 403",
    "status 401",
    "status 403",
    "error 401",
    "error 403",
)
MODEL = (
    "model not found",
    "model_not_found",
    "model does not exist",
    "model not supported",
    "unknown model",
    "rate limit",
    "quota",
    "overloaded",
    "http 404",
    "http 429",
    "http 529",
    "http 503",
    "http 502",
)

MESSAGES = {
    "quota": "本轮因上游模型额度不足而中断，请核对当前工单与文件状态后，检查模型额度或切换模型再继续。",
    "rate_limit": "本轮因上游模型接口返回限流或额度受限（HTTP 429）而中断，请核对当前工单与文件状态后稍后重试或切换模型。",
    "upstream": "本轮因上游模型服务暂时不可用而中断，请核对当前工单与文件状态后稍后重试或切换模型。",
    "timeout": "模型响应超时，可点击重试；已保存的文件仍然保留",
    "context": "模型上下文已满，请点击整理上下文后继续",
    "budget": "本轮已达到执行预算，已停止；可检查当前文件后继续",
    "tool_timeout": "工具执行超时，已停止等待；请检查当前结果后重试",

    "network": "连不上服务，请检查网络后重试",
    "auth": "密钥无效或已失效，请到个人设置检查",
    "model": "上游模型暂时不可用（可能是限流、额度用完或模型名有误），请核对当前工单与文件状态后重试或切换模型。",
    "container": "云电脑容器当前不可用，请确认 Docker / Colima 与容器镜像正常后重试",
    "session": "会话上下文已自动重置，请点击「重试」继续",
    "protocol": "模型接口拒绝了请求格式（HTTP 422），请重试或切换模型。",
    "work_rule": "当前步骤未满足工单条件，请先补齐当前待办步骤的事实",
    "interrupted": "被中断，可重试",
    "internal": "服务暂时出错，这一轮没完成，可点重试",
    "stopped": "已停止，可点「重试」",
}


def classify(error) -> str:
    status = error.get("status_code") if isinstance(error, dict) else getattr(error, "status_code", None)
    text = (str(error) if error is not None else "").lower()
    name = error.__class__.__name__.lower() if isinstance(error, BaseException) else ""
    blob = f"{name} {text}"
    if isinstance(status, int):
        if status in (401, 403):
            return "auth"
        if status == 422:
            return "protocol"
        if status == 429:
            return "quota" if any(k in blob for k in QUOTA) else "rate_limit"
        if 500 <= status < 600:
            return "upstream"
    if re.search(r"\b(?:api error|http|status(?: code)?)[: ]+422\b|\b422 unprocessable (?:entity|content)\b", blob):
        return "protocol"
    if any(k in blob for k in ("context length", "context_length", "prompt is too long", "context window", "too many tokens")):
        return "context"
    if any(k in blob for k in ("turn_budget_exceeded", "max_budget", "max_turns")):
        return "budget"
    if any(k in blob for k in QUOTA):
        return "quota"
    if _STATUS_429.search(blob) or "rate limit" in blob or "rate_limit" in blob:
        return "rate_limit"
    if "overloaded" in blob or _STATUS_UPSTREAM.search(blob):
        return "upstream"
    if any(k in blob for k in ("timeout", "timed out")):
        return "timeout"
    if "containererror" in name or "云电脑容器" in text:
        return "container"
    if "session id" in blob and ("already in use" in blob or "not found" in blob):
        return "session"
    if "no conversation found" in blob:
        return "session"
    # Auth and model first; a bare "500" is a server error, not a network outage.
    if _STATUS_AUTH.search(blob) or any(key in blob for key in AUTH):
        return "auth"
    if any(key in blob for key in MODEL):
        return "model"
    if any(key in blob for key in NETWORK):
        return "network"
    return "internal"


def classify_probe(result: dict | None) -> str | None:
    """Map a settings.probe() result to a failure code. None means do not block the turn."""
    if not result or result.get("ok"):
        return None
    status = result.get("status")
    msg = str(result.get("message") or "")
    if status in (401, 403) or "还没有填写密钥" in msg or "密钥无效" in msg or "没有权限" in msg:
        return "auth"
    if status in (404, 429):
        return "model"
    if status and int(status) >= 500:
        return "internal"
    lowered = msg.lower()
    if any(key in lowered or key in msg for key in NETWORK) or "超时" in msg or "解析失败" in msg or "连接被拒绝" in msg:
        return "network"
    if "模型名" in msg or "接口地址" in msg:
        return "model"
    return None


def message_for(code: str) -> str:
    return MESSAGES.get(code) or MESSAGES["internal"]
