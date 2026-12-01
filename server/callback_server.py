"""
callback_server.py —— 企业微信智能机器人 URL 回调服务器（本人身份自动回复）
============================================================================

背景（为什么重写）：
    旧版基于「企业微信自建应用」的 XML 回调（带 CorpID 的 WXBizMsgCrypt）。
    但本项目实际接入的是「智能机器人（API 模式）」的 URL 回调，两者协议不同：
      1. 回调消息是 JSON 格式，加密后的传输体是 {"encrypt": "..."}
      2. 加解密用 WXBizJsonMsgCrypt（JSON 版），且 ReceiveId 必须为【空字符串】
         （不是 CorpID，也不是 bot_id —— 这是最容易踩的坑）
      3. 消息字段为：msgid / chatid / chattype / from.userid / response_url / msgtype / text.content

触发场景（企业微信官方定义）：
    - 用户在群里 @智能机器人 发文本
    - 用户在单聊中直接向智能机器人发文本/图片/语音/文件/视频

回复身份：
    - self（默认）：以【授权本人身份】用 wecom-cli message send 把回复发回
      群聊回复目标 = chatid；单聊回复目标 = from.userid
    - bot（备用）：用回调里的 response_url 以机器人身份被动回复

关键约束：
    - 企业微信要求回调在约 5 秒内响应，否则会重试。因此收到消息后先解密、立刻
      返回 success，真正的回复放到后台线程执行，不阻塞响应。

依赖：flask + pycryptodome（pip install -r requirements.txt）
部署：需要公网可访问的地址（云服务器或内网穿透），并在企微后台配置 URL/Token/AESKey。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import threading
from typing import Optional

from flask import Flask, Response, request
from Crypto.Cipher import AES

from message_sender import MessageSender

# ============================================================
# 配置区 —— 全部从环境变量读取，不硬编码任何真实密钥
# ============================================================
TOKEN = os.environ.get("WECOM_TOKEN", "")              # 回调 Token（与后台配置一致）
ENCODING_AES_KEY = os.environ.get("WECOM_AES_KEY", "")  # 43 位 EncodingAESKey

# 智能机器人场景下，ReceiveId 必须为空字符串（不是 CorpID / bot_id）
RECEIVE_ID = os.environ.get("WECOM_RECEIVE_ID", "")

# 固定回复内容（用户需求：对提问的人回复“好的”）
REPLY_TEXT = os.environ.get("WECOM_REPLY_TEXT", "好的")

# 回复身份：self=本人身份（message send，默认）/ bot=机器人身份（response_url 被动回复）
REPLY_MODE = os.environ.get("WECOM_REPLY_MODE", "self")

# 是否只处理文本消息（默认只回复文本，图片/语音/文件等不自动回复，避免乱回）
TEXT_ONLY = os.environ.get("WECOM_TEXT_ONLY", "true").lower() in ("1", "true", "yes")


# ============================================================
# 企业微信智能机器人 JSON 消息加解密（WXBizJsonMsgCrypt 等价实现）
# ============================================================
class WXBizJsonMsgCrypt:
    """智能机器人 JSON 回调的加解密：验签 + AES-256-CBC 解密。"""

    def __init__(self, token: str, encoding_aes_key: str, receive_id: str = ""):
        self.token = token
        self.receive_id = receive_id
        # 43 位 EncodingAESKey 补一个 "=" 成 44 位，再 base64 解码得到 32 字节密钥
        self.aes_key = base64.b64decode(encoding_aes_key + "=")

    @staticmethod
    def _sha1(*parts: str) -> str:
        # 官方签名算法：将 token/timestamp/nonce/encrypt 按字典序排序后拼接做 sha1
        return hashlib.sha1("".join(sorted(parts)).encode("utf-8")).hexdigest()

    def _verify_signature(self, msg_signature: str, timestamp: str, nonce: str, encrypt: str) -> bool:
        return self._sha1(self.token, timestamp, nonce, encrypt) == msg_signature

    def _decrypt(self, encrypt: str) -> tuple[str, str]:
        """AES-256-CBC 解密，返回 (明文内容, receive_id)。"""
        cipher = AES.new(self.aes_key, AES.MODE_CBC, self.aes_key[:16])
        plain_text = cipher.decrypt(base64.b64decode(encrypt))
        # 去掉 PKCS7 填充
        pad = plain_text[-1]
        plain_text = plain_text[:-pad]
        # 去掉 16 字节随机串
        content = plain_text[16:]
        # 前 4 字节是大端序的消息体长度
        xml_len = struct.unpack(">I", content[:4])[0]
        msg = content[4:4 + xml_len].decode("utf-8")
        receive_id = content[4 + xml_len:].decode("utf-8")
        return msg, receive_id

    def verify_url(self, msg_signature: str, timestamp: str, nonce: str, echostr: str) -> str:
        """GET 请求：验证 URL 有效性，返回解密后的明文 echostr。"""
        if not self._verify_signature(msg_signature, timestamp, nonce, echostr):
            raise ValueError("签名验证失败")
        msg, _ = self._decrypt(echostr)
        return msg

    def decrypt_msg(self, msg_signature: str, timestamp: str, nonce: str, body: str) -> dict:
        """POST 请求：解密 {"encrypt": "..."}，返回明文 JSON 消息字典。"""
        data = json.loads(body)
        encrypt = data.get("encrypt", "")
        if not self._verify_signature(msg_signature, timestamp, nonce, encrypt):
            raise ValueError("签名验证失败")
        msg, _ = self._decrypt(encrypt)
        return json.loads(msg)


# ============================================================
# 应用与回复逻辑
# ============================================================
app = Flask(__name__)
crypt = WXBizJsonMsgCrypt(TOKEN, ENCODING_AES_KEY, RECEIVE_ID)
sender = MessageSender()

# 并发保护：防止企微因网络重试导致的重复回复
_reply_lock = threading.Lock()
_replied_msg_ids: set[str] = set()


def _resolve_reply_target(msg: dict) -> tuple[Optional[str], str]:
    """
    返回 (回复目标 chat_id, 会话类型)。
    会话类型：single=单聊 / group=群聊。
    - 群聊：回复目标 = chatid
    - 单聊：回复目标 = from.userid
    """
    chat_type = msg.get("chattype", "single")
    if chat_type == "group":
        return msg.get("chatid"), "group"
    return (msg.get("from") or {}).get("userid"), "single"


def _do_reply(msg: dict):
    """后台线程：以本人身份（或机器人身份）发送回复。"""
    try:
        reply_target, chat_type = _resolve_reply_target(msg)
        if not reply_target:
            print(f"[跳过] 无法确定回复目标: {msg}")
            return

        if REPLY_MODE == "bot":
            _reply_via_response_url(msg)
            return

        # 默认本人身份回复
        sender.send_text(reply_target, REPLY_TEXT)
        print(f"[回复] {chat_type} -> {reply_target}: {REPLY_TEXT}")
    except Exception as e:  # noqa: BLE001
        print(f"[回复失败] {e}")


def _reply_via_response_url(msg: dict):
    """备用：通过 response_url 以机器人身份被动回复（富文本场景可用）。"""
    response_url = msg.get("response_url")
    if not response_url:
        print("[回复失败] 缺少 response_url")
        return
    import urllib.request

    payload = {"msgtype": "text", "text": {"content": REPLY_TEXT}}
    req = urllib.request.Request(
        response_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()
    print(f"[回复(bot)] response_url 已发送: {REPLY_TEXT}")


@app.route("/wecom/callback", methods=["GET"])
def verify_callback():
    """URL 有效性验证（后台点「保存」时触发一次）。"""
    msg_signature = request.args.get("msg_signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    echostr = request.args.get("echostr", "")
    try:
        plain = crypt.verify_url(msg_signature, timestamp, nonce, echostr)
        # 必须返回纯文本明文：不能加引号、不能带 BOM、不能带换行
        return Response(plain, mimetype="text/plain")
    except Exception as e:  # noqa: BLE001
        print(f"[URL验证失败] {e}")
        return Response("verify failed", status=403)


@app.route("/wecom/callback", methods=["POST"])
def receive_callback():
    """接收消息：解密 → 判定单聊/群聊 → 异步回复。"""
    msg_signature = request.args.get("msg_signature", "")
    timestamp = request.args.get("timestamp", "")
    nonce = request.args.get("nonce", "")
    raw_body = request.get_data(as_text=True)

    try:
        msg = crypt.decrypt_msg(msg_signature, timestamp, nonce, raw_body)
    except Exception as e:  # noqa: BLE001
        print(f"[解密失败] {e}")
        # 解密失败也返回 success，避免企微无限重试
        return Response("success", mimetype="text/plain")

    msgid = msg.get("msgid", "")
    msg_type = msg.get("msgtype", "")

    # 只处理文本消息（可选）
    if TEXT_ONLY and msg_type != "text":
        print(f"[忽略] 非文本消息 msgtype={msg_type}")
        return Response("success", mimetype="text/plain")

    content = (msg.get("text") or {}).get("content", "")
    chat_type = msg.get("chattype", "single")
    print(f"[收到] {chat_type} msgid={msgid} content={content[:50]}")

    # 去重：避免重复回调导致重复回复
    if msgid:
        with _reply_lock:
            if msgid in _replied_msg_ids:
                return Response("success", mimetype="text/plain")
            _replied_msg_ids.add(msgid)

    # 异步回复，立即返回 success（约 5 秒内必须响应）
    threading.Thread(target=_do_reply, args=(msg,), daemon=True).start()
    return Response("success", mimetype="text/plain")


@app.route("/health", methods=["GET"])
def health():
    return {
        "status": "ok",
        "reply_mode": REPLY_MODE,
        "reply_text": REPLY_TEXT,
        "token_configured": bool(TOKEN),
        "aes_key_configured": bool(ENCODING_AES_KEY),
    }


if __name__ == "__main__":
    print("=" * 60)
    print("企业微信智能机器人 URL 回调服务 启动中...")
    print(f"  Token 已配置: {bool(TOKEN)}")
    print(f"  EncodingAESKey 已配置: {bool(ENCODING_AES_KEY)}")
    print(f"  ReceiveId: '{RECEIVE_ID}'（智能机器人应为空字符串）")
    print(f"  回复身份: {REPLY_MODE}（self=本人 / bot=机器人）")
    print(f"  回复内容: {REPLY_TEXT}")
    print(f"  回调 URL: http://YOUR_PUBLIC_HOST:8080/wecom/callback")
    print("=" * 60)
    app.run(host="0.0.0.0", port=8080, debug=False)
