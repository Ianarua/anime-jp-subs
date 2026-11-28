# -*- coding: utf-8 -*-
"""应用层：命令行入口、流水线编排、环境自检与独立注音命令。"""

from .cli import main
from .doctor import run_doctor
from .runner import process, scan

__all__ = ["main", "process", "run_doctor", "scan"]
