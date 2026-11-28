# -*- coding: utf-8 -*-
"""批次擷取 → 長期記憶、保守合併、本地 embedding 的離線測試（不需 API Key，也不需 Ollama）。

    python -m unittest -v test_memory_pipeline
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

from backend import memory_pipeline as mp
from backend.database import (
    db_insert_user, db_list_reviews, db_save_chat_turn, get_connection, init_db,
)
from backend.llm_client import (
    EmbeddingError, embedding_model_name, get_embedding, safe_embedding,
)
from backend.retrieval import hybrid_search

SESSION = "S1"


def fact(value="美式咖啡", relation="喜歡", subject="我", event=None, modality="已確定",
         quote=None, time_expression=None, fact_type="偏好", scope="長期性"):
    return {"fact_type": fact_type, "subject": subject, "event": event, "relation": relation,
            "value": value, "modality": modality, "time_expression": time_expression,
            "temporal_scope": scope, "source_quote": quote or f"我{relation}{value}"}


class FakeExtractor:
    """依文字回傳預先設定好的資訊；記錄被呼叫幾次。"""
    def __init__(self, facts_by_substring=None, error=None):
        self.map = facts_by_substring or {}
        self.error = error
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        if self.error:
            raise self.error
        facts = [f for key, fs in self.map.items() if key in text for f in fs]
        return {"facts": facts}


class StatusError(Exception):
    status = 502


class PipelineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "t.db")
        self.env = patch.dict(os.environ, {"EMBEDDING_PROVIDER": "mock"})
        self.env.start()
        init_db(self.db)
        self.uid = "U1"
        db_insert_user(self.db, {"id": self.uid, "email": "a@b.co", "display_name": "a",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.n = 0

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def say(self, text, sent_at="2026-11-26T04:00:00+00:00"):
        self.n += 1
        mid = f"U-{self.n}"
        db_save_chat_turn(self.db, self.uid, SESSION, sent_at, [
            dict(id=mid, user_id=self.uid, session_id=SESSION, role="user", text=text, sent_at=sent_at),
            dict(id=f"A-{self.n}", user_id=self.uid, session_id=SESSION, role="assistant",
                 text="好的", sent_at=sent_at)])
        return mid

    def rows(self, sql, *params):
        with get_connection(self.db) as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]


class TestHelpers(unittest.TestCase):
    def test_resolve_valid_from(self):
        sent = "2026-11-26T20:00:00+00:00"  # 台北已是 11/27 04:00
        self.assertEqual(mp.resolve_valid_from("昨天", sent), "2026-11-26")
        self.assertEqual(mp.resolve_valid_from("明天", sent), "2026-11-28")
        self.assertEqual(mp.resolve_valid_from("前天", sent), "2026-11-25")
        self.assertEqual(mp.resolve_valid_from("2026/12/05", sent), "2026-12-05")
        self.assertEqual(mp.resolve_valid_from("12月5日", sent), "2026-12-05")
        self.assertEqual(mp.resolve_valid_from("下週三", sent), "2026-11-27")  # 無法換算：退回送出當天
        self.assertEqual(mp.resolve_valid_from(None, sent), "2026-11-27")
        self.assertEqual(mp.resolve_valid_from("2026-02-31", sent), "2026-11-27")

    def test_prefilter(self):
        for text in ("你好", "謝謝!", "ok", "嗯嗯", "好", "哈哈哈", "hi"):
            self.assertFalse(mp.should_extract(text), text)
        self.assertTrue(mp.should_extract("我昨天很累"))

    def test_normalize_subject(self):
        self.assertEqual(mp.normalize_subject("我"), "使用者")
        self.assertEqual(mp.normalize_subject(" 小安 "), "小安")

    def test_due_reason(self):
        now = datetime(2026, 11, 26, 12, 0, tzinfo=timezone.utc)
        recent = (now - timedelta(minutes=1)).isoformat()
        old = (now - timedelta(minutes=11)).isoformat()
        self.assertIsNone(mp.due_reason(3, recent, now))
        self.assertEqual(mp.due_reason(3, old, now), "idle")
        self.assertEqual(mp.due_reason(8, recent, now), "count")
        self.assertIsNone(mp.due_reason(0, old, now))


class TestBatchExtraction(PipelineBase):
    def test_greetings_skipped_without_calling_model(self):
        self.say("你好"); self.say("謝謝")
        ex = FakeExtractor()
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["skipped"], s["processed"]), (2, 0))
        self.assertEqual(ex.calls, [])
        self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=ex)["pending"], 0)

    def test_stores_fact_with_scope_source_and_real_model_name(self):
        mid = self.say("我昨天很累", "2026-11-26T20:00:00+00:00")
        ex = FakeExtractor({"很累": [fact("很累", "情緒狀態", quote="我昨天很累", time_expression="昨天",
                                          fact_type="情緒", scope="暫時性")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(s["stored"], 1)
        mem = self.rows("SELECT * FROM memories")[0]
        self.assertEqual((mem["subject_id"], mem["event_id"], mem["topic_id"]), ("使用者", "GENERAL", "情緒"))
        self.assertEqual((mem["temporal_scope"], mem["valid_from"], mem["status"]), ("暫時性", "2026-11-26", "current"))
        src = self.rows("SELECT * FROM memory_sources")[0]
        self.assertEqual((src["message_id"], src["quote"]), (mid, "我昨天很累"))
        self.assertEqual(self.rows("SELECT embedding_model FROM memory_search")[0]["embedding_model"], "mock-8d")

    def test_duplicate_adds_source_only(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"美式咖啡": [fact()]})
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        m2 = self.say("對了，我喜歡美式咖啡")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["duplicates"]), (0, 1))
        self.assertEqual(len(self.rows("SELECT * FROM memories")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM memory_sources")), 2)
        self.assertIn(m2, [r["message_id"] for r in self.rows("SELECT * FROM memory_sources")])

    def test_conflict_creates_review_and_never_overwrites(self):
        self.say("我喜歡美式咖啡")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.say("我喜歡無糖烏龍茶")
        ex = FakeExtractor({"烏龍": [fact("無糖烏龍茶")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["reviews"]), (0, 1))
        mems = self.rows("SELECT value, status FROM memories")
        self.assertEqual(mems, [{"value": "美式咖啡", "status": "current"}])
        review = db_list_reviews(self.db, self.uid)[0]
        self.assertEqual(review["kind"], "update_suspect")
        self.assertIn("美式咖啡", review["question"]); self.assertIn("無糖烏龍茶", review["question"])
        # 同一個衝突再出現，不重複建立待確認項目
        self.say("真的，我喜歡無糖烏龍茶")
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual(len(db_list_reviews(self.db, self.uid)), 1)

    def test_uncertain_goes_to_review_not_memory(self):
        self.say("我好像下週要去看展")
        ex = FakeExtractor({"看展": [fact("看展", "計畫", modality="不確定", quote="我好像下週要去看展")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["stored"], s["reviews"]), (0, 1))
        self.assertEqual(self.rows("SELECT * FROM memories"), [])
        self.assertEqual(db_list_reviews(self.db, self.uid)[0]["kind"], "uncertain")

    def test_intention_is_stored(self):
        self.say("我想買相機")
        ex = FakeExtractor({"相機": [fact("相機", "想購買", modality="意向", quote="我想買相機")]})
        self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=ex)["stored"], 1)

    def test_quote_not_found_is_discarded(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"美式": [fact(quote="我超愛拿鐵")]})
        s = mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertEqual((s["discarded"], s["stored"]), (1, 0))
        self.assertEqual(self.rows("SELECT * FROM memories"), [])

    def test_extractor_failure_keeps_messages_pending_then_retries(self):
        self.say("我喜歡美式咖啡")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(error=StatusError("服務忙碌")))
        self.assertEqual(s["error"], "服務忙碌")
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(error=RuntimeError("secret-key-xyz")))
        self.assertEqual(s["error"], "資訊擷取失敗。")  # 非預期錯誤不外洩細節
        s = mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.assertEqual((s["stored"], s["error"]), (1, None))

    def test_long_input_is_split_into_batches(self):
        for i in range(3):
            self.say(f"第{i}則：" + "我喜歡美式咖啡" * 5)
        ex = FakeExtractor()
        with patch.object(mp, "BATCH_MAX_CHARS", 60):
            mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertGreaterEqual(len(ex.calls), 2)

    def test_users_are_isolated(self):
        db_insert_user(self.db, {"id": "U2", "email": "c@d.co", "display_name": "b",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.say("我喜歡美式咖啡")
        self.assertEqual(mp.run_extraction_batch(self.db, "U2", extractor=FakeExtractor())["pending"], 0)

    def test_process_due_users(self):
        for i in range(8):
            self.say(f"這是第{i}則比較長的訊息內容")
        out = mp.process_due_users(self.db, extractor=FakeExtractor())
        self.assertEqual([(o["user_id"], o["reason"]) for o in out], [("U1", "count")])
        self.say("又一則比較長的訊息")
        late = datetime.now(timezone.utc) + timedelta(minutes=30)
        out = mp.process_due_users(self.db, now=late, extractor=FakeExtractor())
        self.assertEqual(out[0]["reason"], "idle")
        self.assertEqual(mp.process_due_users(self.db, extractor=FakeExtractor()), [])


class TestReviewResolution(PipelineBase):
    def _conflict(self):
        self.say("我喜歡美式咖啡")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))
        self.say("我喜歡無糖烏龍茶")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"烏龍": [fact("無糖烏龍茶")]}))
        return db_list_reviews(self.db, self.uid)[0]["id"]

    def test_replace_creates_next_version_and_keeps_history(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "replace")
        rows = self.rows("SELECT value, version, status, valid_to, logical_id FROM memories ORDER BY version")
        self.assertEqual([(r["value"], r["version"], r["status"]) for r in rows],
                         [("美式咖啡", 1, "historical"), ("無糖烏龍茶", 2, "current")])
        self.assertEqual(rows[0]["logical_id"], rows[1]["logical_id"])
        self.assertIsNotNone(rows[0]["valid_to"])
        self.assertEqual(self.rows("SELECT status FROM memory_reviews")[0]["status"], "replaced")
        self.assertEqual(len(self.rows("SELECT * FROM memory_search")), 2)
        with self.assertRaises(ValueError):  # 不可重複處理
            mp.resolve_review(self.db, self.uid, rid, "replace")

    def test_keep_both(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "keep_both")
        self.assertEqual(sorted(r["value"] for r in self.rows("SELECT value FROM memories WHERE status='current'")),
                         ["無糖烏龍茶", "美式咖啡"])

    def test_reject_changes_nothing(self):
        rid = self._conflict()
        mp.resolve_review(self.db, self.uid, rid, "reject")
        self.assertEqual(len(self.rows("SELECT * FROM memories")), 1)
        self.assertEqual(self.rows("SELECT status FROM memory_reviews")[0]["status"], "rejected")

    def test_accept_uncertain_becomes_certain(self):
        self.say("我好像下週要去看展")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor(
            {"看展": [fact("看展", "計畫", modality="待確認", quote="我好像下週要去看展")]}))
        rid = db_list_reviews(self.db, self.uid)[0]["id"]
        mp.resolve_review(self.db, self.uid, rid, "accept")
        self.assertEqual(self.rows("SELECT modality FROM memories")[0]["modality"], "已確定")

    def test_invalid_action_and_wrong_user(self):
        rid = self._conflict()
        with self.assertRaises(ValueError):
            mp.resolve_review(self.db, self.uid, rid, "accept")  # update_suspect 不能 accept
        with self.assertRaises(ValueError):
            mp.resolve_review(self.db, "U2", rid, "reject")      # 他人的項目
        reviews = mp.list_open_reviews(self.db, self.uid)
        self.assertEqual(reviews[0]["actions"], ["correct", "keep_both", "reject", "replace"])
        self.assertEqual(reviews[0]["existing"]["value"], "美式咖啡")


class FakeOllama(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(body)
        out = json.dumps({"embeddings": [[3.0, 4.0]]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(out))); self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


class TestLocalEmbedding(PipelineBase):
    def _server(self):
        srv = HTTPServer(("127.0.0.1", 0), FakeOllama)
        srv.seen = []
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv, f"http://127.0.0.1:{srv.server_port}"

    def test_ollama_provider_calls_local_api_and_normalizes(self):
        srv, host = self._server()
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": host}):
            self.assertEqual(get_embedding("你好"), [0.6, 0.8])
            self.assertEqual(embedding_model_name(), "ollama:bge-m3")
        self.assertEqual(srv.seen[0], {"model": "bge-m3", "input": "你好"})

    def test_unreachable_ollama_degrades_instead_of_crashing(self):
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            with self.assertRaises(EmbeddingError):
                get_embedding("你好")
            self.assertEqual(safe_embedding("你好"), ([], "none"))

    def test_provider_selection_rules(self):
        from backend.llm_client import embedding_provider
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "true"}):
            self.assertEqual(embedding_provider(), "mock")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "false", "OPENAI_API_KEY": ""}):
            self.assertEqual(embedding_provider(), "ollama")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "", "MOCK_MODE": "false", "OPENAI_API_KEY": "k"}):
            self.assertEqual(embedding_provider(), "openai")

    def test_memory_written_while_ollama_down_is_reindexed_later(self):
        self.say("我喜歡美式咖啡")
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            self.assertEqual(mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"美式": [fact()]}))["stored"], 1)
            row = self.rows("SELECT embedding_model, dimension FROM memory_search")[0]
            self.assertEqual((row["embedding_model"], row["dimension"]), ("none", 0))
            self.assertIsNotNone(mp.reindex_embeddings(self.db, self.uid)["error"])  # 仍連不上：不崩潰
        srv, host = self._server()
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": host}):
            self.assertEqual(mp.reindex_embeddings(self.db, self.uid), {"updated": 1, "remaining": 0, "error": None})
            row = self.rows("SELECT embedding_model, dimension FROM memory_search")[0]
            self.assertEqual((row["embedding_model"], row["dimension"]), ("ollama:bge-m3", 2))

    def test_retrieval_falls_back_to_keywords_when_embeddings_unusable(self):
        self.say("我喜歡美式咖啡"); self.say("我的同事是阿哲")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({
            "美式": [fact()], "阿哲": [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")]}))
        # 記憶是 mock-8d 向量；查詢時改用（連不上的）ollama → 不可比較，只能靠 BM25
        with patch.dict(os.environ, {"EMBEDDING_PROVIDER": "ollama", "OLLAMA_HOST": "http://127.0.0.1:9"}):
            hits = hybrid_search(self.db, "美式咖啡", user_id=self.uid, top_k=2)
        self.assertEqual(hits[0]["value"], "美式咖啡")
        self.assertEqual(hits[0]["cosine"], 0.0)


class TestMigration(PipelineBase):
    def test_existing_db_gets_new_columns(self):
        with get_connection(self.db) as conn:
            conn.execute("ALTER TABLE memories DROP COLUMN temporal_scope")
            conn.execute("ALTER TABLE memory_sources DROP COLUMN quote")
        init_db(self.db)
        with get_connection(self.db) as conn:
            self.assertIn("temporal_scope", [r[1] for r in conn.execute("PRAGMA table_info(memories)")])
            self.assertIn("quote", [r[1] for r in conn.execute("PRAGMA table_info(memory_sources)")])
        init_db(self.db)  # 重複執行安全


if __name__ == "__main__":
    unittest.main(verbosity=2)
