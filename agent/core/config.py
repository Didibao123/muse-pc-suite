"""Configuration: hot settings + schema validation / last-good recovery.
Moved verbatim from enhancements.py / enhancements2.py; behavior unchanged."""
import json, math, os, shutil

# ---------- 5. Hot settings + restore defaults + backup-before-change ----------
class HotSettings:
    def __init__(self, path, defaults):
        self.path, self.defaults = path, dict(defaults)
        self.values = self._load()
        self._mtime = self._stat()

    def _stat(self):
        try:
            return os.path.getmtime(self.path)
        except OSError:
            return None

    def _load(self):
        vals = dict(self.defaults)
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    vals.update(loaded)
            except Exception:
                pass  # corrupt settings file -> defaults, never crash
        return vals

    def reload_if_changed(self):
        m = self._stat()
        if m != self._mtime:
            self.values = self._load(); self._mtime = m
            return True
        return False

    def _backup(self):
        if os.path.exists(self.path):
            bak = self.path + ".bak"
            shutil.copyfile(self.path, bak)
            return bak
        return None

    def set(self, key, value):
        bak = self._backup()
        self.values[key] = value
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.values, f, ensure_ascii=False, indent=2)
        self._mtime = self._stat()  # hot: effective immediately, no restart
        return {"ok": True, "backup": bak, "value": self.values[key]}

    def restore_defaults(self):
        bak = self._backup()
        self.values = dict(self.defaults)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.values, f, ensure_ascii=False, indent=2)
        self._mtime = self._stat()
        return {"ok": True, "backup": bak, "values": dict(self.values)}

CONFIG_SCHEMA = {
    "bind_host": (str, "必须是字符串"),
    "port": (int, "必须是整数端口"),
    "allowedRoots": (list, "必须是路径数组"),
    "permissions": (dict, "必须是权限对象"),
    "confirm_required_for": (list, "必须是数组"),
    "update_policy": (str, "必须是 notify_only 或 disabled"),
    "allow_public_bind": (bool, "必须是布尔"),
}

PERMISSION_KEYS = {"read", "write", "shell", "gui", "unsafe"}

def validate_config(cfg):
    errors = []
    if not isinstance(cfg, dict):
        return ["config: 必须是 JSON 对象"]
    for key, (typ, msg) in CONFIG_SCHEMA.items():
        if key in cfg and not isinstance(cfg[key], typ):
            errors.append(f"{key}: {msg}")
    if isinstance(cfg.get("port"), bool):
        errors.append("port: 必须是整数端口")
    elif isinstance(cfg.get("port"), int) and not (1 <= cfg["port"] <= 65535):
        errors.append("port: 超出 1-65535")
    ttl = cfg.get("confirmation_ttl_seconds")
    if ttl is not None and (isinstance(ttl, bool)
                            or not isinstance(ttl, (int, float))
                            or not math.isfinite(ttl) or ttl <= 0):
        errors.append("confirmation_ttl_seconds: 必须是正数")
    if "key_file" in cfg and not isinstance(cfg["key_file"], str):
        errors.append("key_file: 必须是字符串路径")
    for field in ("device_name", "device_id"):
        if cfg.get(field) is not None \
                and not isinstance(cfg[field], str):
            errors.append(f"{field}: 必须是字符串")
    confirm_for = cfg.get("confirm_required_for")
    if isinstance(confirm_for, list):
        for item in confirm_for:
            if item not in PERMISSION_KEYS:
                errors.append(f"confirm_required_for: 未知权限项 {item!r}")
    for section in ("budget", "replay", "bound_keys", "pairing", "precise_click",
                    "remote_approval", "connector", "agent_tasks"):
        if section in cfg and not isinstance(cfg[section], dict):
            errors.append(f"{section}: 必须是对象")
    # Strict bools: the string "false" is truthy and must never switch a
    # feature/permission on. Non-bool here = config error -> last-good.
    if "dry_run" in cfg and not isinstance(cfg["dry_run"], bool):
        errors.append("dry_run: 必须是布尔")
    for section in ("replay", "bound_keys", "pairing", "precise_click",
                    "remote_approval"):
        sec = cfg.get(section)
        if isinstance(sec, dict) and "enabled" in sec \
                and not isinstance(sec["enabled"], bool):
            errors.append(f"{section}.enabled: 必须是布尔")
    budget = cfg.get("budget")
    if isinstance(budget, dict):
        for cap in ("daily_cap", "total_cap"):
            v = budget.get(cap)
            if v is not None and (isinstance(v, bool)
                                  or not isinstance(v, (int, float))
                                  or not math.isfinite(v) or v < 0):
                errors.append(f"budget.{cap}: 必须是非负有限数（NaN 会让上限失效）")
        prices = budget.get("prices")
        if prices is not None:
            if not isinstance(prices, dict):
                errors.append("budget.prices: 必须是对象")
            else:
                for model, v in prices.items():
                    if (isinstance(v, bool) or not isinstance(v, (int, float))
                            or not math.isfinite(v) or v < 0):
                        errors.append(f"budget.prices.{model}: 必须是非负有限数")
    connector = cfg.get("connector")
    if isinstance(connector, dict):
        if connector.get("mode") not in (None, "off", "lan", "public"):
            errors.append("connector.mode: 只允许 off/lan/public")
        cport = connector.get("port")
        if cport is not None and (isinstance(cport, bool)
                                  or not isinstance(cport, int)
                                  or not (1 <= cport <= 65535)):
            errors.append("connector.port: 必须是 1-65535 整数端口")
        if "expose_on_main_port" in connector and not isinstance(
                connector["expose_on_main_port"], bool):
            errors.append("connector.expose_on_main_port: 必须是布尔")
    if cfg.get("shell_mode") not in (None, "sandbox", "direct"):
        errors.append("shell_mode: 只允许 sandbox/direct")
    if cfg.get("update_policy") not in (None, "notify_only", "disabled"):
        errors.append("update_policy: 只允许 notify_only/disabled，自动更新不支持")
    perms = cfg.get("permissions")
    if isinstance(perms, dict):
        for k, v in perms.items():
            if k not in PERMISSION_KEYS:
                errors.append(f"permissions.{k}: 未知权限项")
            elif not isinstance(v, bool):
                errors.append(f"permissions.{k}: 必须是布尔")
    roots = cfg.get("allowedRoots")
    if isinstance(roots, list):
        if not roots:
            errors.append("allowedRoots: 不能为空")
        elif any(not isinstance(r, str) or not r for r in roots):
            errors.append("allowedRoots: 每项必须是非空字符串路径")
    return errors

class ConfigGuard:
    """Load config; on validation failure fall back to last-good copy and
    report the specific bad items. Valid configs refresh the last-good."""
    def __init__(self, path, defaults):
        self.path, self.defaults = path, defaults
        self.last_good_path = path + ".last-good"

    def load(self):
        if not os.path.exists(self.path):
            return dict(self.defaults), []
        try:
            with open(self.path, encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception as e:
            cfg, errors = None, [f"config: JSON 解析失败 {e}"]
        else:
            errors = validate_config(cfg)
        if not errors:
            merged = dict(self.defaults); merged.update(cfg)
            try:
                tmp = self.last_good_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False)
                os.replace(tmp, self.last_good_path)
            except OSError:
                pass  # last-good is a safety net, not worth crashing over
            return merged, []
        if os.path.exists(self.last_good_path):
            try:
                with open(self.last_good_path, encoding="utf-8") as f:
                    good = json.load(f)
                if not isinstance(good, dict) or validate_config(good):
                    raise ValueError("last-good invalid")
            except Exception:
                return dict(self.defaults), errors + [
                    "config: last-good 备份也已损坏，已回退默认配置"]
            merged = dict(self.defaults); merged.update(good)
            return merged, errors
        return dict(self.defaults), errors
