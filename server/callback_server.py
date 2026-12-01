"""
callback_server.py —— 企业微信「本人身份自动回复」主程序
==========================================================

功能：
    1. 接收企业微信推送的消息（回调模式）
    2. 区分「单聊」与「群聊」
    3. 交给 AI 引擎生成回复
    4. 以【本人身份】把回复发回给客户

回复策略（可配置）：
    - 单聊：客户私聊本人 → 有问必答
    - 群聊：默认「仅在被 @本人 时回复」，避免无差别刷屏；
            可配置为「命中业务关键词即回复」

关键区分逻辑（依据官方文档）：
    - 单聊消息：XML 中只有 FromUserName（发送者）+ ToUserName（企业 CorpID）
                 → 回复对象 = FromUserName
    - 内部群聊：XML 中额外携带 <ChatId>（群唯一 ID）→ 回复对象 = ChatId
    - 外部客户群：XML 中携带 <ExternalChatId>（wr_ 开头）→ 回复对象 = ExternalChatId

发送通道：
    本人身份（message send，纯文本）。注意：仅支持纯文本，最长 2048 字符。

安全提醒：
    本文件不含任何真实密钥，全部从环境变量读取。
    切勿把企业 CorpID / Token / EncodingAESKey 提交到公开仓库。

部署：
    pip install -r requirements.txt
    python callback_server.py
    生产环境：gunicorn -w 2 -b 0.0.0.0:8080 callback_server:app
"""

from __future__ import annotations

import base64
import hashlib
import os
import struct
import threading
import xml.etree.ElementTree as ET
from datetime import datetime

from flask import Flask, request
from Crypto.Cipher import AES

from message_sender import MessageSender
from ai_engine import AiEngine

# ============================================================
# 配置区 —— 全部从环境变量读取，不硬编码任何真实密钥
# ============================================================
CORP_ID = os.environ.get("WECOM_CORP_ID", "")          # 企业 ID（如 wwxxxxxxxxxxxx）
TOKEN = os.environ.get("WECOM_TOKEN", "")              # 回调 Token（与后台配置一致）
ENCODING_AES_KEY = os.environ.get("WECOM_AES_KEY", "") # 43 位 EncodingAESKey

# 本人姓名：用于判断群聊里是否 @ 了本人（仅被 @ 时才回复）
MY_NAME = os.environ.get("WECOM_MY_NAME", "")

# 是否开启自动回复（默认关闭，确认配置无误后再开启）
AUTO_REPLY = os.environ.get("WECOM_AUTO_REPLY", "false").lower() in ("1", "true", "yes")

# 群聊回复策略：
#   mention  —— 仅在被 @本人 时回复（默认，避免刷屏）
#   keyword  —— 命中业务关键词即回复（需配合 WECOM_KEYWORDS）
GROUP_REPLY_MODE = os.environ.get("WECOM_GROUP_REPLY_MODE", "mention")

# 业务关键词（GROUP_REPLY_MODE=keyword 时生效，逗号分隔）
KEYWORDS = [k.strip() for k in os.environ.get("WECOM_KEYWORDS", "").split(",") if k.strip()]


# ============================================================
# 企业微信消息加解密（官方算法实现）
# ============================================================
class WXBizMsgCrypt:
    def __init__(self, token: str, encoding_aes_key: str, corp_id: str):
        self.token = token
        self.corp_id = corp_id
        self.aes_key = base64.b64decode(encoding_aes_key + "=")

    def _verify_signature(self, msg_signature, timestamp, nonce, encrypt) -> bool:
        sort_list = sorted([self.token, timestamp, nonce, encrypt])
        sha1 = hashlib.sha1("".join(sort_list).encode()).hexdigest()
        return sha1 == msg_signature

    def _decrypt_aes(self, text: str) -> tuple[str, str]:
        cipher = AES.new(self.aes_key, AES.MODE_CBC, self.aes_key[:16])
        plain_text = cipher.decrypt(base64.b64decode(text))
        pad = plain_text[-1]
        plain_text = plain_text[:-pad]
        content = plain_text[16:]
        xml_len = struct.unpack(">I", content[:4])[0]
        xml_content = content[4:4 + xml_len].decode("utf-8")
        corp_id = content[4 + xml_len:].decode("utf-8")
        return xml_content, corp_id

    def verify_url(self, msg_signature, timestamp, nonce, echostr) -> str:
        if not self._verify_signature(msg_signature, timestamp, nonce, echostr):
            raise ValueError("签名验证失败")
        cipher = AES.new(self.aes_key, AES.MODE_CBC, self.aes_key[:16])
        plain = cipher.decrypt(base64.b64decode(echostr))
        pad = plain[-1]
        plain = plain[:-pad]
        msg_len = struct.unpack(">I", plain[16:20])[0]
        return plain[20:20 + msg_len].decode("utf-8")

    def decrypt_msg(self, msg_signature, timestamp, nonce, encrypt_xml) -> str:
        tree = ET.fromstring(encrypt_xml)
        encrypt = tree.find("Encrypt").text
        if not self._verify_signature(msg_signature, timestamp, nonce, encrypt):
            raise ValueError("签名验证失败")
        xml_content, corp_id = self._decrypt_aes(encrypt)
        if corp_id != self.corp_id:
            raise ValueError(f"CorpID 不匹配: 期望 {self.corp_id}, 实际 {corp_id}")
        return xml_content


# ============================================================
# 消息路由与回复
# ============================================================
def is_group_msg(msg_tree: ET.Element) -> bool:
    """判断是否群聊消息：内部群带 ChatId，外部群带 ExternalChatId。"""
    return (
        msg_tree.find("ChatId") is not None
        or msg_tree.find("ExternalChatId") is not None
    )


def resolve_reply_target(msg_tree: ET.Element, from_user: str) -> tuple[str, str]:
    """返回 (回复对象 chat_id, 会话类型)。会话类型：single / group。"""
    if msg_tree.find("ChatId") is not None:
        return msg_tree.find("ChatId").text, "group"
    if msg_tree.find("ExternalChatId") is not None:
        return msg_tree.find("ExternalChatId").text, "group"
    return from_user, "single"


def should_reply_in_group(content: str) -> bool:
    """判断群聊消息是否应该回复。"""
    if GROUP_REPLY_MODE == "keyword":
        return any(k in content for k in KEYWORDS)
    # 默认 mention 模式：被 @本人 才回复
    if MY_NAME and f"@{MY_NAME}" in content:
        return True
    return False


app = Flask(__name__)
crypt = WXBizMsgCrypt(TOKEN, ENCODING_AES_KEY, CORP_ID)
sender = MessageSender()
engine = AiEngine(
    api_base=os.environ.get("AI_API_BASE", ""),
    api_key=os.environ.get("AI_API_KEY", ""),
    model=os.environ.get("AI_MODEL", "qwen-plus"),
)

# 并发保护：防止同一条消息被重复回复
_reply_lock = threading.Lock()
_replied_msg_ids: set[str] = set()


@app.route("/wecom/callback", methods=["GET", "POST"])
def wecom_callback():
    msg_signature = request.args.get("msg_signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")

    # ---------- URL 验证 ----------
    if request.method == "GET":
        echostr = request.args.get("echostr", "")
        if not echostr:
            return "缺少 echostr 参数", 400
        try:
            return crypt.verify_url(msg_signature, timestamp, nonce, echostr)
        except Exception as e:  # noqa: BLE001
            return str(e), 403

    # ---------- 接收消息 ----------
    raw_body = request.get_data(as_text=True)
    try:
        xml_content = crypt.decrypt_msg(msg_signature, timestamp, nonce, raw_body)
        msg_tree = ET.fromstring(xml_content)

        msg_type = msg_tree.find("MsgType").text
        msg_id = msg_tree.find("MsgId").text if msg_tree.find("MsgId") is not None else ""

        # 只处理文本消息
        if msg_type != "text":
            return ""

        content = msg_tree.find("Content").text or ""
        from_user = msg_tree.find("FromUserName").text

        # 判定会话类型与回复对象
        reply_target, chat_type = resolve_reply_target(msg_tree, from_user)

        # 群聊且不符合回复策略 → 不回复
        if chat_type == "group" and not should_reply_in_group(content):
            return ""

        # 去重：避免企微重试导致重复回复
        if msg_id and msg_id in _replied_msg_ids:
            return ""
        if msg_id:
            _replied_msg_ids.add(msg_id)

        # 生成并发送回复（异步处理，避免阻塞回调响应）
        def _do_reply():
            try:
                if AUTO_REPLY:
                    reply = engine.chat(content)
                else:
                    reply = "（自动回复已关闭，这是测试消息）"
                sender.send_text(reply_target, reply)
                print(f"[回复] {chat_type} -> {reply_target}: {reply[:40]}...")
            except Exception as e:  # noqa: BLE001
                print(f"[回复失败] {e}")

        threading.Thread(target=_do_reply, daemon=True).start()

    except Exception as e:  # noqa: BLE001
        print(f"[消息] 处理失败: {e}")

    # 始终返回 200，避免企微重复推送
    return ""


@app.route("/health", methods=["GET"])
def health():
    return {
        "status": "ok",
        "auto_reply": AUTO_REPLY,
        "group_reply_mode": GROUP_REPLY_MODE,
        "time": datetime.now().isoformat(),
    }


if __name__ == "__main__":
    print("=" * 60)
    print("企业微信本人身份自动回复服务 启动中...")
    print(f"  自动回复开关: {AUTO_REPLY}")
    print(f"  本人姓名: {MY_NAME or '(未配置)'}")
    print(f"  群聊回复策略: {GROUP_REPLY_MODE}")
    print(f"  回调 URL: http://YOUR_SERVER_IP:8080/wecom/callback")
    print("=" * 60)
    app.run(host="0.0.0.0", port=8080, debug=True)
