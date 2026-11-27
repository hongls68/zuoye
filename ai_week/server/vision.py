#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
vision.py —— 第 8 周：把视觉推理结果变成可理解反馈

接的是本机 Ollama 的真实 vision 模型，不是占位、不是静态标签。
课程要求（课程标准「模型结果」字段）：
  任务类型 / 标签或数值 / score / score_type / 模型版本 / 对应输入 / 推理状态
  未知字段可空，**不编造置信度**。

★ 三条硬规矩：
  1. score 是模型自报的置信度（score_type="model_confidence"），
     **不是现实正确率**。任何把它说成"有 XX% 概率"的话都要被 guard 拦。
  2. 场景类别不推导精确位置或人身安全判断 —— 保底任务只有画面可用性/遮挡。
  3. 模型输出必须能结构化解析；解析不出来 → UNKNOWN/LOW_CONFIDENCE，
     不拿一段自由文本当"模型说了 XX"。

输入图像来自 frames 表：可以是真实帧（原图还在），
也可以是 self-test 注入的 synthetic 帧（source_kind=synthetic，如实标注）。
"""
import base64
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

TZ = timezone(timedelta(hours=8))

OLLAMA_URL = os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434"
OLLAMA_MODEL = os.environ.get("VISION_MODEL") or "smtek/Qwen3.8-27B:Q2_K_XL-12gb"
# 27B 在这台机器（12GB 显存、已被占用 2.5GB）上默认 num_ctx 会 OOM。
# 2048 + num_gpu=20 实测能加载。这两个值是有依据的，不是拍脑袋。
OLLAMA_OPTIONS = {"num_ctx": 2048, "num_gpu": 20}
OLLAMA_TIMEOUT = int(os.environ.get("VISION_TIMEOUT") or 120)

TASK_TYPE = "image_usability"
LABELS = ("clear", "blocked", "dark", "overexposed", "unknown")
SCORE_TYPE = "model_confidence"      # 不是 probability / accuracy
ACCEPT_THRESHOLD = 0.60              # 低于它 → LOW_CONFIDENCE（显式常量）
VISION_RULE_VERSION = "vision-v1"

# 推理状态
INFER_OK = "OK"
INFER_LOW = "LOW_CONFIDENCE"
INFER_UNKNOWN = "UNKNOWN"
INFER_ERROR = "ERROR"


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def init_tables(conn: sqlite3.Connection) -> None:
    """vision_results：输入—结果—反馈三者对应；模型版本与分数语义跟着存。"""
    conn.execute(
        """CREATE TABLE IF NOT EXISTS vision_results(
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            frame_id      INTEGER NOT NULL,
            device_id     TEXT,
            task_type     TEXT NOT NULL,
            label         TEXT NOT NULL,
            score         REAL,
            score_type    TEXT NOT NULL,
            model_version TEXT NOT NULL,
            model_raw     TEXT,             -- 模型原话，原样留证
            input_sha256  TEXT,             -- 对应输入（帧的哈希）
            input_kind    TEXT,             -- live / replay / synthetic
            infer_state   TEXT NOT NULL,    -- OK / LOW_CONFIDENCE / UNKNOWN / ERROR
            user_text     TEXT,             -- 给用户看的话术（已过 guard）
            feedback_state TEXT NOT NULL DEFAULT 'PENDING',
            corrected_label TEXT,           -- 人工纠正，不覆盖 label
            created_at    TEXT NOT NULL
        )"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_vision_frame ON vision_results(frame_id)"
    )
    conn.commit()


# ---------- 调用真实模型 ----------

def _http_json(url, payload, timeout):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


SYSTEM_PROMPT = (
    "你是画面可用性检查器。只看画面是否清晰可用，不判断画面里有什么物体或人。\n"
    "严格输出一个 JSON 对象，不要任何其它文字：\n"
    '{"label":"clear|blocked|dark|overexposed|unknown","score":0.0~1.0,"reason":"短句"}\n'
    "label 含义：clear=画面清晰有纹理；blocked=被遮挡或几乎纯色；"
    "dark=几乎全黑；overexposed=几乎全白。\n"
    "score 是你自己的把握程度，不是现实正确率。看不清就输出 unknown 并给低分。\n"
    "禁止描述画面内容、位置或人物；禁止推断危险。"
)


def _extract_json(text: str):
    """从模型输出里抠出第一个完整 JSON 对象。解析失败返回 None，不猜。"""
    if not text:
        return None
    raw = text.strip()
    # 有些模型会套 ```json ... ```
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.S)
    if m:
        raw = m.group(1)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # 退一步：找首尾大括号
    i, j = raw.find("{"), raw.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(raw[i:j + 1])
        except json.JSONDecodeError:
            return None
    return None


def _guard_text(label, score, infer_state, model_version) -> str:
    """出口守卫：把模型结果翻译成不会越界的人话。"""
    if infer_state == INFER_ERROR:
        return "模型调用失败，本次没有推理结果（不是画面有问题）"
    if infer_state in (INFER_UNKNOWN, INFER_LOW):
        return ("模型（%s）无法确认画面可用性：返回的标签是 %s、分数 %.2f（模型自己的把握，"
                "不是现实正确率）。请重拍或人工确认。" % (model_version, label, score or 0))
    mapping = {
        "clear": "画面清晰可用",
        "blocked": "画面可能不清晰（疑似遮挡或无纹理）",
        "dark": "画面可能太暗（疑似镜头遮挡或欠曝）",
        "overexposed": "画面可能过曝",
    }
    base = mapping.get(label, "模型给出未知判断")
    # ★ 不写任何百分比。哪怕是在"否定"句里写"不代表有 85% 的可能"，
    #   这句话本身也已经把模型分数翻译成了现实概率 —— 课程当堂验证明确禁止。
    #   只说"分数是模型自报、未校准"，不给它任何现实世界的数字解释。
    return ("模型（%s）判断：%s。分数 %.2f 是模型自报的把握值，未经校准，"
            "不表示现实中的任何概率或正确率；"
            "本系统只判断画面可用性，不识别画面内容、不推断位置或人身安全。"
            % (model_version, base, score or 0))


def infer_frame(conn: sqlite3.Connection, frame_id: int, *,
                image_bytes=None, model=OLLAMA_MODEL, timeout=OLLAMA_TIMEOUT,
                simulated=None) -> dict:
    """对一帧做真实视觉推理并入库。

    simulated 只用于自测（传模型返回的 JSON dict），**不写进生产结果**：
    调用方必须用隔离库跑自测，避免 synthetic 混进真实库。
    """
    row = conn.execute(
        "SELECT id,device_id,filename,sha256,source_kind,usability "
        "FROM frames WHERE id=?", (frame_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "帧 %s 不存在" % frame_id}
    d = dict(row)
    input_kind = d.get("source_kind") or "live"

    model_raw = None
    if simulated is None:
        # 原图可能已被配额清理 —— 这时不能推理，更不能拿元数据假装推理过。
        path = os.path.join(os.environ.get("SNAP_DIR", ""), d["filename"] or "")
        if not d["filename"] or not os.path.exists(path):
            return {"ok": False, "error": "原图已清理或不存在，无法推理；不拿元数据冒充输入"}
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        payload = {
            "model": model,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": "检查这张画面的可用性。",
                          "images": [b64]}],
            "stream": False, "think": False, "options": OLLAMA_OPTIONS,
        }
        try:
            res = _http_json(OLLAMA_URL + "/api/chat", payload, timeout)
        except Exception as e:  # noqa: BLE001
            conn.execute(
                "INSERT INTO vision_results(frame_id,device_id,task_type,label,score,"
                "score_type,model_version,model_raw,input_sha256,input_kind,infer_state,"
                "user_text,feedback_state,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (frame_id, d["device_id"], TASK_TYPE, "unknown", None, SCORE_TYPE,
                 model, "ERROR: %s" % type(e).__name__, d["sha256"], input_kind,
                 INFER_ERROR, _guard_text("unknown", None, INFER_ERROR, model),
                 "PENDING", now_iso()),
            )
            conn.commit()
            return {"ok": False, "error": "模型调用失败：%s" % e}
        model_raw = (res.get("message") or {}).get("content") or ""
        parsed = _extract_json(model_raw)
    else:
        parsed = simulated
        model_raw = json.dumps(simulated, ensure_ascii=False)

    label = str((parsed or {}).get("label", "unknown")).lower().strip()
    if label not in LABELS:
        label = "unknown"
    raw_score = (parsed or {}).get("score")
    try:
        score = float(raw_score) if raw_score is not None else None
        if score is not None and not (0.0 <= score <= 1.0):
            score = None
    except (TypeError, ValueError):
        score = None

    if parsed is None or label == "unknown" or score is None:
        infer_state = INFER_UNKNOWN
    elif score < ACCEPT_THRESHOLD:
        infer_state = INFER_LOW
    else:
        infer_state = INFER_OK

    text = _guard_text(label, score, infer_state, model)
    cur = conn.execute(
        "INSERT INTO vision_results(frame_id,device_id,task_type,label,score,"
        "score_type,model_version,model_raw,input_sha256,input_kind,infer_state,"
        "user_text,feedback_state,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (frame_id, d["device_id"], TASK_TYPE, label, score, SCORE_TYPE,
         model, model_raw, d["sha256"], input_kind, infer_state, text,
         "PENDING", now_iso()),
    )
    conn.commit()
    return {"ok": True, "result_id": cur.lastrowid,
            "label": label, "score": score, "score_type": SCORE_TYPE,
            "model_version": model, "infer_state": infer_state,
            "input_sha256": d["sha256"], "input_kind": input_kind,
            "user_text": text, "raw": model_raw}


def result_out(row) -> dict:
    d = dict(row)
    return {
        "id": d["id"], "frame_id": d["frame_id"], "device_id": d["device_id"],
        "task_type": d["task_type"], "label": d["label"], "score": d["score"],
        "score_type": d["score_type"], "model_version": d["model_version"],
        "input_sha256": d["input_sha256"], "input_kind": d["input_kind"],
        "infer_state": d["infer_state"], "user_text": d["user_text"],
        "feedback_state": d["feedback_state"],
        "corrected_label": d.get("corrected_label"),
        "created_at": d["created_at"],
        "model_raw": d.get("model_raw"),
        "note": "score 是模型自己的把握，不是现实正确率；不推导位置或人身安全",
    }


def list_results(conn, device_id=None, limit=50, frame_id=None) -> list:
    sql = "SELECT * FROM vision_results"
    cond, args = [], []
    if device_id:
        cond.append("device_id=?")
        args.append(device_id)
    if frame_id is not None:
        cond.append("frame_id=?")
        args.append(frame_id)
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 200)))
    return [result_out(r) for r in conn.execute(sql, args).fetchall()]


def apply_correction(conn, result_id: int, corrected_label: str, reason=None,
                     now_dt=None) -> dict:
    """人工纠正：写 corrected_label，不覆盖原 label（证据不能抹掉）。"""
    row = conn.execute("SELECT id,label,device_id FROM vision_results WHERE id=?",
                       (result_id,)).fetchone()
    if row is None:
        return {"ok": False, "error": "结果 %s 不存在" % result_id}
    if corrected_label not in LABELS:
        return {"ok": False, "error": "纠正标签必须是 %s" % ", ".join(LABELS)}
    conn.execute(
        "UPDATE vision_results SET feedback_state='CORRECTED', corrected_label=?, "
        "model_raw=COALESCE(model_raw,'') WHERE id=?",
        (corrected_label, result_id),
    )
    # 反馈留痕到 feedback_log（第12周同一张表，可一起回退/审计）
    cols = {r[1] for r in conn.execute("PRAGMA table_info(feedback_log)")}
    if "reason" in cols:
        conn.execute(
            "INSERT INTO feedback_log(device_id,event_type,action,reason,"
            "rule_version_before,rule_version_after,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (row["device_id"], "vision_label", "correct", reason,
             VISION_RULE_VERSION, VISION_RULE_VERSION,
             now_dt.isoformat(timespec="milliseconds") if now_dt else now_iso()),
        )
    conn.commit()
    return {"ok": True, "result_id": result_id, "original_label": row["label"],
            "corrected_label": corrected_label,
            "note": "原 label 保留，纠正另存；不覆盖模型原始输出"}
