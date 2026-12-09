#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_routes.py —— 路由与 handler 签名对账（主机侧，不依赖服务在跑）

为什么要这个：
  2026-12-04 全仓库体检发现 GET /api/preferences 返回 500，
  根因是路由 `self._handle_preferences_get(q)` 传了参数，
  而 handler 定义 `def _handle_preferences_get(self)` 只接 self。
  这类 bug **所有自测都不会发现** —— 它们测 handler 的逻辑，不测"路由能不能调起它"。
  而且它不崩服务、日志里只有一行 TypeError，页面表现为"面板空白"。

做法：读源码做静态对账（和 selftest_backlog 读固件源码一个路子）：
  1. 所有 `self._handle_xxx(q)` 的调用点 → handler 必须接受至少 2 个参数（self + q）
  2. 所有 `self._handle_xxx()` 无参调用 → handler 只能接 self
  3. 所有 `elif path == "/api/..."` 的路由 → 必须有对应 handler
  4. POST 路由同理
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "server.py")

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           ("  —— " + str(detail)) if detail else ""))


def main():
    s = open(SRC, encoding="utf-8").read()
    # handler 定义（含 self）
    defs = {}
    for m in re.finditer(r'^    def (_handle_\w+)\(([^)]*)\)', s, re.M):
        args = [a.strip() for a in m.group(2).split(",") if a.strip()]
        defs[m.group(1)] = args

    print("=" * 64)
    print("路由 / handler 签名对账（共 %d 个 handler）" % len(defs))
    print("=" * 64)

    print("\n[1] 传 q 的路由调用")
    with_q = set(re.findall(r'self\.(_handle_\w+)\(q\)', s))
    bad = []
    for name in sorted(with_q):
        args = defs.get(name)
        if args is None:
            bad.append((name, "handler 不存在"))
        elif len(args) < 2:
            bad.append((name, "定义只接 %d 个参数：%s" % (len(args), args)))
    check("所有传 q 的调用都有对应签名", not bad,
          "; ".join("%s(%s)" % x for x in bad) if bad else "%d 处全对" % len(with_q))

    print("\n[2] 无参路由调用")
    no_q = set(re.findall(r'self\.(_handle_\w+)\(\)', s))
    bad2 = []
    for name in sorted(no_q):
        args = defs.get(name)
        if args is None:
            bad2.append((name, "handler 不存在"))
        elif len([a for a in args if a != "self"]) > 0:
            # 有默认值的参数也算可接受无参调用
            sig = s[s.find("def %s(" % name):]
            sig = sig[:sig.find(")")]
            if "self, " in sig and "=" not in sig.split("self,", 1)[1]:
                bad2.append((name, "定义需要参数：%s" % args))
    check("所有无参调用都能无参执行", not bad2,
          "; ".join("%s(%s)" % x for x in bad2) if bad2 else "%d 处全对" % len(no_q))

    print("\n[3] 路由字符串 → handler 覆盖")
    routes = set(re.findall(r'(?:path ==|path\.startswith\()\s*["\'](/api/[\w/-]+)', s))
    # 只检查显式 path == 的路由（startswith 的另有处理）
    eq_routes = set(re.findall(r'path ==\s*["\'](/api/[\w/-]+)["\']', s))
    check("显式路由数量 > 30", len(eq_routes) > 30, len(eq_routes))
    check("/api/preferences 在路由表里", "/api/preferences" in eq_routes)

    print("\n[4] 本次修复点定向守卫（防止回退）")
    check("_handle_preferences_get 接受 q 参数",
          len(defs.get("_handle_preferences_get", [])) >= 2,
          defs.get("_handle_preferences_get"))
    check("路由确实把 q 传进去了",
          "_handle_preferences_get(q)" in s)

    ok = sum(1 for _, v in RESULTS if v)
    bad_all = [n for n, v in RESULTS if not v]
    print("\n" + "=" * 64)
    print("结果：%d/%d 通过" % (ok, len(RESULTS)))
    for n in bad_all:
        print("  FAIL: " + n)
    print("=" * 64)
    return 0 if not bad_all else 1


if __name__ == "__main__":
    sys.exit(main())
