import unittest

from bilibili_lottery.parser import (
    extract_dynamic_id,
    extract_opus_links,
    parse_forward_requirements,
)


def _make_opus_info(paragraphs):
    return {
        "item": {
            "id_str": "1000",
            "modules": [
                {
                    "module_type": "MODULE_TYPE_CONTENT",
                    "module_content": {"paragraphs": paragraphs},
                }
            ],
        }
    }


def _text_para(words):
    return {
        "para_type": 1,
        "text": {
            "nodes": [
                {"type": "TEXT_NODE_TYPE_WORD", "word": {"words": words}}
            ]
        },
    }


def _list_para(items):
    return {
        "para_type": 5,
        "list": {
            "items": [
                {
                    "nodes": [
                        {
                            "type": "TEXT_NODE_TYPE_RICH",
                            "rich": {"text": name, "jump_url": url},
                        }
                    ]
                }
                for name, url in items
            ]
        },
    }


class ExtractDynamicIdTests(unittest.TestCase):
    def test_short_link_with_query(self):
        self.assertEqual(
            extract_dynamic_id("https://t.bilibili.com/1219558450546081801?tab=2"),
            "1219558450546081801",
        )

    def test_opus_link(self):
        self.assertEqual(
            extract_dynamic_id("https://www.bilibili.com/opus/1219558450546081801"),
            "1219558450546081801",
        )

    def test_invalid_url(self):
        self.assertEqual(extract_dynamic_id("https://example.com/"), "")


class ExtractOpusLinksTests(unittest.TestCase):
    def test_extracts_rich_links_and_dedupes(self):
        info = _make_opus_info(
            [
                _text_para("转发抽奖"),
                _list_para(
                    [
                        ("奖品A", "https://t.bilibili.com/111?tab=2&from=share"),
                        ("奖品A重复", "https://t.bilibili.com/111?tab=2&from=share"),
                        ("音乐", "https://www.bilibili.com/video/BV123"),
                        ("奖品B", "https://www.bilibili.com/opus/222"),
                    ]
                ),
            ]
        )

        links = extract_opus_links(info)

        self.assertEqual(
            links,
            [
                {"name": "奖品A", "url": "https://t.bilibili.com/111"},
                {"name": "奖品B", "url": "https://www.bilibili.com/opus/222"},
            ],
        )

    def test_inline_text_rich_links(self):
        para = {
            "para_type": 1,
            "text": {
                "nodes": [
                    {"type": "TEXT_NODE_TYPE_WORD", "word": {"words": "点我"}},
                    {
                        "type": "TEXT_NODE_TYPE_RICH",
                        "rich": {
                            "text": "抽奖",
                            "jump_url": "https://t.bilibili.com/333?tab=2",
                        },
                    },
                ]
            },
        }
        links = extract_opus_links(_make_opus_info([para]))
        self.assertEqual(links, [{"name": "抽奖", "url": "https://t.bilibili.com/333"}])


class ParseForwardRequirementsTests(unittest.TestCase):
    def test_all_operations(self):
        result = parse_forward_requirements("关注UP主并转发，评论+点赞即可参与")
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )

    def test_repost_only(self):
        result = parse_forward_requirements("转发本条动态即可")
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": False, "like": False},
        )

    def test_follow_comment(self):
        result = parse_forward_requirements("关注并评论抽一位")
        self.assertEqual(
            result,
            {"follow": True, "repost": False, "comment": True, "like": False},
        )

    def test_empty_text(self):
        self.assertEqual(
            parse_forward_requirements(""),
            {"follow": False, "repost": False, "comment": False, "like": False},
        )


if __name__ == "__main__":
    unittest.main()
