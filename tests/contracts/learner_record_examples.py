"""Synthetic learner-record summary and detail examples."""

from __future__ import annotations

from typing import Any


def build_learner_record_examples() -> dict[str, Any]:
    version = "deeptutor.learner_record.v1"
    full = {
        "schema": version,
        "mastery": [
            {
                "ref": "m1",
                "scope": "current",
                "course_name": "Synthetic Probability",
                "knowledge_point_name": "Conditional probability",
                "status": "partial",
                "conditions": [
                    {
                        "condition_id": "c-1",
                        "text": "Count outcomes meeting both events.",
                        "attainment": "met_with_help",
                        "evidence_count": 2,
                        "last_date": "2026-12-20",
                    }
                ],
                "unresolved_misconceptions": [
                    {"text": "The denominator counts every outcome.", "date": "2026-12-18"}
                ],
                "is_reference_only": None,
            },
            {
                "ref": "m2",
                "scope": "prerequisite",
                "course_name": "Synthetic Probability",
                "knowledge_point_name": "Sample space",
                "status": "mastered",
                "conditions": [],
                "unresolved_misconceptions": [],
                "is_reference_only": None,
            },
            {
                "ref": "m3",
                "scope": "previous",
                "course_name": "Synthetic Probability",
                "knowledge_point_name": "Events",
                "status": "not_mastered",
                "conditions": [],
                "unresolved_misconceptions": [],
                "is_reference_only": None,
            },
            {
                "ref": "m4",
                "scope": "related",
                "course_name": "Synthetic Statistics",
                "knowledge_point_name": "Joint events",
                "status": "mastered",
                "conditions": [
                    {
                        "condition_id": "c-9",
                        "text": "Identify outcomes in both events.",
                        "attainment": "met_independently",
                        "evidence_count": 3,
                        "last_date": "2026-11-02",
                    }
                ],
                "unresolved_misconceptions": [],
                "is_reference_only": True,
            },
        ],
        "self_reports": [
            {
                "ref": "s1",
                "text": "我以前学过样本空间。",
                "source": "关于我",
                "date": "2026-12-01",
                "provenance": "learner_self_report",
                "is_evidence": False,
            }
        ],
        "traits": [
            {
                "ref": "t1",
                "situation": "遇到抽象概率定义时。",
                "how_to_use": "先列出有限结果，再写集合条件。",
                "confidence": "confirmed",
            }
        ],
        "conversations": [
            {
                "ref": "c1",
                "date": "2026-12-20",
                "course_name": "Synthetic Probability",
                "title": "条件概率的分母",
                "turn_count": 4,
            }
        ],
        "truncated": False,
    }
    no_course = {
        "schema": version,
        "mastery": [],
        "self_reports": [],
        "traits": [
            {
                "ref": "t1",
                "situation": "面对新符号时。",
                "how_to_use": "先说明符号对应的对象。",
                "confidence": "weak",
            }
        ],
        "conversations": [
            {
                "ref": "c1",
                "date": "2026-12-10",
                "course_name": None,
                "title": "变量替换",
                "turn_count": 2,
            }
        ],
        "truncated": False,
    }
    empty = {
        "schema": version,
        "mastery": [],
        "self_reports": [],
        "traits": [],
        "conversations": [],
        "truncated": False,
    }
    detail_version = "dt.learner_record_detail.v1"
    detail = {
        "request.mastery": {
            "schema_version": detail_version,
            "grant": "synthetic-grant",
            "ref": "m1",
        },
        "response.mastery": {
            "schema_version": detail_version,
            "outcome": "ok",
            "detail": {
                "kind": "mastery",
                "ref": "m1",
                "conditions": [
                    {
                        "condition_id": "c-1",
                        "text": "Count outcomes meeting both events.",
                        "attainment": "met_with_help",
                        "evidence": [
                            {
                                "conversation_ref": "c1",
                                "conversation_title": "条件概率的分母",
                                "turn": 2,
                                "learner_quote": "我把同时满足两个事件的结果数出来了。",
                                "judged_at": "2026-12-20",
                            }
                        ],
                    }
                ],
            },
        },
        "request.trait": {
            "schema_version": detail_version,
            "grant": "synthetic-grant",
            "ref": "t1",
        },
        "response.trait": {
            "schema_version": detail_version,
            "outcome": "ok",
            "detail": {
                "kind": "trait",
                "ref": "t1",
                "situation": "遇到抽象概率定义时。",
                "ineffective_boundary": "直接从符号开始时会停住。",
                "effective_approach": "先列出有限结果再形式化。",
                "how_to_use": "先写样本空间，再说明条件集合。",
                "alternative_explanations": ["最近刚复习过集合。"],
                "future_check": "换到计数问题再观察。",
                "evidence": [
                    {
                        "conversation_ref": "c1",
                        "conversation_title": "条件概率的分母",
                        "turn": 2,
                        "date": "2026-12-20",
                        "learner_quote": "我知道哪些结果同时满足。",
                    }
                ],
            },
        },
        "request.conversation": {
            "schema_version": detail_version,
            "grant": "synthetic-grant",
            "ref": "c1",
            "page": 1,
        },
        "response.conversation": {
            "schema_version": detail_version,
            "outcome": "ok",
            "detail": {
                "kind": "conversation",
                "ref": "c1",
                "page": 1,
                "has_more": True,
                "turns": [
                    {
                        "turn": 1,
                        "date": "2026-12-20",
                        "learner_quote": "分母为什么不是所有结果？",
                        "tutor_reply_summary": "说明条件事件限定了样本空间。",
                    }
                ],
            },
        },
        "request.not_found": {
            "schema_version": detail_version,
            "grant": "synthetic-grant",
            "ref": "m9",
        },
        "response.not_found": {"schema_version": detail_version, "outcome": "not_found"},
    }
    return {
        **{
            f"{version}/{name}.json": value
            for name, value in (
                ("record.course", full),
                ("record.no_course", no_course),
                ("record.empty", empty),
            )
        },
        **{f"{detail_version}/{name}.json": value for name, value in detail.items()},
    }
