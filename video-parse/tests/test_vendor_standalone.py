"""自包含后备(vendor)回归测试 —— 模拟完全脱离 ``agent-new`` 目录的环境。

patch ``video_parse.paths.apps_dir`` 指向一个不存在的目录后:
  * ``bili._load_shared`` / ``audio._load_bilibili_fetch`` 走 ``_vendor``;
  * ``asr._load_asr_online`` 走 ``_vendor``,永久 online-only、不 import ``config``;
  * ``api.transcribe`` 的 B站原生字幕链路与 cookie 发现顺序在独立环境下跑通;
  * 默认本机环境仍优先复用 ``apps/_shared`` 原件(行为 0 变化)。
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

TOOL_ROOT = Path(__file__).resolve().parent.parent
if str(TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOL_ROOT))

sys.dont_write_bytecode = True

from video_parse import api, asr, audio, bili, paths  # noqa: E402

VENDOR_DIR = TOOL_ROOT / "video_parse" / "_vendor"


class VendorStandaloneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="vp_vendor_test_",
                                        dir="/home/ubuntu/scratch"))
        self.missing_apps = self.tmp / "no_agent_new" / "apps"
        self.out = self.tmp / "out"
        self.out.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _patch_no_apps(self):
        return mock.patch.object(paths, "apps_dir", return_value=self.missing_apps)

    def test_vendor_loaders_when_apps_absent(self):
        """a) 无 apps 时三个加载入口都来自 _vendor;asr_online 禁止本地兜底。"""
        with self._patch_no_apps():
            bf, pd = bili._load_shared()
            self.assertIs(bf, bili._load_bilibili_fetch())
            self.assertIn("_vendor", bf.__file__)
            self.assertIn("_vendor", pd.__file__)
            self.assertTrue(Path(bf.__file__).resolve().is_relative_to(VENDOR_DIR))
            self.assertTrue(Path(pd.__file__).resolve().is_relative_to(VENDOR_DIR))

            ao = asr._load_asr_online()
            self.assertTrue(Path(ao.__file__).resolve().is_relative_to(VENDOR_DIR))
            self.assertFalse(ao._local_fallback_allowed())
            self.assertFalse(ao._local_fallback_allowed(object()))

    def test_local_machine_still_uses_apps_shared(self):
        """d) 原件存在时(本机 agent-new)仍优先加载 apps/_shared;否则自然走 _vendor。"""
        bf, pd = bili._load_shared()
        ao = asr._load_asr_online()
        self.assertIs(bf, bili._load_bilibili_fetch())
        real_shared = paths.apps_dir() / "_shared" / "bilibili_fetch.py"
        if real_shared.exists():
            self.assertIn("apps/_shared", bf.__file__.replace("\\", "/"))
            self.assertIn("apps/_shared", pd.__file__.replace("\\", "/"))
            self.assertIn("视频解析/scripts/asr_online.py", ao.__file__.replace("\\", "/"))
        else:
            # 脱离 agent-new 的独立克隆:三个加载器统一使用包内后备
            for mod in (bf, pd, ao):
                self.assertTrue(Path(mod.__file__).resolve().is_relative_to(VENDOR_DIR))

    def test_vendor_asr_online_transcribe_minimax_mocked_http(self):
        """b) 独立环境 vendored asr_online 用合成 MiniMax 响应跑通,stdout 干净、不 import config。"""
        wav_path = self.tmp / "silent.wav"
        with wave.open(str(wav_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 16000)  # 1 秒静音

        success = {
            "text": "这是一段用于验证独立版在线转写的合成文本。",
            "segments": [
                {"start": 0.0, "end": 2.0, "text": "这是一段用于验证独立版"},
                {"start": 2.0, "end": 4.0, "text": "在线转写的合成文本。"},
            ],
        }
        raw = json.dumps(success, ensure_ascii=False).encode("utf-8")

        class FakeResp:
            def read(self):
                return raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        # 上层 asr.transcribe() 用 redirect_stdout 隔离进度横幅;
        # 这里直接调底层函数,验证横幅只进隔离缓冲、调用前后真实 stdout 无新增输出。
        real_stdout = sys.stdout
        captured = io.StringIO()
        with self._patch_no_apps(), \
             mock.patch.dict(os.environ, {"ASR_ONLINE_PROVIDER": "minimax",
                                          "MINIMAX_API_KEY": "TESTPLACEHOLDERKEY"}, clear=False), \
             mock.patch("urllib.request.urlopen", return_value=FakeResp()), \
             redirect_stdout(captured):
            ao = asr._load_asr_online()
            segments, media_info = ao.transcribe_online_with_media(wav_path)
        self.assertIs(sys.stdout, real_stdout)
        self.assertIn("[online]", captured.getvalue())  # 仅进捕获缓冲,不外泄

        self.assertTrue(segments)
        self.assertEqual(media_info["provider"], "minimax")
        self.assertIn("合成文本", "".join(s["text"] for s in segments))
        # 调用前后 sys.modules 里没有外部 config 模块
        self.assertNotIn("config", sys.modules)
        self.assertNotIn("video_parse._vendor.config", sys.modules)
        self.assertNotIn("video_parse.config", sys.modules)

    def test_vendor_native_subtitle_and_cookie_order(self):
        """c) 无 apps 环境 api.transcribe 的 B站原生字幕链路 + cookie 查找顺序。"""
        view = {
            "bvid": "BV1vendor", "aid": 123456, "cid": 654321,
            "title": "独立版测试标题", "desc": "", "duration": 60,
            "owner": "测试UP", "pubdate": 1700000000, "pic": "",
        }
        body = [
            {"from": 0.0, "to": 2.0, "content": "独立版第一句"},
            {"from": 2.0, "to": 4.0, "content": "独立版第二句"},
        ]
        tracks = [{"lan": "ai-zh", "lan_doc": "中文 (自动生成)",
                   "subtitle_url": "https://aisubtitle.hdslb.com/bfs/ai_subtitle/prod/123456.json"}]

        with self._patch_no_apps():
            bf, _pd = bili._load_shared()
            self.assertTrue(Path(bf.__file__).resolve().is_relative_to(VENDOR_DIR))
            # cookie 查找顺序 1: BILIBILI_COOKIES_FILE
            cookie1 = self.tmp / "cookie_from_env.txt"
            cookie1.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"BILIBILI_COOKIES_FILE": str(cookie1)}, clear=False):
                self.assertEqual(audio.cookie_file_path(), cookie1)
            # cookie 查找顺序 2: ~/.config/video-parse/bilibili_cookies.txt
            fake_home = self.tmp / "home"
            cookie2 = fake_home / ".config" / "video-parse" / "bilibili_cookies.txt"
            cookie2.parent.mkdir(parents=True, exist_ok=True)
            cookie2.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {}, clear=True), \
                 mock.patch.object(Path, "home", return_value=fake_home):
                self.assertEqual(audio.cookie_file_path(), cookie2)

            with mock.patch.object(bf, "get_view_info", return_value=view), \
                 mock.patch.object(bf, "_http_json", return_value={"code": 0, "data": {"pages": [
                     {"page": 1, "cid": 654321, "duration": 60, "part": "独立版测试标题"}]}}), \
                 mock.patch.object(bf, "get_subtitle_tracks", return_value=tracks), \
                 mock.patch.object(bf, "fetch_subtitle_body", return_value=body), \
                 mock.patch.object(audio, "download_bilibili_audio") as dl, \
                 mock.patch.object(api, "_do_asr") as do_asr:
                res = api.transcribe("BV1vendor", out_dir=self.out)

        self.assertEqual(res["status"], "succeeded", res)
        self.assertEqual(res["exit_code"], 0, res)
        self.assertEqual(res["source_kind"], "native_subtitle", res)
        self.assertEqual(res["segment_count"], 2, res)
        self.assertEqual(res["segments"][0]["text"], "独立版第一句")
        self.assertEqual(dl.call_count, 0)
        self.assertEqual(do_asr.call_count, 0)
        self.assertTrue(Path(res["files"]["transcript"]).exists())

    def test_standalone_cookie_hint(self):
        """独立环境 412 提示不出现 agent-new 内部 bili_login.py 路径。"""
        with self._patch_no_apps():
            bf, _pd = bili._load_shared()
            with mock.patch.object(bf, "get_view_info",
                                   side_effect=RuntimeError("HTTP 412 on view: banned")):
                res = api.transcribe("BV1vendor", out_dir=self.out)
        self.assertEqual(res["exit_code"], 3, res)
        self.assertEqual(res["error_code"], "BILI_RISK_CONTROL", res)
        self.assertNotIn("bili_login.py", res["detail"])
        self.assertIn("BILIBILI_COOKIE_HEADER", res["detail"])
        self.assertIn("~/.config/video-parse/bilibili_cookies.txt", res["detail"])


if __name__ == "__main__":
    unittest.main()
