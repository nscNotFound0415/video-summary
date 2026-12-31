"""video_parse — 视频/音频 → 带时间戳逐字稿 的原子能力。

对外只暴露一个函数 :func:`transcribe`,返回与 ``result.json`` 完全一致的字典。
库函数**绝不调用** ``sys.exit()``:预期内的业务失败(风控 / 无权益 / ASR 全失败等)
都通过返回字典的 ``status`` / ``error_code`` 表达,只有代码 bug 才抛未捕获异常。

import 本包**不做任何**网络访问、不读密钥、不往 stdout 打印东西;
``_shared`` 与 ``asr_online`` 都是惰性导入(第一次真正需要时才 import)。
"""
from __future__ import annotations

from .api import VERSION, transcribe

__all__ = ["transcribe", "VERSION"]
__version__ = VERSION
