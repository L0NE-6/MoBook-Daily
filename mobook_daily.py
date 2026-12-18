#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MoBook Daily - 墨宝（MoBook）每日签到：多账号自动领取墨滴并回读确认。

流程：解析 JWT（userId/appId/domainId/orgId）→ 查询签到活动 → 未领则领取
→ 回读确认 checkinStatus==1 → 读取墨滴余额 → 输出中文报告。

成功判据以回读为准：领取接口返回 HTTP 200 不算成功，必须重新查询签到活动
确认 checkinStatus==1 才记为「本次签到」。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time
from email.utils import formatdate
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlencode

import requests

VERSION = "1.1.0"
BASE_URL = "https://api-gateway.shuwenda.com"
DEFAULT_TIMEOUT = 20.0
DEFAULT_RETRIES = 2
DEFAULT_DOMAIN_ID = "1000"
DEFAULT_ORG_ID = "1000"
BEIJING = timezone(timedelta(hours=8))
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

PATH_CHECKIN_ACTIVITY = "/activity/getUserCheckinActivity"
PATH_DAILY_CHECKIN = "/activity/dailyCheckin"
PATH_POINT_ACCOUNT = "/point/getUserPointAccount"

# 成长计划任务（mobook.me/growth-center）
PATH_TASK_LIST = "/activity/queryUserTaskList"
PATH_ADD_TASK = "/activity/addUserTask"
PATH_EARN_TASK = "/activity/earnUserTaskPoint"
PATH_SESSION_LIST_PAGE = "/chat/session_list_page"
PATH_NEW_SESSION = "/chat/new_session"
PATH_CHAT_SERVICE = "/chat/chat_service"
PATH_TRADE_CREATE = "/trade/order/create"
PATH_MY_SKILLS = "/skill-market/v1/public/get_my_skills"
PATH_USER_BY_ID = "/user/getUserById"
PATH_ACTIVE_STAT = "/activity/queryUserActiveStat"
PATH_ACTIVE_REWARDS = "/activity/queryUserActiveRewardList"
PATH_REDEEM_ACTIVE = "/activity/redeemUserActiveReward"

# 技能/数字专家安装所需的 productId（来自技能市场列表）
GROWTH_SKILL_PRODUCTS = {
    "[WORD]参考文献（页下注/文末）核查": {
        "product_id": 1461,
        "skill_id": 4739,
        "skill_code": "reference-word-reviser",
    },
    "[PDF]参考文献（页下注/文末）核查（PDF版）": {
        "product_id": 3382,
        "skill_id": 4740,
        "skill_code": "reference-pdf-reviser",
    },
    "对校（PDF文档比对）": {
        "product_id": 1260,
        "skill_id": 4769,
        "skill_code": "pdf-compare-unified",
    },
    "选题报告 AI生成": {
        "product_id": 1432,
        "skill_id": 4767,
        "skill_code": "book-proposal",
    },
}

GROWTH_EXPERT_PRODUCTS = {
    13: {"product_id": 0, "clone_code": "", "agent_code": "AI_CLAW"},
    16: {
        "product_id": 1653,
        "clone_code": "reviser-expert-1-0-45-1",
        "agent_code": "CHAT",
    },
    22: {
        "product_id": 3366,
        "clone_code": "book-xiaohongshu-promo-3-1-1-1",
        "agent_code": "CHAT",
    },
    35: {
        "product_id": 3396,
        "clone_code": "reviserchief-expert-1-0-1-1",
        "agent_code": "CHAT",
    },
    33: {
        "product_id": 3393,
        "clone_code": "digital-content-expert-1-2-0-1",
        "agent_code": "CHAT",
    },
}

MODE_RUN = "run"
MODE_QUERY = "query"
MODE_DRY_RUN = "dry_run"

_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")


class MoBookError(Exception):
    """MoBook 签到流程的基础异常。"""


class NetworkError(MoBookError):
    """网络请求失败（超时 / 连接错误）。"""


class ProtocolError(MoBookError):
    """HTTP 状态或响应结构不符合预期。"""


class AuthError(MoBookError):
    """token 无效或已过期（HTTP 401/403）。"""


class ApiError(MoBookError):
    """接口业务返回 code != 0。"""


@dataclass
class Account:
    token: str
    note: str = ""
    user_id: str = ""
    app_id: str = ""
    domain_id: str = ""
    org_id: str = ""
    source: str = ""
    bot_id: str = ""
    bot_token: str = ""
    api_key: str = ""


@dataclass
class CheckinInfo:
    activity_id: int
    activity_name: str
    start_time: str
    end_time: str
    daily_point: float
    checkin_status: int
    checkin_days: int
    total_points: float


@dataclass
class AccountResult:
    index: int
    note: str
    user_id: str
    app_id: str
    token_hint: str
    outcome: str = "failed"
    ok: bool = False
    message: str = ""
    activity_id: Optional[int] = None
    activity_name: str = ""
    start_time: str = ""
    end_time: str = ""
    daily_point: float = 0
    checkin_status_before: Optional[int] = None
    checkin_days_before: Optional[int] = None
    total_points_before: Optional[float] = None
    checkin_status_after: Optional[int] = None
    checkin_days_after: Optional[int] = None
    total_points_after: Optional[float] = None
    balance: Optional[float] = None
    balance_error: str = ""
    growth: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "index": self.index,
            "note": self.note,
            "userId": self.user_id,
            "appId": self.app_id,
            "token": self.token_hint,
            "outcome": self.outcome,
            "ok": self.ok,
            "message": self.message,
            "activity": {
                "id": self.activity_id,
                "name": self.activity_name,
                "startTime": self.start_time,
                "endTime": self.end_time,
                "dailyPoint": self.daily_point,
            }
            if self.activity_id is not None
            else None,
            "before": {
                "checkinStatus": self.checkin_status_before,
                "checkinDays": self.checkin_days_before,
                "totalPoints": self.total_points_before,
            }
            if self.checkin_status_before is not None
            else None,
            "after": {
                "checkinStatus": self.checkin_status_after,
                "checkinDays": self.checkin_days_after,
                "totalPoints": self.total_points_after,
            }
            if self.checkin_status_after is not None
            else None,
            "balance": self.balance,
            "balanceError": self.balance_error or None,
            "growth": self.growth,
        }


# ---------------------------------------------------------------------------
# 工具函数：数字格式化、脱敏、JWT 解析
# ---------------------------------------------------------------------------


def _to_number(value: Any, default: float = 0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return int(num) if num.is_integer() else num


def _fmt_num(value: Any) -> str:
    return str(_to_number(value))


def token_hint(token: str) -> str:
    """只显示 token 的前 6 位与后 4 位，绝不输出完整 token。"""
    text = (token or "").strip()
    if len(text) < 16:
        return "[token]"
    return "%s…%s" % (text[:6], text[-4:])


def redact(value: Any, secrets: Iterable[str] = ()) -> str:
    """把已知 token 与任何 JWT 形态的串替换成 [token]。"""
    text = "" if value is None else str(value)
    for secret in secrets:
        secret = (secret or "").strip()
        if len(secret) >= 8:
            text = text.replace(secret, "[token]")
    return _JWT_RE.sub("[token]", text)


def decode_jwt_payload(token: str) -> Dict[str, Any]:
    """解出 JWT 的 payload（不校验签名）；失败返回空 dict。"""
    try:
        parts = (token or "").strip().split(".")
        if len(parts) < 2:
            return {}
        segment = parts[1] + "=" * (-len(parts[1]) % 4)
        raw = base64.urlsafe_b64decode(segment.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def resolve_identity(account: Account) -> Tuple[str, str, str, str]:
    """返回 (userId, appId, domainId, orgId)：JWT payload 优先，账号 JSON 兜底。"""
    payload = decode_jwt_payload(account.token)
    user_id = str(payload.get("userId") or payload.get("uid") or account.user_id or "").strip()
    app_id = str(payload.get("appId") or account.app_id or "").strip()
    domain_id = str(payload.get("domainId") or account.domain_id or DEFAULT_DOMAIN_ID).strip()
    org_id = str(payload.get("orgId") or account.org_id or DEFAULT_ORG_ID).strip()
    return user_id, app_id, domain_id, org_id


# ---------------------------------------------------------------------------
# 账号加载：环境变量 MOBOOK_TOKENS / --dir 总库目录
# ---------------------------------------------------------------------------


def _looks_like_token(value: str) -> bool:
    text = (value or "").strip()
    if not text:
        return False
    return text.count(".") >= 2 or len(text) >= 32


def _account_from_mapping(obj: Dict[str, Any], source: str) -> Account:
    token = ""
    for key in ("token", "access_token", "accessToken", "tk"):
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            token = value.strip()
            break
    if not token:
        for outer, inner in (("pluginAuth", "access"), ("authorizeResult", "access")):
            node = obj.get(outer)
            if isinstance(node, dict):
                value = node.get(inner)
                if isinstance(value, str) and value.strip():
                    token = value.strip()
                    break
    note = str(obj.get("name") or obj.get("note") or obj.get("userId") or "").strip()
    bot_id = obj.get("botId")
    if bot_id in (None, ""):
        bot_id = obj.get("bot_id")
    bot_token = obj.get("botToken")
    if not isinstance(bot_token, str) or not bot_token.strip():
        bot_token = obj.get("bot_token")
    if not isinstance(bot_token, str) or not bot_token.strip():
        plugin_auth = obj.get("pluginAuth")
        if isinstance(plugin_auth, dict):
            meta = plugin_auth.get("metadata")
            if isinstance(meta, dict):
                bot_token = meta.get("botToken") or bot_token
                if bot_id in (None, ""):
                    bot_id = meta.get("botId")
    return Account(
        token=token,
        note=note,
        user_id=str(obj.get("userId") or obj.get("uid") or "").strip(),
        app_id=str(obj.get("appId") or "").strip(),
        domain_id=str(obj.get("domainId") or "").strip(),
        org_id=str(obj.get("orgId") or "").strip(),
        source=source,
        bot_id="" if bot_id is None else str(bot_id).strip(),
        bot_token=bot_token.strip() if isinstance(bot_token, str) else "",
        api_key=str(obj.get("apiKey") or obj.get("api_key") or "").strip(),
    )


def parse_accounts_env(raw: str) -> List[Account]:
    """解析 MOBOOK_TOKENS：每行一个，支持裸 token / 整段账号 JSON / 备注:token。"""
    text = (raw or "").strip()
    if not text:
        return []
    # 整段账号 JSON（单行或多行格式化 JSON）
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            account = _account_from_mapping(obj, "env-json")
            return [account] if account.token else []
    accounts: List[Account] = []
    for line in text.splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if text.startswith("{"):
            try:
                obj = json.loads(text)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                account = _account_from_mapping(obj, "env-json")
                if account.token:
                    accounts.append(account)
                continue
        if text.lower().startswith("bearer "):
            text = text[7:].strip()
        note = ""
        token = text
        if ":" in text:
            left, right = text.split(":", 1)
            right = right.strip()
            if right.lower().startswith("bearer "):
                right = right[7:].strip()
            if _looks_like_token(right) and not _looks_like_token(left.strip()):
                note, token = left.strip(), right
        if token:
            accounts.append(Account(token=token, note=note, source="env"))
    return accounts


def load_accounts_from_dir(directory: str) -> List[Account]:
    """从总库目录读取 *.json（token / userId / appId / orgId / name）。"""
    if not os.path.isdir(directory):
        raise MoBookError("账号目录不存在：%s" % directory)
    accounts: List[Account] = []
    for name in sorted(os.listdir(directory)):
        if not name.lower().endswith(".json"):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as handle:
                obj = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(obj, dict):
            continue
        account = _account_from_mapping(obj, path)
        if not account.token:
            continue
        if not account.note:
            account.note = os.path.splitext(name)[0]
        accounts.append(account)
    return accounts


# ---------------------------------------------------------------------------
# 请求构造与接口调用
# ---------------------------------------------------------------------------


def build_query(account: Account, app_id_override: str = "") -> str:
    user_id, app_id, domain_id, org_id = resolve_identity(account)
    if app_id_override:
        app_id = str(app_id_override)
    return urlencode(
        [
            ("_orgId", org_id),
            ("_domainId", domain_id),
            ("_appId", app_id),
            ("_userId", user_id),
        ]
    )


def build_headers(token: str, platform: str = "web") -> Dict[str, str]:
    return {
        "authorization": token,
        "session_id": token,
        "content-type": "application/json",
        "accept": "application/json, text/plain, */*",
        "platform": platform,
        "source_system": "dcg-agent-web",
        "locale": "zh-CN",
        "user-agent": USER_AGENT,
        "referer": "https://mobook.me/",
    }


def api_post(
    session: Any,
    path: str,
    account: Account,
    body: Dict[str, Any],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    platform: str = "web",
    app_id_override: str = "",
) -> Any:
    """POST 到 api-gateway 并返回 data；code != 0 / 401 / 非 2xx 均抛异常。"""
    url = "%s%s?%s" % (BASE_URL, path, build_query(account, app_id_override))
    headers = build_headers(account.token, platform)
    attempts = max(0, int(retries)) + 1
    last_error: Optional[BaseException] = None
    for attempt in range(attempts):
        try:
            response = session.post(url, json=body, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise NetworkError("网络请求失败：%s" % redact(exc, [account.token])) from exc
        status = int(getattr(response, "status_code", 0) or 0)
        if status in (401, 403):
            raise AuthError("鉴权失败（HTTP %d）：token 无效或已过期" % status)
        if status >= 500:
            last_error = ProtocolError("服务端异常（HTTP %d）" % status)
            if attempt + 1 < attempts:
                time.sleep(0.5 * (attempt + 1))
                continue
            raise last_error
        if status >= 400:
            raise ProtocolError("接口返回异常状态（HTTP %d）" % status)
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProtocolError("接口响应不是合法 JSON") from exc
        if not isinstance(payload, dict):
            raise ProtocolError("接口响应格式异常（不是 JSON 对象）")
        code = payload.get("code")
        if code not in (0, "0", None):
            message = payload.get("message") or payload.get("msg") or ""
            detail = "：%s" % redact(message, [account.token]) if message else ""
            raise ApiError("接口返回 code=%s%s" % (code, detail))
        return payload.get("data")
    raise NetworkError("网络请求失败：%s" % redact(last_error, [account.token]))


def fetch_checkin_activity(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> Optional[CheckinInfo]:
    """查询本期签到活动；无活动 / 活动已结束返回 None。"""
    user_id, app_id, _, _ = resolve_identity(account)
    if not user_id or not app_id:
        raise ProtocolError("token 中缺少 userId/appId，无法查询签到活动")
    try:
        uid_num, app_num = int(user_id), int(app_id)
    except ValueError as exc:
        raise ProtocolError("token 中 userId/appId 不是数字：userId=%s appId=%s" % (user_id, app_id)) from exc
    data = api_post(
        session,
        PATH_CHECKIN_ACTIVITY,
        account,
        {"userId": uid_num, "appId": app_num, "_appId": app_num},
        timeout=timeout,
        retries=retries,
    )
    if not isinstance(data, dict):
        raise ProtocolError("签到活动接口未返回 data")
    activity = data.get("activity")
    if not isinstance(activity, dict) or activity.get("activityId") is None:
        return None
    stat = data.get("checkinStat")
    stat = stat if isinstance(stat, dict) else {}
    rule = data.get("activityRule")
    rule = rule if isinstance(rule, dict) else {}
    benefit = rule.get("benefit") or rule.get("activityBenefit")
    benefit = benefit if isinstance(benefit, dict) else {}
    return CheckinInfo(
        activity_id=int(_to_number(activity.get("activityId"))),
        activity_name=str(activity.get("activityName") or "").strip(),
        start_time=str(activity.get("startTime") or ""),
        end_time=str(activity.get("endTime") or ""),
        daily_point=_to_number(benefit.get("point")),
        checkin_status=int(_to_number(stat.get("checkinStatus"))),
        checkin_days=int(_to_number(stat.get("checkinDays"))),
        total_points=_to_number(stat.get("totalPoints")),
    )


def claim_checkin(
    session: Any,
    account: Account,
    activity_id: int,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> Any:
    """领取今日签到；返回值只作回执，是否成功以回读为准。"""
    user_id, _, _, _ = resolve_identity(account)
    try:
        uid_num = int(user_id)
    except ValueError as exc:
        raise ProtocolError("userId 不是数字：%s" % user_id) from exc
    return api_post(
        session,
        PATH_DAILY_CHECKIN,
        account,
        {"userId": uid_num, "activityId": int(activity_id)},
        timeout=timeout,
        retries=retries,
    )


def fetch_point_balance(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> float:
    """读取墨滴余额（pointAmount）。"""
    user_id, _, _, _ = resolve_identity(account)
    try:
        uid_num = int(user_id)
    except ValueError as exc:
        raise ProtocolError("userId 不是数字：%s" % user_id) from exc
    data = api_post(
        session,
        PATH_POINT_ACCOUNT,
        account,
        {"accountType": "10", "userId": uid_num},
        timeout=timeout,
        retries=retries,
    )
    if not isinstance(data, dict) or data.get("pointAmount") is None:
        raise ProtocolError("余额接口未返回 pointAmount")
    return _to_number(data.get("pointAmount"))


# ---------------------------------------------------------------------------
# 成长计划任务（专家对话 / 技能使用 / 定时任务 / 领取墨滴 / 活跃奖励）
# ---------------------------------------------------------------------------


def _growth_condition(task: Dict[str, Any]) -> Dict[str, Any]:
    rule = task.get("activityRule") if isinstance(task, dict) else None
    rule = rule if isinstance(rule, dict) else {}
    cond = rule.get("condition")
    if isinstance(cond, dict):
        return cond
    raw = rule.get("conditionJson")
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return {}


def _growth_rule_type(task: Dict[str, Any]) -> int:
    rule = task.get("activityRule") if isinstance(task, dict) else None
    if not isinstance(rule, dict):
        return 0
    return int(_to_number(rule.get("ruleType")))


def _growth_status(task: Dict[str, Any]) -> int:
    rec = task.get("userTaskRecord") if isinstance(task, dict) else None
    if not isinstance(rec, dict):
        return 0
    return int(_to_number(rec.get("status")))


def _growth_ext(task: Dict[str, Any]) -> Dict[str, Any]:
    rec = task.get("userTaskRecord") if isinstance(task, dict) else None
    if not isinstance(rec, dict):
        return {}
    ext = rec.get("ext")
    return ext if isinstance(ext, dict) else {}


def _growth_uid(account: Account) -> int:
    user_id, _, _, _ = resolve_identity(account)
    try:
        return int(user_id)
    except ValueError as exc:
        raise ProtocolError("userId 不是数字：%s" % user_id) from exc


def fetch_growth_tasks(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> List[Dict[str, Any]]:
    data = api_post(
        session,
        PATH_TASK_LIST,
        account,
        {"userId": _growth_uid(account), "platform": "web"},
        timeout=timeout,
        retries=retries,
    )
    if not isinstance(data, list):
        return []
    return [t for t in data if isinstance(t, dict)]


def ensure_growth_chat_session(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> int:
    uid = _growth_uid(account)
    bot_id = int(_to_number(account.bot_id))
    try:
        data = api_post(
            session,
            PATH_SESSION_LIST_PAGE,
            account,
            {"offset": 0, "size": 1, "bot_id": bot_id, "_userId": uid},
            timeout=timeout,
            retries=retries,
        )
        if isinstance(data, list) and data:
            sid = int(_to_number(data[0].get("session_id")))
            if sid > 0:
                return sid
    except MoBookError:
        pass
    try:
        data = api_post(
            session,
            PATH_NEW_SESSION,
            account,
            {
                "agent_id": 13,
                "agent_type": "mobook",
                "bot_id": bot_id,
                "bot_token": account.bot_token,
                "_userId": uid,
            },
            timeout=timeout,
            retries=retries,
        )
        if isinstance(data, dict):
            sid = int(_to_number(data.get("session_id")))
            if sid > 0:
                return sid
    except MoBookError:
        pass
    return 0


def send_growth_chat(
    session: Any,
    account: Account,
    session_id: int,
    *,
    agent_id: int = 13,
    agent_code: str = "AI_CLAW",
    clone_code: str = "",
    skills: Optional[List[Dict[str, Any]]] = None,
    text: str = "",
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> Any:
    uid = _growth_uid(account)
    message: Dict[str, Any] = {
        "text": text,
        "human_input_text": text,
        "files": [],
        "review_revision_scope": [],
        "corpus": [],
    }
    if skills:
        message["skills_scope"] = skills
    body = {
        "session_id": int(session_id or 0),
        "options": {"thinking": 0, "networking": 1},
        "message": message,
        "attachments": [],
        "agent_id": int(agent_id),
        "agent_clone_code": clone_code,
        "agent_code": agent_code,
        "bot_id": int(_to_number(account.bot_id)),
        "bot_token": account.bot_token,
        "_userId": uid,
    }
    return api_post(
        session, PATH_CHAT_SERVICE, account, body, timeout=timeout, retries=retries
    )


def get_growth_user_name(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> str:
    try:
        data = api_post(
            session,
            PATH_USER_BY_ID,
            account,
            {"_userId": _growth_uid(account)},
            timeout=timeout,
            retries=retries,
        )
        if isinstance(data, dict):
            return str(data.get("name") or "").strip()
    except MoBookError:
        pass
    return ""


def install_growth_product(
    session: Any,
    account: Account,
    product_id: int,
    user_name: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> bool:
    if not product_id:
        return True
    try:
        api_post(
            session,
            PATH_TRADE_CREATE,
            account,
            {
                "botToken": account.bot_token,
                "userName": user_name or "",
                "productId": int(product_id),
                "operationType": "install",
                "agentId": 13,
                "_userId": _growth_uid(account),
            },
            timeout=timeout,
            retries=retries,
        )
        return True
    except MoBookError:
        return False



# ── 成长计划深度任务动作（对齐网页端 / 桌面端协议）────────────────────────

PATH_MESSAGE_LIST = "/chat/message_list_by_session_id"
PATH_UPLOAD_FILE = "/chat/upload_file"
PATH_GET_STS = "/user/getStsTokenByAsync"
PATH_MY_AGENTS = "/skill-market/v1/user_expert/get_my_agents"
PATH_BOT_LIST = "/organization/getBotListV3"
PATH_SEARCH_LIBRARIES = "/resource/searchMyLibraries"
PATH_CREATE_LIBRARY = "/resource/createUpdateLibrary"
PATH_ADD_CONTENT = "/resource/addContent"
PATH_ADD_NOTE = "/resource/addNote"
PATH_START_ASR = "/media/startRealtimeTranscription"
PATH_UPDATE_ASR = "/media/updateRealtimeTranscription"
PATH_PAUSE_ASR = "/media/pauseRealtimeTranscription"
PATH_STOP_ASR = "/media/stopRealtimeTranscription"
PATH_NOTE_SUMMARY = "/resource/getNoteLiveSummarySnapshot"
PATH_INSERT_ANNOTATION = "/reviser/insert_annotation"
MEDIA_GATEWAY_V3 = "https://model-gateway.shuwenda.com/v3"
ONE_PX_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _meta(account: Account, app_id: str = "") -> Dict[str, int]:
    user_id, app_id0, domain_id, org_id = resolve_identity(account)
    return {
        "_orgId": int(_to_number(org_id) or 1000),
        "_domainId": int(_to_number(domain_id) or 1000),
        "_appId": int(_to_number(app_id or app_id0) or 40),
        "_userId": int(_to_number(user_id)),
    }


def _sample_pdf_bytes(text: str) -> bytes:
    lines = re.findall(r".{1,60}", str(text)) or ["test"]
    content = "BT /F1 14 Tf 50 750 Td " + " ".join(
        ("" if i == 0 else "0 -20 Td ") + "(" + re.sub(r"[()\\]", "", line) + ") Tj"
        for i, line in enumerate(lines)
    ) + " ET"
    objs = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        "<< /Length %d >>\nstream\n%s\nendstream" % (len(content.encode("latin1")), content),
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = "%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs):
        offsets.append(len(out.encode("latin1")))
        out += "%d 0 obj\n%s\nendobj\n" % (i + 1, obj)
    xref = len(out.encode("latin1"))
    out += "xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += "%010d 00000 n \n" % off
    out += "trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, xref)
    return out.encode("latin1")


def _upload_oss(session: Any, account: Account, data: bytes, name: str, mime: str = "application/octet-stream", is_private: int = 0, timeout: float = DEFAULT_TIMEOUT) -> Dict[str, str]:
    sts = api_post(session, PATH_GET_STS, account, {"sourceFileName": name, "isPrivate": is_private}, timeout=timeout)
    date = formatdate(usegmt=True)
    canonical = "/" + str(sts["bucket"]) + "/" + str(sts["uploadDir"]) + str(sts["ossFileKey"])
    oss_headers = "x-oss-security-token:" + str(sts["tempSecurityToken"]) + "\n"
    signing = "\n".join(["PUT", "", mime, date, oss_headers + canonical])
    sig = base64.b64encode(hmac.new(str(sts["tempAccessKeySecret"]).encode(), signing.encode(), hashlib.sha1).digest()).decode()
    url = str(sts["protocol"]) + "://" + str(sts["endPoint"]) + "/" + str(sts["uploadDir"]) + str(sts["ossFileKey"])
    resp = session.put(url, data=data, headers={"content-type": mime, "date": date, "x-oss-security-token": str(sts["tempSecurityToken"]), "authorization": "OSS " + str(sts["tempAccessKeyId"]) + ":" + sig}, timeout=60)
    if int(getattr(resp, "status_code", 0) or 0) >= 400:
        raise ProtocolError("OSS 上传失败（HTTP %d）" % resp.status_code)
    return {"url": url, "key": str(sts["uploadDir"]) + str(sts["ossFileKey"])}


def _assistant_text(rows: Any) -> Tuple[str, bool]:
    replies = [m for m in (rows or []) if isinstance(m, dict) and int(_to_number(m.get("message_type"))) == 2]
    text = ""
    final = False
    for row in replies:
        try:
            parsed = json.loads(str(row.get("message_content") or "{}"))
            piece = str(parsed.get("text") or "").strip()
            if piece:
                text = piece
        except Exception:
            pass
        if str(row.get("state") or "") == "final":
            final = True
    return text, final


def _list_session_messages(session: Any, account: Account, session_id: int, agent_id: int, timeout: float = DEFAULT_TIMEOUT) -> Any:
    data = api_post(session, PATH_MESSAGE_LIST, account, {**_meta(account), "session_id": session_id, "last_message_id": 0, "limit": 20, "agent_id": agent_id, "bot_id": int(_to_number(account.bot_id))}, timeout=timeout)
    return data if isinstance(data, list) else []


def _settle_session(session: Any, account: Account, session_id: int, agent_id: int, timeout_s: float = 30.0) -> bool:
    started = time.time()
    while time.time() - started < timeout_s:
        try:
            if _assistant_text(_list_session_messages(session, account, session_id, agent_id))[0].strip():
                return True
        except Exception:
            pass
        time.sleep(2.5)
    return False


def _fetch_my_experts(session: Any, account: Account) -> List[Dict[str, Any]]:
    try:
        uid = int(_to_number(resolve_identity(account)[0]))
        data = api_post(session, PATH_MY_AGENTS, account, {"user_id": uid, "bot_token": account.bot_token, "page_no": 1, "page_size": 200})
        out = []
        for x in (data or {}).get("installed_list") or [] if isinstance(data, dict) else []:
            if not isinstance(x, dict):
                continue
            aid = int(_to_number(x.get("agent_id") or x.get("agentId")))
            if aid > 0:
                out.append({"agent_id": aid, "name": str(x.get("name") or ""), "code": str(x.get("code") or ""), "version": str(x.get("version") or "")})
        return out
    except MoBookError:
        return []


def _expert_clone_code(code: str, version: str) -> str:
    if not code:
        return ""
    parts = [p for p in str(version or "").split(".") if p]
    return code + ("-" + "-".join(parts) + "-" + parts[-1] if parts else "")


def _specialist_chat(session: Any, account: Account, agent_id: int, clone_code: str, version: str, text: str, files: Optional[Sequence[int]] = None) -> int:
    created = api_post(session, PATH_NEW_SESSION, account, {**_meta(account), "agent_id": int(agent_id), "agent_type": "specialist", "bot_id": int(_to_number(account.bot_id)), "bot_token": account.bot_token, "version": str(version or "1.0.45")})
    sid = int(_to_number((created or {}).get("session_id")))
    if sid <= 0:
        raise ProtocolError("专家会话创建失败")
    body: Dict[str, Any] = {
        **_meta(account),
        "session_id": sid,
        "options": {"thinking": 0, "networking": 1},
        "message": {"text": text, "human_input_text": text, "files": [{"file_id": int(f), "is_referenced": 1} for f in (files or []) if f], "review_revision_scope": [], "corpus": []},
        "attachments": [],
        "agent_id": int(agent_id),
        "agent_code": "CHAT",
        "bot_id": int(_to_number(account.bot_id)),
        "bot_token": account.bot_token,
    }
    if clone_code:
        body["agent_clone_code"] = clone_code
    api_post(session, PATH_CHAT_SERVICE, account, body)
    return sid


def _desktop_chat(session: Any, account: Account) -> int:
    from dataclasses import replace as _replace
    did = _replace(account, app_id="200")
    uid = int(_to_number(resolve_identity(account)[0]))
    bots = api_post(session, PATH_BOT_LIST, did, {**_meta(account, "200"), "userId": uid}, platform="desktop", app_id_override="200")
    bot = bots[0] if isinstance(bots, list) and bots else None
    if not isinstance(bot, dict) or not bot.get("id"):
        raise ProtocolError("没有桌面端 bot")
    created = api_post(session, PATH_NEW_SESSION, did, {**_meta(account, "200"), "agent_id": 13, "model": "deepseek-v4-flash", "bot_id": int(_to_number(bot.get("id")))}, platform="desktop", app_id_override="200")
    sid = int(_to_number((created or {}).get("session_id")))
    if sid <= 0:
        raise ProtocolError("桌面端会话创建失败")
    api_post(session, PATH_CHAT_SERVICE, did, {
        **_meta(account, "200"),
        "session_id": sid,
        "options": {"thinking": 0, "networking": 1},
        "message": {"text": "只回复两个字：收到", "human_input_text": "只回复两个字：收到", "files": [], "review_revision_scope": [], "corpus": []},
        "attachments": [],
        "model": "deepseek-v4-flash",
        "agent_id": 13,
        "agent_clone_code": "",
        "agent_code": "AI_CLAW",
        "bot_id": int(_to_number(bot.get("id"))),
        "bot_token": bot.get("token") or "",
    }, platform="desktop", app_id_override="200")
    return sid


def _ensure_personal_library(session: Any, account: Account) -> Optional[Dict[str, Any]]:
    def fetch_libs():
        data = api_post(session, PATH_SEARCH_LIBRARIES, account, {**_meta(account), "scope": "PERSONAL", "pageNo": 1, "pageSize": 100, "bizType": "KNOWLEDGE", "includeReviewLibrary": True, "sortBy": "UPDATED_TIME", "sortOrder": "DESC"})
        lst = data if isinstance(data, list) else ((data or {}).get("list") or (data or {}).get("records") or [])
        return [{"id": int(_to_number(x.get("id"))), "name": str(x.get("name") or x.get("libraryName") or ""), "bizType": str(x.get("bizType") or "")} for x in lst if isinstance(x, dict)]
    libs = [x for x in fetch_libs() if x["bizType"] != "REVIEW_KNOWLEDGE"]
    if libs:
        return libs[0]
    cover = "data:image/png;base64," + ONE_PX_PNG_B64
    try:
        api_post(session, PATH_CREATE_LIBRARY, account, {**_meta(account), "libraryId": None, "name": "插件试用知识库", "cover": cover, "bizType": "KNOWLEDGE", "pinned": False})
    except MoBookError:
        pass
    for _ in range(6):
        time.sleep(1.5)
        libs = [x for x in fetch_libs() if x["bizType"] != "REVIEW_KNOWLEDGE"]
        hit = next((x for x in libs if x["name"] == "插件试用知识库"), None) or (libs[0] if libs else None)
        if hit:
            return hit
    return None


def _run_knowledge_task(session: Any, account: Account) -> int:
    lib = _ensure_personal_library(session, account)
    if not lib:
        raise ProtocolError("没有个人知识库")
    name = "task-%d.pdf" % int(time.time() * 1000)
    up = _upload_oss(session, account, _sample_pdf_bytes("AI and Education. This is a test document for the personal knowledge base. Artificial intelligence is changing education."), name, "application/pdf")
    added = api_post(session, PATH_ADD_CONTENT, account, {**_meta(account), "botToken": account.bot_token, "nodeRole": "CONTENT", "libraryId": int(lib["id"]), "parentId": 0, "title": name, "contentType": "FILE", "ossUrl": up["url"]})
    cid = int(_to_number((added or {}).get("id") if isinstance(added, dict) else 0)) or int(_to_number((added or {}).get("contentId") if isinstance(added, dict) else 0))
    time.sleep(8)
    created = api_post(session, PATH_NEW_SESSION, account, {**_meta(account), "agent_id": 13, "bot_id": int(_to_number(account.bot_id)), "bot_token": account.bot_token, "version": "1.0.1"})
    sid = int(_to_number((created or {}).get("session_id")))
    api_post(session, PATH_CHAT_SERVICE, account, {
        **_meta(account),
        "session_id": sid,
        "options": {"thinking": 0, "networking": 1},
        "message": {"text": "这段内容讲了什么？用一句话概括。", "human_input_text": "这段内容讲了什么？用一句话概括。", "files": [], "review_revision_scope": [], "corpus": [{"lib_id": int(lib["id"]), "lib_name": str(lib["name"] or "")}]},
        "attachments": [],
        "session_type": "rag_chat",
        "rag_type": 0,
        "message_tags": {"chat_type": "knowledge_qa", "library_id": int(lib["id"]), "content_id": cid},
        "implicitKnowledgeReferences": [{"type": "knowledge-file", "id": cid, "libraryId": int(lib["id"])}],
        "agent_id": 13,
        "agent_code": "AI_CLAW",
        "bot_id": int(_to_number(account.bot_id)),
        "bot_token": account.bot_token,
    })
    return cid


def _run_image_note_task(session: Any, account: Account) -> int:
    up = _upload_oss(session, account, base64.b64decode(ONE_PX_PNG_B64), "note-%d.png" % int(time.time() * 1000), "image/png")
    note = api_post(session, PATH_ADD_NOTE, account, {**_meta(account), "botToken": account.bot_token, "title": "图片笔记 %d" % int(time.time() * 1000), "contentType": "IMAGE", "children": [{"contentType": "IMAGE", "ossUrl": up["url"], "sort": 1}], "metadata": {"noteScene": "IMAGE_SUMMARY", "editorFormat": "lexical", "editorVersion": 0}})
    return int(_to_number((note or {}).get("id") if isinstance(note, dict) else 0))


def _run_recording_note_task(session: Any, account: Account) -> int:
    text = "这是一段用于完成成长计划的录音笔记。今天讨论人工智能在教育领域的应用，包括个性化学习、智能评估与语音交互三个方向，并提醒关注数据隐私与算法公平。"
    resp = session.post(MEDIA_GATEWAY_V3 + "/tts/create", json={"model": "seed-audio-1.0", "text_prompt": text, "audio_config": {"format": "mp3", "sample_rate": 16000, "pitch_rate": 0, "speech_rate": 0, "loudness_rate": 0}}, headers={"authorization": "Bearer " + account.api_key, "content-type": "application/json"}, timeout=120)
    payload = resp.json() if resp.status_code < 400 else None
    raw_audio = None
    if isinstance(payload, dict):
        if isinstance(payload.get("audio"), str) and payload.get("audio"):
            raw_audio = base64.b64decode(payload["audio"])
        elif payload.get("url"):
            a = session.get(payload["url"], timeout=60)
            raw_audio = a.content
    if not raw_audio:
        raise ProtocolError("TTS 没有返回音频")
    ms = 330000
    note = api_post(session, PATH_ADD_NOTE, account, {**_meta(account), "botToken": account.bot_token, "title": "录音笔记 %d" % int(time.time() * 1000), "contentType": "AUDIO", "durationMs": 0, "metadata": {"noteScene": "DICTATION", "durationMs": 0, "titleManuallyEdited": False, "editorFormat": "lexical", "editorVersion": 0}})
    cid = int(_to_number((note or {}).get("id") if isinstance(note, dict) else 0))
    if cid <= 0:
        raise ProtocolError("录音笔记创建失败")
    asr = api_post(session, PATH_START_ASR, account, {**_meta(account), "contentId": cid, "provider": "tencent", "format": "pcm", "sampleRate": 16000, "sourceLanguage": "cn", "requestId": "rec-%d" % int(time.time() * 1000), "diarizationEnabled": True, "diarizationSpeakerCount": 0})
    try:
        audio = _upload_oss(session, account, raw_audio, "recording-%d.mp3" % cid, "audio/mpeg", 1)
        lines = [x.strip() for x in re.split(r"[。！？!?\n]+", text) if x.strip()]
        step = max(1, ms // max(1, len(lines)))
        paragraphs = [{"text": l, "startMs": i * step, "endMs": min(ms, (i + 1) * step), "sentenceId": "tencent:%d" % (i + 1), "isFinal": True, "speakerId": "1"} for i, l in enumerate(lines)]
        paras = _upload_oss(session, account, json.dumps({"provider": "tencent", "paragraphs": paragraphs}).encode(), "recording-%d.tr.json" % cid, "application/json", 1)
        api_post(session, PATH_UPDATE_ASR, account, {**_meta(account), "sessionId": (asr or {}).get("sessionId"), "taskId": (asr or {}).get("taskId"), "contentId": cid, "audioOssUrl": audio["key"], "realtimeParagraphsUrl": paras["key"], "displayDurationMs": ms})
    finally:
        try:
            api_post(session, PATH_PAUSE_ASR, account, {"sessionId": (asr or {}).get("sessionId"), "provider": "tencent"})
        except MoBookError:
            pass
        try:
            api_post(session, PATH_STOP_ASR, account, {"contentId": cid, "sessionId": (asr or {}).get("sessionId")})
        except MoBookError:
            pass
    return cid


def _review_task_id_of(rows: Any) -> int:
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for f in row.get("files") or []:
            if isinstance(f, dict):
                m = re.search(r"reviewPreview\?taskId=(\d+)", str(f.get("file_url") or ""))
                if m:
                    return int(m.group(1))
    return 0


def _insert_annotation(session: Any, account: Account, task_id: int) -> bool:
    if not task_id:
        return False
    api_post(session, PATH_INSERT_ANNOTATION, account, {**_meta(account), "insert_annotation": [{"content": "测试批注", "pos": [0, 0], "abs_pos": [[0, 0]], "modify_type": "insert", "task_id": int(task_id)}]})
    return True


def run_growth_tasks(
    session: Any,
    account: Account,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    wait_seconds: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """成长计划：开始任务 → 专家/技能/定时任务 → 领取墨滴 + 活跃奖励。

    需要账号 JSON 里的 botId / botToken 才能调用会话与安装接口；
    缺少时返回 None（保持纯签到流程）。
    """
    if not account.bot_token or not account.bot_id:
        return None
    if wait_seconds is None:
        try:
            wait_seconds = float(os.environ.get("MOBOOK_TASK_WAIT", "2.5"))
        except ValueError:
            wait_seconds = 2.5
    out: Dict[str, Any] = {
        "started": 0,
        "claimed": 0,
        "credit": 0.0,
        "actions": [],
        "active": 0,
        "notes": [],
        "total": 0,
        "tasks": [],
    }
    uid = _growth_uid(account)
    tasks = fetch_growth_tasks(session, account, timeout=timeout, retries=retries)
    out["total"] = len(tasks)
    if not tasks:
        return out

    # 1) 开始未开始的任务（进度从开始后计算）
    for task in tasks:
        if _growth_status(task) != 0:
            continue
        activity = task.get("activity") if isinstance(task, dict) else None
        activity_id = int(_to_number(activity.get("activityId"))) if isinstance(activity, dict) else 0
        if activity_id <= 0:
            continue
        try:
            api_post(
                session,
                PATH_ADD_TASK,
                account,
                {"userId": uid, "activityId": activity_id},
                timeout=timeout,
                retries=retries,
            )
            out["started"] += 1
        except MoBookError:
            pass
    if out["started"]:
        tasks = fetch_growth_tasks(session, account, timeout=timeout, retries=retries)

    # 2) 按 ruleType / condition 执行可自动化的动作
    doing = [t for t in tasks if _growth_status(t) == 1]
    need_cron = False
    need_expert_16 = False
    need_expert_16_x3 = False
    need_expert_22 = False
    need_desktop = False
    need_knowledge = False
    need_image_note = False
    need_recording_note = False
    need_annotation = False
    need_agent_ids: List[int] = []
    need_skill_names: List[str] = []
    for task in doing:
        rule_type = _growth_rule_type(task)
        condition = _growth_condition(task)
        ext = _growth_ext(task)
        if rule_type == 14:
            need_cron = True
        elif rule_type == 12:
            agent_id = int(_to_number(condition.get("agentId")))
            if agent_id == 16:
                need_expert_16 = True
            elif agent_id == 22:
                need_expert_22 = True
        elif rule_type == 17:
            need_expert_16_x3 = True
        elif rule_type == 15:
            need_desktop = True
        elif rule_type == 22:
            need_knowledge = True
        elif rule_type == 23:
            title = str((task.get("activity") or {}).get("activityName") or "") if isinstance(task, dict) else ""
            if "录音" in title:
                need_recording_note = True
            else:
                need_image_note = True
        elif rule_type == 20:
            need_annotation = True
        elif rule_type == 18:
            have = [str(x) for x in (ext.get("agentIds") or [])]
            for aid in (13, 16, 22):
                if str(aid) not in have:
                    need_agent_ids.append(aid)
        elif rule_type == 19:
            have = [str(x) for x in (ext.get("skillNames") or [])]
            for name in (
                "对校（PDF文档比对）",
                "[WORD]参考文献（页下注/文末）核查",
                "选题报告 AI生成",
            ):
                if name not in have:
                    need_skill_names.append(name)
        elif rule_type == 13:
            skill_name = str(
                condition.get("skillName") or condition.get("productName") or ""
            ).strip()
            if skill_name:
                need_skill_names.append(skill_name)

    need_actions = (
        need_cron
        or need_expert_16
        or need_expert_16_x3
        or need_expert_22
        or need_desktop
        or need_knowledge
        or need_image_note
        or need_recording_note
        or need_annotation
        or bool(need_agent_ids)
        or bool(need_skill_names)
    )
    if need_actions:
        session_id = ensure_growth_chat_session(
            session, account, timeout=timeout, retries=retries
        )
        user_name = get_growth_user_name(
            session, account, timeout=timeout, retries=retries
        )

        def expert_once(agent_id: int, text: str) -> None:
            spec = GROWTH_EXPERT_PRODUCTS.get(agent_id) or {}
            if spec.get("product_id"):
                install_growth_product(
                    session,
                    account,
                    int(spec["product_id"]),
                    user_name,
                    timeout=timeout,
                    retries=retries,
                )
            send_growth_chat(
                session,
                account,
                session_id,
                agent_id=agent_id,
                agent_code=spec.get("agent_code") or "CHAT",
                clone_code=spec.get("clone_code") or "",
                text=text,
                timeout=timeout,
                retries=retries,
            )

        if need_cron:
            try:
                send_growth_chat(
                    session,
                    account,
                    session_id,
                    agent_id=13,
                    agent_code="AI_CLAW",
                    text="设置一个定时任务，每天 9:00 告诉我今日新闻",
                    timeout=timeout,
                    retries=retries,
                )
                out["actions"].append("定时任务指令 ✓")
            except MoBookError:
                out["notes"].append("定时任务指令失败")
        if need_expert_16:
            try:
                expert_once(16, "请检查这句话有没有错别字：今天天气很好")
                out["actions"].append("审校专家对话 ✓")
            except MoBookError:
                out["notes"].append("审校专家对话失败")
        reviser_session_id = 0
        if need_expert_16_x3:
            try:
                experts = _fetch_my_experts(session, account)
                reviser = next((e for e in experts if e["agent_id"] == 16), None) or next((e for e in experts if "审校" in e["name"]), None)
                if not reviser:
                    raise ProtocolError("没有审校专家")
                files: List[int] = []
                try:
                    up = _upload_oss(session, account, _sample_pdf_bytes("Manuscript sample for review. Artificial intelligence in education. This sentense has a speling error and bad punctuation ,for review."), "manuscript-%d.pdf" % int(time.time() * 1000), "application/pdf")
                    fid = api_post(session, PATH_UPLOAD_FILE, account, {"file_name": "manuscript.pdf", "file_url": up["key"], "agent_id": 0})
                    file_id = int(_to_number((fid or {}).get("file_id") if isinstance(fid, dict) else 0))
                    if file_id:
                        files = [file_id]
                except MoBookError:
                    pass
                clone_code = _expert_clone_code(reviser["code"], reviser["version"])
                for _ in range(3):
                    try:
                        sid = _specialist_chat(session, account, reviser["agent_id"], clone_code, reviser["version"], "请审校下面这句话，给出修改意见：今天天气很好，我们去公园玩儿。", files)
                        reviser_session_id = sid
                        _settle_session(session, account, sid, reviser["agent_id"], 30.0)
                    except MoBookError:
                        pass
                out["actions"].append("审校专家 x3 ✓")
            except MoBookError:
                out["notes"].append("审校专家 x3 失败")
        if need_expert_22:
            try:
                expert_once(22, "请帮我构思一篇小红书图文笔记")
                out["actions"].append("小红书专家对话 ✓")
            except MoBookError:
                out["notes"].append("小红书专家对话失败")
        for agent_id in need_agent_ids:
            try:
                if agent_id in (16, 22):
                    expert_once(agent_id, "请用一句话介绍你自己")
                else:
                    spec = GROWTH_EXPERT_PRODUCTS.get(agent_id) or {}
                    send_growth_chat(
                        session,
                        account,
                        session_id,
                        agent_id=agent_id,
                        agent_code=spec.get("agent_code") or "CHAT",
                        clone_code=spec.get("clone_code") or "",
                        text="请用一句话介绍你自己",
                        timeout=timeout,
                        retries=retries,
                    )
            except MoBookError:
                pass
        for skill_name in dict.fromkeys(need_skill_names):
            spec = GROWTH_SKILL_PRODUCTS.get(skill_name)
            if not spec:
                out["notes"].append("未收录技能：%s" % skill_name)
                continue
            try:
                install_growth_product(
                    session,
                    account,
                    int(spec["product_id"]),
                    user_name,
                    timeout=timeout,
                    retries=retries,
                )
                send_growth_chat(
                    session,
                    account,
                    session_id,
                    skills=[
                        {
                            "addChat": True,
                            "url": "",
                            "name": skill_name,
                            "shortName": skill_name,
                            "bizType": "skill",
                            "skillCode": spec["skill_code"],
                            "skillId": spec["skill_id"],
                        }
                    ],
                    text="请说明这个技能的用法",
                    timeout=timeout,
                    retries=retries,
                )
            except MoBookError:
                out["notes"].append("技能 %s 调用失败" % skill_name)
        if need_desktop:
            try:
                _desktop_chat(session, account)
                out["actions"].append("桌面端对话 ✓")
            except MoBookError:
                out["notes"].append("桌面端对话失败")
        if need_knowledge:
            try:
                _run_knowledge_task(session, account)
                out["actions"].append("知识库问答 ✓")
            except MoBookError:
                out["notes"].append("知识库问答失败")
        if need_image_note:
            try:
                _run_image_note_task(session, account)
                out["actions"].append("图片笔记 ✓")
            except MoBookError:
                out["notes"].append("图片笔记失败")
        if need_recording_note:
            try:
                _run_recording_note_task(session, account)
                out["actions"].append("录音笔记 ✓")
            except MoBookError:
                out["notes"].append("录音笔记失败")
        if need_annotation:
            try:
                task_id = 0
                if reviser_session_id:
                    task_id = _review_task_id_of(_list_session_messages(session, account, reviser_session_id, 16))
                if not task_id:
                    sess = api_post(session, PATH_SESSION_LIST_PAGE, account, {"offset": 0, "size": 20, "bot_id": int(_to_number(account.bot_id)), "_userId": uid})
                    rows = sess if isinstance(sess, list) else ((sess or {}).get("list") or [])
                    for sm in [x for x in rows if isinstance(x, dict) and int(_to_number(x.get("agent_id"))) == 16][:5]:
                        task_id = _review_task_id_of(_list_session_messages(session, account, int(_to_number(sm.get("session_id"))), 16))
                        if task_id:
                            break
                if task_id:
                    _insert_annotation(session, account, task_id)
                    out["actions"].append("审校批注 ✓")
                else:
                    out["notes"].append("审校批注：没有找到审校任务")
            except MoBookError:
                out["notes"].append("审校批注失败")
        if wait_seconds > 0:
            time.sleep(wait_seconds)
        tasks = fetch_growth_tasks(session, account, timeout=timeout, retries=retries)

    # 3) 领取已完成（status=2）的任务墨滴并回读
    for task in tasks:
        if _growth_status(task) != 2:
            continue
        activity = task.get("activity") if isinstance(task, dict) else None
        rec = task.get("userTaskRecord") if isinstance(task, dict) else None
        activity_id = int(_to_number(activity.get("activityId"))) if isinstance(activity, dict) else 0
        user_task_id = int(_to_number(rec.get("id"))) if isinstance(rec, dict) else 0
        if activity_id <= 0 or user_task_id <= 0:
            continue
        try:
            api_post(
                session,
                PATH_EARN_TASK,
                account,
                {
                    "userId": uid,
                    "userTaskId": user_task_id,
                    "activityId": activity_id,
                },
                timeout=timeout,
                retries=retries,
            )
            out["claimed"] += 1
            point = _to_number(_growth_ext(task).get("point"))
            if point <= 0:
                rule = task.get("activityRule")
                if isinstance(rule, dict):
                    benefit = rule.get("benefit")
                    if isinstance(benefit, dict):
                        point = _to_number(benefit.get("point"))
            if point > 0:
                out["credit"] += point
        except MoBookError:
            out["notes"].append("任务 %s 领取失败" % activity_id)

    # 4) 活跃奖励（7/14/28 天档位）可领即领
    try:
        stat = api_post(
            session,
            PATH_ACTIVE_STAT,
            account,
            {"userId": uid},
            timeout=timeout,
            retries=retries,
        )
        stat_id = 0
        if isinstance(stat, dict):
            node = stat.get("userActiveStat")
            if isinstance(node, dict):
                stat_id = int(_to_number(node.get("id")))
        if stat_id > 0:
            rewards = api_post(
                session,
                PATH_ACTIVE_REWARDS,
                account,
                {"userActiveStatId": stat_id},
                timeout=timeout,
                retries=retries,
            )
            for reward in rewards if isinstance(rewards, list) else []:
                if not isinstance(reward, dict) or int(_to_number(reward.get("status"))) != 1:
                    continue
                try:
                    api_post(
                        session,
                        PATH_REDEEM_ACTIVE,
                        account,
                        {
                            "userActiveStatId": stat_id,
                            "userActiveRewardId": int(_to_number(reward.get("id"))),
                        },
                        timeout=timeout,
                        retries=retries,
                    )
                    out["active"] += 1
                except MoBookError:
                    pass
    except MoBookError:
        pass
    out["credit"] = round(float(out["credit"]), 2)
    return out


def _merge_growth(result: AccountResult, growth: Optional[Dict[str, Any]]) -> None:
    if not growth:
        return
    result.growth = growth
    parts: List[str] = []
    if growth.get("claimed"):
        parts.append(
            "任务中心领取 %d 项 +%s 墨滴"
            % (growth["claimed"], _fmt_num(growth.get("credit", 0)))
        )
    if growth.get("started"):
        parts.append("开始任务 %d 项" % growth["started"])
    if growth.get("actions"):
        parts.append("、".join(growth["actions"]))
    if growth.get("active"):
        parts.append("活跃奖励 %d 项" % growth["active"])
    if growth.get("notes"):
        parts.append("；".join(growth["notes"]))
    if parts:
        result.message = (result.message + "；" + "；".join(parts)).strip("；")
    if growth.get("claimed", 0) > 0 or growth.get("active", 0) > 0:
        result.outcome = "claimed"
        result.ok = True


# ---------------------------------------------------------------------------
# 单账号流程与报告
# ---------------------------------------------------------------------------


def _apply_info(result: AccountResult, info: CheckinInfo, *, after: bool = False) -> None:
    result.activity_id = info.activity_id
    result.activity_name = info.activity_name
    result.start_time = info.start_time
    result.end_time = info.end_time
    result.daily_point = info.daily_point
    if after:
        result.checkin_status_after = info.checkin_status
        result.checkin_days_after = info.checkin_days
        result.total_points_after = info.total_points
    else:
        result.checkin_status_before = info.checkin_status
        result.checkin_days_before = info.checkin_days
        result.total_points_before = info.total_points


def _try_balance(
    session: Any,
    account: Account,
    result: AccountResult,
    *,
    timeout: float,
    retries: int,
) -> None:
    try:
        result.balance = fetch_point_balance(session, account, timeout=timeout, retries=retries)
    except MoBookError as exc:
        result.balance_error = redact(exc, [account.token])


def run_account(
    session: Any,
    account: Account,
    index: int = 1,
    mode: str = MODE_RUN,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> AccountResult:
    """跑一个账号：查询活动 →（未领且非只读时）领取 → 回读确认 → 余额。"""
    user_id, app_id, _, _ = resolve_identity(account)
    result = AccountResult(
        index=index,
        note=account.note or ("账号 %d" % index),
        user_id=user_id,
        app_id=app_id,
        token_hint=token_hint(account.token),
    )
    if not account.token:
        result.message = "缺少 token"
        return result
    if not user_id or not app_id:
        result.message = "无法从 token 解析 userId/appId（token 格式异常）"
        return result

    try:
        info = fetch_checkin_activity(session, account, timeout=timeout, retries=retries)
    except MoBookError as exc:
        result.message = "查询签到活动失败：%s" % redact(exc, [account.token])
        return result

    if info is None:
        result.outcome = "no_activity"
        result.message = "当前没有签到活动（或活动已结束）"
        if mode == MODE_RUN:
            try:
                _merge_growth(
                    result,
                    run_growth_tasks(session, account, timeout=timeout, retries=retries),
                )
            except MoBookError as exc:
                result.growth = {"error": redact(exc, [account.token])}
        _try_balance(session, account, result, timeout=timeout, retries=retries)
        return result

    _apply_info(result, info)

    if info.checkin_status == 1:
        result.outcome = "already"
        result.ok = True
        result.message = "今日已签到（连签 %d 天 · 累计 %s 墨滴）" % (
            info.checkin_days,
            _fmt_num(info.total_points),
        )
        if mode == MODE_RUN:
            try:
                _merge_growth(
                    result,
                    run_growth_tasks(session, account, timeout=timeout, retries=retries),
                )
            except MoBookError as exc:
                result.growth = {"error": redact(exc, [account.token])}
        _try_balance(session, account, result, timeout=timeout, retries=retries)
        return result

    if mode in (MODE_QUERY, MODE_DRY_RUN):
        result.outcome = "pending"
        result.ok = True
        if mode == MODE_DRY_RUN:
            result.message = "[dry-run] 今日未签到，将领取 +%s 墨滴（未发送写请求）" % _fmt_num(info.daily_point)
        else:
            result.message = "今日未签到（连签 %d 天 · 可领 +%s 墨滴）" % (
                info.checkin_days,
                _fmt_num(info.daily_point),
            )
        _try_balance(session, account, result, timeout=timeout, retries=retries)
        return result

    # 正常模式：未领取 → claim → 回读确认
    try:
        claim_checkin(session, account, info.activity_id, timeout=timeout, retries=retries)
    except MoBookError as exc:
        result.message = "领取签到失败：%s" % redact(exc, [account.token])
        _try_balance(session, account, result, timeout=timeout, retries=retries)
        return result

    try:
        after = fetch_checkin_activity(session, account, timeout=timeout, retries=retries)
    except MoBookError as exc:
        result.message = "领取后回读失败：%s" % redact(exc, [account.token])
        return result

    if after is None:
        result.message = "领取后回读：签到活动不存在"
        return result

    _apply_info(result, after, after=True)
    if after.checkin_status == 1:
        result.outcome = "claimed"
        result.ok = True
        result.message = "签到成功 +%s 墨滴（回读 checkinStatus=1 · 连签 %d 天 · 累计 %s 墨滴）" % (
            _fmt_num(after.daily_point or info.daily_point),
            after.checkin_days,
            _fmt_num(after.total_points),
        )
    else:
        result.outcome = "failed"
        result.message = "领取后回读仍未签到（checkinStatus=%d），按失败处理" % after.checkin_status

    if mode == MODE_RUN and result.ok:
        try:
            _merge_growth(
                result,
                run_growth_tasks(session, account, timeout=timeout, retries=retries),
            )
        except MoBookError as exc:
            result.growth = {"error": redact(exc, [account.token])}
    _try_balance(session, account, result, timeout=timeout, retries=retries)
    return result


def run_all(
    accounts: Sequence[Account],
    session: Any,
    mode: str = MODE_RUN,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
) -> List[AccountResult]:
    return [
        run_account(session, account, index=index, mode=mode, timeout=timeout, retries=retries)
        for index, account in enumerate(accounts, start=1)
    ]


def summarize(results: Sequence[AccountResult]) -> Dict[str, int]:
    summary = {
        "total": len(results),
        "claimed": 0,
        "already": 0,
        "pending": 0,
        "no_activity": 0,
        "failed": 0,
    }
    for item in results:
        if item.outcome in summary:
            summary[item.outcome] += 1
    return summary


def format_report(
    results: Sequence[AccountResult],
    *,
    version: str = VERSION,
    now: Optional[datetime] = None,
) -> str:
    stamp = (now or datetime.now(BEIJING)).astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    lines: List[str] = []
    lines.append("MoBook Daily v%s · %s（北京时间）· 账号 %d 个" % (version, stamp, len(results)))
    lines.append("─" * 46)
    icons = {
        "claimed": "🎉",
        "already": "✅",
        "pending": "⏳",
        "no_activity": "📭",
        "failed": "❌",
    }
    for item in results:
        lines.append(
            "[%d/%d] %s · userId %s · appId %s · token %s"
            % (
                item.index,
                len(results),
                item.note,
                item.user_id or "?",
                item.app_id or "?",
                item.token_hint,
            )
        )
        if item.activity_id is not None:
            detail = "活动：%s（#%s）" % (item.activity_name or "未命名活动", item.activity_id)
            if item.start_time or item.end_time:
                detail += " · %s ~ %s" % (item.start_time or "?", item.end_time or "?")
            if item.daily_point:
                detail += " · 每日 +%s 墨滴" % _fmt_num(item.daily_point)
            lines.append("  " + detail)
        icon = icons.get(item.outcome, "❌")
        line = "  %s %s" % (icon, item.message)
        if item.balance is not None:
            line += " · 墨滴余额 %s" % _fmt_num(item.balance)
        elif item.balance_error:
            line += " · 墨滴余额读取失败：%s" % item.balance_error
        lines.append(line)
    summary = summarize(results)
    lines.append("─" * 46)
    lines.append(
        "汇总：账号 %d · 本次签到 %d · 已领 %d · 未领 %d · 无活动 %d · 失败 %d"
        % (
            summary["total"],
            summary["claimed"],
            summary["already"],
            summary["pending"],
            summary["no_activity"],
            summary["failed"],
        )
    )
    return "\n".join(lines)


def build_json(
    results: Sequence[AccountResult],
    *,
    mode: str = MODE_RUN,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    stamp = (now or datetime.now(BEIJING)).astimezone(BEIJING).isoformat(timespec="seconds")
    return {
        "version": VERSION,
        "generatedAt": stamp,
        "mode": mode,
        "accounts": [item.to_dict() for item in results],
        "summary": summarize(results),
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mobook_daily.py",
        description="墨宝（MoBook）每日签到：多账号自动领取墨滴并回读确认",
    )
    parser.add_argument("--query", action="store_true", help="只查询签到状态与墨滴余额（不领取）")
    parser.add_argument("--dry-run", action="store_true", help="只读预览：显示今日是否会领取，不发写请求")
    parser.add_argument("--only", type=int, metavar="N", help="只跑第 N 个账号（从 1 开始）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--dir", metavar="DIR", help="从总库目录读取 *.json 账号文件（token/userId/appId/...）")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SEC",
        help="单次请求超时秒数（默认 20）",
    )
    parser.add_argument("--version", action="version", version="mobook_daily.py %s" % VERSION)
    return parser


def main(argv: Optional[Sequence[str]] = None, session: Any = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    mode = MODE_DRY_RUN if args.dry_run else (MODE_QUERY if args.query else MODE_RUN)

    accounts: List[Account] = []
    if args.dir:
        try:
            accounts = load_accounts_from_dir(args.dir)
        except MoBookError as exc:
            print(str(exc), file=sys.stderr)
            return 2

    env_accounts = parse_accounts_env(os.environ.get("MOBOOK_TOKENS", ""))
    if env_accounts:
        seen = {item.token for item in accounts}
        accounts.extend(item for item in env_accounts if item.token not in seen)

    if not accounts:
        print(
            "未找到 MoBook 账号：请设置环境变量 MOBOOK_TOKENS"
            "（每行一个：裸 token / 整段账号 JSON / 备注:token），或使用 --dir <总库目录>",
            file=sys.stderr,
        )
        return 2

    if args.only is not None:
        if args.only < 1 or args.only > len(accounts):
            print("--only %d 超出范围（共 %d 个账号）" % (args.only, len(accounts)), file=sys.stderr)
            return 2
        accounts = [accounts[args.only - 1]]

    client = session if session is not None else requests.Session()
    results = run_all(accounts, client, mode=mode, timeout=args.timeout)
    if args.json:
        print(json.dumps(build_json(results, mode=mode), ensure_ascii=False, indent=2))
    else:
        print(format_report(results))
    return 1 if any(item.outcome == "failed" for item in results) else 0


if __name__ == "__main__":
    sys.exit(main())
