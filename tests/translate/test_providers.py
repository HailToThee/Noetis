import json
import unittest
from unittest import mock

from noetis.translate import providers


class ProviderTest(unittest.TestCase):
    def test_alibaba_sends_format_type_and_accepts_success_code(self):
        seen = {}

        def fake_open(url, *args, **kwargs):
            seen["url"] = url
            return json.dumps({"Code": "200", "Data": {"Translated": "你好"}}).encode()

        with mock.patch.object(providers, "_open", side_effect=fake_open):
            out = providers.translate("Hello", {"provider": "alibaba", "alibaba": {
                "access_key_id": "key", "access_key_secret": "secret",
            }}, "en", "zh")
        self.assertEqual(out, "你好")
        self.assertIn("FormatType=text", seen["url"])

    def test_local_provider_posts_text_and_returns_translation(self):
        seen = {}

        def fake_open(url, data, headers, timeout):
            seen["url"] = url
            seen["body"] = json.loads(data)
            return json.dumps({"translation": "你好世界"}).encode()

        with mock.patch.object(providers, "_open", side_effect=fake_open):
            out = providers.translate("Hello world", {"provider": "local", "local": {
                "url": "http://127.0.0.1:8766/",
            }}, "en", "zh")
        self.assertEqual(out, "你好世界")
        self.assertEqual(seen["url"], "http://127.0.0.1:8766/translate")
        self.assertEqual(seen["body"]["text"], "Hello world")

    def test_local_provider_rejects_other_directions(self):
        with self.assertRaises(providers.ProviderError):
            providers.translate("你好", {"provider": "local", "local": {}}, "zh", "en")

    def test_baidu_preserves_paragraph_blank_lines(self):
        def fake_open(*args, **kwargs):
            return json.dumps({"trans_result": [{"dst": "第一段。"}, {"dst": "第二段。"}]}).encode()

        with mock.patch.object(providers, "_open", side_effect=fake_open):
            out = providers.translate("Para one.\n\nPara two.", {"provider": "baidu", "baidu": {
                "appid": "id", "key": "secret",
            }}, "en", "zh")
        self.assertEqual(out, "第一段。\n\n第二段。")


if __name__ == "__main__":
    unittest.main()
