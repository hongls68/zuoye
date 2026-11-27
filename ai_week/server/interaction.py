#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
interaction.py —— 第 7 / 10 / 11 / 12 周的服务端逻辑

按课程标准的「关键技术与接口要求」逐项落地：
  原始观测   device_id / source / record_id / 采集时间 / 时间质量 / received_at /
             单位 / 采集状态 / 载荷；source 标 live|replay|synthetic
  模型结果   任务类型 / 标签 / score / score_type / 模型版本 / 对应输入 / 推理状态
  交互上下文 任务编号 / 当前步骤 / 相关观测 / 更新时间+有效期 / 等待确认项 /
             有限偏好 / 规则版本
  反馈动作   目标通道 / 消息动作 / 优先级 / 触发依据 / 重复抑制 / 取消方式
  测试记录   用例 / 版本 / 输入 / 预期 / 实际 / 成功失败 / 运行位置 / 证据路径 / 个人修改

设计铁律（沿用前五周，违反过就出过事故）：
  1. 判定时间一律用服务钟；板端时间只作参考、原样带出，绝不参与新鲜度计算。
  2. 补传帧（source=backlog / capture_ts 在过去）按原观测时刻解释，
     但"新鲜度"用服务端收到时刻算 —— 否则十几分钟前攒的帧会被当成刚拍的。
  3. 状态分层：观测 / 派生 / 决策三层各自独立，不让一层替另一层作证。
  4. 反馈只改显式规则/偏好，**不宣称在线学习**；旧版本归档不删除，可回退。
  5. 建表/补列幂等；旧库一查不能报 no such column。
  6. 不在持锁状态下做文件 IO（见 selftest_purge_lock.py 的教训）。

本模块不直接处理 HTTP，只操作传入的 sqlite3.Connection；
路由挂在 server.py，这样 self-test 可以脱离 HTTP 直接测逻辑。
"""
import json
import math
import os
import sqlite3
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))

# ---------- 第 10 周：来源与时间 ----------
# 课程要求 source 必须标 live / replay / synthetic。
# 我们工程里：真实板子 = live；断网补传帧 = live（真拍的，只是晚到）；
# selftest 注入 = synthetic；明确标注的回放 = replay。绝不把 synthetic 冒充 live。
SOURCE_LIVE = "live"
SOURCE_REPLAY = "replay"
SOURCE_SYNTHETIC = "synthetic"
SOURCES = (SOURCE_LIVE, SOURCE_REPLAY, SOURCE_SYNTHETIC)

# 四态（课程「未尝试 / 无有效解或超时或错误 / 成功 / 陈旧」）
ST_NOT_ATTEMPTED = "NOT_ATTEMPTED"
ST_FAILED = "FAILED"
ST_SUCCESS = "SUCCESS"
ST_STALE = "STALE"
STATES = (ST_NOT_ATTEMPTED, ST_FAILED, ST_SUCCESS, ST_STALE)

# 新鲜窗口（秒）：超过就 STALE，不是 FAILED —— 采到过，只是旧了。
FRESH_WINDOW_S = {
    "inertial": 300,     # 加速度：5 分钟
    "camera": 1800,      # 图像：30 分钟
    "network": 120,      # 网络心跳：2 分钟
    "location": 600,     # 定位：10 分钟（本板无硬件，恒 NOT_AVAILABLE）
}
FRESH_SOURCE = "server"   # 年龄一律用服务钟算

# ---------- 第 7 周：画面可用性 ----------
# 亮度均值/标准差阈值。★ 这些是显式常量，来自"先量分布再定阈值"的原则；
# 没有真实样张前就写死是猜，所以这里给的是保守边界 + 明确标注需实测校准。
LUMA_DARK = 12.0         # 均值低于它 → 几乎全黑（镜头盖着/严重欠曝）
LUMA_BRIGHT = 245.0      # 高于它 → 过曝白屏
LUMA_STD_FLAT = 4.0      # 标准差低于它 → 画面几乎无纹理（遮住/纯色墙）
USABILITY_CALIB_NOTE = "阈值待真实样张校准；当前为保守边界，不是实测结论"

# ---------- 第 11 周：规则版本 ----------
DEFAULT_RULE_VERSION = "rule-v1"
CONTEXT_MAX_AGE_S = 900  # 上下文里"相关观测"的最大有效期

# ---------- 第 12 周：反馈动作与偏好 ----------
FEEDBACK_ACTIONS = ("confirm", "correct", "ignore", "later", "reset")
DEFAULT_COOLDOWN_S = 1800   # 忽略后的冷却
DEFAULT_SNOOZE_S = 300      # 稍后提醒的延后
CHANNEL_WEB = "web"
PRIORITY_NORMAL = "normal"
PRIORITY_HIGH = "high"


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def parse_iso(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt
    except (ValueError, TypeError):
        return None


def age_s(ts, now=None):
    """用服务钟算年龄。返回 None 表示没有可用时刻（不编 0）。"""
    t = parse_iso(ts)
    if t is None:
        return None
    ref = now or datetime.now(TZ)
    return max(0.0, (ref - t).total_seconds())


# ============================================================
# 建表与迁移（幂等）
# ============================================================

def init_tables(conn: sqlite3.Connection) -> None:
    """所有新表 + frames 补列。旧库反复调用不会重复加列。

    ★ 前提：frames 表由 server.init_db() 先建好，本模块只补列。
      刻意不在这里 CREATE frames —— 那会建出一个缺字段的残表，
      真机上 server 的 CREATE IF NOT EXISTS 就不会再补齐。自测也必须走 server.init_db。
    """
    # --- 第7周：帧的画面可用性（与"采集成功"分开）---
    cols = {r[1] for r in conn.execute("PRAGMA table_info(frames)")}
    for col, decl in (
        ("luma_mean", "REAL"),        # 灰度均值
        ("luma_std", "REAL"),         # 灰度标准差（纹理多少）
        ("usability", "TEXT"),        # clear / blocked / dark / overexposed / unknown
        ("usability_reason", "TEXT"),
        ("source_kind", "TEXT"),      # live / replay / synthetic（课程要求）
        ("assessed_at", "TEXT"),      # 服务钟：评估时刻
    ):
        if col not in cols:
            conn.execute(f"ALTER TABLE frames ADD COLUMN {col} {decl}")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_frames_usability ON frames(usability)"
    )

    # --- 第11周：规则版本（只加新版本，不覆盖旧行）---
    conn.execute(
        """CREATE TABLE IF NOT EXISTS context_rules(
            rule_version  TEXT PRIMARY KEY,
            source_type   TEXT NOT NULL,
            condition_json TEXT NOT NULL,
            valid_window_s INTEGER NOT NULL,
            conclusion    TEXT NOT NULL,
            enabled       INTEGER NOT NULL DEFAULT 1,
            created_at    TEXT NOT NULL
        )"""
    )

    # --- 第12周：提醒事件（去重指纹 + 抑制原因）---
    conn.execute(
        """CREATE TABLE IF NOT EXISTS reminder_events(
            event_id      TEXT PRIMARY KEY,
            device_id     TEXT NOT NULL,
            event_type    TEXT NOT NULL,
            fingerprint   TEXT NOT NULL,
            channel       TEXT NOT NULL,
            message       TEXT NOT NULL,
            priority      TEXT NOT NULL,
            trigger_basis TEXT NOT NULL,      -- 触发依据：哪条观测/哪条规则
            state         TEXT NOT NULL,      -- FIRED / SUPPRESSED
            suppressed_by TEXT,               -- dedup / preference / expired
            rule_version  TEXT,
            created_at    TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reminder_fp "
        "ON reminder_events(fingerprint, created_at DESC)"
    )

    # --- 第12周：显式偏好（不删旧行，revoked_at 标记回退）---
    conn.execute(
        """CREATE TABLE IF NOT EXISTS user_preferences(
            pref_id       TEXT PRIMARY KEY,
            device_id     TEXT NOT NULL,
            event_type    TEXT NOT NULL,
            action        TEXT NOT NULL,      -- ignore / later / confirm / correct
            cooldown_s    INTEGER,
            expires_at    TEXT,
            rule_version  TEXT NOT NULL,
            created_at    TEXT NOT NULL,
            revoked_at    TEXT
        )"""
    )

    # --- 第12周：反馈日志（配置变化与回退记录的可审计来源）---
    conn.execute(
        """CREATE TABLE IF NOT EXISTS feedback_log(
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id             TEXT NOT NULL,
            event_type            TEXT NOT NULL,
            action                TEXT NOT NULL,
            reason                TEXT,
            rule_version_before   TEXT NOT NULL,
            rule_version_after    TEXT NOT NULL,
            created_at            TEXT NOT NULL
        )"""
    )

    # --- 第11周：交互上下文快照（三层对照 + 等待确认项）---
    conn.execute(
        """CREATE TABLE IF NOT EXISTS context_snapshots(
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            device_id      TEXT NOT NULL,
            task_id        TEXT NOT NULL,
            step           TEXT NOT NULL,
            observations   TEXT NOT NULL,     -- JSON：原始观测层
            derived        TEXT NOT NULL,     -- JSON：派生状态层
            decision       TEXT NOT NULL,     -- JSON：交互决策层
            pending_items  TEXT NOT NULL,     -- JSON：等待确认项
            rule_version   TEXT NOT NULL,
            created_at     TEXT NOT NULL,
            valid_until    TEXT NOT NULL
        )"""
    )

    # 默认规则只有在库里一条都没有时才插 —— 幂等，且允许用户改后再也不被覆盖。
    n = conn.execute("SELECT COUNT(*) FROM context_rules").fetchone()[0]
    if n == 0:
        conn.execute(
            "INSERT INTO context_rules(rule_version, source_type, condition_json, "
            "valid_window_s, conclusion, enabled, created_at) VALUES(?,?,?,?,?,?,?)",
            (DEFAULT_RULE_VERSION, "all",
             json.dumps({"stale_s_mapping": FRESH_WINDOW_S}, ensure_ascii=False),
             CONTEXT_MAX_AGE_S,
             "按来源与新鲜度判四态；无证据不推断；陈旧不包装成当前",
             1, now_iso()),
        )
    conn.commit()


# ============================================================
# 第 7 周：画面可用性（采集成功 ≠ 画面可用）
# ============================================================

def assess_jpeg(path: str) -> dict:
    """用 PIL 算灰度均值/标准差。★ 读文件不在这里持锁（调用方保证）。"""
    try:
        from PIL import Image, ImageStat
        with Image.open(path) as im:
            gray = im.convert("L")
            st = ImageStat.Stat(gray)
            mean = float(st.mean[0])
            std = float(st.stddev[0])
    except Exception as e:  # noqa: BLE001
        return {"usability": "unknown",
                "reason": "无法解码图像：%s" % type(e).__name__,
                "luma_mean": None, "luma_std": None}

    if mean < LUMA_DARK:
        verdict, reason = "dark", "灰度均值 %.1f < %.1f：画面几乎全黑（可能镜头遮挡/欠曝）" % (mean, LUMA_DARK)
    elif mean > LUMA_BRIGHT:
        verdict, reason = "overexposed", "灰度均值 %.1f > %.1f：画面过曝" % (mean, LUMA_BRIGHT)
    elif std < LUMA_STD_FLAT:
        verdict, reason = "blocked", "灰度标准差 %.1f < %.1f：画面无纹理（疑似遮挡/纯色）" % (std, LUMA_STD_FLAT)
    else:
        verdict, reason = "clear", "亮度与纹理在可判定范围内"
    return {"usability": verdict, "reason": reason,
            "luma_mean": round(mean, 2), "luma_std": round(std, 2)}


def frame_usability_out(row) -> dict:
    """把 frames 一行整理成网页/工具能用的形状。"""
    d = dict(row)
    return {
        "id": d.get("id"),
        "device_id": d.get("device_id"),
        "ts_server": d.get("ts_server"),
        "capture_ts": d.get("capture_ts"),
        "source": d.get("source"),
        "source_kind": d.get("source_kind") or ("live" if d.get("source") == "backlog" else "live"),
        "usability": d.get("usability") or "unknown",
        "reason": d.get("usability_reason") or (
            "原图已清理或尚未评估，无法判定画面可用性" if not d.get("usability") else ""),
        "luma_mean": d.get("luma_mean"),
        "luma_std": d.get("luma_std"),
        "assessed_at": d.get("assessed_at"),
        "calib_note": USABILITY_CALIB_NOTE,
    }


def list_frame_quality(conn, device_id=None, limit=50) -> list:
    limit = max(1, min(int(limit or 50), 200))
    if device_id:
        rows = conn.execute(
            "SELECT id,device_id,ts_server,capture_ts,source,source_kind,"
            "usability,usability_reason,luma_mean,luma_std,assessed_at "
            "FROM frames WHERE device_id=? ORDER BY id DESC LIMIT ?",
            (device_id, limit)).fetchall()
    else:
        rows = conn.execute(
            "SELECT id,device_id,ts_server,capture_ts,source,source_kind,"
            "usability,usability_reason,luma_mean,luma_std,assessed_at "
            "FROM frames ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [frame_usability_out(r) for r in rows]


# ============================================================
# 第 10 周：多源状态（四态 + 数据年龄 + 原始观测引用）
# ============================================================

def _latest_inertial(conn, device_id):
    return conn.execute(
        "SELECT id, ts_server, ts_device FROM readings WHERE device_id=? "
        "ORDER BY id DESC LIMIT 1", (device_id,)).fetchone()


def _latest_camera(conn, device_id):
    return conn.execute(
        "SELECT id, ts_server, capture_ts, source FROM frames WHERE device_id=? "
        "ORDER BY id DESC LIMIT 1", (device_id,)).fetchone()


def _latest_network(conn, device_id):
    # 用 devices 表的心跳；没有独立表时以最近任意观测作为"网络活跃"证据。
    row = conn.execute(
        "SELECT id, ts_server FROM readings WHERE device_id=? ORDER BY id DESC LIMIT 1",
        (device_id,)).fetchone()
    return row


def _state_from_row(row, window_s, now, observed_key, source_kind=SOURCE_LIVE):
    if row is None:
        return {"state": ST_NOT_ATTEMPTED, "age_s": None, "observed_at": None,
                "received_at": None, "raw_ref": None, "source_kind": source_kind,
                "note": "本轮没有采集动作记录（未尝试，不等于失败）"}
    received = row["ts_server"]
    age = age_s(received, now)
    observed = row[observed_key] if observed_key in row.keys() else None
    stale = age is not None and age > window_s
    return {
        "state": ST_STALE if stale else ST_SUCCESS,
        "age_s": round(age, 1) if age is not None else None,
        "observed_at": observed,           # 板钟：只存不判定
        "received_at": received,           # 服务钟：判定用它
        "raw_ref": "%s#%s" % ("row", row["id"]),
        "source_kind": source_kind,
        "note": ("超过 %ds 新鲜窗口；上次成功是 %.0f 秒前，不是当前状态"
                 % (window_s, age)) if stale else "新鲜窗口内",
    }


def source_states(conn, device_id=None, now_dt=None) -> dict:
    """课程第 10 周核心：按来源独立出四态 + 年龄。

    ★ 不要求各源同时采样；★ 年龄用服务钟；★ 无定位硬件写不可用，不写故障。
    """
    now = now_dt or datetime.now(TZ)
    out = {
        "device_id": device_id,
        "as_of": now.isoformat(timespec="milliseconds"),
        "clock_for_age": FRESH_SOURCE,
        "sources": {},
    }
    if not device_id:
        out["note"] = "未指定设备：只返回来源定义，不编造状态"
        for name, win in FRESH_WINDOW_S.items():
            out["sources"][name] = {
                "state": ST_NOT_ATTEMPTED, "age_s": None,
                "fresh_window_s": win,
                "note": "未指定设备，无法判断",
            }
        return out

    i = _latest_inertial(conn, device_id)
    c = _latest_camera(conn, device_id)
    n = _latest_network(conn, device_id)
    out["sources"]["inertial"] = _state_from_row(
        i, FRESH_WINDOW_S["inertial"], now, "ts_device")
    out["sources"]["camera"] = _state_from_row(
        c, FRESH_WINDOW_S["camera"], now, "capture_ts")
    out["sources"]["network"] = _state_from_row(
        n, FRESH_WINDOW_S["network"], now, "ts_server")

    # 定位：本板无 GNSS。写"不可用"，不写"失败"，不编坐标。
    out["sources"]["location"] = {
        "state": "NOT_AVAILABLE",
        "age_s": None, "observed_at": None, "received_at": None, "raw_ref": None,
        "source_kind": None,
        "note": "本板无定位模块，非采集失败；不提供坐标字段，也不写定位失败",
    }
    for name, s in out["sources"].items():
        s["fresh_window_s"] = FRESH_WINDOW_S.get(name)
    return out


# ============================================================
# 第 11 周：多源上下文（三层 + 追问 + 规则版本）
# ============================================================

def active_rule_version(conn) -> str:
    row = conn.execute(
        "SELECT rule_version FROM context_rules WHERE enabled=1 "
        "ORDER BY created_at DESC LIMIT 1").fetchone()
    return row[0] if row else DEFAULT_RULE_VERSION


def build_context(conn, device_id=None, task_id=None, now_dt=None) -> dict:
    """三层显式分离：原始观测 / 派生状态 / 交互决策。

    每层都能单独拿出来看；追问由代码列举候选，不让模型自由发挥。
    """
    now = now_dt or datetime.now(TZ)
    states = source_states(conn, device_id, now)
    rv = active_rule_version(conn)

    observations = []
    derived = []
    decision = {"task_id": task_id or "ctx-%s" % now.strftime("%Y%m%d%H%M%S"),
                "step": "collected_evidence",
                "rule_version": rv,
                "created_at": now.isoformat(timespec="milliseconds"),
                "valid_until": (now + timedelta(seconds=CONTEXT_MAX_AGE_S)).isoformat(timespec="milliseconds")}
    pending = []

    for name, s in states["sources"].items():
        observations.append({
            "source": name, "source_kind": s.get("source_kind"),
            "observed_at": s.get("observed_at"),
            "received_at": s.get("received_at"),
            "quality": "unknown",   # 时间质量：无可靠设备钟时保留相对时间
            "state_raw": s.get("state"),
            "raw_ref": s.get("raw_ref"),
            "unit": "g" if name == "inertial" else None,
        })
        derived.append({
            "source": name, "state": s.get("state"),
            "age_s": s.get("age_s"), "fresh_window_s": s.get("fresh_window_s"),
            "rule_version": rv, "note": s.get("note"),
        })
        if s.get("state") in (ST_STALE, ST_NOT_ATTEMPTED, ST_FAILED):
            pending.append({
                "source": name, "question": "需要我现在采集一次 %s 数据吗？" % name,
                "reason": s.get("note"),
            })

    decision["allowed_phrases"] = [
        "按规则 %s：%s 判定为 %s" % (rv, d["source"], d["state"]) for d in derived
    ]
    decision["forbidden_phrases"] = [
        "把模型分数写成现实正确率",
        "把场景类别转成精确位置或人身安全判断",
        "把陈旧观测包装成当前状态",
        "无证据时补造位置或坐标",
    ]
    decision["answer_state"] = "WAITING_CONFIRMATION" if pending else "READY"

    # 存快照：三层对照可回溯（测试记录要求"证据路径"）
    conn.execute(
        "INSERT INTO context_snapshots(device_id, task_id, step, observations, "
        "derived, decision, pending_items, rule_version, created_at, valid_until) "
        "VALUES(?,?,?,?,?,?,?,?,?,?)",
        (device_id, decision["task_id"], decision["step"],
         json.dumps(observations, ensure_ascii=False),
         json.dumps(derived, ensure_ascii=False),
         json.dumps(decision, ensure_ascii=False),
         json.dumps(pending, ensure_ascii=False), rv,
         decision["created_at"], decision["valid_until"]),
    )
    conn.commit()

    return {
        "device_id": device_id, "rule_version": rv,
        "as_of": states["as_of"],
        "layers": {
            "observation": observations,
            "derived": derived,
            "decision": decision,
        },
        "pending_items": pending,
        "snapshot_task_id": decision["task_id"],
        "note": "三层各自独立：观测不解释含义，派生不带事实断言，决策不越界",
    }


# ============================================================
# 第 12 周：用户纠错影响提醒（去重 + 冷却 + 回退）
# ============================================================

def _fp(event_type, source_id, window_bucket):
    """去重指纹：同一事件在同一时间窗桶内只提醒一次。"""
    return "%s|%s|%s" % (event_type, source_id or "-", window_bucket)


def _active_pref(conn, device_id, event_type, now_dt):
    row = conn.execute(
        "SELECT * FROM user_preferences WHERE device_id=? AND event_type=? "
        "AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 1",
        (device_id, event_type)).fetchone()
    if not row:
        return None
    exp = parse_iso(row["expires_at"])
    if exp and exp <= now_dt:
        return None
    return row


def fire_reminder(conn, device_id, event_type, source_id=None, message=None,
                   priority=PRIORITY_NORMAL, trigger_basis="", now_dt=None,
                   dedup_window_s=300, event_id=None) -> dict:
    """发提醒前过三重守卫：去重 / 偏好 / 有效期。拦截也要留痕。"""
    now = now_dt or datetime.now(TZ)
    rv = active_rule_version(conn)
    bucket = int(now.timestamp()) // max(1, dedup_window_s)
    fingerprint = _fp(event_type, source_id, bucket)
    # ★ event_id 必须带随机后缀，且绝不能用 INSERT OR REPLACE：
    #   reminder_events 是审计日志，"被抑制过"是既成事实。
    #   2026-11-27 自测里踩到：同一 now_dt 的两次调用生成同一个 eid，
    #   OR REPLACE 把 SUPPRESSED 覆盖成 FIRED —— 抑制痕迹凭空消失，
    #   前后对照统计变成假数据。这和第3周"回应不能被取消"是同一条规矩。
    eid = event_id or ("rem-%s-%s" % (now.strftime("%Y%m%d%H%M%S%f"),
                                      os.urandom(2).hex()))
    msg = message or ("%s：请确认" % event_type)

    pref = _active_pref(conn, device_id, event_type, now)
    if pref and pref["action"] in ("ignore", "later"):
        _record_reminder(conn, eid, device_id, event_type, fingerprint, msg,
                         priority, trigger_basis, "SUPPRESSED", "preference", rv, now)
        return {"state": "SUPPRESSED", "suppressed_by": "preference",
                "event_id": eid, "fingerprint": fingerprint,
                "note": "用户已设置 %s，冷却到 %s" % (pref["action"], pref["expires_at"])}

    # 去重窗口：同 fingerprint 已 FIRED 过就不再发（查全历史，不查单一窗口）
    dup = conn.execute(
        "SELECT event_id FROM reminder_events WHERE fingerprint=? AND state='FIRED' "
        "ORDER BY created_at DESC LIMIT 1", (fingerprint,)).fetchone()
    if dup:
        _record_reminder(conn, eid, device_id, event_type, fingerprint, msg,
                         priority, trigger_basis, "SUPPRESSED", "dedup", rv, now)
        return {"state": "SUPPRESSED", "suppressed_by": "dedup",
                "event_id": eid, "fingerprint": fingerprint,
                "note": "同一事件在本时间窗已提醒过（%s）" % dup[0]}

    _record_reminder(conn, eid, device_id, event_type, fingerprint, msg,
                     priority, trigger_basis, "FIRED", None, rv, now)
    return {"state": "FIRED", "event_id": eid, "fingerprint": fingerprint,
            "channel": CHANNEL_WEB, "rule_version": rv}


def _record_reminder(conn, eid, dev, etype, fp, msg, prio, basis,
                     state, suppressed_by, rv, now):
    conn.execute(
        "INSERT INTO reminder_events(event_id,device_id,event_type,"
        "fingerprint,channel,message,priority,trigger_basis,state,suppressed_by,"
        "rule_version,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (eid, dev, etype, fp, CHANNEL_WEB, msg, prio, basis, state,
         suppressed_by, rv, now.isoformat(timespec="milliseconds")),
    )
    conn.commit()


def apply_feedback(conn, device_id, event_type, action, reason=None, now_dt=None) -> dict:
    """五种反馈 → 显式规则变更。★ 保存反馈 ≠ 在线学习。"""
    if action not in FEEDBACK_ACTIONS:
        raise ValueError("未知反馈动作：%r（可用：%s）" % (action, ", ".join(FEEDBACK_ACTIONS)))
    now = now_dt or datetime.now(TZ)
    rv_before = active_rule_version(conn)
    # 版本号：时间戳 + 4 位随机，保证每次变更都不同且可追溯
    rv_after = "rule-%s-%04x" % (now.strftime("%Y%m%d%H%M%S%f"),
                                 abs(hash((device_id, event_type, action))) % 0x10000)

    if action == "reset":
        n = conn.execute(
            "UPDATE user_preferences SET revoked_at=? WHERE device_id=? "
            "AND event_type=? AND revoked_at IS NULL",
            (now.isoformat(timespec="milliseconds"), device_id, event_type)).rowcount
    else:
        # 先撤销同类旧偏好（不删行，保留历史）
        conn.execute(
            "UPDATE user_preferences SET revoked_at=? WHERE device_id=? "
            "AND event_type=? AND revoked_at IS NULL",
            (now.isoformat(timespec="milliseconds"), device_id, event_type))
        cooldown = DEFAULT_COOLDOWN_S if action == "ignore" else (
            DEFAULT_SNOOZE_S if action == "later" else None)
        exp = (now + timedelta(seconds=cooldown)).isoformat(timespec="milliseconds") if cooldown else None
        conn.execute(
            "INSERT INTO user_preferences(pref_id,device_id,event_type,action,"
            "cooldown_s,expires_at,rule_version,created_at,revoked_at) "
            "VALUES(?,?,?,?,?,?,?,?,NULL)",
            ("pref-%s" % now.strftime("%Y%m%d%H%M%S%f"), device_id, event_type,
             action, cooldown, exp, rv_after, now.isoformat(timespec="milliseconds")),
        )

    conn.execute(
        "INSERT INTO feedback_log(device_id,event_type,action,reason,"
        "rule_version_before,rule_version_after,created_at) VALUES(?,?,?,?,?,?,?)",
        (device_id, event_type, action, reason, rv_before, rv_after,
         now.isoformat(timespec="milliseconds")),
    )
    conn.commit()
    return {"ok": True, "action": action, "event_type": event_type,
            "rule_version_before": rv_before, "rule_version_after": rv_after,
            "revoked_count": n if action == "reset" else 1,
            "note": "仅修改显式规则/偏好，未做任何在线学习或模型训练"}


def list_preferences(conn, device_id=None, include_revoked=False) -> list:
    sql = ("SELECT pref_id,device_id,event_type,action,cooldown_s,expires_at,"
           "rule_version,created_at,revoked_at FROM user_preferences")
    cond, args = [], []
    if device_id:
        cond.append("device_id=?")
        args.append(device_id)
    if not include_revoked:
        cond.append("revoked_at IS NULL")
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY created_at DESC"
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def preference_history(conn, device_id=None, limit=100) -> list:
    sql = ("SELECT device_id,event_type,action,reason,rule_version_before,"
           "rule_version_after,created_at FROM feedback_log")
    args = []
    if device_id:
        sql += " WHERE device_id=?"
        args.append(device_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 500)))
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def reminder_stats(conn, device_id=None, event_type=None) -> dict:
    """前后对照：发出多少、抑制多少、按原因分。"""
    cond, args = [], []
    if device_id:
        cond.append("device_id=?")
        args.append(device_id)
    if event_type:
        cond.append("event_type=?")
        args.append(event_type)
    where = (" WHERE " + " AND ".join(cond)) if cond else ""
    rows = conn.execute(
        "SELECT state, suppressed_by, COUNT(*) c FROM reminder_events" + where +
        " GROUP BY state, suppressed_by", args).fetchall()
    out = {"fired": 0, "suppressed": 0, "by_reason": {}}
    for r in rows:
        if r["state"] == "FIRED":
            out["fired"] += r["c"]
        else:
            out["suppressed"] += r["c"]
            out["by_reason"][r["suppressed_by"] or "unknown"] = r["c"]
    return out
