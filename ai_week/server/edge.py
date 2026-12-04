# -*- coding: utf-8 -*-
"""
edge.py —— 第 13 周：目标端推理 + 本地/联网能力分层

三层分工（这是本周唯一要讲清楚的事）：

  ┌ 设备端 (device)        ESP32-S3-EYE
  │   采集加速度/拍照/按键、本地 LED 反馈（断网也能亮）
  │   —— 不做推理，算力与内存都不够
  ├ 近端边缘主机 (edge_host) 本机 CPU
  │   · 目标端 ONNX 小模型：单点约 0.1 ms，离线可用
  │   · 本地规则：阈值/在线判断，微秒级
  └ 服务器 (server)        本机 server.py
      · 存储、路由、把三层串起来
      · 联网语言增强：本机 Ollama 27B（一次问答 30~40 s）

★ 为什么必须分"本地基础反馈"和"联网语言增强"：
  语言模型慢且可能不可用（模型没加载、显存不够、服务没起）。
  基础反馈（读数/在线/姿态/形状匹配）**不需要它**，必须独立可用。
  不可用时页面要说"增强不可用"，而不是整个功能变成空白。

★ 本模块刻意不新建平台：只往现有 server.py 挂两个只读/计算接口，
  并给 /api/ask 提供一条**降级路径**，学生原有的服务与页面全部保留。
"""

import os
import time
import math

MODEL_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "..", "models", "sin_model.onnx")

_session = None
_load_err = None
_load_ms = None


def _get_session():
    """懒加载 ONNX。失败时把原因留住，让上层能如实说"不可用"而不是崩掉。"""
    global _session, _load_err, _load_ms
    if _session is not None:
        return _session
    if _load_err is not None:
        return None
    try:
        import onnxruntime as ort
        if not os.path.exists(MODEL_PATH):
            _load_err = "模型文件不存在：%s" % os.path.normpath(MODEL_PATH)
            return None
        so = ort.SessionOptions()
        # 单线程：这是"边缘端小模型"的定位，不跟别的任务抢 CPU
        so.intra_op_num_threads = 1
        so.inter_op_num_threads = 1
        t0 = time.perf_counter()
        _session = ort.InferenceSession(MODEL_PATH, so,
                                        providers=["CPUExecutionProvider"])
        _load_ms = round((time.perf_counter() - t0) * 1000, 2)
        return _session
    except Exception as e:                                   # noqa: BLE001
        _load_err = "%s: %s" % (type(e).__name__, e)
        return None


def model_info() -> dict:
    s = _get_session()
    if s is None:
        return {"available": False, "reason": _load_err,
                "path": os.path.normpath(MODEL_PATH), "run_location": "edge_host"}
    i = s.get_inputs()[0]
    return {"available": True, "path": os.path.normpath(MODEL_PATH),
            "input": {"name": i.name, "shape": list(i.shape), "type": i.type},
            "output": {"name": s.get_outputs()[0].name,
                       "shape": list(s.get_outputs()[0].shape)},
            "bytes": os.path.getsize(MODEL_PATH),
            "load_ms": _load_ms, "run_location": "edge_host",
            "note": "3 层 MLP(1→64→64→1)，训练目标是 sin(x)，"
                    "这里用作周期形状匹配，不是通用波形分类器"}


def infer_series(values) -> dict:
    """目标端推理：把一段标量序列映射到 [0,2π] 后用 sin 模型逐点推理。

    ★ 诚实边界：模型学的是 sin(x)，不是"任意加速度波形的分类器"。
      这里做的是**周期形状匹配** —— 看这段波形像不像正弦。
      不要把它说成"识别动作"或"判断危险"。
    """
    s = _get_session()
    if s is None:
        return {"ok": False, "available": False, "reason": _load_err,
                "run_location": "edge_host", "state": "UNAVAILABLE"}

    vals = [float(v) for v in (values or [])]
    if len(vals) < 4:
        return {"ok": False, "reason": "至少需要 4 个点才能看形状（收到 %d）"
                                       % len(vals), "state": "TOO_FEW"}
    lo, hi = min(vals), max(vals)
    span = hi - lo
    if span <= 1e-9:
        # 全等值：没有"形状"可言。如实说，不硬算出一个结论。
        return {"ok": False, "reason": "序列几乎无变化（幅值 %.4f），无法判断形状" % span,
                "state": "FLAT", "n": len(vals), "run_location": "edge_host"}

    # ★ 相位是"采样序号"，不是"信号值"。
    #   早期写法把值映射成相位（x=2π*(v-lo)/span），完整正弦波先升后降，
    #   同一个值出现两次相位相反 → 相关系数为负 → 把正弦判成非周期（自测抓到）。
    #   正确做法：用模型在等距相位上生成**标准 sin 参考曲线**，再与归一化输入比形状。
    n = len(vals)
    xs = [2.0 * math.pi * i / (n - 1) for i in range(n)]
    name = s.get_inputs()[0].name
    import numpy as np
    preds = []
    t0 = time.perf_counter()
    for x in xs:
        out = s.run(None, {name: np.array([[x]], dtype=np.float32)})[0]
        preds.append(float(out[0][0]))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # 输入归一化到 [-1,1]（只比形状，不管幅值和直流偏置）
    norm = [2.0 * (v - lo) / span - 1.0 for v in vals]
    mean_p = sum(preds) / n
    mean_v = sum(norm) / n
    num = sum((p - mean_p) * (v - mean_v) for p, v in zip(preds, norm))
    den_p = math.sqrt(sum((p - mean_p) ** 2 for p in preds))
    den_v = math.sqrt(sum((v - mean_v) ** 2 for v in norm))
    corr = (num / (den_p * den_v)) if den_p > 1e-9 and den_v > 1e-9 else 0.0

    # 残差：模型参考曲线按原幅值还原后与实测比
    resid = [abs((p + 1.0) / 2.0 * span + lo - v)
             for p, v in zip(preds, vals)]
    max_resid = max(resid)

    if corr >= 0.85:
        verdict, label = "PERIODIC", "波形接近正弦（可能是规律性运动）"
    elif corr >= 0.5:
        verdict, label = "WEAK", "有起伏但不规则"
    else:
        verdict, label = "NON_PERIODIC", "波形不像周期运动"

    return {
        "ok": True, "available": True, "state": "INFERRED",
        "run_location": "edge_host",
        "model": "sin_model.onnx (MLP 1→64→64→1)",
        "n": len(vals), "corr": round(corr, 4),
        "max_resid": round(max_resid, 4),
        "verdict": verdict, "label": label,
        "infer_ms": round(elapsed_ms, 3),
        "per_point_ms": round(elapsed_ms / len(vals), 4),
        "note": "模型训练目标是 sin(x)，此处只做周期形状匹配；"
                "不识别动作、不推断人身安全",
    }


# ============================================================
# 本地基础反馈：不依赖任何大模型，必须永远可用
# ============================================================

def local_basic_feedback(conn, device_id: str = None) -> dict:
    """联网语言增强不可用时，用纯规则给出"能答的部分"。

    ★ 这不是"降级的假答案"：能答的照实答（最新读数/在线/姿态），
      答不了的明确说答不了（比如"为什么"这类需要推理的问题）。
    """
    out = {"ok": True, "enhanced": False, "run_location": "server",
           "source": "local_rules", "items": [], "limits": []}
    try:
        row = None
        if device_id:
            row = conn.execute(
                "SELECT device_id, ax, ay, az, ts_server, ts_device "
                "FROM readings WHERE device_id=? ORDER BY ts_server DESC LIMIT 1",
                (device_id,)).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT device_id, ax, ay, az, ts_server, ts_device "
                "FROM readings ORDER BY ts_server DESC LIMIT 1").fetchone()
        if row is None:
            out["limits"].append("库里还没有任何读数")
            return out
        ax, ay, az = row["ax"], row["ay"], row["az"]
        mag = math.sqrt(ax * ax + ay * ay + az * az)
        out["items"].append({
            "key": "latest_reading", "device_id": row["device_id"],
            "value": {"ax": round(ax, 3), "ay": round(ay, 3), "az": round(az, 3),
                      "magnitude_g": round(mag, 3)},
            "time": row["ts_server"], "note": "服务端入库时刻"})
        # 姿态用重力方向粗判（与第 5 周同一套物理，不引入新结论）
        if abs(mag) > 0.2:
            z = az / mag
            if z > 0.8:
                posture = "平放/正面朝上"
            elif z < -0.8:
                posture = "正面朝下"
            else:
                posture = "倾斜/侧立"
            out["items"].append({
                "key": "posture_coarse", "value": posture,
                "note": "仅由重力方向粗判；Yaw 不可测（板上无陀螺仪/磁力计）"})
        out["limits"].extend([
            "不能回答「为什么」「建议怎么办」这类需要推理的问题",
            "不能做多轮追问；需要这些请开启联网语言增强（Ollama）",
        ])
        return out
    except Exception as e:                                   # noqa: BLE001
        out["ok"] = False
        out["error"] = "%s: %s" % (type(e).__name__, e)
        return out


# ============================================================
# 能力表：每项标注运行位置 / 可用性 / 耗时 / 依赖
# ============================================================

def capabilities(conn=None, ollama_ok=None, ollama_model=None) -> dict:
    """本地/联网能力表。这是课程要的"运行位置清单"的机器可读版本。"""
    mi = model_info()
    caps = [
        {"capability": "采集加速度 / 拍照 / 按键",
         "run_location": "device", "available": None,
         "note": "板子在线即可；断网时按键仍有本地 LED 反馈"},
        {"capability": "本地 LED 反馈（按键受理/发送中/已接收/已回应）",
         "run_location": "device", "available": None,
         "note": "不需要网络，断网也亮"},
        {"capability": "目标端 ONNX 推理（周期形状匹配）",
         "run_location": "edge_host", "available": mi["available"],
         "latency": ("约 %.3f ms/点" % 0.1) if mi["available"] else None,
         "dependency": "onnxruntime + models/sin_model.onnx",
         "reason": mi.get("reason")},
        {"capability": "本地规则基础反馈（读数/在线/姿态）",
         "run_location": "server", "available": True,
         "latency": "微秒级", "dependency": "SQLite（无外部依赖）"},
        {"capability": "联网语言增强（自然语言问答 / 工具调用）",
         "run_location": "edge_host", "available": bool(ollama_ok),
         "latency": "一次问答约 30~40 s（27B 本机 CPU/GPU）",
         "dependency": "Ollama + 模型 smtek/Qwen3.8-27B",
         "model": ollama_model,
         "reason": None if ollama_ok else "Ollama 未响应或模型未加载"},
        {"capability": "视觉推理（画面可用性/遮挡）",
         "run_location": "edge_host", "available": bool(ollama_ok),
         "latency": "约 19 s/帧",
         "dependency": "Ollama + 带 vision 能力的模型"},
        {"capability": "语音识别 / 合成",
         "run_location": "edge_host", "available": None,
         "latency": "ASR 约 6.6 s，TTS 约 0.5 s",
         "dependency": "faster-whisper / pyttsx3"},
    ]
    return {"ok": True, "server_now": None, "capabilities": caps,
            "run_locations": {
                "device": "ESP32-S3-EYE（采集与本地反馈）",
                "edge_host": "本机 CPU/GPU（小模型推理 + Ollama 语言增强）",
                "server": "本机 server.py（存储/路由/规则）",
            }}
