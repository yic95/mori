# -*- coding: utf-8 -*-
"""批次擷取 → 長期記憶（保守合併）。

流程：
1. 取出尚未擷取的使用者訊息，先用規則過濾問候與過短內容（不呼叫模型）。
2. 把剩下的訊息分批送進 extract_facts（一批只付一次固定 prompt 的成本）。
3. 每筆資訊的 source_quote 必須能在某一則訊息中找到，找不到就丟棄。
4. 保守合併：
   - 不確定／待確認 → 不寫入記憶，放進 memory_reviews 請使用者確認
   - 與目前有效記憶完全相同 → 只補一筆來源連結
   - 同一主體、事件、關係但內容不同 → 不自動覆蓋，放進 memory_reviews 詢問
   - 其餘 → 新增記憶
5. 擷取狀態記在 extraction_state，同一則訊息不會重複擷取；擷取失敗的訊息保持未處理，下次重試。
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable
from zoneinfo import ZoneInfo

from .database import (
    build_search_text, compute_text_hash,
    db_add_memory_source, db_find_current_memories, db_get_memory, db_get_review,
    db_insert_review, db_list_reviews, db_mark_messages_extracted,
    db_memories_needing_embedding, db_pending_user_messages, db_replace_memory_version,
    db_resolve_review, db_store_memory, db_update_memory_embedding,
    db_users_with_pending_messages,
)
from .llm_client import embedding_model_name, safe_embedding, tokenize_chinese

TZ = ZoneInfo("Asia/Taipei")
SELF_ALIASES = {"我", "自己", "本人", "我自己", "使用者", "user"}
STORE_MODALITIES = {"已確定", "意向"}
REVIEW_MODALITIES = {"不確定", "待確認"}

# 由系統自動寫入的訊息（更正流程、日記修改）：不是使用者在聊天時說的話，
# 不重新擷取，也不當作日記的聊天材料。
SYSTEM_MESSAGE_PREFIXES = ("U_CORR_", "U_DIARY_")

BATCH_MAX_CHARS = 1500       # 單次送進擷取模型的文字上限
MIN_MESSAGE_CHARS = 4        # 少於這個字數的訊息直接略過
TRIGGER_PENDING = 8          # 累積幾則未處理訊息就觸發
TRIGGER_IDLE_MINUTES = 10    # 最後一則訊息閒置幾分鐘就觸發

_GREETING = re.compile(
    r"^(你好|哈囉|嗨|hi|hello|hey|早安|午安|晚安|謝謝|感謝|好的?|嗯+|ok|okay|掰掰|再見|哈+|xd)[!！。.~～\s]*$",
    re.IGNORECASE,
)

RESOLVE_ACTIONS = {
    "uncertain": {"accept": "accepted", "reject": "rejected"},
    # replace＝狀態改變（舊版轉為歷史，過去的內容不變）；correct＝理解錯誤（舊版作廢，新版沿用原日期）
    "update_suspect": {"replace": "replaced", "correct": "corrected",
                       "keep_both": "kept_both", "reject": "rejected"},
}

_user_locks: dict[str, threading.Lock] = {}
_user_locks_guard = threading.Lock()


def _lock_for(user_id: str) -> threading.Lock:
    with _user_locks_guard:
        return _user_locks.setdefault(user_id, threading.Lock())


class PipelineUnavailable(Exception):
    """缺少必要套件或設定，無法執行擷取。"""
    status = 503


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def normalize_subject(subject: str) -> str:
    subject = (subject or "").strip()
    return "使用者" if subject.lower() in SELF_ALIASES else subject


def resolve_valid_from(time_expression: str | None, sent_at: str) -> str:
    """把使用者說的時間換算成日期（Asia/Taipei）。

    只處理「今天／昨天／前天／明天／後天」、YYYY-MM-DD、M月D日；
    其他說法（例如「下週三」）無法確定日期，退回訊息送出當天。
    """
    sent = datetime.fromisoformat(sent_at.replace(" ", "T"))
    if sent.tzinfo is None:  # 沒有時區的時間戳（更正流程寫入）視為台北時間
        sent = sent.replace(tzinfo=TZ)
    base = sent.astimezone(TZ).date()
    expr = (time_expression or "").strip()
    if not expr:
        return base.isoformat()
    for words, delta in ((("大前天",), -3), (("前天",), -2), (("昨天", "昨日", "昨晚"), -1),
                         (("今天", "今日", "今晚", "今早", "今天早上"), 0),
                         (("明天", "明日", "明晚", "明早"), 1), (("大後天",), 3), (("後天",), 2)):
        if any(w in expr for w in words):
            return (base + timedelta(days=delta)).isoformat()
    m = re.search(r"(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})", expr)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return base.isoformat()
    m = re.search(r"(\d{1,2})月(\d{1,2})[日號]?", expr)
    if m:
        try:
            return date(base.year, int(m[1]), int(m[2])).isoformat()
        except ValueError:
            return base.isoformat()
    return base.isoformat()


def should_extract(text: str) -> bool:
    t = (text or "").strip()
    return len(t) >= MIN_MESSAGE_CHARS and not _GREETING.match(t)


def fact_to_candidate(fact: Any, message: dict) -> dict | None:
    """把擷取到的一筆資訊轉成可寫入 memories 的候選資料；必要欄位為空則回傳 None。"""
    subject = normalize_subject(_get(fact, "subject", ""))
    relation = (_get(fact, "relation", "") or "").strip()
    value = (_get(fact, "value", "") or "").strip()
    if not subject or not relation or not value:
        return None
    time_expression = _get(fact, "time_expression")
    return {
        "topic_id": _get(fact, "fact_type", "其他") or "其他",
        "subject_id": subject,
        "event_id": (_get(fact, "event") or "").strip() or "GENERAL",
        "relation": relation,
        "value": value,
        "modality": _get(fact, "modality", "已確定"),
        "temporal_scope": _get(fact, "temporal_scope", "未知") or "未知",
        "valid_from": resolve_valid_from(time_expression, message["sent_at"]),
        "time_expression": time_expression,
        "message_id": message["id"],
        "quote": _get(fact, "source_quote", ""),
    }


def make_search_record(memory: dict) -> dict:
    search_text = build_search_text(memory)
    vector, model_name = safe_embedding(search_text)
    return {
        "search_text": search_text,
        "text_hash": compute_text_hash(search_text),
        "tokens_json": json.dumps(tokenize_chinese(search_text), ensure_ascii=False),
        "vector_json": json.dumps(vector),
        "embedding_model": model_name,
        "dimension": len(vector),
        "prep_version": "jieba-v1",
    }


def _new_memory(cand: dict, modality: str | None = None) -> dict:
    return {
        "id": "MEM_" + uuid.uuid4().hex[:16].upper(),
        "logical_id": "LOG_" + uuid.uuid4().hex[:16].upper(),
        "topic_id": cand["topic_id"], "subject_id": cand["subject_id"],
        "event_id": cand["event_id"], "relation": cand["relation"], "value": cand["value"],
        "modality": modality or cand["modality"],
        "temporal_scope": cand["temporal_scope"],
        "valid_from": cand["valid_from"],
        "recorded_at": _now().isoformat(),
    }


def _sources(cand: dict) -> list[dict]:
    return [{"message_id": cand["message_id"], "quote": cand["quote"]}]


def _has_open_review(db_path: str, user_id: str, kind: str, cand: dict) -> bool:
    key = (cand["subject_id"], cand["event_id"], cand["relation"], _norm(cand["value"]))
    for r in db_list_reviews(db_path, user_id, "open"):
        if r["kind"] != kind:
            continue
        c = json.loads(r["candidate_json"])
        if (c["subject_id"], c["event_id"], c["relation"], _norm(c["value"])) == key:
            return True
    return False


def _review_row(kind: str, cand: dict, question: str, existing_memory_id: str | None = None) -> dict:
    return {
        "id": "REV_" + uuid.uuid4().hex[:16].upper(), "kind": kind, "question": question,
        "candidate_json": json.dumps(cand, ensure_ascii=False),
        "existing_memory_id": existing_memory_id, "source_message_id": cand["message_id"],
        "quote": cand["quote"], "created_at": _now().isoformat(),
    }


def plan_merge(db_path: str, user_id: str, cand: dict) -> dict:
    """保守合併的『決策』部分：只讀取資料庫、不寫入，讓呼叫端決定如何（以及是否在同一個交易內）套用。

    outcome：
      stored         新增記憶（含 memory、search_record）
      duplicate      與目前有效記憶相同（existing_id）：只需補來源
      review_uncertain／review_update   需要使用者確認（review）
      review_skipped 已有相同的待確認項目
    """
    if cand["modality"] in REVIEW_MODALITIES:
        if _has_open_review(db_path, user_id, "uncertain", cand):
            return {"outcome": "review_skipped"}
        question = (f"你提到「{cand['quote']}」，我理解成「{cand['subject_id']}"
                    f"{cand['relation']}：{cand['value']}」。這樣正確嗎？")
        return {"outcome": "review_uncertain", "review": _review_row("uncertain", cand, question)}

    existing = db_find_current_memories(
        db_path, user_id, cand["subject_id"], cand["event_id"], cand["relation"])
    same = [m for m in existing if _norm(m["value"]) == _norm(cand["value"])]
    if same:
        return {"outcome": "duplicate", "existing_id": same[0]["id"]}
    if existing:
        if _has_open_review(db_path, user_id, "update_suspect", cand):
            return {"outcome": "review_skipped"}
        old = existing[-1]
        question = (f"之前記錄的是「{cand['subject_id']}{cand['relation']}：{old['value']}」，"
                    f"你現在說「{cand['quote']}」（{cand['value']}）。要更新成新的嗎？")
        return {"outcome": "review_update",
                "review": _review_row("update_suspect", cand, question, old["id"])}

    memory = _new_memory(cand)
    return {"outcome": "stored", "memory": memory, "search_record": make_search_record(memory)}


def merge_candidate(db_path: str, user_id: str, cand: dict) -> str:
    """保守合併一筆候選資料並立即寫入，回傳結果（同 plan_merge 的 outcome）。"""
    plan = plan_merge(db_path, user_id, cand)
    outcome = plan["outcome"]
    if outcome == "duplicate":
        db_add_memory_source(db_path, user_id, plan["existing_id"], cand["message_id"], cand["quote"])
    elif outcome == "stored":
        db_store_memory(db_path, user_id, plan["memory"], plan["search_record"], _sources(cand))
    elif "review" in plan:
        db_insert_review(db_path, user_id, plan["review"])
    return outcome


def _default_extractor() -> Callable[[str], Any]:
    try:
        from .extraction import extract_facts
    except ImportError as exc:
        raise PipelineUnavailable("尚未安裝 pydantic／groq，請先執行 pip install -r requirements.txt。") from exc
    return extract_facts


def _chunks(messages: list[dict]) -> Iterable[list[dict]]:
    chunk: list[dict] = []
    size = 0
    for m in messages:
        if chunk and size + len(m["text"]) > BATCH_MAX_CHARS:
            yield chunk
            chunk, size = [], 0
        chunk.append(m)
        size += len(m["text"]) + 1
    if chunk:
        yield chunk


def run_extraction_batch(db_path: str, user_id: str, *,
                         extractor: Callable[[str], Any] | None = None) -> dict:
    """處理一位使用者所有未擷取的訊息，回傳統計。擷取失敗時停止並保留未處理的訊息。

    同一使用者同時只會有一個批次在跑（背景掃描與手動、日記讀取可能同時觸發）。
    """
    with _lock_for(user_id):
        return _run_extraction_batch(db_path, user_id, extractor)


def _run_extraction_batch(db_path: str, user_id: str,
                          extractor: Callable[[str], Any] | None) -> dict:
    summary = {"pending": 0, "skipped": 0, "processed": 0, "facts": 0, "stored": 0,
               "duplicates": 0, "reviews": 0, "discarded": 0, "error": None}
    pending = db_pending_user_messages(db_path, user_id)
    summary["pending"] = len(pending)
    if not pending:
        return summary

    now_iso = _now().isoformat()
    # 更正流程、日記修改自動寫入的訊息是系統產生的，不當作使用者新說的話擷取。
    def wanted(m: dict) -> bool:
        return not m["id"].startswith(SYSTEM_MESSAGE_PREFIXES) and should_extract(m["text"])

    todo = [m for m in pending if wanted(m)]
    skipped = [m for m in pending if not wanted(m)]
    if skipped:
        db_mark_messages_extracted(db_path, user_id, [(m["id"], "skipped", 0) for m in skipped], now_iso)
        summary["skipped"] = len(skipped)
    if not todo:
        return summary

    extract = extractor or _default_extractor()
    for chunk in _chunks(todo):
        try:
            result = extract("\n".join(m["text"] for m in chunk))
        except Exception as exc:  # 擷取失敗：不標記已處理，下次重試
            summary["error"] = str(exc) if hasattr(exc, "status") else "資訊擷取失敗。"
            break
        found: dict[str, int] = {m["id"]: 0 for m in chunk}
        for fact in _get(result, "facts", []):
            summary["facts"] += 1
            quote = _get(fact, "source_quote", "") or ""
            message = next((m for m in chunk if quote and quote in m["text"]), None)
            cand = fact_to_candidate(fact, message) if message else None
            if cand is None:
                summary["discarded"] += 1
                continue
            found[message["id"]] += 1
            outcome = merge_candidate(db_path, user_id, cand)
            if outcome == "stored":
                summary["stored"] += 1
            elif outcome == "duplicate":
                summary["duplicates"] += 1
            elif outcome.startswith("review_") and outcome != "review_skipped":
                summary["reviews"] += 1
        db_mark_messages_extracted(
            db_path, user_id, [(m["id"], "done", found[m["id"]]) for m in chunk], _now().isoformat())
        summary["processed"] += len(chunk)
    return summary


def due_reason(pending: int, last_sent_at: str, now: datetime) -> str | None:
    if pending >= TRIGGER_PENDING:
        return "count"
    last = datetime.fromisoformat(last_sent_at)
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    if pending > 0 and now - last >= timedelta(minutes=TRIGGER_IDLE_MINUTES):
        return "idle"
    return None


def process_due_users(db_path: str, *, now: datetime | None = None,
                      extractor: Callable[[str], Any] | None = None) -> list[dict]:
    """掃描所有使用者，對達到觸發條件者執行批次擷取（供背景執行緒定期呼叫）。"""
    now = now or _now()
    results = []
    for row in db_users_with_pending_messages(db_path):
        reason = due_reason(row["pending"], row["last_sent_at"], now)
        if reason:
            results.append({"user_id": row["user_id"], "reason": reason,
                            "summary": run_extraction_batch(db_path, row["user_id"], extractor=extractor)})
    return results


def list_open_reviews(db_path: str, user_id: str) -> list[dict]:
    out = []
    for r in db_list_reviews(db_path, user_id, "open"):
        item = {k: r[k] for k in ("id", "kind", "question", "quote", "existing_memory_id",
                                  "source_message_id", "created_at")}
        item["candidate"] = json.loads(r["candidate_json"])
        item["actions"] = sorted(RESOLVE_ACTIONS[r["kind"]])
        if r["existing_memory_id"]:
            old = db_get_memory(db_path, user_id, r["existing_memory_id"])
            item["existing"] = {k: old[k] for k in ("subject_id", "relation", "value", "valid_from")} if old else None
        out.append(item)
    return out


def resolve_review(db_path: str, user_id: str, review_id: str, action: str) -> dict:
    """使用者回覆待確認項目。先寫入結果，成功後才把項目標為已處理。"""
    review = db_get_review(db_path, user_id, review_id)
    if not review or review["status"] != "open":
        raise ValueError("找不到待確認項目，或它已經處理過了。")
    allowed = RESOLVE_ACTIONS[review["kind"]]
    if action not in allowed:
        raise ValueError(f"這個項目只能選擇：{'、'.join(sorted(allowed))}。")
    cand = json.loads(review["candidate_json"])
    result: dict[str, Any] = {"status": "ok", "action": action}

    if action == "accept":  # 使用者確認原本不確定的內容 → 視為已確定
        memory = _new_memory(cand, modality="已確定")
        db_store_memory(db_path, user_id, memory, make_search_record(memory), _sources(cand))
        result["memory_id"] = memory["id"]
    elif action == "keep_both":
        memory = _new_memory(cand)
        db_store_memory(db_path, user_id, memory, make_search_record(memory), _sources(cand))
        result["memory_id"] = memory["id"]
    elif action in ("replace", "correct"):
        memory = _new_memory(cand)
        db_replace_memory_version(
            db_path, user_id, review["existing_memory_id"], memory, make_search_record(memory),
            _sources(cand), mode="correct" if action == "correct" else "successor")
        result["memory_id"] = memory["id"]

    db_resolve_review(db_path, user_id, review_id, allowed[action], _now().isoformat())
    return result


def reindex_embeddings(db_path: str, user_id: str | None = None) -> dict:
    """為 embedding_model 與目前設定不同（含先前失敗標為 none）的記憶重新建立向量。

    向量服務不可用時立即停止，不會逐筆重試。
    """
    model = embedding_model_name()
    rows = db_memories_needing_embedding(db_path, user_id, model)
    updated = 0
    for row in rows:
        vector, used = safe_embedding(row["search_text"])
        if used == "none":
            return {"updated": updated, "remaining": len(rows) - updated, "error": "向量服務無法使用。"}
        db_update_memory_embedding(db_path, row["user_id"], row["memory_id"],
                                   json.dumps(vector), used, len(vector))
        updated += 1
    return {"updated": updated, "remaining": 0, "error": None}
