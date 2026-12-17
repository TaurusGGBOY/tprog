"""Cross-agent continuous task progress & ETA tracker."""

from __future__ import annotations

__version__ = "0.1.0"

from .cli import main
from .helper import SubtaskReporter, TaskProgress

__all__ = ["__version__", "TaskProgress", "SubtaskReporter", "main"]
