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
QA_CONTEXT_MAX_CHARS = int(os.getenv("QA_CONTEXT_MAX_CHARS", "16000"))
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
        self.client = httpx.AsyncClient(timeout=30.0) if self.enabled else None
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
                    "stream": False,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            return (data["choices"][0]["message"]["content"] or "").strip()
        except Exception as exc:
            print("[translate] DeepSeek 请求失败:", exc)
            return ""


# ---------- AI 问答 ----------
def _parse_json_object(content: str):
    """从模型输出里提取 JSON 对象（容忍 ```json 代码块或前后多余文字）。"""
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


class QAAssistant:
    """检测老师提问，并生成中英文参考答案。"""

    def __init__(self):
        self.enabled = bool(DEEPSEEK_API_KEY) and QA_ENABLED
        self.model = QA_MODEL
        self.client = httpx.AsyncClient(timeout=60.0) if self.enabled else None
        self.course_context = ""
        if self.enabled and QA_CONTEXT_FILE:
            path = Path(QA_CONTEXT_FILE)
            if not path.is_absolute():
                path = BASE_DIR / path
            try:
                if path.is_file():
                    self.course_context = path.read_text(encoding="utf-8").strip()[:QA_CONTEXT_MAX_CHARS]
                    print(f"[qa] 已加载课程背景: {path.name}（{len(self.course_context)} 字）")
            except Exception as exc:
                print("[qa] 读取课程背景失败:", exc)
        self.detect_system = (
            "你是一堂英文授课课堂的实时提问检测器。你会收到最近几句课堂发言记录和最新的一句。"
            "判断最新一句是不是老师向学生提出的、需要回答或思考的问题。"
            "只输出 JSON：{\"is_question\": true/false, \"question_en\": \"完整问题的英文原文\", \"question_zh\": \"问题的中文翻译\"}。\n"
            "规则：\n"
            "1. 只有最新一句是真正的提问、请学生回答/解释/思考/举例时才返回 true；只是继续讲解或陈述时返回 false。\n"
            "2. 设备确认、口头禅或确认听懂了的话不算提问，例如 Can you hear me? / Right? / Okay? / Does that make sense? / Any questions so far?\n"
            "3. 如果最新一句是在补充或延续前面的问题，把完整问题合并到 question_en。\n"
            "4. 老师自问自答、设问也算提问。\n"
            "5. 只判断最新一句；如果它只是把刚才已提过的问题换种说法重复，也返回 false。\n"
            "6. 在项目展示/答辩场景下，评委或老师针对项目提出的问题（例如 Why did you choose Flutter? What are the limitations? How do you handle concurrent reservations?）也算提问。\n"
            "7. 不是提问时，question_en 和 question_zh 填空字符串。"
        )
        self.answer_system = (
            "你是一位博学、善于讲解的课堂助教。老师刚刚提出了一个问题，"
            "请根据最近课堂上下文（以及可选的课程背景）给出准确、简洁、可以直接口头说出来的参考答案。"
            "只输出 JSON：{\"answer_zh\": \"中文参考答案\", \"answer_en\": \"自然口语化的英文参考答案\"}。\n"
            "要求：\n"
            "1. answer_zh 用简体中文，控制在 150 字以内；如果是分点回答，可用 1. 2. 3.\n"
            "2. answer_en 控制在 100 词以内，像学生或助教在课堂上直接回答那样自然。\n"
            "3. 如果问题涉及概念解释，先给一句话结论再给关键理由或例子；涉及计算请给出关键步骤或结果。\n"
            "4. 如果提供了课程/项目背景信息，回答必须优先依据背景中的事实（项目名称、需求编号、技术选型、数据、团队分工、已完成/未完成事项等），不要编造背景里没有的具体数字或结论。\n"
            "5. 项目展示/答辩场景下，用项目成员的口吻回答评委或老师关于本项目的问题；不确定的地方要说明是假设或未来工作。\n"
            "6. 不确定时给出有依据的合理推测并说明假设，不要编造事实。\n"
            "7. 不要提及自己是 AI，不要输出 JSON 以外的内容。"
        )

    async def _chat_json(self, system: str, user: str, max_tokens: int, temperature: float):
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
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "response_format": {"type": "json_object"},
                    "stream": False,
                },
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            return _parse_json_object(content)
        except Exception as exc:
            print("[qa] DeepSeek 请求失败:", exc)
            return None

    async def detect(self, context_lines, latest: str):
        if not self.enabled:
            return None
        context = "\n".join(f"- {line}" for line in context_lines)
        user = f"最近的课堂发言：\n{context}\n\n最新一句：{latest}"
        return await self._chat_json(self.detect_system, user, max_tokens=300, temperature=0.2)

    async def answer(self, context_lines, question_en: str, question_zh: str):
        if not self.enabled:
            return None
        parts = ["最近课堂上下文："]
        parts += [f"- {line}" for line in context_lines]
        parts.append(f"\n老师的问题（英文）：{question_en}")
        if question_zh:
            parts.append(f"老师的问题（中文）：{question_zh}")
        if self.course_context:
            parts.append(f"\n课程/背景信息：\n{self.course_context}")
        return await self._chat_json(self.answer_system, "\n".join(parts), max_tokens=800, temperature=0.4)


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
        await self.send(payload)
        if self.translator.enabled:
            task = asyncio.create_task(self.translate_and_emit(sid, text))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        if self.qa.enabled:
            self.history.append(label)
            self.qa_queue.put_nowait((list(self.history), text))

    async def translate_and_emit(self, sid: int, text: str):
        translation = await self.translator.translate(text)
        if translation:
            await self.send({"type": "translation", "id": sid, "translation": translation})

    async def qa_worker(self):
        while True:
            context, latest = await self.qa_queue.get()
            try:
                await self.handle_qa(context, latest)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                print("[qa] 处理失败:", exc)

    async def handle_qa(self, context, latest: str):
        detected = await self.qa.detect(context, latest)
        if not detected or not detected.get("is_question"):
            return
        q_en = str(detected.get("question_en") or latest).strip()
        q_zh = str(detected.get("question_zh") or "").strip()
        if len(q_en) < 3:
            return
        norm = re.sub(r"[^a-z0-9]+", "", q_en.lower())
        now = time.monotonic()
        if self.last_question_norm and now - self.last_question_ts < QA_DEDUPE_S:
            ratio = difflib.SequenceMatcher(None, norm, self.last_question_norm).ratio()
            if ratio >= 0.72 or norm in self.last_question_norm or self.last_question_norm in norm:
                return
        self.last_question_norm = norm
        self.last_question_ts = now

        qid = self.next_qa_id
        self.next_qa_id += 1
        print(f"[{time.strftime('%H:%M:%S')}] [提问] {q_en}", flush=True)
        await self.send(
            {
                "type": "qa",
                "event": "question",
                "id": qid,
                "question_en": q_en,
                "question_zh": q_zh,
            }
        )
        ans = await self.qa.answer(context, q_en, q_zh)
        if not ans:
            return
        answer_zh = str(ans.get("answer_zh") or "").strip()
        answer_en = str(ans.get("answer_en") or "").strip()
        if not answer_zh and not answer_en:
            return
        print(f"[{time.strftime('%H:%M:%S')}] [答案] {(answer_zh or answer_en)[:60]}", flush=True)
        await self.send(
            {
                "type": "qa",
                "event": "answer",
                "id": qid,
                "answer_zh": answer_zh,
                "answer_en": answer_en,
            }
        )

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
                    ctype = cmd.get("type")
                    if ctype == "caption":
                        text = " ".join(str(cmd.get("text") or "").split()).strip()
                        speaker = str(cmd.get("speaker") or "").strip()
                        if text:
                            await self.on_caption(text, speaker)
                    elif ctype == "ping":
                        await self.send({"type": "pong"})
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
    print(f" AI 问答:    {'开启（' + QA_MODEL + '）' if qa.enabled else '关闭（需要 DEEPSEEK_API_KEY 且 QA_ENABLED=true）'}")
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
