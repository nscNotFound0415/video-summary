"""自包含后备(vendor)副本 —— 脱离 ``agent-new`` 目录时自动启用。

本机优先复用 ``本地应用/apps`` 中的原件(行为 0 变化);当 ``paths.apps_dir()``
不存在时,由 ``video_parse.bili`` / ``video_parse.asr`` 回退到本目录。

来源(均为用户自有代码,仓库 MIT LICENSE,允许内置):
  * ``bilibili_fetch.py``  ← ``apps/_shared/bilibili_fetch.py``
  * ``platform_detect.py`` ← ``apps/_shared/platform_detect.py``
  * ``asr_online.py``      ← ``apps/视频解析/scripts/asr_online.py``
    (唯一差异:``_local_fallback_allowed`` 固定返回 False,独立版永久 online-only)

同步日期:2026-12-31
本模块不 import 任何东西,也不产生任何导入期副作用。
"""
