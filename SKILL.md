---
name: video-summary
description: 视频 URL → 自动转写(qwen_filetrans 公网 URL 直传,失败降级 faster_whisper)→ LLM 6 模块总结 → 单份 markdown。支持 B 站/抖音/YouTube/X/TikTok/Vimeo/Twitch/小红书/微博共 9 大平台。Trigger: 用户粘贴视频 URL 并要求"解析""总结""转录"时调用。
version: 1.1.3
author: nscNotFound0415
disable-model-invocation: false
---

## 安装

```bash
pip install -e .   # 装包 + 注册 video-summary CLI
cp config.example.yaml config.yaml
# 填 3 个 API key: llm.api_key + aliyun_dashscope.api_key + vlogdownloader.api_token
```

可选装 desktop/funasr extras:
```bash
pip install -e ".[desktop]"   # yt_dlp 下载器
pip install -e ".[funasr]"    # 中文本地 ASR
```

## CLI

```bash
video-summary "https://www.bilibili.com/video/BVxxxx"   # 解析 + 转写 + 总结
video-summary /path/to/local.mp4                         # 本地文件
video-summary --help                                     # 看全部 flag
```

## 4 步 pipeline

1. `vlogdownloader.fetch_url(URL)` — 拿公网 CDN 直链,不下 mp4
2. `qwen_filetrans(video_url)` — 阿里云服务端抽音 + ASR,0 字节本地落盘
3. `LLM` (OpenAI 兼容,默认 qwen-plus) — 6 模块总结 + `<title>` HTML 注释
4. 落 `outputs/<date>__<slug>__<4hash>.md` + 可选 `done.json` 给主 agent

config YAML 字段见 `config.example.yaml`。配置优先级: shell env > .env > config.yaml > 代码默认。

依赖与 fallback: `faster-whisper` (可选装), `imageio-ffmpeg` (必装,ffmpeg 二进制)。fallback 链 `qwen_filetrans → cloud_dashscope → faster_whisper → funasr`。