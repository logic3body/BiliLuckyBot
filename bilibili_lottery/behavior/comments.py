"""行为模块评论模板与近期去重"""

TEMPLATES = {
    "general": (
        "内容很有意思",
        "看完很有收获",
        "这个分享不错",
        "做得挺用心的",
        "感觉挺有意思的",
        "支持一下作者",
    ),
    "tech": (
        "讲得很清楚",
        "思路很清晰",
        "解释很到位",
        "学到了新知识",
        "内容很扎实",
        "逻辑很顺畅",
    ),
    "game": (
        "操作很精彩",
        "这段很有意思",
        "打法很稳",
        "看得很过瘾",
        "细节挺到位",
        "节奏很不错",
    ),
    "anime": (
        "画面很精美",
        "剧情挺有意思",
        "这段很精彩",
        "角色很有魅力",
        "制作很用心",
        "氛围感很好",
    ),
    "music": (
        "声音很好听",
        "旋律很舒服",
        "演奏很精彩",
        "节奏很舒服",
        "这个版本不错",
        "听着很放松",
    ),
    "food": (
        "看起来很好吃",
        "做法很实用",
        "讲得很详细",
        "让人很有食欲",
        "步骤很清晰",
        "想试试看",
    ),
    "life": (
        "生活气息很浓",
        "感觉很真实",
        "分享很实用",
        "看完有共鸣",
        "记录得很用心",
        "日常很温暖",
    ),
    "funny": (
        "确实挺好笑",
        "这段太有趣了",
        "笑得很开心",
        "很有生活感",
        "包袱挺自然",
        "看着很轻松",
    ),
}

CATEGORY_KEYWORDS = {
    "tech": (
        "科技", "数码", "编程", "程序", "代码", "电脑", "手机", "芯片",
        "人工智能", "软件", "硬件", "评测", "开发", "算法",
    ),
    "game": (
        "游戏", "攻略", "实况", "电竞", "玩家", "主机", "手游", "对局",
    ),
    "anime": (
        "动画", "动漫", "番剧", "影视", "电影", "剧情", "角色", "剪辑",
    ),
    "music": (
        "音乐", "歌曲", "演奏", "翻唱", "钢琴", "吉他", "旋律", "现场",
    ),
    "food": (
        "美食", "烹饪", "做饭", "料理", "食谱", "小吃", "甜品", "厨房",
    ),
    "life": (
        "生活", "日常", "记录", "旅行", "vlog", "学习", "工作", "家居",
    ),
    "funny": (
        "搞笑", "幽默", "段子", "喜剧", "沙雕", "整活", "趣味",
    ),
}

TID_CATEGORY = {
    4: "game", 17: "game", 65: "game", 171: "game", 172: "game",
    1: "anime", 13: "anime", 24: "anime", 25: "anime",
    3: "music", 31: "music", 130: "music",
    95: "tech", 188: "tech", 189: "tech", 201: "tech",
    76: "food", 211: "food", 212: "food",
    75: "life", 138: "life", 160: "life", 161: "life",
    20: "funny", 21: "funny",
}


def classify_content(tid: int = 0, tags=(), title: str = "") -> str:
    """按分区、标签和标题选择评论分类"""
    try:
        category = TID_CATEGORY.get(int(tid or 0))
    except (TypeError, ValueError):
        category = None
    if category:
        return category

    text = " ".join([str(title or ""), *[str(tag) for tag in (tags or ())]])
    lowered = text.lower()
    for name, keywords in CATEGORY_KEYWORDS.items():
        if any(keyword.lower() in lowered for keyword in keywords):
            return name
    return "general"


def valid_templates(category: str) -> list[str]:
    result = []
    for text in TEMPLATES.get(category, TEMPLATES["general"]):
        if 4 <= len(text) <= 20:
            result.append(text)
    if not result:
        result = list(TEMPLATES["general"])
    return result
