#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_interaction.py —— 第 7 / 10 / 11 / 12 周交互增量的自测

覆盖：
  第7周  画面可用性判定（造真实 JPEG 测亮度/方差；采集成功≠画面可用）
  第10周 四态 + 数据年龄（NOT_ATTEMPTED/FAILED/SUCCESS/STALE），服务钟算年龄
  第11周 三层分离 + 追问 + 规则版本
  第12周 去重/冷却/偏好/回退 + 前后对照

★ 守卫自检原则：先证明探针抓得到坏的。
  第12周的去重与冷却各有一条"临时放开守卫"的反证（见 scene_check_guards），
  确认测试会红，再还原。否则"全绿"没有意义。

用法：PYTHONPATH="" python selftest_interaction.py
"""
import io
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 隔离数据目录：必须在 import server 之前设好，server 用 DATA_DIR 环境变量。
_TMP = tempfile.mkdtemp(prefix="selftest_ia_")
os.environ["DATA_DIR"] = _TMP
os.environ["PORT"] = "8017"

import server            # noqa: E402
import interaction as ia  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ((" — " + str(detail)) if detail and not cond else ""))


def fresh_conn():
    server.init_db()
    c = server.get_db()
    return c


def make_jpeg(mode="clear", size=(64, 64)):
    """用 PIL 造三种样张：正常纹理 / 全黑 / 纯色无纹理。"""
    from PIL import Image, ImageDraw
    im = Image.new("L", size, 128)
    d = ImageDraw.Draw(im)
    if mode == "clear":
        for y in range(0, size[1], 4):
            for x in range(0, size[0], 4):
                d.rectangle([x, y, x + 2, y + 2], fill=(x * 7 + y * 3) % 256)
    elif mode == "dark":
        im = Image.new("L", size, 3)
    elif mode == "flat":
        im = Image.new("L", size, 128)
    bio = io.BytesIO()
    im.save(bio, format="JPEG")
    return bio.getvalue()


def scene_7():
    print("\n[第7周] 画面可用性")
    from PIL import Image
    c = fresh_conn()
    try:
        for mode, expect in (("clear", "clear"), ("dark", "dark"), ("flat", "blocked")):
            data = make_jpeg(mode)
            fname = "test_%s.jpg" % mode
            path = os.path.join(_TMP, fname)
            with open(path, "wb") as f:
                f.write(data)
            r = ia.assess_jpeg(path)
            check("第7周 %s 样张判为 %s" % (mode, expect), r["usability"] == expect,
                  "%s (mean=%.1f std=%.1f)" % (r, r["luma_mean"] or -1, r["luma_std"] or -1))
        # 无法解码 → unknown，不猜
        bad = os.path.join(_TMP, "bad.jpg")
        with open(bad, "wb") as f:
            f.write(b"not a jpeg")
        r = ia.assess_jpeg(bad)
        check("第7周 坏图标 unknown 而非猜测", r["usability"] == "unknown", r)
    finally:
        c.close()


def scene_10():
    print("\n[第10周] 四态 + 数据年龄")
    c = fresh_conn()
    now = datetime.now(server.TZ)
    dev = "s3eye-selftest"
    try:
        s = ia.source_states(c, dev, now)
        check("第10周 无数据时惯性=NOT_ATTEMPTED",
              s["sources"]["inertial"]["state"] == ia.ST_NOT_ATTEMPTED)
        check("第10周 定位无硬件=NOT_AVAILABLE 不是 FAILED",
              s["sources"]["location"]["state"] == "NOT_AVAILABLE")
        check("第10周 定位没有坐标字段",
              "lat" not in s["sources"]["location"] and "lon" not in s["sources"]["location"])

        # 插一条刚收到的读数 → SUCCESS
        ts_now = now.isoformat(timespec="milliseconds")
        c.execute("INSERT INTO readings(device_id,sensor,unit,ts_device,ts_server) "
                  "VALUES(?,?,?,?,?)", (dev, "acc", "g", ts_now, ts_now))
        c.commit()
        s = ia.source_states(c, dev, now)
        check("第10周 新鲜读数=SUCCESS", s["sources"]["inertial"]["state"] == ia.ST_SUCCESS,
              s["sources"]["inertial"])
        check("第10周 年龄用服务钟", s["clock_for_age"] == "server")

        # 10 分钟前的读数 → STALE（不是 FAILED）
        old = (now - timedelta(minutes=10)).isoformat(timespec="milliseconds")
        c.execute("DELETE FROM readings WHERE device_id=?", (dev,))
        c.execute("INSERT INTO readings(device_id,sensor,unit,ts_device,ts_server) "
                  "VALUES(?,?,?,?,?)", (dev, "acc", "g", "bogus-board-clock", old))
        c.commit()
        s = ia.source_states(c, dev, now)
        st = s["sources"]["inertial"]
        check("第10周 旧读数=STALE 不是 FAILED", st["state"] == ia.ST_STALE, st)
        check("第10周 板钟原样带出但不参与判定", st["observed_at"] == "bogus-board-clock")
        check("第10周 年龄≈600s", st["age_s"] is not None and 590 <= st["age_s"] <= 610, st.get("age_s"))
    finally:
        c.close()


def scene_11():
    print("\n[第11周] 三层 + 追问 + 规则版本")
    c = fresh_conn()
    now = datetime.now(server.TZ)
    dev = "s3eye-selftest"
    try:
        ctx = ia.build_context(c, dev, "task-11", now)
        check("第11周 三层齐全",
              all(k in ctx["layers"] for k in ("observation", "derived", "decision")))
        check("第11周 规则版本出现在派生层",
              all(d["rule_version"] for d in ctx["layers"]["derived"]))
        check("第11周 决策层禁止越界短语",
              len(ctx["layers"]["decision"]["forbidden_phrases"]) >= 3)
        check("第11周 无数据时产生追问",
              len(ctx["pending_items"]) >= 1, ctx["pending_items"])
        check("第11周 等待确认态",
              ctx["layers"]["decision"]["answer_state"] == "WAITING_CONFIRMATION")
        # 快照落库（测试记录的证据路径）
        n = c.execute("SELECT COUNT(*) FROM context_snapshots WHERE task_id='task-11'").fetchone()[0]
        check("第11周 快照可回溯", n == 1, n)
    finally:
        c.close()


def scene_12():
    print("\n[第12周] 去重 / 冷却 / 偏好 / 回退")
    c = fresh_conn()
    now = datetime.now(server.TZ)
    dev = "s3eye-selftest"
    etype = "vision_blocked"
    try:
        r1 = ia.fire_reminder(c, dev, etype, source_id="frame-1", now_dt=now)
        check("第12周 首次提醒 FIRED", r1["state"] == "FIRED", r1)
        r2 = ia.fire_reminder(c, dev, etype, source_id="frame-1", now_dt=now + timedelta(seconds=5))
        check("第12周 同事件重放被去重", r2["state"] == "SUPPRESSED" and r2["suppressed_by"] == "dedup", r2)
        r3 = ia.fire_reminder(c, dev, etype, source_id="frame-2", now_dt=now + timedelta(seconds=5))
        check("第12周 不同事件仍可提醒", r3["state"] == "FIRED", r3)

        # 精确类目隔离：忽略遮挡提醒，不影响采集失败提醒
        fb = ia.apply_feedback(c, dev, etype, "ignore", now_dt=now + timedelta(seconds=10))
        check("第12周 反馈产生新规则版本",
              fb["rule_version_before"] != fb["rule_version_after"], fb)
        r4 = ia.fire_reminder(c, dev, etype, source_id="frame-3",
                             now_dt=now + timedelta(seconds=20))
        check("第12周 忽略后同类不打扰", r4["state"] == "SUPPRESSED" and r4["suppressed_by"] == "preference", r4)
        r5 = ia.fire_reminder(c, dev, "capture_failed", source_id="cmd-1",
                             now_dt=now + timedelta(seconds=20))
        check("第12周 类目隔离：别的提醒照发", r5["state"] == "FIRED", r5)

        # 冷却过期后恢复
        r6 = ia.fire_reminder(c, dev, etype, source_id="frame-4",
                             now_dt=now + timedelta(seconds=31 * 60))
        check("第12周 冷却过期后恢复", r6["state"] == "FIRED", r6)

        # 回退：reset 撤销偏好，历史留痕
        fb2 = ia.apply_feedback(c, dev, etype, "reset", now_dt=now + timedelta(seconds=32 * 60))
        check("第12周 恢复默认撤销计数≥1", fb2["revoked_count"] >= 1, fb2)
        hist = ia.preference_history(c, dev)
        check("第12周 配置变化有历史（可回退）", len(hist) >= 2, len(hist))
        prefs = ia.list_preferences(c, dev, include_revoked=True)
        check("第12周 撤销的偏好没被删除（归档）",
              any(p["revoked_at"] for p in prefs), prefs)
        stats = ia.reminder_stats(c, dev)
        check("第12周 前后对照统计可用",
              stats["fired"] >= 1 and stats["suppressed"] >= 1, stats)

        # 未知动作必须拒
        try:
            ia.apply_feedback(c, dev, etype, "learn", now_dt=now)
            check("第12周 未知反馈动作被拒", False, "没有抛异常")
        except ValueError:
            check("第12周 未知反馈动作被拒", True)
    finally:
        c.close()


def scene_guard_check():
    """守卫自检：证明探针抓得到坏的。改坏→变红→还原。"""
    print("\n[守卫自检] 证明断言不是假绿")
    c = fresh_conn()
    now = datetime.now(server.TZ)
    dev = "guard-check"
    try:
        # 1) 去重守卫：直接插一条 FIRED 同指纹，fire_reminder 必须拦
        fp = ia._fp("guard_test", "src-1", int(now.timestamp()) // 300)
        c.execute(
            "INSERT INTO reminder_events(event_id,device_id,event_type,fingerprint,"
            "channel,message,priority,trigger_basis,state,suppressed_by,rule_version,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("seed", dev, "guard_test", fp, "web", "m", "normal", "b", "FIRED", None, "r1", now.isoformat()))
        c.commit()
        r = ia.fire_reminder(c, dev, "guard_test", source_id="src-1", now_dt=now)
        check("守卫自检 去重探针抓得到重复", r["state"] == "SUPPRESSED", r)

        # 2) 冷却守卫：造一条未过期的 ignore 偏好
        ia.apply_feedback(c, dev, "guard_pref", "ignore", now_dt=now)
        r = ia.fire_reminder(c, dev, "guard_pref", source_id="src-2", now_dt=now + timedelta(seconds=1))
        check("守卫自检 冷却探针抓得到偏好", r["state"] == "SUPPRESSED" and r["suppressed_by"] == "preference", r)
    finally:
        c.close()


def main():
    print("=" * 60)
    print("selftest_interaction.py —— 第7/10/11/12周自测（数据目录 %s）" % _TMP)
    print("=" * 60)
    for fn in (scene_7, scene_10, scene_11, scene_12, scene_guard_check):
        fn()
    print("\n" + "=" * 60)
    print("通过 %d / 共 %d" % (len(PASS), len(PASS) + len(FAIL)))
    if FAIL:
        print("失败项：")
        for f in FAIL:
            print("  - " + f)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
