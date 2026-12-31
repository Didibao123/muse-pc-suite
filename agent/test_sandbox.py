"""Sandbox/direct shell mode tests (item 40). Run: python3 test_sandbox.py"""
import json, os, socket, subprocess, sys, tempfile, time
import unittest, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from core import sandbox
from core.config import validate_config
from first_run import safe_default_config


class TestModeResolution(unittest.TestCase):
    def test_new_install_defaults_sandbox(self):
        # Windows defaults direct until its sandbox runs on real
        # hardware (0xc0000142 on Y9000P, 2026-12-30); POSIX sandbox.
        expected = "direct" if os.name == "nt" else "sandbox"
        self.assertEqual(sandbox.resolve_shell_mode({}, False), expected)
        cfg = safe_default_config("/tmp/d", "/tmp/w")
        self.assertEqual(cfg["shell_mode"], expected)
        self.assertEqual(sandbox.default_shell_mode("nt"), "direct")
        self.assertEqual(sandbox.default_shell_mode("posix"), "sandbox")

    def test_windows_sandbox_default_needs_acl_and_verification(self):
        # Mechanism verified on Y9000P 2026-12-30 (formal /exec:
        # PowerShell runs, workspace write ok, key read denied,
        # outside write denied). ACL tightening is still necessary:
        # without it the Everyone restricting SID could read the key.
        self.assertTrue(sandbox.WINDOWS_SANDBOX_VERIFIED)
        self.assertEqual(
            sandbox.default_shell_mode("nt", acl_tightened=True),
            "sandbox")
        self.assertEqual(
            sandbox.default_shell_mode("nt", acl_tightened=False),
            "direct")
        # Verified sandbox without ACL tightening: still direct
        # (Everyone restricting SID could read the agent key).
        self.assertEqual(
            sandbox.default_shell_mode("nt", acl_tightened=False,
                                       windows_verified=True),
            "direct")
        # Both gates pass: sandbox default allowed.
        self.assertEqual(
            sandbox.default_shell_mode("nt", acl_tightened=True,
                                       windows_verified=True),
            "sandbox")
        cfg = safe_default_config("/tmp/d", "/tmp/w", platform="win32",
                                  acl_tightened=True)
        self.assertEqual(cfg["shell_mode"], "sandbox")
        cfg = safe_default_config("/tmp/d", "/tmp/w", platform="win32",
                                  acl_tightened=False)
        self.assertEqual(cfg["shell_mode"], "direct")
        cfg = safe_default_config("/tmp/d", "/tmp/w", platform="linux",
                                  acl_tightened=False)
        self.assertEqual(cfg["shell_mode"], "sandbox")

    def test_old_config_without_field_stays_direct(self):
        self.assertEqual(sandbox.resolve_shell_mode({}, True), "direct")
        self.assertEqual(
            sandbox.resolve_shell_mode({"shell_mode": "sandbox"}, True),
            "sandbox")
        self.assertEqual(
            sandbox.resolve_shell_mode({"shell_mode": "bogus"}, True),
            "direct")

    def test_schema_validation(self):
        self.assertEqual(validate_config({"shell_mode": "sandbox"}), [])
        self.assertTrue(validate_config({"shell_mode": "yolo"}))


class TestSandboxRun(unittest.TestCase):
    def _skip_unverified_windows(self):
        if os.name == "nt" and not sandbox.windows_sandbox_evidence(
                )["verified"]:
            self.skipTest("windows sandbox unverified: no ACL "
                          "tightening evidence on this host")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sandbox-test-")
        self.cwd = os.path.join(self.tmp, "ws")
        os.makedirs(self.cwd)

    def test_write_inside_ok_outside_blocked(self):
        self._skip_unverified_windows()
        escape = os.path.join(self.tmp, "escape.txt")
        if os.name == "nt":
            cmd = ("Set-Content ok.txt in; "
                   f"Set-Content '{escape}' out")
        else:
            cmd = f"echo in > ok.txt; echo out > {escape}"
        # Restricted-token PowerShell cold start is slow on real
        # hardware (module prep, redirected APPDATA): generous cap.
        r = sandbox.run_sandboxed(cmd, self.cwd, 60)
        if os.name == "nt" and not sandbox.windows_sandbox_evidence(
                )["verified"]:
            # No ACL-tightening evidence (e.g. CI runner): the
            # restricted child may not reach/write the workspace.
            # Honest skip of inside/outside write claims (broad
            # runner ACLs may let both land); strength must stay
            # unverified (fail-closed, raised to unsafe upstream).
            self.assertEqual(r["sandbox_strength"],
                             "windows-restricted-token-unverified")
            self.skipTest("windows sandbox unverified: no ACL "
                          "tightening evidence on this host")
        self.assertTrue(os.path.exists(os.path.join(self.cwd, "ok.txt")),
                        f"inside write missing: {r}")
        if r["sandbox_strength"] in ("bubblewrap",
                                     "windows-restricted-token",
                                     "windows-restricted-token-unverified"):
            self.assertFalse(os.path.exists(escape),
                             "越界写必须被沙箱拦截")
        self.assertEqual(r["shell_mode"], "sandbox")

    def test_env_scrubbed(self):
        self._skip_unverified_windows()
        env = dict(os.environ, MY_API_KEY="sekret", PLAIN_VAR="visible")
        cmd = ('Write-Output "key=[$env:MY_API_KEY] '
               'plain=[$env:PLAIN_VAR] sbx=[$env:MUSE_SANDBOX]"'
               if os.name == "nt" else
               'echo "key=[$MY_API_KEY] plain=[$PLAIN_VAR] '
               'sbx=[$MUSE_SANDBOX]"')
        r = sandbox.run_sandboxed(cmd, self.cwd, 60, environ=env)
        self.assertIn("key=[]", r["stdout"])
        self.assertIn("plain=[visible]", r["stdout"])
        self.assertIn("sbx=[1]", r["stdout"])
        self.assertNotIn("sekret", r["stdout"])

    def test_timeout_kills_tree(self):
        self._skip_unverified_windows()
        t0 = time.time()
        r = sandbox.run_sandboxed("sleep 30", self.cwd, 1)
        self.assertEqual(r["stderr"], "timeout")
        # Windows restricted-token PowerShell startup+kill is slow.
        self.assertLess(time.time() - t0,
                        45 if os.name == "nt" else 10)

    def test_output_capped(self):
        self._skip_unverified_windows()
        # sys.executable, not python3: on Windows python3 is the
        # Microsoft Store stub, unusable under a restricted token.
        if os.name == "nt":
            cmd = f"& '{sys.executable}' -c \"print('x'*2000000)\""
        else:
            cmd = f"'{sys.executable}' -c \"print('x'*2000000)\""
        r = sandbox.run_sandboxed(cmd, self.cwd, 60)
        self.assertLessEqual(len(r["stdout"]),
                             sandbox.MAX_OUTPUT_CHARS + 64)

    def test_missing_cwd_fail_closed(self):
        with self.assertRaises(sandbox.SandboxUnavailable):
            sandbox.run_sandboxed("echo hi", "/nonexistent-xyz", 5)

    def test_windows_failure_never_downgrades(self):
        def boom(cmd, cwd, env, timeout):
            raise sandbox.SandboxUnavailable("sandbox_token_failed")
        with self.assertRaises(sandbox.SandboxUnavailable):
            sandbox.run_sandboxed("echo hi", self.cwd, 5,
                                  windows_runner=boom)


class TestAgentModeSwitch(unittest.TestCase):
    """End-to-end: old config (no shell_mode) -> direct; admin switch
    to sandbox takes effect immediately and persists; bad mode 400."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="sandbox-agent-")
        cls.root = os.path.join(cls.tmp, "root")
        os.makedirs(cls.root)
        sk = socket.socket(); sk.bind(("127.0.0.1", 0))
        cls.port = sk.getsockname()[1]; sk.close()
        cls.cfg_path = os.path.join(cls.tmp, "config.json")
        cfg = {"bind_host": "127.0.0.1", "port": cls.port,
               "allowedRoots": [cls.root],
               "permissions": {"read": True, "write": True, "shell": True,
                               "gui": False, "unsafe": True},
               "confirm_required_for": [],
               "key_file": os.path.join(cls.tmp, "key.txt")}
        with open(cls.cfg_path, "w") as f:
            json.dump(cfg, f)
        env = dict(os.environ, MUSE_AGENT_CONFIG=cls.cfg_path)
        cls.proc = subprocess.Popen(
            [sys.executable, os.path.join(HERE, "agent.py")], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.base = f"http://127.0.0.1:{cls.port}"
        # Agent startup on a loaded Windows host can exceed the old
        # 10s window; wait up to 60s and surface subprocess output
        # on failure instead of a bare AttributeError later.
        deadline = time.time() + 60
        while time.time() < deadline:
            if cls.proc.poll() is not None:
                out = cls.proc.stdout.read() if cls.proc.stdout else ""
                raise RuntimeError(
                    f"test agent exited rc={cls.proc.returncode}: "
                    f"{out[-2000:]}")
            try:
                with open(cfg["key_file"], encoding="utf-8") as f:
                    cls.key = f.read().strip()
                if cls._req("GET", "/health").get("ok"):
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("test agent did not become healthy "
                               "within 60s")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate(); cls.proc.wait(timeout=5)

    @classmethod
    def _req(cls, method, path, body=None):
        r = urllib.request.Request(
            cls.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"X-Key": cls.key,
                     "Content-Type": "application/json"})
        try:
            # Sandbox exec on Windows (restricted-token PowerShell
            # cold start) can take tens of seconds end to end.
            with urllib.request.urlopen(r, timeout=90) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())

    def test_01_old_config_direct_then_switch_sandbox(self):
        h = self._req("GET", "/health")
        self.assertEqual(h["shell_mode"], "direct")
        r = self._req("POST", "/exec", {"cmd": "echo direct-ran"})
        self.assertEqual(r.get("shell_mode"), "direct")
        bad = self._req("POST", "/admin/shell-mode", {"mode": "yolo"})
        self.assertFalse(bad["ok"])
        ok = self._req("POST", "/admin/shell-mode", {"mode": "sandbox"})
        self.assertTrue(ok["ok"])
        self.assertEqual(self._req("GET", "/health")["shell_mode"],
                         "sandbox")
        r = self._req("POST", "/exec",
                      {"cmd": "echo sbx > in.txt; echo done",
                       "timeout": 60})
        if r.get("status") == "pending_confirmation":
            # Evidence gate not holding on this host (agent-tree ACL
            # not tightened): classified unsafe, approve explicitly
            # like the formal channel would after human approval.
            r = self._req(
                "POST",
                f"/confirmations/{r['confirmation_id']}/approve", {})
            if isinstance(r.get("result"), dict):
                r = {**r, **r["result"]}
        self.assertEqual(r.get("shell_mode"), "sandbox", r)
        if os.name == "nt" and not sandbox.windows_sandbox_evidence(
                )["verified"]:
            self.skipTest("windows sandbox unverified: no ACL "
                          "tightening evidence on this host")
        self.assertTrue(os.path.exists(os.path.join(self.root, "in.txt")))
        # encoding explicit: agent persists UTF-8 (Chinese profile
        # paths); Windows default cp936 would mojibake the JSON.
        with open(self.cfg_path, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["shell_mode"], "sandbox")



class TestEvidenceGate(unittest.TestCase):
    """Verified label is evidence-gated: mechanism verified on
    hardware AND agent-tree DACL grants no broad principal
    (Everyone/AuthUsers/Users/RESTRICTED). Anything else keeps
    unverified -> unsafe tier. Pure logic, POSIX-verifiable."""

    EVERYONE = (1, (0,))
    AUTH_USERS = (5, (11,))
    USERS = (5, (32, 545))
    RESTRICTED = (5, (12,))
    ADMINS = (5, (32, 544))
    SYSTEM = (5, (18,))
    USER = (5, (21, 1, 2, 3, 1000))
    FULL = 0x001F01FF
    READ = 0x00120089

    def _acl_bytes(self, aces):
        body = b""
        for ace_type, mask, sid in aces:
            raw_sid = sandbox._sid_bytes(*sid)
            size = 8 + len(raw_sid)
            body += bytes([ace_type, 0x3]) + size.to_bytes(2, "little")
            body += mask.to_bytes(4, "little") + raw_sid
        header = bytes([2, 0]) + (8 + len(body)).to_bytes(2, "little")
        header += len(aces).to_bytes(2, "little") + b"\0\0"
        return header + body

    def test_parse_dacl_aces_roundtrip(self):
        raw = self._acl_bytes([(0, self.FULL, self.USER),
                               (0, self.READ, self.EVERYONE),
                               (1, self.FULL, self.USERS)])
        aces = sandbox._parse_dacl_aces(raw)
        self.assertEqual([a["sid"] for a in aces],
                         [self.USER, self.EVERYONE, self.USERS])
        self.assertEqual([a["type"] for a in aces], [0, 0, 1])
        self.assertEqual(aces[0]["mask"], self.FULL)

    def test_parse_dacl_aces_malformed_fail_closed(self):
        for raw in (b"", b"\x02\0\x08\0", self._acl_bytes(
                [(5, self.FULL, self.USER)])):  # unmodelled ACE type
            with self.assertRaises(ValueError):
                sandbox._parse_dacl_aces(raw)

    def test_broad_grant_detection(self):
        def aces(*specs):
            return sandbox._parse_dacl_aces(self._acl_bytes(list(specs)))
        tight = aces((0, self.FULL, self.USER),
                     (0, self.FULL, self.SYSTEM),
                     (0, self.FULL, self.ADMINS))
        self.assertFalse(sandbox._aces_grant_broad(tight))
        for broad in (self.EVERYONE, self.AUTH_USERS, self.USERS,
                      self.RESTRICTED):
            self.assertTrue(sandbox._aces_grant_broad(
                aces((0, self.FULL, self.USER),
                     (0, self.READ, broad))), broad)
        # Traverse/synchronize only: no content exposure.
        self.assertFalse(sandbox._aces_grant_broad(
            aces((0, 0x20 | 0x00100000, self.EVERYONE))))
        # DENY never cancels an ALLOW in this check.
        self.assertTrue(sandbox._aces_grant_broad(
            aces((1, self.FULL, self.EVERYONE),
                 (0, self.READ, self.EVERYONE))))
        self.assertFalse(sandbox._aces_grant_broad(
            aces((1, self.FULL, self.EVERYONE))))

    def test_evidence_ok_requires_all_paths_clean(self):
        clean = [{"type": 0, "mask": self.FULL, "sid": self.USER}]
        broad = [{"type": 0, "mask": self.READ, "sid": self.EVERYONE}]
        self.assertTrue(sandbox._evidence_ok([clean, clean]))
        self.assertFalse(sandbox._evidence_ok([clean, broad]))
        self.assertFalse(sandbox._evidence_ok([clean, None]))  # NULL DACL
        self.assertFalse(sandbox._evidence_ok([]))

    def test_strength_label_matrix(self):
        self.assertEqual(sandbox._strength_label("nt", True, False),
                         "windows-restricted-token")
        self.assertEqual(sandbox._strength_label("nt", False, True),
                         "windows-restricted-token-unverified")
        self.assertEqual(sandbox._strength_label("posix", False, True),
                         "bubblewrap")
        self.assertEqual(sandbox._strength_label("posix", False, False),
                         "weak")

    def test_classifier_verified_shell_unverified_unsafe(self):
        from core import security
        for strength, expected in (
                ("windows-restricted-token", "shell"),
                ("bubblewrap", "shell"),
                ("windows-restricted-token-unverified", "unsafe"),
                ("weak", "unsafe"),
                (None, "unsafe"),
                ("something-new", "unsafe")):
            cat, _, why = security.classify_action(
                {"type": "exec", "cmd": "echo hi"},
                shell_mode="sandbox", sandbox_strength=strength)
            self.assertEqual(cat, expected, strength)
            self.assertTrue(any("沙箱" in w for w in why), strength)
        # Dangerous commands stay unsafe even in a verified sandbox.
        cat, _, _ = security.classify_action(
            {"type": "exec", "cmd": "rm -rf /"},
            shell_mode="sandbox",
            sandbox_strength="windows-restricted-token")
        self.assertEqual(cat, "unsafe")

    def test_aces_satisfy_and_traverse_skip(self):
        ws = sandbox._workspace_sid("/tmp/ws-a")
        spec = sandbox._file_ace_spec(ws)
        full = [{"type": 0, "flags": 0x3, "mask": spec["mask"],
                 "sid": ws}]
        self.assertTrue(sandbox._aces_satisfy_spec(full, spec))
        # Missing inheritance or mask: not satisfied, grant needed.
        self.assertFalse(sandbox._aces_satisfy_spec(
            [{**full[0], "flags": 0}], spec))
        self.assertFalse(sandbox._aces_satisfy_spec(
            [{**full[0], "mask": 0x1}], spec))
        self.assertFalse(sandbox._aces_satisfy_spec([], spec))
        self.assertFalse(sandbox._aces_satisfy_spec(None, spec))
        # List+traverse already granted to a broad principal: skip.
        self.assertTrue(sandbox._aces_grant_traverse(
            [{"type": 0, "flags": 0, "mask": 0x21,
              "sid": self.EVERYONE}]))
        self.assertTrue(sandbox._aces_grant_traverse(
            [{"type": 0, "flags": 0, "mask": 0x21,
              "sid": self.RESTRICTED}]))
        self.assertFalse(sandbox._aces_grant_traverse(
            [{"type": 0, "flags": 0, "mask": 0x1,
              "sid": self.EVERYONE}]))  # list only, no traverse
        self.assertFalse(sandbox._aces_grant_traverse(
            [{"type": 0, "flags": 0, "mask": 0x20,
              "sid": self.EVERYONE}]))  # traverse only: Set-Location denied
        self.assertFalse(sandbox._aces_grant_traverse(
            [{"type": 0, "flags": 0, "mask": 0x21, "sid": self.USER}]))
        # Ancestor ACE is list+traverse for RESTRICTED.
        tspec = sandbox._traverse_ace_spec((5, (12,)))
        self.assertEqual(tspec["mask"], 0x21)
        self.assertEqual(tspec["inheritance"], 0)

    @unittest.skipIf(os.name == "nt", "POSIX-only check")
    def test_evidence_not_windows(self):
        ev = sandbox.windows_sandbox_evidence()
        self.assertFalse(ev["verified"])
        self.assertEqual(ev["reason"], "not_windows")


class TestWindowsSandboxPure(unittest.TestCase):
    """Windows restricted-token path: pure helpers + structure
    layouts + static guards, all verifiable on POSIX. The Win32
    calls were verified on Y9000P 2026-12-30 (formal channel)."""

    LOGON = (5, (5, 123456, 789012))

    def test_sid_bytes_roundtrip(self):
        for authority, subs in ((1, (0,)), (5, (12,)), self.LOGON,
                                (5, (21, 1, 2, 3))):
            raw = sandbox._sid_bytes(authority, subs)
            self.assertEqual(len(raw), 8 + 4 * len(subs))
            self.assertEqual(sandbox._sid_tuple_from_bytes(raw),
                             (authority, subs))
        self.assertEqual(sandbox._sid_string(1, (0,)), "S-1-1-0")
        self.assertEqual(sandbox._sid_string(*self.LOGON),
                         "S-1-5-5-123456-789012")
        with self.assertRaises(ValueError):
            sandbox._sid_bytes(5, (1 << 32,))
        with self.assertRaises(ValueError):
            sandbox._sid_tuple_from_bytes(b"\x01\x02\x00")
        with self.assertRaises(ValueError):
            sandbox._sid_tuple_from_bytes(b"\x02\x00" + b"\0" * 6)

    def test_workspace_sid_deterministic_and_distinct(self):
        a = sandbox._workspace_sid("/tmp/ws-a")
        self.assertEqual(a, sandbox._workspace_sid("/tmp/ws-a"))
        self.assertNotEqual(a, sandbox._workspace_sid("/tmp/ws-b"))
        authority, subs = a
        self.assertEqual(authority, 5)
        self.assertEqual(subs[0], 21)
        self.assertEqual(len(subs), 4)
        self.assertTrue(sandbox._sid_string(*a).startswith("S-1-5-21-"))

    def test_select_logon_sid(self):
        groups = [(5, (32, 545), 7), (1, (0,), 7),
                  (self.LOGON[0], self.LOGON[1], 0xC0000007)]
        self.assertEqual(sandbox._select_logon_sid(groups), self.LOGON)
        # Attribute missing: fall back to S-1-5-5-x-y shape.
        groups[2] = (self.LOGON[0], self.LOGON[1], 7)
        self.assertEqual(sandbox._select_logon_sid(groups), self.LOGON)
        self.assertIsNone(sandbox._select_logon_sid(groups[:2]))

    def test_restricting_sids_contents_and_fail_closed(self):
        ws = sandbox._workspace_sid("/tmp/ws-a")
        self.assertEqual(
            sandbox._restricting_sids(self.LOGON, ws),
            [(1, (0,)), (5, (11,)), (5, (32, 545)), (5, (12,)),
             self.LOGON, ws])
        # Everyone is required for PowerShell/.NET init (Y9000P
        # 2026-12-30); safety relies on the agent tree NOT granting
        # Everyone. The user SID must never be a restricting SID.
        self.assertNotIn((5, (21, 1, 2, 3, 1000)),
                         sandbox._restricting_sids(self.LOGON, ws))
        with self.assertRaises(sandbox.SandboxUnavailable):
            sandbox._restricting_sids(None, ws)

    def test_default_dacl_sids(self):
        ws = sandbox._workspace_sid("/tmp/ws-a")
        user = (5, (21, 1, 2, 3, 1000))
        self.assertEqual(
            sandbox._default_dacl_sids(user, self.LOGON, ws),
            [user, (5, (18,)), self.LOGON, ws])

    def test_window_grant_excludes_everyone_and_restricted(self):
        ws = sandbox._workspace_sid("/tmp/ws-a")
        grant = sandbox._window_grant_sids(self.LOGON, ws)
        self.assertEqual(grant, [self.LOGON, ws])
        self.assertNotIn((1, (0,)), grant)
        self.assertNotIn((5, (12,)), grant)

    def test_ace_specs(self):
        ws = sandbox._workspace_sid("/tmp/ws-a")
        spec = sandbox._file_ace_spec(ws)
        self.assertEqual(spec["sid"], ws)
        self.assertEqual(spec["inheritance"], 0x3)  # OI|CI inheritable
        for bit in (0x00000001,   # FILE_READ_DATA / LIST_DIRECTORY
                    0x00000002,   # FILE_WRITE_DATA / ADD_FILE
                    0x00000020,   # FILE_EXECUTE / TRAVERSE
                    0x00010000,   # DELETE
                    0x00000040):  # FILE_DELETE_CHILD
            self.assertTrue(spec["mask"] & bit, hex(bit))
        for spec in sandbox._window_ace_specs([self.LOGON, ws]):
            self.assertEqual(spec["mask"], 0x10000000)  # GENERIC_ALL
            self.assertEqual(spec["inheritance"], 0)
        # NULL DACL must never be merged into (would lock user out).
        self.assertFalse(sandbox._dacl_needs_grant(None))
        self.assertFalse(sandbox._dacl_needs_grant(0))
        self.assertTrue(sandbox._dacl_needs_grant(0x1234))

    def test_output_collector_caps_and_keeps_draining(self):
        c = sandbox._OutputCollector(limit=12)
        c.feed("你好世界".encode("utf-8")[:5])   # split multi-byte
        c.feed("你好世界".encode("utf-8")[5:])
        self.assertFalse(c.truncated)
        self.assertEqual(c.text(), "你好世界")
        c.feed(b"x" * 100)
        self.assertTrue(c.truncated)
        self.assertTrue(c.text().endswith("[output truncated at 1MB]"))
        self.assertLessEqual(c.stored, 12)

    def test_env_block_and_powershell_cmdline(self):
        import base64 as b64
        block = sandbox._env_block({"B": "2", "a": "1"})
        self.assertEqual(block, "a=1\0B=2\0\0")
        with self.assertRaises(sandbox.SandboxUnavailable):
            sandbox._env_block({"BAD=KEY": "x"})
        cmd = 'echo "a|b" > "x y.txt"; Write-Host \'中文\''
        line = sandbox._powershell_cmdline(
            r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe",
            cmd)
        self.assertIn("-EncodedCommand ", line)
        self.assertNotIn(cmd, line)  # no raw quoting surface
        encoded = line.rsplit(" ", 1)[1]
        script = b64.b64decode(encoded).decode("utf-16-le")
        self.assertTrue(script.endswith(cmd))
        self.assertIn("OutputEncoding", script)

    def test_handle_list_dedup(self):
        self.assertEqual(sandbox._handle_list([10, 20, 20, 0, None, -1]),
                         [10, 20])

    @unittest.skipUnless(__import__("ctypes").sizeof(
        __import__("ctypes").c_void_p) == 8, "Win64 layout check")
    def test_win64_structure_layouts(self):
        import ctypes
        sizes = {sandbox._WinSidAndAttributes: 16,
                 sandbox._WinSecurityAttributes: 24,
                 sandbox._WinTrustee: 32,
                 sandbox._WinExplicitAccess: 48,
                 sandbox._WinStartupInfo: 104,
                 sandbox._WinStartupInfoEx: 112,
                 sandbox._WinProcessInfo: 24,
                 sandbox._WinJobBasicLimit: 64,
                 sandbox._WinIoCounters: 48,
                 sandbox._WinJobExtLimit: 144}
        for cls, size in sizes.items():
            self.assertEqual(ctypes.sizeof(cls), size, cls.__name__)
        si = sandbox._WinStartupInfo
        self.assertEqual(si.dwFlags.offset, 60)
        self.assertEqual(si.hStdInput.offset, 80)
        self.assertEqual(si.hStdOutput.offset, 88)
        self.assertEqual(si.hStdError.offset, 96)
        self.assertEqual(sandbox._WinTrustee.ptstrName.offset, 24)
        self.assertEqual(sandbox._WinExplicitAccess.Trustee.offset, 16)

    def test_windows_source_static_guards(self):
        with open(os.path.join(HERE, "core", "sandbox.py"),
                  encoding="utf-8") as f:
            src = f.read()
        for needle in ("GetTokenInformation", "SE_GROUP_LOGON_ID",
                       "GetNamedSecurityInfoW", "SetNamedSecurityInfoW",
                       "SetEntriesInAclW", "GetProcessWindowStation",
                       "GetThreadDesktop", "GetSecurityInfo",
                       "SetSecurityInfo", "CreatePipe",
                       "STARTF_USESTDHANDLES",
                       "PROC_THREAD_ATTRIBUTE_HANDLE_LIST",
                       "EXTENDED_STARTUPINFO_PRESENT",
                       "TOKEN_DUPLICATE", "TOKEN_ADJUST_DEFAULT",
                       "SetTokenInformation",
                       "TOKEN_DEFAULT_DACL", "winerr="):
            self.assertIn(needle, src)
        # The unwritable TEMP-file redirect must not come back.
        self.assertNotIn("sandbox-out.txt", src)
        self.assertNotIn("out_path", src)

    @unittest.skipIf(os.name == "nt", "POSIX-only check")
    def test_windows_runner_refuses_on_posix(self):
        with self.assertRaises(sandbox.SandboxUnavailable):
            sandbox._run_windows_restricted("echo hi", "/tmp", {}, 5)

if __name__ == "__main__":
    unittest.main(verbosity=2)
