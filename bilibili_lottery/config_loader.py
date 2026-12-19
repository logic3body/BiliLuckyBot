"""统一加载 config.py，兼容项目根目录与部署数据目录"""

import importlib
import importlib.util
import pathlib
import sys

from .paths import CONFIG_FILE


def load_config():
    """加载配置模块；配置不存在时抛出 ModuleNotFoundError"""
    path = pathlib.Path(CONFIG_FILE)
    if path.is_file():
        existing = sys.modules.get("config")
        if existing is not None and getattr(existing, "__file__", None) is None:
            return existing
        spec = importlib.util.spec_from_file_location("config", path)
        if spec is None or spec.loader is None:
            raise ModuleNotFoundError(f"无法加载配置文件: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules["config"] = module
        spec.loader.exec_module(module)
        return module
    return importlib.import_module("config")
