"""Offline synchronization of text messages with both native stores."""
from bisect import bisect_right
from contextlib import closing
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import uuid

import adapters
from agy_write import fields, replace_field, ensure_closed, atomic_write


def value_at(blob, key):
    return next((v for n,w,v,_ in fields(blob) if n==key and w==2),b"")


def replace_at(blob, keys, value):
    field, *rest=keys
    found=False
    result=[]
    for n,w,v,encoded in fields(blob):
        if n==field and w==2:
            if found:
                raise ValueError("消息含多个同名字段，无法唯一写回")
            found=True
            new=replace_at(v,rest,value) if rest else value
            result.append(replace_field(w,n,new))
        else:
            result.append(encoded)
    if not found:
        raise ValueError("消息编码与本机支持的格式不同")
    return b"".join(result)


def backup_db(path,folder):
    target=folder/path.name
    with closing(adapters.read_db(path)) as source,closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
        if dest.execute("pragma quick_check").fetchone()[0]!="ok":
            raise ValueError("数据库备份校验失败")


def make_backup(root,sid):
    root.mkdir(parents=True,exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=sid[:8]+"-",dir=root))


def encode(obj):
    return json.dumps(obj,ensure_ascii=False,separators=(",",":")).encode("utf-8")+b"\n"


def swap_text(existing,previous,new):
    if isinstance(existing,str) and existing.count(previous)==1:
        return existing.replace(previous,new,1)
    return None


def sync_agy(base,sid,step,role,expected,new,backup_home,closed=ensure_closed):
    closed()
    db_path=base/"conversations"/(sid+".db")
    summary_path=base/"conversation_summaries.db"
    root=base/"brain"/sid/".system_generated"
    selector=(20,1) if role=="assistant" else (19,3,1)
    with closing(adapters.read_db(db_path)) as con:
        row=con.execute("select step_type,step_payload from steps where idx=?",(step,)).fetchone()
    if not row or row[0]!=(15 if role=="assistant" else 14):
        raise ValueError("此步骤不是可修改的聊天正文")
    payload=row[1]
    prior=payload
    for key in selector:
        prior=value_at(prior,key)
    old=prior.decode("utf-8")
    visible=adapters.strip_prompt(old) if role=="user" else old
    if not old or visible!=expected:
        raise ValueError("消息已经更新，请刷新后重试")
    updated=replace_at(payload,selector,new.encode())
    changes={}
    for stem in ("transcript","transcript_full"):
        file=root/"logs"/(stem+".jsonl")
        if not file.is_file():
            continue
        original=file.read_bytes()
        result=[]
        changed=0
        for line in original.splitlines(keepends=True):
            if not line.strip():
                result.append(line)
                continue
            value=json.loads(line)
            if value.get("step_index")==step and value.get("type")==("PLANNER_RESPONSE" if role=="assistant" else "USER_INPUT"):
                text=swap_text(value.get("content"),visible,new)
                if text is not None:
                    value["content"]=text
                    line=encode(value)
                    changed+=1
            result.append(line)
        if not changed:
            raise ValueError("现有聊天日志与数据库正文不一致")
        changed_blob=b"".join(result)
        changes[file]=(original,changed_blob)
        chunks=sorted((file.parent/"chunks"/stem).glob("*.jsonl"))
        if chunks:
            initial=[p.read_bytes() for p in chunks]
            if b"".join(initial)!=original or any(p.name!=f"{i:08}.jsonl" for i,p in enumerate(chunks)):
                raise ValueError("日志分块与正文不一致")
            span=len(initial[0]) if len(chunks)>1 else 102400
            if not span or any(len(part)!=span for part in initial[:-1]):
                raise ValueError("日志分块格式不受支持")
            for i in range(max(len(chunks),(len(changed_blob)+span-1)//span)):
                p=file.parent/"chunks"/stem/f"{i:08}.jsonl"
                before=initial[i] if i<len(initial) else None
                after=changed_blob[i*span:(i+1)*span] or None
                if before!=after:
                    changes[p]=(before,after)
    backup=make_backup(backup_home,sid)
    for path in (db_path,summary_path):
        backup_db(path,backup)
    for path,(before,_) in changes.items():
        if not path.resolve().is_relative_to(root.resolve()) or path.is_symlink():
            raise ValueError("日志路径超出目标会话")
        if before is not None:
            dest=backup/path.relative_to(root)
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(before)
    closed()
    applied=[]
    with closing(sqlite3.connect(db_path.as_uri()+"?mode=rw",uri=True,isolation_level=None)) as db:
        db.execute("attach database ? as idx",(summary_path.as_uri()+"?mode=rw",))
        db.execute("begin immediate")
        try:
            summary=db.execute("select status,not_fully_idle from idx.conversation_summaries where conversation_id=?",(sid,)).fetchone()
            if summary!=("CASCADE_RUN_STATUS_IDLE",0):
                raise ValueError("目标会话还有运行中的回复")
            if db.execute("update steps set step_payload=? where idx=? and step_payload=?",(updated,step,payload)).rowcount!=1:
                raise ValueError("数据库记录已变化")
            update_search(db,sid,step,role,visible,new)
            for path,(before,after) in changes.items():
                if (path.read_bytes() if path.is_file() else None)!=before:
                    raise ValueError("日志在写入前发生变化")
                if after is None:
                    path.unlink()
                else:
                    atomic_write(path,after)
                applied.append(path)
            db.commit()
        except BaseException:
            db.rollback()
            for path in reversed(applied):
                before=changes[path][0]
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path,before)
            raise
    return str(backup)


def update_search(db,sid,step,role,old,new):
    part="agent" if role=="assistant" else "user"
    offsets=part+"_step_byte_offsets"
    body=part+"_body"
    sql=f"""select rowid,{offsets},{body} from idx.conversations_fts where conversation_id=?
            and chunk_index>=0 and chunk_first_step<=? and chunk_last_step>=?"""
    for rowid,index,text in db.execute(sql,(sid,step,step)).fetchall():
        markers=json.loads(index or "[]")
        byte_text=text.encode()
        for pos,(number,start) in enumerate(markers):
            if number!=step:
                continue
            end=markers[pos+1][1] if pos+1<len(markers) else len(byte_text)
            fragment=byte_text[start:end]
            old_bytes=old.encode()
            if fragment.count(old_bytes)!=1:
                # Some native index entries contain only separators or search previews.
                replacement=new.encode()+b"\n"
            else:
                replacement=fragment.replace(old_bytes,new.encode(),1)
            delta=len(replacement)-(end-start)
            markers[pos+1:]=[[idx,at+delta] for idx,at in markers[pos+1:]]
            body_text=(byte_text[:start]+replacement+byte_text[end:]).decode()
            db.execute(f"update idx.conversations_fts set {offsets}=?,{body}=? where rowid=? and conversation_id=?",
                       (json.dumps(markers,separators=(",",":")).encode(),body_text,rowid,sid))
            break


def ensure_codex_closed():
    if os.name!="nt":
        raise ValueError("Codex 离线写回仅在 Windows 上验证过")
    try:
        output=subprocess.check_output(["powershell.exe","-NoProfile","-NonInteractive","-Command",
            "Get-Process -Name Codex -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id"],
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),timeout=12)
    except (OSError,subprocess.SubprocessError):
        raise ValueError("无法确认 Codex 已退出")
    if output.strip():
        raise ValueError("请先正常退出 Codex 桌面端和 CLI，再从此独立窗口写回")


def file_for(base,stem):
    return max(base.glob(stem+"_*.sqlite"),key=lambda p:int(p.stem.rsplit("_",1)[1]))


def sync_codex(base,sid,turn,item_id,role,previous,new,backup_home,closed=ensure_codex_closed):
    closed()
    state=file_for(base,"state")
    history=file_for(base,"thread_history")
    with closing(adapters.read_db(state)) as db:
        current=db.execute("select rollout_path,history_mode from threads where id=?",(sid,)).fetchone()
    if not current or current["history_mode"]!="paginated":
        raise ValueError("仅支持当前 Codex 分页历史")
    path=Path(current["rollout_path"].removeprefix("\\\\?\\"))
    if path.suffix!=".jsonl" or not path.is_file() or not path.resolve().is_relative_to(base.resolve()):
        raise ValueError("当前记录须是可访问的未压缩日志")
    state_path=current["rollout_path"]
    with closing(adapters.read_db(history)) as db:
        found=db.execute("select item_json,item_type from thread_items where thread_id=? and turn_id=? and item_id=?",(sid,turn,item_id)).fetchone()
        turn_row=db.execute("select status from thread_turns where thread_id=? and turn_id=?",(sid,turn)).fetchone()
    if not found or found["item_type"]!=("agentMessage" if role=="assistant" else "userMessage"):
        raise ValueError("仅能写回当前物理版本中的文本消息")
    if not turn_row or str(turn_row[0]).lower() not in ("completed","complete","failed","interrupted","cancelled","aborted"):
        raise ValueError("请等待该轮回复结束")
    old_item=safe_replace_item(json.loads(found["item_json"]),role,previous,new)
    if old_item is None:
        raise ValueError("正文已变化或消息含多段内容，请刷新")
    original_stat=path.stat()
    backup=make_backup(backup_home,sid)
    backup_db(state,backup)
    backup_db(history,backup)
    original_id=adapters.UUID.findall(path.stem)
    suffix=uuid.uuid4().hex
    version=str(uuid.UUID(suffix))
    new_name=path.stem
    if len(original_id)>1:
        new_name=new_name.rsplit("_",1)[0]
    target=path.with_name(new_name+"_"+version+".jsonl")
    assert not target.exists()
    changes=[]
    pending=target.with_suffix(".pending")
    seen_event=0
    seen_wire=0
    active=""
    completed=False
    try:
        with path.open("rb") as src,pending.open("xb") as dst:
            while line:=src.readline():
                at=src.tell()-len(line)
                obj=json.loads(line)
                payload=obj.get("payload")
                if not isinstance(payload,dict):
                    dst.write(line)
                    continue
                kind=payload.get("type")
                typ=obj.get("type")
                if typ=="turn_context" or kind in ("task_started","turn_started"):
                    active=payload.get("turn_id") or active
                edited=False
                if typ=="event_msg" and kind=="item_completed" and payload.get("turn_id")==turn:
                    item=payload.get("item") or {}
                    if item.get("id")==item_id:
                        changed=safe_replace_item(item,role,previous,new)
                        if changed is None:
                            raise ValueError("原始事件与投影正文不一致")
                        payload["item"]=changed
                        seen_event+=1
                        edited=True
                if typ=="response_item" and kind=="message" and payload.get("role")==role and active==turn:
                    if role=="user" or payload.get("id")==item_id:
                        content=payload.get("content") or []
                        for part in content:
                            t=swap_text(part.get("text"),previous,new)
                            if t is not None:
                                part["text"]=t
                                seen_wire+=1
                                edited=True
                if typ=="event_msg" and kind in ("task_complete","turn_completed") and payload.get("turn_id")==turn:
                    if role=="assistant" and payload.get("last_agent_message")==previous:
                        payload["last_agent_message"]=new
                        edited=True
                    completed=True
                data=encode(obj) if edited else line
                dst.write(data)
                if edited:
                    changes.append((at,at+len(line),len(data)-len(line)))
            dst.flush()
            os.fsync(dst.fileno())
        if (seen_event,seen_wire)!=(1,1) or not completed:
            raise ValueError("无法唯一匹配 Codex 原始事件、正文及轮次，已取消写回")
        closed()
        if path.stat().st_mtime_ns!=original_stat.st_mtime_ns or path.stat().st_size!=original_stat.st_size:
            raise ValueError("Codex 日志发生变化")
        with closing(sqlite3.connect(state.as_uri()+"?mode=rw",uri=True,isolation_level=None)) as db:
            db.execute("attach database ? as hist",(history.as_uri()+"?mode=rw",))
            db.execute("begin immediate")
            moved=False
            try:
                row=db.execute("select rollout_path from threads where id=?",(sid,)).fetchone()
                if not row or row[0]!=state_path:
                    raise ValueError("Codex 当前文件版本发生变化")
                updated=db.execute("""update hist.thread_items set item_json=?
                                   where thread_id=? and turn_id=? and item_id=? and item_json=?""",
                                   (json.dumps(old_item,ensure_ascii=False,separators=(",",":")),sid,turn,item_id,found["item_json"]))
                if updated.rowcount!=1:
                    raise ValueError("Codex 投影记录发生变化")
                rebase_offsets(db,sid,changes)
                prefix="\\\\?\\" if state_path.startswith("\\\\?\\") else ""
                db.execute("update threads set rollout_path=? where id=?",(prefix+str(target),sid))
                db.execute("update threads set preview=replace(preview,?,?), first_user_message=replace(first_user_message,?,?) where id=?",
                           (previous,new,previous,new,sid))
                os.replace(pending,target)
                moved=True
                db.commit()
            except BaseException:
                db.rollback()
                if moved:
                    target.unlink(missing_ok=True)
                raise
    finally:
        pending.unlink(missing_ok=True)
    return str(backup)


def safe_replace_item(item,role,old,new):
    if role=="assistant" and "text" in item:
        if item["text"]!=old:
            return None
        return dict(item,text=new)
    text=item.get("content")
    if isinstance(text,list) and len(text)==1 and isinstance(text[0],dict) and text[0].get("text")==old:
        return dict(item,content=[dict(text[0],text=new)])
    return None


def rebase_offsets(db,sid,changes):
    def move(at):
        if at is None:
            return None
        if any(begin<at<end for begin,end,_ in changes):
            raise ValueError("Codex 索引指向消息内部，无法安全写回")
        return at+sum(delta for begin,end,delta in changes if end<=at)
    for turn_id,begin,end in db.execute("select turn_id,rollout_byte_offset,rollout_end_byte_offset from hist.thread_turns where thread_id=?",(sid,)).fetchall():
        db.execute("update hist.thread_turns set rollout_byte_offset=?,rollout_end_byte_offset=? where thread_id=? and turn_id=?",
                   (move(begin),move(end),sid,turn_id))
    state=db.execute("select next_rollout_byte_offset,items_revision_byte_offset from hist.thread_history_projection_state where thread_id=?",(sid,)).fetchone()
    if not state:
        raise ValueError("缺少 Codex 投影读取位置")
    db.execute("""update hist.thread_history_projection_state set next_rollout_byte_offset=?,
               items_revision_byte_offset=?,items_revision=? where thread_id=?""",
               (move(state[0]),move(state[1]),uuid.uuid4().hex.upper(),sid))
