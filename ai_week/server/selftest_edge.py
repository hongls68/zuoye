#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_edge.py —— 第13周：目标端推理 + 能力分层 + 降级路径

重点不是"能跑通"，是三件事：
  1. 目标端 ONNX 真推理（不是 mock），带真实耗时与运行位置；
  2. 能力表把每项标到 device / edge_host / server，不混为一谈；
  3. ★ 联网语言增强不可用时，本地基础反馈能顶上，且**如实说 enhanced=False**。

运行：python selftest_edge.py
"""
import os
import sys
import math
import tempfile
import sqlite3

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import edge  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           ("  —— " + str(detail)) if detail else ""))


def scene_1_model():
    print("\n[场景1] 目标端模型信息")
    info = edge.model_info()
    check("模型可用", info.get("available") is True, info.get("reason"))
    check("运行位置标成 edge_host", info.get("run_location") == "edge_host")
    check("输入 shape 是固定的 [1,1]",
          info.get("input", {}).get("shape") == [1, 1],
          info.get("input", {}).get("shape"))
    check("记录了加载耗时", isinstance(info.get("load_ms"), (int, float)),
          info.get("load_ms"))
    check("如实写明训练目标是 sin(x)",
          "sin(x)" in (info.get("note") or ""), info.get("note"))


def scene_2_infer():
    print("\n[场景2] 目标端真实推理")
    xs = [2 * math.pi * i / 31 for i in range(32)]
    vals = [math.sin(x) for x in xs]
    r = edge.infer_series(vals)
    check("推理成功", r.get("ok") is True, r.get("reason"))
    check("运行位置标成 edge_host", r.get("run_location") == "edge_host")
    check("正弦序列被判为 PERIODIC", r.get("verdict") == "PERIODIC",
          "corr=%s verdict=%s" % (r.get("corr"), r.get("verdict")))
    check("相关系数高", (r.get("corr") or 0) > 0.8, r.get("corr"))
    check("真实耗时被记录（毫秒）",
          isinstance(r.get("infer_ms"), (int, float)) and r["infer_ms"] > 0,
          r.get("infer_ms"))
    check("明确不推断动作/安全",
          "不识别动作" in (r.get("note") or ""), r.get("note"))

    flat = edge.infer_series([1.0] * 16)
    check("全等值序列如实说无法判断", flat.get("state") == "FLAT", flat.get("state"))
    few = edge.infer_series([1.0, 2.0])
    check("点数不足如实拒绝", few.get("state") == "TOO_FEW", few.get("state"))


def scene_3_capabilities():
    print("\n[场景3] 能力表按运行位置分层")
    c = edge.capabilities(None, ollama_ok=True, ollama_model="test-model")
    locs = {x["capability"]: x["run_location"] for x in c["capabilities"]}
    check("采集被标成 device",
          locs.get("采集加速度 / 拍照 / 按键") == "device", locs)
    check("ONNX 推理被标成 edge_host",
          "ONNX" in [k for k, v in locs.items() if v == "edge_host"][0]
          or any("ONNX" in k and v == "edge_host" for k, v in locs.items()))
    check("本地规则反馈被标成 server",
          any("本地规则" in k and v == "server" for k, v in locs.items()))
    check("语言增强被标成 edge_host",
          any("语言" in k and v == "edge_host" for k, v in locs.items()))
    check("三层运行位置都给了说明", len(c["run_locations"]) == 3,
          list(c["run_locations"].keys()))

    # 增强不可用：能力表要如实标 False + 原因
    c2 = edge.capabilities(None, ollama_ok=False, ollama_model=None)
    lang = [x for x in c2["capabilities"] if "语言" in x["capability"]][0]
    check("增强不可用时能力表标 False", lang["available"] is False)
    check("给出不可用原因", bool(lang.get("reason")), lang.get("reason"))


def scene_4_local_fallback():
    """★ 核心：增强不可用时的本地操作不能空、不能编。"""
    print("\n[场景4] ★ 联网增强不可用的降级")
    d = tempfile.mkdtemp()
    db = os.path.join(d, "t.db")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE readings(device_id TEXT, ax REAL, ay REAL, "
                 "az REAL, ts_server TEXT, ts_device TEXT)")
    conn.execute("INSERT INTO readings VALUES(?,?,?,?,?,?)",
                 ("s3eye-group01", 0.1, 0.2, 0.9, "2026-12-04T10:00:00+08:00", ""))
    conn.commit()
    fb = edge.local_basic_feedback(conn, "s3eye-group01")
    conn.close()

    check("本地反馈 ok", fb.get("ok") is True)
    check("enhanced=False（如实说不是模型回答）", fb.get("enhanced") is False)
    check("有最新读数", any(i["key"] == "latest_reading" for i in fb["items"]))
    check("有粗判姿态", any(i["key"] == "posture_coarse" for i in fb["items"]))
    check("明确列出能力边界", len(fb["limits"]) >= 2, fb["limits"])
    check("运行位置是 server", fb.get("run_location") == "server")

    empty_conn = sqlite3.connect(db)
    empty_conn.row_factory = sqlite3.Row
    empty_conn.execute("DELETE FROM readings")
    empty_conn.commit()
    fb2 = edge.local_basic_feedback(empty_conn, None)
    empty_conn.close()
    check("无数据时如实说没有，不编造假读数",
          "没有" in " ".join(fb2["limits"]), fb2["limits"])


def main():
    print("=" * 64)
    print("第13周 目标端推理 + 能力分层自测")
    print("=" * 64)
    for fn in (scene_1_model, scene_2_infer, scene_3_capabilities,
               scene_4_local_fallback):
        try:
            fn()
        except Exception as e:                              # noqa: BLE001
            check("%s 异常" % fn.__name__, False, repr(e))
    ok = sum(1 for _, v in RESULTS if v)
    bad = [n for n, v in RESULTS if not v]
    print("\n" + "=" * 64)
    print("结果：%d/%d 通过" % (ok, len(RESULTS)))
    for n in bad:
        print("  FAIL: " + n)
    print("=" * 64)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
