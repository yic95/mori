# -*- coding: utf-8 -*-
"""日記：延後生成、需要改才改、每一句都有來源。

讀取日記時才處理（沒有排程）：
1. 先批次擷取尚未處理的訊息（生成前先擷取記憶）。
2. 比對「來源指紋」：沒有日記就生成；指紋改變才重新生成；否則直接回傳已存的日記。
3. 指紋只看「該日記憶的 id、內容與是否被『理解錯誤』更正」：
   - 該日出現新記憶 → 指紋改變 → 重新生成
   - 該日記憶被「理解錯誤」更正（舊版標為 corrected）→ 指紋改變 → 重新生成
   - 「狀態改變」（舊版轉為 historical）不改變過去的內容 → 指紋不變 → 不重新生成
4. 模型必須替每一句標註來源（記憶 M／背景記憶 B／聊天 C）；沒有有效來源的句子一律丟棄。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .database import (
    db_day_memories, db_get_diary, db_get_memories_by_ids, db_get_messages_by_ids,
    db_list_diary_entries, db_save_diary, db_user_message_times,
    db_user_messages_by_date_prefix,
)
from .memory_pipeline import (SYSTEM_MESSAGE_PREFIXES, PipelineUnavailable, run_extraction_batch,
                              should_extract)

TZ = ZoneInfo("Asia/Taipei")
PROMPT_VERSION = "diary-v1"
MAX_CHAT_LINES = 60
MAX_CHAT_CHARS = 300
MAX_BACKGROUND = 5
MAX_SENTENCES = 20
MAX_OUTPUT_TOKENS = 2500
WEEKDAYS = "一二三四五六日"

SYSTEM_PROMPT = """你是 Mori，替使用者撰寫「當天的日記」。
規則：
1. 用第一人稱（我），語氣自然，像使用者自己寫的。
2. 不要寫流水帳：從資料中挑 3～5 個真正值得記的重點，依主題組織，不必依時間順序，不必面面俱到。
3. 只能寫輸入資料支持的內容，不可捏造、不可推測沒說過的事；標示「不確定」的內容要用保留的語氣。
4. 每一句都必須附上來源 refs，只能使用輸入裡出現的代號（M＝今天的記憶、B＝背景記憶、C＝今天的聊天）。
5. 只輸出 JSON，不要任何其他文字，格式：
{"title":"不超過 20 字的標題","paragraphs":[[{"text":"一句話","refs":["M1","C2"]}]]}"""


class DiaryError(Exception):
    """可安全顯示給使用者的日記錯誤。"""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


_locks: dict[tuple[str, str], threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(user_id: str, day: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault((user_id, day), threading.Lock())


# ---------------------------------------------------------------- 日期

def local_dt(sent_at: str) -> datetime:
    """訊息時間 → 台北時間；沒有時區的時間戳（更正流程寫入）視為台北時間。"""
    dt = datetime.fromisoformat(sent_at.replace(" ", "T"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def local_date(sent_at: str) -> date:
    return local_dt(sent_at).date()


def parse_day(day: str | None, now: datetime | None = None) -> date:
    today = (now or datetime.now(TZ)).astimezone(TZ).date()
    if not day:
        return today
    try:
        parsed = date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValueError("日期格式需為 YYYY-MM-DD。") from None
    if parsed > today:
        raise ValueError("無法讀取尚未到來的日期。")
    return parsed


# ---------------------------------------------------------------- 來源與指紋

def fingerprint(memories: list[dict]) -> str:
    """該日記憶的內容指紋。故意不含 status／valid_to：current→historical 屬於『狀態改變』，不觸發重生。"""
    items = sorted([m["id"], m["version"], m["subject_id"], m["event_id"],
                    m["relation"], m["value"], m["modality"]] for m in memories)
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode("utf-8")).hexdigest()


def build_context(db_path: str, user_id: str, day: date) -> dict:
    memories = db_day_memories(db_path, user_id, day.isoformat())
    prefixes = [(day + timedelta(days=d)).isoformat() for d in (-1, 0, 1)]
    messages = [m for m in db_user_messages_by_date_prefix(db_path, user_id, prefixes)
                if local_date(m["sent_at"]) == day and not m["id"].startswith(SYSTEM_MESSAGE_PREFIXES)
                and should_extract(m["text"])]  # 問候與過短訊息不是日記材料
    omitted = max(0, len(messages) - MAX_CHAT_LINES)
    messages = messages[:MAX_CHAT_LINES]

    background: list[dict] = []
    day_ids = {m["id"] for m in memories}
    query = " ".join(f"{m['subject_id']}{m['relation']}{m['value']}" for m in memories)[:300] \
        or " ".join(m["text"] for m in messages)[:300]
    if query.strip():
        try:  # 預取相關舊記憶；檢索失敗不應讓日記失敗
            from .retrieval import hybrid_search
            for hit in hybrid_search(db_path, query, mode="current", top_k=MAX_BACKGROUND + len(day_ids) + 3,
                                     user_id=user_id):
                relevant = hit["bm25"] > 0 or (
                    hit["cosine"] >= 0.6 and not str(hit.get("embedding_model", "")).startswith("mock"))
                if hit["eligible"] and relevant and hit["id"] not in day_ids:
                    background.append(hit)
        except Exception:
            background = []
        background = background[:MAX_BACKGROUND]

    refs: dict[str, tuple[str, str]] = {}
    for i, m in enumerate(memories, 1):
        refs[f"M{i}"] = ("memory", m["id"])
    for i, m in enumerate(background, 1):
        refs[f"B{i}"] = ("memory", m["id"])
    for i, m in enumerate(messages, 1):
        refs[f"C{i}"] = ("message", m["id"])
    return {"day": day, "memories": memories, "background": background,
            "messages": messages, "omitted_messages": omitted, "refs": refs}


# ---------------------------------------------------------------- 提示詞與驗證

def _memory_line(label: str, m: dict) -> str:
    who = "我" if m["subject_id"] == "使用者" else m["subject_id"]
    scope = m.get("temporal_scope") or "未知"
    return f"{label}｜{who}｜{m['relation']}：{m['value']}（{m['modality']}、{scope}、{(m.get('valid_from') or '')[:10]}）"


def build_user_prompt(ctx: dict) -> str:
    day: date = ctx["day"]
    lines = [f"日期：{day.isoformat()}（星期{WEEKDAYS[day.weekday()]}）", "", "【今天的記憶】"]
    lines += [_memory_line(f"M{i}", m) for i, m in enumerate(ctx["memories"], 1)] or ["（無）"]
    if ctx["background"]:
        lines += ["", "【背景記憶（只供理解脈絡，不是今天發生的事）】"]
        lines += [_memory_line(f"B{i}", m) for i, m in enumerate(ctx["background"], 1)]
    lines += ["", "【今天使用者說的話】"]
    for i, m in enumerate(ctx["messages"], 1):
        lines.append(f"C{i}｜{local_dt(m['sent_at']).strftime('%H:%M')}｜{m['text'][:MAX_CHAT_CHARS]}")
    if not ctx["messages"]:
        lines.append("（無）")
    if ctx["omitted_messages"]:
        lines.append(f"（另有 {ctx['omitted_messages']} 則較晚的訊息未列出）")
    return "\n".join(lines)


def parse_json_object(raw: str) -> dict:
    """從模型輸出取出 JSON 物件（容忍 ```json 圍欄與前後多餘文字）；格式不對則拋出 DiaryError。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise DiaryError("模型回傳的日記格式不正確。") from None
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            raise DiaryError("模型回傳的日記格式不正確。") from None
    if not isinstance(data, dict):
        raise DiaryError("模型回傳的格式不正確。")
    return data


def _parse_json(raw: str) -> dict:
    data = parse_json_object(raw)
    if not isinstance(data.get("paragraphs"), list):
        raise DiaryError("模型回傳的日記格式不正確。")
    return data


def validate_diary(data: dict, ctx: dict, day: date) -> tuple[str, list[list[dict]], int]:
    """逐句驗證來源：代號必須存在於輸入；沒有任何有效來源的句子丟棄。回傳 (標題, 段落, 丟棄句數)。"""
    dropped, total = 0, 0
    paragraphs: list[list[dict]] = []
    for para in data["paragraphs"]:
        items = [para] if isinstance(para, dict) else para
        if not isinstance(items, list):
            continue
        kept = []
        for item in items:
            text = item.get("text") if isinstance(item, dict) else None
            labels = item.get("refs") if isinstance(item, dict) else None
            text = text.strip() if isinstance(text, str) else ""
            names = [l for l in labels if isinstance(l, str)] if isinstance(labels, list) else []
            valid = [ctx["refs"][l] for l in dict.fromkeys(names) if l in ctx["refs"]]
            if not text or not valid or total >= MAX_SENTENCES:
                dropped += 1
                continue
            total += 1
            kept.append({
                "text": text,
                "memory_ids": sorted({v for k, v in valid if k == "memory"}),
                "message_ids": sorted({v for k, v in valid if k == "message"}),
            })
        if kept:
            paragraphs.append(kept)
    if not paragraphs:
        raise DiaryError("模型沒有產生任何附有有效來源的句子，已放棄這次生成。")
    title = data.get("title")
    title = title.strip()[:40] if isinstance(title, str) and title.strip() else f"{day.isoformat()} 日記"
    return title, paragraphs, dropped


def template_diary(ctx: dict) -> tuple[str, list[list[dict]], int]:
    """Mock 模式：不呼叫模型，直接把記憶（沒有記憶時用聊天）轉成句子，每句仍附來源。"""
    sentences = []
    for i, m in enumerate(ctx["memories"], 1):
        who = "我" if m["subject_id"] == "使用者" else m["subject_id"]
        sentences.append({"text": f"{who}{m['relation']}：{m['value']}。",
                          "memory_ids": [m["id"]], "message_ids": []})
    if not sentences:
        for m in ctx["messages"][:3]:
            sentences.append({"text": m["text"].strip()[:60], "memory_ids": [], "message_ids": [m["id"]]})
    return f"{ctx['day'].isoformat()} 日記", [sentences], 0


def generate(ctx: dict, complete: Callable[..., str | None] | None) -> tuple[str, list[list[dict]], int, str]:
    """回傳 (標題, 段落, 丟棄句數, 產生方式)。格式錯誤時重試一次。"""
    if complete is None:
        return (*template_diary(ctx), "template")
    prompt = build_user_prompt(ctx)
    last: DiaryError | None = None
    for _ in range(2):
        raw = complete(SYSTEM_PROMPT, prompt)
        if raw is None:  # Mock 供應商
            return (*template_diary(ctx), "template")
        try:
            data = _parse_json(raw)
            title, paragraphs, dropped = validate_diary(data, ctx, ctx["day"])
            return title, paragraphs, dropped, PROMPT_VERSION
        except DiaryError as exc:
            last = exc
    raise last  # type: ignore[misc]


# ---------------------------------------------------------------- 讀取

def _render(db_path: str, user_id: str, stored: dict, **extra: Any) -> dict:
    claims = stored["claims"]
    mem_ids = sorted({i for c in claims for i in c["memory_ids"]})
    msg_ids = sorted({i for c in claims for i in c["message_ids"]})
    mems = {m["id"]: m for m in db_get_memories_by_ids(db_path, user_id, mem_ids)}
    msgs = {m["id"]: m for m in db_get_messages_by_ids(db_path, user_id, msg_ids)}
    paragraphs: dict[int, list[dict]] = {}
    for c in claims:
        paragraphs.setdefault(c["paragraph_no"], []).append({
            "claim_id": c["claim_id"],
            "text": c["sentence"],
            "memories": [{k: mems[i][k] for k in ("id", "subject_id", "relation", "value", "modality",
                                                  "valid_from", "status")} for i in c["memory_ids"] if i in mems],
            "messages": [{k: msgs[i][k] for k in ("id", "sent_at", "text")} for i in c["message_ids"] if i in msgs],
        })
    entry = stored["entry"]
    return {"status": "ok", "date": entry["entry_date"], "title": stored["note"]["title"],
            "paragraphs": [paragraphs[k] for k in sorted(paragraphs)],
            "generated_at": entry["generated_at"], "revision": entry["revision"],
            "generator": entry["generator"], "user_edited_at": entry.get("user_edited_at"), **extra}


def _extract_first(db_path: str, user_id: str, extractor: Callable[[str], Any] | None) -> dict:
    """生成前先擷取記憶。失敗不拋出，回傳 error 讓呼叫端決定能不能生成。"""
    try:
        summary = run_extraction_batch(db_path, user_id, extractor=extractor)
    except PipelineUnavailable as exc:
        return {"summary": None, "error": str(exc)}
    except Exception:
        return {"summary": None, "error": "資訊擷取失敗。"}
    return {"summary": summary, "error": summary.get("error")}


def read_diary(db_path: str, user_id: str, day_str: str | None = None, *,
               complete: Callable[..., str | None] | None = None,
               extractor: Callable[[str], Any] | None = None,
               now: datetime | None = None) -> dict:
    """讀取某天日記（必要時先擷取、再生成或重新生成）。state：generated／regenerated／cached／empty。"""
    now = now or datetime.now(TZ)
    day = parse_day(day_str, now)
    key = day.isoformat()
    with _lock_for(user_id, key):
        extraction = _extract_first(db_path, user_id, extractor)
        ctx = build_context(db_path, user_id, day)
        stored = db_get_diary(db_path, user_id, key)
        summary = extraction["summary"]

        if not ctx["memories"] and not ctx["messages"]:
            if stored:
                return _render(db_path, user_id, stored, state="cached", extraction=summary)
            return {"status": "ok", "date": key, "state": "empty", "title": None, "paragraphs": [],
                    "extraction": summary}

        fp = fingerprint(ctx["memories"])
        if stored and stored["entry"]["source_hash"] == fp:
            extra = {"warning": f"{extraction['error']} 日記可能尚未包含最新對話。"} if extraction["error"] else {}
            return _render(db_path, user_id, stored, state="cached", extraction=summary, **extra)

        if stored and stored["entry"].get("user_edited_at"):
            # 使用者手動改寫過：不自動重寫，避免新記憶出現時蓋掉他親手寫的內容。
            return _render(db_path, user_id, stored, state="cached", extraction=summary, stale=True,
                           warning="當天出現了新的記憶，但這篇日記已被你手動修改，所以沒有自動重寫。")

        if extraction["error"]:  # 記憶尚未擷取完整，不生成也不重生
            if stored:
                return _render(db_path, user_id, stored, state="cached", extraction=summary,
                               warning=f"{extraction['error']} 日記暫時維持原樣，稍後再讀取會自動更新。")
            raise DiaryError(f"生成日記前需要先擷取記憶，但擷取失敗：{extraction['error']}", status=503)

        title, paragraphs, dropped, generator = generate(ctx, complete)
        db_save_diary(db_path, user_id, key, title, paragraphs, {
            "source_hash": fp, "memory_count": len(ctx["memories"]),
            "message_count": len(ctx["messages"]), "generator": generator,
            "dropped_sentences": dropped, "generated_at": datetime.now(timezone.utc).isoformat(),
        })
        return _render(db_path, user_id, db_get_diary(db_path, user_id, key),
                       state="regenerated" if stored else "generated", extraction=summary)


def list_dates(db_path: str, user_id: str, month: str | None = None) -> list[dict]:
    """有日記或有對話的日期（新到舊）。month 格式 YYYY-MM。"""
    if month and not re.fullmatch(r"\d{4}-\d{2}", month):
        raise ValueError("月份格式需為 YYYY-MM。")
    counts: dict[str, int] = {}
    for sent_at in db_user_message_times(db_path, user_id):
        d = local_date(sent_at).isoformat()
        counts[d] = counts.get(d, 0) + 1
    entries = {e["entry_date"]: e for e in db_list_diary_entries(db_path, user_id)}
    out = []
    for d in sorted(set(counts) | set(entries), reverse=True):
        if month and not d.startswith(month):
            continue
        out.append({"date": d, "has_diary": d in entries, "user_messages": counts.get(d, 0),
                    "generated_at": entries[d]["generated_at"] if d in entries else None})
    return out
