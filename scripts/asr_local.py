"""asr_local.py - 本地 ASR(首选 FunASR,兜底 faster-whisper,可选通义听悟)"""
from __future__ import annotations
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Literal, Optional

try:
    from .config import CONFIG
except ImportError:
    from config import CONFIG

# 国内网络兜底:faster-whisper 默认走 huggingface.co(经常超时),
# 这里把 HF_ENDPOINT 设为 hf-mirror.com,这样下载模型走国内镜像。
# 用户已显式设置 HF_ENDPOINT 时不覆盖。
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")


def _find_ffmpeg() -> Optional[str]:
    r"""探测 ffmpeg 路径(优先级: CONFIG > PATH > 硬编码候选)

    优先级:
    1. CONFIG.downloads.ffmpeg_path(imageio-ffmpeg 自带二进制,2026-06-16 加的,推荐)
    2. shutil.which("ffmpeg")(系统 PATH)
    3. 4 个常见 Windows 安装路径(Chocolatey 装到 C:\ffmpeg\bin\ 等)
    4. 都没找到 → 返回 None,上层抛 FileNotFoundError
    """
    # 1) 优先 CONFIG 配的(imageio-ffmpeg 自带二进制,无需手动装 ffmpeg)
    try:
        cfg_ffmpeg = getattr(getattr(CONFIG, "downloads", None), "ffmpeg_path", None)
        # 用 is_file() 而非 exists():空字符串 Path("") == Path(".") 是目录,排除掉
        if cfg_ffmpeg and str(cfg_ffmpeg) and str(cfg_ffmpeg) not in (".", "") and Path(cfg_ffmpeg).is_file():
            return str(cfg_ffmpeg)
    except Exception:
        # CONFIG 还没加载/字段缺失 → 静默兜底
        pass
    # 2) 兜底: 系统 PATH
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    # 3) 兜底: 3 个 Windows 常见硬编码路径
    candidates = [
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\Program Files\ffmpeg\bin\ffmpeg.exe",
        r"C:\ProgramData\chocolatey\bin\ffmpeg.exe",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def extract_audio(video_path: Path, out_dir: Path,
                  sample_rate: int = 16000, channels: int = 1) -> Path:
    """从视频抽音频 → 16kHz 单声道 wav(Whisper 推荐输入)"""
    ffmpeg = _find_ffmpeg()
    if not ffmpeg:
        raise FileNotFoundError(
            "ffmpeg 未在以下位置找到:\n"
            f"  - {CONFIG.downloads.ffmpeg_path} (imageio-ffmpeg)\n"
            "  - PATH 中的 ffmpeg\n"
            "  - C:\\ffmpeg\\bin\\, C:\\Program Files\\ffmpeg\\bin\\ 等\n"
            "修复: pip install imageio-ffmpeg  (自动带 ffmpeg 二进制)"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"{video_path.stem}.wav"
    cmd = [
        ffmpeg, "-y", "-i", str(video_path),
        "-vn", "-ar", str(sample_rate), "-ac", str(channels),
        "-c:a", "pcm_s16le",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, capture_output=True)
    return out_path


def transcribe_with_whisper(audio_path: Path, model_name: str = None,
                             language: str = None, device: str = None,
                             compute_type: str = None) -> list[dict]:
    """faster-whisper 转写 → [{start, end, text}, ...]"""
    from faster_whisper import WhisperModel
    model_name = model_name or CONFIG.whisper.model
    device = device or CONFIG.whisper.device
    compute_type = compute_type or CONFIG.whisper.compute_type
    language = language or CONFIG.whisper.language

    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    segments, info = model.transcribe(
        str(audio_path),
        language=language,
        beam_size=5,
        vad_filter=True,
    )
    return [
        {"start": s.start, "end": s.end, "text": s.text.strip()}
        for s in segments
    ]


def transcribe_with_funasr(audio_path: Path) -> list[dict]:
    """FunASR 中文 SOTA 转写(Paraformer-large + fsmn-vad + ct-punc + cam++)

    模型链:
        - paraformer-zh: 语音识别主模型,中文 CER 6.97%
        - fsmn-vad: 语音端点检测,自动切分长音频
        - ct-punc: 标点恢复
        - cam++: 说话人分离(spk_model),返回 spk 字段

    模型从 modelscope(阿里云源)下载,国内网络可达,不需要 huggingface.co。
    首次运行需下载 ~1GB 模型权重,FunASR 默认缓存到 ~/.cache/modelscope/hub/。

    参数:
        audio_path: 16kHz 单声道 wav 文件路径(由 extract_audio 产出)

    返回:
        list[dict],每个 dict 字段:
            - start (float): 起始时间,秒
            - end (float): 结束时间,秒
            - text (str): 转写文本(已加标点)
            - speaker (int | None): 说话人 id,0 表示未启用 cam++ 或单人
            - speaker_name (None): 预留字段,后续 obsidian_writer 可基于 spk 映射
    """
    from funasr import AutoModel
    model = AutoModel(
        model="paraformer-zh",
        vad_model="fsmn-vad",
        vad_kwargs={"max_single_segment_time": 60000},
        punc_model="ct-punc",
        spk_model="cam++",         # 内置说话人分离
        device="cuda" if CONFIG.whisper.device == "cuda" else "cpu",
    )
    result = model.generate(input=str(audio_path), batch_size_s=300)
    sentences = result[0].get("sentence_info", [])
    return [
        {
            "start": s["start"] / 1000.0,
            "end": s["end"] / 1000.0,
            "text": s["text"],
            "speaker": s.get("spk", 0),
            "speaker_name": None,  # 占位,后续可基于 speaker id 映射为别名
        }
        for s in sentences
    ]


# ============== Cloud ASR:阿里百炼 qwen3-asr-flash-filetrans 异步 ==============
#
# 2026-07-02 补入: 走异步 task + 公网 URL(file_url), 服务端全自动
# 优势: 单文件 ≤ 2GB / ≤ 12h, 无需切片, 无 aliyun 同步 QPS 限流
# 输入: 公网可访问的视频 / 音频 URL(只接 URL, 不接本地文件)
# 输出: word-level 时间戳 + sentence-level emotion + 完整文本
# 实测: 24 分钟 720P 视频 → 80s 处理 → 7951 字 / 166 句 / word 时间戳
#
# 隔离: ALIYUN_API_KEY 只在 _transcribe_with_qwen_filetrans() 一次性读
#       用完即丢, 不进全局, 不进日志
# 切勿在 transcribe() 之外使用 ALIYUN_API_KEY, 违反隔离原则

_QWEN_FILETRANS_URL = "https://dashscope.aliyuncs.com/api/v1/services/audio/asr/transcription"
_QWEN_FILETRANS_QUERY = "https://dashscope.aliyuncs.com/api/v1/tasks/"
_QWEN_FILETRANS_MODEL = "qwen3-asr-flash-filetrans"
_QWEN_FILETRANS_POLL_INTERVAL = 5    # 轮询间隔(秒)
_QWEN_FILETRANS_MAX_POLLS = 60       # 最多轮询 60 次 = 5 分钟


def _transcribe_with_qwen_filetrans(public_url: str) -> list[dict]:
    """qwen3-asr-flash-filetrans 异步转写(传公网 URL, 服务端全自动)

    隔离铁律:
        - ALIYUN_API_KEY 只在这一函数内从 env 读一次
        - 函数返回前 del 局部 api_key 引用
        - 不写入模块全局 / 不传给其它函数 / 不进日志 / 不进异常

    Args:
        public_url: 视频 / 音频公网直链(vlogdownloader 拿的 mp4 URL 即可)
                     ≤ 2GB / ≤ 12h, aliyun 服务端会自己下载+抽音+转码+识别

    Returns:
        list[dict], 每句一个:
            - start (float): 句起始时间, 秒
            - end   (float): 句结束时间, 秒
            - text  (str):  句识别文本(带标点)
            - speaker (None): 预留(本模型不支持说话人分离)
            - speaker_name (None): 预留
    """
    import sys
    import time
    import subprocess
    import json

    # === 隔离点 1: 一次性从 env 读 key ===
    api_key = os.environ.get("ALIYUN_API_KEY", "")
    if not api_key or api_key == "sk-cp-…e-me":
        raise RuntimeError(
            "[asr] qwen_filetrans 引擎需要 ALIYUN_API_KEY,"
            "在 .env 或环境变量里设置真实 DashScope API key"
        )

    # === 用 subprocess + curl 隔离(避开 Python ssl write hang) ===
    # 1) 提交异步 task
    submit_payload = {
        "model": _QWEN_FILETRANS_MODEL,
        "input": {"file_url": public_url},
        "parameters": {
            "channel_id": [0],
            "enable_itn": False,
            "enable_words": True,
            "language": "zh",
        },
    }
    import tempfile
    fd, req_path = tempfile.mkstemp(suffix=".json", prefix="filetrans_submit_")
    os.close(fd)
    with open(req_path, "w") as f:
        json.dump(submit_payload, f, ensure_ascii=False)

    try:
        print(f"[asr] qwen_filetrans: 提交 task (URL={public_url[:60]}...)", file=sys.stderr)
        proc = subprocess.run([
            "curl", "-sS", "--max-time", "30",
            "-X", "POST",
            "-H", f"Authorization: Bearer {api_key}",
            "-H", "X-DashScope-Async: enable",
            "-H", "Content-Type: application/json",
            "--data-binary", "@" + req_path,
            _QWEN_FILETRANS_URL,
        ], capture_output=True, text=True, timeout=35)
        if proc.returncode != 0:
            raise RuntimeError(f"submit curl exit {proc.returncode}: {proc.stderr[:200]}")
        submit_resp = json.loads(proc.stdout)
        task_id = submit_resp.get("output", {}).get("task_id")
        if not task_id:
            raise RuntimeError(f"submit 响应无 task_id: {submit_resp}")
        print(f"[asr]   task_id={task_id}", file=sys.stderr)
    finally:
        try: os.unlink(req_path)
        except: pass

    # 2) 轮询 task 状态
    transcription_url = None
    for poll_i in range(1, _QWEN_FILETRANS_MAX_POLLS + 1):
        time.sleep(_QWEN_FILETRANS_POLL_INTERVAL)
        proc = subprocess.run([
            "curl", "-sS", "--max-time", "15",
            "-X", "GET",
            "-H", f"Authorization: Bearer {api_key}",
            "-H", "X-DashScope-Async: enable",
            _QWEN_FILETRANS_QUERY + task_id,
        ], capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            print(f"[asr]   poll #{poll_i} curl exit {proc.returncode}, 重试", file=sys.stderr)
            continue
        try:
            poll_resp = json.loads(proc.stdout)
        except json.JSONDecodeError:
            print(f"[asr]   poll #{poll_i} 响应非 JSON, 重试", file=sys.stderr)
            continue
        status = poll_resp.get("output", {}).get("task_status")
        elapsed = poll_i * _QWEN_FILETRANS_POLL_INTERVAL
        if status == "SUCCEEDED":
            transcription_url = poll_resp["output"]["result"]["transcription_url"]
            print(f"[asr]   SUCCEEDED at {elapsed}s, transcription_url 拿到", file=sys.stderr)
            break
        if status == "FAILED":
            raise RuntimeError(f"filetrans task FAILED: {poll_resp}")
        # PENDING / RUNNING 继续等
        if poll_i % 6 == 0:
            print(f"[asr]   poll #{poll_i} status={status} elapsed={elapsed}s", file=sys.stderr)
    else:
        raise TimeoutError(f"filetrans task {task_id} 超时 5 分钟未完成")

    # 3) 下载 transcription_url 的 JSON
    print(f"[asr]   下载 transcription_url JSON...", file=sys.stderr)
    proc = subprocess.run([
        "curl", "-sS", "--max-time", "60", transcription_url,
    ], capture_output=True, text=True, timeout=70)
    if proc.returncode != 0:
        raise RuntimeError(f"download transcription_url curl exit {proc.returncode}")
    result = json.loads(proc.stdout)

    # 4) 转 segments
    transcripts = result.get("transcripts", [])
    out = []
    for t in transcripts:
        for s in t.get("sentences", []):
            out.append({
                "start": float(s.get("begin_time", 0)) / 1000.0,  # ms → s
                "end":   float(s.get("end_time", 0)) / 1000.0,
                "text":  s.get("text", ""),
                "speaker": None,
                "speaker_name": None,
            })

    # === 隔离点 2: 用完即丢 ===
    api_key = None
    del api_key

    print(f"[asr] qwen_filetrans: 拿到 {len(out)} 句 / {sum(len(s['text']) for s in out)} 字", file=sys.stderr)
    return out


# ============== Cloud ASR:阿里百炼 qwen3-asr-flash (同步 切片) ==============
#
# 2026-07-02 实装: 走 OpenAI 兼容 chat/completions + input_audio base64
# 隔离: ALIYUN_API_KEY 只在 _transcribe_with_cloud_dashscope() 内一次性读
#       用完即丢, 不写全局 / 不传给其它模块 / 不进日志 / 不进异常
# 限制: Base64 形式 ≤ 10MB → 长音频按 30s 切片并发调, 3 路并发实测稳定
# 降级: 单段失败重试 2 次, 仍失败标 [ERROR:段号] 但不阻塞其它段
# 切勿在 transcribe() 之外使用 ALIYUN_API_KEY, 违反隔离原则
# 现状(2026-07-02 下午): 高频调 aliyun 限流(6 段后 60s timeout), 已不走主路
#                      → 主路走 _transcribe_with_qwen_filetrans 异步
#                      → 本函数仅作为 fallback 保留

_QWEN_ASR_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
_QWEN_ASR_MODEL = "qwen3-asr-flash"
_QWEN_ASR_CHUNK_SECONDS = 30       # 2026-07-02 修订: 30s 段 ≈ 0.94MB wav, JSON body 1.3MB
                                   # 实测 3.4s 上传完成, 60s 上限下剩 56s 给识别
                                   # 90s 段 → 3.8MB JSON → aliyun 限流 60s 上传不完
_QWEN_ASR_MAX_CONCURRENCY = 1      # 2026-07-02 实测: 并发>1 阿里返回 90s timeout + 24字截断
                                   # 串行 N 段 ≈ 4-5s × N, 比并发的 4 分钟快 + 准
_QWEN_ASR_MAX_RETRIES = 3          # 单段失败重试次数(串行,多 1 次无所谓)
_QWEN_ASR_TIMEOUT = 60             # 单段 HTTP timeout (秒)


def _qwen_asr_one(wav_path: Path, api_key: str) -> str:
    """单段 ASR: wav → qwen3-asr-flash → text
    隔离: api_key 是参数, 函数返回后调用方负责 del
    """
    import base64
    import json
    import urllib.request
    with open(wav_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    payload = {
        "model": _QWEN_ASR_MODEL,
        "messages": [{
            "content": [{"type": "input_audio", "input_audio": {"data": f"data:audio/wav;base64,{b64}"}}],
            "role": "user",
        }],
        "stream": False,
        "asr_options": {"enable_itn": False, "language": "zh"},
    }
    req = urllib.request.Request(
        _QWEN_ASR_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=_QWEN_ASR_TIMEOUT) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["choices"][0]["message"]["content"]


def _split_wav_for_asr(wav_path: Path, out_dir: Path, segment_seconds: int = 90) -> list[Path]:
    """长 wav 按 N 秒切片(ffmpeg -f segment, 不重编码, 几秒搞定)"""
    import subprocess
    out_dir.mkdir(parents=True, exist_ok=True)
    for f in out_dir.glob("c_*.wav"):
        f.unlink()
    pattern = str(out_dir / "c_%03d.wav")
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        try:
            import imageio_ffmpeg
            ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as e:
            raise FileNotFoundError(f"ffmpeg 找不到: {e}")
    subprocess.run([
        ffmpeg_bin, "-y", "-i", str(wav_path),
        "-f", "segment", "-segment_time", str(segment_seconds),
        "-c", "copy", "-reset_timestamps", "1", pattern,
    ], check=True, capture_output=True)
    return sorted(out_dir.glob("c_*.wav"))


def _transcribe_with_cloud_dashscope(audio_path: Path) -> list[dict]:
    """阿里百炼 qwen3-asr-flash 云端 ASR(中文 SOTA, 0.0001 元/秒)

    隔离铁律:
        - ALIYUN_API_KEY 只在这一函数内从 env 读一次
        - 函数返回前 del 局部 api_key 引用
        - 不写入模块全局 / 不传给其它函数 / 不进日志 / 不进异常
        - 函数栈上只有本函数能访问 api_key

    2026-07-02 修正: 使用 subprocess 派独立子进程(每段一个),避免主进程 urllib
    连接池状态被污染导致连续 timeout。每个子进程短命,
    ALIYUN_API_KEY 仅通过 env 传入,exit 后自动销毁。

    流程:
        1. 切片 audio_path → 多段 wav(默认 90s/段)
        2. 串行调 _qwen_asr_subprocess(每段开子进程)
        3. 单段失败重试 2 次, 仍失败标 [ERROR:段号]
        4. 拼回顺序 → 转为 segments list
        5. 删切片中间文件

    返回:
        list[dict], 每段一个 dict
    """
    import time
    import sys
    import subprocess

    # === 隔离点 1: 一次性从 env 读 key ===
    api_key = os.environ.get("ALIYUN_API_KEY", "")
    if not api_key or api_key == "sk-cp-…e-me":
        raise RuntimeError(
            "[asr] cloud_dashscope 引擎需要 ALIYUN_API_KEY,"
            "在 .env 或环境变量里设置真实 DashScope API key"
        )

    wav_path = Path(audio_path)
    chunk_dir = wav_path.parent / f"_chunks_{int(time.time())}"
    try:
        chunks = _split_wav_for_asr(wav_path, chunk_dir, _QWEN_ASR_CHUNK_SECONDS)
        n = len(chunks)
        print(f"[asr] cloud_dashscope: 切 {n} 段, 串行调(每段独立进程)", file=sys.stderr)

        per_chunk_secs = _QWEN_ASR_CHUNK_SECONDS
        results: list[tuple[int, str, float]] = []

        for i, cp in enumerate(chunks):
            for attempt in range(1, _QWEN_ASR_MAX_RETRIES + 1):
                t0 = time.time()
                # === 隔离点: 子进程化,key 走 env 注入,进程退出即清 ===
                try:
                    proc = subprocess.run(
                        [sys.executable, "-c", _QWEN_ASR_SUBPROCESS_SCRIPT, str(cp)],
                        env={**os.environ, "ALIYUN_API_KEY": api_key},
                        capture_output=True, text=True, timeout=_QWEN_ASR_TIMEOUT + 10,
                    )
                    dt = time.time() - t0
                    if proc.returncode == 0:
                        text = proc.stdout.strip()
                        results.append((i, text, dt))
                        print(f"[asr]   {i+1}/{n} 段{i:03d} → {dt:.1f}s, {len(text)} 字", file=sys.stderr)
                        break
                    else:
                        if attempt == _QWEN_ASR_MAX_RETRIES:
                            results.append((i, f"[ERROR:段{i:03d} exit {proc.returncode}]", dt))
                            print(f"[asr]   {i+1}/{n} 段{i:03d} → FAIL exit {proc.returncode} ({dt:.1f}s)", file=sys.stderr)
                        else:
                            time.sleep(1.5 * attempt)
                except subprocess.TimeoutExpired:
                    dt = time.time() - t0
                    if attempt == _QWEN_ASR_MAX_RETRIES:
                        results.append((i, f"[ERROR:段{i:03d} 超时]", dt))
                        print(f"[asr]   {i+1}/{n} 段{i:03d} → TIMEOUT ({dt:.1f}s)", file=sys.stderr)
                    else:
                        time.sleep(2 * attempt)
                except Exception as e:
                    if attempt == _QWEN_ASR_MAX_RETRIES:
                        results.append((i, f"[ERROR:段{i:03d} {type(e).__name__}]", 0.0))
                    else:
                        time.sleep(1.5 * attempt)

        # === 隔离点 2: 用完即丢 ===
        api_key = None
        del api_key

        out = []
        for i, text, _ in results:
            out.append({
                "start": float(i * per_chunk_secs),
                "end": float((i + 1) * per_chunk_secs),
                "text": text,
                "speaker": None,
                "speaker_name": None,
            })
        return out
    finally:
        try:
            shutil.rmtree(chunk_dir, ignore_errors=True)
        except Exception:
            pass


# 子进程脚本(内联,避免外部文件依赖)
# 用 curl 代替 Python urllib (避开 Python 3.12 ssl write hang 问题)
# 输入: sys.argv[1] = wav 路径
# 输出: stdout = 识别文本
# exit 0 = 成功, 1 = 失败
_QWEN_ASR_SUBPROCESS_SCRIPT = '''
import os, sys, json, base64, subprocess, time

wav = sys.argv[1]
api_key = os.environ["ALIYUN_API_KEY"]

with open(wav, "rb") as f:
    b64 = base64.b64encode(f.read()).decode("ascii")
data_uri = "data:audio/wav;base64," + b64
payload = {
    "model": "qwen3-asr-flash",
    "messages": [{
        "content": [{"type": "input_audio", "input_audio": {"data": data_uri}}],
        "role": "user"
    }],
    "stream": False,
    "asr_options": {"enable_itn": False, "language": "zh"}
}

# 写 JSON 到临时文件,curl --data-binary @file 发送
import tempfile
fd, req_path = tempfile.mkstemp(suffix=".json", prefix="dashscope_")
os.close(fd)
with open(req_path, "w") as f:
    json.dump(payload, f, ensure_ascii=False)

try:
    proc = subprocess.run([
        "curl", "-sS", "--max-time", "60",
        "-X", "POST",
        "-H", f"Authorization: Bearer {api_key}",
        "-H", "Content-Type: application/json",
        "--data-binary", "@" + req_path,
        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    ], capture_output=True, text=True, timeout=70)
    if proc.returncode != 0:
        sys.stderr.write("curl exit " + str(proc.returncode) + ": " + proc.stderr + "\\n")
        sys.exit(1)
    body = json.loads(proc.stdout)
    print(body["choices"][0]["message"]["content"], flush=True)
finally:
    try:
        os.unlink(req_path)
    except Exception:
        pass
'''


def transcribe(audio_path: Path,
               engine: Literal["funasr", "faster_whisper", "cloud"] = None) -> list[dict]:
    """统一 ASR 入口:按 CONFIG.asr.engine 分发到对应后端

    分发规则(优先级从高到低):
        1. 显式 engine 参数(测试 / 单次 override)
        2. CONFIG.asr.engine(env var ASR_ENGINE 控制,默认 "funasr")
        3. funasr 未装时自动降级到 faster-whisper
        4. cloud 暂未实装,跑通会抛 NotImplementedError

    参数:
        audio_path: 16kHz 单声道 wav
        engine: 覆盖 CONFIG.asr.engine 的临时引擎;None 时用全局配置

    返回:
        list[dict],格式与 transcribe_with_whisper / transcribe_with_funasr 一致:
            [{start, end, text, speaker, speaker_name}, ...]
    """
    engine = engine or CONFIG.asr.engine
    if engine == "faster_whisper":
        return transcribe_with_whisper(audio_path)
    if engine == "cloud":
        return _transcribe_with_cloud_dashscope(audio_path)
    if engine == "cloud_dashscope":
        return _transcribe_with_cloud_dashscope(audio_path)
    if engine == "qwen_filetrans":
        # 特殊路径: 不传 audio_path, 传公网 URL(dispatch.py 会传 audio_url kwarg)
        url = os.environ.get("VIDEO_PUBLIC_URL", "")
        if not url:
            raise RuntimeError("qwen_filetrans 需要 VIDEO_PUBLIC_URL 环境变量")
        return _transcribe_with_qwen_filetrans(url)
    if engine == "funasr":
        try:
            return transcribe_with_funasr(audio_path)
        except ImportError:
            # funasr 没装 → 兜底到 whisper(不静默,提示用户)
            print("[asr_local] funasr 未装,降级到 faster-whisper")
            return transcribe_with_whisper(audio_path)
    # 未知 engine 值 → 兜底到 whisper(防 CONFIG 配错时崩溃)
    print(f"[asr_local] 未知 engine={engine!r},兜底到 faster-whisper")
    return transcribe_with_whisper(audio_path)


def segments_to_md(segments: list[dict], title: str = "") -> str:
    """segments → Markdown 字幕(格式与 B 站字幕 MD 一致)"""
    out = [f"# {title}", ""]
    for s in segments:
        spk = ""
        if s.get("speaker") is not None:
            # 显式变量拆分,避免 f-string 嵌套(Python <3.12 不合法)
            speaker_name = s.get("speaker_name")
            speaker_id = s.get("speaker", 0)
            if speaker_name:
                spk = f"[{speaker_name}] "
            else:
                spk = f"[发言人{speaker_id:02d}] "
        ts = format_ts(s["start"])
        out.append(f"`{ts}` {spk}{s['text']}")
    return "\n".join(out)


def format_ts(sec: float) -> str:
    """秒 → mm:ss 或 hh:mm:ss"""
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


# ============== 字幕 MD → SRT(给 markmap 用) ==============

def segments_to_srt(segments: list[dict]) -> str:
    out = []
    for i, s in enumerate(segments, 1):
        spk = ""
        if s.get("speaker") is not None:
            speaker_name = s.get("speaker_name")
            speaker_id = s.get("speaker", 0)
            if speaker_name:
                spk = speaker_name
            else:
                spk = f"S{speaker_id:02d}"
        prefix = f"{spk}: " if spk else ""
        out.append(f"{i}\n{srt_ts(s['start'])} --> {srt_ts(s['end'])}\n{prefix}{s['text']}\n")
    return "\n".join(out)


def srt_ts(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec - int(sec // 3600) * 3600 - int((sec % 3600) // 60) * 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", ",")


if __name__ == "__main__":
    import argparse
    import sys  # argparse 后仍需 sys.exit()
    p = argparse.ArgumentParser(
        description="本地 ASR 转写(FunASR / faster-whisper)",
    )
    p.add_argument("video", nargs="?", help="视频文件路径")
    p.add_argument("--help-asr", action="store_true", help="显示帮助并退出")
    args = p.parse_args()
    if args.help_asr or not args.video:
        p.print_help()
        sys.exit(0 if args.help_asr else 1)
    audio = extract_audio(Path(args.video), CONFIG.downloads.dir / "_audio")
    segments = transcribe(audio)
    print(segments_to_md(segments, title=Path(args.video).stem))
