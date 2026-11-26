"""測試 Ollama 模型是否能選用並執行 Mori 的代理工具。

使用方式：
    ollama serve
    ollama pull qwen3:4b-instruct
    python test_agent_tool.py

預設測試 calculate，避免測試時寫入正式使用者的長期記憶。
可用環境變數調整：
    OLLAMA_BASE_URL=http://localhost:11434/v1
    OLLAMA_MODEL=qwen3:4b-instruct
    TEST_PROMPT='請計算 (125 + 75) * 3'
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from openai import OpenAI

from backend.agent_tools import AGENT_TOOL_DEFINITIONS, execute_agent_tool

BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434/v1").rstrip("/")
MODEL = os.getenv("OLLAMA_MODEL", "qwen3:4b-instruct")
PROMPT = os.getenv("TEST_PROMPT", "今年2026。離聖誕節還有幾天？")
MAX_TOOL_ROUNDS = 5


def to_chat_completion_tools(definitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """將 agent_tools.py 的工具定義轉成 Chat Completions 格式。"""
    return [
        {
            "type": "function",
            "function": {
                "name": item["name"],
                "description": item.get("description", ""),
                "parameters": item.get("parameters", {"type": "object", "properties": {}}),
            },
        }
        for item in definitions
    ]


def run_tool(name: str, arguments_text: str) -> dict[str, Any]:
    """解析模型參數並執行工具。此測試不使用或寫入正式使用者資料。"""
    try:
        arguments = json.loads(arguments_text or "{}")
        if not isinstance(arguments, dict):
            raise ValueError("工具 arguments 必須是 JSON 物件。")
        # calculate、get_date_info、search_holidays 不會使用資料庫；
        # 傳入測試用路徑與測試 user id，避免碰觸正式資料。
        with tempfile.TemporaryDirectory(prefix="mori-agent-tool-") as temp_dir:
            return execute_agent_tool(
                db_path=str(Path(temp_dir) / "test.sqlite3"),
                user_id="agent-tool-test-user",
                name=name,
                arguments=arguments,
            )
    except Exception as exc:
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    client = OpenAI(base_url=BASE_URL, api_key="ollama", timeout=180.0)
    tools = to_chat_completion_tools(AGENT_TOOL_DEFINITIONS)
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": (
                "你是 Mori 助理。需要計算、查日期或查節日時，請呼叫提供的工具，"
                "不可自行猜測工具結果。取得工具結果後，再用繁體中文回答。"
            ),
        },
        {"role": "user", "content": PROMPT},
    ]

    print(f"模型：{MODEL}")
    print(f"使用者：{PROMPT}\n")

    for round_number in range(1, MAX_TOOL_ROUNDS + 1):
        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=0,
        )
        message = response.choices[0].message
        tool_calls = message.tool_calls or []

        if not tool_calls:
            answer = message.content or "模型沒有回傳文字。"
            print("模型回答：")
            print(answer)
            if round_number == 1:
                print("\n注意：模型這次沒有呼叫任何工具。")
                return 2
            return 0

        # 先將 assistant 的 tool_calls 原樣加入對話，符合 OpenAI 工具呼叫流程。
        messages.append(
            {
                "role": "assistant",
                "content": message.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.function.name,
                            "arguments": call.function.arguments,
                        },
                    }
                    for call in tool_calls
                ],
            }
        )

        for call in tool_calls:
            name = call.function.name
            arguments_text = call.function.arguments or "{}"
            print(f"[第 {round_number} 輪] 呼叫工具：{name}")
            print(f"工具參數：{arguments_text}")
            result = run_tool(name, arguments_text)
            print("工具結果：" + json.dumps(result, ensure_ascii=False))
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result, ensure_ascii=False),
                }
            )

    print(f"錯誤：超過最大工具呼叫輪數（{MAX_TOOL_ROUNDS}）。", file=sys.stderr)
    return 3


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"測試失敗：{type(exc).__name__}: {exc}", file=sys.stderr)
        print("請確認 Ollama 已啟動、模型已下載，且已安裝 openai 套件。", file=sys.stderr)
        raise SystemExit(1)
