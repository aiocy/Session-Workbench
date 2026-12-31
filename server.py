"""Local conversation workbench. Start with Python 3.10 or later."""
import argparse
import collections
from contextlib import contextmanager
import functools
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import queue
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

import adapters
import agy_write
import message_sync
import updates

ROOT = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(32)
READER = ROOT / "reader" / "dist"
LOCK = threading.RLock()
CATALOG = None
CACHE = collections.OrderedDict()


def catalog(fresh=False):
    global CATALOG
    if fresh or CATALOG is None:
        with LOCK:
            CATALOG = adapters.Catalog()
            CACHE.clear()
    return CATALOG


def get_view(key, version):
    data = catalog()
    item = data.entries.get(key)
    if not item:
        raise ValueError("会话不存在")
    version = version or item.get("version", "")
    if version and version not in {v["id"] for v in data.by_thread[item["id"]]}:
        raise ValueError("该文件版本不属于选定会话")
    cache_key = (key, version)
    with LOCK:
        if cache_key not in CACHE:
            rows, issues = adapters.read_codex(data,item,version) if item["harness"] == "codex" else adapters.read_agy(item)
            if len(CACHE) >= 3:
                CACHE.popitem(last=False)
            CACHE[cache_key] = (rows, issues, data.lineage(key,version))
        CACHE.move_to_end(cache_key)
        return item, version, CACHE[cache_key]


def data_dir():
    return Path(os.environ.get("SESSION_WORKBENCH_DATA") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SessionWorkbench")


@contextmanager
def drafts():
    location=data_dir()
    location.mkdir(parents=True,exist_ok=True)
    db = sqlite3.connect(location/"drafts.sqlite",timeout=8)
    db.execute("""create table if not exists edits(
               scope text, row_key text, value text, hidden integer not null default 0,
               primary key(scope,row_key))""")
    db.execute("""create table if not exists cutoffs(
               scope text primary key,row_key text not null)""")
    try:
        with db:
            yield db
    finally:
        db.close()


def draft_rows(scope, rows, show_hidden=False):
    with drafts() as db:
        edits = {k:(v,h) for k,v,h in db.execute("select row_key,value,hidden from edits where scope=?", (scope,))}
        cut = db.execute("select row_key from cutoffs where scope=?", (scope,)).fetchone()
    present = {r["key"] for r in rows}
    cutoff = cut[0] if cut and cut[0] in present else ""
    passed = False
    visible = []
    for original in rows:
        k = original["key"]
        if k in edits or passed:
            value, deleted = edits.get(k,(None,0))
            row = dict(original, text=original["text"] if value is None else value,
                       edited=value is not None, hidden=bool(deleted) or passed, past_cut=passed)
        else:
            row = original
        if show_hidden or not row.get("hidden"):
            visible.append(row)
        if k == cutoff:
            passed = True
    return visible, cutoff


def update_draft(scope, target, action, data):
    with drafts() as db:
        if action == "edit":
            value = data.get("text")
            if not isinstance(value,str) or len(value)>500_000:
                raise ValueError("编辑文本须小于 50 万字符")
            db.execute("""insert into edits(scope,row_key,value) values(?,?,?)
                       on conflict(scope,row_key) do update set value=excluded.value""",(scope,target,value))
        elif action == "hide":
            db.execute("""insert into edits(scope,row_key,hidden) values(?,?,1)
                       on conflict(scope,row_key) do update set hidden=1""",(scope,target))
        elif action == "restore":
            db.execute("delete from edits where scope=? and row_key=?",(scope,target))
        elif action == "cut":
            db.execute("insert or replace into cutoffs values(?,?)",(scope,target))
        elif action == "uncut":
            db.execute("delete from cutoffs where scope=?",(scope,))
        else:
            raise ValueError("未知操作")


def bulk_visibility(scope, target_keys, rows, hide):
    if not isinstance(target_keys,list) or not target_keys or len(target_keys)>30000:
        raise ValueError("请选择要处理的记录，单次最多 30,000 条")
    if any(not isinstance(key,str) for key in target_keys):
        raise ValueError("批量操作含无效的记录 ID")
    selected=set(target_keys)
    if not selected.issubset({row["key"] for row in rows}):
        raise ValueError("部分记录已变化，请刷新后重选")
    with drafts() as db:
        if hide:
            db.executemany("""insert into edits(scope,row_key,hidden) values(?,?,1)
                           on conflict(scope,row_key) do update set hidden=1""",
                           ((scope,key) for key in selected))
        else:
            db.executemany("update edits set hidden=0 where scope=? and row_key=?",
                           ((scope,key) for key in selected))
            db.execute("delete from edits where scope=? and hidden=0 and value is null",(scope,))
    return len(selected)


def native_codex(item, row, action):
    if item["harness"]!="codex" or not row.get("turn") or row["kind"]!="assistant":
        raise ValueError("请选择一个有轮次 ID 的 Codex AI 回复")
    params={"threadId":item["id"],"lastTurnId":row["turn"],"excludeTurns":True}
    method="thread/fork"
    if action=="native-revert":
        if item.get("mode")!="paginated":
            raise ValueError("原生截断仅支持 Codex 分页会话")
        projection=next(iter(sorted(adapters.CODEX.glob("thread_history_*.sqlite"),reverse=True)),None)
        if not projection:
            raise ValueError("找不到 Codex 轮次数据库")
        turns=list(adapters.db_rows(projection,
                   "select turn_id,status from thread_turns where thread_id=? order by rollout_ordinal",
                   (item["id"],)))
        current=next((i for i,t in enumerate(turns) if t["turn_id"]==row["turn"]),-1)
        if current<0 or current+1>=len(turns):
            raise ValueError("选定轮次之后没有可截断的轮次")
        if any(str(t["status"]).lower() in ("inprogress","in_progress","running") for t in turns):
            raise ValueError("请等待 Codex 结束当前回复")
        params={"threadId":item["id"],"beforeTurnId":turns[current+1]["turn_id"]}
        method="thread/revert"
    codex = os.environ.get("CODEX_EXE") or shutil.which("codex.exe")
    if not codex:
        installed = sorted((Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI/Codex/bin").glob("*/codex.exe"),
                           key=lambda p:p.stat().st_mtime, reverse=True)
        codex = str(installed[0]) if installed else ""
    if not codex:
        raise ValueError("找不到 codex.exe，亦可通过 CODEX_EXE 指定")
    stdout = queue.Queue()
    with subprocess.Popen([codex,"app-server","--listen","stdio://"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, text=True, encoding="utf-8", bufsize=1,
                          creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0)) as proc:
        def receive():
            for line in proc.stdout:
                stdout.put(adapters.safe_json(line))
            stdout.put(None)
        threading.Thread(target=receive,daemon=True).start()
        def send(obj):
            proc.stdin.write(json.dumps(obj)+"\n")
            proc.stdin.flush()
        def call(msg_id, method, params):
            import time
            send(dict(id=msg_id,method=method,params=params))
            deadline = time.monotonic()+30
            while time.monotonic() < deadline:
                try:
                    message = stdout.get(timeout=max(.01,deadline-time.monotonic()))
                except queue.Empty:
                    break
                if message is None:
                    raise ValueError("Codex App Server 提前退出")
                if message.get("id") == msg_id:
                    if "error" in message:
                        raise ValueError(adapters.show(message["error"]))
                    return message.get("result",{})
            raise ValueError("Codex 请求超时，请先刷新会话列表再重试")
        try:
            call(1,"initialize",{"clientInfo":{"name":"session_workbench","version":"1.0.0"},
                                 "capabilities":{"experimentalApi":True}})
            send({"method":"initialized"})
            if action=="native-revert":
                call(2,"thread/resume",{"threadId":item["id"],"excludeTurns":True})
            result = call(3,method,params)
            return result.get("thread",{}).get("id","")
        finally:
            proc.terminate()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, payload, status=200, kind="application/json; charset=utf-8", attachment=False):
        if not isinstance(payload,bytes):
            payload=json.dumps(payload,ensure_ascii=False).encode("utf-8","replace")
        self.send_response(status)
        self.send_header("Content-Type",kind)
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if attachment:
            self.send_header("Content-Disposition",'attachment; filename="conversation.jsonl"')
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.handle_call(False)

    def do_POST(self):
        self.handle_call(True)

    def handle_call(self, post):
        try:
            url = urlsplit(self.path)
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send({"error":"Invalid host"},403)
                return
            if not post and (READER/"index.html").is_file() and (url.path=="/" or url.path.startswith("/assets/")):
                requested=READER/("index.html" if url.path=="/" else url.path.lstrip("/"))
                if requested.resolve().is_relative_to(READER.resolve()) and requested.is_file():
                    mime=mimetypes.guess_type(requested.name)[0] or "application/octet-stream"
                    self.send(requested.read_bytes(),kind=mime+"; charset=utf-8")
                    return
            if not hmac.compare_digest(self.headers.get("X-Workbench-Token",""),TOKEN):
                self.send({"error":"请通过启动器打开此页面"},403)
                return
            q=parse_qs(url.query)
            def param(name, default=""):
                return q.get(name,[default])[0]
            if url.path=="/api/catalog":
                current=catalog(param("refresh")=="1")
                self.send(dict(items=list(current.entries.values()),projects=list(current.projects.values()),issues=current.issues))
                return
            if url.path=="/api/update" and not post:
                self.send(updates.check())
                return
            if url.path=="/api/update/download":
                if post:
                    length=int(self.headers.get("Content-Length","0"))
                    if not 0<length<=1024:
                        raise ValueError("下载请求无效")
                    latest=adapters.safe_json(self.rfile.read(length)).get("version","")
                    if not isinstance(latest,str) or not updates.version_tuple(latest):
                        raise ValueError("请先检查更新")
                    self.send(updates.download.start(latest))
                else:
                    self.send(updates.download.status())
                return
            if url.path=="/api/update/show" and post:
                updates.download.show_file()
                self.send({"ok":True})
                return
            item,version,(rows,issues,lineage)=get_view(param("key"),param("version"))
            scope=item["key"]+"@"+version
            if url.path=="/api/action" and post:
                size=int(self.headers.get("Content-Length",0))
                if size<1 or size>2_500_000:
                    raise ValueError("请求大小无效")
                obj=adapters.safe_json(self.rfile.read(size))
                target=obj.get("target","")
                action=obj.get("action")
                if action in ("bulk-hide","bulk-unhide"):
                    count=bulk_visibility(scope,obj.get("targets"),rows,action=="bulk-hide")
                    self.send({"ok":True,"count":count})
                    return
                row=next((r for r in rows if r["key"]==target),None)
                if action!="uncut" and not row:
                    raise ValueError("该条目已不存在，请刷新")
                if action in ("native-fork","native-revert"):
                    if version!=item.get("version") or not target.startswith("c:item:"):
                        raise ValueError("原生操作仅支持当前版本的分页轮次")
                    result=native_codex(item,row,action)
                    catalog(True)
                    self.send({"thread":result})
                    return
                if action=="native-agy-cut":
                    if item["harness"]!="agy" or row["kind"]!="assistant" or not row["turn"].isdigit():
                        raise ValueError("请选择 Antigravity 的完整 AI 回复")
                    with LOCK:
                        backup=agy_write.truncate(adapters.AGY,item["id"],int(row["turn"]),data_dir()/"backups")
                        catalog(True)
                    self.send({"backup":backup})
                    return
                if action=="native-edit":
                    replacement=obj.get("text")
                    if row["kind"] not in ("assistant","user") or not isinstance(replacement,str) or not replacement.strip() or len(replacement)>500_000:
                        raise ValueError("只支持写回非空的单条文本消息")
                    with LOCK:
                        if item["harness"]=="agy" and row["turn"].isdigit():
                            backup=message_sync.sync_agy(adapters.AGY,item["id"],int(row["turn"]),row["kind"],
                                row["text"],replacement,data_dir()/"backups")
                        elif version==item.get("version") and target.startswith("c:item:"):
                            backup=message_sync.sync_codex(adapters.CODEX,item["id"],row["turn"],
                                row["raw"]["id"],row["kind"],row["text"],replacement,data_dir()/"backups")
                        else:
                            raise ValueError("此消息只存在于历史基底或旧文件版本，不能原地写回")
                        update_draft(scope,target,"restore",{})
                        catalog(True)
                    self.send({"backup":backup})
                    return
                update_draft(scope,target,action,obj)
                self.send({"ok":True})
                return
            hidden=param("hidden")
            visible,cut=draft_rows(scope,rows,hidden in ("1","only"))
            if hidden=="only":
                visible=[r for r in visible if r.get("hidden") and not r.get("past_cut")]
            if url.path=="/api/reader" and not post:
                offset=max(0,int(param("offset","0")))
                slim=[]
                for row in visible[offset:offset+240]:
                    cap=30000 if row["kind"] in ("user","assistant") else 4000
                    r={k:v for k,v in row.items() if k!="raw"}
                    if len(r["text"])>cap:
                        r["text"]=r["text"][:cap]+"…"
                    slim.append(r)
                self.send(dict(rows=slim,total=len(visible),item=item,lineage=lineage,version=version,
                    versions=catalog().by_thread.get(item["id"],[]) if item["harness"]=="codex" else [],
                    issues=issues))
                return
            if url.path=="/api/entry" and not post:
                row=next((r for r in visible if r["key"]==param("entry")),None)
                if not row:
                    raise ValueError("该条目已不存在")
                self.send(row)
                return
            query=param("q").casefold()
            category=param("kind")
            selected=[r for r in visible if (not category or r["kind"]==category or
                (category=="chat" and r["kind"] in ("user","assistant"))) and
                (not query or query in (r["text"]+" "+r["source"]).casefold())]
            if url.path=="/api/export" and not post:
                filtered=[{k:v for k,v in r.items() if k!="raw"} for r in selected if not r.get("hidden")]
                self.send(b"".join((json.dumps(r,ensure_ascii=False)+"\n").encode("utf-8","replace") for r in filtered),
                          kind="application/x-ndjson; charset=utf-8",attachment=True)
                return
            if url.path!="/api/view" or post:
                self.send({"error":"页面不存在"},404)
                return
            page=max(0,int(param("page","0")))
            page=min(page,max(0,(len(selected)-1)//60))
            lite=[]
            for row in selected[page*60:(page+1)*60]:
                r={k:v for k,v in row.items() if k!="raw"}
                r["long"]=len(r["text"])>3500
                if r["long"]:
                    r["text"]=r["text"][:3500]+"…"
                lite.append(r)
            versions=catalog().by_thread.get(item["id"],[]) if item["harness"]=="codex" else []
            self.send(dict(rows=lite,total=len(selected),page=page,cut=cut,issues=issues,item=item,
                           versions=versions,version=version,lineage=lineage,counts=collections.Counter(r["kind"] for r in visible)))
        except ConnectionError:
            pass
        except (ValueError,OSError,sqlite3.Error,AssertionError,StopIteration) as exc:
            self.send({"error":str(exc) or "当前会话的存储格式不受支持"},400)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-browser",action="store_true")
    parser.add_argument("--exit-on-stdin-eof",action="store_true")
    args=parser.parse_args()
    if args.exit_on_stdin_eof and sys.stdin is None:
        parser.error("--exit-on-stdin-eof requires a parent pipe")
    server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
    if args.exit_on_stdin_eof:
        server.daemon_threads=False

        def stop_on_parent_exit():
            try:
                while sys.stdin.buffer.read(4096):
                    pass
            finally:
                server.shutdown()

        threading.Thread(target=stop_on_parent_exit,daemon=True).start()
    url=f"http://127.0.0.1:{server.server_port}/#{TOKEN}"
    if sys.stdout:
        print(url,flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__=="__main__":
    main()
