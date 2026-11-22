"""Live-stream focus: chat as a clip signal, cloud transcription with local fallback, game-aware hashtags. No network."""
import io, json, os, unittest
from unittest import mock
import numpy as np
from clipforge import analyze, chatsignal
from clipforge.research import metadata_guard as g


class TestChatSignal(unittest.TestCase):
    def test_burst_is_found_a_few_seconds_early_and_spam_is_ignored(self):
        steady = [(i * 1.0, "mast") for i in range(0, 300, 3)]
        burst = [(120 + k * 0.2, f"kya baat hai {k}") for k in range(60)]            # 60 different messages around second 120-132
        s = chatsignal.series(steady + burst, 300)
        self.assertTrue(110 <= int(s.argmax()) <= 125)                               # shifted earlier by the chat lag
        spam = [(i * 0.5, "transfer money for saving account") for i in range(200)]
        self.assertEqual(float(chatsignal.series(spam, 300).max()), 0.0)             # begging / pasted text carries no signal
        self.assertEqual(float(chatsignal.series([(1, "hi")] * 5, 100).max()), 0.0)  # too little chat to mean anything

    def test_chunk_clock_comes_from_the_file_name(self):
        import datetime
        t = chatsignal.chunk_start("x/chunk_20261121-231616.ts")
        self.assertEqual(datetime.datetime.fromtimestamp(t).strftime("%H:%M:%S"), "23:16:16")
        self.assertIsNone(chatsignal.chunk_start("x/other.mp4"))


class TestCloudTranscribe(unittest.TestCase):
    def test_none_without_a_key_so_the_local_model_is_used(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FREELLM_API_KEY", None)
            self.assertIsNone(analyze.transcribe_cloud("nofile.ts", 0, 30, None))

    def test_returns_one_segment_and_none_on_errors(self):
        class R(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        fake_ff = mock.Mock(return_value=mock.Mock(stdout=b"mp3bytes"))
        with mock.patch.dict(os.environ, {"FREELLM_API_KEY": "k"}), mock.patch("subprocess.run", fake_ff), \
                mock.patch("urllib.request.urlopen", return_value=R(json.dumps({"text": " Why are we not able to leave? "}).encode())):
            segs = analyze.transcribe_cloud("x.ts", 10, 40, None)
        self.assertEqual(segs, [{"start": 0.0, "end": 30.0, "text": "Why are we not able to leave?", "words": []}])
        with mock.patch.dict(os.environ, {"FREELLM_API_KEY": "k"}), mock.patch("subprocess.run", fake_ff), \
                mock.patch("urllib.request.urlopen", side_effect=OSError("router down")):
            self.assertIsNone(analyze.transcribe_cloud("x.ts", 10, 40, None))


class TestGameAwareHashtags(unittest.TestCase):
    def test_a_live_gta_stream_keeps_gta_hashtags_even_if_the_title_does_not_say_gta(self):
        ctx = {"source": {"title": "CarryisLive", "channel": "live"}, "transcript": ""}
        title = "He drove straight into the sea"
        self.assertEqual(g.fix_hashtags(["#GamingShorts"], title, ctx, fillers=["#GTA6", "#GTA6Gameplay", "#GTAVI"]), ["#GamingShorts"])
        ctx["source"]["game"] = "GTA 6"
        self.assertGreaterEqual(len(g.fix_hashtags(["#GamingShorts"], title, ctx, fillers=["#GTA6", "#GTA6Gameplay", "#GTAVI"])), 3)


if __name__ == "__main__":
    unittest.main()
