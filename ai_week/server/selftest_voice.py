#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
selftest_voice.py —— 第5/6周语音链路自测

★ 重点不在"能跑通"，在"守卫抓得到坏的"：
  - 空音频必须如实失败，不许拿上一次文本充数；
  - 停止后版本号必须递增；
  - ★ 停止后的迟到结果必须被隔离（不播报、不写 last_result）—— 这是第6周核心；
  - 澄清只在明确提问时触发，不误伤正常回答。

运行：python selftest_voice.py          # 纯逻辑，不需要 ASR/TTS
      python selftest_voice.py --real   # 加真实 ASR（faster-whisper）+ TTS
"""
import os
import sys
import time
import wave
import struct
import math
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import voice  # noqa: E402

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond)))
    print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                           ("  —— " + str(detail)) if detail else ""))


def make_tone_wav(path, seconds=1.0, freq=440.0):
    """造一段纯音 WAV（不是语音，只用来验证 TTS 产物格式与文件链路）。"""
    rate = 16000
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
            for i in range(int(rate * seconds))
        )
        w.writeframes(frames)


def scene_1_empty_audio():
    print("\n[场景1] 空音频必须如实失败")
    r = voice.transcribe(b"", "empty.webm")
    check("空音频 ok=False", r.get("ok") is False, r)
    check("状态是 UNRECOGNIZED 而不是 RECOGNIZED",
          r.get("state") == "UNRECOGNIZED", r.get("state"))
    check("原因写明空音频", "空音频" in (r.get("reason") or ""), r.get("reason"))


def scene_2_stop_version():
    print("\n[场景2] 停止必须递增版本号")
    sid = "selftest-stop-%d" % int(time.time() * 1000)
    voice.new_session(sid)
    s0 = voice.get_session(sid)
    out = voice.stop(sid)
    s1 = voice.get_session(sid)
    check("stop 返回 ok", out.get("ok") is True, out)
    check("版本号 +1", s1["version"] == s0["version"] + 1,
          "%s -> %s" % (s0["version"], s1["version"]))
    check("状态变 STOPPED", s1["state"] == voice.S_STOPPED, s1["state"])
    # 重复停止不能再次递增（幂等）
    out2 = voice.stop(sid)
    s2 = voice.get_session(sid)
    check("重复停止是幂等的", s2["version"] == s1["version"], s2["version"])


def scene_3_late_isolation():
    """★ 第6周核心：用户停止后，在途结果回来不得播报。"""
    print("\n[场景3] ★ 迟到结果隔离")
    sid = "selftest-late-%d" % int(time.time() * 1000)
    voice.new_session(sid)
    s = voice.get_session(sid)
    old_v = s["version"]
    # 模拟任务在跑，用户中途停止
    voice._update(sid, state=voice.S_TASK_RUNNING)
    voice.stop(sid, reason="user_stop")
    check("★ 旧版本的迟到结果被丢弃",
          voice.isolate_late(sid, old_v) is False,
          "old_version=%d" % old_v)
    s2 = voice.get_session(sid)
    check("停止后状态仍是 STOPPED（没被迟到结果覆盖）",
          s2["state"] == voice.S_STOPPED, s2["state"])
    # 新会话的当前版本应该通过隔离
    sid2 = "selftest-live-%d" % int(time.time() * 1000)
    voice.new_session(sid2)
    cur = voice.get_session(sid2)["version"]
    check("正常在途结果不被误伤（守卫不误伤）",
          voice.isolate_late(sid2, cur) is True)


def scene_4_clarify():
    print("\n[场景4] 澄清判定不误伤")
    cases = [
        ({"needs_clarification": True}, True, "显式标记"),
        ({"answer": "库里有多台设备，你要查哪一台？"}, True, "明确反问"),
        ({"answer": "s3eye-group01 最新加速度 ax=0.6g"}, False, "正常回答不误伤"),
        ({"answer": "姿态无法判定，读数缺失。"}, False, "诚实说读不到不算澄清"),
    ]
    for res, expect, label in cases:
        check(label, voice.needs_clarification(res) is expect,
              "got=%s" % voice.needs_clarification(res))


def scene_5_tts_empty():
    print("\n[场景5] 空文本不播报")
    with tempfile.TemporaryDirectory() as d:
        r = voice.synthesize("", os.path.join(d, "x.wav"))
        check("空文本 ok=False", r.get("ok") is False, r)
        check("状态 TTS_SKIPPED", r.get("state") == "TTS_SKIPPED", r.get("state"))


def scene_real_asr():
    print("\n[真实ASR] faster-whisper 对纯音的转写")
    with tempfile.TemporaryDirectory() as d:
        wav = os.path.join(d, "tone.wav")
        make_tone_wav(wav)
        data = open(wav, "rb").read()
        r = voice.transcribe(data, "tone.wav")
        # 纯音不是语音：要么识别为空（ok=False）、要么识别出乱码都不算错，
        # 关键是**不能崩**、且结构完整。
        check("真实 ASR 调用不崩", isinstance(r, dict) and "state" in r, r)
        check("识别状态是 RECOGNIZED 或 UNRECOGNIZED 之一",
              r.get("state") in ("RECOGNIZED", "UNRECOGNIZED"), r.get("state"))


def scene_real_tts():
    print("\n[真实TTS] pyttsx3 产出 WAV")
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "hello.wav")
        r = voice.synthesize("板子最新加速度是0.6克", out)
        check("TTS ok=True", r.get("ok") is True, r)
        check("WAV 文件非空", os.path.exists(out) and os.path.getsize(out) > 44,
              os.path.getsize(out) if os.path.exists(out) else "不存在")
        if os.path.exists(out):
            with wave.open(out, "rb") as w:
                check("是合法 WAV（16bit PCM）", w.getsampwidth() in (1, 2),
                      w.getsampwidth())


def main():
    print("=" * 64)
    print("第5/6周 语音链路自测")
    print("=" * 64)
    for fn in (scene_1_empty_audio, scene_2_stop_version,
               scene_3_late_isolation, scene_4_clarify, scene_5_tts_empty):
        try:
            fn()
        except Exception as e:                              # noqa: BLE001
            check("%s 异常" % fn.__name__, False, repr(e))
    if "--real" in sys.argv:
        for fn in (scene_real_asr, scene_real_tts):
            try:
                fn()
            except Exception as e:                          # noqa: BLE001
                check("%s 异常" % fn.__name__, False, repr(e))
    ok = sum(1 for _, v in RESULTS if v)
    bad = [n for n, v in RESULTS if not v]
    print("\n" + "=" * 64)
    print("结果：%d/%d 通过" % (ok, len(RESULTS)))
    if bad:
        for n in bad:
            print("  FAIL: " + n)
    print("=" * 64)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
