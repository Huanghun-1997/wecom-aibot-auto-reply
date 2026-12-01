"""
auto_reply_demo.py —— 演示：主动拉取会话 + 以机器人身份回复
===============================================================

与 callback_server.py（被动回调）不同，本示例演示「主动模式」：
    1. 列出当前可发送消息的会话（单聊 + 群聊）
    2. 匹配目标会话
    3. 以机器人身份发送一条消息

适用于：
    - 定时推送日报 / 提醒
    - 主动触达某个群或某个人
    - 快速验证机器人身份发送是否正常

运行：
    python examples/auto_reply_demo.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# 把 server 目录加入模块搜索路径
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))

from aibot_sender import AibotSender  # noqa: E402


def main():
    sender = AibotSender()

    # 1. 列出可发送的会话
    print("当前可发送消息的会话：")
    sessions = sender.list_sessions()
    if not sessions:
        print("  （无会话，请确认机器人最近有消息往来，或已授权）")
    for i, s in enumerate(sessions, 1):
        kind = "群聊" if s.get("chat_type") == "group" else "单聊"
        print(f"  {i}. [{kind}] {s.get('chat_name')}  最后消息: {s.get('last_msg_time')}")

    # 2. 演示：按名称匹配一个会话并发送
    target = sender.find_session("测试")  # 改成你的群名/会话名
    if target:
        chat_id = target["chat_id"]
        content = "您好，这是机器人身份的自动回复测试消息。"
        sender.send_markdown(chat_id, content)
        print(f"已向「{target['chat_name']}」发送机器人身份消息")
    else:
        print("\n未匹配到目标会话。可修改 find_session 中的关键词后重试。")


if __name__ == "__main__":
    main()
