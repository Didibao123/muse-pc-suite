#!/usr/bin/env python3
"""Structure smoke tests for the core/ package refactor (2026-12-30).

Asserts: every core module imports standalone (no circular imports),
the enhancements/enhancements2 shims re-export the full original surface
(identical objects), and agent.py imports against a throwaway config
(never the real key/config in this directory).
Run: python3 -m unittest test_structure -v
"""
import hashlib, json, os, re, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CORE_MODULES = ["core", "core.safety", "core.config", "core.ui_logic",
                "core.ops", "core.shell", "core.screen", "core.flaui"]

ENH1 = ["ClickGuard", "DryRunExecutor", "PrivacyLog", "ElevationDetector",
        "windows_elevation_probe", "HotSettings", "SelfCheck", "tcp_probe",
        "PreciseClick", "PointerLease", "StopHotkey", "BoundKeyStore",
        "BudgetLedger", "ReplayBuffer", "SpeculativeQueue"]
ENH2 = ["Deployer", "Acceptance", "windows_only", "default_acceptance",
        "DisplayLayout", "Watchdog", "crop_and_compress", "UiaRouter",
        "UndoStack", "inverse_for", "Metrics", "AntiReplay",
        "validate_config", "ConfigGuard", "PushToTalk", "MacroRecorder",
        "Bridge"]


class TCoreImports(unittest.TestCase):
    def test_each_core_module_imports_in_fresh_interpreter(self):
        # Fresh interpreter per module: catches circular imports that a
        # warm sys.modules would hide.
        for mod in CORE_MODULES:
            r = subprocess.run(
                [sys.executable, "-c", f"import {mod}"],
                cwd=HERE, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, f"{mod}: {r.stderr}")

    def test_core_modules_do_not_import_agent_or_shims(self):
        for mod in CORE_MODULES[1:]:
            src = open(os.path.join(HERE, *mod.split(".")) + ".py",
                       encoding="utf-8").read()
            for line in src.splitlines():
                self.assertIsNone(
                    re.match(r"\s*(import|from)\s+(agent|enhancements2?)\b", line),
                    f"{mod} must not import agent/shims: {line!r}")


class TShims(unittest.TestCase):
    def test_enhancements_shim_complete_and_identical(self):
        import enhancements as E
        from core import safety, config, ops, ui_logic
        owners = {}
        for m in (safety, config, ops, ui_logic):
            for name in ENH1:
                if hasattr(m, name):
                    owners[name] = getattr(m, name)
        for name in ENH1:
            self.assertTrue(hasattr(E, name), f"enhancements.{name} missing")
            self.assertIs(getattr(E, name), owners[name],
                          f"enhancements.{name} is not the core object")

    def test_enhancements2_shim_complete_and_identical(self):
        import enhancements2 as E2
        from core import safety, config, ops, ui_logic
        owners = {}
        for m in (safety, config, ops, ui_logic):
            for name in ENH2:
                if hasattr(m, name):
                    owners[name] = getattr(m, name)
        for name in ENH2:
            self.assertTrue(hasattr(E2, name), f"enhancements2.{name} missing")
            self.assertIs(getattr(E2, name), owners[name],
                          f"enhancements2.{name} is not the core object")


class TAgentImport(unittest.TestCase):
    def test_agent_imports_with_throwaway_config(self):
        tmp = tempfile.mkdtemp(prefix="agent-structure-")
        root = os.path.join(tmp, "root"); os.makedirs(root)
        cfg = {
            "bind_host": "127.0.0.1", "port": 0,
            "allowedRoots": [root],
            "permissions": {"read": True, "write": False, "shell": False,
                            "gui": False, "unsafe": False},
            "confirm_required_for": ["write", "shell", "gui", "unsafe"],
            "update_policy": "notify_only",
            "key_file": os.path.join(tmp, "key.txt"),
            "pin_sha256": hashlib.sha256(b"1234").hexdigest(),
        }
        cfg_path = os.path.join(tmp, "config.json")
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        code = (
            "import agent\n"
            "assert agent._safety and agent._config_mod and agent._ops\n"
            "assert agent.ShellPool and agent.run_shell\n"
            "assert agent.flaui_tool and agent.run_ocr\n"
            "assert agent.take_screenshot_jpeg and agent.ahash_similar\n"
            "import os; os.makedirs(agent.CFG['allowedRoots'][0], exist_ok=True)\n"
            "assert agent.execute({'type': 'list'})['ok']\n"
            "print('agent import OK')\n"
        )
        env = dict(os.environ, MUSE_AGENT_CONFIG=cfg_path)
        r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agent import OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
