#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""MoBook Daily 离线单测（不访问网络）。"""

import base64
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mobook_daily as md  # noqa: E402


def make_jwt(payload=None, exp=4102444800):
    payload = payload if payload is not None else {
        "appId": "10",
        "userId": "114426",
        "domainId": "1000",
        "exp": exp,
    }

    def seg(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    return "%s.%s.sigabc" % (seg({"alg": "none", "typ": "JWT"}), seg(payload))


JWT = make_jwt()


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self._payload = payload if payload is not None else {}
        self.text = text

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    """按 URL 子串路由的假会话，记录每次调用。"""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append({
            "url": url,
            "json": json,
            "headers": headers or {},
            "timeout": timeout,
        })
        for key, value in self.routes.items():
            if key in url:
                if callable(value):
                    return value(url, json)
                if isinstance(value, list):
                    return value.pop(0) if len(value) > 1 else value[0]
                return value
        return FakeResponse(404, {"code": 404, "message": "not found"})

    def paths(self):
        return [c["url"].split("?")[0].replace(md.BASE_URL, "") for c in self.calls]


def activity_payload(status=0, days=0, total=0, activity_id=41, point=1000):
    activity = None
    if activity_id is not None:
        activity = {
            "activityId": activity_id,
            "activityName": "墨滴·11期",
            "startTime": "2026-12-01 00:00:00",
            "endTime": "2026-12-20 23:59:59",
        }
    return {
        "code": 0,
        "data": {
            "activity": activity,
            "checkinStat": {
                "checkinStatus": status,
                "checkinDays": days,
                "totalPoints": total,
            },
            "activityRule": {"benefit": {"point": point}},
        },
    }


def balance_payload(amount=10999):
    return {"code": 0, "data": {"pointAmount": amount}}


def ok_claim_payload():
    return {"code": 0, "data": True, "success": True}


def make_session(query_responses, balance=10999, claim=None):
    routes = {
        md.PATH_CHECKIN_ACTIVITY: query_responses,
        md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(balance)),
    }
    if claim is not None:
        routes[md.PATH_DAILY_CHECKIN] = claim
    else:
        routes[md.PATH_DAILY_CHECKIN] = FakeResponse(200, ok_claim_payload())
    return FakeSession(routes)


class TokenTests(unittest.TestCase):
    def test_decode_jwt_payload(self):
        payload = md.decode_jwt_payload(JWT)
        self.assertEqual("114426", payload["userId"])
        self.assertEqual("10", payload["appId"])
        self.assertEqual("1000", payload["domainId"])

    def test_decode_jwt_payload_invalid(self):
        self.assertEqual({}, md.decode_jwt_payload("not-a-jwt"))
        self.assertEqual({}, md.decode_jwt_payload(""))
        self.assertEqual({}, md.decode_jwt_payload("a.b.c"))

    def test_resolve_identity_defaults(self):
        token = make_jwt({"userId": "42", "appId": "40"})
        uid, app, dom, org = md.resolve_identity(md.Account(token=token))
        self.assertEqual(("42", "40", "1000", "1000"), (uid, app, dom, org))

    def test_resolve_identity_jwt_overrides_json(self):
        token = make_jwt({"userId": "114426", "appId": "10", "domainId": "1000", "orgId": "3000"})
        account = md.Account(token=token, user_id="999", app_id="40", domain_id="2000", org_id="2000")
        uid, app, dom, org = md.resolve_identity(account)
        self.assertEqual("114426", uid)
        self.assertEqual("10", app)
        self.assertEqual("1000", dom)
        self.assertEqual("3000", org)

    def test_resolve_identity_org_falls_back_to_json(self):
        account = md.Account(token=JWT, org_id="2000")
        _, _, _, org = md.resolve_identity(account)
        self.assertEqual("2000", org)

    def test_resolve_identity_json_fallback(self):
        token = make_jwt({"exp": 1})
        account = md.Account(token=token, user_id=114433, app_id=40, org_id=1000)
        uid, app, dom, org = md.resolve_identity(account)
        self.assertEqual("114433", uid)
        self.assertEqual("40", app)
        self.assertEqual("1000", dom)
        self.assertEqual("1000", org)

    def test_token_hint_hides_token(self):
        hint = md.token_hint(JWT)
        self.assertNotIn(JWT, hint)
        self.assertTrue(hint.startswith(JWT[:6]))
        self.assertTrue(hint.endswith(JWT[-4:]))

    def test_token_hint_short_token(self):
        self.assertEqual("[token]", md.token_hint("short"))

    def test_redact_hides_token_and_jwt(self):
        text = "token=%s&other=1" % JWT
        out = md.redact(text, [JWT])
        self.assertNotIn(JWT, out)
        self.assertIn("[token]", out)
        self.assertNotIn(JWT, md.redact("raw " + JWT))
        self.assertNotIn(JWT, md.redact(JWT, ["other"]))


class AccountParsingTests(unittest.TestCase):
    def test_parse_env_plain_token(self):
        accounts = md.parse_accounts_env(JWT)
        self.assertEqual(1, len(accounts))
        self.assertEqual(JWT, accounts[0].token)
        self.assertEqual("", accounts[0].note)

    def test_parse_env_note_token(self):
        accounts = md.parse_accounts_env("主号:%s" % JWT)
        self.assertEqual(1, len(accounts))
        self.assertEqual("主号", accounts[0].note)
        self.assertEqual(JWT, accounts[0].token)

    def test_parse_env_bearer_token(self):
        accounts = md.parse_accounts_env("Bearer %s" % JWT)
        self.assertEqual(JWT, accounts[0].token)

    def test_parse_env_json_blob(self):
        blob = json.dumps({"token": JWT, "name": "AELV2817", "userId": 114426, "appId": 40, "orgId": 1000})
        accounts = md.parse_accounts_env(blob)
        self.assertEqual(1, len(accounts))
        self.assertEqual(JWT, accounts[0].token)
        self.assertEqual("AELV2817", accounts[0].note)
        self.assertEqual("114426", accounts[0].user_id)
        self.assertEqual("40", accounts[0].app_id)

    def test_parse_env_pretty_json_blob(self):
        blob = json.dumps({"token": JWT, "name": "AELV2817", "userId": 114426}, indent=2)
        accounts = md.parse_accounts_env(blob)
        self.assertEqual(1, len(accounts))
        self.assertEqual(JWT, accounts[0].token)
        self.assertEqual("AELV2817", accounts[0].note)
        self.assertEqual("114426", accounts[0].user_id)

    def test_parse_env_multiline_mixed(self):
        raw = "\n".join([
            "",
            "# comment",
            JWT,
            "备号:%s" % JWT,
            json.dumps({"token": JWT, "name": "JSON号"}),
        ])
        accounts = md.parse_accounts_env(raw)
        self.assertEqual(3, len(accounts))
        self.assertEqual("", accounts[0].note)
        self.assertEqual("备号", accounts[1].note)
        self.assertEqual("JSON号", accounts[2].note)

    def test_parse_env_skips_blank(self):
        self.assertEqual([], md.parse_accounts_env("   \n\n"))

    def test_load_accounts_from_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "114426.json"), "w", encoding="utf-8") as fh:
                json.dump({"token": JWT, "name": "AELV2817", "userId": 114426, "appId": 40}, fh)
            with open(os.path.join(tmp, "114433.json"), "w", encoding="utf-8") as fh:
                json.dump({"token": make_jwt({"userId": "114433", "appId": "10"}), "name": "SJFE9130"}, fh)
            with open(os.path.join(tmp, "empty.json"), "w", encoding="utf-8") as fh:
                json.dump({"name": "no-token"}, fh)
            with open(os.path.join(tmp, "notes.txt"), "w", encoding="utf-8") as fh:
                fh.write("ignored")
            accounts = md.load_accounts_from_dir(tmp)
            self.assertEqual(2, len(accounts))
            self.assertEqual("AELV2817", accounts[0].note)
            self.assertEqual("114426", accounts[0].user_id)
            self.assertEqual("SJFE9130", accounts[1].note)

    def test_load_accounts_from_dir_missing(self):
        with self.assertRaises(md.MoBookError):
            md.load_accounts_from_dir("/nonexistent/mobook-dir")


class RequestTests(unittest.TestCase):
    def test_build_query_order_and_values(self):
        account = md.Account(token=JWT)
        self.assertEqual(
            "_orgId=1000&_domainId=1000&_appId=10&_userId=114426",
            md.build_query(account),
        )

    def test_build_headers(self):
        headers = md.build_headers(JWT)
        self.assertEqual(JWT, headers["authorization"])
        self.assertEqual(JWT, headers["session_id"])
        self.assertEqual("application/json", headers["content-type"])
        self.assertEqual("web", headers["platform"])
        self.assertEqual("dcg-agent-web", headers["source_system"])
        self.assertEqual("zh-CN", headers["locale"])
        self.assertEqual("https://mobook.me/", headers["referer"])
        self.assertIn("Chrome", headers["user-agent"])

    def test_fetch_checkin_activity_parses_fields(self):
        session = make_session([FakeResponse(200, activity_payload(0, 0, 0))])
        info = md.fetch_checkin_activity(session, md.Account(token=JWT))
        self.assertEqual(41, info.activity_id)
        self.assertEqual("墨滴·11期", info.activity_name)
        self.assertEqual(0, info.checkin_status)
        self.assertEqual(0, info.checkin_days)
        self.assertEqual(0, info.total_points)
        self.assertEqual(1000, info.daily_point)
        self.assertEqual("2026-12-01 00:00:00", info.start_time)
        self.assertEqual("2026-12-20 23:59:59", info.end_time)

    def test_fetch_checkin_activity_no_activity(self):
        session = make_session([FakeResponse(200, activity_payload(activity_id=None))])
        self.assertIsNone(md.fetch_checkin_activity(session, md.Account(token=JWT)))

    def test_fetch_checkin_activity_api_error(self):
        session = make_session([FakeResponse(200, {"code": 4001, "message": "活动不存在"})])
        with self.assertRaises(md.ApiError) as ctx:
            md.fetch_checkin_activity(session, md.Account(token=JWT))
        self.assertIn("code=4001", str(ctx.exception))
        self.assertIn("活动不存在", str(ctx.exception))

    def test_fetch_checkin_activity_401(self):
        session = make_session([FakeResponse(401, {"code": 401, "message": "unauthorized"})])
        with self.assertRaises(md.AuthError):
            md.fetch_checkin_activity(session, md.Account(token=JWT))

    def test_fetch_checkin_activity_bad_json(self):
        session = make_session([FakeResponse(200, ValueError("bad json"))])
        with self.assertRaises(md.ProtocolError):
            md.fetch_checkin_activity(session, md.Account(token=JWT))

    def test_fetch_point_balance(self):
        session = FakeSession({md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(10999))})
        self.assertEqual(10999, md.fetch_point_balance(session, md.Account(token=JWT)))
        body = session.calls[0]["json"]
        self.assertEqual({"accountType": "10", "userId": 114426}, body)

    def test_fetch_point_balance_missing_amount(self):
        session = FakeSession({md.PATH_POINT_ACCOUNT: FakeResponse(200, {"code": 0, "data": {}})})
        with self.assertRaises(md.ProtocolError):
            md.fetch_point_balance(session, md.Account(token=JWT))


class RunAccountTests(unittest.TestCase):
    def test_claims_and_verifies(self):
        session = make_session([
            FakeResponse(200, activity_payload(0, 0, 0)),
            FakeResponse(200, activity_payload(1, 1, 1000)),
        ])
        result = md.run_account(session, md.Account(token=JWT, note="主号"))
        self.assertEqual("claimed", result.outcome)
        self.assertTrue(result.ok)
        self.assertEqual(10999, result.balance)
        self.assertEqual(0, result.checkin_status_before)
        self.assertEqual(1, result.checkin_status_after)
        self.assertEqual(1000, result.total_points_after)
        self.assertIn("签到成功", result.message)
        self.assertIn("+1000", result.message)
        self.assertEqual(
            [
                md.PATH_CHECKIN_ACTIVITY,
                md.PATH_DAILY_CHECKIN,
                md.PATH_CHECKIN_ACTIVITY,
                md.PATH_POINT_ACCOUNT,
            ],
            session.paths(),
        )
        claim_call = session.calls[1]
        self.assertEqual({"userId": 114426, "activityId": 41}, claim_call["json"])
        self.assertEqual(JWT, claim_call["headers"]["authorization"])
        self.assertEqual(JWT, claim_call["headers"]["session_id"])
        self.assertIn("_orgId=1000&_domainId=1000&_appId=10&_userId=114426", claim_call["url"])
        self.assertNotIn(JWT, result.message)

    def test_already_claimed_does_not_call_claim(self):
        session = make_session([FakeResponse(200, activity_payload(1, 1, 1000))])
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("already", result.outcome)
        self.assertTrue(result.ok)
        self.assertIn("今日已签到", result.message)
        self.assertEqual([md.PATH_CHECKIN_ACTIVITY, md.PATH_POINT_ACCOUNT], session.paths())

    def test_query_mode_does_not_claim(self):
        session = make_session([FakeResponse(200, activity_payload(0, 0, 0))])
        result = md.run_account(session, md.Account(token=JWT), mode=md.MODE_QUERY)
        self.assertEqual("pending", result.outcome)
        self.assertTrue(result.ok)
        self.assertIn("今日未签到", result.message)
        self.assertEqual([md.PATH_CHECKIN_ACTIVITY, md.PATH_POINT_ACCOUNT], session.paths())

    def test_dry_run_mode_does_not_claim(self):
        session = make_session([FakeResponse(200, activity_payload(0, 0, 0))])
        result = md.run_account(session, md.Account(token=JWT), mode=md.MODE_DRY_RUN)
        self.assertEqual("pending", result.outcome)
        self.assertIn("[dry-run]", result.message)
        self.assertNotIn(md.PATH_DAILY_CHECKIN, session.paths())

    def test_claim_not_confirmed_is_failure(self):
        session = make_session([
            FakeResponse(200, activity_payload(0, 0, 0)),
            FakeResponse(200, activity_payload(0, 0, 0)),
        ])
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("failed", result.outcome)
        self.assertFalse(result.ok)
        self.assertIn("回读仍未签到", result.message)
        self.assertIn("checkinStatus=0", result.message)

    def test_claim_api_error_is_failure(self):
        session = make_session(
            [FakeResponse(200, activity_payload(0, 0, 0))],
            claim=FakeResponse(200, {"code": 5001, "message": "今日已领取"})
        )
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("failed", result.outcome)
        self.assertIn("领取签到失败", result.message)
        self.assertIn("code=5001", result.message)

    def test_no_activity(self):
        session = make_session([FakeResponse(200, activity_payload(activity_id=None))])
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("no_activity", result.outcome)
        self.assertFalse(result.ok)
        self.assertIn("没有签到活动", result.message)
        self.assertEqual([md.PATH_CHECKIN_ACTIVITY, md.PATH_POINT_ACCOUNT], session.paths())

    def test_query_auth_error(self):
        session = make_session([FakeResponse(401, {"code": 401})])
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("failed", result.outcome)
        self.assertIn("查询签到活动失败", result.message)
        self.assertIn("鉴权失败", result.message)
        self.assertIn("HTTP 401", result.message)
        self.assertNotIn(JWT, result.message)

    def test_balance_error_keeps_claimed(self):
        session = FakeSession({
            md.PATH_CHECKIN_ACTIVITY: [
                FakeResponse(200, activity_payload(0, 0, 0)),
                FakeResponse(200, activity_payload(1, 1, 1000)),
            ],
            md.PATH_DAILY_CHECKIN: FakeResponse(200, ok_claim_payload()),
            md.PATH_POINT_ACCOUNT: FakeResponse(500, {"code": 500}),
        })
        result = md.run_account(session, md.Account(token=JWT), retries=0)
        self.assertEqual("claimed", result.outcome)
        self.assertIsNone(result.balance)
        self.assertTrue(result.balance_error)
        self.assertIn("服务端异常", result.balance_error)

    def test_invalid_identity(self):
        token = make_jwt({"exp": 1})
        session = FakeSession({})
        result = md.run_account(session, md.Account(token=token))
        self.assertEqual("failed", result.outcome)
        self.assertIn("userId/appId", result.message)
        self.assertEqual([], session.calls)

    def test_missing_token(self):
        result = md.run_account(FakeSession({}), md.Account(token=""))
        self.assertEqual("failed", result.outcome)
        self.assertIn("缺少 token", result.message)

    def test_network_retry_then_success(self):
        attempts = {"n": 0}

        def flaky(url, body):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise requests.exceptions.ConnectionError("boom")
            return FakeResponse(200, activity_payload(1, 2, 2000))

        session = FakeSession({
            md.PATH_CHECKIN_ACTIVITY: flaky,
            md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(5)),
        })
        with mock.patch.object(md.time, "sleep", return_value=None):
            result = md.run_account(session, md.Account(token=JWT), retries=1)
        self.assertEqual("already", result.outcome)
        self.assertEqual(2, attempts["n"])

    def test_network_error_no_retry(self):
        def boom(url, body):
            raise requests.exceptions.ConnectionError("boom")

        session = FakeSession({md.PATH_CHECKIN_ACTIVITY: boom})
        result = md.run_account(session, md.Account(token=JWT), retries=0)
        self.assertEqual("failed", result.outcome)
        self.assertIn("查询签到活动失败", result.message)
        self.assertIn("网络请求失败", result.message)


class ReportAndCliTests(unittest.TestCase):
    def test_summarize_and_report(self):
        results = [
            md.AccountResult(index=1, note="主号", user_id="1", app_id="10", token_hint="eyJhbG…3f9a",
                             outcome="claimed", ok=True, message="签到成功 +1000 墨滴",
                             activity_id=41, activity_name="墨滴·11期",
                             start_time="2026-12-01 00:00:00", end_time="2026-12-20 23:59:59",
                             daily_point=1000, balance=10999),
            md.AccountResult(index=2, note="备号", user_id="2", app_id="10", token_hint="eyJhbG…aaaa",
                             outcome="failed", ok=False, message="查询签到活动失败：鉴权失败"),
        ]
        summary = md.summarize(results)
        self.assertEqual(2, summary["total"])
        self.assertEqual(1, summary["claimed"])
        self.assertEqual(1, summary["failed"])
        report = md.format_report(results, version="1.0.0")
        self.assertIn("MoBook Daily v1.0.0", report)
        self.assertIn("主号", report)
        self.assertIn("墨滴·11期", report)
        self.assertIn("墨滴余额 10999", report)
        self.assertIn("汇总：账号 2", report)
        self.assertIn("本次签到 1", report)
        self.assertIn("失败 1", report)
        self.assertNotIn(JWT, report)

    def test_main_json_output(self):
        session = make_session([FakeResponse(200, activity_payload(1, 1, 1000))])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": JWT}, clear=False):
            with redirect_stdout(out):
                code = md.main(["--json"], session=session)
        self.assertEqual(0, code)
        data = json.loads(out.getvalue())
        self.assertEqual(md.VERSION, data["version"])
        self.assertEqual("run", data["mode"])
        self.assertEqual(1, len(data["accounts"]))
        self.assertEqual("already", data["accounts"][0]["outcome"])
        self.assertEqual(1, data["summary"]["already"])
        self.assertNotIn(JWT, out.getvalue())

    def test_main_no_accounts(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": ""}, clear=False):
            with redirect_stderr(err):
                code = md.main([])
        self.assertEqual(2, code)
        self.assertIn("未找到 MoBook 账号", err.getvalue())

    def test_main_only_out_of_range(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": JWT}, clear=False):
            with redirect_stderr(err):
                code = md.main(["--only", "3"], session=FakeSession({}))
        self.assertEqual(2, code)
        self.assertIn("超出范围", err.getvalue())

    def test_main_only_selects_one(self):
        accounts = [md.Account(token=make_jwt({"userId": "1", "appId": "10"})),
                    md.Account(token=make_jwt({"userId": "2", "appId": "10"}))]
        session = FakeSession({
            md.PATH_CHECKIN_ACTIVITY: FakeResponse(200, activity_payload(1, 1, 1000)),
            md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(7)),
        })
        out = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            with mock.patch.object(md, "parse_accounts_env", return_value=accounts):
                with redirect_stdout(out):
                    code = md.main(["--only", "2", "--json"], session=session)
        self.assertEqual(0, code)
        data = json.loads(out.getvalue())
        self.assertEqual(1, len(data["accounts"]))
        self.assertEqual("2", data["accounts"][0]["userId"])

    def test_main_failed_exit_code(self):
        session = make_session([FakeResponse(401, {"code": 401})])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": JWT}, clear=False):
            with redirect_stdout(out):
                code = md.main([], session=session)
        self.assertEqual(1, code)
        self.assertIn("鉴权失败", out.getvalue())

    def test_main_dir_loads_json_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "114426.json"), "w", encoding="utf-8") as fh:
                json.dump({"token": JWT, "name": "AELV2817"}, fh)
            session = make_session([FakeResponse(200, activity_payload(1, 1, 1000))])
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": ""}, clear=False):
                with redirect_stdout(out):
                    code = md.main(["--dir", tmp, "--json"], session=session)
        self.assertEqual(0, code)
        data = json.loads(out.getvalue())
        self.assertEqual(1, len(data["accounts"]))
        self.assertEqual("AELV2817", data["accounts"][0]["note"])

    def test_main_query_mode(self):
        session = make_session([FakeResponse(200, activity_payload(0, 0, 0))])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": JWT}, clear=False):
            with redirect_stdout(out):
                code = md.main(["--query", "--json"], session=session)
        self.assertEqual(0, code)
        data = json.loads(out.getvalue())
        self.assertEqual("query", data["mode"])
        self.assertEqual("pending", data["accounts"][0]["outcome"])
        self.assertNotIn(md.PATH_DAILY_CHECKIN, session.paths())

    def test_main_dry_run_mode(self):
        session = make_session([FakeResponse(200, activity_payload(0, 0, 0))])
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": JWT}, clear=False):
            with redirect_stdout(out):
                code = md.main(["--dry-run"], session=session)
        self.assertEqual(0, code)
        self.assertIn("[dry-run]", out.getvalue())
        self.assertNotIn(md.PATH_DAILY_CHECKIN, session.paths())

    def test_main_dir_missing(self):
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"MOBOOK_TOKENS": ""}, clear=False):
            with redirect_stderr(err):
                code = md.main(["--dir", "/nonexistent/mobook-dir"], session=FakeSession({}))
        self.assertEqual(2, code)
        self.assertIn("账号目录不存在", err.getvalue())


if __name__ == "__main__":
    unittest.main()


class GrowthTaskTests(unittest.TestCase):
    def _account(self):
        return md.Account(
            token=JWT,
            note="主号",
            bot_id="122478",
            bot_token="bot-token-xyz",
        )

    def test_growth_task_start_chat_claim_and_active_reward(self):
        state = {"status": 0, "task_id": None, "redeemed": False, "chats": 0}

        def task_list(url, body):
            return FakeResponse(
                200,
                {
                    "code": 0,
                    "data": [
                        {
                            "activity": {"activityId": 19, "activityName": "设置定时任务"},
                            "activityRule": {
                                "ruleType": 14,
                                "condition": {"productName": "定时任务"},
                                "benefit": {"point": 300},
                            },
                            "userTaskRecord": {
                                "id": state["task_id"],
                                "status": state["status"],
                                "ext": {"point": 300},
                            },
                        }
                    ],
                },
            )

        def add_task(url, body):
            state["status"] = 1
            state["task_id"] = 118013
            return FakeResponse(200, {"code": 0, "data": {"id": 118013}})

        def chat_service(url, body):
            state["chats"] += 1
            state["status"] = 2
            return FakeResponse(200, {"code": 0, "data": {"session_id": 913195}})

        def earn(url, body):
            state["status"] = 3
            return FakeResponse(200, {"code": 0, "data": {}})

        def redeem(url, body):
            state["redeemed"] = True
            return FakeResponse(200, {"code": 0, "data": {}})

        routes = {
            md.PATH_CHECKIN_ACTIVITY: FakeResponse(200, activity_payload(1, 1, 1000)),
            md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(9996)),
            md.PATH_TASK_LIST: task_list,
            md.PATH_ADD_TASK: add_task,
            md.PATH_SESSION_LIST_PAGE: FakeResponse(200, {"code": 0, "data": [{"session_id": 913195}]}),
            md.PATH_USER_BY_ID: FakeResponse(200, {"code": 0, "data": {"name": "tester"}}),
            md.PATH_CHAT_SERVICE: chat_service,
            md.PATH_EARN_TASK: earn,
            md.PATH_ACTIVE_STAT: FakeResponse(
                200, {"code": 0, "data": {"userActiveStat": {"id": 122704}}}
            ),
            md.PATH_ACTIVE_REWARDS: FakeResponse(
                200, {"code": 0, "data": [{"id": 368092, "status": 1}]}
            ),
            md.PATH_REDEEM_ACTIVE: redeem,
        }
        session = FakeSession(routes)
        with mock.patch.dict(os.environ, {"MOBOOK_TASK_WAIT": "0"}):
            result = md.run_account(session, self._account())
        self.assertEqual("claimed", result.outcome)
        self.assertTrue(result.ok)
        self.assertIn("任务中心领取 1 项 +300 墨滴", result.message)
        self.assertIn("开始任务 1 项", result.message)
        self.assertEqual(1, result.growth["claimed"])
        self.assertEqual(300, result.growth["credit"])
        self.assertEqual(1, result.growth["active"])
        self.assertEqual(1, state["chats"])
        self.assertTrue(state["redeemed"])
        self.assertIn(md.PATH_ADD_TASK, session.paths())
        self.assertIn(md.PATH_EARN_TASK, session.paths())
        self.assertIn(md.PATH_CHAT_SERVICE, session.paths())
        self.assertIn(md.PATH_REDEEM_ACTIVE, session.paths())

    def test_growth_skipped_without_bot_token(self):
        session = make_session([FakeResponse(200, activity_payload(1, 1, 1000))])
        result = md.run_account(session, md.Account(token=JWT))
        self.assertEqual("already", result.outcome)
        self.assertIsNone(result.growth)
        self.assertEqual(
            [md.PATH_CHECKIN_ACTIVITY, md.PATH_POINT_ACCOUNT], session.paths()
        )

    def test_growth_no_actions_keeps_already(self):
        session = FakeSession(
            {
                md.PATH_CHECKIN_ACTIVITY: FakeResponse(200, activity_payload(1, 1, 1000)),
                md.PATH_POINT_ACCOUNT: FakeResponse(200, balance_payload(9996)),
                md.PATH_TASK_LIST: FakeResponse(
                    200,
                    {
                        "code": 0,
                        "data": [
                            {
                                "activity": {"activityId": 19},
                                "activityRule": {"ruleType": 14, "benefit": {"point": 300}},
                                "userTaskRecord": {"id": 1, "status": 3, "ext": {"point": 300}},
                            }
                        ],
                    },
                ),
                md.PATH_ACTIVE_STAT: FakeResponse(200, {"code": 0, "data": {}}),
            }
        )
        with mock.patch.dict(os.environ, {"MOBOOK_TASK_WAIT": "0"}):
            result = md.run_account(session, self._account())
        self.assertEqual("already", result.outcome)
        self.assertEqual(0, result.growth["claimed"])
        self.assertIn("今日已签到", result.message)
