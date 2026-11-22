"""Covers ask for good image models by name, skip ones without free quota, never accept the weak watermarking model, and
say clearly when the free image limit is used up."""
import io, json, unittest, urllib.error
from unittest import mock
from clipforge import cover


def ok(provider, model):
    return io.BytesIO(json.dumps({"provider": provider, "model": model, "data": [{"b64_json": "aGk="}]}).encode())


def no_keys(*a, **k):
    raise urllib.error.HTTPError("u", 502, "bad", {}, io.BytesIO(b'{"error":{"message":"All image providers failed (no usable keys)."}}'))


class TestDraw(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict("os.environ", {"FREELLM_API_KEY": "x"})
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(cover, "_cfg", lambda: {})
        q.start()
        self.addCleanup(q.stop)

    def test_falls_through_to_next_good_model(self):
        calls = []

        def urlopen(req, timeout=0):
            m = json.loads(req.data)["model"]
            calls.append(m)
            if len(calls) == 1:
                no_keys()
            return ok("cloudflare", m)
        with mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            raw, via = cover._draw("p")
        self.assertEqual(calls[:2], cover.MODELS[:2])
        self.assertNotIn("auto", calls)
        self.assertTrue(via.startswith("cloudflare/"))

    def test_pollinations_flux_is_the_next_step(self):
        with mock.patch.object(cover.urllib.request, "urlopen", no_keys),                 mock.patch.object(cover, "_pollinations", lambda p: (b"img", "pollinations/flux")):
            raw, via = cover._draw("p")
        self.assertEqual(via, "pollinations/flux")

    def test_quota_used_up_is_explained(self):
        def poll_down(p):
            raise urllib.error.HTTPError("u", 429, "slow down", {}, io.BytesIO(b"quota"))
        with mock.patch.object(cover.urllib.request, "urlopen", no_keys), mock.patch.object(cover, "_pollinations", poll_down):
            with self.assertRaises(cover.ImageQuotaError) as e:
                cover._draw("p")
        self.assertIn("05:30 IST", str(e.exception))
        self.assertIn("45 s", str(e.exception))


def nv_ok(b64="aGk="):
    return io.BytesIO(json.dumps({"artifacts": [{"base64": b64, "finishReason": "SUCCESS"}]}).encode())


class TestNvidia(unittest.TestCase):
    def setUp(self):
        cover._MODEL_COOLDOWN.clear()
        self.addCleanup(cover._MODEL_COOLDOWN.clear)
        q = mock.patch.object(cover, "_cfg", lambda: {})
        q.start()
        self.addCleanup(q.stop)

    def test_prompt_is_cut_to_the_800_character_limit(self):
        seen = []

        def urlopen(req, timeout=0):
            seen.append(json.loads(req.data)["prompt"])
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA"}, clear=True), mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            cover._nvidia("Style. Scene: " + "word " * 400)
        self.assertLessEqual(len(seen[0]), 790)

    def test_filtered_scene_is_retried_without_the_trigger_clause(self):
        seen = []

        def urlopen(req, timeout=0):
            prompt = json.loads(req.data)["prompt"]
            seen.append(prompt)
            if "gritty" in prompt:
                return io.BytesIO(json.dumps({"artifacts": [{"finishReason": "CONTENT_FILTERED"}]}).encode())
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA"}, clear=True), mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            raw, via = cover._nvidia("Style. Scene: a gritty roadside, a car at sunrise, long shadows, warm light")
        self.assertEqual(via, "nvidia/flux.2-klein-4b")
        self.assertNotIn("gritty", seen[-1])
        self.assertLess(len(seen), 8)

    def test_timeout_puts_the_model_on_cooldown_and_skips_other_keys(self):
        calls = []

        def urlopen(req, timeout=0):
            model = req.full_url.split("/genai/")[1]
            calls.append(model)
            if "klein" in model:
                raise TimeoutError("read timed out")
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA", "NVIDIA_API_KEY_2": "BBB"}, clear=True),                 mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            raw, via = cover._nvidia("p")
            self.assertEqual(calls[0:2], ["black-forest-labs/flux.2-klein-4b", "black-forest-labs/flux.1-dev"])   # key 2 not tried for klein
            calls.clear()
            cover._nvidia("p")
        self.assertNotIn("black-forest-labs/flux.2-klein-4b", calls)                                             # skipped for 10 minutes

    def test_no_key_means_skip(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(cover.NoNvidiaKey):
                cover._nvidia("p")

    def test_next_key_when_first_is_out_of_credits(self):
        seen = []

        def urlopen(req, timeout=0):
            key = req.get_header("Authorization")
            seen.append(key)
            if key.endswith("AAA"):
                raise urllib.error.HTTPError("u", 402, "no credits", {}, io.BytesIO(b"credits"))
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA", "NVIDIA_API_KEY_2": "BBB"}, clear=True),                 mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            raw, via = cover._nvidia("p")
        self.assertEqual(seen, ["Bearer AAA", "Bearer BBB"])           # the dead key is tried once, then the next key
        self.assertEqual(via, "nvidia/flux.2-klein-4b")

    def test_next_model_when_model_fails(self):
        calls = []

        def urlopen(req, timeout=0):
            calls.append(req.full_url.split("/genai/")[1])
            if len(calls) == 1:                                          # schnell fails with a server error -> next model
                raise urllib.error.HTTPError("u", 500, "boom", {}, io.BytesIO(b"x"))
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA"}, clear=True), mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            raw, via = cover._nvidia("p")
        self.assertEqual(calls[0], "black-forest-labs/flux.2-klein-4b")
        self.assertEqual(via, "nvidia/flux.1-dev")

    def test_square_retry_on_422(self):
        sizes = []

        def urlopen(req, timeout=0):
            b = json.loads(req.data)
            sizes.append((b["width"], b["height"]))
            if len(sizes) == 1:
                raise urllib.error.HTTPError("u", 422, "bad size", {}, io.BytesIO(b"x"))
            return nv_ok()
        with mock.patch.dict("os.environ", {"NVIDIA_API_KEY": "AAA"}, clear=True), mock.patch.object(cover.urllib.request, "urlopen", urlopen):
            cover._nvidia("p")
        self.assertEqual(sizes, [(768, 1344), (1024, 1024)])


if __name__ == "__main__":
    unittest.main()
