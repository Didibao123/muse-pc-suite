"""Compat shim (2026-12-30 refactor): the round-2 classes moved to the
core/ package by theme. This module only re-exports them so existing
imports (tests, external callers) keep working. New code: import from core.
"""
from core.ops import (  # noqa: F401
    Deployer, Acceptance, windows_only, default_acceptance, Watchdog,
    UndoStack, inverse_for, Metrics, PushToTalk, MacroRecorder, Bridge,
)
from core.ui_logic import DisplayLayout, crop_and_compress, UiaRouter  # noqa: F401
from core.safety import AntiReplay  # noqa: F401
from core.config import (  # noqa: F401
    CONFIG_SCHEMA, PERMISSION_KEYS, validate_config, ConfigGuard,
)

__all__ = [
    "Deployer", "Acceptance", "windows_only", "default_acceptance",
    "DisplayLayout", "Watchdog", "crop_and_compress", "UiaRouter",
    "UndoStack", "inverse_for", "Metrics", "AntiReplay", "validate_config",
    "ConfigGuard", "PushToTalk", "MacroRecorder", "Bridge",
]
