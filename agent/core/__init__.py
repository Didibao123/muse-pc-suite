"""Muse PC Agent core package (2026-12-30 refactor).

Modules by theme; agent.py keeps config/auth/confirmation/authorize/
execute orchestration/HTTP handler/main and imports from here:
  safety   click guard, dry-run, privacy log, elevation, pointer lease,
           stop hotkey, bound keys, budget, anti-replay
  config   hot settings, config schema validation / last-good recovery
  ui_logic precise click, display layout, crop, UIA router
  ops      self-check, deploy/acceptance, watchdog, undo, metrics,
           macro, bridge, replay/speculative queues, push-to-talk
  shell    resident shell pool + one-shot fallback
  screen   screenshot / OCR / average-hash
  flaui    FlaUI MCP bridge client
  pairing  pairing code -> local approval -> bound credential
enhancements.py / enhancements2.py are compat shims re-exporting from here.
"""
