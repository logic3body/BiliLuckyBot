import unittest

from bilibili_lottery.redact import sanitize_error, sanitize_text


class RedactTests(unittest.TestCase):
    def test_masks_cookie_assignments(self):
        sessdata = "SESS" + "DATA=" + "a" * 40
        bili_jct = "bili_" + "jct=" + "b" * 32
        result = sanitize_text(f"header {sessdata}; {bili_jct}")

        self.assertNotIn("a" * 20, result)
        self.assertNotIn("b" * 20, result)
        self.assertIn("SESSDATA=***", result)
        self.assertIn("bili_jct=***", result)

    def test_masks_entire_cookie_header(self):
        sessdata = "SESS" + "DATA=" + "a" * 40
        result = sanitize_text(f"Cookie: {sessdata}")

        self.assertEqual(result, "Cookie: ***")
        self.assertNotIn("a" * 20, result)

    def test_masks_json_credentials(self):
        raw = (
            '{"sessdata": "'
            + "c" * 40
            + '", "ac_time_value": "'
            + "d" * 40
            + '"}'
        )
        result = sanitize_text(raw)

        self.assertNotIn("c" * 20, result)
        self.assertNotIn("d" * 20, result)
        self.assertIn('"sessdata": "***"', result)
        self.assertIn('"ac_time_value": "***"', result)

    def test_masks_serverchan_key(self):
        sct = "SCT" + "123" + "T" + "x" * 12
        result = sanitize_text(f"推送密钥 {sct} 已配置")

        self.assertNotIn(sct, result)
        self.assertIn("SCT***", result)

    def test_masks_generic_token_and_limits_length(self):
        value = "token=" + "e" * 100
        result = sanitize_text(value, limit=40)

        self.assertTrue(result.startswith("token=***"))
        self.assertLessEqual(len(result), 40)

    def test_normal_text_is_preserved(self):
        self.assertEqual(sanitize_text("网络超时"), "网络超时")
        self.assertEqual(sanitize_text(""), "")
        self.assertEqual(sanitize_text(None), "")

    def test_sanitize_error_uses_type_when_message_empty(self):
        self.assertEqual(sanitize_error(RuntimeError()), "RuntimeError")

    def test_sanitize_error_masks_exception_message(self):
        sessdata = "SESS" + "DATA=" + "f" * 40
        exc = RuntimeError(f"请求失败 {sessdata}")
        result = sanitize_error(exc)

        self.assertNotIn("f" * 20, result)
        self.assertIn("SESSDATA=***", result)
        self.assertLessEqual(len(result), 120)


if __name__ == "__main__":
    unittest.main()
