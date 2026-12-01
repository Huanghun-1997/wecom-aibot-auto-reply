"""
ai_engine.py —— AI 回复引擎
=============================

职责：
    把收到的用户消息交给大模型处理，生成回复文本。

设计原则：
    - 对接「OpenAI 兼容接口」，可无缝切换阿里百炼 / 腾讯混元 / 火山方舟 / 本地模型。
    - 系统提示词从外部文件加载（config/prompt.example.txt），便于按业务定制人设。
    - 不绑定任何特定模型厂商，只依赖一个 HTTP 接口地址 + API Key。

默认使用标准库 + 可选 requests；若未安装 requests，则回退到 urllib。
"""

from __future__ import annotations

import json
import os
import urllib.request
from typing import Optional


class AiEngine:
    """调用 OpenAI 兼容接口生成回复。"""

    def __init__(
        self,
        api_base: str,
        api_key: str,
        model: str,
        system_prompt: str = "你正在以本人身份回复客户的咨询，请简洁、专业、像真人同事一样自然地回复。",
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ):
        self.api_base = api_base.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.system_prompt = system_prompt
        self.temperature = temperature
        self.max_tokens = max_tokens

    def chat(self, user_message: str, history: Optional[list[dict]] = None) -> str:
        """
        生成回复。

        参数:
            user_message: 用户最新一条消息
            history: 可选的历史对话，格式 [{"role": "user"/"assistant", "content": "..."}]
        """
        messages = [{"role": "system", "content": self.system_prompt}]
        if history:
            messages.extend(history)
        messages.append({"role": "user", "content": user_message})

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        url = f"{self.api_base}/chat/completions"
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )

        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        # 标准 OpenAI 兼容返回结构
        return data["choices"][0]["message"]["content"]


def build_engine_from_env() -> AiEngine:
    """
    从环境变量构建引擎。

    需要设置：
        AI_API_BASE   —— 例如 https://dashscope.aliyuncs.com/compatible-mode/v1
        AI_API_KEY    —— 平台申请的密钥
        AI_MODEL      —— 例如 qwen-plus / hunyuan-lite 等
        AI_SYSTEM_PROMPT_FILE —— 可选，系统提示词文件路径
    """
    api_base = os.environ.get("AI_API_BASE", "")
    api_key = os.environ.get("AI_API_KEY", "")
    model = os.environ.get("AI_MODEL", "qwen-plus")

    if not api_base or not api_key:
        raise RuntimeError("缺少 AI_API_BASE / AI_API_KEY 环境变量，请先在配置中填写")

    prompt_file = os.environ.get("AI_SYSTEM_PROMPT_FILE", "")
    system_prompt = "你是一个企业微信智能助手，请简洁、专业地回复用户问题。"
    if prompt_file and os.path.exists(prompt_file):
        with open(prompt_file, "r", encoding="utf-8") as f:
            system_prompt = f.read().strip()

    return AiEngine(api_base=api_base, api_key=api_key, model=model, system_prompt=system_prompt)
