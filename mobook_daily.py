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
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import urlencode

import requests

VERSION = "1.0.0"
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
    return Account(
        token=token,
        note=note,
        user_id=str(obj.get("userId") or obj.get("uid") or "").strip(),
        app_id=str(obj.get("appId") or "").strip(),
        domain_id=str(obj.get("domainId") or "").strip(),
        org_id=str(obj.get("orgId") or "").strip(),
        source=source,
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


def build_query(account: Account) -> str:
    user_id, app_id, domain_id, org_id = resolve_identity(account)
    return urlencode(
        [
            ("_orgId", org_id),
            ("_domainId", domain_id),
            ("_appId", app_id),
            ("_userId", user_id),
        ]
    )


def build_headers(token: str) -> Dict[str, str]:
    return {
        "authorization": token,
        "session_id": token,
        "content-type": "application/json",
        "accept": "application/json, text/plain, */*",
        "platform": "web",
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
) -> Any:
    """POST 到 api-gateway 并返回 data；code != 0 / 401 / 非 2xx 均抛异常。"""
    url = "%s%s?%s" % (BASE_URL, path, build_query(account))
    headers = build_headers(account.token)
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
