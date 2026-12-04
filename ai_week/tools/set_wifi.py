#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
set_wifi.py —— 改板端 Wi-Fi 配置（只动本地 app_config.h，绝不入库）

为什么要有这个：
  改密码后手改 app_config.h 容易出错（改错行、漏引号、改到 example 模板）。
  而且改完必须重编译烧录，否则板子还连旧密码 —— 这一步最容易被忘，
  现象是"板子连不上服务器"，排查方向会跑到网络上去（复盘 §19）。

用法：
    python tools/set_wifi.py --ssid 431 --password 新密码
    python tools/set_wifi.py --server http://10.1.41.151:8000
    python tools/set_wifi.py --show          # 只看当前配置（密码打码）

安全约定：
  · 只改 firmware/main/app_config.h，**不碰** app_config.example.h（模板入库）；
  · 不打印密码明文，只打印长度；
  · 不写任何日志文件、不写 git。
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "..", "firmware", "main", "app_config.h")
TEMPLATE = os.path.join(HERE, "..", "firmware", "main", "app_config.example.h")


def read_text(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def write_text(p, s):
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(s)


def get_def(text, name):
    m = re.search(r'^#define\s+%s\s+"([^"]*)"' % name, text, re.M)
    return m.group(1) if m else None


def set_def(text, name, value):
    pat = re.compile(r'^(#define\s+%s\s+)"[^"]*"' % name, re.M)
    if not pat.search(text):
        return text, False
    return pat.sub(lambda m: m.group(1) + '"%s"' % value, text, count=1), True


def main():
    ap = argparse.ArgumentParser(description="改板端 Wi-Fi/服务器配置（只动本地文件）")
    ap.add_argument("--ssid")
    ap.add_argument("--password")
    ap.add_argument("--server")
    ap.add_argument("--device")
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()

    if not os.path.exists(CONF):
        print("找不到 %s" % CONF)
        print("先从模板复制一份：copy \"%s\" \"%s\"" % (TEMPLATE, CONF))
        return 2

    text = read_text(CONF)
    cur_ssid = get_def(text, "WIFI_SSID")
    cur_pwd = get_def(text, "WIFI_PASSWORD") or ""
    cur_srv = get_def(text, "SERVER_URL")
    cur_dev = get_def(text, "DEVICE_ID")

    if a.show or not any([a.ssid, a.password, a.server, a.device]):
        print("当前配置（%s）：" % os.path.normpath(CONF))
        print("  WIFI_SSID   = %s" % cur_ssid)
        print("  WIFI_PASSWORD = %s" % ("*" * len(cur_pwd) + "（%d 位）" % len(cur_pwd) if cur_pwd else "(空)"))
        print("  SERVER_URL  = %s" % cur_srv)
        print("  DEVICE_ID   = %s" % cur_dev)
        if not any([a.ssid, a.password, a.server, a.device]):
            print("\n没有要改的项。用 --ssid/--password/--server/--device 指定。")
        return 0

    changed = []
    for name, val in (("WIFI_SSID", a.ssid), ("WIFI_PASSWORD", a.password),
                      ("SERVER_URL", a.server), ("DEVICE_ID", a.device)):
        if val is None:
            continue
        text, ok = set_def(text, name, val)
        if not ok:
            print("⚠️ app_config.h 里找不到 #define %s，没改。" % name)
        else:
            changed.append(name)

    write_text(CONF, text)
    print("已改：%s" % ", ".join(changed) if changed else "没有改动")
    print("\n★ 下一步必须重新编译烧录，否则板子还连旧配置：")
    print('  cd ai_week/firmware')
    print('  PYTHONPATH="" "C:/Espressif/python_env/idf5.5_py3.11_env/Scripts/python.exe" '
          '../tools/run_idf.py -p COM4 flash')
    print("★ 烧完验证：curl --noproxy '*' http://<服务器IP>:8000/api/devices 看 last_seen 是否更新")
    print("★ 这个文件已被 .gitignore 忽略，不会被提交 —— 别把它复制进任何文档或截图。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
