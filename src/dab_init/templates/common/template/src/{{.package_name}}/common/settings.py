from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, Optional

from .logger import DBRXLogger
from .runtime import get_dbutils

# The values are in config/settings.json, one block per environment. This file is the same in every project.
_CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "settings.json"
_DEFAULT_ENV = "dev"


# ---------------------------------------------------------------------------
# Settings class
# ---------------------------------------------------------------------------

class Settings:
    """The values of one environment from ``config/settings.json``, each as an attribute.

    The environment is the ``env`` parameter of the job that runs the notebook, and dev when there is none, as in a
    notebook opened by hand. So every job that uses Settings passes ``env: ${bundle.target}``: without it, a prod job
    would run on dev's values.

    Args:
        env_override: Take this environment instead of the parameter. A Python-file task gets its parameters as
            arguments, not as widgets, so it passes its environment here.

    Raises:
        ValueError: The environment is not in ``config/settings.json``.
        RuntimeError: ``config/settings.json`` is missing or is not valid JSON.
    """

    def __init__(self, spark, env_override: Optional[str] = None):
        self.spark = spark
        self._logger = DBRXLogger(log_level="INFO").get_logger()
        cfg = self._resolve_config(env_override)
        for key, value in cfg.items():
            setattr(self, key, value)

        # Convenience aliases kept for backwards-compatibility with notebook globals
        self.CATALOG_NAME: str = cfg["CATALOG_NAME"]
        self.ENV:          str = cfg["ENV"]
        self.SCOPE:        str = cfg["SCOPE"]

        # Resolve secrets from SCOPE (no-op when dbutils is unavailable)
        self.CLIENT_ID:     str = self._get_secret(cfg["client_id_key"])
        self.CLIENT_SECRET: str = self._get_secret(cfg["client_secret_key"])

    def _resolve_config(self, env_override: Optional[str]) -> Dict[str, str]:
        """The block of this run's environment."""
        configs = self._load_configs()
        given = env_override or self._env_parameter()
        env = given or _DEFAULT_ENV
        if env not in configs:
            raise ValueError(f"No environment '{env}' in {_CONFIG_PATH.name}. It has: {', '.join(configs)}.")
        self._logger.info(f"Settings: environment '{env}'" + ("." if given else " (no env parameter, so the default)."))
        return configs[env]

    @staticmethod
    def _load_configs() -> Dict[str, Dict[str, str]]:
        """Every environment in config/settings.json. Read here, not on import, so the logger works without it."""
        try:
            return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"Could not read {_CONFIG_PATH}: {exc}. Is the config folder committed and deployed, and "
                               "is settings.json valid JSON?") from exc

    @staticmethod
    def _env_parameter() -> Optional[str]:
        """The run's ``env`` job parameter or widget, or None."""
        try:
            return get_dbutils().widgets.get("env")
        except Exception:  # no such parameter, or no dbutils outside Databricks
            return None

    def _get_secret(self, key: str):
        """Fetch a secret via dbutils.secrets.get, return '' on failure."""
        try:
            return get_dbutils().secrets.get(scope=self.SCOPE, key=key)
        except Exception:
            return ""
