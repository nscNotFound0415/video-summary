"""setup.py - video-summary 一次性首次配置 (Python ≥3.9)

跑一次: 检查 Python / 装依赖 / 配 .env / 测 LLM / 预下载 ASR 模型
用法: python scripts/setup.py [--no-preload] [--no-llm-test]
"""
from __future__ import annotations
import argparse
import subprocess
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from .config import CONFIG  # noqa: E402
except ImportError:
    from config import CONFIG  # noqa: E402

PY_MIN = (3, 9)
TSINGHUA = "https://pypi.tuna.tsinghua.edu.cn/simple"
HEADER = "[首次配置] video-summary"


def _pip(pkg: str, mirror: bool = False) -> bool:
    cmd = [sys.executable, "-m", "pip", "install"]
    if mirror:
        cmd += ["-i", TSINGHUA]
    cmd.append(pkg)
    return subprocess.run(cmd, capture_output=True).returncode == 0


def _set_env(env_path: Path, kv: dict[str, str]) -> None:
    """追加/替换 env_path 中的若干 KEY=VALUE"""
    txt = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    lines = txt.splitlines()
    for k, v in kv.items():
        for i, ln in enumerate(lines):
            if ln.startswith(f"{k}="):
                lines[i] = f"{k}={v}"; break
        else:
            lines.append(f"{k}={v}")
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=HEADER)
    ap.add_argument("--no-preload", action="store_true", help="跳过 ASR 模型预下载")
    ap.add_argument("--no-llm-test", action="store_true", help="跳过 LLM 连通性测试")
    args = ap.parse_args()

    print(f"{HEADER}\n{'=' * 50}")

    # 1. Python 版本
    print(f"[1/5] Python (要求 ≥ {'.'.join(map(str, PY_MIN))})...")
    if sys.version_info < PY_MIN:
        print(f"   ❌ 当前 {sys.version_info.major}.{sys.version_info.minor} 太老"); sys.exit(1)
    print(f"   ✅ {sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")

    # 2. 依赖 (必需 + 可选)
    print("\n[2/5] 依赖...")
    for pkg, mirror in [("pyyaml", False), ("faster-whisper", True), ("imageio-ffmpeg", False)]:
        try:
            __import__(pkg.replace("-", "_")); print(f"   ✓ {pkg}")
        except ImportError:
            print(f"   + 装 {pkg}...")
            print(f"   {'✅' if _pip(pkg, mirror) else '❌'} {pkg}")
    for pkg in ["funasr", "modelscope"]:
        try:
            __import__(pkg); print(f"   ✓ {pkg} (可选)")
        except ImportError:
            print(f"   - 跳过 {pkg} (可选)")

    # 3. .env (HF_ENDPOINT 国内镜像 + LLM_API_KEY 交互)
    env_path = APP_ROOT / ".env"
    txt = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    if "HF_ENDPOINT" not in txt:
        _set_env(env_path, {"HF_ENDPOINT": "https://hf-mirror.com"})
        print("\n[3/5] ✅ HF_ENDPOINT 加到 .env (国内镜像)")
    else:
        print("\n[3/5] HF_ENDPOINT 已存在")

    print(f"   LLM_BASE_URL:  {CONFIG.llm.base_url}")
    print(f"   LLM_MODEL:     {CONFIG.llm.model}")
    if CONFIG.llm.api_key == "sk-cp-placeholder-change-me":
        print(f"   LLM_API_KEY:   {CONFIG.llm.api_key}  ← 需要替换")
        try:
            key = input("\n请输入 LLM API key (留空跳过, 用占位符):\n> ").strip()
        except EOFError:
            key = ""
            print("   ⚠️ stdin 不可读 (非交互模式),跳过输入,用占位符")
        if key:
            _set_env(env_path, {"LLM_API_KEY": key})
            print("   ✅ LLM_API_KEY 已写入 .env")
        else:
            print("   ⚠️ 跳过,保留占位符 (运行时 LLM 会失败)")
    else:
        print(f"   LLM_API_KEY:   {CONFIG.llm.api_key[:12]}... (已配置)")

    # 4. LLM 连通性
    if not args.no_llm_test:
        print("\n[4/5] LLM 连通性...")
        try:
            import importlib, config as cfg_mod
            importlib.reload(cfg_mod)
            resp = cfg_mod.CONFIG.llm.chat("ping", "pong", temperature=0)
            print(f"   ✅ OK (resp: {resp[:50]}...)")
        except Exception as e:
            print(f"   ⚠️ {type(e).__name__}: {str(e)[:120]}")
            print("   请检查 LLM_BASE_URL / LLM_API_KEY;失败不阻塞 setup")

    # 5. ASR 模型预下载 (默认 small ~460MB)
    if not args.no_preload:
        print(f"\n[5/5] 预下载 ASR 模型 ({CONFIG.whisper.model})...")
        if CONFIG.asr.engine != "faster_whisper":
            print(f"   ⚠️ ASR_ENGINE={CONFIG.asr.engine}, 跳过快whisper 下载")
        else:
            try:
                from faster_whisper import WhisperModel
                WhisperModel(CONFIG.whisper.model,
                             device=CONFIG.whisper.device,
                             compute_type=CONFIG.whisper.compute_type)
                print(f"   ✅ {CONFIG.whisper.model} 已就绪")
            except Exception as e:
                print(f"   ⚠️ {type(e).__name__}: {str(e)[:120]}")
                print("   首次 dispatch.py 时会重试下载")

    # dirs
    CONFIG.ensure_dirs()
    (APP_ROOT / "vault").mkdir(parents=True, exist_ok=True)

    print(f"\n{'=' * 50}\n✅ 首次配置完成\n")
    print(f"下一步:\n  cd \"{APP_ROOT}\"\n"
          f'  python scripts/dispatch.py "https://www.bilibili.com/video/BVxxx"')


if __name__ == "__main__":
    main()