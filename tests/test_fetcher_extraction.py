import unittest

from bilibili_lottery.sources import (
    extract_author_from_feed_item,
    extract_text_from_feed_item,
    get_publish_timestamp,
    is_lottery_text,
)


def _make_feed_item(desc_texts=(), opus_summary=None, author_name="UP", author_mid=123):
    module_dynamic = {}
    if desc_texts:
        module_dynamic["desc"] = {
            "rich_text_nodes": [{"text": t} for t in desc_texts]
        }
    if opus_summary is not None:
        module_dynamic["major"] = {
            "type": "MAJOR_TYPE_OPUS",
            "opus": {"summary": {"text": opus_summary}},
        }

    return {
        "id_str": "999",
        "modules": {
            "module_author": {"name": author_name, "mid": author_mid},
            "module_dynamic": module_dynamic,
        },
    }


class FeedItemExtractionTests(unittest.TestCase):
    def test_extract_text_from_desc_nodes(self):
        item = _make_feed_item(desc_texts=["关注", "并转发抽奖"])
        self.assertEqual(extract_text_from_feed_item(item), "关注并转发抽奖")

    def test_extract_text_from_opus_summary(self):
        item = _make_feed_item(opus_summary="评论抽一位送周边")
        self.assertEqual(extract_text_from_feed_item(item), "评论抽一位送周边")

    def test_extract_text_combines_both_sources(self):
        item = _make_feed_item(desc_texts=["前文"], opus_summary="后文")
        self.assertEqual(extract_text_from_feed_item(item), "前文后文")

    def test_extract_text_handles_non_dict_item(self):
        self.assertEqual(extract_text_from_feed_item({}), "")
        self.assertEqual(extract_text_from_feed_item({"modules": []}), "")

    def test_extract_author(self):
        item = _make_feed_item(author_name="测试UP", author_mid=456)
        self.assertEqual(extract_author_from_feed_item(item), ("测试UP", 456))
        self.assertEqual(extract_author_from_feed_item({}), ("", 0))

    def test_is_lottery_text(self):
        self.assertTrue(is_lottery_text("关注并转发抽奖"))
        self.assertTrue(is_lottery_text("抽一位送大会员"))
        self.assertTrue(is_lottery_text("关注并转发，明天开奖，抽一位送大会员"))
        self.assertTrue(is_lottery_text("为纪念角色PV公开，我们将随机抽出1名幸运会长赠送该角色"))
        self.assertTrue(is_lottery_text("转赞关平，揪一位限定周边"))
        self.assertTrue(is_lottery_text("心动象限开售啦，转关评，揪1"))
        self.assertTrue(is_lottery_text("互动有奖：转发动态赢周边"))
        self.assertFalse(is_lottery_text("今天天气不错"))
        self.assertFalse(is_lottery_text(""))

    def test_is_lottery_text_excludes_winning_announcements(self):
        self.assertFalse(
            is_lottery_text(
                "恭喜@Re--CREATORS@怀云栖梦@神秘之牛牛等10位同学中奖，"
                "已私信通知，详情请点击抽奖查看。"
            )
        )
        self.assertFalse(
            is_lottery_text(
                "恭喜@雾御鲨 @RuaTATA 在本次抽奖活动中，"
                "幸运抽得【生于午夜】Steam激活码！已后台私信通知！"
            )
        )
        self.assertFalse(is_lottery_text("本次抽奖活动中奖名单已公布"))
        self.assertFalse(is_lottery_text("开奖结果如下"))
        self.assertFalse(is_lottery_text("抽奖结果已出炉"))


class PublishTimestampTests(unittest.TestCase):
    def test_dict_modules(self):
        info = {"item": {"modules": {"module_author": {"pub_ts": 1700000000}}}}
        self.assertEqual(get_publish_timestamp(info), 1700000000)

    def test_list_modules(self):
        info = {
            "item": {
                "modules": [
                    {"module_type": "MODULE_TYPE_AUTHOR", "module_author": {"pub_ts": "1700000001"}}
                ]
            }
        }
        self.assertEqual(get_publish_timestamp(info), 1700000001)

    def test_missing_timestamp(self):
        self.assertEqual(get_publish_timestamp({}), 0)


if __name__ == "__main__":
    unittest.main()
