"""选题 LLM 响应解析测试。"""


from app.services.topic.parsers import (
    parse_topics_payload,
)


def test_scorer_rejects_incomplete_conversational_title():
    from app.services.topic.topic_mgr import score_title, status_from_score

    result = score_title(
        "日本预警快只因为有钱？",
        category="科学原理",
        template="误区反问式",
    )
    assert result.total == 0
    assert result.rejected_reason is not None
    assert "问号后缺少回应" in result.rejected_reason
    assert status_from_score(result) == "rejected"


from app.services.topic.scorers import score_title

def test_optimize_preview_score_uses_original_hook_when_candidate_empty():
    title = "霍尔木兹封死油轮？备用航道其实有规则"
    hook = "伊朗军演示威时，全球三分之一原油真只有这一条路？"
    without = score_title(
        title,
        category="时事相关科普",
        template="误区反问式",
        hook=None,
    )
    with_hook = score_title(
        title,
        category="时事相关科普",
        template="误区反问式",
        hook=hook,
    )
    # 有 hook 时不应更低；且应达到可用阈值
    assert with_hook.total >= without.total
    assert with_hook.total >= 85


def test_parse_topics_payload_filters_incomplete_conversational():
    raw = {
        "topics": [
            {
                "title": "日本地震预警靠钱堆？",
                "category": "科学原理",
                "template": "误区反问式",
            },
            {
                "title": "日本预警快只靠砸钱？明明秒级靠的是地震波",
                "category": "科学原理",
                "template": "误区反问式",
            },
        ]
    }
    topics = parse_topics_payload(raw, max_title_len=24)
    assert len(topics) == 1
    assert "明明秒级靠的是地震波" in topics[0]["title"]
