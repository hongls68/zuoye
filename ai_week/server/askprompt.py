#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
askprompt.py —— 第 9 周：用视觉事件触发一次主动询问

课程要求：事件触发 → 反馈优先级 → 确认 / 忽略 / 冷却时间；
当堂验证：误判能够纠正，用户拒绝后不反复打扰。

设计要点：
  1. **触发由代码判定，不让模型自己决定打扰用户**：
     只有 vision_results 里 LOW_CONFIDENCE / UNKNOWN，或 command 超时，
     才生成一个 ask_prompt。高分结果、传感器波动都不触发。
  2. **忽略有冷却**：复用第 12 周 user_preferences 表（event_type="ask_prompt"），
     冷却期内同类事件不再弹 —— 这是第 9 周当堂验证要抓的错。
  3. **反馈优先级**：用户正在操作（有活跃 task）时，新询问进入 QUEUED 不弹出。
  4. **误判可纠正**：确认/忽略之外，还可通过 vision.apply_correction 改标签。
"""
import os
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))
ASK_RULE_VERSION = "ask-v1"
COOLDOWN_S = 1800          # 用户忽略后 30 分钟内不再问同类
PROMPT_TTL_S = 300         # 询问 5 分钟无人理就过期
TRIGGER_STATES = ("LOW_CONFIDENCE", "UNKNOWN")   # 只有这两种视觉结果触发

STATE_PENDING = "PENDING"
STATE_QUEUED = "QUEUED"
STATE_CONFIRMED = "CONFIRMED"
STATE_IGNORED = "IGNORED"
STATE_EXPIRED = "EXPIRED"


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s))
        return dt if dt.tzinfo else dt.replace(tzinfo=TZ)
    except (ValueError, TypeError):
        return None


def init_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ask_prompts(
            prompt_id     TEXT PRIMARY KEY,
            device_id     TEXT NOT NULL,
            source_type   TEXT NOT NULL,        -- vision_result / command
            source_id     TEXT,                 -- 对应 vision_results.id 或 request_id
            question      TEXT NOT NULL,
            state         TEXT NOT NULL,
            priority      TEXT NOT NULL,
            trigger_basis TEXT NOT NULL,
            rule_version  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            expires_at    TEXT NOT NULL,
            answered_at   TEXT
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_ask_state ON ask_prompts(state, created_at DESC)"
    )
    conn.commit()


def _cooldown_active(conn, device_id, now_dt):
    """复用第12周偏好表。忽略 ask_prompt 后的冷却期内返回 True。"""
    row = conn.execute(
        "SELECT expires_at FROM user_preferences WHERE device_id=? "
        "AND event_type='ask_prompt' AND action='ignore' AND revoked_at IS NULL "
        "ORDER BY created_at DESC LIMIT 1", (device_id,)).fetchone()
    if not row:
        return False
    exp = parse_iso(row["expires_at"])
    return bool(exp and exp > now_dt)


def _has_active_task(conn, device_id):
    """用户正在操作（有 PENDING/EXECUTING 指令）→ 新询问先排队。"""
    n = conn.execute(
        "SELECT COUNT(*) FROM commands WHERE device_id=? "
        "AND state IN ('PENDING','RECEIVED','EXECUTING')", (device_id,)).fetchone()[0]
    return n > 0


def create_from_vision(conn, result_id: int, now_dt=None) -> dict:
    """视觉事件 → 主动询问。★ 触发条件由代码判定，不从模型输出直接来。"""
    row = conn.execute(
        "SELECT id,device_id,label,score,infer_state,user_text,created_at "
        "FROM vision_results WHERE id=?", (result_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "视觉结果 %s 不存在" % result_id}
    d = dict(row)
    if d["infer_state"] not in TRIGGER_STATES:
        return {"ok": False, "error": "该结果状态 %s 不触发询问（只在 %s 触发）"
                % (d["infer_state"], ",".join(TRIGGER_STATES)),
                "created": False}

    now = now_dt or datetime.now(TZ)
    if _cooldown_active(conn, d["device_id"], now):
        return {"ok": True, "created": False, "suppressed_by": "cooldown",
                "note": "用户此前选择忽略，冷却期内不反复打扰"}

    state = STATE_QUEUED if _has_active_task(conn, d["device_id"]) else STATE_PENDING
    pid = "ask-%s-%s" % (now.strftime("%Y%m%d%H%M%S%f"), os.urandom(2).hex())
    question = "画面可用性判断不确定（%s），要重新采集一次吗？" % d["label"]
    conn.execute(
        "INSERT INTO ask_prompts(prompt_id,device_id,source_type,source_id,question,"
        "state,priority,trigger_basis,rule_version,created_at,expires_at,answered_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (pid, d["device_id"], "vision_result", str(result_id), question, state,
         "normal", "vision_results#%s infer_state=%s" % (result_id, d["infer_state"]),
         ASK_RULE_VERSION, now.isoformat(timespec="milliseconds"),
         (now + timedelta(seconds=PROMPT_TTL_S)).isoformat(timespec="milliseconds")),
    )
    conn.commit()
    return {"ok": True, "created": True, "prompt_id": pid, "state": state,
            "question": question, "source_id": str(result_id)}


def answer_prompt(conn, prompt_id: str, action: str, now_dt=None) -> dict:
    """确认 / 忽略。忽略会写进第12周偏好表，产生冷却。"""
    if action not in ("confirm", "ignore"):
        return {"ok": False, "error": "action 只能是 confirm / ignore"}
    row = conn.execute("SELECT * FROM ask_prompts WHERE prompt_id=?",
                       (prompt_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "询问 %s 不存在" % prompt_id}
    if row["state"] not in (STATE_PENDING, STATE_QUEUED):
        return {"ok": False, "error": "该询问已是 %s，不能重复回应" % row["state"]}
    now = now_dt or datetime.now(TZ)
    new_state = STATE_CONFIRMED if action == "confirm" else STATE_IGNORED
    conn.execute(
        "UPDATE ask_prompts SET state=?, answered_at=? WHERE prompt_id=?",
        (new_state, now.isoformat(timespec="milliseconds"), prompt_id))

    if action == "ignore":
        # 写显式偏好 → 第12周冷却机制自动生效（不重复造一套）
        cols = {r[1] for r in conn.execute("PRAGMA table_info(user_preferences)")}
        if "pref_id" in cols:
            conn.execute(
                "UPDATE user_preferences SET revoked_at=? WHERE device_id=? "
                "AND event_type='ask_prompt' AND revoked_at IS NULL",
                (now.isoformat(timespec="milliseconds"), row["device_id"]))
            conn.execute(
                "INSERT INTO user_preferences(pref_id,device_id,event_type,action,"
                "cooldown_s,expires_at,rule_version,created_at,revoked_at) "
                "VALUES(?,?,?,?,?,?,?,?,NULL)",
                ("pref-ask-%s" % now.strftime("%Y%m%d%H%M%S%f"), row["device_id"],
                 "ask_prompt", "ignore", COOLDOWN_S,
                 (now + timedelta(seconds=COOLDOWN_S)).isoformat(timespec="milliseconds"),
                 ASK_RULE_VERSION, now.isoformat(timespec="milliseconds")),
            )
    conn.commit()
    return {"ok": True, "prompt_id": prompt_id, "state": new_state,
            "note": "忽略会进入 %ds 冷却，同类事件不再弹" % COOLDOWN_S if action == "ignore"
                    else "确认后可复用 /api/command 发起新采集（新 request_id）"}


def sweep_prompts(conn, now_dt=None) -> int:
    """过期扫描：只改 PENDING/QUEUED，不动人的回答。"""
    now = now_dt or datetime.now(TZ)
    cur = conn.execute(
        "UPDATE ask_prompts SET state=? WHERE state IN (?,?) AND expires_at < ?",
        (STATE_EXPIRED, STATE_PENDING, STATE_QUEUED, now.isoformat(timespec="milliseconds")))
    conn.commit()
    return cur.rowcount


def list_prompts(conn, device_id=None, limit=50) -> list:
    sql = "SELECT * FROM ask_prompts"
    args = []
    if device_id:
        sql += " WHERE device_id=?"
        args.append(device_id)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    return [dict(r) for r in conn.execute(sql, args).fetchall()]
