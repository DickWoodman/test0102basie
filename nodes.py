# -*- coding: utf-8 -*-
"""
autoFileRunner 插件入口。

这里不放任何业务逻辑：框架要求 executorinfo 里声明的 class 必须能从 nodes.py 找到，
所以只保留一个很薄的 AutoFileNode，把调用转发给同目录下的 autofile.py。

autofile.py 按"文件路径"加载（而不是 import autofile），这样不依赖插件目录是否在
sys.path 里，也不会和其它插件里的同名模块冲突。
"""
import os
import sys
import importlib.util

_MODULE_NAME = "autoFileRunner__autofile"
_logic_mod = None


def _logic():
    """懒加载 autofile.py（只加载一次，模块内的扫描缓存因此得以保留）。"""
    global _logic_mod
    if _logic_mod is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "autofile.py")
        spec = importlib.util.spec_from_file_location(_MODULE_NAME, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_MODULE_NAME] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception:
            sys.modules.pop(_MODULE_NAME, None)
            raise
        _logic_mod = mod
    return _logic_mod


class AutoFileNode:
    """iframe 节点的 Python 端：由 HTML 通过 run_python 调用。

    mode:
        scan   扫描，返回下一个未处理的文件（不写 done.json）
        commit 记录并确认输出：写入 done.json 后返回该文件路径
        clear  清空 done.json（不存在则创建）
    """

    def execute(self, mode: str = "scan", folder: str = "", suffix: str = "", name: str = ""):
        return _logic().handle(mode=mode, folder=folder, suffix=suffix, name=name)
