# -*- coding: utf-8 -*-
"""第 3 周真机闭环：抓一次活求助事件，立刻在查看者侧回应，验证事件变 ANSWERED 不可取消。

用法：python catch_help_once.py
前置：板子在线、本地服务端在跑。真人只需按一次 BOOT（短按=发起）。
逻辑：
  1. 轮询 /api/help/list，等待出现 server_state=RECEIVED 且 viewer_state=PENDING 的新事件；
  2. 抓到后立刻 POST /api/help/answer（查看者侧回应）；
  3. 复查该事件应变为 ANSWERED；再尝试重复回应应得 409（证明不可取消/不可重复答）。
"""
import json
import time
import urllib.request

BASE = "http://127.0.0.1:8000"


def req(path, data=None, method=None):
    body = None
    headers = {}
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"
    r = urllib.request.Request(BASE + path, data=body, headers=headers,
                               method=method or ("POST" if data is not None else "GET"))
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except Exception:
            return e.code, {}


def list_events():
    """GET /api/help 返回网页用的事件列表，字段名以实际返回为准，这里做兼容。"""
    st, data = req("/api/help")
    if st != 200 or not isinstance(data, dict):
        return None
    for key in ("events", "items", "helps", "data"):
        if isinstance(data.get(key), list):
            return data[key]
    return data if isinstance(data, list) else None


def main():
    print("等待真人按一次 BOOT……（轮询中，抓到活事件立刻回应）")
    seen = set()
    deadline = time.time() + 300  # 最多等 5 分钟
    target = None
    while time.time() < deadline:
        events = list_events()
        if events is None:
            print("list 异常")
            time.sleep(0.5)
            continue
        for ev in events:
            eid = ev.get("event_id")
            if eid in seen:
                continue
            seen.add(eid)
            sv = ev.get("server_state")
            vs = ev.get("viewer_state")
            print("  发现事件", eid, "server=", sv, "viewer=", vs, "seq=", ev.get("seq"))
            if sv == "RECEIVED" and vs == "PENDING":
                target = ev
                break
        if target:
            break
        time.sleep(0.4)

    if not target:
        print("超时：没等到活事件。请再按一次 BOOT。")
        return

    eid = target["event_id"]
    print("\n>>> 抓到活事件", eid, "seq=", target.get("seq"))
    print(">>> 立刻查看者侧回应……")
    st, resp = req("/api/help/answer", {
        "event_id": eid,
        "answered_by": "本人真机验证",
        "answer_text": "已收到求助，已到场处理（真机验证第3周闭环）",
    })
    print("    回应返回:", st, json.dumps(resp, ensure_ascii=False))

    # 复查
    time.sleep(0.5)
    for ev in list_events() or []:
        if ev.get("event_id") == eid:
            print(">>> 复查该事件: server=", ev.get("server_state"),
                  "viewer=", ev.get("viewer_state"))
            break

    # 重复回应应被拒（409）
    st2, resp2 = req("/api/help/answer", {
        "event_id": eid,
        "answered_by": "本人真机验证",
        "answer_text": "重复回应测试",
    })
    print(">>> 重复回应测试: 状态", st2, "（期望 409）", json.dumps(resp2, ensure_ascii=False))


if __name__ == "__main__":
    main()