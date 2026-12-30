"""A synthetic learning path shared by adapter and contract tests."""

from deeptutor.learning.models import (
    KnowledgeKind,
    KnowledgePoint,
    KnowledgeType,
    KnowledgeWeight,
    LearningModule,
    LearningProgress,
)


def learning_progress() -> LearningProgress:
    """Return a fresh path with one memory point, without touching storage."""
    progress = LearningProgress(book_id="path1", name="函数")
    progress.modules = [
        LearningModule(
            id="m1",
            name="二次函数基础",
            order=0,
            knowledge_points=[
                KnowledgePoint(
                    id="kp1",
                    name="二次函数的定义",
                    type=KnowledgeType.MEMORY,
                    module_id="m1",
                    kind=KnowledgeKind.CONCEPT,
                    weight=KnowledgeWeight.NORMAL,
                )
            ],
        )
    ]
    progress.knowledge_types["kp1"] = KnowledgeType.MEMORY
    return progress
