"""Read-only adapters for the local Codex and Antigravity stores."""
import collections
from contextlib import closing, contextmanager
import datetime as dt
import json
import ntpath
import posixpath
import os
from pathlib import Path
import re
import sqlite3
import shutil
import subprocess

CODEX = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
AGY = Path(os.environ.get("AGY_HOME", Path.home() / ".gemini/antigravity"))
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
FAIL = re.compile(r"\b(?:error|failed|failure|timeout|timed out|rate limit|quota exceeded|connection reset|overloaded|bad gateway|HTTP\s+[45]\d\d)\b|失败|超时|配额|限流", re.I)
EXIT = re.compile(r"(?:exit(?:ed with)? code|exit_code)[\s:\"=]+(-?\d+)", re.I)


def read_db(path):
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=4)
    db.row_factory = sqlite3.Row
    return db


def db_rows(path, query, args=()):
    if path.is_file():
        with closing(read_db(path)) as db:
            yield from db.execute(query, args)


def show(value):
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def safe_json(data):
    try:
        obj = json.loads(data)
        return obj if isinstance(obj, dict) else {}
    except (ValueError, UnicodeError):
        return {}


def now_text(seconds):
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat() if seconds else ""


def display_path(path):
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path.removeprefix("\\\\?\\")


def folder_path(value):
    from urllib.parse import unquote, urlparse

    address = urlparse(value)
    if address.scheme.lower() != "file":
        return display_path(value)
    path = unquote(address.path)
    if address.netloc and address.netloc.lower() != "localhost":
        return "//" + address.netloc + path
    if re.match(r"/[A-Za-z]:", path):
        return path[1:]
    return path


def workspace_paths(raw):
    try:
        paths = json.loads(raw or "[]")
    except (ValueError, TypeError):
        return []
    return [folder_path(value) for value in paths if isinstance(value,str)] if isinstance(paths,list) else []


def path_key(path):
    path = display_path(path)
    if re.match(r"^[A-Za-z]:",path) or path.startswith(("\\\\","//")):
        return ntpath.normcase(ntpath.normpath(path)).replace("\\","/").rstrip("/")
    return posixpath.normpath(path).rstrip("/") or "/"


def enclosing_root(path, roots):
    if not path:
        return 0
    target=path_key(path)
    keys=[path_key(root) for root in roots if root]
    return max((len(root) for root in keys if target==root or target.startswith(root.rstrip("/")+"/")), default=0)


def directory_name(path):
    return posixpath.basename(path.replace("\\","/").rstrip("/"))


def agy_transcript(sid):
    logs=AGY/"brain"/sid/".system_generated/logs"
    return next((logs/name for name in ("transcript_full.jsonl","transcript.jsonl") if (logs/name).is_file()),None)


def agy_title(sid,title,preview,agent,subagent,transcript):
    stored=(title or "").strip()
    if stored:
        return stored
    if subagent:
        label={"browser":"浏览器","research":"研究","self":"通用"}.get(agent,agent)
        return f"{label}子代理" if label else "子代理"
    prompt=" ".join(strip_prompt(preview or "").split())
    if not prompt and transcript:
        try:
            for _,row in records(transcript):
                if row.get("type")=="USER_INPUT" and isinstance(row.get("content"),str):
                    prompt=" ".join(strip_prompt(row["content"]).split())
                    if prompt:
                        break
        except OSError:
            pass
    return (prompt[:78]+("…" if len(prompt)>78 else "")) if prompt else f"未命名会话 · {sid[:8]}"


def codex_names():
    file=CODEX/"session_index.jsonl"
    indexed={}
    try:
        for _,row in records(file):
            sid=row.get("id")
            title=row.get("thread_name")
            if not isinstance(sid,str) or not isinstance(title,str) or not title.strip():
                continue
            stamp=row.get("updated_at")
            stamp=stamp if isinstance(stamp,str) else ""
            if sid not in indexed or indexed[sid][0]<=stamp:
                indexed[sid]=(stamp,title.strip())
    except OSError:
        pass
    return {sid:row[1] for sid,row in indexed.items()}


def strip_prompt(content):
    # Ported from CC Switch's Antigravity user_request parser (MIT).
    start, end = "<USER_REQUEST>", "</USER_REQUEST>"
    if start in content and end in content.split(start, 1)[1]:
        content = content.split(start, 1)[1].split(end, 1)[0].strip()
    if content.startswith("<t3_code_instructions>") and "</t3_code_instructions>" in content:
        suffix = content.split("</t3_code_instructions>", 1)[1]
        if "<user_request>" in suffix and "</user_request>" in suffix:
            return suffix.split("<user_request>", 1)[1].split("</user_request>", 1)[0].strip()
    return content


@contextmanager
def open_rollout(path):
    if path.suffix != ".zst":
        with path.open("rb") as handle:
            yield handle
        return
    try:
        from compression import zstd
    except ImportError:
        zstd = None
    if zstd:
        with zstd.open(path, "rb") as handle:
            yield handle
        return
    try:
        import zstandard
    except ImportError:
        zstandard=None
    if zstandard:
        import io
        with path.open("rb") as source:
            with zstandard.ZstdDecompressor().stream_reader(source,read_across_frames=True) as raw:
                with io.BufferedReader(raw) as stream:
                    yield stream
        return
    node = shutil.which("node")
    if not node:
        raise OSError("读取 .jsonl.zst 需要 Node.js 22.15+ 或 Python 3.14+")
    code = ("const z=require('node:zlib'); const fs=require('node:fs');"
            "fs.createReadStream(process.argv[1]).pipe(z.createZstdDecompress()).pipe(process.stdout);")
    child = subprocess.Popen([node,"-e",code,str(path)],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    try:
        yield child.stdout
        if child.poll() not in (None,0):
            raise OSError("无法解压 " + path.name)
    finally:
        child.stdout.close()
        if child.poll() is None:
            child.terminate()
        child.wait()


def records(path, until=None):
    with open_rollout(path) as stream:
        offset = 0
        while until is None or offset < until:
            line = stream.readline()
            if not line or (until is not None and offset + len(line) > until):
                return
            obj = safe_json(line)
            yield offset, obj if obj else {"_invalid": line[:4000].decode("utf-8", "replace")}
            offset += len(line)


def varint(buf, pos):
    value = 0
    for shift in range(0, 70, 7):
        byte = buf[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError("Invalid wire integer")


def protobuf(buf):
    pos = 0
    while pos < len(buf):
        key, pos = varint(buf, pos)
        field, wire = divmod(key, 8)
        if not field:
            raise ValueError("Invalid field")
        if wire == 0:
            value, pos = varint(buf, pos)
        elif wire in (1, 2, 5):
            if wire == 2:
                count, pos = varint(buf, pos)
            else:
                count = 8 if wire == 1 else 4
            if pos + count > len(buf):
                raise ValueError("Invalid length")
            value = buf[pos:pos + count]
            pos += count
        else:
            raise ValueError("Unsupported field")
        yield field, value


def proto_fields(buf):
    try:
        return dict(protobuf(buf or b""))
    except (ValueError, IndexError, TypeError):
        return {}


def proto_strings(buf, depth=0):
    if depth > 5:
        return
    for value in proto_fields(buf).values():
        if isinstance(value, bytes):
            try:
                text = value.decode()
            except UnicodeError:
                text = ""
            if text and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
                yield text
            else:
                yield from proto_strings(value, depth + 1)


def agy_parent(path):
    for row in db_rows(path, "select step_payload from steps where step_type=101 order by idx desc limit 35"):
        data = row[0] or b""
        match = re.search(rb"Branched from conversation [` ]*([0-9a-f-]{36})", data)
        if match:
            return match[1].decode()
    return ""


class Catalog:
    def __init__(self):
        self.entries, self.physical, self.by_thread = {}, {}, collections.defaultdict(list)
        self.issues = []
        self.projects = {}
        for load in (self.codex, self.agy):
            try:
                load()
            except (sqlite3.Error, OSError) as exc:
                self.issues.append(str(exc))

    def codex(self):
        for folder in ("sessions", "archived_sessions"):
            paths = sorted((CODEX / folder).rglob("*.jsonl*"),key=lambda p:p.suffix==".zst")
            for path in paths:
                if not (path.name.endswith(".jsonl") or path.name.endswith(".jsonl.zst")):
                    continue
                hint = UUID.findall(path.name)
                if hint and hint[-1] in self.physical:
                    continue
                try:
                    if path.suffix == ".zst":
                        header = {}
                    else:
                        with open_rollout(path) as stream:
                            header = safe_json(stream.readline()).get("payload", {})
                    match = UUID.findall(path.stem)
                    tid = header.get("id") or (match[0] if match else "")
                    version = match[-1] if match else tid
                    if not tid or not version:
                        continue
                    entry = dict(id=version, thread=tid, path=str(path), name=path.name,
                                 fork=header.get("forked_from_id") or "",
                                 parent=header.get("parent_thread_id") or "",
                                 base=header.get("history_base") or {}, archived=folder == "archived_sessions",
                                 cwd=header.get("cwd") or "", at=header.get("timestamp") or now_text(path.stat().st_mtime),
                                 pending=path.suffix==".zst")
                    self.physical[version] = entry
                    self.by_thread[tid].append(entry)
                except (OSError, AttributeError):
                    continue
        state = next(iter(sorted(CODEX.glob("state_*.sqlite"),
                                 key=lambda p: int(p.stem.split("_")[-1]), reverse=True)), None)
        rows = list(db_rows(state, "select * from threads")) if state else []
        names=codex_names()
        if state and state.is_file():
            with closing(read_db(state)) as db:
                tables={r[0] for r in db.execute("select name from sqlite_schema where type='table'")}
                if {"projects","project_roots"} <= tables:
                    for row in db.execute("select id,name from projects order by position"):
                        roots=[display_path(v[0]) for v in db.execute(
                            "select path from project_roots where project_id=? order by position",(row["id"],))]
                        key="codex:"+row["id"]
                        self.projects[key]=dict(key=key,harness="codex",title=row["name"] or row["id"],roots=roots)
        known=[p for p in self.projects.values() if p["harness"]=="codex"]
        for tid, versions in self.by_thread.items():
            current = max(versions, key=lambda x: x["at"])
            cwd=display_path(current["cwd"])
            project=max(known,key=lambda p:enclosing_root(cwd,p["roots"]),default=None)
            project=project if project and enclosing_root(cwd,project["roots"]) else None
            self.entries["codex:" + tid] = dict(key="codex:" + tid, harness="codex", id=tid,
                title=names.get(tid) or directory_name(cwd) or tid, updated=current["at"], cwd=cwd,
                project=project["key"] if project else "", membership="path" if project else "outside",
                version=current["id"], source=current["path"], archived=current["archived"])
        for row in rows:
            key = "codex:" + row["id"]
            registered = str(row["rollout_path"]).removeprefix("\\\\?\\")
            match = UUID.findall(Path(registered).stem)
            entry = self.entries.get(key, {})
            values=dict(row)
            cwd=display_path(row["cwd"])
            explicit=values.get("project_id")
            project=entry.get("project","")
            if explicit:
                project="codex:"+explicit
                self.projects.setdefault(project,dict(key=project,harness="codex",
                    title=directory_name(cwd) or explicit,roots=[cwd] if cwd else []))
            elif cwd!=entry.get("cwd"):
                inferred=max(known,key=lambda p:enclosing_root(cwd,p["roots"]),default=None)
                project=inferred["key"] if inferred and enclosing_root(cwd,inferred["roots"]) else ""
            membership="explicit" if explicit else ("path" if project else "outside")
            self.entries[key] = dict(key=key, harness="codex", id=row["id"], title=(
                (values.get("name") or "").strip() or names.get(row["id"]) or (row["title"] or "").strip() or row["id"]),
                updated=now_text(row["updated_at"]), cwd=cwd, project=project,membership=membership,
                version=match[-1] if match and match[-1] in self.physical else entry.get("version", ""),
                source=registered, archived=bool(row["archived"]),
                mode=values.get("history_mode", ""))

    def agy(self):
        db = AGY / "conversation_summaries.db"
        if db.is_file():
            with closing(read_db(db)) as connection:
                columns={r[1] for r in connection.execute("pragma table_info(conversation_summaries)")}
        else:
            columns=set()
        optional=("project_id","preview","agent_name","nesting_depth")
        selected=",".join(name if name in columns else ("0" if name=="nesting_depth" else "''") for name in optional)
        query = f"select conversation_id,title,last_modified_time,workspace_uris,parent_conversation_id,raw_summary,{selected} from conversation_summaries"
        for file in (AGY.parent/"config/projects").glob("*.json"):
            try:
                value=safe_json(file.read_bytes())
            except OSError:
                continue
            pid=value.get("id") or file.stem
            title=value.get("name")
            if not isinstance(pid,str) or not isinstance(title,str) or not title.strip():
                continue
            resources=value.get("projectResources") or {}
            roots=[folder_path(r["folderUri"]) for r in resources.get("resources",[])
                   if isinstance(r,dict) and isinstance(r.get("folderUri"),str)] if isinstance(resources,dict) else []
            key="agy:"+pid
            self.projects[key]=dict(key=key,harness="agy",title=title.strip(),roots=roots)
        for row in db_rows(db, query):
            sid, title, stamp, paths, parent, raw, pid, preview, agent, depth = row
            fork = next(iter(UUID.findall(proto_fields(raw).get(24,b"").decode("utf-8","replace"))),"")
            if not UUID.fullmatch(sid):
                continue
            key = "agy:" + sid
            path = AGY / "conversations" / (sid + ".db")
            roots=workspace_paths(paths)
            project="agy:"+pid if pid and pid!="outside-of-project" else ""
            if project:
                meta=self.projects.setdefault(project,dict(key=project,harness="agy",
                    title=directory_name(roots[0]) if roots else pid,roots=[]))
                known_roots={path_key(path) for path in meta["roots"]}
                for workspace in roots:
                    if path_key(workspace) not in known_roots:
                        meta["roots"].append(workspace)
                        known_roots.add(path_key(workspace))
            child=bool(parent or depth or agent)
            transcript=agy_transcript(sid)
            legacy=path.with_suffix(".pb")
            source=path if path.is_file() else (transcript or (legacy if legacy.is_file() else path))
            self.entries[key] = dict(key=key, harness="agy", id=sid,
                title=agy_title(sid,title,preview,agent,child,transcript), project=project,
                membership="explicit" if project else "outside", cwd=" · ".join(roots), updated=stamp,
                source=str(source), parent=parent or "", fork=fork, archived=False, subagent=child,
                agent=agent or "", readable=path.is_file() or transcript is not None,
                legacy=source==legacy)
        for path in (AGY / "brain").glob("*/.system_generated/logs/transcript*.jsonl"):
            sid = path.parents[2].name
            if UUID.fullmatch(sid):
                key = "agy:" + sid
                if key not in self.entries:
                    self.entries[key] = dict(key=key, harness="agy", id=sid,
                        title=agy_title(sid,"","","",False,path), cwd="", updated=now_text(path.stat().st_mtime),
                        source=str(path), parent="", project="", membership="outside", archived=False,
                        subagent=False, readable=True, legacy=False)

    def version(self, version):
        entry=self.physical.get(version)
        if not entry or not entry["pending"]:
            return entry
        try:
            with open_rollout(Path(entry["path"])) as stream:
                header=safe_json(stream.readline()).get("payload",{})
            if not header:
                raise OSError("压缩文件缺少会话头")
            entry.update(base=header.get("history_base") or {},fork=header.get("forked_from_id") or "",
                         parent=header.get("parent_thread_id") or "", pending=False)
        except OSError as exc:
            entry["read_error"]=str(exc)
        return entry

    def lineage(self, key, version):
        item = self.entries[key]
        if item["harness"] == "agy":
            result, seen = [], set()
            sid = item["id"]
            relation="当前会话"
            while sid and sid not in seen and UUID.fullmatch(sid):
                seen.add(sid)
                path = AGY / "conversations" / (sid + ".db")
                data = self.entries.get("agy:" + sid, {})
                result.append(dict(id=sid, thread=sid, path=data.get("source",str(path)), title=data.get("title", sid),
                                   relation=relation, missing=not data.get("readable",path.is_file())))
                fork=data.get("fork","")
                parent=data.get("parent","")
                sid=fork or parent or agy_parent(path)
                relation="父会话" if parent and sid==parent else "源会话"
            return result
        result, seen = [], set()
        relation = "当前文件"
        while version and version not in seen:
            seen.add(version)
            entry = self.version(version)
            if not entry:
                result.append(dict(id=version, title=version, relation=relation, missing=True))
                break
            title = self.entries.get("codex:" + entry["thread"], {}).get("title", entry["thread"])
            result.append(dict(**entry, title=title, relation=relation))
            base = entry["base"]
            if base.get("thread_id"):
                version, relation = base["thread_id"], "历史基底"
            elif entry["fork"] or entry["parent"]:
                source = entry["fork"] or entry["parent"]
                version = self.entries.get("codex:" + source, {}).get("version") or source
                relation = "分支来源" if entry["fork"] else "父会话"
            else:
                break
        return result


def event(key, kind, text, timestamp="", source="", turn="", raw=None):
    return dict(key=key, kind=kind, text=text, time=timestamp or "", source=source, turn=turn or "",
                raw=raw)


def codex_role(payload, form):
    kind = payload.get("type", "")
    if form == "response_item" and kind == "message":
        role = payload.get("role")
        if role in ("user", "assistant"):
            return role
    if kind in ("error", "api_error", "stream_error", "turn_aborted") or payload.get("error"):
        return "error"
    if kind == "reasoning":
        return "reasoning"
    if form == "response_item" and ("call" in kind or kind in ("web_search", "image_generation")):
        return "error" if failure(payload) else "tool"
    return ""


def failure(o):
    return (o.get("success") is False or o.get("is_error") is True or o.get("isError") is True
            or str(o.get("status", "")).lower() in ("error", "invalid", "failed", "failure", "interrupted", "cancelled")
            or (isinstance(o.get("exitCode"), int) and o["exitCode"] != 0)
            or bool(o.get("error")) or bool(o.get("error_details")))


def text_parts(value):
    if not isinstance(value, list):
        return show(value)
    return "\n".join(show(v.get("text") or v.get("content") or "[附件]") if isinstance(v, dict) else show(v) for v in value)


def render_item(o):
    typ = o.get("type", "")
    kind = {"agentMessage": "assistant", "userMessage": "user", "reasoning": "reasoning"}.get(typ, "tool")
    if failure(o):
        kind = "error"
    text = o.get("text") or o.get("content") or o.get("summary")
    return kind, text_parts(text) if text else show(o)


def codex_files(catalog, version, stop=None, limit=None, seen=None):
    seen = set() if seen is None else seen
    if version in seen or version not in catalog.physical or len(seen) > 80:
        return
    seen.add(version)
    item = catalog.version(version)
    base = item["base"]
    if base:
        end = base.get("end_ordinal_exclusive")
        if limit is not None and end is not None:
            end = min(end, limit)
        yield from codex_files(catalog, base.get("thread_id"), base.get("end_byte_offset"), end, seen)
    if limit is None or not base or limit > (base.get("end_ordinal_exclusive") or 0):
        yield item, stop, limit


def read_codex(catalog, item, version):
    rows, issues = [], []
    projected = False
    first_projected = None
    current = version and version == item.get("version")
    history = next(iter(sorted(CODEX.glob("thread_history_*.sqlite"), reverse=True)), None)
    if history and current:
        try:
            with closing(read_db(history)) as db:
                sql = """select i.*, t.status as turn_status from thread_items i left join thread_turns t
                         on t.thread_id=i.thread_id and t.turn_id=i.turn_id where i.thread_id=?
                         order by i.rollout_ordinal, i.created_at_ms, i.item_id"""
                for r in db.execute(sql, (item["id"],)):
                    obj = safe_json(r["item_json"])
                    kind, body = render_item(obj)
                    rows.append(event("c:item:"+r["turn_id"]+":"+r["item_id"],kind,body,
                        now_text(r["created_at_ms"]/1000), history.name,r["turn_id"],obj))
                    rows[-1]["order"] = r["rollout_ordinal"]
                    first_projected = r["rollout_ordinal"] if first_projected is None else first_projected
                projected = bool(rows)
                for t in db.execute("select turn_id,error_json,status from thread_turns where thread_id=? and error_json is not null",(item["id"],)):
                    rows.append(event("c:turnerr:"+t["turn_id"],"error",str(t["error_json"]), source=history.name, turn=t["turn_id"]))
        except sqlite3.Error as exc:
            issues.append("Codex 分页历史读取失败  " + str(exc))
    chain = list(codex_files(catalog, version)) if version else []
    for segment, _, _ in chain:
        if segment.get("read_error"):
            issues.append(segment["read_error"])
        base = segment["base"]
        if base and base.get("thread_id") not in catalog.physical:
            issues.append("缺少历史基底文件  " + str(base.get("thread_id")))
    if chain and not projected:
        issues.append("当前视图来自原始事件链")
    for segment, stop, limit in chain:
        path = Path(segment["path"])
        calls = {}
        current_turn = ""
        try:
            for offset, rec in records(path, stop):
                ordinal = rec.get("ordinal")
                if limit is not None and isinstance(ordinal,int) and ordinal >= limit:
                    continue
                form = rec.get("type")
                obj = rec.get("payload")
                obj = obj if isinstance(obj,dict) else {}
                if form == "turn_context" or obj.get("type") in ("task_started", "turn_started"):
                    current_turn = obj.get("turn_id") or current_turn
                kind = codex_role(obj, form)
                subtype = obj.get("type", "")
                if "_invalid" in rec or form in ("error", "api_error"):
                    kind = "error"
                if form == "event_msg" and subtype == "item_completed" and not projected:
                    completed = obj.get("item")
                    if isinstance(completed, dict):
                        candidate, body = render_item(completed)
                        if candidate == "error":
                            kind = "error"
                if "call" in subtype and obj.get("call_id") and "output" not in subtype:
                    calls[obj["call_id"]] = obj.get("name") or subtype
                body = text_parts(obj.get("content")) if kind in ("user", "assistant") else show(obj.get("error") or obj.get("message") or obj.get("output") or obj.get("summary") or obj.get("arguments") or obj or rec.get("_invalid"))
                if "output" in subtype:
                    code = EXIT.search(body[:6000])
                    if code and int(code[1]) != 0:
                        kind = "error"
                    elif FAIL.search(body[:6000]) and len(body) < 1800:
                        kind = "error"
                    if obj.get("call_id") in calls:
                        body = calls[obj["call_id"]] + "\n" + body
                if not kind or (projected and kind != "error" and (
                        not isinstance(ordinal,int) or ordinal>=first_projected)):
                    continue
                rows.append(event(f"c:raw:{segment['id']}:{offset}",kind,body,rec.get("timestamp"),path.name,
                                  obj.get("turn_id") or current_turn,obj or rec))
                rows[-1]["order"] = ordinal if isinstance(ordinal,int) else offset
        except OSError as exc:
            issues.append(str(exc))
    logs = next(iter(sorted(CODEX.glob("logs_*.sqlite"), reverse=True)), None)
    if current and logs:
        try:
            query = """select id,ts,level,target,feedback_log_body from logs where thread_id=?
                       and upper(level) in ('WARN','WARNING','ERROR') order by id desc limit 501"""
            diagnostic_rows = list(db_rows(logs, query, (item["id"],)))
            if len(diagnostic_rows) > 500:
                issues.append("诊断日志仅显示最近 500 条警告和错误")
            for r in reversed(diagnostic_rows[:500]):
                label = f"{r['level']} · {r['target']}"
                rows.append(event("c:log:"+str(r["id"]),"error",label+"\n"+(r["feedback_log_body"] or ""),
                                  now_text(r["ts"]),logs.name))
        except sqlite3.Error as exc:
            issues.append(str(exc))
    if not rows and not chain:
        issues.append("找不到此会话的本地历史")
    rows.sort(key=lambda r: r.get("order", 10**20))
    return rows, issues


def agy_step(obj):
    # Adapts CC Switch's Antigravity role and tool error normalization (MIT).
    typ = obj.get("type", "")
    content = obj.get("content", "")
    body = text_parts(content.get("text", "") if isinstance(content, dict) else content)
    error = show(obj.get("error") or obj.get("error_details"))
    status = str(obj.get("status", "")).upper()
    code = obj.get("exit_code")
    match = EXIT.search(body[:5000])
    if typ == "ERROR_MESSAGE" or error or status in ("ERROR", "INVALID", "FAILED", "INTERRUPTED", "CANCELLED") or (
            isinstance(code,int) and code != 0) or (typ == "GENERIC" and match and int(match[1]) != 0):
        return "error", "\n".join(dict.fromkeys(v for v in (error, body) if v)) or typ
    if typ == "USER_INPUT":
        return "user", strip_prompt(body)
    if typ == "PLANNER_RESPONSE" and body.strip():
        return "assistant", body
    if obj.get("tool_calls"):
        return "tool", show(obj["tool_calls"])
    if typ == "PLANNER_RESPONSE" and obj.get("thinking"):
        return "reasoning", show(obj["thinking"])
    return ("system" if "SYSTEM" in typ or typ == "CHECKPOINT" else "tool"), body or typ


def read_agy(item):
    sid = item["id"]
    db = AGY / "conversations" / (sid + ".db")
    log = agy_transcript(sid)
    rows, issues, seen, error_steps = [], [], set(), set()
    ceiling = None
    try:
        for r in db_rows(db,"select max(idx) as n from steps"):
            ceiling = r["n"]
    except sqlite3.Error as exc:
        issues.append(str(exc))
    if log:
        for offset, obj in records(log):
            idx = obj.get("step_index")
            if isinstance(idx,int) and ceiling is not None and idx > ceiling:
                continue
            kind, body = ("error", obj["_invalid"]) if "_invalid" in obj else agy_step(obj)
            if idx is not None:
                seen.add(idx)
            if kind=="error":
                error_steps.add(idx)
            rows.append(event(f"a:log:{offset}",kind,body,obj.get("created_at"),log.name, str(idx) if idx is not None else "",obj))
    if not log:
        if not db.is_file():
            message="此会话仅有旧版 Antigravity .pb 记录，当前可查看索引中的标题和项目。" if item.get("legacy") else "本机索引有此会话，但没有找到可读的正文。"
            return rows,[message]
        issues.append("此会话没有 JSONL，正在读取 Antigravity 会话数据库")
    try:
        query = """select idx,step_type,status,step_payload,error_details from steps order by idx"""
        if log:
            query = """select idx,step_type,status,step_payload,error_details from steps
                       where error_details is not null or status=7 order by idx"""
        for r in db_rows(db,query):
            idx, typ, status, payload, details = r
            failed = bool(details) or status==7
            if log and (idx in error_steps or not failed):
                continue
            fields = proto_fields(payload)
            meta = proto_fields(fields.get(5))
            created = proto_fields(meta.get(1)).get(1,0)
            if typ == 14:
                body = strip_prompt("\n".join(proto_strings(fields.get(19))))
                kind = "user"
            elif typ == 15:
                answer = proto_fields(fields.get(20)).get(1)
                body = answer.decode("utf-8","replace") if isinstance(answer,bytes) else ""
                kind = "assistant" if body else "reasoning"
            else:
                body = "\n".join(t for k,v in fields.items() if k>5 and isinstance(v,bytes)
                                   for t in proto_strings(v))
                kind = "tool"
            if failed:
                info = "\n".join(proto_strings(details))
                body = "\n".join(v for v in (info,body) if v)
                kind = "error"
            rows.append(event(f"a:db:{idx}",kind,body or f"步骤类型 {typ} · 状态 {status}",now_text(created),db.name,str(idx),
                              {"step_index":idx,"step_type":typ,"status":status}))
    except sqlite3.Error as exc:
        issues.append(str(exc))
    rows.sort(key=lambda r: int(r["turn"]) if r["turn"].isdigit() else 10**12)
    return rows, issues
