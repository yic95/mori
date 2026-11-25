"""統一聊天模型介面：Mock、Gemini 雲端、Ollama 本地模型。"""
from __future__ import annotations

import json
import os
import urllib.request
import urllib.error
import threading
from typing import Any

from .gemini_chat import GeminiChat, GeminiChatError, SYSTEM_INSTRUCTION


class ModelRouter:
    def __init__(self, provider: str = "mock", model: str | None = None,
                 ollama_url: str = "http://127.0.0.1:11434",
                 fallback_ollama_model: str = "qwen3:4b",
                 gemini_timeout_seconds: float = 20.0):
        self.provider = provider
        self.model = model or ("qwen3:4b-instruct" if provider == "ollama" else "gemini-3.8-flash")
        self.ollama_url = ollama_url.rstrip("/")
        self.fallback_ollama_model = fallback_ollama_model
        self.gemini_timeout_seconds = max(1.0, float(gemini_timeout_seconds))
        self._gemini: GeminiChat | None = None

    def configure(self, provider: str, model: str | None = None) -> None:
        if provider not in ("mock", "gemini", "ollama"):
            raise ValueError("不支援的模型供應商。")
        self.provider = provider
        if model and model.strip():
            self.model = model.strip()
        elif provider == "ollama":
            self.model = "qwen3:4b-instruct"
        elif provider == "gemini":
            self.model = "gemini-3.8-flash"
        self._gemini = None

    def status(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "ollama_url": self.ollama_url,
            "gemini_key_configured": bool(os.getenv("GEMINI_API_KEY", "").strip()),
            "gemini_timeout_seconds": self.gemini_timeout_seconds,
            "fallback_provider": "ollama" if self.provider == "gemini" else None,
            "fallback_model": self.fallback_ollama_model if self.provider == "gemini" else None,
        }

    def available_models(self) -> dict[str, Any]:
        result: dict[str, Any] = {"gemini": ["gemini-3.8-flash"], "ollama": [], "ollama_online": False}
        try:
            req = urllib.request.Request(f"{self.ollama_url}/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=2) as response:
                data = json.loads(response.read().decode("utf-8"))
            result["ollama"] = [m.get("name") for m in data.get("models", []) if m.get("name")]
            result["ollama_online"] = True
        except Exception:
            pass
        return result

    def generate(self, history: list[dict], user_text: str) -> str:
        if self.provider == "mock":
            return "收到，我把這則訊息留在聊天紀錄裡了。（目前為 Mock 模式）"
        if self.provider == "gemini":
            return self._generate_gemini_with_fallback(history, user_text)
        if self.provider == "ollama":
            return self._generate_ollama(history, user_text)
        raise GeminiChatError("尚未設定有效的模型供應商。", status=400)


    def _generate_gemini_with_fallback(self, history: list[dict], user_text: str) -> str:
        """先呼叫 Gemini；失敗或超過指定秒數時，改由 Ollama 本地模型回答。

        SDK 的同步請求無法在 Python 層安全強制中止，因此逾時後以 daemon
        thread 放棄等待 Gemini，並立即啟動本地備援。逾時的 Gemini 請求可能
        仍在背景完成，但其結果會被忽略。
        """
        completed = threading.Event()
        result: dict[str, Any] = {}

        def call_gemini() -> None:
            try:
                client = self._gemini or GeminiChat(self.model)
                self._gemini = client
                result["reply"] = client.generate(history, user_text)
            except Exception as exc:  # SDK、金鑰、配額、網路及模型錯誤均啟用備援
                result["error"] = exc
            finally:
                completed.set()

        worker = threading.Thread(target=call_gemini, name="mori-gemini-request", daemon=True)
        worker.start()

        if completed.wait(self.gemini_timeout_seconds):
            if "reply" in result:
                return result["reply"]
            reason = self._fallback_reason(result.get("error"))
        else:
            reason = f"Gemini 超過 {self.gemini_timeout_seconds:g} 秒仍未回覆"

        try:
            local_reply = self._generate_ollama(history, user_text, model=self.fallback_ollama_model)
        except Exception as exc:
            detail = str(exc) or "本地模型無法使用"
            raise GeminiChatError(
                f"{reason}，且本地備援模型 {self.fallback_ollama_model} 也無法回覆：{detail}",
                status=503,
            ) from exc

        return f"（已自動切換至本地模型 {self.fallback_ollama_model}：{reason}）\n\n{local_reply}"

    @staticmethod
    def _fallback_reason(error: Exception | None) -> str:
        if isinstance(error, GeminiChatError):
            return f"Gemini 發生錯誤：{error}"
        if error is not None:
            return f"Gemini 發生錯誤：{type(error).__name__}"
        return "Gemini 未能正常回覆"

    def _generate_ollama(self, history: list[dict], user_text: str, model: str | None = None) -> str:
        # Qwen3 使用 /no_think，避免一般聊天不必要的長篇思考輸出。
        system = SYSTEM_INSTRUCTION + "\n一般聊天請直接回答，不要輸出內部推理過程；答案以繁體中文為主。"
        messages = [{"role": "system", "content": system}]
        for item in history[-12:]:
            role = item.get("role")
            content = item.get("text", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content[:2000]})
        messages.append({"role": "user", "content": user_text})
        payload = {
            "model": model or self.model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.7, "num_predict": 512, "top_p": 0.8, "top_k": 20},
        }
        request = urllib.request.Request(
            f"{self.ollama_url}/api/chat",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                data = json.loads(response.read().decode("utf-8"))
            reply = (data.get("message", {}).get("content") or "").strip()
            if not reply:
                raise GeminiChatError("本地模型沒有回傳文字，請確認模型是否正常。")
            return reply
        except urllib.error.URLError as exc:
            raise GeminiChatError("無法連線到 Ollama。請確認 Ollama 已啟動，且本地模型已下載。", status=503) from exc
        except TimeoutError as exc:
            raise GeminiChatError("本地模型回應逾時，請稍後重試。", status=504) from exc
