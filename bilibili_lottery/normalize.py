"""动态数据结构规范化工具，兼容新旧 modules 与图文内容格式"""


def _get_container(info: dict) -> dict:
    if not isinstance(info, dict):
        return {}
    item = info.get("item")
    if isinstance(item, dict):
        return item
    return info


def get_modules(info: dict):
    """返回动态的 modules（可能是 list 或 dict）"""
    container = _get_container(info)
    modules = container.get("modules")
    if isinstance(modules, (dict, list)):
        return modules
    return None


def _to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _normalize_url(url) -> str:
    if not isinstance(url, str):
        return ""
    url = url.strip()
    if url.startswith("//"):
        return "https:" + url
    return url


def _parse_nodes(nodes) -> tuple:
    """把不同版本的富文本节点归一化为 (文本, 链接列表)"""
    if not isinstance(nodes, list):
        return "", []

    texts = []
    links = []
    for node in nodes:
        if not isinstance(node, dict):
            continue

        word = node.get("word")
        word_text = word.get("words", "") if isinstance(word, dict) else ""
        rich = node.get("rich")
        rich = rich if isinstance(rich, dict) else {}
        rich_text = rich.get("text", "")

        text = node.get("text")
        if not isinstance(text, str) or not text:
            text = rich_text or word_text
        if text:
            texts.append(str(text))

        url = _normalize_url(node.get("jump_url") or rich.get("jump_url"))
        if url:
            links.append({"name": str(text or ""), "url": url})

    return "".join(texts), links


def _paragraph_blocks(paragraphs) -> list:
    blocks = []
    if not isinstance(paragraphs, list):
        return blocks

    for para in paragraphs:
        if not isinstance(para, dict):
            continue

        text_nodes = (para.get("text") or {}).get("nodes", [])
        text, links = _parse_nodes(text_nodes)
        if text or links:
            blocks.append({
                "text": text,
                "links": links,
                "heading_eligible": True,
                "include_in_text": True,
            })

        list_items = (para.get("list") or {}).get("items", [])
        if not isinstance(list_items, list):
            continue
        for item in list_items:
            if not isinstance(item, dict):
                continue
            item_text, item_links = _parse_nodes(item.get("nodes", []))
            if item_text or item_links:
                blocks.append({
                    "text": item_text,
                    "links": item_links,
                    "heading_eligible": False,
                    "include_in_text": False,
                })
    return blocks


def _node_blocks(nodes) -> list:
    blocks = []
    if not isinstance(nodes, list):
        return blocks
    for node in nodes:
        text, links = _parse_nodes([node])
        if text or links:
            blocks.append({
                "text": text,
                "links": links,
                "heading_eligible": not links,
                "include_in_text": True,
            })
    return blocks


def _module_dynamic_blocks(modules: dict) -> list:
    blocks = []
    mod_dyn = modules.get("module_dynamic")
    if not isinstance(mod_dyn, dict):
        return blocks

    desc = mod_dyn.get("desc")
    if isinstance(desc, dict):
        blocks.extend(_node_blocks(desc.get("rich_text_nodes", [])))

    major = mod_dyn.get("major")
    if isinstance(major, dict):
        opus = major.get("opus")
        if isinstance(opus, dict):
            summary = opus.get("summary")
            if isinstance(summary, dict):
                nodes = summary.get("rich_text_nodes")
                if isinstance(nodes, list) and nodes:
                    blocks.extend(_node_blocks(nodes))
                else:
                    text = summary.get("text")
                    if isinstance(text, str):
                        for line in text.splitlines():
                            line = line.strip()
                            if line:
                                blocks.append({
                                    "text": line,
                                    "links": [],
                                    "heading_eligible": True,
                                    "include_in_text": True,
                                })
    return blocks


def iter_content_blocks(info: dict) -> list:
    """按文档顺序返回归一化内容块，兼容旧的段落格式和新的 module_dynamic 格式"""
    modules = get_modules(info)
    if modules is None:
        return []

    blocks = []
    if isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            if mod.get("module_type") != "MODULE_TYPE_CONTENT":
                continue
            content = mod.get("module_content")
            if isinstance(content, dict):
                blocks.extend(_paragraph_blocks(content.get("paragraphs", [])))
    else:
        content = modules.get("module_content")
        if isinstance(content, dict):
            blocks.extend(_paragraph_blocks(content.get("paragraphs", [])))
        blocks.extend(_module_dynamic_blocks(modules))

    return blocks


def extract_text(info: dict) -> str:
    """提取动态正文文本，兼容新旧结构"""
    return "".join(
        block["text"]
        for block in iter_content_blocks(info)
        if block["include_in_text"]
    )


def extract_links(info: dict) -> list:
    """提取动态内容中的全部富文本链接"""
    links = []
    for block in iter_content_blocks(info):
        links.extend(block["links"])
    return links


def extract_author_uid(info: dict) -> int:
    """提取动态作者 UID，兼容新旧 modules 结构"""
    modules = get_modules(info)
    if isinstance(modules, dict):
        author = modules.get("module_author")
        if not isinstance(author, dict):
            return 0
        mid = _to_int(author.get("mid"))
        if mid:
            return mid
        user_info = author.get("user")
        if isinstance(user_info, dict):
            return _to_int(user_info.get("mid"))
        return 0

    if isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            author = mod.get("module_author")
            if not isinstance(author, dict):
                continue
            mid = _to_int(author.get("mid"))
            if mid:
                return mid
            user_info = author.get("user")
            if isinstance(user_info, dict):
                return _to_int(user_info.get("mid"))
    return 0


def get_publish_timestamp(info: dict) -> int:
    """提取动态发布时间戳，兼容新旧 modules 结构"""
    modules = get_modules(info)
    if isinstance(modules, dict):
        author = modules.get("module_author")
        if isinstance(author, dict):
            return _to_int(author.get("pub_ts"))
        return 0

    if isinstance(modules, list):
        for mod in modules:
            if not isinstance(mod, dict):
                continue
            if mod.get("module_type") != "MODULE_TYPE_AUTHOR":
                continue
            author = mod.get("module_author")
            if isinstance(author, dict):
                return _to_int(author.get("pub_ts"))
    return 0
