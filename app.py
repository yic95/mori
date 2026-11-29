#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
單一 Python 網頁與 API 後端應用程式 (對應提案「貳、一、(二) 單一程式架構與工作分工」)
啟動方式：
    python3 app.py --port 8000
提供端點：
- GET  /                      -> 回傳 Mori 互動式前端網頁 (static/index.html)
- GET  /api/snapshot          -> 回傳目前 SQLite 10 張資料表的完整狀態
- GET  /api/chat/messages     -> 從一般聊天的 SQLite 資料庫讀取訊息
- POST /api/chat/messages     -> 保存一般聊天的一輪訊息與固定回覆
- POST /chat                  -> 接收訊息與參照日，執行 BM25+向量+RRF 混合檢索並回傳回答與引用
- POST /notes/organize        -> 整理本次聊天範圍並累積至主題筆記
- POST /corrections/preview   -> 選取筆記句子提出修正，產生原因判讀、有效期間與前後差異預覽
- POST /corrections/confirm   -> 帶入 preview_id 與 request_id，於同一短交易原子提交更新
- GET  /api/diary?date=YYYY-MM-DD -> 需登入；讀取日記（延後生成，來源有變動才重新生成）
- GET  /api/diary/dates        -> 需登入；有日記或有對話的日期
- POST /api/diary/edit         -> 需登入；修改日記某一段（date, paragraph, text；選填 preview, base_revision），並視情況同步記憶
- POST /api/memory/extract     -> 需登入；擷取尚未處理的訊息並保守合併進長期記憶
- GET  /api/memories          -> 需登入；列出目前帳號的所有記憶版本與聊天來源（測試用）
- GET  /api/memory/reviews     -> 需登入；列出待使用者確認的項目（不確定的資訊、疑似更新）
- POST /api/memory/reviews/resolve -> 需登入；回覆待確認項目（accept/replace/keep_both/reject）
- POST /api/memory/reindex     -> 需登入；切換 embedding 模型後重建本帳號記憶的向量
- POST /api/extract           -> 需登入；以 Groq Structured Output 擷取聊天文字的結構化資訊（不寫入記憶）
- POST /api/import_case       -> 一鍵將 JSON 測試案例匯入 SQLite（免手動逐筆輸入！）
"""

import json
import argparse
import os
import threading
from http.cookies import SimpleCookie
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

from backend.chat import load_messages, save_chat_turn
# from backend.gemini_chat import GeminiChatError
from backend.model_router import ModelRouter, GeminiChatError
from backend.agent_tools import AGENT_TOOL_DEFINITIONS, execute_agent_tool
from backend.diary import DiaryError, list_dates, read_diary
from backend.diary_edit import edit_paragraph
from backend.memory_pipeline import (PipelineUnavailable, list_open_reviews, process_due_users,
                                     reindex_embeddings, resolve_review, run_extraction_batch)
try:  # 擷取模組需要 pydantic；未安裝時伺服器仍可啟動，只有 /api/extract 不可用
    from backend.extraction import ExtractionError, extract_facts
except ImportError:
    extract_facts = None

    class ExtractionError(Exception):
        status = 503
from backend.database import DEFAULT_DB_PATH, init_db, export_snapshot, db_list_memories
from backend.retrieval import hybrid_search
from backend.services import import_case_to_db, create_correction_preview, confirm_correction_commit
from backend.auth import (register_user, create_session, get_user_for_token,
                          delete_session, SESSION_DAYS)

ROOT = Path(__file__).resolve().parent
DB_PATH = DEFAULT_DB_PATH


class MoriRequestHandler(BaseHTTPRequestHandler):
    def _session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            morsel = cookie.get("mori_session")
            return morsel.value if morsel else None
        except Exception:
            return None

    def _current_user(self):
        return get_user_for_token(self._session_token())

    def _require_user(self):
        user = self._current_user()
        if not user:
            self._send_json({"status": "error", "message": "請先登入。", "code": "AUTH_REQUIRED"}, status=401)
            return None
        return user

    def _set_session_cookie(self, token, expires_at):
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        self.send_header("Set-Cookie", f"mori_session={token}; HttpOnly; SameSite=Lax; Path=/; Max-Age={SESSION_DAYS * 86400}{secure}")

    def _send_json(self, data: dict, status: int = 200):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _guarded(self, fn):
        """GET 路由的錯誤處理（do_POST 有自己的 try/except）；錯誤訊息只含可公開內容。"""
        try:
            self._send_json(fn())
        except (DiaryError, GeminiChatError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except ValueError as e:
            self._send_json({"status": "error", "message": str(e)}, status=400)
        except Exception:
            self._send_json({"status": "error", "message": "伺服器處理失敗。請檢查終端機與後端設定。"}, status=500)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            html_bytes = (ROOT / "static" / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        if parsed.path == "/api/auth/me":
            user = self._current_user()
            self._send_json({"status": "ok", "authenticated": bool(user), "user": user})
            return

        user = self._require_user()
        if not user:
            return
        db_path = DB_PATH

        if parsed.path == "/api/snapshot":
            snap = export_snapshot(db_path, user["id"])
            self._send_json({"status": "ok", "tables": snap})
            return

        if parsed.path == "/api/chat/messages":
            self._send_json({"status": "ok", "messages": load_messages(db_path, user["id"])})
            return

        if parsed.path == "/api/tools":
            self._send_json({"status": "ok", "tools": AGENT_TOOL_DEFINITIONS})
            return

        if parsed.path == "/api/diary":
            # 讀取即延後生成：先擷取記憶，再視需要生成或重新生成（沒有變動就直接回傳已存的日記）。
            router = self.server.model_router
            day = (parse_qs(parsed.query).get("date") or [None])[0]
            self._guarded(lambda: read_diary(
                db_path, user["id"], day,
                complete=None if router.provider == "mock" else router.complete))
            return

        if parsed.path == "/api/diary/dates":
            month = (parse_qs(parsed.query).get("month") or [None])[0]
            self._guarded(lambda: {"status": "ok", "dates": list_dates(db_path, user["id"], month)})
            return

        if parsed.path == "/api/memories":
            # 測試／除錯用：回傳登入者的全部記憶版本與其聊天來源。
            memories = db_list_memories(db_path, user["id"])
            self._send_json({"status": "ok", "count": len(memories), "memories": memories})
            return

        if parsed.path == "/api/memory/reviews":
            self._send_json({"status": "ok", "reviews": list_open_reviews(db_path, user["id"])})
            return

        if parsed.path == "/api/chat/status":
            self._send_json({"status": "ok", **self.server.model_router.status()})
            return

        if parsed.path == "/api/chat/models":
            self._send_json({"status": "ok", **self.server.model_router.available_models()})
            return

        self._send_json({"error": "Not found"}, status=404)

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            payload = json.loads(raw_body or "{}")
            if not isinstance(payload, dict):
                raise ValueError("請傳送 JSON 物件。")

            if parsed.path == "/api/auth/register":
                register_user(payload.get("email", ""), payload.get("display_name", ""), payload.get("password", ""))
                user, token, expires_at = create_session(payload.get("email", ""), payload.get("password", ""))
                self.send_response(201)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._set_session_cookie(token, expires_at)
                body = json.dumps({"status": "ok", "user": user}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/auth/login":
                user, token, expires_at = create_session(payload.get("email", ""), payload.get("password", ""))
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self._set_session_cookie(token, expires_at)
                body = json.dumps({"status": "ok", "user": user}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if parsed.path == "/api/auth/logout":
                delete_session(self._session_token())
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie", "mori_session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
                body = json.dumps({"status": "ok"}, ensure_ascii=False).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            user = self._require_user()
            if not user:
                return
            db_path = DB_PATH

            if parsed.path == "/api/chat/config":
                provider = payload.get("provider", "")
                model = payload.get("model")
                self.server.model_router.configure(provider, model)
                self._send_json({"status": "ok", **self.server.model_router.status()})
                return

            if parsed.path == "/api/tools/execute":
                name = payload.get("name")
                arguments = payload.get("arguments", {})
                result = execute_agent_tool(db_path, user["id"], name, arguments)
                self._send_json(result)
                return

            if parsed.path == "/api/chat/messages":
                if self.headers.get_content_type() != "application/json":
                    self._send_json({"status": "error", "message": "請使用 application/json。"}, status=415)
                    return
                messages = save_chat_turn(
                    db_path, payload.get("text"), payload.get("request_id"),
                    reply_generator=lambda history, text: self.server.model_router.generate(
                        history, text, db_path=db_path, user_id=user["id"]
                    ),
                    user_id=user["id"],
                )
                self._send_json({"status": "ok", "messages": messages})
                return

            if parsed.path == "/api/diary/edit":
                # 使用者手動修改日記段落：用字修改不動記憶；理解錯誤會更正記憶；新事實會新增記憶。
                router = self.server.model_router
                self._send_json(edit_paragraph(
                    db_path, user["id"], payload.get("date"), payload.get("paragraph"), payload.get("text"),
                    complete=None if router.provider == "mock" else router.complete,
                    preview=bool(payload.get("preview", False)),
                    base_revision=payload.get("base_revision")))
                return

            if parsed.path == "/api/memory/extract":
                # 手動觸發（例如使用者結束對話）：擷取尚未處理的訊息並保守合併進長期記憶。
                self._send_json({"status": "ok", **run_extraction_batch(db_path, user["id"])})
                return

            if parsed.path == "/api/memory/reviews/resolve":
                self._send_json(resolve_review(db_path, user["id"], payload.get("id", ""),
                                               payload.get("action", "")))
                return

            if parsed.path == "/api/memory/reindex":
                # 切換 embedding 模型後，為本帳號的記憶重新建立向量。
                self._send_json({"status": "ok", **reindex_embeddings(db_path, user["id"])})
                return

            if parsed.path == "/api/extract":
                # 只回傳結構化結果、不寫入記憶（預覽用）；寫入請用 /api/memory/extract。
                if extract_facts is None:
                    raise ExtractionError("尚未安裝 pydantic／groq，請先執行 pip install -r requirements.txt。")
                result = extract_facts(payload.get("text", ""))
                self._send_json({"status": "ok", **result.model_dump()})
                return

            if parsed.path == "/api/import_case":
                # 支援直接傳入 case JSON 或指定 case_id 從 datasets/ 載入
                if "case_id" in payload and "memories" not in payload:
                    formal_path = ROOT / "datasets" / "formal" / "formal_36_cases.json"
                    dev_path = ROOT / "datasets" / "dev" / "dev_12_cases.json"
                    all_cases = []
                    if formal_path.exists():
                        all_cases.extend(json.loads(formal_path.read_text(encoding="utf-8")))
                    if dev_path.exists():
                        all_cases.extend(json.loads(dev_path.read_text(encoding="utf-8")))
                    target = next((c for c in all_cases if c["case_id"] == payload["case_id"]), all_cases[0])
                else:
                    target = payload
                res = import_case_to_db(db_path, user["id"], target, clear_existing=True)
                self._send_json(res)
                return

            if parsed.path == "/chat":
                text = payload.get("text", "")
                mode = payload.get("mode", "current")
                query_date = payload.get("query_date", "2026-04-05")
                hits = hybrid_search(db_path, text, mode=mode, query_date=query_date, user_id=user["id"])
                valid_hits = [h for h in hits if h["eligible"]]
                top_val = valid_hits[0]["value"] if valid_hits else "目前無相符紀錄"
                self._send_json({
                    "status": "ok",
                    "reply": f"根據檢索到的有效記憶：{top_val}",
                    "citations": valid_hits
                })
                return

            if parsed.path == "/corrections/preview":
                draft = create_correction_preview(
                    db_path=db_path,
                    user_id=user["id"],
                    claim_id=payload["claim_id"],
                    correction_text=payload["correction_text"],
                    valid_from=payload.get("valid_from"),
                    method=payload.get("method", "D"),
                    explicit_plan=payload.get("explicit_plan")
                )
                self._send_json({"status": "ok", "preview": draft})
                return

            if parsed.path == "/corrections/confirm":
                res = confirm_correction_commit(
                    db_path=db_path,
                    user_id=user["id"],
                    preview_id=payload["preview_id"],
                    request_id=payload.get("request_id"),
                    simulate_failure_step=payload.get("simulate_failure_step")
                )
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown endpoint {parsed.path}"}, status=404)
        except (ExtractionError, PipelineUnavailable, DiaryError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except GeminiChatError as e:
            self._send_json({"status": "error", "message": str(e)}, status=e.status)
        except (ValueError, KeyError, TypeError) as e:
            self._send_json({"status": "error", "message": str(e)}, status=400)
        except Exception:
            self._send_json({"status": "error", "message": "伺服器處理失敗。請檢查終端機與後端設定。"}, status=500)


def _auto_extract_loop(db_path: str, interval: float = 60.0) -> None:
    """背景掃描：對達到觸發條件的使用者執行批次擷取。單次失敗不影響下一輪。"""
    stop = threading.Event()
    while not stop.wait(interval):
        try:
            for item in process_due_users(db_path):
                print(f"[auto-extract] {item['reason']}：{item['summary']}")
        except PipelineUnavailable as exc:
            print(f"[auto-extract] 已停用：{exc}")
            return
        except Exception as exc:
            print(f"[auto-extract] 本輪失敗：{type(exc).__name__}")


def main():
    parser = argparse.ArgumentParser(description="啟動 Mori 單一 Python 後端伺服器")
    parser.add_argument("--port", type=int, default=8000, help="監聽埠號 (預設 8000)")
    parser.add_argument("--chat-mode", choices=("mock", "gemini", "ollama", "openai", "groq"), default="mock",
                        help="預設聊天供應商：mock、gemini、ollama、openai 或 groq")
    parser.add_argument("--groq-model", default="openai/gpt-oss-20b",
                        help="Groq 預設模型名稱（需設定 GROQ_API_KEY）")
    parser.add_argument("--openai-model", default="gpt-4.1-mini",
                        help="OpenAI 預設模型名稱")
    parser.add_argument("--gemini-model", default="gemini-3.8-flash",
                        help="Gemini 預設模型名稱")
    parser.add_argument("--ollama-model", default="qwen3:4b-instruct",
                        help="Ollama 預設本地模型名稱")
    parser.add_argument("--fallback-ollama-model", default="qwen3:4b-instruct",
                        help="Gemini 失敗或逾時時使用的本地備援模型")
    parser.add_argument("--gemini-timeout", type=float, default=10.0,
                        help="Gemini 等待秒數，超時後切換本地模型（預設 10 秒）")
    parser.add_argument("--embedding", choices=("mock", "ollama", "openai"), default=None,
                        help="記憶檢索的向量來源（預設沿用環境變數；建議 ollama，本地 bge-m3）")
    parser.add_argument("--auto-extract", action="store_true",
                        help="背景自動擷取：累積 8 則或閒置 10 分鐘就批次擷取（會呼叫 Groq）")
    args = parser.parse_args()
    if args.embedding:
        os.environ["EMBEDDING_PROVIDER"] = args.embedding

    # 帳號、Session、聊天、記憶與筆記共用唯一 SQLite 檔案。
    init_db(DB_PATH)

    server = ThreadingHTTPServer(("127.0.0.1", args.port), MoriRequestHandler)
    initial_model = (args.ollama_model if args.chat_mode == "ollama" else
                     args.gemini_model if args.chat_mode == "gemini" else
                     args.openai_model if args.chat_mode == "openai" else
                     args.groq_model if args.chat_mode == "groq" else "mock")
    server.model_router = ModelRouter(
        args.chat_mode,
        initial_model,
        fallback_ollama_model=args.fallback_ollama_model,
        gemini_timeout_seconds=args.gemini_timeout,
    )
    if args.auto_extract:
        threading.Thread(target=_auto_extract_loop, args=(DB_PATH,), daemon=True).start()
        print("已啟用背景自動擷取（每 60 秒檢查一次）")
    print(f"Mori 伺服器已啟動：http://127.0.0.1:{args.port}")
    print(f"聊天供應商：{args.chat_mode}（{initial_model}）")
    server.serve_forever()


if __name__ == "__main__":
    main()
