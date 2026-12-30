"""Update check (item 43): compare local version with GitHub Releases.

Notify-only by design (update_policy): never downloads or installs
anything; the user decides. No repository yet -> check reports
"not_configured" honestly instead of pretending.
"""
import json, re, urllib.request

CURRENT_VERSION = "0.9"


def parse_version(text):
    parts = re.findall(r"\d+", str(text or ""))
    return tuple(int(p) for p in parts[:3]) or (0,)


def is_newer(remote, local=CURRENT_VERSION):
    return parse_version(remote) > parse_version(local)


def check_update(repo, fetcher=None, local=CURRENT_VERSION):
    """repo like 'owner/name'. Returns status dict, never raises."""
    if not repo or "/" not in str(repo):
        return {"ok": False, "status": "not_configured",
                "detail": "尚未配置 GitHub 仓库，无法检查更新；"
                          "仓库发布后在设置里填 owner/name 即可。",
                "current": local}
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        if fetcher is not None:
            data = fetcher(url)
        else:
            req = urllib.request.Request(
                url, headers={"Accept": "application/vnd.github+json",
                              "User-Agent": "muse-pc-suite"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
    except Exception as e:
        return {"ok": False, "status": "check_failed",
                "detail": f"检查更新失败（网络或仓库问题）：{e}。"
                          "不影响正常使用，稍后再试。",
                "current": local}
    tag = str(data.get("tag_name") or "")
    if is_newer(tag, local):
        return {"ok": True, "status": "update_available",
                "current": local, "latest": tag,
                "url": data.get("html_url") or "",
                "detail": f"有新版本 {tag}（当前 {local}）。"
                          "更新不会自动安装，请到发布页下载后"
                          "覆盖安装，配置与令牌会保留。"}
    return {"ok": True, "status": "up_to_date", "current": local,
            "latest": tag or local,
            "detail": f"已是最新版本（{local}）。"}
