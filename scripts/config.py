"""config.py - video-summary skill 配置加载

配置优先级(从高到低):
  1. 环境变量(.env / shell env)
  2. config.yaml (用户填的私有配置)
  3. 兜底默认值(代码里 hardcode 的合理值)

所有路径都是相对路径, 相对 skill 根目录。
所有 API endpoint / API key 都是占位符, 用户在 config.yaml 填真实值。
"""
from __future__ import annotations
import os
import sys
import json
import shutil
from pathlib import Path
from dataclasses import dataclass, field
from typing import Literal
try:
    from .pipeline_version import DEFAULT_ASR_ENGINE  # noqa: F401  # 引用,用作锁死常量
except ImportError:
    from pipeline_version import DEFAULT_ASR_ENGINE  # noqa: F401  # 引用,用作锁死常量

# Skill 根目录(绝对路径)
APP_ROOT = Path(__file__).resolve().parent.parent

# ============================================================
# 配置文件加载
# ============================================================

def _load_yaml(path: Path) -> dict:
    """加载 yaml, 容忍文件不存在 / PyYAML 未装"""
    if not path.exists():
        return {}
    try:
        import yaml
    except ImportError:
        # PyYAML 没装, 尝试用 json 兜底
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def _load_dotenv(path: Path) -> None:
    """简易 .env 解析, 容忍 # 注释 + 引号 + 空行"""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        # 不覆盖已有环境变量(shell env 优先)
        if k and k not in os.environ:
            os.environ[k] = v


def _maybe_copy_example_config(app_root: Path) -> None:
    """兜底: 若 config.yaml 不存在但 config.example.yaml 存在, 自动复制成 yaml 模板 + 警告。

    三种情况:
      - config.yaml 存在: 不动 (regression guard: 不覆盖用户真实配置)
      - config.yaml 不存在 + config.example.yaml 不存在: 不动 (regression guard: 不凭空造)
      - config.yaml 不存在 + config.example.yaml 存在: copy + stderr 警告 (新行为)
    """
    _yaml_path = app_root / "config.yaml"
    _example_path = app_root / "config.example.yaml"
    if not _yaml_path.exists() and _example_path.exists():
        shutil.copy2(_example_path, _yaml_path)
        print(
            f"[config] ⚠ auto-copied { _example_path.name } → { _yaml_path.name }; "
            f"edit { _yaml_path.name } and fill YOUR_*_API_KEY_HERE placeholders.",
            file=sys.stderr,
        )


# 加载顺序: config.yaml 先(默认值), 然后 .env 设到 env(更高优先级)
# 兜底: 若 config.yaml 不存在但 config.example.yaml 存在, 自动复制成 yaml 模板 + 警告
_maybe_copy_example_config(APP_ROOT)
_yaml_path = APP_ROOT / "config.yaml"
_yaml_cfg = _load_yaml(_yaml_path)
_load_dotenv(APP_ROOT / ".env")


def _get(cfg_section: dict, key: str, env_key: str = None, default: str = "") -> str:
    """优先级: env > yaml > default"""
    if env_key and os.environ.get(env_key):
        return os.environ.get(env_key)
    return cfg_section.get(key) or default


def _parse_bool(v) -> bool:
    """支持 str / bool / None 多种类型解析"""
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.lower() not in ("false", "0", "no", "")
    return bool(v)


def _auto_inject_main_model() -> str | None:
    """从 openclaw 主配置读 agents.defaults.model.primary
    返回 model 字符串(如 'MiniMax-M3')。失败返回 None。

    优先级: config.yaml llm.model > env LLM_MODEL > openclaw.json 自动 > 兜底

    默认 OFF (portable by default): 必须显式 OPENCLAW_INJECT_MODEL=1 才读 ~/.openclaw,
    否则 skill 安装到没有 ~/.openclaw 的机器上会爆。
    """
    if os.environ.get("OPENCLAW_INJECT_MODEL") != "1":
        return None
    cfg_path = Path.home() / ".openclaw" / "openclaw.json"
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        primary = cfg["agents"]["defaults"]["model"]["primary"]
        return primary.split("/", 1)[1] if "/" in primary else primary
    except Exception:
        return None


# ============================================================
# 1. LLM 配置(主 agent 同款, OpenAI 兼容协议)
# ============================================================

@dataclass
class LLMConfig:
    """OpenAI 兼容 LLM, 用于 6 模块总结。任意 bailian / OpenAI / 自建代理都行。"""
    base_url: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("llm", {}), "base_url", "LLM_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ))
    model: str = field(default_factory=lambda:
        _get(_yaml_cfg.get("llm", {}), "model", "LLM_MODEL")
        or _auto_inject_main_model()
        or "qwen-plus"
    )
    api_key: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("llm", {}), "api_key", "LLM_API_KEY", ""
    ))
    timeout: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("llm", {}), "timeout", "LLM_TIMEOUT", "180"
    )))
    max_tokens: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("llm", {}), "max_tokens", "LLM_MAX_TOKENS", "16384"
    )))

    def chat(self, system: str, user: str, *, temperature: float = 0.3) -> str:
        """OpenAI-compatible chat completion via stdlib urllib (no SDK dep).

        Pattern borrowed from D:\\Agent\\本地应用\\apps\\视频解析\\scripts\\config.py:56-78.
        """
        import urllib.request
        import json as _json
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": self.max_tokens,
        }
        req = urllib.request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=_json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}" if self.api_key else "Bearer no-key",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]


# ============================================================
# 2. aliyun DashScope 配置(qwen3-asr-flash-filetrans)
# ============================================================

@dataclass
class AliyunConfig:
    """aliyun bailian 平台配置, 用于 qwen_filetrans + cloud_dashscope"""
    base_url: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("aliyun_dashscope", {}), "base_url", "ALIYUN_BASE_URL",
        "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ))
    api_key: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("aliyun_dashscope", {}), "api_key", "ALIYUN_API_KEY", ""
    ))
    filetrans_endpoint: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("aliyun_dashscope", {}), "filetrans_endpoint", "ALIYUN_FILETRANS_ENDPOINT",
        "https://dashscope.aliyuncs.com/api/v1/services/audio/asr/transcription"
    ))
    multimodal_endpoint: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("aliyun_dashscope", {}), "multimodal_endpoint", "ALIYUN_MULTIMODAL_ENDPOINT",
        "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
    ))


# ============================================================
# 3. vlogdownloader 配置(拿 CDN 直链)
# ============================================================

@dataclass
class VlogdownloaderConfig:
    """vlogdownloader API 配置, 用于拿视频 CDN 直链"""
    api_base: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("vlogdownloader", {}), "api_base", "VLOGDOWNLOADER_API_BASE",
        "https://pv.vlogdownloader.com"
    ))
    api_path_prefix: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("vlogdownloader", {}), "api_path_prefix", "VLOGDOWNLOADER_PATH_PREFIX",
        "/interface/pVbE/"
    ))
    api_token: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("vlogdownloader", {}), "api_token", "VLOGDOWNLOADER_API_KEY", ""
    ))

    def api_url(self) -> str:
        """构造完整 API path, 如 /interface/pVbE/<token>"""
        return f"{self.api_path_prefix}{self.api_token}"


# ============================================================
# 4. 路径配置(全部相对 skill 根目录)
# ============================================================

@dataclass
class PathsConfig:
    """所有路径都是相对路径, 运行时 resolve 成绝对路径"""
    downloads: str = "./downloads"
    outputs: str = "./outputs"
    cache: str = "./state"
    done: str = "./.video-summary-done"
    knowledge_entries: str = "./wiki/entries"
    env_file: str = "./.env"
    config_file: str = "./config.yaml"

    def abs(self, p: str) -> Path:
        """相对路径 → 绝对路径(基于 APP_ROOT)"""
        path = Path(p)
        if not path.is_absolute():
            path = (APP_ROOT / p).resolve()
        return path

    def ensure_dirs(self) -> None:
        """创建所有输出目录(downloads / outputs / cache / done / entries)"""
        for p in [self.downloads, self.outputs, self.cache, self.done, self.knowledge_entries]:
            self.abs(p).mkdir(parents=True, exist_ok=True)


# ============================================================
# 5. ASR 引擎配置
# ============================================================

@dataclass
class ASRConfig:
    """ASR 引擎主路径 + fallback 链"""
    engine: str = field(default_factory=lambda:
        _get(_yaml_cfg.get("asr", {}), "engine", "ASR_ENGINE", DEFAULT_ASR_ENGINE)
    )
    fallback_engines: tuple = field(default_factory=lambda: tuple(
        _yaml_cfg.get("asr", {}).get("fallback_engines", [])
        or ["cloud_dashscope", "faster_whisper", "funasr"]
    ))


# ============================================================
# 6. Whisper 配置(fallback 用)
# ============================================================

@dataclass
class WhisperConfig:
    """faster_whisper 模型配置"""
    model: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("whisper", {}), "model", "WHISPER_MODEL", "small"
    ))
    device: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("whisper", {}), "device", "WHISPER_DEVICE", "cpu"
    ))
    compute_type: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("whisper", {}), "compute_type", "WHISPER_COMPUTE_TYPE", "int8"
    ))
    language: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("whisper", {}), "language", "WHISPER_LANGUAGE", "zh"
    ))


# ============================================================
# 7. HTTP 配置
# ============================================================

@dataclass
class HTTPConfig:
    probe_timeout: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("http", {}), "probe_timeout", "HTTP_PROBE_TIMEOUT", "15"
    )))
    download_timeout: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("http", {}), "download_timeout", "HTTP_DOWNLOAD_TIMEOUT", "300"
    )))
    chunk_size: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("http", {}), "chunk_size", "HTTP_CHUNK_SIZE", "262144"
    )))


# ============================================================
# 8. 报告命名配置
# ============================================================

@dataclass
class ReportConfig:
    date_format: str = field(default_factory=lambda: _get(
        _yaml_cfg.get("report", {}), "date_format", "REPORT_DATE_FORMAT", "%Y-%m-%d"
    ))
    slug_max_len: int = field(default_factory=lambda: int(_get(
        _yaml_cfg.get("report", {}), "slug_max_len", "REPORT_SLUG_MAX_LEN", "30"
    )))
    write_done: bool = field(default_factory=lambda: _parse_bool(_get(
        _yaml_cfg.get("report", {}), "write_done", "REPORT_WRITE_DONE", "true"
    )))


# ============================================================
# 全局 CONFIG (主入口)
# ============================================================

@dataclass
class CONFIG:
    """全局配置: 上面所有 section 的聚合"""
    llm: LLMConfig = field(default_factory=LLMConfig)
    aliyun: AliyunConfig = field(default_factory=AliyunConfig)
    vlogdownloader: VlogdownloaderConfig = field(default_factory=VlogdownloaderConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    asr: ASRConfig = field(default_factory=ASRConfig)
    whisper: WhisperConfig = field(default_factory=WhisperConfig)
    http: HTTPConfig = field(default_factory=HTTPConfig)
    report: ReportConfig = field(default_factory=ReportConfig)

    def ensure_dirs(self) -> None:
        self.paths.ensure_dirs()


# 兼容旧代码: ASRConfig.engine 等字段也支持直接属性访问
# 旧代码用: CONFIG.asr.engine / CONFIG.downloads.dir / CONFIG.llm.api_key 等
# 新代码统一用 CONFIG.<section>.<field>
class _CompatShim:
    """兼容旧的字段名: CONFIG.downloads.dir → CONFIG.paths.downloads"""
    def __init__(self, cfg: CONFIG):
        self._cfg = cfg

    @property
    def dir(self):
        return self._cfg.paths.abs(self._cfg.paths.downloads)

    @property
    def downloads_dir(self):
        return self._cfg.paths.abs(self._cfg.paths.downloads)

    @property
    def output_dir(self):
        return self._cfg.paths.abs(self._cfg.paths.outputs)

    @property
    def state_dir(self):
        return self._cfg.paths.abs(self._cfg.paths.cache)

    @property
    def done_dir(self):
        return self._cfg.paths.abs(self._cfg.paths.done)

    @property
    def vlogdownloader_api_key(self):
        return self._cfg.vlogdownloader.api_token

    @property
    def ffmpeg_path(self):
        """Adj-A: ffmpeg 二进制路径(imageio_ffmpeg 优先), 没装就 None。

        防止 asr_local.py:59 的 f-string 在 ffmpeg 缺失时 AttributeError
        把真的 FileNotFoundError 错误信息掩盖掉。
        """
        try:
            import imageio_ffmpeg
            return Path(imageio_ffmpeg.get_ffmpeg_exe())
        except Exception:
            return None


# 旧代码用 CONFIG.downloads.dir, 我们让 CONFIG.downloads 变成 CompatShim
class _CONFIGWrap:
    def __init__(self):
        self._real = CONFIG()

    def __getattr__(self, name):
        # 旧字段名映射 (新加 Adj-B: top-level state_dir shim)
        if name == "downloads":
            return _CompatShim(self._real)
        if name == "state_dir":
            return self._real.paths.abs(self._real.paths.cache)
        return getattr(self._real, name)

    def ensure_dirs(self):
        self._real.ensure_dirs()


# 单例
CONFIG = _CONFIGWrap()