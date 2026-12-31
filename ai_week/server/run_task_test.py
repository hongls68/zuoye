#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_task_test.py —— 第16周：任务测试脚手架（两轮可比较的原始记录载体）

课程要求："组织第二轮任务测试，与第9周同类任务对照；记录成功/失败、等待和误解，
分析系统日志与用户行为，确定少量优先修复项。" 成果："两轮可比较的原始记录；
指标计算；问题—证据—修改建议对应表。"

【为什么要有这个脚本，以及它刻意不做什么】
这份记录的价值在于它是**真人操作 + 系统真实行为**的产物。如果"用户看到了什么、
怎么判断的"由写代码的人（或 AI）代填，它就不是测试记录，只是一张编出来的表。
所以本脚本只干两件事：

  · 自动的部分：每个任务步骤去查真实接口，把**系统当时的实际状态**抓下来盖时间戳。
    这部分人没法编，也不需要人抄 —— 它是"系统日志与用户行为分析"里"系统日志"那一半。
  · 人的部分：每一步"测试者看到了什么、等了多久、有没有误解"，
    **只记录测试者自己敲进去的话**。不填就如实写「（未填写）」——
    脚本绝不替他生成一句听起来合理的描述。

两栏在生成的记录里分开标注，一眼能看出哪栏是机器抓的、哪栏是人写的。

【两轮怎么比】
同一组任务（TASKS），在第 9 周版本跑一轮（round=1）、在第 16 周版本跑一轮
（round=2）。两轮的"系统实际状态"栏都来自真实接口，**任务定义与指标口径完全相同**，
因此逐任务可对照。指标（完成率/平均等待）只从"人填的"结果栏算 ——
没人填的任务如实计为"未测"，不拿系统自答冒充用户行为。

用法：
    python run_task_test.py                          # 交互式，逐任务问
    python run_task_test.py --round 1 --out 测试记录-第一轮.md
    python run_task_test.py --round 2 --out 测试记录-第二轮.md

注意：交互需要终端输入；本脚本不模拟人的回答，也不接受"替填"参数。
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
TZ = timezone(timedelta(hours=8))
# 本机若开着 HTTP 代理（Clash 之类），127.0.0.1 也会被劫走 → 必须绕开
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

# 与 selftest_command.py 同款的最小 JPEG（服务端只校验 FF D8/FF D9 头尾）
FAKE_JPEG = b"\xff\xd8" + b"\x00" * 64 + b"\xff\xd9"


def now_iso():
    return datetime.now(TZ).isoformat(timespec="milliseconds")


def req(base, method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (
        json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None)
    hdrs = dict(headers or {})
    if body is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/json"
    r = urllib.request.Request(base + path, data=data, headers=hdrs, method=method)
    try:
        with OPENER.open(r, timeout=15) as resp:
            payload = resp.read()
            try:
                return resp.status, json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return resp.status, payload
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            return e.code, json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return e.code, payload
    except Exception as e:                                   # noqa: BLE001
        return -1, {"error": "%s: %s" % (type(e).__name__, e)}


# ============================================================================
# 任务定义：两轮用同一份，保证可比较。改这里 = 两轮都变，不要只改一轮。
# ============================================================================

def task_t1(base, device, log):
    """T1 正常闭环：下发 → 设备取走 → 回执 → 上报新观测 → COMPLETED"""
    t0 = time.time()
    st, r = req(base, "POST", "/api/command",
                {"device_id": device, "action": "capture", "ttl_s": 60})
    if st != 201:
        log.append("下发失败 HTTP %s: %s" % (st, r))
        return None
    rid = r["command"]["request_id"]
    log.append("下发 %s（HTTP 201，PENDING）" % rid)

    st, r = req(base, "GET", "/api/command/poll?device_id=" + device)
    got = (r or {}).get("command") or {}
    # poll 载荷刻意不带 state（MCU 内存约束）→ 取走后的状态用 status 接口查
    st2, r2 = req(base, "GET", "/api/command/status?request_id=" + rid)
    cmds = (r2 or {}).get("commands") or []
    after_poll = cmds[0]["state"] if cmds else "?"
    log.append("设备取走：%s → 取走后状态 %s" % (got.get("request_id"), after_poll))

    st, r = req(base, "POST", "/api/command/ack",
                {"request_id": rid, "device_id": device, "device_ts": now_iso(),
                 "boot_id": "boot-task-t1", "seq": 1})
    log.append("回执：%s" % ((r or {}).get("command") or {}).get("state"))

    time.sleep(0.05)
    st, r = req(base, "POST", "/api/frame", raw=FAKE_JPEG, headers={
        "Content-Type": "image/jpeg", "X-Device-Id": device,
        "X-Ts-Device": now_iso(), "X-Capture-Ts": now_iso(),
        "X-Boot-Id": "boot-task-t1", "X-Seq": "2", "X-Request-Id": rid})
    ev = (r or {}).get("evidence") or {}
    log.append("上报观测：evidence.ok=%s reason=%s" % (ev.get("ok"), ev.get("reason")))

    st, r = req(base, "GET", "/api/command/status?request_id=" + rid)
    cmds = (r or {}).get("commands") or []
    final = cmds[0]["state"] if cmds else "?"
    log.append("最终状态：%s（耗时 %.1fs）" % (final, time.time() - t0))
    return {"request_id": rid, "final_state": final,
            "elapsed_s": round(time.time() - t0, 1)}


def task_t2(base, device, log):
    """T2 超时：下发后设备不上线，TTL 到点应转 EXPIRED（不产生任何图像）"""
    t0 = time.time()
    st, r = req(base, "POST", "/api/command",
                {"device_id": device, "action": "capture", "ttl_s": 5})
    if st != 201:
        log.append("下发失败 HTTP %s: %s" % (st, r))
        return None
    rid = r["command"]["request_id"]
    log.append("下发 %s（TTL 5s），设备故意不上线" % rid)
    # 等 TTL 过期（服务端有过期扫描；最多等 12 秒）
    deadline = time.time() + 12
    final = "?"
    while time.time() < deadline:
        time.sleep(1)
        st, r = req(base, "GET", "/api/command/status?request_id=" + rid)
        cmds = (r or {}).get("commands") or []
        if cmds:
            final = cmds[0]["state"]
            if final in ("EXPIRED", "FAILED", "TIMEOUT"):
                break
    st, r = req(base, "GET", "/api/command/frame?request_id=" + rid)
    log.append("最终状态：%s；图像接口 HTTP %s（应取不到图）" % (final, st))
    return {"request_id": rid, "final_state": final,
            "elapsed_s": round(time.time() - t0, 1), "frame_http": st}


def task_t3(base, device, log):
    """T3 重复点击：两次下发 → 两个独立 request_id，各自独立追踪"""
    st1, r1 = req(base, "POST", "/api/command",
                  {"device_id": device, "action": "capture", "ttl_s": 60})
    st2, r2 = req(base, "POST", "/api/command",
                  {"device_id": device, "action": "capture", "ttl_s": 60})
    rid1 = (r1 or {}).get("command", {}).get("request_id")
    rid2 = (r2 or {}).get("command", {}).get("request_id")
    distinct = bool(rid1) and bool(rid2) and rid1 != rid2
    log.append("两次下发：%s / %s → 独立编号：%s" % (rid1, rid2, distinct))
    # 只回执第一条，确认第二条不受影响（仍是 PENDING）
    req(base, "POST", "/api/command/ack",
        {"request_id": rid1, "device_id": device, "device_ts": now_iso(),
         "boot_id": "boot-task-t3", "seq": 1})
    st, r = req(base, "GET", "/api/command/status?request_id=" + rid2)
    cmds = (r or {}).get("commands") or []
    second = cmds[0]["state"] if cmds else "?"
    log.append("第一条回执后第二条状态：%s（应仍为 PENDING）" % second)
    return {"rid1": rid1, "rid2": rid2, "distinct": distinct, "second_state": second}


def task_t4(base, device, log):
    """T4 补传观测：带过去时刻的帧入库，标 backlog，且不带 request_id"""
    past = (datetime.now(TZ) - timedelta(minutes=10)).isoformat(timespec="seconds")
    st, r = req(base, "POST", "/api/frame", raw=FAKE_JPEG, headers={
        "Content-Type": "image/jpeg", "X-Device-Id": device,
        "X-Ts-Device": now_iso(), "X-Capture-Ts": past,
        "X-Boot-Id": "boot-task-t4", "X-Seq": "9", "X-Source": "backlog",
        "X-Buffered-Us": str(600 * 1000000)})
    log.append("补传帧（capture_ts=%s，缓冲 600s）：HTTP %s，source=%s"
               % (past, st, (r or {}).get("source")))
    return {"http": st, "source": (r or {}).get("source")}


TASKS = [
    ("T1", "正常闭环：下发→取走→回执→新观测→完成",
     "网页出现本次新图像；你能说出'这次是真的采集了，不是旧值'", task_t1),
    ("T2", "超时：设备不上线，5 秒 TTL 到点",
     "状态变 EXPIRED；没有产生图像；你能说出'超时≠板子没发出来'", task_t2),
    ("T3", "重复点击：连点两次采集按钮",
     "出现两个独立编号，各追各的；你能解释为什么不能共用一条", task_t3),
    ("T4", "补传：恢复网络后把断网期间的观测补传",
     "补传帧入库且标了 backlog；你能说出'补传的时间是过去的'", task_t4),
]

# 结果选项（人必须选一个；不选 = 未测）
OUTCOMES = ["成功", "部分成功", "失败", "未测"]


def ask(prompt):
    try:
        print("  " + prompt)
        return input("  └─> ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return ""


def ask_outcome():
    print("  结果（%s）：" % " / ".join(OUTCOMES))
    while True:
        ans = ask("选一个，或直接回车=未测")
        if not ans:
            return "未测"
        if ans in OUTCOMES:
            return ans
        print("  不在选项里，请重选。")


def main() -> int:
    ap = argparse.ArgumentParser(description="第16周任务测试脚手架")
    ap.add_argument("base_url", nargs="?", default="http://127.0.0.1:8000")
    ap.add_argument("--round", dest="rnd", type=int, default=1,
                    help="第几轮（1=第9周对照轮，2=第16周轮）")
    ap.add_argument("--out", default=None, help="输出 md 路径")
    args = ap.parse_args()
    base = args.base_url.rstrip("/")
    rnd = args.rnd
    out_path = os.path.abspath(args.out or os.path.join(
        HERE, "..", "测试记录-第%d轮.md" % rnd))

    # 健康检查
    st, health = req(base, "GET", "/api/health")
    if st != 200:
        print("连不上服务端 %s（HTTP %s）。先跑起来：python server.py" % (base, st))
        return 2

    tag = "%s-%04x" % (datetime.now(TZ).strftime("%H%M%S"), os.getpid() & 0xFFFF)
    device = "tasktest-%s-%d-%s" % (tag, rnd, os.getpid())

    print("=" * 68)
    print("第16周 任务测试 · 第 %d 轮" % rnd)
    print("服务端：%s（服务端时间 %s）" % (base, health.get("server_now")))
    print("本轮设备编号：%s（每轮独立，避免跨轮污染）" % device)
    print("=" * 68)
    print()
    print("这份记录的用法：脚本负责**抓**系统当时的真实状态，")
    print("你负责**写**你实际看到了什么、等了多久、有没有误解 —— 写不出来就留空。")
    print()

    who = ask("测试者姓名/学号：") or "（未填写）"
    env = ask("环境说明（板子是否在线 / 浏览器 / 供电方式）：") or "（未填写）"

    rows = []
    for idx, (tid, title, expect, fn) in enumerate(TASKS, 1):
        print("\n" + "=" * 68)
        print("任务 %s · %s" % (tid, title))
        print("-" * 68)
        print("  期望测试者能说出：%s" % expect)
        print()
        log = []
        auto = fn(base, device, log)
        print("  系统抓到的实际行为：")
        for ln in log:
            print("    · " + ln)
        print()
        outcome = ask_outcome()
        waited = ask("等了多久才看到结果？（秒，或'立即'）") or "（未填写）"
        seen = ask("你实际看到了什么？（照实写，别硬凑）") or "（未填写）"
        confused = ask("有没有误解或卡住的地方？（没有写'无'）") or "（未填写）"
        rows.append({"tid": tid, "title": title, "expect": expect,
                     "auto_log": log, "auto": auto,
                     "outcome": outcome, "waited": waited,
                     "seen": seen, "confused": confused,
                     "at": datetime.now(TZ).isoformat(timespec="seconds")})

    # ---------- 指标：只从人填的结果算 ----------
    tested = [r for r in rows if r["outcome"] != "未测"]
    ok = [r for r in tested if r["outcome"] == "成功"]
    rate = (len(ok) / len(tested) * 100) if tested else None
    print("\n" + "=" * 68)
    print("指标（只统计人实际测过的任务，未测不计入分母）")
    print("  测过 %d/%d 项；成功 %d 项；完成率 %s"
          % (len(tested), len(rows), len(ok),
             ("%.0f%%" % rate) if rate is not None else "无法计算（没人测）"))

    # ---------- 落盘 ----------
    lines = []
    lines.append("# 任务测试记录 · 第 %d 轮\n" % rnd)
    lines.append("> 本记录由 `server/run_task_test.py` 引导生成。  ")
    lines.append("> **「系统实际行为」一栏是脚本查真实接口抓下来的**（带时间戳）；  ")
    lines.append("> **「测试者判断」各栏只记录测试者自己敲进去的话** —— ")
    lines.append("> 没写就如实留「（未填写）」，脚本不替他生成任何描述。  ")
    lines.append("> 两轮用同一份任务定义（TASKS），逐任务可对照。\n")
    lines.append("| 项目 | 内容 |")
    lines.append("|---|---|")
    lines.append("| 轮次 | 第 %d 轮（%s） |" % (
        rnd, "第9周版本对照轮" if rnd == 1 else "第16周当前版本轮"))
    lines.append("| 测试日期 | %s |" % datetime.now(TZ).strftime("%Y-%m-%d %H:%M"))
    lines.append("| 测试者 | %s |" % who)
    lines.append("| 环境 | %s |" % env)
    lines.append("| 服务端 | %s |" % base)
    lines.append("| 本轮设备编号 | %s |" % device)
    lines.append("")
    lines.append("## 逐任务记录\n")
    for r in rows:
        lines.append("### %s · %s" % (r["tid"], r["title"]))
        lines.append("")
        lines.append("- 期望测试者能说出：%s" % r["expect"])
        lines.append("- 系统实际行为（脚本抓取，%s）：" % r["at"])
        lines.append("")
        for ln in r["auto_log"]:
            lines.append("  > %s" % ln)
        lines.append("")
        lines.append("- **结果（测试者选）**：%s" % r["outcome"])
        lines.append("- **等待（测试者填）**：%s" % r["waited"])
        lines.append("- **看到了什么（测试者填）**：%s" % r["seen"])
        lines.append("- **误解/卡点（测试者填）**：%s" % r["confused"])
        lines.append("")
    lines.append("## 指标汇总（口径：只统计测过的任务）\n")
    lines.append("| 指标 | 值 |")
    lines.append("|---|---|")
    lines.append("| 测过任务数 | %d / %d |" % (len(tested), len(rows)))
    lines.append("| 成功数 | %d |" % len(ok))
    lines.append("| 完成率 | %s |" % (("%.0f%%" % rate) if rate is not None
                                     else "无法计算（没有测过的任务）"))
    lines.append("")
    lines.append("## 问题—证据—修改建议（测试者填写，脚本不代填）\n")
    lines.append("| 问题 | 证据（哪一任务哪一栏） | 修改建议 | 优先级 |")
    lines.append("|---|---|---|---|")
    lines.append("| （待填） | | | |")
    lines.append("")
    text = "\n".join(lines)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(text)
    print("\n记录已写入：%s" % out_path)
    print("提示：请测试者自己过一遍『测试者填』那几栏，确认是原意 ——")
    print("      这是测试记录，不是自动报告。")
    return 0


if __name__ == "__main__":
    sys.exit(main())