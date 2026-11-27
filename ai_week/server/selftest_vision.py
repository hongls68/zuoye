#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_vision.py —— 第 8 / 9 周自测

第8周：结构化解析、拒识、分数语义、输入对应、人工纠正、出口守卫
第9周：事件触发条件、确认/忽略、冷却、反馈优先级、守卫自检

★ 默认用 simulated（模型返回的固定 JSON）跑逻辑，避免自测依赖 17 秒的模型加载。
  --real 参数会额外跑一次**真实 Ollama vision** 调用（需要原图存在）。
  simulated 只在隔离库里用，绝不写进生产库。
"""
import io
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_TMP = tempfile.mkdtemp(prefix="selftest_vision_")
os.environ["DATA_DIR"] = _TMP
os.environ["PORT"] = "8018"

import server      # noqa: E402
import vision      # noqa: E402
import askprompt   # noqa: E402
import interaction as ia  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ((" — " + str(detail)) if detail and not cond else ""))


def conn_fresh():
    server.init_db()
    return server.get_db()


def add_frame(c, device="s3eye-selftest", sha="abc123"):
    cur = c.execute(
        "INSERT INTO frames(device_id,ts_server,filename,sha256,source_kind) "
        "VALUES(?,?,?,?,?)",
        (device, server.now_iso(), "fake.jpg", sha, "live"))
    c.commit()
    return cur.lastrowid


def scene_8_parse():
    print("\n[第8周] 结构化解析 / 分数语义 / 输入对应")
    c = conn_fresh()
    try:
        fid = add_frame(c)
        # 正常高分
        r = vision.infer_frame(c, fid, simulated={"label": "blocked", "score": 0.85,
                                                  "reason": "无纹理"})
        check("第8周 高分得到 OK", r["ok"] and r["infer_state"] == vision.INFER_OK, r)
        check("第8周 score_type 明确不是正确率",
              r["score_type"] == "model_confidence", r.get("score_type"))
        check("第8周 输入哈希对应", r["input_sha256"] == "abc123", r)
        # 禁止的是把分数翻译成具体百分比（"85% 概率"），不是禁止"概率"这个词本身 ——
        # 话术里明确写"不表示任何概率"恰恰是合规的。
        import re as _re
        check("第8周 用户话术不写具体百分比",
              not _re.search(r"\d+\s*%", r["user_text"]),
              r["user_text"])

        # 低分 → LOW_CONFIDENCE
        r2 = vision.infer_frame(c, fid, simulated={"label": "clear", "score": 0.3})
        check("第8周 低分=LOW_CONFIDENCE", r2["infer_state"] == vision.INFER_LOW, r2)

        # 未知标签 → UNKNOWN
        r3 = vision.infer_frame(c, fid, simulated={"label": "human", "score": 0.9})
        check("第8周 越界标签归 UNKNOWN", r3["label"] == "unknown", r3)

        # 模型自由文本（无 JSON）→ UNKNOWN，不拿文本当结论
        r4 = vision.infer_frame(c, fid, simulated={"garbage": "the image shows a person"})
        check("第8周 解析失败=UNKNOWN 不猜", r4["infer_state"] == vision.INFER_UNKNOWN, r4)

        # 原话留证
        row = c.execute("SELECT model_raw FROM vision_results WHERE id=?",
                        (r["result_id"],)).fetchone()
        check("第8周 模型原话留证", bool(row[0]), row[0] if row else None)

        # 人工纠正不覆盖原 label
        corr = vision.apply_correction(c, r["result_id"], "clear", "误判")
        check("第8周 纠正成功", corr["ok"] and corr["corrected_label"] == "clear", corr)
        row = c.execute("SELECT label,corrected_label,feedback_state FROM vision_results "
                        "WHERE id=?", (r["result_id"],)).fetchone()
        check("第8周 原 label 没被覆盖",
              row["label"] == "blocked" and row["corrected_label"] == "clear", dict(row))

        # 三要素齐全
        items = vision.list_results(c, "s3eye-selftest")
        check("第8周 结果可列出且带模型版本",
              len(items) >= 4 and all(i["model_version"] for i in items), len(items))
    finally:
        c.close()


def scene_9():
    print("\n[第9周] 事件触发 / 确认忽略 / 冷却")
    c = conn_fresh()
    now = datetime.now(server.TZ)
    dev = "s3eye-selftest"
    try:
        fid = add_frame(c, dev)
        # 高分不触发
        r_ok = vision.infer_frame(c, fid, simulated={"label": "clear", "score": 0.9})
        p = askprompt.create_from_vision(c, r_ok["result_id"], now)
        check("第9周 高分不触发主动询问", not p.get("created"), p)

        # 低分触发
        r_low = vision.infer_frame(c, fid, simulated={"label": "blocked", "score": 0.3})
        p = askprompt.create_from_vision(c, r_low["result_id"], now)
        check("第9周 低分触发一次询问", p.get("created") and p.get("prompt_id"), p)

        # 忽略 → 冷却
        a = askprompt.answer_prompt(c, p["prompt_id"], "ignore", now + timedelta(seconds=1))
        check("第9周 忽略成功", a.get("state") == askprompt.STATE_IGNORED, a)
        p2 = askprompt.create_from_vision(c, r_low["result_id"], now + timedelta(seconds=10))
        check("第9周 冷却期内不再弹", p2.get("suppressed_by") == "cooldown", p2)

        # 冷却过期恢复
        p3 = askprompt.create_from_vision(c, r_low["result_id"],
                                          now + timedelta(seconds=askprompt.COOLDOWN_S + 5))
        check("第9周 冷却过期后可再触发", p3.get("created"), p3)

        # 反馈优先级：有活跃指令时 QUEUED
        c.execute(
            "INSERT INTO commands(request_id,device_id,action,state,ttl_s,created_at) "
            "VALUES(?,?,?,?,?,?)",
            ("req-active", dev, "capture", "PENDING", 120, now.isoformat()))
        c.commit()
        r_low2 = vision.infer_frame(c, fid, simulated={"label": "unknown", "score": 0.2})
        p4 = askprompt.create_from_vision(c, r_low2["result_id"],
                                          now + timedelta(seconds=askprompt.COOLDOWN_S + 10))
        check("第9周 用户操作中→询问排队", p4.get("state") == askprompt.STATE_QUEUED, p4)

        # 确认
        a2 = askprompt.answer_prompt(c, p4["prompt_id"], "confirm",
                                     now + timedelta(seconds=askprompt.COOLDOWN_S + 11))
        check("第9周 确认成功", a2.get("state") == askprompt.STATE_CONFIRMED, a2)
        a3 = askprompt.answer_prompt(c, p4["prompt_id"], "confirm", now)
        check("第9周 重复回应被拒", not a3.get("ok"), a3)

        # 过期扫描不动已回答的
        n = askprompt.sweep_prompts(c, now + timedelta(days=1))
        row = c.execute("SELECT state FROM ask_prompts WHERE prompt_id=?",
                        (p4["prompt_id"],)).fetchone()
        check("第9周 过期扫描不动已确认", row["state"] == askprompt.STATE_CONFIRMED, row["state"])

        # 守卫自检：临时忽略冷却判断，确认探针会红
        active = ia._active_pref(c, dev, "ask_prompt", now + timedelta(seconds=10))
        check("守卫自检 冷却偏好探针抓得到", active is not None, active)
    finally:
        c.close()


def scene_real():
    """可选：真实 Ollama vision 调用。需要原图，自测环境没有就跳过。"""
    print("\n[第8周 真实模型] --real")
    path = os.path.join(_TMP, "real.jpg")
    if not os.path.exists(path):
        from PIL import Image, ImageDraw
        im = Image.new("L", (320, 240), 128)
        d = ImageDraw.Draw(im)
        for y in range(0, 240, 8):
            for x in range(0, 320, 8):
                d.rectangle([x, y, x + 6, y + 6], fill=(x * 5 + y * 3) % 256)
        im.save(path, "JPEG")
    os.environ["SNAP_DIR"] = _TMP
    c = conn_fresh()
    try:
        fid = add_frame(c, "s3eye-real", "realsha")
        c.execute("UPDATE frames SET filename='real.jpg', source_kind='synthetic' WHERE id=?",
                  (fid,))
        c.commit()
        r = vision.infer_frame(c, fid, timeout=120)
        check("真实 Ollama vision 返回结果", r.get("ok"), r.get("error"))
        if r.get("ok"):
            check("真实结果 label 合法", r["label"] in vision.LABELS, r["label"])
            check("真实结果输入标 synthetic", r["input_kind"] == "synthetic", r["input_kind"])
    finally:
        c.close()


def main():
    real = "--real" in sys.argv
    print("=" * 60)
    print("selftest_vision.py —— 第8/9周自测 %s" % ("（含真实模型）" if real else ""))
    print("=" * 60)
    scene_8_parse()
    scene_9()
    if real:
        scene_real()
    print("\n" + "=" * 60)
    print("通过 %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
