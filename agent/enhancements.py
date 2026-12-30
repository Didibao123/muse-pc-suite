"""Compat shim (2026-12-30 refactor): the SayHand-borrowed classes moved to
the core/ package by theme. This module only re-exports them so existing
imports (tests, external callers) keep working. New code: import from core.
"""
from core.safety import (  # noqa: F401
    ClickGuard, DryRunExecutor, PrivacyLog, ElevationDetector,
    windows_elevation_probe, PointerLease, StopHotkey, BoundKeyStore,
    BudgetLedger, _SENSITIVE_KEYS,
)
from core.config import HotSettings  # noqa: F401
from core.ops import SelfCheck, tcp_probe, ReplayBuffer, SpeculativeQueue  # noqa: F401
from core.ui_logic import PreciseClick  # noqa: F401

__all__ = [
    "ClickGuard", "DryRunExecutor", "PrivacyLog", "ElevationDetector",
    "windows_elevation_probe", "HotSettings", "SelfCheck", "tcp_probe",
    "PreciseClick", "PointerLease", "StopHotkey", "BoundKeyStore",
    "BudgetLedger", "ReplayBuffer", "SpeculativeQueue",
]
