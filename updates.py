"""Release discovery for the desktop application."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import urllib.parse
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


def release_details():
    current = version()
    release = read_latest()
    if not release:
        return {"current":current,"latest":"","available":False,"size":0,"notes":""}, None
    tag = release.get("tag_name","")
    latest = version_tuple(tag)
    if not latest:
        raise ValueError("GitHub Release 的版本号格式无效")
    asset = next((a for a in release.get("assets",[]) if valid_asset(a, tag)),None)
    return dict(current=current,latest=tag.removeprefix("v"),available=latest>version_tuple(current),
                size=asset["size"] if asset else 0, notes=(release.get("body") or "")[:6000]), asset


def valid_asset(asset, tag):
    if not isinstance(asset,dict):
        return False
    name=asset.get("name","")
    url=urllib.parse.urlsplit(asset.get("browser_download_url",""))
    return (isinstance(name,str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]*x64-setup\.exe",name))
            and url.scheme=="https" and url.netloc=="github.com"
            and urllib.parse.unquote(url.path)==f"/{REPO}/releases/download/{tag}/{name}"
            and isinstance(asset.get("size"),int) and asset["size"]>0
            and bool(re.fullmatch(r"sha256:[a-fA-F0-9]{64}",asset.get("digest") or "")))


def check():
    return release_details()[0]


def downloads_folder():
    if os.name=="nt":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                folder,_=winreg.QueryValueEx(key,"{374DE290-123F-4565-9164-39C4925E467B}")
            return Path(os.path.expandvars(folder))
        except OSError:
            pass
    return Path.home()/"Downloads"


class Download:
    def __init__(self):
        self.lock=threading.Lock()
        self.state={"status":"idle","received":0,"total":0}

    def status(self):
        with self.lock:
            return self.state.copy()

    def start(self,latest):
        with self.lock:
            if self.state["status"] not in ("checking","downloading"):
                self.state=dict(status="checking",received=0,total=0,version=latest)
                threading.Thread(target=self._run,args=(latest,),daemon=True).start()
            return self.state.copy()

    def _run(self,latest):
        try:
            info,asset=release_details()
            if not info["available"] or info["latest"]!=latest or not asset:
                raise ValueError("安装包已变动或缺少校验值，请重新检查更新")
            folder=downloads_folder()
            folder.mkdir(parents=True,exist_ok=True)
            with self.lock:
                self.state.update(status="downloading",total=asset["size"])
            path=download_verified(asset,folder,self._progress)
        except ValueError as exc:
            with self.lock:
                self.state.update(status="error",error=str(exc))
        except OSError:
            with self.lock:
                self.state.update(status="error",error="下载或写入失败，请检查网络和下载目录后重试")
        else:
            with self.lock:
                self.state.update(status="ready",path=str(path))

    def _progress(self, size):
        with self.lock:
            self.state["received"]=size

    def show_file(self):
        state=self.status()
        if state["status"]!="ready" or not Path(state["path"]).is_file():
            raise ValueError("找不到下载完成的安装包")
        subprocess.Popen(["explorer.exe","/select,"+state["path"]])


class ReleaseRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,newurl):
        url=urllib.parse.urlsplit(newurl)
        if url.scheme!="https" or url.netloc not in ("github.com","release-assets.githubusercontent.com",
                                                     "objects.githubusercontent.com"):
            raise ValueError("安装包下载地址不受支持")
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def download_verified(asset,folder,progress):
    checksum=asset["digest"].split(":",1)[1].lower()
    destination=folder/asset["name"]
    if destination.is_file():
        with destination.open("rb") as existing:
            if hashlib.file_digest(existing,"sha256").hexdigest()==checksum:
                progress(asset["size"])
                return destination
        destination=destination.with_name(destination.stem+"-"+checksum[:8]+".exe")
    fd,name=tempfile.mkstemp(prefix=".session-workbench-",suffix=".part",dir=folder)
    temp=Path(name)
    try:
        digest=hashlib.sha256()
        size=0
        request=urllib.request.Request(asset["browser_download_url"],headers={"User-Agent":"Session-Workbench"})
        with os.fdopen(fd,"wb") as file, urllib.request.build_opener(ReleaseRedirect()).open(request,timeout=25) as response:
            while block:=response.read(256*1024):
                size+=len(block)
                if size>asset["size"]:
                    raise ValueError("安装包大小与发布记录不符")
                digest.update(block)
                file.write(block)
                progress(size)
        if size!=asset["size"] or digest.hexdigest()!=checksum:
            raise ValueError("安装包校验失败，请重新下载")
        if destination.exists():
            raise ValueError("下载目录已有同名文件，请移走后重试")
        temp.rename(destination)
        return destination
    finally:
        temp.unlink(missing_ok=True)


download=Download()
