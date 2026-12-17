import json
import unittest
from pathlib import Path

from bilibili_lottery.classifier import (
    classify_dynamics,
    extract_author_uid,
    extract_opus_content,
    get_opus_id,
    parse_classified_prizes,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LATEST_FILE = PROJECT_ROOT / "dynamics" / "latest.json"


def _make_opus_info(paragraphs, author_uid=123456):
    return {
        "item": {
            "id_str": "1000",
            "modules": [
                {
                    "module_type": "MODULE_TYPE_AUTHOR",
                    "module_author": {"mid": author_uid},
                },
                {
                    "module_type": "MODULE_TYPE_CONTENT",
                    "module_content": {"paragraphs": paragraphs},
                },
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


class ParseClassifiedPrizesTests(unittest.TestCase):
    def test_categories_follow_heading_order(self):
        info = _make_opus_info(
            [
                _text_para("每日碎碎念"),
                _text_para("转发抽奖"),
                _list_para([("奖品A", "https://t.bilibili.com/111?tab=2")]),
                _list_para([("奖品B", "https://t.bilibili.com/222?tab=2")]),
                _text_para("互动抽奖"),
                _list_para([("奖品C", "https://t.bilibili.com/333?tab=2")]),
            ]
        )

        categories = parse_classified_prizes(info)

        self.assertEqual(
            categories,
            {
                "转发抽奖": [
                    {"name": "奖品A", "url": "https://t.bilibili.com/111?tab=2"},
                    {"name": "奖品B", "url": "https://t.bilibili.com/222?tab=2"},
                ],
                "充电抽奖": [],
                "预约抽奖": [],
                "互动抽奖": [
                    {"name": "奖品C", "url": "https://t.bilibili.com/333?tab=2"},
                ],
            },
        )

    def test_content_without_headings_yields_empty_categories(self):
        info = _make_opus_info(
            [
                _text_para("随便写写"),
                _list_para([("无关链接", "https://t.bilibili.com/444?tab=2")]),
            ]
        )

        categories = parse_classified_prizes(info)

        self.assertEqual(sum(len(v) for v in categories.values()), 0)


class OpusIdTests(unittest.TestCase):
    def test_id_str_format(self):
        self.assertEqual(get_opus_id({"item": {"id_str": "1220485012419248132"}}), "1220485012419248132")

    def test_legacy_dynamic_id_str_format(self):
        self.assertEqual(
            get_opus_id({"item": {"basic": {"dynamic_id_str": "999"}}}),
            "999",
        )

    def test_missing_id(self):
        self.assertEqual(get_opus_id({}), "")


class ExtractAuthorAndContentTests(unittest.TestCase):
    def test_extract_author_uid_from_list_modules(self):
        info = _make_opus_info([_text_para("hello")], author_uid=987654)
        self.assertEqual(extract_author_uid(info), 987654)

    def test_extract_author_uid_from_dict_modules(self):
        info = {"item": {"modules": {"module_author": {"mid": 555}}}}
        self.assertEqual(extract_author_uid(info), 555)

    def test_extract_opus_content(self):
        info = _make_opus_info([_text_para("第一段"), _text_para("第二段")])
        self.assertEqual(extract_opus_content(info), "第一段第二段")


class ClassifyDynamicsTests(unittest.TestCase):
    def test_classify_assigns_author_uid(self):
        info = _make_opus_info(
            [
                _text_para("转发抽奖"),
                _list_para([("奖品A", "https://t.bilibili.com/111?tab=2")]),
                _text_para("预约抽奖"),
                _list_para([("奖品B", "https://t.bilibili.com/222?tab=2")]),
            ],
            author_uid=777,
        )

        result = classify_dynamics([info])

        self.assertEqual(
            result,
            {
                "forward": [
                    {
                        "name": "奖品A",
                        "url": "https://t.bilibili.com/111?tab=2",
                        "author_uid": 777,
                    }
                ],
                "charge": [],
                "subscribe": [
                    {
                        "name": "奖品B",
                        "url": "https://t.bilibili.com/222?tab=2",
                        "author_uid": 777,
                    }
                ],
                "interact": [],
            },
        )


@unittest.skipUnless(LATEST_FILE.exists(), "缺少本地真实样例 dynamics/latest.json")
class RealFixtureCharacterizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(LATEST_FILE, encoding="utf-8") as f:
            cls.dynamics = json.load(f)

    def test_fixture_still_parses_as_expected(self):
        classified = classify_dynamics(self.dynamics)
        self.assertEqual(
            {k: len(v) for k, v in classified.items()},
            {"forward": 151, "charge": 13, "subscribe": 9, "interact": 82},
        )
        for items in classified.values():
            for item in items:
                self.assertTrue(item["url"])
                self.assertTrue(item["author_uid"])

    def test_first_dynamic_categories(self):
        categories = parse_classified_prizes(self.dynamics[0])
        self.assertEqual(
            {k: len(v) for k, v in categories.items() if v},
            {"转发抽奖": 35, "充电抽奖": 1, "预约抽奖": 2, "互动抽奖": 15},
        )


if __name__ == "__main__":
    unittest.main()
