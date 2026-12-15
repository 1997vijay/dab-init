"""Logger with one format for every module: colour in notebooks, plain text in job and driver logs."""

from __future__ import annotations

import logging
import sys
from typing import ClassVar


def in_notebook() -> bool:
    """True inside an IPython kernel (Databricks or Jupyter notebooks), where cell output renders colours."""
    ipython = sys.modules.get("IPython")
    if ipython is None:
        return False
    try:
        return ipython.get_ipython() is not None
    except Exception:  # a broken IPython install must not stop logging
        return False


class DBRXLogger(logging.Formatter):
    """Console logger: `time | LEVEL | logger:function:line | message`.

    Colours only where they render (notebooks); job driver logs and Python-file tasks get plain text instead
    of escape codes. The message keeps the default colour for DEBUG and INFO, so it is readable on light
    and dark themes.

    Args:
        log_level: DEBUG, INFO, WARNING, ERROR or CRITICAL.
        color: True or False to force colour on or off; None (default) colours only in a notebook.
        name: Logger name; defaults to this project's package name.
    """

    RESET = "\033[0m"
    # Per-level ANSI colours for (time, level, logger, function, line).
    STYLES: ClassVar[dict[str, tuple[str, ...]]] = {
        "DEBUG": ("\033[92m", "\033[37m", "\033[96m", "\033[96m", "\033[96m"),
        "INFO": ("\033[32m", "\033[32m", "\033[96m", "\033[1;34m", "\033[96m"),
        "WARNING": ("\033[32m", "\033[93m", "\033[96m", "\033[1;34m", "\033[96m"),
        "ERROR": ("\033[31m",) * 5,
        "CRITICAL": ("\033[31m",) * 5,
    }
    MESSAGE: ClassVar[dict[str, str]] = {"WARNING": "\033[93m", "ERROR": "\033[31m", "CRITICAL": "\033[31m"}

    def __init__(self, log_level: str = "INFO", color: bool | None = None, name: str | None = None):
        super().__init__(datefmt="%Y-%m-%d %H:%M:%S")
        self.color = in_notebook() if color is None else color
        level = getattr(logging, log_level.upper())
        self.logger = logging.getLogger(name or __name__.split(".")[0])
        self.logger.propagate = False
        self.logger.setLevel(level)
        self.logger.handlers.clear()  # building it again (notebook re-run) must not duplicate lines

        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(self)
        handler.setLevel(level)
        self.logger.addHandler(handler)

    def format(self, record: logging.LogRecord) -> str:
        parts = (self.formatTime(record, self.datefmt), record.levelname, record.name, record.funcName,
                 str(record.lineno))
        message = record.getMessage()
        if self.color:
            styles = self.STYLES.get(record.levelname, ("",) * 5)
            parts = tuple(f"{style}{part}{self.RESET}" if style else part for style, part in zip(styles, parts))
            colour = self.MESSAGE.get(record.levelname)
            if colour:
                message = f"{colour}{message}{self.RESET}"
        text = f"{parts[0]} | {parts[1]} | {parts[2]}:{parts[3]}:{parts[4]} | {message}"
        if record.exc_info:
            text += "\n" + self.formatException(record.exc_info)
        return text

    def get_logger(self) -> logging.Logger:
        """Returns the configured logger."""
        return self.logger
