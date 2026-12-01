"""
aibot_sender.py —— 企业微信「机器人身份」消息发送封装
=========================================================

核心职责：
    以【智能机器人（aibot）身份】向私聊或群聊发送消息。

为什么必须用机器人身份？
    企业微信存在两条独立发送通道，身份不同：

    ┌──────────────────────┬──────────────────┬──────────────────────────┐
    │ 通道                 │ 身份             │ 群里/私聊中的显示         │
    ├──────────────────────┼──────────────────┼──────────────────────────┤
    │ message_send         │ 授权真人身份      │ 显示为本人姓名、蓝色气泡  │
    │ （真人通道）         │                  │ 可撤回，仅支持纯文本      │
    ├──────────────────────┼──────────────────┼──────────────────────────┤
    │ message_aibot_send   │ 智能机器人 aibot  │ 显示为「机器人」标识      │
    │ （机器人通道）       │                  │ 支持 Markdown/图片/文件等 │
    └──────────────────────┴──────────────────┴──────────────────────────┘

    自动回复/日报推送这类「系统自动发出的消息」，必须走机器人通道，
    否则群里会显示成某个同事本人发的消息，既误导他人，又能被本人撤回。

依赖：
    wecom-cli（@wecom/cli，版本 >= 1.2.1），需已完成企业微信授权。
"""

from __future__ import annotations

import json
import subprocess
from typing import Optional


class AibotSender:
    """以机器人身份发送企业微信消息的封装类。"""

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
        """获取授权人 ID（可作为给本人发消息时的 chat_id）。"""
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
            # 某些版本返回非标准 JSON，这里做一次宽容处理
            return []
        return data.get("sessions", [])

    def find_session(self, keyword: str) -> Optional[dict]:
        """按群名/会话名模糊匹配唯一会话，返回该会话 dict（含 chat_id）。"""
        sessions = self.list_sessions()
        matched = [s for s in sessions if keyword in (s.get("chat_name") or "")]
        if len(matched) == 1:
            return matched[0]
        return None

    # ------------------------------------------------------------
    # 发送能力（全部以机器人身份）
    # ------------------------------------------------------------
    def send_markdown(self, chat_id: str, content: str) -> str:
        """发送 Markdown 消息（机器人身份）。content 最长 20480 字节。"""
        return self._send(
            chat_id=chat_id,
            msg_type="markdown",
            markdown={"content": content},
        )

    def send_text(self, chat_id: str, content: str) -> str:
        """发送纯文本（也按 Markdown 发送，机器人身份）。"""
        return self.send_markdown(chat_id, content)

    def send_image(self, chat_id: str, media_id: str) -> str:
        """发送图片（media_id 需先以 type=image 上传获得）。"""
        return self._send(chat_id=chat_id, msg_type="image", image={"media_id": media_id})

    def send_file(self, chat_id: str, media_id: str) -> str:
        """发送文件（media_id 需先以 type=file 上传获得）。"""
        return self._send(chat_id=chat_id, msg_type="file", file={"media_id": media_id})

    def send_voice(self, chat_id: str, media_id: str) -> str:
        """发送语音（仅支持 AMR 格式）。"""
        return self._send(chat_id=chat_id, msg_type="voice", voice={"media_id": media_id})

    def send_video(self, chat_id: str, media_id: str, title: str = "", description: str = "") -> str:
        """发送视频。"""
        video: dict = {"media_id": media_id}
        if title:
            video["title"] = title
        if description:
            video["description"] = description
        return self._send(chat_id=chat_id, msg_type="video", video=video)

    # ------------------------------------------------------------
    # 内部实现
    # ------------------------------------------------------------
    def _send(self, chat_id: str, msg_type: str, **content: dict) -> str:
        """
        统一发送入口。

        关键点：命令固定为 `message aibot send`（机器人身份），
        切勿使用真人通道的 `message_send`，否则消息会显示为授权人本人发送。
        """
        payload: dict = {
            "chat_id": chat_id,
            "msg_type": msg_type,
        }
        # 只携带与 msg_type 同名的一个内容对象
        payload.update(content)
        return self._run("message", "aibot", "send", "--json", json.dumps(payload, ensure_ascii=False))


# ------------------------------------------------------------
# 快捷函数（供其它模块直接调用）
# ------------------------------------------------------------
_default_sender: Optional[AibotSender] = None


def get_sender() -> AibotSender:
    """获取全局单例发送器。"""
    global _default_sender
    if _default_sender is None:
        _default_sender = AibotSender()
    return _default_sender


def reply_markdown(chat_id: str, content: str) -> str:
    """快捷：以机器人身份回复一条 Markdown 消息。"""
    return get_sender().send_markdown(chat_id, content)
