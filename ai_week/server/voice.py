# -*- coding: utf-8 -*-
"""
voice.py —— 第 5、6 周：语音输入 → 文本任务 → 语音输出，以及澄清/停止/迟到隔离

设计边界（对照课程标准逐条）：
  * 「真实语音输入」用的是浏览器 MediaRecorder 录下的 webm/opus，
    服务端用 faster-whisper 转写。转写失败 / 空音频 → 如实写 UNRECOGNIZED，
    绝不拿上一次的文本充数（第 2 周"旧值冒充"同一条规矩）。
  * 「复用第 4 周任务处理」：识别出的文本直接交给 nl_agent.ask()，
    本模块**不**另建一套工具调用，也不绕过出口守卫。
  * 「语音播报」用 pyttsx3 → Windows SAPI（本机中文 voice: Huihui）。
    TTS 是**输出通道**，播报成功不等于任务成功，两者分开记状态。
  * 「有限多轮上下文」用 session_id + 轮次 + 版本号的显式状态机：
    - clarify：模型返回 needs_clarification 时进入 CLARIFY 态，等用户补充；
    - stop：任何阶段可停止，**立刻递增版本号**，迟到结果因版本不匹配被丢弃；
    - cancel：同 stop，但语义是"用户不要这条了"。
  * 「输入结束→首次反馈 / 任务完成」时延用服务端钟打点（不用板钟）。

★ 本模块所有状态都存在内存字典里（VOICE_SESSIONS），不做持久化：
  课程要的是"有限多轮上下文"，不是跨天记忆。服务重启即清空，符合预期。
"""

import os
import time
import threading
import wave
import io
import tempfile
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))

# ---- 状态常量（与 state machine 文档对齐）----
S_IDLE = "IDLE"
S_RECORDING = "RECORDING"
S_TRANSCRIBING = "TRANSCRIBING"
S_TASK_RUNNING = "TASK_RUNNING"
S_CLARIFY = "CLARIFY"
S_PLAYING = "PLAYING"
S_DONE = "DONE"
S_STOPPED = "STOPPED"
S_FAILED = "FAILED"

MAX_TURNS = 4          # 有限多轮：超过就回 IDLE，不无限追问
TTS_TIMEOUT_S = 20

_lock = threading.Lock()
_sessions = {}         # session_id -> dict
_model = None
_model_lock = threading.Lock()
_tts = None
_tts_lock = threading.Lock()


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="milliseconds")


# ============================================================
# 一、识别与合成（真依赖，缺了就如实报错，不造假）
# ============================================================

def asr_model(size: str = "medium"):
    """懒加载 faster-whisper。模型缓存已在本机，加载约几秒。"""
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(size, device="cpu", compute_type="int8")
        return _model


def transcribe(audio_bytes: bytes, filename: str = "voice.webm") -> dict:
    """把音频字节流转文字。失败返回 ok=False + 原因，不返回空字符串冒充。"""
    if not audio_bytes:
        return {"ok": False, "reason": "空音频（0 字节）", "state": "UNRECOGNIZED"}
    # faster-whisper 要一个有后缀的文件；用临时文件，用完即删
    suffix = os.path.splitext(filename or "")[1] or ".webm"
    fd, path = tempfile.mkstemp(suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(audio_bytes)
        model = asr_model()
        segments, info = model.transcribe(path, beam_size=5, language="zh")
        text = "".join(seg.text for seg in segments).strip()
        if not text:
            return {"ok": False, "reason": "识别结果为空（可能是静音或非语音）",
                    "state": "UNRECOGNIZED"}
        return {"ok": True, "text": text, "language": info.language,
                "duration_s": round(getattr(info, "duration", 0.0), 3),
                "model": "faster-whisper-medium", "state": "RECOGNIZED"}
    except Exception as e:                                   # noqa: BLE001
        return {"ok": False, "reason": "%s: %s" % (type(e).__name__, e),
                "state": "UNRECOGNIZED"}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def synthesize(text: str, out_wav: str) -> dict:
    """文字转语音，落 WAV 文件供网页 <audio> 播放。"""
    if not text:
        return {"ok": False, "reason": "空文本不播报", "state": "TTS_SKIPPED"}
    global _tts
    try:
        with _tts_lock:
            if _tts is None:
                import pyttsx3
                _tts = pyttsx3.init()
                # 选中文 voice（Huihui），找不到就保持默认，不假装
                for v in _tts.getProperty("voices"):
                    if "Chinese" in (v.name or "") or "Huihui" in (v.name or ""):
                        _tts.setProperty("voice", v.id)
                        break
            _tts.save_to_file(text, out_wav)
            _tts.runAndWait()
        if not os.path.exists(out_wav) or os.path.getsize(out_wav) == 0:
            return {"ok": False, "reason": "TTS 未产出音频文件", "state": "TTS_FAILED"}
        return {"ok": True, "wav_path": out_wav,
                "bytes": os.path.getsize(out_wav), "state": "TTS_READY"}
    except Exception as e:                                   # noqa: BLE001
        return {"ok": False, "reason": "%s: %s" % (type(e).__name__, e),
                "state": "TTS_FAILED"}


# ============================================================
# 二、会话状态机（第 6 周：澄清 / 停止 / 迟到隔离）
# ============================================================

def new_session(session_id: str) -> dict:
    s = {"session_id": session_id, "version": 1, "state": S_IDLE,
         "turn": 0, "pending_text": "", "history": [],
         "created_at": now_iso(), "updated_at": now_iso(),
         "timings": {}, "last_result": None}
    with _lock:
        _sessions[session_id] = s
    return dict(s)


def get_session(session_id: str) -> dict:
    with _lock:
        s = _sessions.get(session_id)
        return dict(s) if s else {}


def _update(session_id: str, **kw) -> dict:
    with _lock:
        s = _sessions.get(session_id)
        if not s:
            return {}
        s.update(kw)
        s["updated_at"] = now_iso()
        return dict(s)


def stop(session_id: str, reason: str = "user_stop") -> dict:
    """★ 停止/取消：只改状态 + 递增版本号，绝不等待在途任务。
    在途任务回来时 version 不匹配 → 被 isolate_late() 丢弃，不播报。"""
    with _lock:
        s = _sessions.get(session_id)
        if not s:
            return {"ok": False, "error": "没有这个会话"}
        if s["state"] in (S_DONE, S_STOPPED, S_FAILED):
            return {"ok": True, "already_final": True, "state": s["state"]}
        s["version"] += 1
        s["state"] = S_STOPPED
        s["updated_at"] = now_iso()
        s["stop_reason"] = reason
        return {"ok": True, "state": S_STOPPED, "version": s["version"]}


def isolate_late(session_id: str, version: int) -> bool:
    """在途结果回来时调用：版本不符 = 用户已停/已取消 → 丢弃。"""
    with _lock:
        s = _sessions.get(session_id)
        if not s:
            return False
        return s["version"] == version and s["state"] not in (S_STOPPED, S_FAILED)


def needs_clarification(result: dict) -> bool:
    """从 nl_agent 的结果里判断是否需要追问（不自己猜）。"""
    if not isinstance(result, dict):
        return False
    if result.get("needs_clarification"):
        return True
    text = str(result.get("answer") or result.get("text") or "")
    # 只在模型明确提"哪一台/请指定/请确认"时进入 CLARIFY，避免误判
    return ("哪一台" in text or "哪台" in text or "请指定" in text) and len(text) < 300


def record_timing(session_id: str, key: str, t: float) -> None:
    with _lock:
        s = _sessions.get(session_id)
        if s:
            s["timings"][key] = round(t, 3)
