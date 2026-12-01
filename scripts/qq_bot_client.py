"""Server-side client for the official QQ group message API."""

import re
from collections import deque
from collections.abc import Sequence
from time import monotonic, sleep

import requests


API_BASE = "https://api.bot.qq.com"
REQUEST_TIMEOUT = (5, 10)
GROUP_MESSAGES_PER_MINUTE = 20
# Keep one second of margin around QQ's 60-second window.
GROUP_MESSAGE_WINDOW_SECONDS = 61


class QQBotError(RuntimeError):
    """A QQ API failure safe to print in automation logs."""


def _post_for(session, path, body, *, stage, field, sensitive, headers=None):
    try:
        with session.post(
            API_BASE + path,
            json=body,
            headers=headers,
            allow_redirects=False,
            timeout=REQUEST_TIMEOUT,
        ) as response:
            status = response.status_code
            header_trace_id = response.headers.get("X-Tps-Trace-ID")
            try:
                result = response.json()
            except ValueError:
                result = {}
    except requests.RequestException:
        raise QQBotError(f"{stage}未收到响应，无法确认结果。") from None

    if not isinstance(result, dict):
        result = {}
    code = next(
        (
            value
            for value in (result.get("err_code"), result.get("code"))
            if type(value) is int and 0 < value < 1_000_000_000
        ),
        None,
    )
    value = result.get(field)
    if 200 <= status < 300 and code is None and isinstance(value, str) and value.strip():
        return value

    details = [f"HTTP {status}"]
    if code is not None:
        details.append(f"QQ 错误码 {code}")
    for trace_id in (header_trace_id, result.get("trace_id")):
        if (
            isinstance(trace_id, str)
            and re.fullmatch(r"[A-Za-z0-9-]{16,128}", trace_id)
            and all(trace_id not in item for item in sensitive)
        ):
            details.append(f"TraceID {trace_id}")
            break
    status_detail = "，".join(details)
    if (200 <= status < 300 and code is None) or status >= 500:
        raise QQBotError(f"{stage}结果无法确认（{status_detail}）。")
    raise QQBotError(f"{stage}被拒绝（{status_detail}）。")


def send_group_message(app_id: str, app_secret: str, group_openid: str, content: str) -> str:
    """Send one proactive text message and return the QQ message ID."""
    return send_group_messages(app_id, app_secret, group_openid, (content,))[0]


def send_group_messages(app_id: str, app_secret: str, group_openid: str, messages: Sequence[str]) -> list[str]:
    """Send the messages in order and stop at the first failure without retrying."""
    if not isinstance(app_id, str) or not re.fullmatch(r"[0-9]+", app_id):
        raise ValueError("QQ AppID 格式无效。")
    if not isinstance(app_secret, str) or not app_secret.strip():
        raise ValueError("QQ AppSecret 不能为空。")
    if not isinstance(group_openid, str) or not re.fullmatch(r"[A-Za-z0-9_=-]+", group_openid):
        raise ValueError("QQ 群 OpenID 格式无效。")
    if isinstance(messages, str) or not isinstance(messages, Sequence):
        raise ValueError("QQ 群消息须按顺序提供为一组文本。")
    contents = tuple(messages)
    if not contents or any(not isinstance(content, str) or not content.strip() for content in contents):
        raise ValueError("QQ 群消息内容不能为空。")

    path = f"/v2/groups/{group_openid}/messages"
    sensitive = (app_secret, group_openid, *contents)
    with requests.Session() as session:
        session.trust_env = False
        token = _post_for(
            session,
            "/app/getAppAccessToken",
            {"appId": app_id, "clientSecret": app_secret},
            stage="QQ 凭证验证",
            field="access_token",
            sensitive=sensitive,
        )
        if not re.fullmatch(r"[!-~]+", token):
            raise QQBotError("QQ 凭证验证返回了无效的访问令牌。")

        headers = {"Authorization": f"QQBot {token}", "X-Union-Appid": app_id}
        sensitive += (token,)
        ids = []
        accepted_at = deque(maxlen=GROUP_MESSAGES_PER_MINUTE)
        for index, content in enumerate(contents, start=1):
            if len(accepted_at) == GROUP_MESSAGES_PER_MINUTE:
                delay = accepted_at[0] + GROUP_MESSAGE_WINDOW_SECONDS - monotonic()
                if delay > 0:
                    sleep(delay)
            stage = "QQ 群消息发送"
            if len(contents) > 1:
                stage += f"第 {index}/{len(contents)} 条（此前已受理 {len(ids)} 条）"
            # A timed-out POST may already have reached QQ.
            ids.append(_post_for(
                session,
                path,
                {"msg_type": 0, "content": content},
                stage=stage,
                field="id",
                sensitive=sensitive,
                headers=headers,
            ))
            accepted_at.append(monotonic())
        return ids
