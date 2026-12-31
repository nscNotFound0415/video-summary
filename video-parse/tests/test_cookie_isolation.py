"""回归测试 —— yt-dlp --cookies 必须指向 work_dir 内的临时副本,绝不回写原 cookie 文件。

根因:yt-dlp 退出时会执行 cookiejar.save(),把新 Set-Cookie 写回 --cookies 指向的路径。
若直接把老三套 ``视频解析/state/bilibili_cookies.txt`` 传给 --cookies,
只要 B站下发新 Cookie,原文件就会被改写(违反「老三套零写入」红线)。
"""
from __future__ import annotations

import hashlib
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

from video_parse import audio  # noqa: E402


class CookieIsolationTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.environ.get("VIDEO_PARSE_TEST_TMP")
                         or "/home/ubuntu/scratch") / "vp_cookie_test"
        self.base.mkdir(parents=True, exist_ok=True)
        self.original = self.base / "original_cookies.txt"
        self.original.write_text(
            "# Netscape HTTP Cookie File\n"
            ".bilibili.com\tTRUE\t/\tTRUE\t9999999999\tSESSDATA\tORIGINAL_SESS\n",
            encoding="utf-8",
        )
        os.utime(self.original, ns=(1790000000123456789, 1790000000123456789))
        self.work = self.base / "work"
        if self.work.exists():
            import shutil
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True, exist_ok=True)

    def _orig_state(self):
        st = self.original.stat()
        return (hashlib.sha256(self.original.read_bytes()).hexdigest(), st.st_mtime_ns)

    def _argv_cookies(self, argv):
        i = argv.index("--cookies")
        return Path(argv[i + 1])

    def test_success_writes_only_copy_and_cleans_up(self):
        """模拟 yt-dlp 真实行为:往 --cookies 指向的文件写新内容 + 产出音频。"""
        before = self._orig_state()
        seen: dict = {}

        def fake_run(argv, **kwargs):
            ck = self._argv_cookies(argv)
            seen["cookies_path"] = ck
            seen["cookies_perm"] = ck.stat().st_mode & 0o777
            # yt-dlp cookiejar.save() 的真实效果:写回 --cookies 指向的路径
            ck.write_text("NEW_SET_COOKIE_VALUE\n", encoding="utf-8")
            audio_file = self.work / "audio.m4a"
            audio_file.write_bytes(b"fake-m4a-bytes")
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(audio, "cookie_file_path", return_value=self.original), \
             mock.patch.object(audio, "ytdlp_command", return_value=["yt-dlp"]), \
             mock.patch.object(audio.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(audio, "probe_duration", return_value=12.0):
            result = audio.download_bilibili_audio(
                "https://www.bilibili.com/video/BV1test/",
                self.work, bvid="BV1test", cid=123,
            )

        ck = seen["cookies_path"]
        self.assertNotEqual(ck.resolve(), self.original.resolve(),
                            "--cookies 不得指向仓库内原 cookie 文件")
        self.assertEqual(ck.parent.resolve(), self.work.resolve(),
                         "临时 cookie 副本必须位于本次 work_dir 内")
        self.assertEqual(seen["cookies_perm"], 0o600)
        self.assertFalse(ck.exists(), "成功后临时 cookie 副本必须被删除")
        self.assertEqual(self._orig_state(), before,
                         "原 cookie 文件内容与 mtime_ns 必须完全未变")
        self.assertEqual(result.provider_hint, "yt-dlp")
        self.assertEqual(list(self.work.glob(".ytdlp-cookies-*")), [])

    def test_timeout_cleans_copy_and_preserves_original(self):
        before = self._orig_state()
        seen: dict = {}

        def fake_run(argv, **kwargs):
            ck = self._argv_cookies(argv)
            seen["cookies_path"] = ck
            ck.write_text("PARTIAL_SET_COOKIE\n", encoding="utf-8")
            raise subprocess.TimeoutExpired(argv, 1)

        with mock.patch.object(audio, "cookie_file_path", return_value=self.original), \
             mock.patch.object(audio, "ytdlp_command", return_value=["yt-dlp"]), \
             mock.patch.object(audio.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(audio, "_durl_audio_fallback", return_value=None):
            with self.assertRaises(audio.AudioError):
                audio.download_bilibili_audio("https://b23.tv/x", self.work)

        self.assertNotEqual(seen["cookies_path"].resolve(), self.original.resolve())
        self.assertEqual(seen["cookies_path"].parent.resolve(), self.work.resolve())
        self.assertFalse(seen["cookies_path"].exists(), "超时后临时副本必须删除")
        self.assertEqual(self._orig_state(), before)
        self.assertEqual(list(self.work.glob(".ytdlp-cookies-*")), [])

    def test_nonzero_exit_cleans_copy_and_preserves_original(self):
        before = self._orig_state()
        seen: dict = {}

        def fake_run(argv, **kwargs):
            ck = self._argv_cookies(argv)
            seen["cookies_path"] = ck
            ck.write_text("UPDATED_ON_ERROR\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 1, "", "ERROR 403")

        with mock.patch.object(audio, "cookie_file_path", return_value=self.original), \
             mock.patch.object(audio, "ytdlp_command", return_value=["yt-dlp"]), \
             mock.patch.object(audio.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(audio, "_durl_audio_fallback", return_value=None):
            with self.assertRaises(audio.AudioError):
                audio.download_bilibili_audio("https://b23.tv/x", self.work)

        self.assertNotEqual(seen["cookies_path"].resolve(), self.original.resolve())
        self.assertEqual(seen["cookies_path"].parent.resolve(), self.work.resolve())
        self.assertFalse(seen["cookies_path"].exists(), "非零退出后临时副本必须删除")
        self.assertEqual(self._orig_state(), before)
        self.assertEqual(list(self.work.glob(".ytdlp-cookies-*")), [])

    def test_globbing_does_not_pick_cookie_copy(self):
        """work_dir 里同时存在临时 cookie 副本与音频时,glob('audio.*') 不得误选 cookie。"""
        before = self._orig_state()
        seen: dict = {}

        def fake_run(argv, **kwargs):
            ck = self._argv_cookies(argv)
            seen["cookies_path"] = ck
            ck.write_text("COOKIE_DATA\n", encoding="utf-8")
            (self.work / "audio.m4a").write_bytes(b"real-audio")
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(audio, "cookie_file_path", return_value=self.original), \
             mock.patch.object(audio, "ytdlp_command", return_value=["yt-dlp"]), \
             mock.patch.object(audio.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(audio, "probe_duration", return_value=10.0):
            result = audio.download_bilibili_audio("https://b23.tv/x", self.work)

        self.assertEqual(result.path.name, "audio.m4a")
        self.assertFalse(seen["cookies_path"].exists())
        self.assertEqual(self._orig_state(), before)


if __name__ == "__main__":
    unittest.main()
