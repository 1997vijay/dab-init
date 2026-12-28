"""Spark, dbutils and logger access for code that is imported rather than run as the notebook itself."""

from __future__ import annotations

import logging


def get_spark():
    """Return the active SparkSession (creating one if needed)."""
    from pyspark.sql import SparkSession

    return SparkSession.getActiveSession() or SparkSession.builder.getOrCreate()


def get_dbutils(spark=None):
    """Return the Databricks dbutils object.

    In a notebook dbutils is a global, but imported modules don't see notebook globals: use the injected one
    when there is one, then the Databricks SDK's runtime object, then build it from the SparkSession.

    Args:
        spark: Optional SparkSession used to construct DBUtils when needed.
    """
    import builtins

    injected = getattr(builtins, "dbutils", None)
    if injected is not None:
        return injected
    try:
        from databricks.sdk.runtime import dbutils

        return dbutils
    except ImportError:
        pass
    from pyspark.dbutils import DBUtils

    return DBUtils(spark or get_spark())


def get_logger(level: str = "INFO") -> logging.Logger:
    """Return a DBRXLogger-backed logger so all modules share one log format.

    Args:
        level: Log level - "DEBUG", "INFO", "WARNING", or "ERROR".
    """
    from .logger import DBRXLogger

    return DBRXLogger(log_level=level).get_logger()
