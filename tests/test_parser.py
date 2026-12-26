import unittest

from bilibili_lottery.parser import (
    extract_dynamic_id,
    extract_opus_links,
    parse_forward_requirements,
    parse_opus_page_links,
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


class ParseOpusPageLinksTests(unittest.TestCase):
    def test_extracts_content_links_only_and_dedupes(self):
        html = """
        <html><body>
          <div class="sidebar">
            <a href="https://t.bilibili.com/999">推荐链接</a>
          </div>
          <div class="opus-module-content">
            <a href="https://t.bilibili.com/111?tab=2">抽奖一</a>
            <a href="https://www.bilibili.com/opus/111?spm=1">重复链接</a>
            <a href="https://www.bilibili.com/opus/222">抽奖二&#8203;</a>
            <a href="https://www.bilibili.com/video/BV123">视频</a>
          </div>
        </body></html>
        """
        self.assertEqual(
            parse_opus_page_links(html),
            [
                {"name": "抽奖一", "url": "https://t.bilibili.com/111"},
                {"name": "抽奖二", "url": "https://www.bilibili.com/opus/222"},
            ],
        )

    def test_missing_content_returns_empty(self):
        self.assertEqual(parse_opus_page_links("<html></html>"), [])


class ParseForwardRequirementsTests(unittest.TestCase):
    def test_all_operations(self):
        result = parse_forward_requirements("关注UP主并转发，评论+点赞即可参与")
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )

    def test_short_format_repost_comment(self):
        result = parse_forward_requirements(
            "【转 + 评】抽送门票！评论区聊聊"
        )
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": True, "like": False},
        )

    def test_short_format_follow_repost(self):
        result = parse_forward_requirements(
            "互动抽奖【关+转】随机抽送300元JD卡。评论区晒图"
        )
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": False, "like": False},
        )

    def test_comment_section_draw_requires_comment(self):
        result = parse_forward_requirements("转发抽奖，评论区抽一位")
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": True, "like": False},
        )

    def test_comment_section_action_phrases(self):
        for text in (
            "评论区随机抽一位",
            "评论区集合！抽三位送周边",
            "评论区来交个坐标，抽一位送书",
            "随机抽取3位评论区的幸运小伙伴",
        ):
            with self.subTest(text=text):
                result = parse_forward_requirements(text)
                self.assertTrue(result["comment"])

    def test_comment_section_mention_without_action(self):
        result = parse_forward_requirements("转发抽奖，评论区置顶传送门")
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": False, "like": False},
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

    def test_contiguous_shorthand_actions(self):
        result = parse_forward_requirements("转赞关平，揪一位限定周边")
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )

    def test_slang_juander_comment(self):
        result = parse_forward_requirements("【卷+瓶】揪2位粉丝各送实体书*1")
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": True, "like": False},
        )

    def test_contiguous_slang_four_actions(self):
        result = parse_forward_requirements("（此条有抽奖，卷管赞平4连揪1宝子）")
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )

    def test_regular_text_does_not_match_shorthand(self):
        result = parse_forward_requirements("相关内容请看评论区")
        self.assertEqual(
            result,
            {"follow": False, "repost": False, "comment": False, "like": False},
        )

    def test_emoji_actions_with_follow(self):
        result = parse_forward_requirements(
            "关🐷@某UP主 👍+ 💬 +⭐️+♻ 晒出你的圣诞桌面"
        )
        self.assertEqual(
            result,
            {"follow": True, "repost": True, "comment": True, "like": True},
        )

    def test_emoji_actions_with_standalone_pig(self):
        result = parse_forward_requirements(
            "🐷+❤️+⭐️+💬 在plq分享你的圣诞日常"
        )
        self.assertEqual(
            result,
            {"follow": True, "repost": False, "comment": True, "like": True},
        )

    def test_pig_emoji_inside_word_is_not_follow(self):
        result = parse_forward_requirements("转发抽奖送小猪🐷周边")
        self.assertEqual(
            result,
            {"follow": False, "repost": True, "comment": False, "like": False},
        )

    def test_empty_text(self):
        self.assertEqual(
            parse_forward_requirements(""),
            {"follow": False, "repost": False, "comment": False, "like": False},
        )

    def test_require_match_raises_when_nothing_recognized(self):
        with self.assertRaisesRegex(ValueError, "未解析到任何参与要求"):
            parse_forward_requirements("这是一条普通动态", require_match=True)

    def test_require_match_allows_recognized_action(self):
        self.assertEqual(
            parse_forward_requirements("转发即可", require_match=True),
            {"follow": False, "repost": True, "comment": False, "like": False},
        )


if __name__ == "__main__":
    unittest.main()
