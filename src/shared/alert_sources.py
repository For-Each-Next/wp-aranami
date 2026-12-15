"""Declare the Chinese project activity categories for each refresh."""

ACTIVE_LOGS = "進行中的存廢討論"
SPLIT_CATEGORY = "需要拆分的条目"
SUBSTUB_CATEGORY = "小小作品"
ARTICLE_FLAGS = frozenset({"notability", "substub"})
SUBJECT_CATEGORIES = {
    "条目删除候选": "afd",
    "重定向删除候选": "rfd",
    "文件删除候选": "ffd",
    "页面分类删除候选": "cfd",
    "模板删除候选": "tfd",
    "用户页删除候选": "mfd",
    "草稿删除候选": "mfd",
    "存废讨论": "mfd",
    "所有刪除候選": "deletion",
    "快速删除候选": "speedy",
    "怀疑侵犯版权页面": "copyvio",
    "所有主題不滿足收錄標準的條目": "notability",
    SUBSTUB_CATEGORY: "substub",
    "全部需要合併的條目頁面": "merge",
    "需要合併的非條目頁面": "merge",
    SPLIT_CATEGORY: "split",
    "人工智能推定移除等待期": "llmprod",
    "人工智能推定移除候選": "llmprod",
    "正在等待審核的草稿": "afc",
    "移動請求": "move",
}
TALK_CATEGORIES = {
    "維基百科徵求意見": "rfc",
    "維基百科編輯被保護頁面請求": "edit_request",
    "討論中的移動請求": "move",
    "待处理的移动请求": "move",
}


def alert_categories() -> tuple[str, ...]:
    """Return base category database keys, including log discovery."""
    return tuple(
        name.replace(" ", "_")
        for name in (*SUBJECT_CATEGORIES, *TALK_CATEGORIES, ACTIVE_LOGS)
    )
