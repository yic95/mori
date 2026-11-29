# -*- coding: utf-8 -*-
"""使用者手動修改日記段落 → 記憶同步 的離線測試。

    python -m unittest -v test_diary_edit
"""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from backend import database, diary, memory_pipeline as mp
from backend.database import db_list_reviews, db_pending_user_messages
from backend.diary import DiaryError
from backend.diary_edit import (
    FACT_TYPES, MODALITIES, TEMPORAL_SCOPES, diff_sentences, edit_paragraph, split_sentences,
)
from backend.model_router import GeminiChatError
from test_diary import D, NOW, DiaryBase, FakeComplete
from test_memory_pipeline import FakeExtractor, fact

P1S1, P1S2, P2S1 = "今天我又喝了咖啡。", "下班順路買的。", "我一直很喜歡美式咖啡。"


def changes(*items):
    return json.dumps({"changes": list(items)}, ensure_ascii=False)


def correct(memory="M1", new_value="無糖烏龍茶", evidence="我喜歡的是無糖烏龍茶", **kw):
    return {"type": "correct", "memory": memory, "new_value": new_value, "new_relation": None,
            "evidence": evidence, "reason": "使用者更正", **kw}


def add(evidence="我還養了一隻叫小橘的貓", **kw):
    base = {"type": "add", "fact_type": "人物", "subject": "使用者", "event": None, "relation": "養",
            "value": "一隻叫小橘的貓", "modality": "已確定", "time_expression": None,
            "temporal_scope": "長期性", "evidence": evidence}
    return {**base, **kw}


class EditBase(DiaryBase):
    def setUp(self):
        super().setUp()
        self.mid = self.say("我喜歡美式咖啡，今天下班順路買的")
        mp.run_extraction_batch(self.db, self.uid, extractor=FakeExtractor({"我喜歡美": [fact(quote="我喜歡美式咖啡")]}))
        self.mem = self.memories()[0]["id"]
        gen = FakeComplete(json.dumps({"title": "咖啡", "paragraphs": [
            [{"text": P1S1, "refs": ["M1"]}, {"text": P1S2, "refs": ["C1"]}],
            [{"text": P2S1, "refs": ["M1"]}]]}, ensure_ascii=False))
        self.assertEqual(self.read(complete=gen)["revision"], 1)

    def edit(self, paragraph, text, complete=None, **kw):
        return edit_paragraph(self.db, self.uid, kw.pop("day", D), paragraph, text, complete=complete, now=NOW, **kw)

    def claims(self):
        return self.rows("SELECT claim_id, paragraph_no, sentence_no, sentence, version FROM note_claims "
                         "WHERE note_id = ? ORDER BY paragraph_no, sentence_no", f"DIARY_{D}")

    def sources(self, claim_id):
        r = self.rows("SELECT memory_id, message_id FROM claim_sources WHERE claim_id = ?", claim_id)
        return {x["memory_id"] for x in r if x["memory_id"]}, {x["message_id"] for x in r if x["message_id"]}

    def note(self):
        return self.rows("SELECT * FROM notes WHERE note_id = ?", f"DIARY_{D}")[0]

    def snapshot(self):
        return (self.claims(), self.memories(), self.rows("SELECT id FROM messages ORDER BY id"),
                self.rows("SELECT revision, source_hash, user_edited_at FROM notes WHERE note_id = ?", f"DIARY_{D}"))

    def assert_every_sentence_has_a_source(self):
        orphans = self.rows("SELECT claim_id FROM note_claims WHERE claim_id NOT IN (SELECT claim_id FROM claim_sources)")
        self.assertEqual(orphans, [])


class TestNoModelNeeded(EditBase):
    def test_identical_text_does_nothing(self):
        before = self.snapshot()
        complete = FakeComplete(changes())
        out = self.edit(1, P1S1 + P1S2, complete)
        self.assertEqual((out["changed"], out["applied"]), (False, False))
        self.assertEqual(complete.calls, [])
        self.assertEqual(before, self.snapshot())

    def test_punctuation_only_change_updates_text_without_model_or_memory_change(self):
        complete = FakeComplete(changes())
        out = self.edit(1, "今天我又喝了咖啡！" + P1S2, complete)
        self.assertEqual((out["applied"], out["memory_sync"], complete.calls), (True, "none", []))
        self.assertEqual(self.claims()[0]["sentence"], "今天我又喝了咖啡！")
        self.assertEqual(self.sources("DC_2026-11-26_1_1"), ({self.mem}, set()))
        self.assertEqual(self.rows("SELECT id FROM messages WHERE id LIKE 'U_DIARY_%'"), [])  # 不需要系統訊息
        self.assertEqual(self.memories()[0]["status"], "current")
        self.assertEqual(out["diary"]["revision"], 2)

    def test_deleting_a_sentence_needs_no_model(self):
        complete = FakeComplete(changes())
        out = self.edit(1, P1S1, complete)
        self.assertEqual(complete.calls, [])
        self.assertEqual([c["sentence"] for c in self.claims() if c["paragraph_no"] == 1], [P1S1])
        self.assertEqual(out["diff"][0]["op"], "delete")
        self.assertEqual(self.memories()[0]["status"], "current")  # 刪句不代表記憶錯了
        self.assert_every_sentence_has_a_source()

    def test_mock_provider_updates_text_only(self):
        out = self.edit(1, "今天我又喝了一杯咖啡。" + P1S2, None)
        self.assertEqual(out["memory_sync"], "skipped")
        self.assertEqual(self.claims()[0]["sentence"], "今天我又喝了一杯咖啡。")
        self.assertEqual(self.sources("DC_2026-11-26_1_1"), ({self.mem}, set()))


class TestWordingChange(EditBase):
    def test_wording_change_keeps_memory_and_sources_and_saves_history(self):
        complete = FakeComplete(changes())
        out = self.edit(1, "今天我又來了一杯咖啡。" + P1S2, complete)
        self.assertEqual((out["applied"], out["memory_sync"], out["memory_changes"]["corrected"]), (True, "applied", []))
        self.assertEqual(self.memories()[0]["status"], "current")
        self.assertEqual(len(self.memories()), 1)
        self.assertEqual(self.sources("DC_2026-11-26_1_1"), ({self.mem}, set()))  # 句子沿用原本的記憶來源
        self.assertEqual(self.sources("DC_2026-11-26_1_2"), (set(), {self.mid}))   # 沒改的句子保留聊天來源
        self.assertEqual(self.rows("SELECT id FROM messages WHERE id LIKE 'U_DIARY_%'"), [])
        note = self.note()
        self.assertEqual((note["revision"], bool(note["user_edited_at"])), (2, True))
        hist = self.rows("SELECT * FROM revisions WHERE reason LIKE 'diary_edit:%'")[0]
        self.assertEqual(json.loads(hist["before_json"])["sentences"][0]["text"], P1S1)
        self.assertEqual(json.loads(hist["after_json"])["sentences"][0]["text"], "今天我又來了一杯咖啡。")
        self.assertEqual(hist["reason"], f"diary_edit:{D}:p1")

    def test_prompt_contains_related_memories_but_never_chat(self):
        complete = FakeComplete(changes())
        self.edit(1, "今天我又來了一杯咖啡。" + P1S2, complete)
        system, prompt = complete.calls[0]
        self.assertIn("M1｜我｜喜歡：美式咖啡", prompt)
        self.assertIn(f"O1 {P1S1}", prompt)
        self.assertIn("N1 ★ 今天我又來了一杯咖啡。", prompt)
        self.assertIn(f"N2 {P1S2}", prompt)                 # 沒變動的句子沒有 ★
        self.assertNotIn("下班順路買的，", prompt)            # 原始聊天內容不會進提示詞
        self.assertNotIn(self.mid, prompt)
        self.assertIn("理解錯誤", system)

    def test_next_read_does_not_regenerate(self):
        self.edit(1, "今天我又來了一杯咖啡。" + P1S2, FakeComplete(changes()))
        out = self.read(complete=FakeComplete("不該被呼叫"))
        self.assertEqual((out["state"], out["revision"]), ("cached", 2))
        self.assertEqual(out["paragraphs"][0][0]["text"], "今天我又來了一杯咖啡。")


class TestMisunderstandingCorrection(EditBase):
    def setUp(self):
        super().setUp()
        self.complete = FakeComplete(changes(correct()))
        self.out = self.edit(1, "其實我喜歡的是無糖烏龍茶。" + P1S2, self.complete)

    def test_old_memory_corrected_and_new_version_keeps_original_date(self):
        mems = {m["value"]: m for m in self.memories()}
        old, new = mems["美式咖啡"], mems["無糖烏龍茶"]
        self.assertEqual((old["status"], new["status"], new["version"]), ("corrected", "current", 2))
        self.assertEqual(new["valid_from"], old["valid_from"])
        self.assertEqual(self.rows("SELECT logical_id FROM memories GROUP BY logical_id")[0:1] and
                         len(self.rows("SELECT DISTINCT logical_id FROM memories")), 1)
        self.assertEqual(len(self.rows("SELECT * FROM memory_search")), 2)
        src = self.rows("SELECT message_id, quote FROM memory_sources WHERE memory_id = ?", new["id"])[0]
        self.assertTrue(src["message_id"].startswith("U_DIARY_"))
        self.assertEqual(src["quote"], "我喜歡的是無糖烏龍茶")

    def test_sentence_points_to_new_memory_only(self):
        new_id = [m for m in self.memories() if m["value"] == "無糖烏龍茶"][0]["id"]
        self.assertEqual(self.sources("DC_2026-11-26_1_1"), ({new_id}, set()))
        self.assertEqual(self.sources("DC_2026-11-26_1_2"), (set(), {self.mid}))
        self.assert_every_sentence_has_a_source()

    def test_other_sentences_citing_the_old_memory_are_flagged(self):
        flagged = self.out["needs_review_claims"]
        self.assertEqual([(f["paragraph"], f["text"], f["memory_id"]) for f in flagged], [(2, P2S1, self.mem)])
        self.assertEqual(self.out["memory_changes"]["corrected"][0]["new"]["value"], "無糖烏龍茶")

    def test_following_read_is_cached_not_regenerated_and_not_stale(self):
        out = self.read(complete=FakeComplete("不該被呼叫"))
        self.assertEqual(out["state"], "cached")
        self.assertNotIn("stale", out)
        self.assertEqual(out["paragraphs"][0][0]["memories"][0]["value"], "無糖烏龍茶")

    def test_system_message_is_not_extracted_or_used_as_chat(self):
        self.assertEqual(db_pending_user_messages(self.db, self.uid), [])
        ctx = diary.build_context(self.db, self.uid, diary.parse_day(D, NOW))
        self.assertTrue(all(not m["id"].startswith("U_DIARY_") for m in ctx["messages"]))


class TestAddingNewMemory(EditBase):
    def test_new_fact_creates_memory_with_source_and_sentence_link(self):
        out = self.edit(1, P1S1 + P1S2 + "我還養了一隻叫小橘的貓。", FakeComplete(changes(add())))
        added = out["memory_changes"]["added"][0]
        mem = [m for m in self.memories() if m["id"] == added["id"]][0]
        self.assertEqual((mem["value"], mem["valid_from"], mem["status"]), ("一隻叫小橘的貓", D, "current"))
        self.assertEqual(self.sources("DC_2026-11-26_1_3"), ({mem["id"]}, set()))
        self.assertEqual(self.rows("SELECT quote FROM memory_sources WHERE memory_id = ?", mem["id"])[0]["quote"],
                         "我還養了一隻叫小橘的貓")
        self.assert_every_sentence_has_a_source()
        again = self.read(complete=FakeComplete("不該被呼叫"))
        self.assertEqual(again["state"], "cached")
        self.assertNotIn("stale", again)

    def test_time_expression_is_resolved_against_the_diary_date(self):
        out = self.edit(1, P1S1 + P1S2 + "我昨天看了展覽。",
                        FakeComplete(changes(add("我昨天看了展覽", relation="看", value="展覽", time_expression="昨天",
                                                 fact_type="事件", temporal_scope="單次事件"))))
        self.assertEqual(out["memory_changes"]["added"][0]["valid_from"], "2026-11-25")

    def test_conflicting_fact_becomes_review_not_memory(self):
        out = self.edit(1, P1S1 + P1S2 + "我現在喜歡無糖烏龍茶。",
                        FakeComplete(changes(add("我現在喜歡無糖烏龍茶", relation="喜歡", value="無糖烏龍茶"))))
        self.assertEqual(out["memory_changes"]["added"], [])
        review = db_list_reviews(self.db, self.uid)[0]
        self.assertEqual((review["kind"], review["existing_memory_id"]), ("update_suspect", self.mem))
        self.assertEqual(out["memory_changes"]["reviews"][0]["id"], review["id"])
        self.assertEqual(len(self.memories()), 1)
        src_mem, src_msg = self.sources("DC_2026-11-26_1_3")
        self.assertEqual(src_mem, set())
        self.assertTrue(all(m.startswith("U_DIARY_") for m in src_msg) and src_msg)  # 沒有記憶時，以這次修改當來源
        self.assert_every_sentence_has_a_source()

    def test_uncertain_fact_becomes_review(self):
        self.edit(1, P1S1 + P1S2 + "我好像想養一隻貓。",
                  FakeComplete(changes(add("我好像想養一隻貓", modality="不確定", relation="想養", value="貓"))))
        self.assertEqual(db_list_reviews(self.db, self.uid)[0]["kind"], "uncertain")
        self.assertEqual(len(self.memories()), 1)

    def test_existing_fact_is_linked_not_duplicated(self):
        out = self.edit(1, P1S1 + P1S2 + "我真的很愛美式咖啡。",
                        FakeComplete(changes(add("我真的很愛美式咖啡", relation="喜歡", value="美式咖啡"))))
        self.assertEqual(len(self.memories()), 1)
        self.assertEqual(out["memory_changes"]["linked_existing"][0]["id"], self.mem)
        self.assertEqual(self.sources("DC_2026-11-26_1_3"), ({self.mem}, set()))
        self.assertEqual(len(self.rows("SELECT * FROM memory_sources WHERE memory_id = ?", self.mem)), 2)

    def test_conflicting_additions_in_one_edit_are_rejected(self):
        out = self.edit(1, P1S1 + P1S2 + "我喜歡紅茶。我喜歡綠茶。",
                        FakeComplete(changes(add("我喜歡紅茶", relation="愛喝", value="紅茶"),
                                             add("我喜歡綠茶", relation="愛喝", value="綠茶"))))
        self.assertEqual(len(out["memory_changes"]["added"]), 1)
        self.assertEqual(out["memory_changes"]["rejected"][0]["reason"], "同一次修改中出現互相衝突的新記憶")

    def test_append_new_paragraph(self):
        out = self.edit(3, "晚上我養的貓小橘陪著我。我還養了一隻叫小橘的貓。", FakeComplete(changes(add())))
        self.assertEqual(out["paragraph"], 3)
        self.assertEqual([c["sentence"] for c in self.claims() if c["paragraph_no"] == 3],
                         ["晚上我養的貓小橘陪著我。", "我還養了一隻叫小橘的貓。"])
        self.assert_every_sentence_has_a_source()
        self.assertEqual(len(self.memories()), 2)


class TestModelOutputValidation(EditBase):
    def run_edit(self, *items):
        return self.edit(1, "今天我又來了一杯咖啡。" + P1S2 + "其實我喜歡的是無糖烏龍茶。", FakeComplete(changes(*items)))

    def reasons(self, out):
        return [r["reason"] for r in out["memory_changes"]["rejected"]]

    def test_evidence_must_come_from_changed_sentences(self):
        out = self.run_edit(correct(evidence="下班順路買的"))   # 這句沒有被修改
        self.assertTrue(any("evidence" in r for r in self.reasons(out)))
        self.assertEqual(self.memories()[0]["status"], "current")

    def test_correcting_a_memory_that_is_no_longer_current_is_rejected(self):
        with database.get_connection(self.db) as conn:
            conn.execute("UPDATE memories SET status = 'historical' WHERE id = ?", (self.mem,))
        before = self.memories()
        out = self.run_edit(correct())
        self.assertIn("指定的記憶不在相關記憶內，或已不是目前有效的記憶", self.reasons(out))
        self.assertEqual(self.memories(), before)

    def test_made_up_evidence_is_rejected(self):
        out = self.run_edit(correct(evidence="我從來不喝咖啡"))
        self.assertTrue(any("evidence" in r for r in self.reasons(out)))

    def test_unknown_memory_label_unsupported_type_bad_modality(self):
        out = self.run_edit(correct("M9"), {"type": "delete"}, add("我喜歡的是無糖烏龍茶", modality="大概"),
                            add("我喜歡的是無糖烏龍茶", value=""), "not-a-dict")
        self.assertEqual(len(self.reasons(out)), 5)
        self.assertEqual((len(self.memories()), self.memories()[0]["status"]), (1, "current"))

    def test_same_value_is_not_a_correction(self):
        out = self.run_edit(correct(new_value="美式咖啡", evidence="我喜歡的是無糖烏龍茶"))
        self.assertIn("更正後的內容與原記憶相同", self.reasons(out))

    def test_changes_beyond_the_limit_are_dropped(self):
        items = [add("我喜歡的是無糖烏龍茶", relation=f"關係{i}", value=f"內容{i}") for i in range(8)]
        out = self.run_edit(*items)
        self.assertEqual(len(out["memory_changes"]["added"]), 6)
        self.assertEqual(len(out["memory_changes"]["rejected"]), 2)

    def test_invalid_json_is_retried_once_then_succeeds(self):
        complete = FakeComplete("這不是 JSON", changes())
        out = self.edit(1, "今天我又來了一杯咖啡。" + P1S2, complete)
        self.assertEqual((out["applied"], len(complete.calls)), (True, 2))

    def test_unusable_output_saves_nothing(self):
        before = self.snapshot()
        with self.assertRaises(DiaryError):
            self.edit(1, "今天我又來了一杯咖啡。" + P1S2, FakeComplete("壞掉了", '{"changes": "oops"}'))
        self.assertEqual(before, self.snapshot())

    def test_model_failure_saves_nothing(self):
        def boom(system, user):
            raise GeminiChatError("服務忙碌", status=503)
        before = self.snapshot()
        with self.assertRaises(GeminiChatError):
            self.edit(1, "今天我又來了一杯咖啡。" + P1S2, boom)
        self.assertEqual(before, self.snapshot())


class TestPreviewConflictAtomicity(EditBase):
    def test_preview_reports_but_writes_nothing(self):
        before = self.snapshot()
        out = self.edit(1, "其實我喜歡的是無糖烏龍茶。" + P1S2, FakeComplete(changes(correct())), preview=True)
        self.assertEqual((out["applied"], out["memory_sync"]), (False, "preview"))
        self.assertEqual(out["memory_changes"]["corrected"][0]["new"]["value"], "無糖烏龍茶")
        self.assertEqual(before, self.snapshot())

    def test_stale_base_revision_is_a_conflict(self):
        self.edit(1, "今天我又來了一杯咖啡。" + P1S2, FakeComplete(changes()))   # 變成 revision 2
        before = self.snapshot()
        with self.assertRaises(DiaryError) as ctx:
            self.edit(1, "今天我又喝了兩杯咖啡。" + P1S2, FakeComplete(changes()), base_revision=1)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(before, self.snapshot())
        self.edit(1, "今天我又喝了兩杯咖啡。" + P1S2, FakeComplete(changes()), base_revision=2)

    def test_paragraph_changed_after_planning_is_a_conflict(self):
        real = database.db_apply_diary_edit

        def racing(db_path, user_id, plan):
            with database.get_connection(db_path) as conn:   # 規劃之後，別的操作改了同一段
                conn.execute("UPDATE note_claims SET sentence = '別人改的' WHERE claim_id = 'DC_2026-11-26_1_1'")
            return real(db_path, user_id, plan)
        with patch("backend.diary_edit.db_apply_diary_edit", racing):
            with self.assertRaises(DiaryError) as ctx:
                self.edit(1, "今天我又來了一杯咖啡。" + P1S2, FakeComplete(changes()))
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.claims()[0]["sentence"], "別人改的")

    def test_failure_midway_rolls_everything_back(self):
        before = self.snapshot()
        with patch("backend.database._insert_memory_rows", side_effect=RuntimeError("磁碟錯誤")):
            with self.assertRaises(RuntimeError):
                self.edit(1, "其實我喜歡的是無糖烏龍茶。" + P1S2, FakeComplete(changes(correct())))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(self.memories()[0]["status"], "current")
        self.assertEqual(self.rows("SELECT * FROM revisions WHERE reason LIKE 'diary_edit:%'"), [])


class TestInputsAndIsolation(EditBase):
    def test_bad_inputs(self):
        for kwargs in ({"paragraph": 0}, {"paragraph": "abc"}, {"paragraph": 5}, {"text": ""}, {"text": "   "},
                       {"text": "。。。"}, {"text": "字" * 2001}, {"base_revision": "1"}):
            args = {"paragraph": 1, "text": "新的內容。", **kwargs}
            with self.assertRaises(ValueError, msg=str(kwargs)):
                self.edit(args.pop("paragraph"), args.pop("text"), FakeComplete(changes()), **args)

    def test_no_diary_for_that_day(self):
        with self.assertRaises(DiaryError) as ctx:
            self.edit(1, "新的內容。", FakeComplete(changes()), day="2026-11-20")
        self.assertEqual(ctx.exception.status, 404)

    def test_future_date_rejected(self):
        with self.assertRaises(ValueError):
            self.edit(1, "新的內容。", FakeComplete(changes()), day="2026-12-25")

    def test_other_users_cannot_edit(self):
        with self.assertRaises(DiaryError) as ctx:
            edit_paragraph(self.db, "U2", D, 1, "新的內容。", complete=FakeComplete(changes()), now=NOW)
        self.assertEqual(ctx.exception.status, 404)


class TestAfterEditRegenerationGuard(EditBase):
    def test_new_memory_does_not_overwrite_a_user_edited_diary(self):
        self.edit(1, "今天我又來了一杯咖啡。" + P1S2, FakeComplete(changes()))
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        complete = FakeComplete("不該被呼叫")
        out = self.read(complete=complete)
        self.assertEqual((out["state"], out["stale"], out["revision"], complete.calls), ("cached", True, 2, []))
        self.assertIn("手動修改", out["warning"])
        self.assertEqual(out["paragraphs"][0][0]["text"], "今天我又來了一杯咖啡。")

    def test_unedited_diary_still_regenerates(self):
        self.extract_day("我的同事是阿哲", [fact("阿哲", "同事", quote="我的同事是阿哲", fact_type="人物關係")])
        gen = FakeComplete(json.dumps({"title": "t", "paragraphs": [[{"text": "新的一天。", "refs": ["M1"]}]]}, ensure_ascii=False))
        self.assertEqual(self.read(complete=gen)["state"], "regenerated")


class TestHelpers(unittest.TestCase):
    def test_split_sentences(self):
        self.assertEqual(split_sentences("我喜歡咖啡。他說「好喝！」然後走了。結尾沒標點"),
                         ["我喜歡咖啡。", "他說「好喝！」", "然後走了。", "結尾沒標點"])
        self.assertEqual(split_sentences("第一行\n第二行。  。"), ["第一行", "第二行。"])
        self.assertEqual(split_sentences("。。。 \n"), [])

    def test_diff_sentences(self):
        ops = [b["op"] for b in diff_sentences(["甲。", "乙。", "丙。"], ["甲！", "乙改。", "丙。", "丁。"])]
        self.assertEqual(ops, ["equal", "replace", "equal", "insert"])   # 只差標點的「甲」視為同一句

    @unittest.skipUnless(__import__("importlib").util.find_spec("pydantic"), "需要安裝 pydantic")
    def test_enums_match_extraction_module(self):
        from typing import get_args
        from backend.extraction import ExtractedFact
        hints = ExtractedFact.model_fields
        self.assertEqual(set(get_args(hints["fact_type"].annotation)), set(FACT_TYPES))
        self.assertEqual(set(get_args(hints["modality"].annotation)), set(MODALITIES))
        self.assertEqual(set(get_args(hints["temporal_scope"].annotation)), set(TEMPORAL_SCOPES))


if __name__ == "__main__":
    unittest.main(verbosity=2)
