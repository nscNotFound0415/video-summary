"""回归测试 —— 不 mock ``bili.fetch_video``,让真实 B站链路函数执行。

背景:此前整改 cookie 隔离时误删 ``bili.py`` 的 ``import os``,
``_read_cookie_header_readonly`` 里 ``os.environ.get(...)`` 直接 NameError,
把全部真实 B站输入兜成退出码 6 INTERNAL_ERROR;而原有测试均直接 patch
``bili.fetch_video``,未能覆盖该文件。这里只 mock 最底层 HTTP 边界。
"""
from __future__ import annotations

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOL_ROOT = Path(__file__).resolve().parent.parent
if str(TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOL_ROOT))

sys.dont_write_bytecode = True

from video_parse import api, audio, bili  # noqa: E402


class BiliRealPathTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ.get("VIDEO_PARSE_TEST_TMP")
                         or "/home/ubuntu/scratch") / "vp_bili_real"
        self.out = self.base / f"out_{self.id()}"
        if self.out.exists():
            import shutil
            shutil.rmtree(self.out)
        self.out.mkdir(parents=True, exist_ok=True)

    def _load_shared(self):
        bf, _pd = bili._load_shared()
        return bf

    def test_read_cookie_header_readonly_no_nameerror(self):
        """直接调用 _read_cookie_header_readonly,确保不 NameError。"""
        bf = self._load_shared()
        header = bili._read_cookie_header_readonly(bf)
        self.assertIsInstance(header, str)
        # 不打印 cookie 内容,只断言类型
        with mock.patch.dict(os.environ, {"BILIBILI_COOKIE_HEADER": "buvid3=TESTVAL"}, clear=False):
            self.assertEqual(bili._read_cookie_header_readonly(bf), "buvid3=TESTVAL")

    def test_412_risk_control_through_real_fetch_video(self):
        """只 mock bf.get_view_info 抛 HTTP 412,让 bili.fetch_video 真实执行。"""
        bf = self._load_shared()
        err = RuntimeError("HTTP 412 on https://api.bilibili.com/x/web-interface/view: request was banned")
        with mock.patch.object(bf, "get_view_info", side_effect=err), \
             mock.patch.object(audio, "download_bilibili_audio") as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("https://www.bilibili.com/video/BV15qQwB4EZ9",
                                 out_dir=self.out)

        self.assertEqual(res["status"], "blocked", res)
        self.assertEqual(res["exit_code"], 3, res)
        self.assertEqual(res["error_code"], "BILI_RISK_CONTROL", res)
        self.assertEqual(dl.call_count, 0)
        self.assertEqual(asr.call_count, 0)

    def test_native_subtitle_through_real_fetch_video(self):
        """正常 view + 非空字幕结构,让 bili.fetch_video 与 api.transcribe 全链路真实执行。"""
        bf = self._load_shared()
        view = {
            "bvid": "BV1realpath", "aid": 123456, "cid": 654321,
            "title": "真实链路测试标题", "desc": "", "duration": 60,
            "owner": "测试UP", "pubdate": 1700000000, "pic": "",
        }
        body = [
            {"from": 0.0, "to": 2.0, "content": "第一句真实字幕"},
            {"from": 2.0, "to": 4.0, "content": "第二句真实字幕"},
            {"from": 4.0, "to": 6.0, "content": "第三句真实字幕"},
        ]
        tracks = [{"lan": "ai-zh", "lan_doc": "中文 (自动生成)",
                   "subtitle_url": "https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/123456.json"}]
        with mock.patch.object(bf, "get_view_info", return_value=view), \
             mock.patch.object(bf, "_http_json", return_value={"code": 0, "data": {"pages": [
                 {"page": 1, "cid": 654321, "duration": 60, "part": "真实链路测试标题"}]}}), \
             mock.patch.object(bf, "get_subtitle_tracks", return_value=tracks), \
             mock.patch.object(bf, "fetch_subtitle_body", return_value=body), \
             mock.patch.object(audio, "download_bilibili_audio") as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("BV1realpath", out_dir=self.out)

        self.assertEqual(res["status"], "succeeded", res)
        self.assertEqual(res["exit_code"], 0, res)
        self.assertEqual(res["source_kind"], "native_subtitle", res)
        self.assertEqual(res["timestamp_precision"], "exact", res)
        self.assertEqual(res["segment_count"], 3, res)
        self.assertEqual(res["segments"][0]["text"], "第一句真实字幕")
        self.assertEqual(dl.call_count, 0)
        self.assertEqual(asr.call_count, 0)
        self.assertTrue(Path(res["files"]["transcript"]).exists())


if __name__ == "__main__":
    unittest.main()
