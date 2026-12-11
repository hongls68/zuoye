#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_connectivity.py —— 第14周：断网四态 + 原始/补传时间对账

★ 题眼不是"能不能查到状态"，是两件事：
  1. 服务端看不到板子 Flash 里待发的队列 → pending 必须标 UNOBSERVABLE，
     **不能填 0 冒充"没有待发"**（"没有值"和"值是 0"是两件事）；
  2. capture_ts（板钟、过去）与 ts_server（服务钟、收到）必须分列，
     判定用服务端钟，板钟只作参考。

运行：python selftest_connectivity.py [base_url]
      默认 http://127.0.0.1:8000，需先起服务。
"""
import json
import sys
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           ("  —— " + str(detail)) if detail else ""))


def main():
    print("=" * 60)
    print("第14周 断网四态自测  base=%s" % BASE)
    print("=" * 60)
    try:
        with OP.open(BASE + "/api/connectivity?device_id=s3eye-group01",
                     timeout=10) as r:
            d = json.load(r)
    except Exception as e:                                   # noqa: BLE001
        print("接口不可用：%s: %s" % (type(e).__name__, e))
        return 1

    check("接口 ok", d.get("ok") is True)
    st = d.get("states") or {}
    print("\n[1] 四态齐全")
    for k in ("online", "pending", "received", "failed"):
        check("有 %s 态" % k, k in st and "state" in st[k], st.get(k, {}).get("state"))

    print("\n[2] ★ 待发送 = 不可观测，不填 0")
    p = st.get("pending") or {}
    check("pending.state = UNOBSERVABLE", p.get("state") == "UNOBSERVABLE", p.get("state"))
    check("pending.count 是 null（不是 0）", p.get("count") is None, p.get("count"))
    check("说明里写清服务端看不到", "看不到" in (p.get("note") or ""), p.get("note"))

    print("\n[3] 在线态由服务钟判定")
    o = st.get("online") or {}
    check("online.state 是 ONLINE 或 OFFLINE", o.get("state") in ("ONLINE", "OFFLINE"),
          o.get("state"))
    check("有 last_seen 和 age_s", "last_seen" in o and "age_s" in o)

    print("\n[4] 原始时间 vs 补传时间分列")
    pair = d.get("time_pair")
    if pair:
        check("capture_ts 与 ts_server 都在",
              bool(pair.get("capture_ts")) and bool(pair.get("ts_server")), pair)
        check("注明板钟只作参考", "参考" in (pair.get("note") or ""), pair.get("note"))
    else:
        print("  （当前库没有 backlog 帧，跳过；这不是失败）")

    print("\n[5] 保留策略分岔")
    r = d.get("retention") or {}
    check("原图与命令策略分开写",
          "raw_frames" in r and "commands" in r, r)

    ok = sum(1 for _, v in RESULTS if v)
    bad = [n for n, v in RESULTS if not v]
    print("\n" + "=" * 60)
    print("结果：%d/%d 通过" % (ok, len(RESULTS)))
    for n in bad:
        print("  FAIL: " + n)
    print("=" * 60)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
