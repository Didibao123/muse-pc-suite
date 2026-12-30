#!/usr/bin/env python3
"""First-run wizard + launcher logic tests (no UI, no Windows needed)."""
import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import first_run, launcher


def isolated_first_run(case, data, ws, tailscale):
    """run_first_run that can NEVER touch a real directory's ACL:
    fake icacls runner + fake DACL reader + tmp install dir +
    injected platform. On real Windows the bare call tightens the
    real install dir (default_install_dir) -- that stripped the
    owner+muse-agent grants on Y9000P 2026-12-30. Every test must
    go through here or inject the same fakes itself."""
    install = os.path.join(case.tmp, "install")
    os.makedirs(install, exist_ok=True)
    fake = getattr(case, "acl_fake", None) or FakeAclRunner()
    case.acl_fake = fake
    return first_run.run_first_run(
        data, ws, tailscale=tailscale, install_dir=install,
        acl_runner=fake, acl_dacl_reader=fake.dacl_sids,
        platform="win32", env={})


class TFirstRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.ws = os.path.join(self.tmp, "ws")
        self.no_ts = {"installed": False, "ip": None, "hint": "install tailscale"}

    def test_key_created_once_never_overwritten(self):
        info = isolated_first_run(self, self.data, self.ws, self.no_ts)
        self.assertTrue(info["created_key"])
        key1 = open(info["key_file"]).read()
        self.assertEqual(len(key1), 64)
        info2 = isolated_first_run(self, self.data, self.ws, self.no_ts)
        self.assertFalse(info2["created_key"])
        self.assertEqual(open(info["key_file"]).read(), key1)

    def test_default_config_is_safe(self):
        info = isolated_first_run(self, self.data, self.ws, self.no_ts)
        cfg = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg["bind_host"], "127.0.0.1")       # no tailscale -> loopback
        self.assertFalse(cfg["allow_public_bind"])
        self.assertEqual(cfg["permissions"],
                         {"read": True, "write": False, "shell": False,
                          "gui": False, "unsafe": False})
        self.assertEqual(set(cfg["confirm_required_for"]),
                         {"write", "shell", "gui", "unsafe"})
        self.assertEqual(cfg["allowedRoots"], [self.ws])
        self.assertEqual(cfg["pin_sha256"], "")               # zero password

    def test_tailscale_ip_becomes_bind_host(self):
        ts = {"installed": True, "ip": "100.64.0.9", "hint": ""}
        info = isolated_first_run(self, self.data, self.ws, ts)
        cfg = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg["bind_host"], "100.64.0.9")
        self.assertEqual(info["address"], "http://100.64.0.9:8101")

    def test_idempotent_and_existing_config_untouched(self):
        info = isolated_first_run(self, self.data, self.ws, self.no_ts)
        cfg = json.load(open(info["config_file"], encoding="utf-8"))
        cfg["permissions"]["write"] = True                    # user opted in later
        json.dump(cfg, open(info["config_file"], "w", encoding="utf-8"))
        info2 = isolated_first_run(self, self.data, self.ws, self.no_ts)
        self.assertFalse(info2["created_config"])
        self.assertFalse(info2["first_run"])
        cfg2 = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertTrue(cfg2["permissions"]["write"])         # not reset

    def test_detect_tailscale_missing_gives_hint(self):
        ts = first_run.detect_tailscale(which=lambda _: None)
        self.assertFalse(ts["installed"])
        self.assertIn("tailscale.com", ts["hint"])

    def test_detect_tailscale_ip(self):
        class R: stdout = "100.64.0.9\n"; returncode = 0
        ts = first_run.detect_tailscale(runner=lambda cmd: R(),
                                        which=lambda _: "/usr/bin/tailscale")
        self.assertEqual(ts["ip"], "100.64.0.9")

    def test_autostart_startup_folder(self):
        sd = os.path.join(self.tmp, "Startup")
        msg = first_run.install_autostart(r"C:\Apps\MusePCSuite.exe",
                                          method="startup", startup_dir=sd)
        content = open(os.path.join(sd, "MusePCSuite.cmd"), encoding="utf-8").read()
        self.assertIn("MusePCSuite.exe", content)
        self.assertIn("启动文件夹", msg)

    def test_autostart_schtasks(self):
        calls = []
        class R: returncode = 0; stderr = ""
        first_run.install_autostart(r"C:\Apps\MusePCSuite.exe", method="schtasks",
                                    runner=lambda c: calls.append(c) or R())
        self.assertEqual(calls[0][0], "schtasks")
        self.assertIn("ONLOGON", calls[0])

    def test_choose_port_skips_busy(self):
        busy = {8101, 8102}
        self.assertEqual(first_run.choose_port("127.0.0.1",
                                               checker=lambda h, p: p not in busy), 8103)

    def test_data_dir_env_override_and_windows_default(self):
        self.assertEqual(first_run.default_data_dir({"MUSE_PC_SUITE_HOME": "/x"}), "/x")
        d = first_run.default_data_dir({"LOCALAPPDATA": r"C:\Users\u\AppData\Local"},
                                       platform="win32")
        self.assertTrue(d.endswith("MusePCSuite"))


class TLauncher(unittest.TestCase):
    def test_single_instance_lock(self):
        tmp = tempfile.mkdtemp()
        a = launcher.SingleInstance(os.path.join(tmp, "l.lock"))
        b = launcher.SingleInstance(os.path.join(tmp, "l.lock"))
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())                          # second instance refused
        a.release()
        self.assertTrue(b.acquire())
        b.release()

    def test_child_commands_frozen_and_dev(self):
        frozen = launcher.child_commands(frozen=True, exe_dir=r"C:\Apps")
        self.assertTrue(frozen["agent"][0].endswith("MusePCAgent.exe"))
        self.assertTrue(frozen["center"][0].endswith("MusePCCenter.exe"))
        dev = launcher.child_commands(frozen=False, python="python3")
        self.assertEqual(dev["agent"][0], "python3")
        self.assertTrue(dev["agent"][1].endswith("agent.py"))

    def test_build_env_points_center_at_data_dir(self):
        info = {"config_file": "/d/config.json", "data_dir": "/d",
                "address": "http://127.0.0.1:8101", "key_file": "/d/agent-key.txt"}
        env = launcher.build_env(info, base_env={})
        self.assertEqual(env["MUSE_AGENT_CONFIG"], "/d/config.json")
        self.assertEqual(env["MUSE_AGENT_KEY_FILE"], "/d/agent-key.txt")
        self.assertEqual(env["MUSE_AGENT_URL"], "http://127.0.0.1:8101")
        # canonical center env name + legacy alias, same file
        self.assertEqual(env["MUSE_PC_PROJECTS_FILE"],
                         os.path.join("/d", "projects.json"))
        self.assertEqual(env["MUSE_CENTER_PROJECTS_FILE"],
                         env["MUSE_PC_PROJECTS_FILE"])

    def test_terminate_children(self):
        import subprocess
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        launcher.terminate_children([p], timeout=3)
        self.assertIsNotNone(p.poll())


class TWizardLogic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.data = os.path.join(self.tmp, "data")
        self.ws = os.path.join(self.tmp, "ws")
        self.no_ts = {"installed": False, "ip": None, "hint": "装 Tailscale"}
        self.info = isolated_first_run(self, self.data, self.ws,
                                       self.no_ts)

    def test_set_allowed_root_updates_config(self):
        new_ws = os.path.join(self.tmp, "picked")
        self.assertTrue(first_run.set_allowed_root(
            self.info["config_file"], new_ws))
        cfg = json.load(open(self.info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg["allowedRoots"], [new_ws])
        self.assertTrue(os.path.isdir(new_ws))
        self.assertFalse(first_run.set_allowed_root(
            self.info["config_file"], new_ws))  # 幂等

    def test_cli_wizard_fallback_no_crash(self):
        answers = iter(["n", "y"])
        out = []
        start = first_run.cli_wizard(self.info,
                                     input_fn=lambda _: next(answers),
                                     print_fn=out.append)
        self.assertTrue(start)
        text = "\n".join(out)
        for kw in ("不用输入密码", "白名单", "默认只读", "逐次确认",
                   "配对码", "主密钥不用发"):
            self.assertIn(kw, text)
        self.assertIn(self.info["pairing_code"], text)  # 向导显示真配对码

    def test_cli_wizard_eof_defaults_start(self):
        def boom(_):
            raise EOFError
        self.assertTrue(first_run.cli_wizard(
            self.info, input_fn=boom, print_fn=lambda _: None))

    def test_show_wizard_falls_back_without_pyside6(self):
        # 模拟 wizard_qt 不可导入：show_wizard 应降级命令行而非崩
        import builtins
        real_import = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "wizard_qt":
                raise ImportError("no PySide6")
            return real_import(name, *a, **k)

        answers = iter(["n", "n"])
        orig_input = builtins.input
        builtins.__import__ = fake_import
        builtins.input = lambda _: next(answers)
        try:
            self.assertFalse(first_run.show_wizard(self.info))
        finally:
            builtins.__import__ = real_import
            builtins.input = orig_input


class FakeAclRunner:
    """Simulated whoami/icacls with per-path DACL state."""
    SID_NAMES = {"S-1-1-0": "Everyone",
                 "S-1-5-11": "NT AUTHORITY\\Authenticated Users",
                 "S-1-5-32-545": "BUILTIN\\Users",
                 "S-1-5-12": "NT AUTHORITY\\RESTRICTED",
                 "S-1-3-0": "CREATOR OWNER",
                 "S-1-5-18": "NT AUTHORITY\\SYSTEM",
                 "S-1-5-32-544": "BUILTIN\\Administrators",
                 "S-1-5-21-1-2-3-1000": "PC\\alice",
                 "S-1-5-21-1-2-3-1002": "OTHER\\bob"}

    def __init__(self, fail_remove=False, whoami_ok=True,
                 garbled_user=False):
        self.calls = []
        self.state = {}
        self.fail_remove = fail_remove
        self.whoami_ok = whoami_ok
        # icacls prints the owner's (Chinese) name garbled under a
        # mismatched codepage; the DACL SID stays exact. Regression
        # fixture for the Y9000P 2026-12-30 lockout.
        self.garbled_user = garbled_user

    def dacl_sids(self, path):
        """Simulated read_dacl_sids: exact SIDs for the fake DACL."""
        name_sids = {v: k for k, v in self.SID_NAMES.items()}
        principals = self.state.get(path, [
            "NT AUTHORITY\\SYSTEM", "BUILTIN\\Administrators",
            "PC\\alice", "Everyone",
            "NT AUTHORITY\\Authenticated Users", "BUILTIN\\Users",
            "CREATOR OWNER", "OTHER\\bob"])
        return [name_sids[p] for p in principals if p in name_sids]

    def __call__(self, cmd):
        self.calls.append(list(cmd))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        r = R()
        if cmd[0] == "whoami":
            if self.whoami_ok:
                r.stdout = '"PC\\alice","S-1-5-21-1-2-3-1000"\n'
            else:
                r.returncode = 1
            return r
        path = cmd[1]
        principals = self.state.setdefault(path, [
            "NT AUTHORITY\\SYSTEM", "BUILTIN\\Administrators",
            "PC\\alice", "Everyone",
            "NT AUTHORITY\\Authenticated Users", "BUILTIN\\Users",
            "CREATOR OWNER", "OTHER\\bob"])
        if "/remove" in cmd:
            if not self.fail_remove:
                targets = cmd[cmd.index("/remove") + 1:-3]
                drop = {self.SID_NAMES.get(t.lstrip("*"), t)
                        for t in targets}
                principals[:] = [p for p in principals if p not in drop]
            r.stdout = "Successfully processed 3 files; " \
                       "Failed processing 0 files\n"
        elif "/grant:r" in cmd:
            r.stdout = "Successfully processed 3 files; " \
                       "Failed processing 0 files\n"
        else:
            shown = ["PC\\\ufffd\ufffd\ufffd" if (self.garbled_user
                     and p == "PC\\alice") else p for p in principals]
            r.stdout = path + " " + shown[0] + ":(OI)(CI)(F)\n" + \
                "".join("          " + p + ":(OI)(CI)(F)\n"
                        for p in shown[1:]) + \
                "\nSuccessfully processed 1 files; " \
                "Failed processing 0 files\n"
        return r


class TAclTightening(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.install = os.path.join(self.tmp, "install")
        self.data = os.path.join(self.tmp, "data")
        self.ws = os.path.join(self.tmp, "ws")
        for d in (self.install, self.data, self.ws):
            os.makedirs(d)
        self.no_ts = {"installed": False, "ip": None, "hint": "x"}

    def test_tighten_success_exact_keep_set(self):
        fake = FakeAclRunner()
        result = first_run.tighten_install_acl(
            self.install, self.data, workspace=self.ws, runner=fake,
            env={}, platform="win32", dacl_reader=fake.dacl_sids)
        self.assertTrue(result["tightened"], result)
        for path in (self.install, self.data):
            self.assertEqual(
                set(fake.state[path]),
                {"NT AUTHORITY\\SYSTEM", "BUILTIN\\Administrators",
                 "PC\\alice"})
        grant = [c for c in fake.calls if "/grant:r" in c][0]
        self.assertIn("/inheritance:r", grant)
        self.assertIn("*S-1-5-21-1-2-3-1000:(OI)(CI)F", grant)
        self.assertIn("*S-1-5-18:(OI)(CI)F", grant)       # SYSTEM
        self.assertIn("*S-1-5-32-544:(OI)(CI)F", grant)    # Admins
        remove = [c for c in fake.calls if "/remove" in c][0]
        for sid in ("*S-1-1-0", "*S-1-5-11", "*S-1-5-32-545",
                    "*S-1-5-12"):
            self.assertIn(sid, remove)  # every restricting SID, *-form
        # extra principal removed BY SID, never by display name
        self.assertIn("*S-1-5-21-1-2-3-1002", remove)
        self.assertNotIn("OTHER\\bob", remove)
        self.assertNotIn("*S-1-5-21-1-2-3-1000", remove)  # owner kept

    def test_tighten_verify_failure_not_tightened(self):
        fake = FakeAclRunner(fail_remove=True)
        result = first_run.tighten_install_acl(
            self.install, self.data, workspace=self.ws, runner=fake,
            env={}, platform="win32", dacl_reader=fake.dacl_sids)
        self.assertFalse(result["tightened"])
        self.assertIn("复核未通过", result["detail"])

    def test_tighten_unknown_user_never_touches_acl(self):
        fake = FakeAclRunner(whoami_ok=False)
        result = first_run.tighten_install_acl(
            self.install, self.data, workspace=self.ws, runner=fake,
            env={}, platform="win32", dacl_reader=fake.dacl_sids)
        self.assertFalse(result["tightened"])
        self.assertFalse(any("/grant:r" in c or "/remove" in c
                             for c in fake.calls))

    def test_guard_refuses_root_workspace_and_program_files(self):
        self.assertIsNotNone(first_run.acl_guard_reason(
            "/", env={}))
        self.assertIsNotNone(first_run.acl_guard_reason(
            self.ws, workspace=self.ws, env={}))
        pf = os.path.join(self.tmp, "Program Files")
        app = os.path.join(pf, "MusePCSuite")
        os.makedirs(app)
        self.assertIsNotNone(first_run.acl_guard_reason(
            app, env={"ProgramFiles": pf}))
        fake = FakeAclRunner()
        result = first_run.tighten_install_acl(
            app, self.data, workspace=self.ws, runner=fake,
            env={"ProgramFiles": pf}, platform="win32")
        self.assertFalse(result["tightened"])  # install refused
        self.assertFalse(any(c[1] == app and "/grant:r" in c
                             for c in fake.calls if len(c) > 1))

    def test_verify_acl_output(self):
        path = r"C:\Apps\MusePCSuite"
        clean = (path + " NT AUTHORITY\\SYSTEM:(OI)(CI)(F)\n"
                 "  BUILTIN\\Administrators:(OI)(CI)(F)\n"
                 "  PC\\alice:(OI)(CI)(F)\n")
        ok, problems = first_run.verify_acl_output(
            clean, path, "S-1-5-21-1-2-3-1000", "PC\\alice")
        self.assertTrue(ok, problems)
        dirty = clean + "  Everyone:(OI)(CI)(R)\n"
        ok, problems = first_run.verify_acl_output(
            dirty, path, "S-1-5-21-1-2-3-1000", "PC\\alice")
        self.assertFalse(ok)
        self.assertTrue(any("Everyone" in p for p in problems))
        no_user = clean.replace("  PC\\alice:(OI)(CI)(F)\n", "")
        ok, problems = first_run.verify_acl_output(
            no_user, path, "S-1-5-21-1-2-3-1000", "PC\\alice")
        self.assertFalse(ok)

    def test_first_run_windows_acl_success_sandbox_default(self):
        # ACL verified AND sandbox hardware-verified (Y9000P
        # 2026-12-30 formal-channel evidence): new Windows config
        # defaults to sandbox. ACL failure still stays direct
        # (next test).
        fake = FakeAclRunner()
        info = first_run.run_first_run(
            self.data, self.ws, tailscale=self.no_ts,
            install_dir=self.install, acl_runner=fake,
            acl_dacl_reader=fake.dacl_sids,
            platform="win32", env={})
        self.assertTrue(info["acl"]["tightened"], info["acl"])
        cfg = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg["shell_mode"], "sandbox")
        self.assertEqual(info["shell_mode"], "sandbox")
        self.assertTrue(os.path.exists(
            os.path.join(self.data, first_run.ACL_STATE_FILE)))
        self.assertIn("已收紧", first_run.info_text(info))
        # Later launch: verify-only, no recursive icacls; existing
        # shell_mode (user switched) is never flipped by ACL state.
        cfg["shell_mode"] = "direct"
        json.dump(cfg, open(info["config_file"], "w", encoding="utf-8"))
        calls_before = len(fake.calls)
        info2 = first_run.run_first_run(
            self.data, self.ws, tailscale=self.no_ts,
            install_dir=self.install, acl_runner=fake,
            acl_dacl_reader=fake.dacl_sids,
            platform="win32", env={})
        self.assertTrue(info2["acl"]["tightened"])
        self.assertFalse(any("/T" in c
                             for c in fake.calls[calls_before:]))
        cfg2 = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg2["shell_mode"], "direct")

    def test_first_run_windows_acl_failure_direct_and_reported(self):
        fake = FakeAclRunner(fail_remove=True)
        info = first_run.run_first_run(
            self.data, self.ws, tailscale=self.no_ts,
            install_dir=self.install, acl_runner=fake,
            acl_dacl_reader=fake.dacl_sids,
            platform="win32", env={})
        self.assertFalse(info["acl"]["tightened"])
        cfg = json.load(open(info["config_file"], encoding="utf-8"))
        self.assertEqual(cfg["shell_mode"], "direct")
        self.assertIn("未完全收紧", first_run.info_text(info))

    def test_garbled_owner_name_never_removed(self):
        # Y9000P 2026-12-30: icacls printed the owner's Chinese
        # name garbled, name matching classified the owner as an
        # extra principal and /remove stripped owner+muse-agent.
        # Removal must be SID-only with the owner excluded by SID.
        fake = FakeAclRunner(garbled_user=True)
        result = first_run.tighten_install_acl(
            self.install, self.data, workspace=self.ws, runner=fake,
            env={}, platform="win32", dacl_reader=fake.dacl_sids)
        self.assertTrue(result["tightened"], result)
        for path in (self.install, self.data):
            self.assertIn("PC\\alice", fake.state[path])  # owner kept
        remove = [c for c in fake.calls if "/remove" in c][0]
        self.assertNotIn("*S-1-5-21-1-2-3-1000", remove)
        self.assertFalse(any("\ufffd" in a for a in remove), remove)
        self.assertFalse(any("alice" in a for a in remove), remove)

    def test_unreadable_dacl_removes_only_known_broad_sids(self):
        # No DACL SID list: unknown named principals (possibly the
        # garbled owner) are never removed; verify fails closed.
        fake = FakeAclRunner(garbled_user=True)
        result = first_run.tighten_install_acl(
            self.install, self.data, workspace=self.ws, runner=fake,
            env={}, platform="win32",
            dacl_reader=lambda path: None)
        self.assertFalse(result["tightened"])
        self.assertIn("PC\\alice", fake.state[self.install])
        self.assertIn("OTHER\\bob", fake.state[self.install])
        remove = [c for c in fake.calls if "/remove" in c][0]
        targets = remove[remove.index("/remove") + 1:-3]
        self.assertTrue(all(a.startswith("*S-1-") for a in targets),
                        remove)

    def test_shell_default_mirror_matches_core_sandbox(self):
        # Frozen-launcher fallback mirror must never drift from
        # the canonical gate constant.
        from core import sandbox
        self.assertEqual(first_run._WINDOWS_SANDBOX_VERIFIED,
                         sandbox.WINDOWS_SANDBOX_VERIFIED)
        self.assertEqual(
            first_run._shell_mode_default("win32", True), "sandbox")
        self.assertEqual(
            first_run._shell_mode_default("win32", False), "direct")

    def test_posix_acl_not_applicable(self):
        info = first_run.run_first_run(
            self.data, self.ws, tailscale=self.no_ts,
            install_dir=self.install, platform="linux", env={})
        self.assertFalse(info["acl"]["applicable"])
        self.assertIsNone(first_run.acl_line(info))


class TBuildScript(unittest.TestCase):
    def test_build_script_references_exist_and_balanced(self):
        here = os.path.dirname(os.path.abspath(__file__))
        ps1_path = os.path.join(here, "build_windows.ps1")
        if not os.path.exists(ps1_path):  # staging layout: repo root
            ps1_path = os.path.join(here, "..", "build_windows.ps1")
        ps1 = open(ps1_path, encoding="utf-8").read()
        for ref in ("launcher.py", "first_run.py", "agent.py", "app.py",
                    "MusePCSuite.exe", "MusePCAgent.exe", "MusePCCenter.exe",
                    "--onedir", "SHA256", "Compress-Archive"):
            self.assertIn(ref, ps1)
        # launcher exe must bundle core.sandbox: first_run imports
        # it dynamically for the shell-mode default, and a missing
        # bundle silently fell back to direct on clean exe installs
        # (2026-12-30 clean first-run evidence).
        self.assertGreaterEqual(
            ps1.count("--hidden-import core.sandbox"), 2)
        self.assertEqual(ps1.count("{"), ps1.count("}"))
        self.assertEqual(ps1.count("("), ps1.count(")"))
        for src in ("launcher.py", "first_run.py", "agent.py"):
            self.assertTrue(os.path.exists(os.path.join(here, src)), src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
