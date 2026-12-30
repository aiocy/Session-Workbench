from contextlib import closing
"""Conversation-only Antigravity truncation for the observed SQLite schema."""
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

from adapters import read_db, UUID

def read_varint(data, pos):
    value = 0
    for shift in range(0, 70, 7):
        byte = data[pos]
        pos += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, pos
    raise ValueError("Invalid protobuf varint")


def fields(data):
    pos = 0
    while pos < len(data):
        start = pos
        tag, pos = read_varint(data, pos)
        field, wire = divmod(tag, 8)
        if wire == 0:
            value, pos = read_varint(data, pos)
        elif wire == 2:
            length, pos = read_varint(data, pos)
            value = data[pos:pos + length]
            pos += length
        elif wire in (1, 5):
            length = 8 if wire == 1 else 4
            value = data[pos:pos + length]
            pos += length
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire}")
        assert pos <= len(data)
        yield field, wire, value, data[start:pos]


def packed_varints(data):
    pos = 0
    while pos < len(data):
        value, pos = read_varint(data, pos)
        yield value


def write_varint(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def replace_field(wire, number, value):
    key = write_varint(number * 8 + wire)
    if wire == 0:
        return key + write_varint(value)
    assert wire == 2
    return key + write_varint(len(value)) + value


def timestamp_for(db, step_index):
    metadata = db.execute("select metadata from steps where idx=?", (step_index,)).fetchone()[0]
    payload, = (v for k, t, v, _ in fields(metadata) if k == 1 and t == 2)
    timestamp = {k: v for k, t, v, _ in fields(payload) if t == 0}
    seconds = timestamp[1]
    nanos = timestamp.get(2, 0)
    return payload, seconds * 10**9 + nanos


def prune_metadata(db, cutoff):
    for table, field in (("gen_metadata", 2), ("executor_metadata", 3), ("parent_references", 2)):
        removed = []
        unindexed = []
        last_retained = -1
        for index, blob in db.execute(f"select idx,data from {table}"):
            steps = []
            for number, wire, value, _ in fields(blob):
                if number == field:
                    steps.extend([value] if wire == 0 else packed_varints(value))
            if not steps:
                if table != "gen_metadata":
                    raise ValueError("轨迹元数据缺少步骤索引")
                unindexed.append(index)
                continue
            if min(steps) <= cutoff < max(steps):
                raise ValueError("截断点穿过执行批次，请选择完整的 AI 回复")
            if min(steps) > cutoff:
                removed.append((index,))
            else:
                last_retained = max(last_retained,index)
        removed.extend((index,) for index in unindexed if index>last_retained)
        db.executemany(f"delete from {table} where idx=?", removed)


def truncate_index(db, branch_id, cutoff, last_step_time):
    selected = db.execute(
        """select rowid,user_step_byte_offsets,user_body,agent_step_byte_offsets,agent_body
           from idx.conversations_fts
           where conversation_id=? and chunk_first_step<=? and chunk_last_step>?""",
        (branch_id, cutoff, cutoff),
    ).fetchall()
    if selected:
        if len(selected) != 1:
            raise ValueError("搜索索引分块不一致")
        rowid, user_offsets, user_body, agent_offsets, agent_body = selected[0]

        def clip(blob, text):
            offsets = json.loads(blob)
            prior = [pair for pair in offsets if pair[0] <= cutoff]
            later = [pair for pair in offsets if pair[0] > cutoff]
            assert prior
            data = text.encode()
            if later:
                assert 0 <= later[0][1] <= len(data)
                data = data[:later[0][1]]
            return json.dumps(prior, separators=(",", ":")).encode(), data.decode()

        db.execute(
            """update idx.conversations_fts set chunk_last_step=?,user_step_byte_offsets=?,user_body=?,
               agent_step_byte_offsets=?,agent_body=? where rowid=? and conversation_id=?""",
            (cutoff, *clip(user_offsets, user_body), *clip(agent_offsets, agent_body), rowid, branch_id),
        )
    db.execute("delete from idx.conversations_fts where conversation_id=? and chunk_first_step>?",
               (branch_id, cutoff))
    db.execute(
        """update idx.conversations_fts set step_count=?,last_step_created_at=?
           where conversation_id=? and chunk_index=-1""",
        (cutoff + 1, last_step_time, branch_id),
    )

def ensure_closed():
    if os.name != "nt":
        raise ValueError("此版本的 Antigravity 原生截断仅支持 Windows")
    try:
        output = subprocess.check_output(
            ["powershell.exe","-NoProfile","-NonInteractive","-Command",
             "Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'Antigravity' -or ($_.ProcessName -eq 'language_server' -and $_.Path -like '*antigravity*') } | Select-Object -ExpandProperty Id"],
            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0),timeout=12)
    except (OSError,subprocess.SubprocessError):
        raise ValueError("无法确认 Antigravity 已完全退出")
    if output.strip():
        raise ValueError("请先完全退出 Antigravity，再进行原生截断")


def atomic_write(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".session-",delete=False) as handle:
        tmp=Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


def plan_logs(root,cut):
    changes={}
    for stem in ("transcript","transcript_full"):
        path = root/"logs"/(stem+".jsonl")
        if not path.is_file():
            continue
        old = path.read_bytes()
        kept = []
        for line in old.splitlines(keepends=True):
            if not line.strip():
                continue
            step = json.loads(line).get("step_index")
            if not isinstance(step,int):
                raise ValueError("日志有未知记录格式，无法安全截断")
            if step <= cut:
                kept.append(line)
        new = b"".join(kept)
        if new == old:
            continue
        changes[path] = new
        directory=path.parent/"chunks"/stem
        chunks=sorted(directory.glob("*.jsonl"))
        if chunks:
            if b"".join(chunk.read_bytes() for chunk in chunks)!=old:
                raise ValueError("日志分块与正文不一致，原生截断已停止")
            width=chunks[0].stat().st_size
            for i,chunk in enumerate(chunks):
                if chunk.name != f"{i:08}.jsonl" or chunk.is_symlink():
                    raise ValueError("日志分块格式不受支持")
                if (i+1)*width>len(new):
                    changes[chunk] = new[i*width:(i+1)*width] or None
    return changes


def assistant_text(payload):
    top={n:v for n,w,v,_ in fields(payload)}
    return next((v for n,w,v,_ in fields(top.get(20,b"")) if n==1 and w==2),b"")


def truncate(base,sid,cut,backup_home,check_closed=ensure_closed):
    check_closed()
    if not UUID.fullmatch(sid) or cut<0:
        raise ValueError("会话或步骤无效")
    db_path=base/"conversations"/(sid+".db")
    state_path=base/"conversation_summaries.db"
    root=base/"brain"/sid/".system_generated"
    changes=plan_logs(root,cut)
    if any(path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) for path in changes):
        raise ValueError("日志路径超出会话目录")
    backup_home.mkdir(parents=True,exist_ok=True)
    backup=Path(tempfile.mkdtemp(prefix=sid[:8]+"-",dir=backup_home))
    for path in (db_path,state_path):
        with closing(read_db(path)) as original, closing(sqlite3.connect(backup/path.name)) as target:
            original.backup(target)
            if target.execute("pragma quick_check").fetchone() != ("ok",):
                raise ValueError("备份校验失败")
    for path in changes:
        target=backup/path.relative_to(root)
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(path,target)
    check_closed()
    db=sqlite3.connect(db_path.as_uri()+"?mode=rw",uri=True,isolation_level=None,timeout=8)
    applied=[]
    try:
        db.execute("attach database ? as idx",(state_path.as_uri()+"?mode=rw",))
        db.execute("attach database ? as saved",((backup/db_path.name).as_uri()+"?mode=ro",))
        db.execute("begin immediate")
        raw=db.execute("""select status,not_fully_idle,step_count,raw_summary from idx.conversation_summaries
                       where conversation_id=?""",(sid,)).fetchone()
        if not raw or raw[0]!="CASCADE_RUN_STATUS_IDLE" or raw[1]:
            raise ValueError("会话当前状态不支持截断")
        prev=db.execute("select count(*),max(idx) from main.steps").fetchone()
        original=db.execute("select count(*),max(idx) from saved.steps").fetchone()
        if prev!=original or prev[0]!=raw[2] or cut>=prev[1]:
            raise ValueError("会话发生变化或截断点之后没有记录")
        selected=db.execute("select step_type,step_payload from main.steps where idx=?",(cut,)).fetchone()
        # A nonempty PLANNER_RESPONSE text is required. Tool calls and thoughts cannot be endpoints.
        if not selected or selected[0]!=15 or not assistant_text(selected[1]):
            raise ValueError("请选择完整的 AI 文本回复")
        last_user=db.execute("select max(idx) from main.steps where idx<=? and step_type=14",(cut,)).fetchone()[0]
        if last_user is None:
            raise ValueError("找不到截断点前的用户消息")
        user_stamp,user_ns=timestamp_for(db,last_user)
        _,answer_ns=timestamp_for(db,cut)
        sec,nanos=divmod(user_ns,10**9)
        stamp=f"{datetime.datetime.fromtimestamp(sec,datetime.timezone.utc):%Y-%m-%d %H:%M:%S}.{nanos:09d}+00:00"
        count=db.execute("select count(*) from main.steps where idx<=?",(cut,)).fetchone()[0]
        replacements={2:count,10:user_stamp,16:last_user}
        summary=list(fields(raw[3]))
        if not replacements.keys()<={n for n,_,_,_ in summary} or any(n in (12,13,14) for n,_,_,_ in summary):
            raise ValueError("当前版本的摘要结构不支持安全截断")
        updated=b"".join(replace_field(w,n,replacements[n]) if n in replacements else literal
                         for n,w,v,literal in summary)
        db.execute("delete from main.steps where idx>?",(cut,))
        prune_metadata(db,cut)
        db.execute("""update idx.conversation_summaries set step_count=?,last_user_input_time=?,
                   last_user_input_step_index=?,raw_summary=? where conversation_id=?""",
                   (count,stamp,last_user,updated,sid))
        truncate_index(db,sid,cut,answer_ns)
        # The FTS count tracks actual steps even when the sequence contains gaps.
        db.execute("update idx.conversations_fts set step_count=? where conversation_id=? and chunk_index=-1",(count,sid))
        if db.execute("pragma main.quick_check").fetchone()!=("ok",):
            raise ValueError("会话数据库校验失败")
        for path,data in changes.items():
            saved=backup/path.relative_to(root)
            if path.read_bytes()!=saved.read_bytes():
                raise ValueError("聊天日志发生变化，请重试")
            if data is None:
                path.unlink()
            else:
                atomic_write(path,data)
            applied.append(path)
        db.commit()
    except BaseException:
        db.rollback()
        for path in reversed(applied):
            atomic_write(path,(backup/path.relative_to(root)).read_bytes())
        raise
    finally:
        db.close()
    return str(backup)
