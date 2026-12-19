import unittest
from typing import Any, cast

from bilibili_lottery.normalize import (
    extract_author_uid,
    extract_links,
    extract_text,
    get_publish_timestamp,
    iter_content_blocks,
)


class DictModulesTests(unittest.TestCase):
    def test_extracts_text_links_author_and_timestamp(self):
        info = {
            "modules": {
                "module_author": {
                    "user": {"mid": "200"},
                    "pub_ts": "1700000000",
                },
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [
                            {
                                "type": "TEXT_NODE_TYPE_WORD",
                                "word": {"words": "转发抽奖"},
                            },
                            {
                                "type": "TEXT_NODE_TYPE_WORD",
                                "word": {"words": "点我"},
                                "jump_url": "//t.bilibili.com/101?x=1",
                            },
                        ]
                    },
                    "major": {
                        "type": "MAJOR_TYPE_OPUS",
                        "opus": {
                            "summary": {
                                "rich_text_nodes": [
                                    {
                                        "type": "TEXT_NODE_TYPE_WORD",
                                        "word": {"words": "互动抽奖"},
                                    }
                                ]
                            }
                        },
                    },
                },
            }
        }

        self.assertEqual(extract_text(info), "转发抽奖点我互动抽奖")
        self.assertEqual(
            extract_links(info),
            [{"name": "点我", "url": "https://t.bilibili.com/101?x=1"}],
        )
        self.assertEqual(extract_author_uid(info), 200)
        self.assertEqual(get_publish_timestamp(info), 1700000000)

    def test_opus_plain_text_is_split_into_blocks(self):
        info = {
            "modules": {
                "module_dynamic": {
                    "major": {
                        "opus": {
                            "summary": {"text": "第一行\n\n第二行"}
                        }
                    }
                }
            }
        }

        blocks = iter_content_blocks(info)
        self.assertEqual([block["text"] for block in blocks], ["第一行", "第二行"])
        self.assertTrue(all(block["heading_eligible"] for block in blocks))

    def test_rich_text_preferred_over_word(self):
        info = {
            "modules": {
                "module_dynamic": {
                    "desc": {
                        "rich_text_nodes": [
                            {
                                "rich": {
                                    "text": "富文本",
                                    "jump_url": "https://www.bilibili.com/opus/102",
                                },
                                "word": {"words": "旧文本"},
                            }
                        ]
                    }
                }
            }
        }

        self.assertEqual(extract_text(info), "富文本")
        self.assertEqual(
            extract_links(info),
            [
                {
                    "name": "富文本",
                    "url": "https://www.bilibili.com/opus/102",
                }
            ],
        )


class ListModulesTests(unittest.TestCase):
    def test_legacy_paragraphs_and_list_items(self):
        info = {
            "item": {
                "modules": [
                    {
                        "module_type": "MODULE_TYPE_AUTHOR",
                        "module_author": {"mid": 300, "pub_ts": 1700000001},
                    },
                    {
                        "module_type": "MODULE_TYPE_CONTENT",
                        "module_content": {
                            "paragraphs": [
                                {
                                    "text": {
                                        "nodes": [
                                            {
                                                "type": "TEXT_NODE_TYPE_WORD",
                                                "word": {"words": "正文"},
                                            }
                                        ]
                                    }
                                },
                                {
                                    "list": {
                                        "items": [
                                            {
                                                "nodes": [
                                                    {
                                                        "type": "TEXT_NODE_TYPE_WORD",
                                                        "word": {"words": "列表项"},
                                                    }
                                                ]
                                            }
                                        ]
                                    }
                                },
                            ]
                        },
                    },
                ]
            }
        }

        blocks = iter_content_blocks(info)
        self.assertEqual([block["text"] for block in blocks], ["正文", "列表项"])
        self.assertTrue(blocks[0]["include_in_text"])
        self.assertFalse(blocks[1]["include_in_text"])
        self.assertEqual(extract_text(info), "正文")
        self.assertEqual(extract_author_uid(info), 300)
        self.assertEqual(get_publish_timestamp(info), 1700000001)


class MalformedDataTests(unittest.TestCase):
    def test_non_dict_input(self):
        self.assertEqual(iter_content_blocks(cast(Any, None)), [])
        self.assertEqual(extract_text(cast(Any, [])), "")
        self.assertEqual(extract_links(cast(Any, "bad")), [])
        self.assertEqual(extract_author_uid(cast(Any, None)), 0)
        self.assertEqual(get_publish_timestamp(cast(Any, None)), 0)

    def test_unknown_modules_shape(self):
        info = {"modules": "unexpected"}
        self.assertEqual(iter_content_blocks(info), [])
        self.assertEqual(extract_text(info), "")
        self.assertEqual(extract_author_uid(info), 0)
        self.assertEqual(get_publish_timestamp(info), 0)


if __name__ == "__main__":
    unittest.main()
