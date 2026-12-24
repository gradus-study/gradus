"""基础设施适配层：日志、模型注册表、模型出口、JEV 判分器、KB 目录、学习档案。

每个模块只依赖“显式传入的协作者”，不依赖宿主的全局状态，便于离线测试。
"""

from .journal import Journal
from .judge import JevClient
from .model_gateway import ModelGateway
from .registry import ModelRegistry

__all__ = ["Journal", "JevClient", "ModelGateway", "ModelRegistry"]
