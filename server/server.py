#!/usr/bin/env python3
"""
Teams 实时翻译本地服务
- 接收 Chrome 扩展推送的 16kHz / 16-bit 单声道 PCM 音频（WebSocket）
- 用 Silero VAD 切分语音，用 faster-whisper 转写（默认本机运行）
- 用 DeepSeek API 把英文译文翻译成中文，结果实时回推给扩展
"""

import asyncio
import difflib
import io
import json
import os
import re
import threading
import time
import wave
from collections import deque
from pathlib import Path

import httpx
import numpy as np
from aiohttp import WSMsgType, web
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

# ---------- 配置 ----------
HOST = os.getenv("HOST", "127.0.0.1").strip()
PORT = int(os.getenv("PORT", "8765"))

SAMPLE_RATE = 16000

STT_PROVIDER = os.getenv("STT_PROVIDER", "local").strip().lower()  # local | cloud
WHISPER_MODEL = os.getenv("WHISPER_MODEL", "small.en").strip()
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip()
WHISPER_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8").strip()
STT_LANGUAGE = os.getenv("STT_LANGUAGE", "en").strip()  # 留空 = 自动检测
STT_PROMPT = os.getenv("STT_PROMPT", "").strip()

# 云端 STT（OpenAI 兼容的 /audio/transcriptions 接口，如硅基流动、Groq、OpenAI）
STT_API_BASE = os.getenv("STT_API_BASE", "").strip().rstrip("/")
STT_API_KEY = os.getenv("STT_API_KEY", "").strip()
STT_MODEL = os.getenv("STT_MODEL", "whisper-1").strip()

# DeepSeek 翻译
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").strip().rstrip("/")
TRANSLATE_MODEL = os.getenv("TRANSLATE_MODEL", "deepseek-chat").strip()
TARGET_LANG = os.getenv("TARGET_LANG", "简体中文").strip()

# AI 问答：识别老师提问并生成参考答案
QA_ENABLED = os.getenv("QA_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
QA_MODEL = os.getenv("QA_MODEL", "").strip() or TRANSLATE_MODEL
QA_CONTEXT_FILE = os.getenv("QA_CONTEXT_FILE", "context.md").strip()
QA_DEDUPE_S = float(os.getenv("QA_DEDUPE_S", "90"))
QA_CONTEXT_MAX_CHARS = int(os.getenv("QA_CONTEXT_MAX_CHARS", "36000"))


def _parse_speaker_list(raw: str):
    return [s.strip().lower() for s in re.split(r"[,，;；]+", raw or "") if s.strip()]


# 说话人过滤（逗号分隔，不区分大小写子串匹配；仅影响自动问答，不影响手动点击提问）
QA_ONLY_SPEAKERS = _parse_speaker_list(os.getenv("QA_ONLY_SPEAKERS", ""))
QA_IGNORE_SPEAKERS = _parse_speaker_list(os.getenv("QA_IGNORE_SPEAKERS", ""))
# 抓取 Teams 字幕模式下，同一句字幕在多少秒内不重复处理
CAPTION_DEDUPE_S = float(os.getenv("CAPTION_DEDUPE_S", "25"))

# 断句参数
SILENCE_MS = int(os.getenv("SILENCE_MS", "700"))          # 尾静音超过多久算一句结束
MAX_SEGMENT_S = float(os.getenv("MAX_SEGMENT_S", "12"))   # 一句话最长多少秒（防止一直说不停）
PARTIAL_INTERVAL = float(os.getenv("PARTIAL_INTERVAL", "1.0"))  # 临时字幕刷新间隔（秒）
CHECK_INTERVAL = 0.15                                      # 每隔多久检查一次 VAD

SILENCE_SAMPLES = int(SILENCE_MS / 1000 * SAMPLE_RATE)


# ---------- VAD ----------
def _energy_speech_bounds(audio: np.ndarray):
    """极简能量 VAD，作为 Silero 不可用时的兜底。"""
    if audio.size == 0:
        return []
    frame = 480  # 30ms
    n = audio.size // frame
    if n == 0:
        return []
    frames = audio[: n * frame].reshape(n, frame)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    if float(rms.max()) < 0.004:
        return []
    thr = max(0.006, float(np.percentile(rms, 20)) * 3.0)
    idx = np.where(rms > thr)[0]
    if idx.size == 0:
        return []
    return [(int(idx[0] * frame), int((idx[-1] + 1) * frame))]


try:
    from faster_whisper.vad import VadOptions, get_speech_timestamps as _silero_ts

    _VAD_OPTIONS = VadOptions(
        threshold=0.5,
        min_speech_duration_ms=150,
        min_silence_duration_ms=300,
        speech_pad_ms=150,
    )
    _VAD_BACKEND = "silero"

    def vad_speech(audio: np.ndarray):
        result = _silero_ts(audio, _VAD_OPTIONS)
        return [(int(item["start"]), int(item["end"])) for item in result]
except Exception as exc:  # pragma: no cover - 依赖缺失时兜底
    print("[warn] Silero VAD 不可用，使用能量 VAD：", exc)
    _VAD_BACKEND = "energy"

    def vad_speech(audio: np.ndarray):
        return _energy_speech_bounds(audio)


# ---------- 语音识别 ----------
class LocalSTT:
    name = "local"

    def __init__(self, model_name: str):
        self.model_name = model_name
        self.model = None
        self.lock = threading.Lock()
        self._load_lock = threading.Lock()

    def _ensure_model(self):
        # 延迟加载：只用「抓取 Teams 字幕」模式时不需要加载/下载 Whisper 模型
        if self.model is not None:
            return
        with self._load_lock:
            if self.model is not None:
                return
            from faster_whisper import WhisperModel

            print(f"[stt] 正在加载本地 Whisper 模型 '{self.model_name}'（首次运行会自动下载模型文件）...")
            t0 = time.time()
            self.model = WhisperModel(self.model_name, device=WHISPER_DEVICE, compute_type=WHISPER_COMPUTE)
            print(f"[stt] 模型加载完成，用时 {time.time() - t0:.1f}s")

    async def transcribe(self, audio: np.ndarray, partial: bool = False) -> str:
        return await asyncio.to_thread(self._transcribe_sync, audio, partial)

    def _transcribe_sync(self, audio: np.ndarray, partial: bool) -> str:
        kwargs = dict(
            language=STT_LANGUAGE or None,
            beam_size=1 if partial else 2,
            best_of=1,
            temperature=0.0,
            condition_on_previous_text=False,
            vad_filter=False,
            without_timestamps=True,
        )
        if STT_PROMPT:
            kwargs["initial_prompt"] = STT_PROMPT
        self._ensure_model()
        texts = []
        with self.lock:
            segments, _info = self.model.transcribe(audio, **kwargs)
            for seg in segments:
                no_speech = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
                logprob = float(getattr(seg, "avg_logprob", 0.0) or 0.0)
                if not partial and no_speech > 0.85 and logprob < -1.0:
                    continue
                text = (seg.text or "").strip()
                if text:
                    texts.append(text)
        return " ".join(texts).strip()


def _to_wav_bytes(audio: np.ndarray) -> bytes:
    pcm = np.clip(audio, -1.0, 1.0)
    pcm16 = (pcm * 32767.0).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm16.tobytes())
    return buf.getvalue()


class CloudSTT:
    name = "cloud"

    def __init__(self):
        if not STT_API_BASE or not STT_API_KEY:
            raise RuntimeError("STT_PROVIDER=cloud 时必须在 .env 中配置 STT_API_BASE 和 STT_API_KEY")
        self.model_name = STT_MODEL
        self.client = httpx.AsyncClient(timeout=60.0)

    async def transcribe(self, audio: np.ndarray, partial: bool = False) -> str:
        data = {"model": STT_MODEL, "response_format": "json"}
        if STT_LANGUAGE:
            data["language"] = STT_LANGUAGE
        if partial:
            data["temperature"] = "0"
        try:
            resp = await self.client.post(
                f"{STT_API_BASE}/audio/transcriptions",
                headers={"Authorization": f"Bearer {STT_API_KEY}"},
                data=data,
                files={"file": ("audio.wav", _to_wav_bytes(audio), "audio/wav")},
            )
            resp.raise_for_status()
            payload = resp.json()
            return (payload.get("text") or "").strip()
        except Exception as exc:
            print("[stt-cloud] 识别失败:", exc)
            return ""


# ---------- 翻译 ----------
class Translator:
    def __init__(self):
        self.enabled = bool(DEEPSEEK_API_KEY)
        self.target = TARGET_LANG
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=5.0)) if self.enabled else None
        self.system_prompt = (
            f"你是专业的会议同声传译。把用户发来的会议发言翻译成{self.target}，"
            "保持口语自然、简洁、准确。只输出译文，不要解释，不要加引号或前缀。"
            "人名、公司名、产品名、缩写可以保留英文原文。"
        )
        if not self.enabled:
            print("[translate] 未配置 DEEPSEEK_API_KEY，将只返回英文原文。")

    async def translate(self, text: str) -> str:
        if not self.enabled or not text.strip():
            return ""
        try:
            resp = await self.client.post(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": TRANSLATE_MODEL,
                    "messages": [
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": text},
                    ],
                    "temperature": 0.3,
                    "max_tokens": 300,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return (data["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            print("[translate] DeepSeek 请求失败:", exc)
            return ""

    async def translate_stream(self, text: str):
        """流式翻译：按增量 yield 累计译文，让悬浮窗更早显示译文。失败时回退普通请求。"""
        if not self.enabled or not text.strip():
            return
        headers = {
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": TRANSLATE_MODEL,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": text},
            ],
            "temperature": 0.3,
            "max_tokens": 300,
            "stream": True,
        }
        accumulated = ""
        try:
            async with self.client.stream("POST", f"{DEEPSEEK_BASE_URL}/chat/completions", headers=headers, json=payload) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    piece = (choices[0].get("delta") or {}).get("content")
                    if piece:
                        accumulated += piece
                        yield accumulated
        except Exception as exc:
            print("[translate] 流式请求失败，回退普通请求:", exc)
            if accumulated:
                yield accumulated
                return
            fallback = await self.translate(text)
            if fallback:
                yield fallback
            return
        if not accumulated:
            fallback = await self.translate(text)
            if fallback:
                yield fallback


# ---------- AI 问答 ----------
QUESTION_STARTERS = re.compile(
    r"^(?:(?:so|and|but|ok|okay|now|well|then|also|next|actually|basically|quick(?:ly)?|first(?:ly)?|second(?:ly)?|third(?:ly)?|finally|just)\s*[,，:]?\s*)*"
    r"(?:what|why|how|when|where|who|whom|whose|which|do|does|did|can|could|would|should|is|are|am|was|were|"
    r"have|has|had|will|may|might|explain|describe|define|compare|contrast|discuss|elaborate|clarify|justify|"
    r"show\s+(?:me|us)|demonstrate|tell\s+(?:me|us)|walk\s+(?:me|us)\s+through|give\s+(?:me|us)\s+an?\s+example|"
    r"talk\s+(?:me|us)\s+through|mind\s+(?:explaining|telling|sharing)|any\s+(?:reason|thoughts|ideas|plan|plans|difference)|"
    r"what\s+(?:about|if)|how\s+about|speaking\s+of|regarding|about\s+(?:the|your)|in\s+terms\s+of|"
    r"let(?:'s|\s+us)\s+(?:talk|hear)\s+about|i(?:'d|\s+would)\s+like\s+to\s+(?:know|ask|hear)|"
    r"i\s*(?:'m|am)?\s*(?:curious|wondering)|i\s+wonder|we\s*(?:'re|are)?\s*(?:curious|wondering))\b",
    re.IGNORECASE,
)
# 句中常见提问/追问信号（解决“先铺垫再提问”且 Teams 自动字幕漏打问号的情况）
QUESTION_INLINE = re.compile(
    r"(?:[,;:]\s*(?:why|how|what|when|where|who|which)\b|"
    r"\b(?:could\s+you|can\s+you|would\s+you|do\s+you|did\s+you|have\s+you|are\s+you|"
    r"tell\s+(?:me|us)|walk\s+(?:me|us)\s+through|explain\s+(?:how|why|what|the|your)|"
    r"elaborate\s+on|clarify|justify|any\s+reason|what\s+about|how\s+about|what\s+if|"
    r"i\s*(?:'m|am)?\s*curious|i\s+wonder|i(?:'d|\s+would)\s+like\s+to\s+(?:know|ask))\b|"
    r"\b(?:is\s+that\s+(?:right|correct|true)|right|correct)\s*\??$)",
    re.IGNORECASE,
)
# 白名单老师发言时放宽命中的常见答辩追问关键词
TEACHER_PROBE_RE = re.compile(
    r"\b(?:limitation|limitations|future\s+work|testing|tested|verify|verified|security|privacy|pdpa|"
    r"database|firestore|firebase|supabase|flutter|react\s+native|architecture|mvvm|transaction|"
    r"concurrent|concurrency|oversell|scalability|cost|spark|blaze|android|ios|qr|pickup|"
    r"contribution|role|gap|compare|comparison|difference|why|how|what|explain|clarify|concern|issue|risk)\b",
    re.IGNORECASE,
)
NOISE_QUESTION_RE = re.compile(
    r"^(?:can\s+(?:you|everyone|anybody|anyone)\s+(?:hear|see)\s+(?:me|us|my\s+screen|the\s+screen|my\s+slides?|the\s+slides?)|"
    r"is\s+(?:my|the)\s+(?:screen|slide|slides|audio|mic)\s+(?:visible|working|clear|on)|"
    r"are\s+you\s+there|everyone\s+(?:with\s+me|okay|good)|"
    r"all\s+good|alright|right|okay|ok|yes|no|yeah|yep|nope|hmm+|uh+|um+|so\s+yeah|"
    r"does\s+that\s+make\s+sense|is\s+that\s+clear|make\s+sense|any\s+questions(?:\s+so\s+far)?|"
    r"any\s+other\s+questions|got\s+it|you\s+get\s+it|am\s+i\s+audible|"
    r"thank\s+you(?:\s+(?:so|very)\s+much)?|thanks(?:\s+a\s+lot)?|good\s+(?:morning|afternoon|evening)|hello|hi\s+everyone)\s*[?.!！？。]*$",
    re.IGNORECASE,
)


def speaker_allows_auto_qa(speaker: str):
    """返回 (是否允许自动问答, 是否命中优先老师白名单)。"""
    spk = " ".join(str(speaker or "").split()).strip().lower()
    if not spk:
        # 音频模式或字幕未能解析出说话人时不误拦
        return True, False
    for ignored in QA_IGNORE_SPEAKERS:
        if ignored in spk:
            return False, False
    if QA_ONLY_SPEAKERS:
        for allowed in QA_ONLY_SPEAKERS:
            if allowed in spk:
                return True, True
        return False, False
    return True, False


def looks_like_question(text: str, relaxed: bool = False) -> bool:
    """本地快速初筛：明显不是问句的句子直接跳过 LLM，降低延迟与成本。"""
    t = " ".join(str(text or "").split()).strip()
    if len(t) < 3:
        return False
    if NOISE_QUESTION_RE.match(t):
        return False
    for sent in re.split(r"(?<=[?.!])\s+", t):
        s = sent.strip()
        if len(s) < 3 or NOISE_QUESTION_RE.match(s):
            continue
        if "?" in s:
            return True
        if QUESTION_STARTERS.match(s):
            return True
        if QUESTION_INLINE.search(s):
            return True
    if relaxed and len(t.split()) >= 5 and TEACHER_PROBE_RE.search(t):
        return True
    return False


def _parse_json_object(content: str):
    """从模型输出里提取 JSON 对象（兜底用）。"""
    if not content:
        return None
    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except Exception:
            return None
    return None


_QA_TAG_RE = re.compile(
    r"^\s*(?:[-•*]\s*)?(?:\*{1,2})?(IS_QUESTION|Q_EN|Q_ZH|A_ZH|A_EN)(?:\*{1,2})?\s*[:：]\s*(?:\*{1,2})?(.*)$",
    re.IGNORECASE,
)
_QA_TAG_NAMES = ("IS_QUESTION", "Q_EN", "Q_ZH", "A_ZH", "A_EN")


def _looks_like_partial_tag(line: str) -> bool:
    """判断尚未换行的行首是否可能是标签名片段（如 'A_E'），避免闪烁暴露标签。"""
    cleaned = line.lstrip(" \t*-•").upper()
    if not cleaned:
        return True
    if len(cleaned) > 16:
        return False
    cleaned_no_star = cleaned.replace("*", "")
    for name in _QA_TAG_NAMES:
        if name.startswith(cleaned_no_star) or (cleaned_no_star.startswith(name) and len(cleaned_no_star) <= len(name) + 2):
            return True
    return False


class QAStreamParser:
    """增量解析流式分段文本：IS_QUESTION / Q_ZH / A_ZH / A_EN / Q_EN。"""

    def __init__(self, force_yes: bool = False):
        self.force_yes = force_yes
        self.completed_lines = []
        self.cur_line = ""
        self.raw = ""

    def feed(self, chunk: str):
        if not chunk:
            return self.snapshot(final=False)
        self.raw += chunk
        combined = self.cur_line + chunk
        parts = combined.split("\n")
        if len(parts) > 1:
            self.completed_lines.extend(parts[:-1])
            self.cur_line = parts[-1]
        else:
            self.cur_line = combined
        return self.snapshot(final=False)

    def finish(self):
        snap = self.snapshot(final=True)
        # 极端兜底：如果模型无视指令输出了 JSON，尝试 JSON 解析
        if (
            snap["status"] == "unknown"
            and not (snap["question_zh"] or snap["answer_zh"] or snap["answer_en"])
            and "{" in self.raw
        ):
            obj = _parse_json_object(self.raw)
            if isinstance(obj, dict):
                is_q = obj.get("is_question")
                if self.force_yes or is_q is True or str(is_q).lower() in ("true", "yes"):
                    snap["status"] = "yes"
                elif is_q is False or str(is_q).lower() in ("false", "no"):
                    snap["status"] = "no"
                snap["question_en"] = str(obj.get("question_en") or "").strip()
                snap["question_zh"] = str(obj.get("question_zh") or "").strip()
                snap["answer_zh"] = str(obj.get("answer_zh") or "").strip()
                snap["answer_en"] = str(obj.get("answer_en") or "").strip()
        if self.force_yes and snap["status"] == "unknown":
            snap["status"] = "yes"
        return snap

    def snapshot(self, final: bool = False):
        status = "yes" if self.force_yes else "unknown"
        fields = {"Q_EN": [], "Q_ZH": [], "A_ZH": [], "A_EN": []}
        section = None

        lines = list(self.completed_lines)
        tail = self.cur_line
        if final and tail:
            lines.append(tail)
            tail = ""

        for raw_line in lines:
            stripped = raw_line.strip()
            if stripped.startswith("```"):
                continue
            m = _QA_TAG_RE.match(raw_line)
            if m:
                tag = m.group(1).upper()
                val = m.group(2).strip()
                if val.endswith("**") and not val.startswith("**"):
                    val = val[:-2].strip()
                if tag == "IS_QUESTION":
                    section = None
                    if not self.force_yes:
                        low = val.lower()
                        if low.startswith(("no", "false", "否")):
                            status = "no"
                        elif low.startswith(("yes", "true", "是")):
                            status = "yes"
                else:
                    if status == "unknown":
                        status = "yes"
                    section = tag
                    if val:
                        fields[section].append(val)
            elif section is not None:
                if stripped or fields[section]:
                    fields[section].append(raw_line.rstrip())

        # 处理尚未换行的末尾片段，实现真正的逐词流式更新
        if tail and not tail.strip().startswith("```"):
            m = _QA_TAG_RE.match(tail)
            if m:
                tag = m.group(1).upper()
                val = m.group(2).lstrip()
                if tag == "IS_QUESTION":
                    if not self.force_yes:
                        low = val.strip().lower()
                        if low in ("no", "false", "否") or low.startswith(("no ", "no.", "false ")):
                            status = "no"
                        elif low in ("yes", "true", "是") or low.startswith(("yes ", "yes.", "true ")):
                            status = "yes"
                else:
                    if status == "unknown":
                        status = "yes"
                    if val:
                        fields[tag].append(val)
            elif section is not None and not _looks_like_partial_tag(tail):
                fields[section].append(tail)

        return {
            "status": status,
            "question_en": "\n".join(fields["Q_EN"]).strip(),
            "question_zh": "\n".join(fields["Q_ZH"]).strip(),
            "answer_zh": "\n".join(fields["A_ZH"]).strip(),
            "answer_en": "\n".join(fields["A_EN"]).strip(),
        }


class QAAssistant:
    """单次流式调用完成：判定提问 + 问题翻译 + 中英文参考答案。
    静态课程/项目背景前置在 system 消息中，最大化命中 DeepSeek 自动前缀缓存（Prompt Caching）。
    """

    def __init__(self):
        self.enabled = bool(DEEPSEEK_API_KEY) and QA_ENABLED
        self.model = QA_MODEL
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=5.0)) if self.enabled else None
        self.course_context = ""
        self.context_files = []
        if self.enabled and QA_CONTEXT_FILE:
            raw_files = [f.strip() for f in re.split(r"[,，;；]+", QA_CONTEXT_FILE) if f.strip()]
            chunks = []
            for raw_name in raw_files:
                path = Path(raw_name)
                if not path.is_absolute():
                    path = BASE_DIR / path
                try:
                    if path.is_file():
                        content = path.read_text(encoding="utf-8").strip()
                        if content:
                            chunks.append(content)
                            self.context_files.append(path.name)
                except Exception as exc:
                    print(f"[qa] 读取背景文件 {raw_name} 失败:", exc)
            if chunks:
                joined = "\n\n---\n\n".join(chunks)
                if len(joined) > QA_CONTEXT_MAX_CHARS:
                    print(f"[qa] 提示：背景总字数 {len(joined)} 超过上限 {QA_CONTEXT_MAX_CHARS}，已截断（可在 .env 调大 QA_CONTEXT_MAX_CHARS）")
                self.course_context = joined[:QA_CONTEXT_MAX_CHARS]
                print(f"[qa] 已加载背景文件: {', '.join(self.context_files)}（共 {len(self.course_context)} 字）")

        base_system = (
            "你是一位博学、善于讲解的课堂助教，正在实时协助学生回答老师/评委的提问。\n"
            "你会收到模式说明、最近几句发言上下文，以及最新/指定的一句话。\n\n"
            "【输出格式（必须严格遵守，不要用 JSON、不要用代码块、不要输出多余前后缀）】\n"
            "如果是【自动检测】模式且最新一句不是需要回答的真实提问（例如只是陈述、过渡，或设备/口头禅如 Can you hear me / Can you see my screen / Right / Okay / Does that make sense / Any questions），只输出一行：\n"
            "IS_QUESTION: no\n\n"
            "如果是真实提问（包括老师提问、设问、答辩评委追问/质疑），或者是【手动回答】模式，请按以下顺序逐行输出：\n"
            "IS_QUESTION: yes\n"
            "Q_ZH: 问题的准确中文翻译（若最新一句承接上一句，请译出完整问题）\n"
            "A_ZH: 简体中文参考答案（150 字以内，先一句话结论再给关键理由或分点 1. 2. 3.）\n"
            "A_EN: 自然口语化的英文参考答案（100 词以内，像学生在课堂/答辩中直接口头回答）\n"
            "Q_EN: （可选；仅当最新一句需要与上一句合并成完整英文问题时才输出这一行，否则省略）\n\n"
            "【回答要求】\n"
            "1. 回答必须优先依据下方课程/项目背景及演示文稿（PPT）中的事实（页码、数据、需求编号、技术选型、安全规则、测试数据、团队分工、Live Demo 步骤、已完成/未完成限制等），绝不编造背景里没有的数字或结论。\n"
            "2. 如果老师/评委提到具体 PPT 页码（如 Slide 3 / Slide 12 / Slide 15）或某页图表/挑战/Demo 步骤，请结合对应页的内容精准作答。\n"
            "3. 项目展示/答辩场景下，用项目成员的第一人称口吻回答；不确定的地方明确说明是假设或未来工作。\n"
            "4. 不要提及自己是 AI，不要输出规定标签以外的说明。"
        )
        # 静态项目背景固定放在 system 消息末尾，保证自动与手动问答共用同一静态前缀以命中 Prompt Cache
        if self.course_context:
            self.system_prompt = f"{base_system}\n\n【课程/项目背景信息】\n{self.course_context}"
        else:
            self.system_prompt = base_system

    def _build_user_message(self, context_lines, latest: str, speaker: str = "", force: bool = False) -> str:
        parts = []
        if force:
            parts.append("模式：手动回答（用户主动点击了回答，请务必直接输出 IS_QUESTION: yes 并给出 Q_ZH、A_ZH、A_EN）")
        else:
            parts.append("模式：自动检测（先判断是否需要回答；不是问题则只输出 IS_QUESTION: no 并立即结束）")
        if context_lines:
            parts.append("最近课堂发言：")
            parts.extend(f"- {line}" for line in context_lines)
        who = f"（说话人：{speaker}）" if speaker else ""
        label = "指定句子" if force else "最新一句"
        parts.append(f"\n{label}{who}：{latest}")
        return "\n".join(parts)

    async def _chat_text(self, user: str, max_tokens: int = 750, temperature: float = 0.3) -> str:
        try:
            resp = await self.client.post(
                f"{DEEPSEEK_BASE_URL}/chat/completions",
                headers={
                    "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": False,
                },
            )
            resp.raise_for_status()
            return (resp.json()["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            print("[qa] DeepSeek 非流式请求失败:", exc)
            return ""

    async def respond_stream(self, context_lines, latest: str, speaker: str = "", force: bool = False):
        """流式生成问答：yield {"event": "no" | "delta" | "done", ...}。"""
        if not self.enabled:
            return
        user = self._build_user_message(context_lines, latest, speaker=speaker, force=force)
        headers = {
            "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": user},
            ],
            "temperature": 0.3,
            "max_tokens": 750,
            "stream": True,
        }
        parser = QAStreamParser(force_yes=force)
        last_emit = 0.0
        last_sent_tuple = None
        stream_failed = False

        try:
            async with self.client.stream(
                "POST", f"{DEEPSEEK_BASE_URL}/chat/completions", headers=headers, json=payload
            ) as resp:
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    choices = obj.get("choices") or []
                    if not choices:
                        continue
                    piece = (choices[0].get("delta") or {}).get("content")
                    if not piece:
                        continue
                    snap = parser.feed(piece)
                    if not force and snap["status"] == "no":
                        yield {"event": "no"}
                        return
                    if snap["status"] == "yes" and (
                        snap["question_zh"] or snap["answer_zh"] or snap["answer_en"] or snap["question_en"]
                    ):
                        tup = (snap["question_en"], snap["question_zh"], snap["answer_zh"], snap["answer_en"])
                        now = time.monotonic()
                        if tup != last_sent_tuple and (last_sent_tuple is None or now - last_emit >= 0.08):
                            last_emit = now
                            last_sent_tuple = tup
                            yield {"event": "delta", **snap}
        except Exception as exc:
            print("[qa] 流式请求失败，尝试回退普通请求:", exc)
            stream_failed = True

        snap = parser.finish()
        if (stream_failed or not parser.raw.strip()) and not (snap["question_zh"] or snap["answer_zh"] or snap["answer_en"]):
            fallback_text = await self._chat_text(user)
            if fallback_text:
                fb_parser = QAStreamParser(force_yes=force)
                fb_parser.feed(fallback_text)
                snap = fb_parser.finish()

        if not force and snap["status"] == "no":
            yield {"event": "no"}
            return
        yield {"event": "done", **snap}


# ---------- 连接会话 ----------
class Session:
    def __init__(self, ws: web.WebSocketResponse, stt, translator: Translator, qa: QAAssistant):
        self.ws = ws
        self.stt = stt
        self.translator = translator
        self.qa = qa
        self.buf = np.zeros(0, dtype=np.float32)
        self.next_id = 1
        self.partial_len = 0
        self.partial_text = ""
        self.last_check = 0.0
        self.ws_closed = False
        self.tasks = set()
        self.history = deque(maxlen=8)
        self.last_subtitle = ("", "")
        self.qa_auto_enabled = True
        self.qa_queue = asyncio.Queue()
        self.qa_worker_task = None
        self.next_qa_id = 1
        self.last_question_norm = ""
        self.last_question_ts = 0.0

    async def send(self, payload: dict):
        if self.ws_closed:
            return
        try:
            await self.ws.send_str(json.dumps(payload, ensure_ascii=False))
        except Exception:
            self.ws_closed = True

    async def on_audio(self, data: bytes):
        pcm = np.frombuffer(data, dtype=np.int16)
        if pcm.size == 0:
            return
        self.buf = np.concatenate([self.buf, pcm.astype(np.float32) / 32768.0])
        await self.maybe_process(flush=False)

    async def maybe_process(self, flush: bool = False):
        if self.buf.size == 0:
            return
        now = time.monotonic()
        if not flush:
            if now - self.last_check < CHECK_INTERVAL:
                return
            if self.buf.size < int(0.35 * SAMPLE_RATE):
                return
        self.last_check = now

        speech = await asyncio.to_thread(vad_speech, self.buf)
        if not speech:
            # 全是静音：只保留最近 0.3s，避免缓冲区无限增长
            if self.buf.size > int(1.0 * SAMPLE_RATE):
                self.buf = self.buf[-int(0.3 * SAMPLE_RATE):].copy()
                self.partial_len = 0
                self.partial_text = ""
            return

        speech_start, last_end = speech[0][0], speech[-1][1]
        trailing = self.buf.size - last_end
        speech_dur = (last_end - speech_start) / SAMPLE_RATE

        should_final = flush or trailing >= SILENCE_SAMPLES or speech_dur >= MAX_SEGMENT_S
        if should_final:
            audio = self.buf[:last_end].copy()
            self.buf = self.buf[last_end:].copy() if trailing > 0 and not flush else np.zeros(0, dtype=np.float32)
            self.partial_len = 0
            self.partial_text = ""
            if audio.size >= int(0.2 * SAMPLE_RATE):
                text = await self.stt.transcribe(audio, partial=False)
                if text:
                    await self.emit_final(text)
            return

        # 说话尚未结束：每隔约 1 秒给一次临时字幕
        if (
            self.buf.size - self.partial_len >= int(PARTIAL_INTERVAL * SAMPLE_RATE)
            and speech_dur >= 0.7
        ):
            self.partial_len = self.buf.size
            text = await self.stt.transcribe(self.buf[speech_start:last_end], partial=True)
            if text and text != self.partial_text:
                self.partial_text = text
                await self.send(
                    {
                        "type": "subtitle",
                        "id": -1,
                        "text": text,
                        "translation": "",
                        "final": False,
                    }
                )

    async def emit_final(self, text: str, speaker: str = ""):
        sid = self.next_id
        self.next_id += 1
        label = f"{speaker}: {text}" if speaker else text
        print(f"[{time.strftime('%H:%M:%S')}] {label}", flush=True)
        payload = {"type": "subtitle", "id": sid, "text": text, "translation": "", "final": True}
        if speaker:
            payload["speaker"] = speaker
        self.last_subtitle = (text, speaker)
        await self.send(payload)
        if self.translator.enabled:
            task = asyncio.create_task(self.translate_and_emit(sid, text))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        if self.qa.enabled:
            self.history.append(label)
            if self.qa_auto_enabled:
                self.qa_queue.put_nowait((list(self.history), text, speaker))

    async def translate_and_emit(self, sid: int, text: str):
        accumulated = ""
        last_sent = 0.0
        try:
            async for chunk in self.translator.translate_stream(text):
                accumulated = chunk
                now = time.monotonic()
                if now - last_sent >= 0.08:
                    last_sent = now
                    await self.send(
                        {"type": "translation", "id": sid, "translation": accumulated, "partial": True}
                    )
        except Exception as exc:
            print("[translate] 流式输出异常:", exc)
        if accumulated:
            await self.send({"type": "translation", "id": sid, "translation": accumulated, "partial": False})
        elif self.translator.enabled:
            # 流式完全没产出时的兜底
            translation = await self.translator.translate(text)
            if translation:
                await self.send({"type": "translation", "id": sid, "translation": translation, "partial": False})

    async def qa_worker(self):
        while True:
            context, latest, speaker = await self.qa_queue.get()
            try:
                await self.handle_qa(context, latest, speaker)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print("[qa] 处理失败:", exc)

    async def handle_qa(self, context, latest: str, speaker: str = ""):
        if not self.qa_auto_enabled:
            return
        allowed, is_priority = speaker_allows_auto_qa(speaker)
        if not allowed:
            return
        # 1) 本地启发式快速过滤：陈述句/口头禅直接跳过，不调用 LLM
        if not looks_like_question(latest, relaxed=is_priority):
            return
        norm = re.sub(r"[^a-z0-9]+", "", latest.lower())
        now = time.monotonic()
        if self.last_question_norm and now - self.last_question_ts < QA_DEDUPE_S:
            ratio = difflib.SequenceMatcher(None, norm, self.last_question_norm).ratio()
            if ratio >= 0.72 or norm in self.last_question_norm or self.last_question_norm in norm:
                return
        self.last_question_norm = norm
        self.last_question_ts = now

        qid = self.next_qa_id
        self.next_qa_id += 1
        q_en_initial = latest.strip()
        # 2) 立即推送候选问题，随后流式补齐问题翻译与中英文答案
        who = f"({speaker}) " if speaker else ""
        print(f"[{time.strftime('%H:%M:%S')}] [提问候选] {who}{q_en_initial}", flush=True)
        await self.send(
            {
                "type": "qa",
                "event": "question",
                "id": qid,
                "manual": False,
                "speaker": speaker,
                "question_en": q_en_initial,
                "question_zh": "",
            }
        )
        await self._stream_qa_answer(
            qid=qid,
            context=context,
            latest=latest,
            speaker=speaker,
            q_en_initial=q_en_initial,
            force=False,
            dedupe_norm=norm,
        )

    async def handle_qa_manual(self, text: str = "", speaker: str = ""):
        if not self.qa.enabled:
            return
        target_text = " ".join(str(text or "").split()).strip()
        target_speaker = str(speaker or "").strip()
        if not target_text:
            target_text, target_speaker = self.last_subtitle
        if not target_text:
            return
        qid = self.next_qa_id
        self.next_qa_id += 1
        context = list(self.history)
        if not context or target_text not in context[-1]:
            label = f"{target_speaker}: {target_text}" if target_speaker else target_text
            context.append(label)
        who = f"({target_speaker}) " if target_speaker else ""
        print(f"[{time.strftime('%H:%M:%S')}] [手动问答] {who}{target_text}", flush=True)
        await self.send(
            {
                "type": "qa",
                "event": "question",
                "id": qid,
                "manual": True,
                "speaker": target_speaker,
                "question_en": target_text,
                "question_zh": "",
            }
        )
        await self._stream_qa_answer(
            qid=qid,
            context=context,
            latest=target_text,
            speaker=target_speaker,
            q_en_initial=target_text,
            force=True,
            dedupe_norm="",
        )

    async def _stream_qa_answer(
        self,
        qid: int,
        context,
        latest: str,
        speaker: str,
        q_en_initial: str,
        force: bool,
        dedupe_norm: str,
    ):
        final_snap = None
        async for ev in self.qa.respond_stream(context, latest, speaker=speaker, force=force):
            etype = ev.get("event")
            if etype == "no":
                if dedupe_norm and self.last_question_norm == dedupe_norm:
                    self.last_question_norm = ""
                await self.send({"type": "qa", "event": "dismiss", "id": qid})
                return
            if etype == "delta":
                await self.send(
                    {
                        "type": "qa",
                        "event": "delta",
                        "id": qid,
                        "manual": force,
                        "speaker": speaker,
                        "question_en": ev.get("question_en") or q_en_initial,
                        "question_zh": ev.get("question_zh") or "",
                        "answer_zh": ev.get("answer_zh") or "",
                        "answer_en": ev.get("answer_en") or "",
                    }
                )
            elif etype == "done":
                final_snap = ev

        if not final_snap or (not force and final_snap.get("status") == "no"):
            if dedupe_norm and self.last_question_norm == dedupe_norm:
                self.last_question_norm = ""
            await self.send({"type": "qa", "event": "dismiss", "id": qid})
            return

        q_en = (final_snap.get("question_en") or "").strip() or q_en_initial
        q_zh = (final_snap.get("question_zh") or "").strip()
        answer_zh = (final_snap.get("answer_zh") or "").strip()
        answer_en = (final_snap.get("answer_en") or "").strip()
        if not (q_zh or answer_zh or answer_en):
            if force:
                await self.send(
                    {
                        "type": "qa",
                        "event": "answer",
                        "id": qid,
                        "manual": True,
                        "speaker": speaker,
                        "question_en": q_en,
                        "question_zh": "",
                        "answer_zh": "",
                        "answer_en": "",
                    }
                )
            else:
                if dedupe_norm and self.last_question_norm == dedupe_norm:
                    self.last_question_norm = ""
                await self.send({"type": "qa", "event": "dismiss", "id": qid})
            return

        print(f"[{time.strftime('%H:%M:%S')}] [答案] {(answer_zh or answer_en or q_zh)[:60]}", flush=True)
        await self.send(
            {
                "type": "qa",
                "event": "answer",
                "id": qid,
                "manual": force,
                "speaker": speaker,
                "question_en": q_en,
                "question_zh": q_zh,
                "answer_zh": answer_zh,
                "answer_en": answer_en,
            }
        )

    async def handle_control_cmd(self, cmd: dict) -> bool:
        """处理前端发来的控制命令；返回 True 表示已消费。"""
        ctype = cmd.get("type")
        if ctype == "qa_toggle":
            self.qa_auto_enabled = bool(cmd.get("enabled", True))
            print(f"[qa] 自动问答已{'开启' if self.qa_auto_enabled else '暂停'}", flush=True)
            return True
        if ctype == "manual_qa":
            if self.qa.enabled:
                task = asyncio.create_task(
                    self.handle_qa_manual(cmd.get("text") or "", cmd.get("speaker") or "")
                )
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
            return True
        if ctype == "ping":
            await self.send({"type": "pong"})
            return True
        return False

    async def run(self):
        if self.qa.enabled:
            self.qa_worker_task = asyncio.create_task(self.qa_worker())
        try:
            async for msg in self.ws:
                if msg.type == WSMsgType.BINARY:
                    await self.on_audio(msg.data)
                elif msg.type == WSMsgType.TEXT:
                    try:
                        cmd = json.loads(msg.data)
                    except Exception:
                        continue
                    if await self.handle_control_cmd(cmd):
                        continue
                    if cmd.get("type") == "stop":
                        await self.maybe_process(flush=True)
                        break
            await self.maybe_process(flush=True)
        finally:
            if self.qa_worker_task:
                self.qa_worker_task.cancel()


class CaptionSession(Session):
    """抓取 Teams 自带字幕模式：浏览器把字幕句子以 JSON 发过来，不需要音频识别。"""

    def __init__(self, ws: web.WebSocketResponse, translator: Translator, qa: QAAssistant):
        super().__init__(ws, None, translator, qa)
        self.recent_captions = {}

    async def on_caption(self, text: str, speaker: str = ""):
        norm = re.sub(r"\s+", " ", text).strip().lower()
        if len(norm) < 2:
            return
        now = time.monotonic()
        last_ts = self.recent_captions.get(norm)
        if last_ts is not None and now - last_ts < CAPTION_DEDUPE_S:
            return
        self.recent_captions[norm] = now
        if len(self.recent_captions) > 80:
            self.recent_captions = {
                k: v for k, v in self.recent_captions.items() if now - v < CAPTION_DEDUPE_S * 2
            }
        await self.emit_final(text, speaker)

    async def run(self):
        if self.qa.enabled:
            self.qa_worker_task = asyncio.create_task(self.qa_worker())
        try:
            async for msg in self.ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        cmd = json.loads(msg.data)
                    except Exception:
                        continue
                    if await self.handle_control_cmd(cmd):
                        continue
                    ctype = cmd.get("type")
                    if ctype == "caption":
                        text = " ".join(str(cmd.get("text") or "").split()).strip()
                        speaker = str(cmd.get("speaker") or "").strip()
                        if text:
                            await self.on_caption(text, speaker)
                    elif ctype == "stop":
                        break
        finally:
            if self.qa_worker_task:
                self.qa_worker_task.cancel()


# ---------- HTTP / WebSocket ----------
def health(request: web.Request):
    stt = request.app["stt"]
    translator: Translator = request.app["translator"]
    qa: QAAssistant = request.app["qa"]
    body = {
        "ok": True,
        "stt": stt.name,
        "model": stt.model_name,
        "source": STT_LANGUAGE or "auto",
        "target": TARGET_LANG,
        "translate": translator.enabled,
        "qa": qa.enabled,
        "qa_only_speakers": QA_ONLY_SPEAKERS,
        "qa_ignore_speakers": QA_IGNORE_SPEAKERS,
        "qa_context_files": qa.context_files,
        "qa_context_chars": len(qa.course_context),
        "vad": _VAD_BACKEND,
    }
    return web.json_response(body, headers={"Access-Control-Allow-Origin": "*"})


async def ws_handler(request: web.Request):
    stt = request.app["stt"]
    translator: Translator = request.app["translator"]
    qa: QAAssistant = request.app["qa"]
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=2 * 1024 * 1024)
    await ws.prepare(request)
    session = Session(ws, stt, translator, qa)
    await session.send(
        {
            "type": "ready",
            "stt": stt.name,
            "source": STT_LANGUAGE or "auto",
            "target": TARGET_LANG,
            "translate": translator.enabled,
            "qa": qa.enabled,
        }
    )
    try:
        await session.run()
    except Exception as exc:
        print("[ws] 会话异常:", exc)
    finally:
        session.ws_closed = True
        if session.qa_worker_task:
            session.qa_worker_task.cancel()
        for task in list(session.tasks):
            task.cancel()
        if not ws.closed:
            await ws.close()
    return ws


async def caption_ws_handler(request: web.Request):
    translator: Translator = request.app["translator"]
    qa: QAAssistant = request.app["qa"]
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=2 * 1024 * 1024)
    await ws.prepare(request)
    session = CaptionSession(ws, translator, qa)
    await session.send(
        {
            "type": "ready",
            "mode": "captions",
            "source": "teams-captions",
            "target": TARGET_LANG,
            "translate": translator.enabled,
            "qa": qa.enabled,
        }
    )
    try:
        await session.run()
    except Exception as exc:
        print("[ws-captions] 会话异常:", exc)
    finally:
        session.ws_closed = True
        if session.qa_worker_task:
            session.qa_worker_task.cancel()
        for task in list(session.tasks):
            task.cancel()
        if not ws.closed:
            await ws.close()
    return ws


async def main():
    translator = Translator()
    qa = QAAssistant()
    if STT_PROVIDER == "cloud":
        stt = CloudSTT()
    else:
        stt = LocalSTT(WHISPER_MODEL)

    app = web.Application()
    app["stt"] = stt
    app["translator"] = translator
    app["qa"] = qa
    app.router.add_get("/health", health)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/ws-captions", caption_ws_handler)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, HOST, PORT)
    await site.start()

    print("=" * 56)
    print(" Teams 实时翻译本地服务已启动")
    print(f" 监听地址:   http://{HOST}:{PORT}  (字幕: /ws-captions，音频: /ws)")
    lazy_note = "（抓取字幕模式不需要；音频模式首次使用时加载）" if stt.name == "local" else ""
    print(f" 语音识别:   {stt.name} / {stt.model_name} / 源语言={STT_LANGUAGE or 'auto'}{lazy_note}")
    print(f" 翻译引擎:   {'DeepSeek ' + TRANSLATE_MODEL if translator.enabled else '未配置（只显示原文）'} -> {TARGET_LANG}")
    print(f" AI 问答:    {'开启（' + QA_MODEL + '，流式 + Prompt Cache 前置）' if qa.enabled else '关闭（需要 DEEPSEEK_API_KEY 且 QA_ENABLED=true）'}")
    if qa.enabled and qa.context_files:
        print(f" 知识库背景: {', '.join(qa.context_files)}（{len(qa.course_context)} 字）")
    if qa.enabled and (QA_ONLY_SPEAKERS or QA_IGNORE_SPEAKERS):
        only_s = ", ".join(QA_ONLY_SPEAKERS) if QA_ONLY_SPEAKERS else "全部"
        ign_s = ", ".join(QA_IGNORE_SPEAKERS) if QA_IGNORE_SPEAKERS else "无"
        print(f" 问答说话人: 仅监听=[{only_s}] | 忽略=[{ign_s}]")
    print(f" VAD 后端:   {_VAD_BACKEND}")
    print(" 保持本窗口打开，回到 Chrome 的 Teams 页面点扩展图标即可。按 Ctrl+C 退出。")
    print("=" * 56, flush=True)

    try:
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n已退出。")
