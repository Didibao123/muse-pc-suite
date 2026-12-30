"""Targeted tests for SayHand-borrowed enhancements 1-9,12-15.
Run: python3 -m unittest test_enhancements -v"""
import json, os, socket, tempfile, threading, unittest
import enhancements as E

class T01ClickGuard(unittest.TestCase):
    def test_same_window_same_region_ok(self):
        g = E.ClickGuard()
        region = bytes([100] * 120 * 80)
        self.assertTrue(g.check(window_before=1, window_now=1,
                                region_before=region, region_now=region)["ok"])
    def test_window_changed_refused(self):
        g = E.ClickGuard(); region = bytes([100] * 9600)
        r = g.check(window_before=1, window_now=2,
                    region_before=region, region_now=region)
        self.assertFalse(r["ok"]); self.assertEqual(r["action"], "re_screenshot")
    def test_region_drift_refused_small_noise_ok(self):
        g = E.ClickGuard()
        before = bytes([100] * 9600)
        drifted = bytes([220] * 9600)
        self.assertFalse(g.check(window_before=1, window_now=1,
                                 region_before=before, region_now=drifted)["ok"])
        noisy = bytearray(before); noisy[::50] = bytes([104]) * len(noisy[::50])
        self.assertTrue(g.check(window_before=1, window_now=1,
                                region_before=before, region_now=bytes(noisy))["ok"])
    def test_region_box_clamped(self):
        self.assertEqual(E.ClickGuard().region_box(5, 5, 1920, 1080), (0, 0, 120, 80))

class T02DryRun(unittest.TestCase):
    def test_dry_run_records_without_executing(self):
        calls = []
        d = E.DryRunExecutor(lambda a: calls.append(a) or {"ok": True}, enabled=True)
        r = d.execute({"type": "ui_click", "x": 10, "y": 20})
        self.assertTrue(r["dry_run"]); self.assertEqual(calls, [])
        self.assertIn("would ui_click", r["description"])
    def test_per_action_flag_and_real_path(self):
        calls = []
        d = E.DryRunExecutor(lambda a: calls.append(a) or {"ok": True})
        self.assertTrue(d.execute({"type": "exec", "cmd": "x", "dry_run": True})["dry_run"])
        self.assertEqual(calls, [])
        d.execute({"type": "exec", "cmd": "x"})
        self.assertEqual(len(calls), 1)

    def test_macro_nested_cmd_content_masked(self):
        d = E.DryRunExecutor(lambda a: {"ok": True}, enabled=True)
        r = d.execute({"type": "macro", "steps": [
            {"type": "exec", "cmd": "SECRET-CMD"},
            {"type": "write", "path": "/x", "content": "SECRET-BODY",
             "meta": {"text": "SECRET-TEXT"}}]})
        for secret in ("SECRET-CMD", "SECRET-BODY", "SECRET-TEXT"):
            self.assertNotIn(secret, r["description"])
        self.assertIn("chars", r["description"])

    def test_dry_run_string_false_is_not_dry(self):
        calls = []
        d = E.DryRunExecutor(lambda a: calls.append(a) or {"ok": True})
        d.execute({"type": "exec", "cmd": "x", "dry_run": "false"})
        self.assertEqual(len(calls), 1)

class T03PrivacyLog(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.path = os.path.join(self.dir, "log.jsonl")
    def test_content_never_written(self):
        log = E.PrivacyLog(self.path)
        log.record("write", {"path": "a.txt", "content": "SECRET-TEXT", "cmd": "echo SECRET"})
        raw = open(self.path).read()
        self.assertNotIn("SECRET", raw); self.assertIn("chars", raw)
    def test_retention_cleanup(self):
        now = [1_000_000.0]
        log = E.PrivacyLog(self.path, retention_days=14, clock=lambda: now[0])
        log.record("read", {})
        now[0] += 20 * 86400
        log.record("read", {})
        self.assertEqual(log.cleanup(), 1)
        # hash chain: pruned prefix leaves one anchor line + the
        # kept entry, and the chain still verifies
        self.assertEqual(len(open(self.path).readlines()), 2)
        self.assertEqual(log.verify()["status"], "ok")
    def test_crash_scrub(self):
        out = E.PrivacyLog.scrub_crash("key=abc123 pin: 9999 sk-12345678abcdef")
        self.assertNotIn("abc123", out); self.assertNotIn("9999", out)
        self.assertNotIn("abcdef", out)

class T04Elevation(unittest.TestCase):
    def test_elevated_target_reported(self):
        d = E.ElevationDetector(probe=lambda hwnd: True)
        r = d.check(123, "管理员: 终端")
        self.assertFalse(r["ok"]); self.assertEqual(r["error"], "target_window_elevated")
    def test_normal_and_unknown_pass(self):
        self.assertTrue(E.ElevationDetector(probe=lambda h: False).check(1)["ok"])
        r = E.ElevationDetector(probe=lambda h: None).check(1)
        self.assertTrue(r["ok"]); self.assertFalse(r["known"])
    def test_self_elevated_can_click(self):
        d = E.ElevationDetector(probe=lambda h: True, self_elevated=True)
        self.assertTrue(d.check(1)["ok"])
    def test_windows_probe_none_on_linux(self):
        if os.name != "nt":
            self.assertIsNone(E.windows_elevation_probe(0))

class T05HotSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(); self.path = os.path.join(self.dir, "s.json")
    def test_set_hot_and_backup(self):
        s = E.HotSettings(self.path, {"dark": False, "port": 1})
        s.set("dark", True)
        self.assertTrue(s.values["dark"])  # effective immediately
        s.set("port", 2)
        bak = json.load(open(self.path + ".bak"))
        self.assertEqual(bak["port"], 1)  # backup holds pre-change values
    def test_external_edit_reloaded(self):
        s = E.HotSettings(self.path, {"a": 1}); s.set("a", 1)
        with open(self.path, "w") as f: json.dump({"a": 99}, f)
        os.utime(self.path, (0, os.path.getmtime(self.path) + 2))
        self.assertTrue(s.reload_if_changed()); self.assertEqual(s.values["a"], 99)
    def test_restore_defaults_keeps_backup(self):
        s = E.HotSettings(self.path, {"a": 1}); s.set("a", 5)
        r = s.restore_defaults()
        self.assertEqual(s.values["a"], 1)
        self.assertEqual(json.load(open(r["backup"]))["a"], 5)

class T06SelfCheck(unittest.TestCase):
    def test_reports_broken_channels(self):
        srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1)
        port = srv.getsockname()[1]
        try:
            r = E.SelfCheck({"up": E.tcp_probe("127.0.0.1", port),
                             "down": E.tcp_probe("127.0.0.1", 1, timeout=0.3),
                             "boom": lambda: 1 / 0}).run()
        finally:
            srv.close()
        self.assertFalse(r["ok"]); self.assertTrue(r["channels"]["up"]["ok"])
        self.assertEqual(sorted(r["broken"]), ["boom", "down"])

class T07PreciseClick(unittest.TestCase):
    def test_map_back_math(self):
        p = E.PreciseClick(zoom=3)
        box = p.crop_box(960, 540, 1920, 1080)
        self.assertEqual(box, (880, 480, 1040, 600))
        self.assertEqual(p.map_back(box, 240, 180), (960, 540))
    def test_refine_moves_to_found_point(self):
        p = E.PreciseClick(zoom=2)
        r = p.refine(500, 500, 1920, 1080, lambda box, z: (200, 160))
        self.assertTrue(r["refined"]); self.assertEqual((r["x"], r["y"]), (520, 520))
    def test_fallbacks(self):
        p = E.PreciseClick(enabled=False)
        self.assertFalse(p.refine(1, 2, 100, 100, lambda b, z: (0, 0))["refined"])
        p2 = E.PreciseClick()
        self.assertEqual(p2.refine(50, 50, 1920, 1080, lambda b, z: None)["reason"],
                         "not_found_in_crop")

class FakeCursor:
    def __init__(self): self.pos = (7, 7); self.history = []
    def get(self): return self.pos
    def set(self, x, y): self.pos = (x, y); self.history.append((x, y))

class T08PointerLease(unittest.TestCase):
    def test_cursor_restored_after_click_and_on_error(self):
        c = FakeCursor(); lease = E.PointerLease(c)
        lease.click(100, 200, lambda x, y: "done")
        self.assertEqual(c.pos, (7, 7))
        with self.assertRaises(RuntimeError):
            lease.click(1, 1, lambda x, y: (_ for _ in ()).throw(RuntimeError()))
        self.assertEqual(c.pos, (7, 7))
    def test_wait_user_idle(self):
        c = FakeCursor(); now = [0.0]
        def sleep(s):
            now[0] += s
            if now[0] < 1.0:
                c.pos = (int(now[0] * 10), 0)  # user still moving
        lease = E.PointerLease(c, idle_seconds=1.0, clock=lambda: now[0], sleep=sleep)
        self.assertTrue(lease.wait_user_idle(max_wait=10))
        self.assertGreaterEqual(now[0], 1.9)  # waited past movement + idle

class T09StopHotkey(unittest.TestCase):
    def test_double_esc_stops_and_releases(self):
        released = []; now = [100.0]
        h = E.StopHotkey(release_keys=lambda: released.append(1), clock=lambda: now[0])
        h.hold("ctrl")
        self.assertFalse(h.on_key("esc")); self.assertFalse(h.stopped())
        now[0] += 0.4
        self.assertTrue(h.on_key("esc")); self.assertTrue(h.stopped())
        self.assertEqual(released, [1]); self.assertEqual(h.held, set())
    def test_slow_esc_no_stop(self):
        now = [0.0]; h = E.StopHotkey(clock=lambda: now[0])
        h.on_key("esc"); now[0] += 2.0
        self.assertFalse(h.on_key("esc")); self.assertFalse(h.stopped())

class T12BoundKey(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "keys.json")
    def test_key_bound_to_origin(self):
        s = E.BoundKeyStore(self.path)
        k = s.issue("agent", "100.64.0.1")
        self.assertTrue(s.verify("agent", k, "100.64.0.1"))
        self.assertFalse(s.verify("agent", k, "evil.example"))  # does not follow
        self.assertFalse(s.verify("agent", "wrong", "100.64.0.1"))
    def test_tombstone_revoke(self):
        s = E.BoundKeyStore(self.path)
        k = s.issue("agent", "o1"); s.revoke("agent")
        self.assertTrue(s.is_tombstoned("agent"))
        self.assertFalse(s.verify("agent", k, "o1"))
        # tombstone survives reload (env copy cannot resurrect)
        self.assertTrue(E.BoundKeyStore(self.path).is_tombstoned("agent"))

class T13Budget(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "costs.jsonl")
    def test_unknown_model_priced_at_max(self):
        b = E.BudgetLedger(self.path, prices={"cheap": 0.001, "dear": 0.01})
        self.assertEqual(b.price_of("mystery"), 0.01)
    def test_daily_cap_blocks(self):
        b = E.BudgetLedger(self.path, daily_cap=0.05, prices={"m": 0.01})
        self.assertTrue(b.check("m", 1000)["ok"])       # 0.01
        b.record("m", 4000)                              # spent 0.04
        self.assertFalse(b.check("m", 2000)["ok"])       # +0.02 > cap
        self.assertTrue(b.check("m", 500)["ok"])         # +0.005 fits
    def test_no_cap_always_ok(self):
        b = E.BudgetLedger(self.path, daily_cap=0, prices={"m": 1})
        self.assertTrue(b.check("m", 10**9)["ok"])

class T14Replay(unittest.TestCase):
    def test_default_off_stores_nothing(self):
        r = E.ReplayBuffer()
        self.assertFalse(r.push(b"frame")); self.assertIsNone(r.look_back(0))
    def test_look_back_and_eviction(self):
        now = [100.0]
        r = E.ReplayBuffer(enabled=True, max_seconds=20, max_bytes=10,
                           clock=lambda: now[0])
        r.push(b"AAAA"); now[0] += 5; r.push(b"BBBB")
        self.assertEqual(r.look_back(5), b"AAAA")
        now[0] += 30; r.push(b"CCCC")  # old frames evicted by age
        self.assertEqual(r.look_back(0), b"CCCC")
        self.assertLessEqual(r.size_bytes, 10)

class T15Speculative(unittest.TestCase):
    def test_only_reversible_runs_early(self):
        done = []
        q = E.SpeculativeQueue(lambda s: done.append(s) or s)
        q.add("open_app", reversible=True)
        q.add("send_message", reversible=False)
        q.run_reversible_now()
        self.assertEqual(done, ["open_app"])
        self.assertEqual(len(q.pending), 1)
    def test_cancel_phrase_voids_pending_keeps_executed(self):
        done = []
        q = E.SpeculativeQueue(lambda s: done.append(s) or s)
        q.add("open_app", True); q.add("delete_file", False)
        q.run_reversible_now()
        r = q.on_user_speech("不对，先别删")
        self.assertEqual(r["cancelled"], 1)
        q.confirm_all()
        self.assertEqual(done, ["open_app"])  # delete never ran

if __name__ == "__main__":
    unittest.main(verbosity=2)
