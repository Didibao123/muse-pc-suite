"""Deploy/CI/docs-claims regression tests (2026-12-30 audit P0-5/P1).

Covers: recursive deploy incl. core/, backup excludes secrets, stale
file removal, rollback never deletes the live dir before the restore
copy succeeds, watchdog env resolution + launcher chain, GUI tier
capability reporting, unified runner discovery, staging sync plan,
CI workflow definition. No Windows/PySide6 needed.
Run: python3 test_deploy_ci.py
"""
import json, os, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import first_run, launcher, run_all_tests, watchdog
try:
    import sync_staging
except ModuleNotFoundError:  # staging layout: script lives at repo root
    sys.path.insert(0, os.path.join(HERE, ".."))
    import sync_staging
from core.ops import Deployer


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class TDeployRecursive(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.src = os.path.join(self.tmp, "src")
        self.tgt = os.path.join(self.tmp, "agent")
        write(os.path.join(self.src, "agent.py"), "new")
        write(os.path.join(self.src, "core", "ops.py"), "core-new")
        write(os.path.join(self.src, "core", "sub", "deep.py"), "deep")
        write(os.path.join(self.src, "agent-key.txt"), "SOURCE-KEY")
        write(os.path.join(self.src, "__pycache__", "x.pyc"), "junk")
        write(os.path.join(self.tgt, "agent.py"), "old")
        write(os.path.join(self.tgt, "core", "ops.py"), "core-old")
        write(os.path.join(self.tgt, "stale_removed.py"), "gone-in-new")
        write(os.path.join(self.tgt, "config.json"), '{"mine":1}')
        write(os.path.join(self.tgt, "agent-key.txt"), "LIVE-KEY")
        write(os.path.join(self.tgt, "workspace", "user.txt"), "keep me")

    def test_deploy_copies_core_and_preserves_live_state(self):
        d = Deployer(self.tgt)
        r = d.deploy(self.src, "1.0")
        self.assertTrue(r["ok"], r)
        self.assertEqual(open(os.path.join(self.tgt, "core", "ops.py")).read(),
                         "core-new")
        self.assertEqual(open(os.path.join(
            self.tgt, "core", "sub", "deep.py")).read(), "deep")
        self.assertIn(os.path.join("core", "ops.py"), r["copied"])
        # live config/key untouched; source key never overwrites
        self.assertEqual(open(os.path.join(self.tgt, "config.json")).read(),
                         '{"mine":1}')
        self.assertEqual(open(os.path.join(self.tgt, "agent-key.txt")).read(),
                         "LIVE-KEY")
        # stale code removed, user workspace kept, pycache not copied
        self.assertFalse(os.path.exists(os.path.join(self.tgt,
                                                     "stale_removed.py")))
        self.assertTrue(os.path.exists(os.path.join(self.tgt, "workspace",
                                                    "user.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.tgt,
                                                     "__pycache__")))
        # backup has old code but NO secrets/runtime copies
        self.assertTrue(r["backup"])
        self.assertEqual(open(os.path.join(r["backup"], "agent.py")).read(),
                         "old")
        self.assertFalse(os.path.exists(os.path.join(r["backup"],
                                                     "agent-key.txt")))
        self.assertFalse(os.path.exists(os.path.join(r["backup"],
                                                     "config.json")))

    def test_rollback_restores_and_keeps_previous_dir(self):
        d = Deployer(self.tgt)
        d.deploy(self.src, "1.0")
        write(os.path.join(self.tgt, "config.json"), '{"mine":2}')
        rb = d.rollback()
        self.assertTrue(rb["ok"], rb)
        self.assertEqual(open(os.path.join(self.tgt, "agent.py")).read(),
                         "old")
        self.assertEqual(open(os.path.join(self.tgt, "core", "ops.py")).read(),
                         "core-old")
        # live config/key survive rollback
        self.assertEqual(open(os.path.join(self.tgt, "config.json")).read(),
                         '{"mine":2}')
        self.assertEqual(open(os.path.join(self.tgt, "agent-key.txt")).read(),
                         "LIVE-KEY")
        # pre-rollback dir kept, not deleted
        self.assertTrue(os.path.isdir(rb["previous_kept_at"]))
        self.assertEqual(open(os.path.join(rb["previous_kept_at"],
                                           "agent.py")).read(), "new")

    def test_rollback_no_backup_is_clean_error(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        self.assertEqual(Deployer(empty).rollback(),
                         {"ok": False, "error": "no_backup"})


class TWatchdogChain(unittest.TestCase):
    def test_resolve_from_launcher_env(self):
        env = {"MUSE_AGENT_URL": "http://100.64.0.2:8101/",
               "MUSE_AGENT_KEY_FILE": "/d/agent-key.txt",
               "MUSE_AGENT_DIR": "/d",
               "MUSE_AGENT_CMD_JSON": json.dumps(["/x/MusePCAgent.exe"]),
               "MUSE_WATCHDOG_INTERVAL": "3"}
        cfg = watchdog.resolve(env=env, base="/base", frozen=False)
        self.assertEqual(cfg["url"], "http://100.64.0.2:8101")
        self.assertEqual(cfg["key_file"], "/d/agent-key.txt")
        self.assertEqual(cfg["data_dir"], "/d")
        self.assertEqual(cfg["agent_cmd"], ["/x/MusePCAgent.exe"])
        self.assertEqual(cfg["interval"], 3.0)

    def test_resolve_frozen_and_dev_fallbacks(self):
        frozen = watchdog.resolve(env={}, base="/base", frozen=True,
                                  exe_dir=r"C:\Apps")
        self.assertTrue(frozen["agent_cmd"][0].endswith("MusePCAgent.exe"))
        dev = watchdog.resolve(env={}, base="/base", frozen=False)
        self.assertTrue(dev["agent_cmd"][1].endswith("agent.py"))

    def test_launcher_spawns_watchdog_both_modes(self):
        frozen = launcher.child_commands(frozen=True, exe_dir=r"C:\Apps")
        self.assertTrue(frozen["watchdog"][0].endswith("MusePCWatchdog.exe"))
        dev = launcher.child_commands(frozen=False, python="python3")
        self.assertTrue(dev["watchdog"][1].endswith("watchdog.py"))

    def test_monitor_logic(self):
        class P:
            def __init__(self, dead):
                self.dead = dead

            def poll(self):
                return 1 if self.dead else None
        # watchdog on + agent dead -> keep running (watchdog restarts it)
        self.assertIsNone(launcher.monitor_exit_reason(
            {"agent": P(True), "center": P(False), "watchdog": P(False)},
            watchdog_on=True))
        # center closed -> exit even with watchdog on
        self.assertIsNotNone(launcher.monitor_exit_reason(
            {"agent": P(False), "center": P(True), "watchdog": P(False)},
            watchdog_on=True))
        # no watchdog + agent dead -> exit (old behavior)
        self.assertIsNotNone(launcher.monitor_exit_reason(
            {"agent": P(True), "center": None, "watchdog": None},
            watchdog_on=False))
        # watchdog dead -> launcher respawns it, does NOT exit
        # (exiting used to shut the agent down with it)
        self.assertIsNone(launcher.monitor_exit_reason(
            {"agent": P(False), "center": P(False), "watchdog": P(True)},
            watchdog_on=True))

    def test_resolve_config_wins_and_candidates_kept(self):
        # Regression (Y9000P restart loop, 126 restarts/hour while
        # healthy): bind changed after watchdog startup; fresh config
        # must win, stale env URL + loopback stay as candidates.
        with tempfile.TemporaryDirectory() as d:
            write(os.path.join(d, "config.json"), json.dumps(
                {"bind_host": "100.64.0.9", "port": 8101,
                 "key_file": os.path.join(d, "k.txt")}))
            env = {"MUSE_AGENT_URL": "http://127.0.0.1:8101",
                   "MUSE_AGENT_CONFIG": os.path.join(d, "config.json")}
            cfg = watchdog.resolve(env=env, base=d, frozen=False)
            self.assertEqual(cfg["url"], "http://100.64.0.9:8101")
            self.assertIn("http://127.0.0.1:8101", cfg["urls"])
            self.assertEqual(cfg["interval"], 1.5)

    def test_health_auth_is_alive_not_down(self):
        # 401 = agent alive, watchdog key stale: must not restart.
        import urllib.error
        orig = watchdog.urllib.request.OpenerDirector.open

        seen_timeouts = []
        def fake(self, req, timeout=None):
            seen_timeouts.append(timeout)
            raise urllib.error.HTTPError(req.full_url, 401, "no", {}, None)
        watchdog.urllib.request.OpenerDirector.open = fake
        try:
            cfg = {"url": "http://127.0.0.1:8101",
                   "urls": ["http://127.0.0.1:8101"],
                   "key_file": "/nonexistent", "key_files": []}
            self.assertEqual(watchdog.health_detail(cfg)[0], "auth")
            self.assertEqual(seen_timeouts[-1], 0.7)
            self.assertTrue(watchdog.make_health(cfg)())
        finally:
            watchdog.urllib.request.OpenerDirector.open = orig

    def test_backoff_suppressed_start_keeps_fail_count(self):
        from core.ops import Watchdog as OpsWatchdog
        spawns = []
        cfg = {"agent_cmd": ["/bin/true"], "data_dir": tempfile.mkdtemp()}
        start = watchdog.make_start(
            cfg=cfg, popen=lambda cmd, **kw: spawns.append(cmd))
        self.assertTrue(start())          # first spawn immediate
        self.assertFalse(start())         # backoff: throttled
        self.assertEqual(len(spawns), 1)
        start.reset()
        self.assertTrue(start())          # healthy reset clears backoff
        # ops tick: suppressed start must not count as a restart or
        # reset the failure count (next tick retries).
        w = OpsWatchdog(lambda: False, lambda: False, fail_threshold=2)
        self.assertEqual(w.tick()["action"], "wait")
        self.assertEqual(w.tick()["action"], "suppressed")
        self.assertEqual(w.consecutive_fails, 2)
        self.assertEqual(w.restarts, [])


class TGuiCapabilities(unittest.TestCase):
    def test_missing_tiers_reported_with_fix(self):
        caps = first_run.gui_capabilities(
            env={}, probe=lambda h, p: False,
            find_spec=lambda name: None)
        self.assertFalse(caps["screenshot"])
        self.assertFalse(caps["ocr"])
        self.assertFalse(caps["ui_tree_click"])
        text = "\n".join(first_run.gui_capability_lines(caps))
        self.assertIn("setup_gui_deps.py", text)
        self.assertIn("FlaUI", text)
        self.assertIn("不影响文件/Shell", text)

    def test_present_tiers(self):
        caps = first_run.gui_capabilities(
            env={"MUSE_FLAUI_BRIDGE_KEY": __file__},
            probe=lambda h, p: True,
            find_spec=lambda name: object())
        self.assertTrue(caps["screenshot"] and caps["ocr"]
                        and caps["ui_tree_click"])
        self.assertEqual(caps["hints"], [])


class TRunnerAndSync(unittest.TestCase):
    def test_runner_discovers_agent_and_center(self):
        tests = run_all_tests.discover()
        names = {os.path.basename(p) for _l, p in tests}
        self.assertIn("test_deploy_ci.py", names)
        self.assertIn("test_first_run.py", names)
        labels = {label for label, _p in tests}
        self.assertEqual(labels, {"agent", "center"})

    def test_sync_plan_excludes_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
            write(os.path.join(src, "agent.py"), "v2")
            write(os.path.join(src, "agent-key.txt"), "SECRET")
            write(os.path.join(src, "core", "ops.py"), "core")
            write(os.path.join(dst, "agent.py"), "v1")
            write(os.path.join(dst, "extra.py"), "staging only")
            changed, missing, extra = sync_staging.plan(
                [("agent", src, dst)])
            self.assertEqual([r for _l, r, _s, _d in changed], ["agent.py"])
            self.assertEqual([r for _l, r, _s, _d in missing],
                             [os.path.join("core", "ops.py")])
            self.assertEqual([r for _l, r, _s, _d in extra], ["extra.py"])


class TBuildAndCiDefinitions(unittest.TestCase):
    def _read(self, *parts):
        for base in (HERE, os.path.join(HERE, ".."),
                     os.path.join(HERE, "..", "muse-pc-suite-github")):
            p = os.path.normpath(os.path.join(base, *parts))
            if os.path.exists(p):
                return open(p, encoding="utf-8-sig").read()
        self.fail(f"not found: {parts}")

    def test_build_script_bundles_gui_deps_and_watchdog(self):
        ps1 = self._read("build_windows.ps1")
        for ref in ("MusePCWatchdog.exe", "watchdog.py", "Pillow",
                    "winrt-Windows.Media.Ocr", "--collect-all PIL",
                    "--collect-all winrt", "setup_gui_deps.py",
                    "-SmokeTest", "--smoke"):
            self.assertIn(ref, ps1)
        self.assertEqual(ps1.count("{"), ps1.count("}"))
        self.assertEqual(ps1.count("("), ps1.count(")"))

    def test_ci_workflow_windows_full_and_smoke(self):
        # ci.yml is a repo-level file: present in the staging/repo
        # layout (agent/ + center/ + run_all_tests.py at root) and in
        # the source layout (../muse-pc-suite-github sibling). A
        # deployed install (agent + center directories) has
        # no repo files by design -- skip there, but if a repo layout
        # IS present a missing ci.yml is a real failure, not a skip.
        repo_layout = (
            os.path.isdir(os.path.join(HERE, "..", "muse-pc-suite-github"))
            or (os.path.isdir(os.path.join(HERE, "..", "center"))
                and os.path.isfile(os.path.join(HERE, "..",
                                                "run_all_tests.py"))))
        if not repo_layout:
            self.skipTest("no repo/staging layout (deployed install): "
                          "ci.yml is not shipped to the PC")
        ci = self._read(".github", "workflows", "ci.yml")
        for ref in ("runs-on: windows-", "run_all_tests.py --require-all",
                    "build_windows.ps1 -SmokeTest", "upload-artifact"):
            self.assertIn(ref, ci)


if __name__ == "__main__":
    unittest.main(verbosity=2)
