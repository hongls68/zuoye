#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
regression_week15.py —— 第15周：异常序列联合回归（把已有守卫汇总成一份可核对记录）

课程要求："对第1—2周建立并持续扩展的采集/任务链路注入重复、乱序、超时和
服务不可用；联合回归模型、实体反馈与远端状态。"

★ 本脚本**不另写一套测试**，而是调已有真实守卫，把结果连同退出码落盘。
  为什么不自己造断言：自测已经逐条验过，重复造只会得到"看起来好看的第二份绿灯"。
  这里要做的是**证据汇总** —— 证明"四类异常都有人管、且现在还管着"。

★ 诚实边界：
  - 只汇总**自动化能验的**；真人走查、课堂样本不在本脚本范围，留空不编。
  - 自测失败就如实记 FAIL，不吞、不重试成绿。

运行：python regression_week15.py
输出：regression_week15_record.md（与脚本同目录，含时间戳与逐项结果）
"""
import datetime
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable
OUT = os.path.join(HERE, "regression_week15_record.md")

# 四类异常 → 对应守卫脚本 + 课程原文关键词
SCENARIOS = [
    ("重复", "重复点击 / 事件重放去重",
     ["selftest_command.py", "selftest_interaction.py"],
     "两次点击生成两个独立 request_id；同一事件重放被去重"),
    ("乱序", "迟到结果隔离 / 时间线用服务钟",
     ["selftest_voice.py", "selftest_command.py"],
     "停止后迟到结果不播报不写回；时间线不因 capture_ts 颠倒"),
    ("超时", "命令 TTL 过期 / 求助过期拒绝回应",
     ["selftest_command.py", "selftest_help.py"],
     "TTL 到点转 EXPIRED；过期后不能再回应（409）"),
    ("服务不可用", "联网增强不可用时本地降级",
     ["selftest_edge.py", "selftest_nl.py"],
     "增强不可用走本地规则；降级原因写准，不编造答案"),
]


def run_one(script):
    """跑一个真实自测脚本，返回 (通过?, 最后一行结果, 退出码)。"""
    try:
        p = subprocess.run([PY, script], cwd=HERE, capture_output=True,
                           text=True, timeout=300)
        out = (p.stdout or "") + (p.stderr or "")
        lines = [ln.strip() for ln in out.splitlines()
                 if ("结果：" in ln or "全部通过" in ln)]
        summary = lines[-1] if lines else "(无摘要行)"
        # ★ 判据必须精确：FAILED 是合法状态名（"不是 FAILED" 出现在 PASS 行里），
        #   不能用 "FAIL" in out —— 会把好自测误判成红（本次自己踩过）。
        #   只认自测框架真正在行首打的 [FAIL] / FAIL: 标记，以及异常/非 0 退出码。
        bad_lines = [ln for ln in out.splitlines()
                     if ln.lstrip().startswith("[FAIL]") or ln.lstrip().startswith("FAIL:")]
        bad = bool(bad_lines) or ("Traceback (most recent call last)" in out) \
              or (p.returncode != 0)
        return (not bad), summary, p.returncode
    except subprocess.TimeoutExpired:
        return False, "超时（300s）", -1
    except Exception as e:                                   # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e), -1


def main():
    ts = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    print("=" * 64)
    print("第15周 异常序列联合回归  %s" % ts)
    print("=" * 64)

    rows = []
    all_ok = True
    for label, desc, scripts, criterion in SCENARIOS:
        print("\n[%s] %s" % (label, desc))
        results = []
        for sc in scripts:
            ok, summary, rc = run_one(sc)
            print("  %-28s %s  %s" % (sc, "OK" if ok else "FAIL", summary))
            results.append((sc, ok, summary, rc))
            if not ok:
                all_ok = False
        rows.append((label, desc, criterion, results))

    # 落盘记录（真实结果，不加工）
    lines = [
        "# 第15周 · 异常序列联合回归记录",
        "",
        "> 由 `regression_week15.py` 自动生成。每一行都是**真实跑过**的自测结果，",
        "> 含摘要原文与退出码；不编造、不吞失败。",
        "",
        "- 生成时间：%s" % ts,
        "- 总体：**%s**" % ("全部通过" if all_ok else "有失败，见下表"),
        "",
        "## 四类异常的守卫对账",
        "",
        "| 异常类型 | 课程要求 | 承接的守卫 | 结果 | 摘要原文 | 退出码 |",
        "|---|---|---|---|---|---|",
    ]
    for label, desc, criterion, results in rows:
        for sc, ok, summary, rc in results:
            lines.append("| %s | %s | `%s` | %s | %s | %s |" % (
                label, criterion, sc, "OK" if ok else "**FAIL**",
                summary.replace("|", "\\|"), rc))
    lines += [
        "",
        "## 诚实边界（自动化验不了的，留空不编）",
        "",
        "- **真人走查**（第3周同伴操作）：脚本 `walkthrough_help.py` 就绪，但必须真人做，本次不代填。",
        "- **高分误判课堂样本**（第8周）：需真实模型高置信度判错的样张，无法自动造。",
        "- **实体反馈真机抽测**（第18周）：板子当前离线，本次只验到服务端与编译。",
        "- 本记录只覆盖自动化可验部分；`全部通过` 不等于课程全部要求都完成。",
        "",
        "## 复跑",
        "",
        "```bash",
        "cd ai_week/server",
        "python regression_week15.py",
        "```",
    ]
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("\n记录已写入", OUT)
    print("总体：%s" % ("全部通过" if all_ok else "有失败"))
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
