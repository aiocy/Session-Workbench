import {useEffect,useMemo,useRef,useState} from "react";
import {createRoot} from "react-dom/client";
import i18n from "i18next";
import {initReactI18next} from "react-i18next";
import {ChevronRight,Download,Folder,GitFork,Layers,RefreshCw,Search} from "lucide-react";
import {Toaster,toast} from "sonner";
import {SessionReader} from "@/components/sessions/reader/SessionReader";
import {SessionItem} from "@/components/sessions/SessionItem";
import {Button} from "@/components/ui/button";
import {RecordSelectionPanel} from "./record-selection";
import type {SessionTurn} from "@/components/sessions/reader/turns";
import type {SessionMessage,SessionMeta,SessionBlock} from "@/types";
import zh from "@/i18n/locales/zh.json";
import "./index.css";
import "./workbench.css";

const token=location.hash.slice(1);
const labels={codex:"Codex",agy:"Antigravity"};
type Harness=keyof typeof labels;
type Entry={key:string;harness:Harness;id:string;title:string;cwd:string;updated:string;source:string;version?:string;mode?:string;
  project:string;membership:"explicit"|"path"|"outside";parent?:string;subagent?:boolean;readable?:boolean;legacy?:boolean};
type Project={key:string;harness:Harness;title:string;roots:string[]};
type RecordRow={key:string;kind:string;text:string;time:string;source:string;turn:string;raw?:unknown};
type Line={id:string;thread:string;title:string;relation:string;path:string;missing?:boolean;fork?:string;base?:{end_ordinal_exclusive?:number}};
type UpdateInfo={current:string;latest:string;available:boolean;size:number;notes:string};
type UpdateDownload={status:"idle"|"checking"|"downloading"|"ready"|"error";version?:string;
  received:number;total:number;path?:string;error?:string};
type Transcript={rows:RecordRow[];total:number;item:Entry;lineage:Line[];versions:Line[];version:string;issues:string[]};
const meta=(i:Entry):SessionMeta=>({providerId:i.harness,sessionId:i.id,title:i.title,projectDir:i.cwd,sourcePath:i.source,lastActiveAt:Date.parse(i.updated)||undefined});
async function api(path:string,args:Record<string,string>={},body?:unknown){
  const response=await fetch(path+"?"+new URLSearchParams(args),{
    method:body?"POST":"GET",headers:{"X-Workbench-Token":token,"Content-Type":"application/json"},
    body:body?JSON.stringify(body):undefined,
  });
  const result=await response.json();
  if(!response.ok)throw Error(result.error||"请求失败");
  return result;
}
function format(row:RecordRow):SessionMessage{
  let blocks:SessionBlock[];
  let role=row.kind;
  if(role==="assistant"||role==="user")blocks=[{type:"text",text:row.text}];
  else if(role==="reasoning"){role="assistant";blocks=[{type:"thinking",text:row.text}];}
  else if(role==="error"||role==="tool"){
    const error=role==="error";role="tool";
    blocks=[{type:"tool_result",callId:"",status:error?"error":"unknown",preview:row.text,totalLen:row.text.length,lineCount:row.text.split("\n").length,truncated:false}];
  }else{role="system";blocks=[{type:"event",kind:"info",text:row.text}];}
  return {id:row.key,role,blocks,ts:Date.parse(row.time)||undefined};
}
const notify=(err:unknown)=>toast.error(err instanceof Error?err.message:String(err));
function ProjectTree({projects,items,filter,provider,onSelect}:{
  projects:Project[];items:Entry[];filter:string;provider:string;onSelect:(key:string)=>void;
}){
  const counts=useMemo(()=>{
    const result=new Map<string,number>();
    for(const item of items){
      const key=item.project||item.harness+":outside";
      result.set(key,(result.get(key)||0)+1);
    }
    return result;
  },[items]);
  const row=(key:string,title:string,count:number,icon:React.ReactNode,tooltip?:string)=>
    <button key={key} type="button" className="project-tree-row" aria-pressed={filter===key}
      title={tooltip||title} onClick={()=>onSelect(key)}>
      {icon}<span>{title}</span><small>{count}</small>
    </button>;
  return <nav className="project-tree" aria-label="项目树">
    <h2>项目</h2>
    {row("","全部会话",items.length,<Layers size={15}/>)}
    {(["codex","agy"] as const).filter(h=>!provider||provider===h).map(h=>
      <details key={h} open className="project-tree-branch">
        <summary><ChevronRight size={14}/><span>{labels[h]}</span></summary>
        <div className="project-tree-children">
          {projects.filter(p=>p.harness===h).map(p=>row(p.key,p.title,counts.get(p.key)||0,
            <Folder size={15}/>,[p.title,...p.roots].join("\n")))}
          {row(h+":outside","项目外",counts.get(h+":outside")||0,<Folder size={15}/>)}
        </div>
      </details>)}
  </nav>;
}
function membershipLabel(item:Entry,project?:Project){
  if(item.membership==="explicit"&&project)return `所属项目 · ${project.title}`;
  if(item.membership==="path"&&project)return `目录匹配 · ${project.title}`;
  return "项目外";
}
async function copy(value:string,message="已复制"){
  try{await navigator.clipboard.writeText(value);toast.success(message);}catch(e){notify(e);}
}
function Workbench(){
  const [items,setItems]=useState<Entry[]>([]);
  const [projects,setProjects]=useState<Project[]>([]);
  const [projectFilter,setProjectFilter]=useState("");
  const [selected,setSelected]=useState<{key:string;version:string}|null>(null);
  const [data,setData]=useState<Transcript|null>(null);
  const [progress,setProgress]=useState(false);
  const [err,setErr]=useState("");
  const [query,setQuery]=useState("");
  const [provider,setProvider]=useState("");
  const [showSubagents,setShowSubagents]=useState(false);
  const [showChain,setShowChain]=useState(false);
  const [editor,setEditor]=useState<RecordRow|null>(null);
  const [text,setText]=useState("");
  const [working,setWorking]=useState(false);
  const [attempt,setAttempt]=useState(0);
  const [streamAttempt,setStreamAttempt]=useState(0);
  const [outlinePicking,setOutlinePicking]=useState(false);
  const [checkedRows,setCheckedRows]=useState(new Set<string>());
  const [removed,setRemoved]=useState<RecordRow[]|null>(null);
  const [removedLoading,setRemovedLoading]=useState(false);
  const [update,setUpdate]=useState<UpdateInfo|null>(null);
  const [checkingUpdate,setCheckingUpdate]=useState(false);
  const [updateDownload,setUpdateDownload]=useState<UpdateDownload|null>(null);
  const [downloadStarting,setDownloadStarting]=useState(false);
  const downloadStatus=updateDownload?.status;
  useEffect(()=>{
    if(!update||!["checking","downloading"].includes(downloadStatus||""))return;
    let canceled=false;
    let timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{
      try{
        const status:UpdateDownload=await api("/api/update/download");
        if(canceled)return;
        setUpdateDownload(status);
        if(status.status==="checking"||status.status==="downloading")timer=setTimeout(poll,700);
      }catch(e){if(!canceled){notify(e);timer=setTimeout(poll,1500);}}
    };
    timer=setTimeout(poll,500);
    return()=>{canceled=true;clearTimeout(timer);};
  },[update,downloadStatus]);
  const projectMap=useMemo(()=>new Map(projects.map(p=>[p.key,p])),[projects]);
  const candidates=useMemo(()=>{
    const needle=query.trim().toLocaleLowerCase();
    return items.filter(i=>(!provider||provider===i.harness)
        && (showSubagents||!i.subagent)
        && [i.title,i.id,i.cwd,projectMap.get(i.project)?.title].join(" ").toLocaleLowerCase().includes(needle))
      .sort((a,b)=>Date.parse(b.updated)-Date.parse(a.updated));
  },[items,query,provider,projectMap,showSubagents]);
  const shown=useMemo(()=>candidates.filter(i=>!projectFilter||projectFilter===(i.project||i.harness+":outside")),
    [candidates,projectFilter]);
  const selectedItem=items.find(i=>i.key===selected?.key);
  const selectedProject=projectMap.get(selectedItem?.project||"");
  const children=useMemo(()=>selectedItem?.harness==="agy"
    ? items.filter(i=>i.harness==="agy"&&i.subagent&&i.parent===selectedItem.id)
      .sort((a,b)=>Date.parse(b.updated)-Date.parse(a.updated))
    : [],[items,selectedItem]);
  const activeProject=projectMap.get(projectFilter);
  const messages=useMemo(()=>data?.rows.map(format)||[],[data]);
  const failures=useMemo(()=>data?.rows.filter(row=>row.kind==="error")||[],[data]);
  useEffect(()=>{
    api("/api/catalog",attempt?{refresh:"1"}:{}).then(res=>{
      setItems(res.items);
      setProjects(res.projects||[]);
    }).catch(notify);
  },[attempt]);
  useEffect(()=>{
    if(!selected)return;
    let cancelled=false;
    setData(null);setErr("");setProgress(true);
    const args={key:selected.key,version:selected.version};
    const load=async()=>{
      let offset=0;
      let rows:RecordRow[]=[];
      do{
        const page:Transcript=await api("/api/reader",{...args,offset:String(offset)});
        if(cancelled)return;
        rows=rows.concat(page.rows);
        setData({...page,rows});
        offset+=page.rows.length;
        if(offset>=page.total||!page.rows.length)break;
      }while(!cancelled);
    };
    load().catch(e=>{if(!cancelled){setErr(e.message);notify(e);}}).finally(()=>{if(!cancelled)setProgress(false);});
    return()=>{cancelled=true;};
  },[selected,streamAttempt]);
  const open=(key:string,version="")=>{
    setSelected({key,version});setShowChain(false);setOutlinePicking(false);
    setCheckedRows(new Set());setRemoved(null);
  };
  const checkUpdate=async()=>{
    setCheckingUpdate(true);
    try{
      const [info,status]:[UpdateInfo,UpdateDownload]=await Promise.all([api("/api/update"),api("/api/update/download")]);
      setUpdateDownload(status.version===info.latest?status:null);
      setUpdate(info);
    }catch(e){notify(e);}
    finally{setCheckingUpdate(false);}
  };
  const downloadUpdate=async()=>{
    if(!update||downloadStarting)return;
    setDownloadStarting(true);
    try{setUpdateDownload(await api("/api/update/download",{},{version:update.latest}));}
    catch(e){notify(e);}
    finally{setDownloadStarting(false);}
  };
  const loadRemoved=async()=>{
    if(!data||!selected)return;
    setRemoved([]);setRemovedLoading(true);
    try{
      let offset=0;
      let rows:RecordRow[]=[];
      do{
        const page:Transcript=await api("/api/reader",{key:selected.key,version:data.version,hidden:"only",offset:String(offset)});
        rows=rows.concat(page.rows);
        offset+=page.rows.length;
        if(!page.rows.length||offset>=page.total)break;
      }while(true);
      setRemoved(rows);
    }catch(e){setRemoved(null);notify(e);}
    finally{setRemovedLoading(false);}
  };
  const bulk=async(targets:string[],restore=false)=>{
    if(!data||!selected||!targets.length)return false;
    try{
      const result=await api("/api/action",{key:selected.key,version:data.version},
        {action:restore?"bulk-unhide":"bulk-hide",targets});
      if(restore){const done=new Set(targets);setRemoved(rows=>rows?.filter(row=>!done.has(row.key))||[]);}
      setStreamAttempt(n=>n+1);
      toast.success(restore?`已恢复 ${result.count} 条记录`:`已从工作台删除 ${result.count} 条记录，可在「已删除」恢复`);
      return true;
    }catch(e){notify(e);return false;}
  };
  const setTurn=(turn:SessionTurn,checked:boolean)=>{
    const inside=data?.rows.slice(turn.firstMessageIndex,turn.lastMessageIndex+1)||[];
    setCheckedRows(previous=>{
      const next=new Set(previous);
      inside.forEach(row=>{if(checked)next.add(row.key);else next.delete(row.key);});
      return next;
    });
  };
  const outlineCheckbox=(turn:SessionTurn)=>{
    if(!outlinePicking)return null;
    const inside=data?.rows.slice(turn.firstMessageIndex,turn.lastMessageIndex+1)||[];
    return <label className="workbench-outline-selection">
      <input type="checkbox" aria-label={`选择第 ${turn.index+1} 轮`}
        checked={inside.length>0&&inside.every(row=>checkedRows.has(row.key))}
        onChange={e=>setTurn(turn,e.target.checked)}/>
      <span>第 {turn.index+1} 轮</span>
    </label>;
  };
  const outlineActions=<div className="workbench-outline-actions">
    <Button variant="ghost" size="sm" aria-pressed={outlinePicking} onClick={()=>{
      if(outlinePicking)setCheckedRows(new Set());
      setOutlinePicking(!outlinePicking);
    }}>{outlinePicking?"取消多选":"多选轮次"}</Button>
    {outlinePicking&&<Button variant="outline" size="sm" disabled={!checkedRows.size} onClick={async()=>{
      if(confirm(`从工作台删除选中轮次的 ${checkedRows.size} 条记录？可在「已删除」恢复。`)
          && await bulk([...checkedRows]))setCheckedRows(new Set());
    }}>删除所选 · {checkedRows.size}</Button>}
  </div>;
  const actions=async(action:string,target:string,replacement?:string)=>{
    if(!selected||!data)return;
    setWorking(true);
    try{
      const result=await api("/api/action",{key:selected.key,version:data.version},{action,target,text:replacement});
      setEditor(null);
      if(action==="native-fork"&&result.thread){
        setAttempt(x=>x+1);
        open("codex:"+result.thread);
      }else{
        setSelected({key:selected.key,version:action.startsWith("native-")?"":data.version});
      }
      toast.success(result.backup?"会话已写回。备份："+result.backup:"操作已完成");
    }catch(e){notify(e);}
    finally{setWorking(false);}
  };
  const edit=async(row:RecordRow)=>{
    if(!data||!selected)return;
    try{
      const full=await api("/api/entry",{key:selected.key,version:data.version,entry:row.key});
      setEditor(full);setText(full.text);
    }catch(e){notify(e);}
  };
  const rowAction=(index:number)=>{
    const row=data?.rows[index];
    if(!row||!["user","assistant"].includes(row.kind))return null;
    return <div className="workbench-row-actions">
      <button title="查看原始记录或编辑正文" onClick={()=>void edit(row)}>查看 / 编辑</button>
      {row.kind==="assistant"&&selectedItem?.harness==="agy"&&<button onClick={()=>confirm("请先退出 Antigravity。保留到这条回复并备份后续历史？")&&void actions("native-agy-cut",row.key)}>截断到此</button>}
      {row.kind==="assistant"&&selectedItem?.harness==="codex"&&row.key.startsWith("c:item:")&&data?.version===selectedItem.version&&<>
        <button onClick={()=>confirm("在 Codex 创建保留到此轮的新会话？")&&void actions("native-fork",row.key)}>分支到此轮</button>
        {selectedItem.mode==="paginated"&&<button onClick={()=>confirm("保留这一整轮，移除后续轮次？")&&void actions("native-revert",row.key)}>截断到此轮</button>}
      </>}
    </div>;
  };
  const navIndex=shown.findIndex(i=>i.key===selected?.key);
  return <div className="workbench">
    <Toaster position="bottom-right" richColors/>
    {!selectedItem||!selected? <main className="workbench-list">
      <header><div><h1>会话管理</h1><p>浏览 Codex 和 Antigravity 的本地会话。</p></div><div className="workbench-header-actions">
        <Button variant="outline" disabled={checkingUpdate} onClick={()=>void checkUpdate()}><Download size={15}/>{checkingUpdate?"检查中…":"检查更新"}</Button>
        <Button variant="outline" onClick={()=>setAttempt(x=>x+1)}><RefreshCw size={15}/> 刷新</Button>
      </div></header>
      <div className="workbench-filters"><label><Search size={16}/><input placeholder="搜索会话标题、ID 或工作区" value={query} onChange={e=>setQuery(e.target.value)}/></label>
        <select aria-label="会话来源" value={provider} onChange={e=>{
          const next=e.target.value;
          setProvider(next);
          if(next&&projectFilter&&!projectFilter.startsWith(next+":"))setProjectFilter("");
        }}><option value="">全部应用</option><option value="codex">Codex</option><option value="agy">Antigravity</option></select>
        {provider!=="codex"&&<label className="workbench-subagent-toggle">
          <input type="checkbox" checked={showSubagents} onChange={e=>setShowSubagents(e.target.checked)}/>
          显示子代理
        </label>}
      </div>
      <div className="workbench-list-body">
        <ProjectTree projects={projects} items={candidates} provider={provider} filter={projectFilter} onSelect={setProjectFilter}/>
        <section className="workbench-results" aria-label="会话列表">
          <div className="workbench-results-head">
            <h2>{activeProject?.title||(projectFilter.endsWith(":outside")?"项目外":"全部会话")}</h2>
            <span>{shown.length} 条会话</span>
          </div>
          {activeProject?.roots.length ? <p className="workbench-project-roots" title={activeProject.roots.join("\n")}>{activeProject.roots.join(" · ")}</p> : null}
          <div className="workbench-items">
            {shown.length===0&&<p className="workbench-empty">当前筛选下没有会话。</p>}
            {shown.map((i,index)=><SessionItem key={i.key} session={meta(i)} showAppIcon={!provider} showDir
              projectLabel={membershipLabel(i,projectMap.get(i.project))}
              projectKind={i.membership} recordLabel={i.subagent?"子代理":i.readable===false?(i.legacy?"旧版记录":"只有索引"):undefined}
              selectionMode={false} isChecked={false} searchQuery={query}
              launchTerminal={null} bordered={index!==0} openButtonId={"open-"+i.id}
              onOpen={()=>open(i.key)} onToggleChecked={()=>{}} onStartSelect={()=>{}} onLaunch={()=>{}}
              onCopyResume={()=>copy(i.id)} onCopyId={()=>copy(i.id)} onCopySource={()=>copy(i.source)}
              onDelete={()=>toast.info("会话删除在原应用中执行。")}/>)}
          </div>
        </section>
      </div>
    </main>: <div className="workbench-reader">
      <div className="workbench-reader-toolbar">
        <button className="workbench-reader-project" title={selectedItem.cwd||undefined} onClick={()=>{
          setProjectFilter(selectedItem.project||selectedItem.harness+":outside");
          if(provider&&provider!==selectedItem.harness)setProvider("");
          setSelected(null);
        }}><Folder size={14}/>{membershipLabel(selectedItem,selectedProject)}</button>
        <Button variant="ghost" size="sm" disabled={!data} onClick={()=>void loadRemoved()}>已删除</Button>
        <Button variant="ghost" size="sm" onClick={()=>setShowChain(v=>!v)}><GitFork size={15}/> 历史链</Button>
        {children.length>0&&<Button variant="ghost" size="sm" onClick={()=>setShowChain(true)}>子代理 {children.length}</Button>}
        {(data?.issues||[]).map(t=><span key={t}>{t}</span>)}
      </div>
      <div className="workbench-reader-body">
        <SessionReader key={selected.key+"@"+selected.version} session={meta(selectedItem)} appName={labels[selectedItem.harness]} transcript={{
          header:null,messages,isStreaming:progress,isLoading:progress&&!data,progress:{loaded:messages.length,total:data?.total??null},
          isError:Boolean(err),error:err,refetch:async()=>setStreamAttempt(v=>v+1)
        }} listQuery="" launchTerminal={null} hasPrev={navIndex>0} hasNext={navIndex>=0&&navIndex<shown.length-1}
          onPrev={()=>open(shown[navIndex-1].key)} onNext={()=>open(shown[navIndex+1].key)} onBack={()=>setSelected(null)}
          onLaunch={()=>{}} onCopy={copy} onOpenTerminalSettings={()=>{}} onReload={()=>setStreamAttempt(v=>v+1)}
          onDelete={()=>toast.info("会话删除在原应用中执行。")} onWorkbenchRow={rowAction}
          errorCount={failures.length} errorsView={<RecordSelectionPanel rows={failures} loading={progress}
            onInspect={row=>void edit(row as RecordRow)} onApply={keys=>bulk(keys)}/>}
          onWorkbenchOutline={outlineCheckbox} workbenchOutlineActions={outlineActions}/>
        {showChain&&<aside className="workbench-chain">
          {children.length>0&&<details open className="workbench-subagent-list">
            <summary>子代理 · {children.length}</summary>
            {children.map(child=><button key={child.key} type="button" title={child.id}
              onClick={()=>{open(child.key);setShowChain(true);}}>
              <span>{child.title}</span><code>{child.id.slice(0,8)}</code>
            </button>)}
          </details>}
          <h2>历史链</h2>{data?.lineage.map((v,i)=><section key={v.id+i}>
          <strong>{v.relation}{v.missing?" · 文件缺失":""}</strong><span>{v.title}</span><code>{v.id}</code>
          {v.base?.end_ordinal_exclusive!=null&&<span>基底边界 · {v.base.end_ordinal_exclusive}</span>}
          {v.fork&&<code>逻辑源 · {v.fork}</code>}
          {v.path&&<code>{v.path}</code>}
          {i>0&&!v.missing&&items.some(x=>x.key===selectedItem.harness+":"+v.thread)&&<button onClick={()=>{open(selectedItem.harness+":"+v.thread,selectedItem.harness==="codex"?v.id:"");setShowChain(true);}}>打开此节点</button>}
        </section>)}
        {data?.versions&&data.versions.length>1&&<><h2>此会话的文件版本</h2>{data.versions.map(v=><section key={v.id}><code>{v.id}</code><button onClick={()=>{open(selected.key,v.id);setShowChain(true);}}>打开版本</button></section>)}</>}
        </aside>}
      </div>
    </div>}
    {editor&&<div className="workbench-modal" role="dialog" aria-modal="true" aria-label="编辑消息"><div>
      <header><h2>{editor.kind==="user"||editor.kind==="assistant"?"编辑消息":"记录详情"}</h2><button onClick={()=>setEditor(null)} aria-label="关闭">×</button></header>
      <textarea value={text} readOnly={editor.kind!=="user"&&editor.kind!=="assistant"}
        onChange={e=>setText(e.target.value)} aria-label="消息正文"/>
      {editor.raw!=null&&<details><summary>原始记录</summary><pre>{JSON.stringify(editor.raw,null,2)}</pre></details>}
      <footer>{(editor.kind==="user"||editor.kind==="assistant")&&<Button variant="outline" disabled={working} onClick={()=>actions("edit",editor.key,text)}>只在工作台保存</Button>}
      <Button variant="outline" disabled={working} onClick={()=>actions("hide",editor.key)}>从工作台删去</Button>
      <Button variant="outline" disabled={working} onClick={()=>actions("restore",editor.key)}>恢复工作台改动</Button>
      {(editor.kind==="user"||editor.kind==="assistant")&&<Button disabled={working} onClick={()=>confirm("请先正常退出原应用。确定同步本文到原会话数据库和日志？")&&actions("native-edit",editor.key,text)}>写回原会话</Button>}</footer>
    </div></div>}
    {removed&&<div className="workbench-modal" role="dialog" aria-modal="true" aria-label="已删除记录"><div className="workbench-removed">
      <header><h2>已删除记录</h2><button onClick={()=>setRemoved(null)} aria-label="关闭">×</button></header>
      <RecordSelectionPanel rows={removed} restore loading={removedLoading} onApply={keys=>bulk(keys,true)}/>
    </div></div>}
    {update&&<div className="workbench-modal" role="dialog" aria-modal="true" aria-label="检查更新"><div>
      <header><h2>检查更新</h2><button onClick={()=>setUpdate(null)} aria-label="关闭">×</button></header>
      <p>当前版本 {update.current}{update.latest?` · GitHub 最新版本 ${update.latest}`:""}</p>
      {update.available?<><pre>{update.notes||"新版已发布。"}</pre>
        {!update.size?<p>此版本暂未提供可校验的 Windows 安装包。</p>:<>
          {downloadStatus==="error"&&<p role="alert">{updateDownload?.error}</p>}
          {downloadStatus==="ready"?<>
            <p>下载完成，SHA-256 校验通过。</p>
            <p className="break-all text-caption text-fg-2">{updateDownload?.path}</p>
            <Button onClick={()=>api("/api/update/show",{},{}).catch(notify)}>打开所在文件夹</Button>
          </>:downloadStatus==="checking"||downloadStatus==="downloading"?<>
            <progress aria-label="安装包下载进度" className="my-2 w-full" max={updateDownload?.total||update.size} value={updateDownload?.received||0}/>
            <p role="status">{downloadStatus==="checking"?"准备下载…":
              `${((updateDownload?.received||0)/1048576).toFixed(1)} / ${(update.size/1048576).toFixed(1)} MiB`}</p>
          </>:<Button disabled={downloadStarting} onClick={()=>void downloadUpdate()}>
            {downloadStatus==="error"?"重新下载":`下载安装包 · ${(update.size/1048576).toFixed(1)} MiB`}
          </Button>}
        </>}</>:
        <p>{update.latest?"当前已是最新版本。":"GitHub 暂无已发布版本。"}</p>}
    </div></div>}
  </div>;
}
void i18n.use(initReactI18next).init({lng:"zh",fallbackLng:"zh",resources:{zh:{translation:zh}},interpolation:{escapeValue:false}});
createRoot(document.getElementById("root")!).render(<Workbench/>);
