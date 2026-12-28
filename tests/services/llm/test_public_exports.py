# Modified by the Gradus project, 2026.
from deeptutor.services import llm
from deeptutor.services.llm import config


def test_llm_module_exports_cache_helpers():
    assert llm.clear_llm_config_cache is config.clear_llm_config_cache
    assert llm.reload_config is config.reload_config
