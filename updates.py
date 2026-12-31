"""Release discovery for the desktop application."""
import json
from pathlib import Path
import re
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent
REPO = "aiocy/Session-Workbench"
RELEASES = f"https://github.com/{REPO}/releases"
VERSION_PATTERN = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


def version_tuple(version):
    match = VERSION_PATTERN.fullmatch(version)
    return tuple(map(int, match.groups())) if match else ()


def version():
    with (ROOT / "src-tauri" / "tauri.conf.json").open(encoding="utf-8-sig") as handle:
        return json.load(handle)["version"]


def read_latest():
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases/latest",
        headers={"Accept":"application/vnd.github+json","User-Agent":"Session-Workbench"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.load(res)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise ValueError(f"无法检查 GitHub 更新（HTTP {exc.code}）") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ValueError("无法连接 GitHub，请稍后重试") from exc


def check():
    current = version()
    release = read_latest()
    if not release:
        return {"current":current,"latest":"","available":False,"url":"","notes":""}
    tag = release.get("tag_name","")
    latest = version_tuple(tag)
    if not latest:
        raise ValueError("GitHub Release 的版本号格式无效")
    prefix = f"{RELEASES}/download/{tag}/"
    asset = next((a for a in release.get("assets",[]) if isinstance(a.get("name"),str)
        and a["name"].endswith("x64-setup.exe") and str(a.get("browser_download_url","")).startswith(prefix)),None)
    available = latest > version_tuple(current)
    return dict(current=current,latest=tag.removeprefix("v"),available=available,
                url=asset["browser_download_url"] if asset else f"{RELEASES}/tag/{tag}",
                notes=(release.get("body") or "")[:6000])
