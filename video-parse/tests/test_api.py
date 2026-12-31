"""video_parse 单元测试 —— 全部 mock 外部网络/子进程/ASR,不花钱、不依赖外网。

跑法(在 ``本地应用/tools/video-parse`` 下)::

    PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOL_ROOT = Path(__file__).resolve().parent.parent
if str(TOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOL_ROOT))

sys.dont_write_bytecode = True

from video_parse import api, audio, bili, cli, quality  # noqa: E402


# ---------------------------------------------------------------- 夹具

def make_segments(n: int = 5, *, step: float = 2.0, start: float = 0.0,
                  text: str = "这是一句测试文本") -> list[dict]:
    return [
        {"start": start + i * step, "end": start + i * step + step,
         "text": f"{text}{i}"}
        for i in range(n)
    ]


class FakeBiliVideo:
    """伪装的 ``bili.BiliVideo``。"""

    def __init__(self, *, bvid="BV1test", cid=12345, title="测试标题",
                 duration=600, segments=None, exclusive=False, entitled=True,
                 warnings=None, subtitle_lang="中文 (自动生成)"):
        self.bvid = bvid
        self.aid = 999
        self.cid = cid
        self.title = title
        self.owner = "某UP"
        self.duration = duration
        self.page = 1
        self.pages = []
        self.url = f"https://www.bilibili.com/video/{bvid}/"
        self.subtitle_lang = subtitle_lang
        self.segments = segments if segments is not None else []
        self.subtitle_available = bool(self.segments)
        self.exclusive = exclusive
        self.entitled = entitled
        self.cookie_used = True
        self.warnings = warnings or []
        self.canonical_id = f"bili:{bvid}:cid{cid}"


class VideoParseTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.environ.get("VIDEO_PARSE_TEST_TMP")
                       or "/home/ubuntu/scratch") / "vp_test"
        self.out = self.tmp / f"out_{self.id()}"
        # 每次跑都清空 —— 缓存测试依赖「首次没有 result.json」
        if self.out.exists():
            shutil.rmtree(self.out, ignore_errors=True)
        self.out.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------- 1. 输入解析

class TestInputParsing(VideoParseTestBase):
    def test_bv_url(self):
        p = bili.parse_input("https://www.bilibili.com/video/BV1abcdefghij/")
        self.assertEqual(p["kind"], "bili")
        self.assertEqual(p["bvid"], "BV1abcdefghij")

    def test_page_param(self):
        p = bili.parse_input("https://www.bilibili.com/video/BV1abcdefghij/?p=3")
        self.assertEqual(p["kind"], "bili")
        self.assertEqual(bili.extract_page_param(p["raw"]), 3)

    def test_bare_bv(self):
        p = bili.parse_input("BV1abcdefghij")
        self.assertEqual(p["kind"], "bili")
        self.assertEqual(p["bvid"], "BV1abcdefghij")

    def test_b23_short_link(self):
        p = bili.parse_input("https://b23.tv/AbCdEf")
        self.assertEqual(p["kind"], "bili")
        self.assertTrue(p["short_url"])

    def test_share_text(self):
        p = bili.parse_input("7.29 复制打开抖音,看看 https://www.bilibili.com/video/BV1abcdefghij/ 的精彩内容")
        self.assertEqual(p["kind"], "bili")
        self.assertEqual(p["bvid"], "BV1abcdefghij")

    def test_unsupported_platforms(self):
        for url, name in [
            ("https://www.douyin.com/video/123", "抖音"),
            ("https://v.douyin.com/abc/", "抖音"),
            ("https://www.youtube.com/watch?v=abc", "YouTube"),
            ("https://youtu.be/abc", "YouTube"),
            ("https://www.xiaohongshu.com/explore/abc", "小红书"),
            ("https://weibo.com/abc", "微博"),
        ]:
            p = bili.parse_input(url)
            self.assertEqual(p["kind"], "unsupported", url)
            self.assertEqual(p["platform"], name)

    def test_local_path(self):
        p = bili.parse_input("/home/ubuntu/scratch/some.mp3")
        self.assertEqual(p["kind"], "local")


# ---------------------------------------------------------------- 2. 原生字幕

class TestNativeSubtitle(VideoParseTestBase):
    def test_native_subtitle_skips_download_and_asr(self):
        segs = make_segments(30)
        video = FakeBiliVideo(segments=segs)
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(audio, "download_bilibili_audio") as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("BV1test", out_dir=self.out)

        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["source_kind"], "native_subtitle")
        self.assertEqual(res["timestamp_precision"], "exact")
        self.assertGreater(res["segment_count"], 20)
        self.assertEqual(dl.call_count, 0, "原生字幕不应下载音轨")
        self.assertEqual(asr.call_count, 0, "原生字幕不应调用 ASR")
        self.assertTrue(Path(res["files"]["transcript"]).exists())
        self.assertTrue(Path(res["files"]["segments"]).exists())
        self.assertTrue(Path(res["files"]["result"]).exists())


# ---------------------------------------------------------------- 3. 风控

class TestRiskControl(VideoParseTestBase):
    def test_412_risk_control_blocks(self):
        err = bili.BiliError("HTTP 412 on url", code="BILI_RISK_CONTROL", http_status=412)
        with mock.patch.object(bili, "fetch_video", side_effect=err), \
             mock.patch.object(audio, "download_bilibili_audio") as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("BV1test", out_dir=self.out)

        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["exit_code"], 3)
        self.assertEqual(res["error_code"], "BILI_RISK_CONTROL")
        self.assertEqual(dl.call_count, 0, "风控不得降级下载")
        self.assertEqual(asr.call_count, 0, "风控不得降级 ASR")

    def test_auth_required(self):
        err = bili.BiliError("not logged in", code="AUTH_REQUIRED", http_status=401)
        with mock.patch.object(bili, "fetch_video", side_effect=err):
            res = api.transcribe("BV1test", out_dir=self.out)
        self.assertEqual(res["exit_code"], 3)
        self.assertEqual(res["error_code"], "AUTH_REQUIRED")


# ---------------------------------------------------------------- 4. 无权益

class TestNoEntitlement(VideoParseTestBase):
    def test_no_entitlement_blocks(self):
        video = FakeBiliVideo(exclusive=True, entitled=False)
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(audio, "download_bilibili_audio") as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("BV1test", out_dir=self.out)

        self.assertEqual(res["status"], "blocked")
        self.assertEqual(res["exit_code"], 5)
        self.assertEqual(res["error_code"], "NO_ENTITLEMENT")
        self.assertTrue(res["title"])
        self.assertTrue(res["source_url"])
        self.assertEqual(dl.call_count, 0, "无权益不得下载")
        self.assertEqual(asr.call_count, 0, "无权益不得 ASR")
        self.assertFalse((self.out / "transcript.md").exists(),
                         "无权益不得写 transcript.md 冒充成功")


# ---------------------------------------------------------------- 5. 无字幕 → 下载 + ASR

class TestAsrFlow(VideoParseTestBase):
    def test_no_subtitle_goes_through_asr(self):
        from video_parse import asr as asr_mod
        video = FakeBiliVideo(segments=[], duration=600)
        artifact = audio.AudioArtifact(path=self.out / "audio.m4a",
                                       duration_sec=600.0, bytes=1024)
        asr_result = asr_mod.ASRResult(
            segments=make_segments(10), provider="minimax",
            media_info={"failed_chunks": 0, "trusted_ranges": [[0.0, 20.0]]},
            attempts=[{"provider": "minimax", "ok": True}],
        )
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(audio, "download_bilibili_audio", return_value=artifact), \
             mock.patch.object(api, "_do_asr", return_value=asr_result):
            res = api.transcribe("BV1test", out_dir=self.out)

        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["source_kind"], "asr")
        self.assertEqual(res["timestamp_precision"], "approximate")
        self.assertEqual(res["asr_provider"], "minimax")
        self.assertEqual(res["segment_count"], 10)
        self.assertTrue(res["coverage"])
        self.assertTrue(Path(res["files"]["transcript"]).exists())


# ---------------------------------------------------------------- 6. 短读

class TestShortRead(VideoParseTestBase):
    def test_short_read_retries_once_then_fails(self):
        video = FakeBiliVideo(segments=[], duration=600)
        artifact = audio.AudioArtifact(path=self.out / "audio.m4a",
                                       duration_sec=180.0, bytes=1024)
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(audio, "download_bilibili_audio",
                               return_value=artifact) as dl, \
             mock.patch.object(api, "_do_asr") as asr:
            res = api.transcribe("BV1test", out_dir=self.out)

        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["exit_code"], 6)
        self.assertEqual(res["error_code"], "AUDIO_SHORT_READ")
        self.assertEqual(dl.call_count, 2, "短读应换格式重试一次")
        self.assertEqual(asr.call_count, 0, "短读音频不得送 ASR")


# ---------------------------------------------------------------- 7. 多通道兜底

class TestProviderFallback(VideoParseTestBase):
    def test_minimax_fails_then_gemini(self):
        from video_parse import asr as asr_mod
        seen_env: list[str] = []

        class FakeAsrOnline:
            REFUSAL_PATTERNS = ("未检测到音频",)

            @staticmethod
            def transcribe_online_with_media(audio_path):
                prov = os.environ.get("ASR_ONLINE_PROVIDER")
                seen_env.append(prov)
                if prov == "minimax":
                    raise RuntimeError("上游 500")
                return make_segments(3), {"provider": "gemini", "failed_chunks": 0}

        with mock.patch.object(asr_mod, "_load_asr_online", return_value=FakeAsrOnline):
            res = asr_mod.transcribe(Path("/tmp/x.mp3"), provider="auto")
        self.assertEqual(res.provider, "gemini")
        self.assertEqual(seen_env, ["minimax", "gemini"],
                         "两次调用必须是 minimax / gemini")
        self.assertNotIn("ASR_ONLINE_PROVIDER", os.environ,
                         "调用后环境变量必须恢复")

    def test_env_restored_after_call(self):
        from video_parse import asr as asr_mod
        os.environ.pop("ASR_ONLINE_PROVIDER", None)

        class FakeAsrOnline:
            REFUSAL_PATTERNS = ()

            @staticmethod
            def transcribe_online_with_media(audio_path):
                return make_segments(3), {"provider": "minimax"}

        with mock.patch.object(asr_mod, "_load_asr_online", return_value=FakeAsrOnline):
            asr_mod.transcribe(Path("/tmp/x.mp3"), provider="minimax")
        self.assertIsNone(os.environ.get("ASR_ONLINE_PROVIDER"))

    def test_all_providers_failed(self):
        from video_parse import asr as asr_mod
        sample = self.tmp / "sample.mp3"
        sample.parent.mkdir(parents=True, exist_ok=True)
        sample.write_bytes(b"fake-audio-bytes")

        class FakeAsrOnline:
            REFUSAL_PATTERNS = ()

            @staticmethod
            def transcribe_online_with_media(audio_path):
                raise RuntimeError("上游全挂")

        with mock.patch.object(asr_mod, "_load_asr_online", return_value=FakeAsrOnline), \
             mock.patch.object(audio, "prepare_local_audio",
                               return_value=audio.AudioArtifact(path=sample,
                                                               duration_sec=10.0,
                                                               bytes=16)):
            res = api.transcribe(str(sample), out_dir=self.out)
        self.assertEqual(res["exit_code"], 6)
        self.assertEqual(res["error_code"], "ALL_ASR_PROVIDERS_FAILED")
        self.assertEqual(len(res["asr_attempts"]), 2)
        self.assertTrue(all(a["ok"] is False for a in res["asr_attempts"]))


# ---------------------------------------------------------------- 8. 空/拒答

class TestRefusalGate(VideoParseTestBase):
    def test_empty_segments_rejected(self):
        from video_parse import asr as asr_mod
        fake = mock.Mock()
        fake.REFUSAL_PATTERNS = ("未检测到音频",)
        ok, why = asr_mod.validate_segments([], fake)
        self.assertFalse(ok)

    def test_placeholder_text_rejected(self):
        from video_parse import asr as asr_mod
        fake = mock.Mock()
        fake.REFUSAL_PATTERNS = ("未检测到音频",)
        segs = [{"start": 0.0, "end": 1.0, "text": "未检测到音频文件，无法转写"}]
        ok, why = asr_mod.validate_segments(segs, fake)
        self.assertFalse(ok)
        self.assertIn("拒答", why)

    def test_normal_speech_not_killed(self):
        from video_parse import asr as asr_mod
        fake = mock.Mock()
        fake.REFUSAL_PATTERNS = ("未检测到音频",)
        segs = [{"start": 0.0, "end": 1.0, "text": "我没听到你刚才说什么，请再说一遍"}]
        ok, _ = asr_mod.validate_segments(segs, fake)
        self.assertTrue(ok)


# ---------------------------------------------------------------- 9. 覆盖缺口

class TestCoverage(VideoParseTestBase):
    def test_gap_warning(self):
        segs = [{"start": 0.0, "end": 10.0, "text": "开头"},
                {"start": 45.0, "end": 55.0, "text": "结尾"}]
        cov = quality.compute_coverage(segs, 100.0)
        self.assertGreaterEqual(cov.max_gap_sec, 30)
        warns = quality.build_warnings(segs, 100.0, cov)
        self.assertTrue(any("coverage_gap" in w for w in warns), warns)

    def test_coverage_low_warning(self):
        segs = [{"start": 0.0, "end": 10.0, "text": "一点内容"}]
        cov = quality.compute_coverage(segs, 300.0)
        warns = quality.build_warnings(segs, 300.0, cov)
        self.assertTrue(any("coverage_low" in w for w in warns), warns)


# ---------------------------------------------------------------- 10. 缓存

class TestCache(VideoParseTestBase):
    def test_cache_hit_skips_asr(self):
        from video_parse import asr as asr_mod
        video = FakeBiliVideo(segments=make_segments(30))
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(api, "_do_asr") as asr:
            first = api.transcribe("BV1test", out_dir=self.out)
            second = api.transcribe("BV1test", out_dir=self.out)
        self.assertEqual(first["cache_hit"], False)
        self.assertEqual(second["cache_hit"], True)
        self.assertEqual(asr.call_count, 0)
        self.assertEqual(second["segment_count"], first["segment_count"])

    def test_no_cache_forces_rerun(self):
        video = FakeBiliVideo(segments=make_segments(30))
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(api, "_do_asr") as asr:
            api.transcribe("BV1test", out_dir=self.out)
            again = api.transcribe("BV1test", out_dir=self.out, no_cache=True)
        self.assertEqual(again["cache_hit"], False)


# ---------------------------------------------------------------- 11. 摘要隔离

class TestSummaryIsolation(VideoParseTestBase):
    def test_summary_failure_keeps_transcript(self):
        from video_parse import summarize as sum_mod
        video = FakeBiliVideo(segments=make_segments(30))
        with mock.patch.object(bili, "fetch_video", return_value=video), \
             mock.patch.object(sum_mod, "summarize_transcript",
                               side_effect=sum_mod.SummaryError("超时")):
            res = api.transcribe("BV1test", out_dir=self.out, summary=True)
        self.assertEqual(res["status"], "succeeded")
        self.assertEqual(res["exit_code"], 0)
        self.assertEqual(res["summary_status"], "failed")
        self.assertTrue(Path(res["files"]["transcript"]).exists())
        self.assertTrue(res["summary_error"])


# ---------------------------------------------------------------- 12. CLI 子进程

class TestCliSubprocess(VideoParseTestBase):
    def _run_cli(self, *args):
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return subprocess.run(
            [sys.executable, str(TOOL_ROOT / "bin" / "video-parse"), *args],
            capture_output=True, text=True, env=env, timeout=120,
        )

    def test_help_exit_0(self):
        p = self._run_cli("--help")
        self.assertEqual(p.returncode, 0)

    def test_douyin_exit_4_and_clean_json(self):
        p = self._run_cli("https://www.douyin.com/video/123")
        self.assertEqual(p.returncode, 4)
        data = json.loads(p.stdout)  # 一次解析成功 = 无横幅污染
        self.assertEqual(data["error_code"], "UNSUPPORTED_PLATFORM")

    def test_missing_file_exit_2(self):
        p = self._run_cli("/nonexistent/x.mp3")
        self.assertEqual(p.returncode, 2)
        data = json.loads(p.stdout)
        self.assertEqual(data["error_code"], "INVALID_INPUT")

    def test_stdout_is_single_json_object(self):
        p = self._run_cli("https://www.douyin.com/video/123")
        self.assertEqual(p.stdout.strip().count("\n"), 0, "默认 stdout 必须是单行 JSON")


if __name__ == "__main__":
    unittest.main()
