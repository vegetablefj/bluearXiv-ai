import json
import traceback
import unittest
from unittest.mock import patch

import requests

from scripts.qq_bot_client import QQBotError, send_group_message, send_group_messages


APP_ID = "1900000000"
APP_SECRET = "private-app-secret-for-test"
GROUP_OPENID = "A1B2C3D4E5A1B2C3D4E5"
CONTENT = "论文日报\n今日更新 2 篇。"
TOKEN = "private-access-token-for-test"
TRACE_ID = "4a8a61565b909f199b1ec169fdd6f49e"


def reply(status, body, trace_id=None):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode("utf-8")
    if trace_id is not None:
        response.headers["X-Tps-Trace-ID"] = trace_id
    return response


class QQBotClientTests(unittest.TestCase):
    def setUp(self):
        session_factory = patch("scripts.qq_bot_client.requests.Session")
        self.factory = session_factory.start()
        self.addCleanup(session_factory.stop)
        self.session = self.factory.return_value.__enter__.return_value

    def send(self, group_openid=GROUP_OPENID):
        return send_group_message(APP_ID, APP_SECRET, group_openid, CONTENT)

    def test_posts_one_proactive_text_message(self):
        self.session.post.side_effect = [
            reply(200, {"access_token": TOKEN}),
            reply(200, {"id": "qq-message-id"}),
        ]

        self.assertEqual(self.send(), "qq-message-id")
        token_call, message_call = self.session.post.call_args_list
        self.assertEqual(token_call.args[0], "https://api.bot.qq.com/app/getAppAccessToken")
        self.assertEqual(token_call.kwargs["json"], {"appId": APP_ID, "clientSecret": APP_SECRET})
        self.assertEqual(message_call.args[0], f"https://api.bot.qq.com/v2/groups/{GROUP_OPENID}/messages")
        self.assertEqual(message_call.kwargs["json"], {"msg_type": 0, "content": CONTENT})
        self.assertEqual(message_call.kwargs["headers"]["Authorization"], f"QQBot {TOKEN}")
        self.assertIs(self.session.trust_env, False)
        for call in (token_call, message_call):
            self.assertIs(call.kwargs["allow_redirects"], False)
            self.assertTrue(all(timeout > 0 for timeout in call.kwargs["timeout"]))

    def test_refuses_invalid_destination_before_network(self):
        for group_openid in ("", "test/../users", "other?group=123"):
            with self.subTest(group_openid=group_openid), self.assertRaises(ValueError):
                self.send(group_openid)
        self.factory.assert_not_called()

    def test_authentication_error_with_http_success_prevents_send(self):
        self.session.post.return_value = reply(200, {"code": 100016, "message": APP_SECRET})

        with self.assertRaisesRegex(QQBotError, "QQ 错误码 100016") as failure:
            self.send()

        self.assertNotIn(APP_SECRET, str(failure.exception))
        self.session.post.assert_called_once()

    def test_permission_error_preserves_only_safe_diagnostics(self):
        self.session.post.side_effect = [
            reply(200, {"access_token": TOKEN}),
            reply(403, {"err_code": 40034105, "message": CONTENT, "trace_id": TRACE_ID}, trace_id=APP_SECRET),
        ]

        with self.assertRaisesRegex(QQBotError, "QQ 错误码 40034105") as failure:
            self.send()

        diagnostic = str(failure.exception)
        self.assertIn(TRACE_ID, diagnostic)
        for sensitive in (APP_SECRET, TOKEN, GROUP_OPENID, CONTENT):
            self.assertNotIn(sensitive, diagnostic)
        self.assertEqual(self.session.post.call_count, 2)

    def test_timeout_does_not_retry_or_expose_transport_details(self):
        self.session.post.side_effect = [reply(200, {"access_token": TOKEN}), requests.Timeout(TOKEN)]

        with self.assertRaisesRegex(QQBotError, "无法确认结果") as failure:
            self.send()

        self.assertEqual(self.session.post.call_count, 2)
        self.assertNotIn(TOKEN, "".join(traceback.format_exception(failure.exception)))

    def test_http_success_without_message_id_leaves_delivery_unconfirmed(self):
        self.session.post.side_effect = [reply(200, {"access_token": TOKEN}), reply(200, {})]

        with self.assertRaisesRegex(QQBotError, "结果无法确认"):
            self.send()

        self.assertEqual(self.session.post.call_count, 2)

    def test_authenticates_once_and_sends_parts_in_order(self):
        parts = [CONTENT, "完整摘要", "祝大家科研顺利喵!"]
        ids = ["message1", "message2", "message3"]
        self.session.post.side_effect = [reply(200, {"access_token": TOKEN})] + [
            reply(200, {"id": message_id}) for message_id in ids
        ]

        self.assertEqual(send_group_messages(APP_ID, APP_SECRET, GROUP_OPENID, parts), ids)
        token_call, *message_calls = self.session.post.call_args_list
        self.assertTrue(token_call.args[0].endswith("/app/getAppAccessToken"))
        self.assertEqual([call.kwargs["json"] for call in message_calls], [
            {"msg_type": 0, "content": part} for part in parts
        ])
        self.assertTrue(all(call.kwargs["headers"]["Authorization"] == f"QQBot {TOKEN}" for call in message_calls))

    def test_validates_every_part_before_network(self):
        for invalid_parts in ([], CONTENT, [CONTENT, " "], [CONTENT, None]):
            with self.subTest(parts=invalid_parts), self.assertRaises(ValueError):
                send_group_messages(APP_ID, APP_SECRET, GROUP_OPENID, invalid_parts)
        self.factory.assert_not_called()

    def test_long_batch_paces_after_the_first_twenty_posts(self):
        clock = 0.0
        posts_at = []
        waits = []

        def post(url, **kwargs):
            nonlocal clock
            if url.endswith("/app/getAppAccessToken"):
                return reply(200, {"access_token": TOKEN})
            posts_at.append(clock)
            clock += 0.25
            return reply(200, {"id": f"message{len(posts_at)}"})

        def advance(seconds):
            nonlocal clock
            waits.append((len(posts_at), seconds))
            clock += seconds

        self.session.post.side_effect = post
        parts = [f"日报第 {index} 条" for index in range(1, 23)]
        with (
            patch("scripts.qq_bot_client.monotonic", side_effect=lambda: clock),
            patch("scripts.qq_bot_client.sleep", side_effect=advance),
        ):
            ids = send_group_messages(APP_ID, APP_SECRET, GROUP_OPENID, parts)

        self.assertEqual(len(ids), 22)
        self.assertEqual(posts_at[:20], [index * 0.25 for index in range(20)])
        self.assertEqual(waits, [(20, 56.25)])
        for first, later in zip(posts_at, posts_at[20:]):
            self.assertGreater(later - first, 60)

    def test_stops_after_uncertain_part_and_reports_progress(self):
        parts = [CONTENT, "无法确认的摘要", "本条不应发送"]
        self.session.post.side_effect = [
            reply(200, {"access_token": TOKEN}),
            reply(200, {"id": "message1"}),
            requests.Timeout(TOKEN),
        ]

        with self.assertRaisesRegex(QQBotError, r"第 2/3 条（此前已受理 1 条）.*无法确认结果") as failure:
            send_group_messages(APP_ID, APP_SECRET, GROUP_OPENID, parts)

        self.assertEqual(self.session.post.call_count, 3)
        self.assertEqual(self.session.post.call_args.kwargs["json"]["content"], parts[1])
        diagnostic = "".join(traceback.format_exception(failure.exception))
        for sensitive in (APP_SECRET, TOKEN, GROUP_OPENID, *parts):
            self.assertNotIn(sensitive, diagnostic)
