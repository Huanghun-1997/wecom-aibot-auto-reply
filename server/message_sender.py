"""
message_sender.py —— 企业微信「本人身份」消息发送封装
=========================================================

核心职责：
    以【授权本人身份】（即成振鹏本人，而非机器人）向客户私聊或群聊发送消息。

为什么用本人身份？
    面向客户的自动回复，以真人身份回复更自然、更有信任感——客户看到的是
    「成振鹏」在回复，而不是一个冷冰冰的机器人标识。

企业微信的两条发送通道（务必区分）：

    ┌──────────────────────┬──────────────────┬──────────────────────────┐
    │ 通道                 │ 身份             │ 群/私聊中的显示           │
    ├──────────────────────┼──────────────────┼──────────────────────────┤
    │ message send         │ 授权本人身份      │ 显示为本人姓名、蓝色气泡  │
    │ （本人通道，本项目用）│                  │ 仅支持纯文本 text         │
    ├──────────────────────┼──────────────────┼──────────────────────────┤
    │ message aibot send   │ 智能机器人 aibot  │ 显示为「机器人」标识      │
    │ （机器人通道，备用）  │                  │ 支持 Markdown/图片/文件等 │
    └──────────────────────┴──────────────────┴──────────────────────────┘

    本项目默认使用「本人身份」通道（message send）。
    机器人通道作为备选保留，用于需要 Markdown/图片等富文本的场景。

限制说明：
    - 本人身份通道仅支持纯文本（text），单条最长 2048 字符。
    - 无法发送 Markdown 格式、图片、文件、语音、视频（这些需机器人通道）。

依赖：
    wecom-cli（@wecom/cli，版本 >= 1.2.1），需已完成企业微信授权。
"""

from __future__ import annotations

import json
import subprocess
from typing import Optional


class MessageSender:
    """企业微信消息发送封装类。默认走本人身份通道。"""

    def __init__(self, cli: str = "wecom-cli"):
        self.cli = cli

    # ------------------------------------------------------------
    # 基础能力
    # ------------------------------------------------------------
    def _run(self, *args: str) -> str:
        """执行 wecom-cli 命令并返回 stdout。"""
        cmd = [self.cli, *args]
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"wecom-cli 执行失败: {' '.join(cmd)}\n{result.stderr or result.stdout}"
            )
        return result.stdout.strip()

    def whoami(self) -> str:
        """获取授权本人 ID（可作为给本人发消息时的 chat_id）。"""
        return self._run("identity", "whoami")

    def list_sessions(self) -> list[dict]:
        """
        获取当前可发送消息的会话列表（单聊 + 群聊）。

        返回项含字段：chat_id / chat_name / chat_type(single|group) / last_msg_time。
        """
        raw = self._run("message", "aibot", "sessions", "list")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return data.get("sessions", [])

    def find_session(self, keyword: str) -> Optional[dict]:
        """按群名/会话名模糊匹配唯一会话，返回该会话 dict（含 chat_id）。"""
        sessions = self.list_sessions()
        matched = [s for s in sessions if keyword in (s.get("chat_name") or "")]
        return matched[0] if len(matched) == 1 else None

    # ------------------------------------------------------------
    # 发送能力
    # ------------------------------------------------------------
    def send_text(self, chat_id: str, content: str) -> str:
        """
        以【本人身份】发送纯文本消息（本项目主推通道）。

        注意：content 最长 2048 字符，超长请自行分段发送。
        """
        payload = {
            "chat_id": chat_id,
            "msg_type": "text",
            "text": {"content": content},
        }
        return self._run("message", "send", "--json", json.dumps(payload, ensure_ascii=False))

    # ---- 以下是机器人通道（备用，仅富文本场景需要）----
    def send_markdown(self, chat_id: str, content: str) -> str:
        """以机器人身份发送 Markdown 消息（备用）。"""
        return self._send_aibot(chat_id, "markdown", {"markdown": {"content": content}})

    def send_image(self, chat_id: str, media_id: str) -> str:
        """以机器人身份发送图片（备用）。"""
        return self._send_aibot(chat_id, "image", {"image": {"media_id": media_id}})

    def _send_aibot(self, chat_id: str, msg_type: str, content: dict) -> str:
        """机器人通道统一入口（备用）。"""
        payload = {"chat_id": chat_id, "msg_type": msg_type}
        payload.update(content)
        return self._run("message", "aibot", "send", "--json", json.dumps(payload, ensure_ascii=False))


# ------------------------------------------------------------
# 快捷函数（供其它模块直接调用）
# ------------------------------------------------------------
_default_sender: Optional[MessageSender] = None


def get_sender() -> MessageSender:
    """获取全局单例发送器。"""
    global _default_sender
    if _default_sender is None:
        _default_sender = MessageSender()
    return _default_sender


def reply_text(chat_id: str, content: str) -> str:
    """快捷：以本人身份回复一条纯文本消息。"""
    return get_sender().send_text(chat_id, content)
