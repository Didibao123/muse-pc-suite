"""Round-2 (18-31) behavior tests. Run: python3 test_round2.py"""
import base64, hashlib, io, json, os, subprocess, sys, tempfile, time
import socket, unittest, urllib.request, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import enhancements2 as e2

class T19Deploy(unittest.TestCase):
    def test_deploy_backup_rollback_preserves_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, tgt = os.path.join(tmp, "src"), os.path.join(tmp, "agent")
            os.makedirs(src); os.makedirs(tgt)
            open(os.path.join(tgt, "agent.py"), "w").write("old")
            open(os.path.join(tgt, "config.json"), "w").write('{"mine":1}')
            open(os.path.join(src, "agent.py"), "w").write("new")
            d = e2.Deployer(tgt)
            r = d.deploy(src, "0.9")
            self.assertTrue(r["ok"] and r["backup"])
            self.assertEqual(open(os.path.join(tgt, "agent.py")).read(), "new")
            self.assertEqual(open(os.path.join(tgt, "config.json")).read(), '{"mine":1}')
            self.assertEqual(d.current_version(), "0.9")
            rb = d.rollback()
            self.assertTrue(rb["ok"])
            self.assertEqual(open(os.path.join(tgt, "agent.py")).read(), "old")
            self.assertEqual(open(os.path.join(tgt, "config.json")).read(), '{"mine":1}')

class T20Acceptance(unittest.TestCase):
    def test_windows_checks_pending_not_fake_pass(self):
        r = e2.default_acceptance().run()
        self.assertEqual(r["checks"]["pointer_hook"]["status"],
                         "pending_real_machine" if os.name != "nt" else
                         r["checks"]["pointer_hook"]["status"])
        self.assertEqual(r["summary"]["fail"], 0)

class T21Dpi(unittest.TestCase):
    def test_scales_and_negative_monitor(self):
        layout = e2.DisplayLayout([
            {"x": 0, "y": 0, "w": 2560, "h": 1440, "scale": 1.25},
            {"x": -1920, "y": 0, "w": 1920, "h": 1080, "scale": 1.0}])
        # 125%: physical 1250 -> logical 1000, roundtrip
        self.assertEqual(layout.physical_to_logical(1250, 625), (1000, 500))
        self.assertEqual(layout.logical_to_physical(1000, 500), (1250, 625))
        # negative-coordinate secondary
        self.assertEqual(layout.physical_to_logical(-960, 540), (-960, 540))
        self.assertEqual(layout.screenshot_point_to_click(480, 270, 960, 540, 1),
                         (-960, 540))
        # 150%
        l150 = e2.DisplayLayout([{"x": 0, "y": 0, "w": 3840, "h": 2160, "scale": 1.5}])
        self.assertEqual(l150.physical_to_logical(1500, 750), (1000, 500))

class T22Watchdog(unittest.TestCase):
    def test_restart_and_alert(self):
        state = {"healthy": False, "starts": 0, "alerts": []}
        w = e2.Watchdog(lambda: state["healthy"],
                        lambda: state.__setitem__("starts", state["starts"] + 1),
                        alert=state["alerts"].append, fail_threshold=2, alert_after=3)
        self.assertEqual(w.tick()["action"], "wait")
        self.assertEqual(w.tick()["action"], "restart")
        for _ in range(4):
            w.tick()
        self.assertEqual(state["starts"], 3)
        self.assertTrue(state["alerts"])  # 3 restarts/hour -> alert
        state["healthy"] = True
        self.assertTrue(w.tick()["healthy"])

class T23RegionCompress(unittest.TestCase):
    def test_crop_and_shrink(self):
        from PIL import Image
        img = Image.new("RGB", (2000, 1000), (200, 30, 30))
        for x in range(0, 2000, 7):  # noise so JPEG has something to compress
            for y in range(0, 1000, 7):
                img.putpixel((x, y), (x % 256, y % 256, 128))
        buf = io.BytesIO(); img.save(buf, "PNG")
        out, info = e2.crop_and_compress(buf.getvalue(), region=(100, 100, 800, 400),
                                         max_width=400, quality=50)
        self.assertEqual(info["size"], (400, 200))
        self.assertLess(info["bytes"], info["orig_bytes"])
        with self.assertRaises(ValueError):
            e2.crop_and_compress(buf.getvalue(), region=(5000, 5000, 10, 10))

class T24UiaRouter(unittest.TestCase):
    def test_uia_first_screenshot_fallback(self):
        calls = []
        r = e2.UiaRouter(lambda t: {"el": t} if t == "保存" else None,
                         lambda t: (10, 20) if t == "图标" else None,
                         lambda el: calls.append(("uia", el)) or "clicked",
                         lambda x, y: calls.append(("xy", x, y)) or "clicked")
        self.assertEqual(r.click("保存")["route"], "uia")
        self.assertEqual(r.click("图标")["route"], "screenshot")
        self.assertFalse(r.click("不存在")["ok"])

class T25Undo(unittest.TestCase):
    def test_undo_executes_inverse_irreversible_refused(self):
        done = []
        u = e2.UndoStack(lambda a: done.append(a) or {"ok": True})
        inv = e2.inverse_for({"type": "write", "path": "/x"}, "old-content")
        self.assertTrue(u.record({"type": "write", "path": "/x"}, inv)["ok"])
        bad = u.record({"type": "pay"}, None)
        self.assertFalse(bad["ok"]); self.assertEqual(bad["flag"], "red")
        r = u.undo()
        self.assertTrue(r["ok"])
        self.assertEqual(done[0]["content"], "old-content")
        self.assertFalse(u.undo()["ok"])

class T26Metrics(unittest.TestCase):
    def test_snapshot_math(self):
        m = e2.Metrics()
        for i in range(10):
            m.record("exec", ok=i < 9, latency_ms=10 * (i + 1))
        s = m.snapshot()
        self.assertEqual(s["today_count"], 10)
        self.assertEqual(s["success_rate"], 0.9)
        self.assertEqual(s["latency_ms"]["max"], 100.0)

class T27AntiReplay(unittest.TestCase):
    def test_normal_expired_replay_bad_sig(self):
        now = [1_000_000.0]
        ar = e2.AntiReplay("secret-key", clock=lambda: now[0])
        h = ar.sign("/exec")
        self.assertTrue(ar.verify("/exec", h)["ok"])
        self.assertEqual(ar.verify("/exec", h)["error"], "replayed_nonce")
        old = ar.sign("/exec", timestamp=now[0] - 1000)
        self.assertEqual(ar.verify("/exec", old)["error"], "request_expired")
        forged = ar.sign("/exec"); forged["X-Signature"] = "0" * 64
        self.assertEqual(ar.verify("/exec", forged)["error"], "bad_signature")

class T28ConfigGuard(unittest.TestCase):
    def test_bad_config_falls_back_named_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "config.json")
            json.dump({"port": 8101, "permissions": {"read": True}}, open(path, "w"))
            g = e2.ConfigGuard(path, {"port": 1})
            cfg, errs = g.load()
            self.assertEqual((cfg["port"], errs), (8101, []))
            json.dump({"port": "abc", "permissions": {"fly": True},
                       "update_policy": "auto"}, open(path, "w"))
            cfg, errs = g.load()
            self.assertEqual(cfg["port"], 8101)  # last-good restored
            joined = " ".join(errs)
            self.assertIn("port", joined); self.assertIn("permissions.fly", joined)
            self.assertIn("update_policy", joined)

class T29PushToTalk(unittest.TestCase):
    def test_default_off_state_machine(self):
        heard = []
        ptt = e2.PushToTalk(recorder=lambda start: b"audio" if not start else b"",
                            asr=lambda a: "打开记事本", on_text=heard.append)
        self.assertFalse(ptt.press()["ok"])  # default off
        ptt.enabled = True
        self.assertTrue(ptt.press()["ok"])
        r = ptt.release()
        self.assertEqual(r["text"], "打开记事本")
        self.assertEqual(heard, ["打开记事本"])
        ptt.press(); ptt.cancel()
        self.assertEqual(ptt.state, "idle")

class T30Macro(unittest.TestCase):
    def test_record_save_replay_order_params(self):
        t = [100.0]
        rec = e2.MacroRecorder(clock=lambda: t[0])
        rec.start()
        rec.record({"type": "ui_click", "x": 1, "y": 2}); t[0] += 0.5
        rec.record({"type": "write", "path": "/a", "content": "hi"})
        steps = rec.stop()
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "macro.json"); rec.save(p)
            loaded = e2.MacroRecorder.load(p)
        played, slept = [], []
        e2.MacroRecorder.replay(loaded, lambda a: played.append(a) or {"ok": True},
                                sleep=slept.append)
        self.assertEqual([a["type"] for a in played], ["ui_click", "write"])
        self.assertEqual(played[0]["x"], 1)
        self.assertEqual(slept, [0.5])

class T31Bridge(unittest.TestCase):
    def test_text_file_checksum_and_cap(self):
        b = e2.Bridge(max_bytes=1024)
        payload = b.pack_text("你好 Muse")
        self.assertEqual(b.unpack(payload)["text"], "你好 Muse")
        tampered = dict(payload)
        tampered["data_b64"] = base64.b64encode(b"evil").decode()
        self.assertEqual(b.unpack(tampered)["error"], "checksum_mismatch")
        self.assertFalse(b.pack_text("x" * 2000)["ok"])
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "a.bin"); open(p, "wb").write(b"\x00\x01\x02")
            got = b.unpack(b.pack_file(p))
            self.assertEqual(got["data"], b"\x00\x01\x02")
            self.assertEqual(got["name"], "a.bin")

class T18WiringE2E(unittest.TestCase):
    """18: real HTTP requests through agent.py prove wiring is live."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-r2-")
        cls.root = os.path.join(cls.tmp, "root"); os.makedirs(cls.root)
        cfg = {"bind_host": "127.0.0.1", "port": (lambda sk: (sk.bind(("127.0.0.1",0)), sk.getsockname()[1], sk.close())[1])(socket.socket()),
               "allowedRoots": [cls.root],
               "permissions": {"read": True, "write": True, "shell": True,
                               "gui": True, "unsafe": False},
               "confirm_required_for": [],
               "key_file": os.path.join(cls.tmp, "key.txt")}
        cls.port = cfg["port"]
        cls.cfg_path = os.path.join(cls.tmp, "config.json")
        json.dump(cfg, open(cls.cfg_path, "w"))
        cls.audit = os.path.join(cls.tmp, "agent-audit.jsonl")
        env = dict(os.environ, MUSE_AGENT_CONFIG=cls.cfg_path,
                   MUSE_AGENT_AUDIT_FILE=cls.audit)
        cls.proc = subprocess.Popen([sys.executable, os.path.join(HERE, "agent.py")],
                                    env=env, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
        for _ in range(50):
            if os.path.exists(cfg["key_file"]):
                break
            time.sleep(0.1)
        cls.key = open(cfg["key_file"]).read().strip()
        for _ in range(50):
            try:
                cls.req("GET", "/health"); break
            except Exception:
                time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()

    @classmethod
    def req(cls, method, path, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{cls.port}" + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json", "X-Key": cls.key})
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_dry_run_write_not_executed(self):
        target = os.path.join(self.root, "dry.txt")
        s, r = self.req("POST", "/files/write",
                        {"path": target, "content": "x", "dry_run": True})
        self.assertTrue(r.get("dry_run"))
        self.assertFalse(os.path.exists(target))

    def test_click_guard_drift_rejected_in_path(self):
        # Audit P1: caller-supplied image pairs are untrusted (two
        # identical uploads used to pass); only a server-captured
        # screenshot_id frame can verify a click.
        before = base64.b64encode(bytes([100] * 9600)).decode()
        s, r = self.req("POST", "/ui/click",
                        {"x": 10, "y": 10, "guard": {
                            "window_before": "A", "window_now": "A",
                            "region_before_b64": before,
                            "region_now_b64": before}})
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "click_guard_untrusted_data")

    def test_privacy_log_no_content_and_metrics_and_undo(self):
        target = os.path.join(self.root, "note.txt")
        self.req("POST", "/files/write", {"path": target, "content": "v1"})
        self.req("POST", "/files/write", {"path": target, "content": "SECRET-TEXT-v2"})
        audit = open(self.audit, encoding="utf-8").read()
        self.assertNotIn("SECRET-TEXT-v2", audit)
        s, r = self.req("GET", "/metrics")
        self.assertTrue(r["ok"] and r["metrics"]["today_count"] >= 2)
        s, r = self.req("POST", "/undo", {})
        self.assertTrue(r["ok"])
        self.assertEqual(open(target).read(), "v1")

    def test_stop_blocks_write_resume_restores(self):
        self.req("POST", "/admin/stop", {"seconds": 30})
        s, r = self.req("POST", "/files/write",
                        {"path": os.path.join(self.root, "s.txt"), "content": "x"})
        self.assertEqual(s, 423)
        self.req("POST", "/admin/resume", {})
        s, r = self.req("POST", "/files/write",
                        {"path": os.path.join(self.root, "s.txt"), "content": "x"})
        self.assertTrue(r["ok"])

if __name__ == "__main__":
    unittest.main(verbosity=1)
