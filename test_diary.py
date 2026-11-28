# -*- coding: utf-8 -*-
"""日記（延後生成、重新生成條件、每句皆有來源）的離線測試。

    python -m unittest -v test_diary
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from backend import diary
from backend import memory_pipeline as mp
from backend.database import (
    db_list_reviews, db_save_diary, get_connection, init_db,
)
from backend.diary import DiaryError, read_diary
from backend.model_router import GeminiChatError, ModelRouter
from test_memory_pipeline import FakeExtractor, PipelineBase, StatusError, fact

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=diary.TZ)
D = "2026-11-26"                      # 台北 2026-11-26
SENT = "2026-11-26T04:00:00+00:00"   # 台北 12:00
SENT_LATER = "2026-11-27T04:00:00+00:00"


class FakeComplete:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, system, user):
        self.calls.append((system, user))
        reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        return reply(user) if callable(reply) else reply


def diary_json(*sentences, title="咖啡的一天"):
    return json.dumps({"title": title, "paragraphs": [[{"text": t, "refs": r} for t, r in sentences]]},
                      ensure_ascii=False)


class DiaryBase(PipelineBase):
    def extract_day(self, text, facts, sent_at=SENT):
        """說一句話並立刻擷取成記憶。"""
        mid = self.say(text, sent_at)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({text[:4]: facts}))
        return mid

    def read(self, day=D, **kw):
        return read_diary(self.db, self.uid, day, now=NOW, extractor=kw.pop("extractor", FakeExtractor()), **kw)

    def memories(self):
        return self.rows("SELECT id, value, status, version, valid_from, valid_to FROM memories ORDER BY version, recorded_at")


class TestReadAndLazyGeneration(DiaryBase):
    def test_empty_day_creates_nothing(self):
        out = self.read()
        self.assertEqual(out["state"], "empty")
        self.assertEqual(self.rows("SELECT * FROM notes WHERE topic_id = 'DIARY'"), [])

    def test_diary_and_notes_share_one_source_schema(self):
        message_id = self.extract_day("我喜歡美式咖啡", [fact()])
        memory_id = self.memories()[0]["id"]
        db_save_diary(self.db, self.uid, D, "測試日記", [[{
            "text": "今天喝了美式咖啡。", "memory_ids": [memory_id], "message_ids": [message_id]
        }]], {
            "source_hash": "test-hash", "memory_count": 1, "message_count": 1,
            "generator": "test", "dropped_sentences": 0,
            "generated_at": NOW.isoformat(),
        })
        tables = {r["name"] for r in self.rows("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn("notes", tables)
        self.assertIn("note_claims", tables)
        self.assertIn("claim_sources", tables)
        self.assertNotIn("claim_refs", tables)
        self.assertNotIn("claim_message_refs", tables)
        self.assertNotIn("diary_entries", tables)
        sources = self.rows("SELECT memory_id, message_id FROM claim_sources")
        self.assertTrue(any(r["memory_id"] for r in sources))
        self.assertTrue(any(r["message_id"] for r in sources))
        note = self.rows("SELECT source_hash, revision, generated_at FROM notes WHERE topic_id='DIARY'")[0]
        self.assertTrue(note["source_hash"])
        self.assertEqual(note["revision"], 1)
        self.assertTrue(note["generated_at"])

    def test_generates_on_first_read_and_every_sentence_has_a_source(self):
        mid = self.extract_day("我喜歡美式咖啡", [fact()])
        out = self.read()
        self.assertEqual(out["state"], "generated")
        self.assertEqual(out["revision"], 1)
        sentences = [s for p in out["paragraphs"] for s in p]
        self.assertTrue(sentences)
        for s in sentences:
            self.assertTrue(s["memories"] or s["messages"])
        self.assertEqual(sentences[0]["memories"][0]["value"], "美式咖啡")
        # 資料庫層級：沒有任何無來源的句子
        orphans = self.rows("""SELECT claim_id FROM note_claims WHERE claim_id NOT IN
                               (SELECT claim_id FROM claim_sources)""")
        self.assertEqual(orphans, [])

    def test_pending_messages_are_extracted_before_generating(self):
        self.say("我喜歡美式咖啡")
        ex = FakeExtractor({"我喜歡美": [fact()]})
        out = self.read(extractor=ex)
        self.assertEqual(len(ex.calls), 1)
        self.assertEqual(out["extraction"]["stored"], 1)
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "美式咖啡")

    def test_second_read_is_cached_and_does_not_call_model(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        complete = FakeComplete(diary_json(("我今天想著咖啡。", ["M1"])))
        self.read(complete=complete)
        out = self.read(complete=complete)
        self.assertEqual((out["state"], out["revision"], len(complete.calls)), ("cached", 1, 1))

    def test_chat_only_day_is_generated_from_chat(self):
        mid = self.say("今天天氣很好，我去河堤散步了")
        out = self.read(extractor=FakeExtractor())
        self.assertEqual(out["state"], "generated")
        self.assertEqual(out["paragraphs"][0][0]["messages"][0]["id"], mid)

    def test_greeting_only_day_has_no_diary(self):
        self.say("你好"); self.say("謝謝")
        self.assertEqual(self.read()["state"], "empty")
        self.assertEqual(self.rows("SELECT * FROM notes WHERE topic_id = 'DIARY'"), [])

    def test_day_uses_taipei_timezone(self):
        self.extract_day("我喜歡美式咖啡", [fact()], sent_at="2026-11-26T20:00:00+00:00")  # 台北 11/27 04:00
        self.assertEqual(self.read("2026-11-26")["state"], "empty")
        self.assertEqual(self.read("2026-11-27")["state"], "generated")

    def test_invalid_dates(self):
        with self.assertRaises(ValueError):
            self.read("2026-12-25")      # 未來
        with self.assertRaises(ValueError):
            self.read("11/26")


class TestRegenerationRules(DiaryBase):
    def setUp(self):
        super().setUp()
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.complete = FakeComplete(lambda user: diary_json(("今天的重點。", ["M1"])))
        self.first = self.read(complete=self.complete)

    def test_new_memory_same_day_regenerates(self):
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        out = self.read(complete=self.complete)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 2))
        self.assertEqual(len(self.complete.calls), 2)
        self.assertIn("阿哲", self.complete.calls[1][1])
        self.assertEqual(self.rows("SELECT COUNT(*) AS n FROM note_claims WHERE note_id = ?", f"DIARY_{D}")[0]["n"], 1)

    def test_new_chat_without_new_memory_does_not_regenerate(self):
        self.say("今天午餐吃了牛肉麵，很好吃")
        out = self.read(complete=self.complete)  # 擷取後沒有新記憶
        self.assertEqual((out["state"], len(self.complete.calls)), ("cached", 1))

    def test_state_change_does_not_touch_past_diary(self):
        self.say("我喜歡無糖烏龍茶", SENT_LATER)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"我喜歡無": [fact("無糖烏龍茶")]}))
        mp.resolve_review(self.db, self.uid, db_list_reviews(self.db, self.uid)[0]["id"], "replace")
        old = [m for m in self.memories() if m["value"] == "美式咖啡"][0]
        self.assertEqual((old["status"], old["valid_to"] is not None), ("historical", True))
        out = self.read(complete=self.complete)
        self.assertEqual((out["state"], len(self.complete.calls)), ("cached", 1))
        # 新版本屬於它自己生效的那一天
        self.assertEqual(self.read(SENT_LATER[:10], complete=self.complete)["state"], "generated")

    def test_misunderstanding_correction_regenerates_with_new_memory(self):
        self.say("不對，我喜歡的是無糖烏龍茶", SENT_LATER)
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"不對，我": [fact("無糖烏龍茶", quote="我喜歡的是無糖烏龍茶")]}))
        mp.resolve_review(self.db, self.uid, db_list_reviews(self.db, self.uid)[0]["id"], "correct")
        mems = self.memories()
        old = [m for m in mems if m["value"] == "美式咖啡"][0]
        new = [m for m in mems if m["value"] == "無糖烏龍茶"][0]
        self.assertEqual(old["status"], "corrected")
        self.assertEqual((new["version"], new["status"], new["valid_from"]), (2, "current", old["valid_from"]))
        complete2 = FakeComplete(lambda user: diary_json(("我其實喜歡烏龍茶。", ["M1"])))
        out = self.read(complete=complete2)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 2))
        self.assertIn("無糖烏龍茶", complete2.calls[0][1])
        self.assertNotIn("喜歡：美式咖啡", complete2.calls[0][1])   # 作廢的記憶不再出現
        self.assertIn("C1｜12:00｜我喜歡美式咖啡", complete2.calls[0][1])  # 使用者當時說過的話仍是聊天來源
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "無糖烏龍茶")

    def test_fingerprint_ignores_status_and_valid_to_but_not_content(self):
        base = {"id": "m1", "version": 1, "subject_id": "使用者", "event_id": "G", "relation": "喜歡",
                "value": "咖啡", "modality": "已確定"}
        a = diary.fingerprint([base])
        self.assertEqual(a, diary.fingerprint([{**base, "status": "historical", "valid_to": "2026-12-01"}]))
        self.assertNotEqual(a, diary.fingerprint([{**base, "value": "茶"}]))
        self.assertNotEqual(a, diary.fingerprint([base, {**base, "id": "m2"}]))


class TestExtractionFirst(DiaryBase):
    def test_extraction_failure_without_diary_refuses_to_generate(self):
        self.say("我喜歡美式咖啡")
        with self.assertRaises(DiaryError) as ctx:
            self.read(extractor=FakeExtractor(error=StatusError("服務忙碌")))
        self.assertEqual(ctx.exception.status, 503)
        self.assertIn("服務忙碌", str(ctx.exception))
        self.assertEqual(self.rows("SELECT * FROM notes WHERE topic_id = 'DIARY'"), [])

    def test_extraction_failure_with_existing_diary_keeps_it_and_warns_then_recovers(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        complete = FakeComplete(lambda user: diary_json(("今天的重點。", ["M1"])))
        self.read(complete=complete)
        self.say("我的同事是阿哲")
        out = self.read(complete=complete, extractor=FakeExtractor(error=StatusError("服務忙碌")))
        self.assertEqual((out["state"], out["revision"]), ("cached", 1))
        self.assertIn("服務忙碌", out["warning"])
        ok = FakeExtractor({"我的同事": [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")]})
        out = self.read(complete=complete, extractor=ok)
        self.assertEqual((out["state"], out["revision"]), ("regenerated", 2))

    def test_missing_pydantic_is_reported_not_crashed(self):
        self.say("我喜歡美式咖啡")
        with patch.object(mp, "_default_extractor", side_effect=mp.PipelineUnavailable("缺少套件")):
            with self.assertRaises(DiaryError):
                read_diary(self.db, self.uid, D, now=NOW)


class TestSentenceSources(DiaryBase):
    def setUp(self):
        super().setUp()
        self.mid = self.extract_day("我喜歡美式咖啡", [fact()])

    def test_sentences_without_valid_source_are_dropped(self):
        complete = FakeComplete(diary_json(("我今天喝了咖啡。", ["M1", "C1"]), ("這句沒有來源。", []),
                                           ("來源是編的。", ["M9", "X1"]), ("來源型別錯。", [["M1"]])))
        out = self.read(complete=complete)
        sentences = [s for p in out["paragraphs"] for s in p]
        self.assertEqual([s["text"] for s in sentences], ["我今天喝了咖啡。"])
        self.assertEqual(len(sentences[0]["memories"]), 1)
        self.assertEqual(sentences[0]["messages"][0]["id"], self.mid)
        self.assertEqual(self.rows("SELECT dropped_sentences FROM notes WHERE topic_id = 'DIARY'")[0]["dropped_sentences"], 3)

    def test_invalid_json_is_retried_once(self):
        complete = FakeComplete("這不是 JSON", "```json\n" + diary_json(("今天的重點。", ["M1"])) + "\n```")
        out = self.read(complete=complete)
        self.assertEqual((out["state"], len(complete.calls)), ("generated", 2))

    def test_unusable_output_fails_and_keeps_existing_diary(self):
        good = FakeComplete(diary_json(("今天的重點。", ["M1"])))
        self.read(complete=good)
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        bad = FakeComplete(diary_json(("全部都沒有來源。", [])))
        with self.assertRaises(DiaryError):
            self.read(complete=bad)
        self.assertEqual(self.rows("SELECT revision FROM notes WHERE topic_id = 'DIARY'")[0]["revision"], 1)
        self.assertEqual(self.rows("SELECT sentence FROM note_claims")[0]["sentence"], "今天的重點。")
        out = self.read(complete=good)  # 下次讀取仍會補生成
        self.assertEqual(out["state"], "regenerated")

    def test_db_refuses_sentence_without_source_and_keeps_old_diary(self):
        self.read(complete=FakeComplete(diary_json(("今天的重點。", ["M1"]))))
        meta = {"source_hash": "x", "memory_count": 0, "message_count": 0, "generator": "t",
                "dropped_sentences": 0, "generated_at": "2026-11-26T00:00:00+00:00"}
        with self.assertRaises(ValueError):
            db_save_diary(self.db, self.uid, D, "t", [[{"text": "無來源", "memory_ids": [], "message_ids": []}]], meta)
        self.assertEqual(self.rows("SELECT sentence FROM note_claims")[0]["sentence"], "今天的重點。")

    def test_prompt_contains_only_user_chat_and_short_labels(self):
        complete = FakeComplete(diary_json(("今天的重點。", ["M1"])))
        self.read(complete=complete)
        system, user = complete.calls[0]
        self.assertIn("【今天的記憶】", user)
        self.assertIn("M1｜我｜喜歡：美式咖啡", user)
        self.assertIn("C1｜12:00｜我喜歡美式咖啡", user)
        self.assertNotIn("好的", user)                      # 助理回覆不放進提示詞
        self.assertNotIn(self.mid, user)                    # 不暴露內部 id
        self.assertIn("流水帳", system)

    def test_background_memory_can_be_cited(self):
        self.say("我每天早上都喝美式咖啡提神", "2026-11-20T04:00:00+00:00")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"每天早上": [fact(
            "每天早上喝美式咖啡", "習慣", quote="我每天早上都喝美式咖啡提神", fact_type="習慣")]}))
        complete = FakeComplete(diary_json(("我又想起自己每天都靠咖啡提神。", ["B1"])))
        out = self.read(complete=complete)
        self.assertIn("【背景記憶", complete.calls[0][1])
        self.assertIn("B1｜", complete.calls[0][1])
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "每天早上喝美式咖啡")


class TestMisc(DiaryBase):
    def test_concurrent_reads_generate_once(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        def slow(user):
            time.sleep(0.2)
            return diary_json(("今天的重點。", ["M1"]))
        complete = FakeComplete(slow)
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.read(complete=complete)["state"])) for _ in range(3)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(len(complete.calls), 1)
        self.assertEqual(sorted(results), ["cached", "cached", "generated"])

    def test_list_dates(self):
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.say("昨天的事情很多", "2026-11-25T04:00:00+00:00")
        self.read()
        dates = diary.list_dates(self.db, self.uid)
        self.assertEqual([(d["date"], d["has_diary"], d["user_messages"]) for d in dates],
                         [(D, True, 1), ("2026-11-25", False, 1)])
        self.assertEqual(len(diary.list_dates(self.db, self.uid, "2026-10")), 0)
        with self.assertRaises(ValueError):
            diary.list_dates(self.db, self.uid, "2026/11")

    def test_users_are_isolated(self):
        from backend.database import db_insert_user
        db_insert_user(self.db, {"id": "U2", "email": "c@d.co", "display_name": "b",
                                 "created_at": "2026-11-26T00:00:00+00:00"}, "hash")
        self.extract_day("我喜歡美式咖啡", [fact()])
        self.read()
        self.assertEqual(read_diary(self.db, "U2", D, now=NOW, extractor=FakeExtractor())["state"], "empty")

    def test_correction_flow_messages_are_not_treated_as_user_chat(self):
        self.say("我喜歡美式咖啡")
        with get_connection(self.db) as conn:
            conn.execute("INSERT INTO messages (id, user_id, session_id, role, text, sent_at) VALUES "
                         "('U_CORR_AB12', ?, ?, 'user', '更正文字', '2026-11-26 12:00:00')", (self.uid, "S1"))
        ctx = diary.build_context(self.db, self.uid, datetime(2026, 11, 26).date())
        self.assertEqual([m["id"] for m in ctx["messages"]], ["U-1"])
        ex = FakeExtractor()
        mp.run_extraction_batch(self.db, self.uid, extractor=ex)
        self.assertNotIn("更正文字", ex.calls[0])

    def test_old_reviews_table_check_is_migrated(self):
        with get_connection(self.db) as conn:
            conn.execute("DROP TABLE memory_reviews")
            conn.execute("""CREATE TABLE memory_reviews (id TEXT NOT NULL, user_id TEXT NOT NULL,
                kind TEXT NOT NULL CHECK(kind IN ('uncertain','update_suspect')),
                status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open','accepted','replaced','kept_both','rejected')),
                question TEXT NOT NULL, candidate_json TEXT NOT NULL, existing_memory_id TEXT,
                source_message_id TEXT, quote TEXT, created_at TEXT NOT NULL, resolved_at TEXT,
                PRIMARY KEY (id, user_id))""")
            conn.execute("INSERT INTO memory_reviews (id,user_id,kind,question,candidate_json,created_at) "
                         "VALUES ('R1', ?, 'uncertain', 'q', '{}', 'now')", (self.uid,))
        init_db(self.db)
        with get_connection(self.db) as conn:
            self.assertEqual(conn.execute("SELECT id FROM memory_reviews").fetchone()["id"], "R1")
            conn.execute("UPDATE memory_reviews SET status = 'corrected'")  # 不再違反 CHECK


class TestRouterComplete(unittest.TestCase):
    def test_mock_returns_none_and_real_adapter_gets_output_limit(self):
        self.assertIsNone(ModelRouter("mock").complete("s", "u"))
        seen = {}
        router = ModelRouter("ollama", "fake")
        router.adapters["ollama:fake"] = SimpleNamespace(chat=lambda messages, tools=None, max_output_tokens=None:
                                                         seen.update(limit=max_output_tokens, tools=tools) or
                                                         SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=" OK "))]))
        self.assertEqual(router.complete("s", "u"), "OK")
        self.assertEqual((seen["limit"], seen["tools"]), (2500, None))

    def test_empty_reply_is_a_clear_error(self):
        router = ModelRouter("ollama", "fake")
        router.adapters["ollama:fake"] = SimpleNamespace(chat=lambda messages, tools=None, max_output_tokens=None:
                                                         SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=""))]))
        with self.assertRaises(GeminiChatError):
            router.complete("s", "u")

    def test_groq_per_call_limit_overrides_default_cap(self):
        import sys, types
        from backend.models import GroqAdapter
        mod = types.ModuleType("openai"); mod.OpenAI = lambda **kw: None
        with patch.dict(sys.modules, {"openai": mod}):
            adapter = GroqAdapter("openai/gpt-oss-20b", api_key="k")
        sent = {}
        adapter.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=lambda **kw: sent.update(kw) or "ok")))
        adapter.chat([{"role": "user", "content": "hi"}], max_output_tokens=2500)
        self.assertEqual(sent["max_completion_tokens"], 2500)
        adapter.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(sent["max_completion_tokens"], 1024)


if __name__ == "__main__":
    unittest.main(verbosity=2)
