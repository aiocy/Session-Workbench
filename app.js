"use strict";
const token = location.hash.slice(1);
const find = id => document.getElementById(id);
const providers = {codex:"Codex", agy:"Antigravity"};
const labels = {user:"用户",assistant:"AI 回复",tool:"工具调用",error:"失败 / 警告",reasoning:"执行摘要",system:"系统"};
const state = {items:[],harness:"",key:"",version:"",kind:"chat",page:0,q:"",hidden:false,view:null};
let viewRequest=0, toastTimer, searchTimer;
function node(tag,text="",className=""){
  const e=document.createElement(tag);e.textContent=text;
  if(className)e.className=className;
  return e;
}
function button(label,click,cls=""){
  const b=node("button",label,cls);b.type="button";b.onclick=click;return b;
}
function toast(text){
  clearTimeout(toastTimer);find("toast").hidden=false;find("toast").textContent=text;
  toastTimer=setTimeout(()=>find("toast").hidden=true,6500);
}
function query(extra={}){
  return new URLSearchParams({key:state.key,version:state.version,kind:state.kind,page:state.page,q:state.q,hidden:state.hidden?"1":"0",...extra});
}
async function api(url,body){
  const opts={headers:{"X-Workbench-Token":token}};
  if(body){opts.method="POST";opts.headers["Content-Type"]="application/json";opts.body=JSON.stringify(body)}
  const response=await fetch(url,opts);
  if(!response.ok)throw Error((await response.json()).error);
  return response;
}
async function attempt(fn){try{await fn()}catch(e){toast(e.message)}}
function tabs(where,options,value,click){
  where.replaceChildren(...options.map(([id,label])=>{
    const b=button(label,()=>click(id));b.setAttribute("aria-pressed",String(value===id));return b;
  }));
}
function sessions(){
  tabs(find("harnesses"),[["","全部"],["codex","Codex"],["agy","Antigravity"]],state.harness,id=>{state.harness=id;sessions()});
  const q=find("session-query").value.toLowerCase().trim();
  const items=state.items.filter(i=>(!state.harness||i.harness===state.harness)&&
     (!q||[i.id,i.title,i.cwd,i.source].some(x=>String(x||"").toLowerCase().includes(q))));
  find("session-count").textContent=items.length+" 条";
  find("sessions").replaceChildren(...items.map(i=>{
    const b=button("",()=>select(i.key),"session"+(i.key===state.key?" active":""));
    const sub=node("small");sub.append(node("span",providers[i.harness],"provider "+i.harness),
      document.createTextNode((i.updated||"").slice(0,10)+(i.archived?" · 已归档":"")));
    b.append(node("strong",i.title),sub);b.title=i.cwd+"\n"+i.id;return b;
  }));
}
async function loadCatalog(refresh=false){
  const response=await api("/api/catalog"+(refresh?"?refresh=1":""));
  const data=await response.json();
  state.items=data.items.sort((a,b)=>Date.parse(b.updated||0)-Date.parse(a.updated||0));
  sessions();
  if(data.issues.length)toast(data.issues.join("；"));
}
function select(key,version=""){
  state.key=key;state.version=version;state.kind="chat";state.page=0;state.q="";state.hidden=false;
  sessions();renderShell();attempt(loadView);
}
function renderShell(){
  const item=state.items.find(i=>i.key===state.key);
  const head=node("header","","view-head");
  head.append(node("h1",item?.title||state.key),node("div",[providers[item?.harness],item?.cwd||"未绑定工作区",item?.id].filter(Boolean).join(" · "),"meta"));
  const toolbar=node("div","","toolrow"),search=node("input");search.type="search";
  search.placeholder="搜索当前会话正文";search.value=state.q;search.setAttribute("aria-label","搜索当前会话正文");
  search.oninput=()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{state.q=search.value;state.page=0;attempt(loadView)},220)};
  const check=node("label","","check"),input=node("input");input.type="checkbox";input.checked=state.hidden;
  input.onchange=()=>{state.hidden=input.checked;state.page=0;attempt(loadView)};
  check.append(input,node("span","显示已删除"));
  const actions=node("div","","toolrow");actions.id="entry-kinds";actions.className="toolrow segmented";
  toolbar.append(search,check,button("导出 JSONL",()=>attempt(exportRows),"action"));
  const notes=node("div");notes.id="notes";
  head.append(toolbar,actions,notes);
  const cards=node("div","正在读取会话…","cards");cards.id="cards";
  const pager=node("footer","","pager");pager.id="pager";
  find("workspace").replaceChildren(head,cards,pager);
}
async function loadView(){
  const request=++viewRequest;
  let view;
  try{view=await (await api("/api/view?"+query())).json()}
  catch(e){if(request===viewRequest)find("cards").textContent=e.message;throw e}
  if(request!==viewRequest)return;
  state.view=view;state.page=view.page;
  renderView(view);renderLineage(view);
}
function renderView(view){
  const counts=view.counts;
  tabs(find("entry-kinds"),[["chat",`对话 ${(counts.user||0)+(counts.assistant||0)}`],["","所有记录"],
    ["error",`失败 / 警告 ${counts.error||0}`],["tool","工具"],["reasoning","执行摘要"],["system","系统"]],state.kind,
    id=>{state.kind=id;state.page=0;attempt(loadView)});
  const notes=find("notes");
  notes.replaceChildren(...view.issues.map(n=>node("div",n,"notice")));
  if(view.cut){
    const n=node("div","此草稿已截断。 ","notice");
    n.append(button("恢复截断",()=>mutate("uncut")));notes.append(n);
  }
  const cards=find("cards");
  cards.replaceChildren(...view.rows.map(row=>card(row,view)));
  if(!view.rows.length)cards.append(node("div","没有符合筛选条件的条目。","empty"));
  cards.scrollTop=0;
  const pager=find("pager"),last=Math.max(0,Math.ceil(view.total/60)-1);
  const controls=node("div");
  for(const [label,target] of [["首页",0],["上一页",state.page-1],["下一页",state.page+1],["末页",last]]){
    const b=button(label,()=>{state.page=target;attempt(loadView)});
    b.disabled=target<0||target>last||target===state.page;controls.append(b);
  }
  pager.replaceChildren(node("span",`${view.total} 条 · 第 ${view.page+1} / ${last+1} 页`),controls);
}
function card(row,view){
  const el=node("article","",`card ${row.kind}${row.hidden?" hidden":""}`);
  const head=node("div","","cardtop");
  head.append(node("strong",(labels[row.kind]||row.kind)+(row.edited?" · 已编辑":"")+(row.hidden?" · 已删除":"")),
    node("span",[row.time?.replace("T"," ").slice(0,19),view.item.harness==="agy"&&row.turn?"步骤 "+row.turn:""].filter(Boolean).join(" · "),"muted"));
  const footer=node("div","","cardfooter");
  footer.append(button(row.long?"展开详情":"详情",()=>attempt(()=>detail(row,false))));
  if(row.hidden){
    if(!row.past_cut)footer.append(button("恢复",()=>mutate("restore",row.key)));
  }else{
    footer.append(button("编辑草稿",()=>attempt(()=>detail(row,true))),button("从草稿删去",()=>mutate("hide",row.key)),
      button("草稿保留到此",()=>{if(confirm("将这条之后的记录从草稿隐藏？可恢复。"))mutate("cut",row.key)}));
    if(row.edited)footer.append(button("撤销编辑",()=>mutate("restore",row.key)));
    if(view.item.harness==="agy"&&row.kind==="assistant"&&row.turn){
      footer.append(button("原生截断到此",()=>{if(confirm("将 Antigravity 原会话保留到这条回复？请先退出 Antigravity。工具会备份聊天数据。"))mutate("native-agy-cut",row.key)},"action"));
    }
    if(view.item.harness==="codex"&&row.kind==="assistant"&&row.key.startsWith("c:item:")&&view.version===view.item.version){
      footer.append(button("在 Codex 分支到此轮",()=>{if(confirm("用 Codex 的原始轮次创建新会话？本地草稿的改动不会带入。"))mutate("native-fork",row.key)},"action"));
      if(view.item.mode==="paginated")footer.append(button("在 Codex 截断到此轮",()=>{
        if(confirm("原生截断会保留此完整轮次，移除后续轮次。确定修改这条 Codex 会话？"))mutate("native-revert",row.key);
      },"action"));

    }
  }
  el.append(head,node("p",row.text),footer);return el;
}
function renderLineage(view){
  const root=find("lineage");root.replaceChildren();
  for(const line of view.lineage){
    const r=node("div","","chain-row");
    const label=line.relation+(line.missing?" · 文件缺失":"");
    r.append(node("div",label,"label"),node("strong",line.title||line.id),node("div",line.id,"source"));
    if(line.base?.end_ordinal_exclusive!=null)r.append(node("div",`基底保留到序号 ${line.base.end_ordinal_exclusive} 之前`,"muted"));
    if(line.fork && line.fork!==line.base?.thread_id){
      r.append(node("div","逻辑来源  "+line.fork,"source"));
      if(state.items.some(i=>i.key==="codex:"+line.fork))r.append(button("打开逻辑来源",()=>select("codex:"+line.fork)));
    }
    if(line.path)r.append(node("div",line.path,"source"));
    const dest=view.item.harness+":"+line.thread;
    if(!line.missing&&state.items.some(i=>i.key===dest)&&!(dest===state.key&&line.id===view.version)&&line.relation!=="当前会话")
      r.append(button("打开此节点",()=>select(dest,view.item.harness==="codex"?line.id:"")));
    root.append(r);
  }
  if(view.versions.length>1){
    root.append(node("h2","此会话的文件版本","chain-heading"));
    for(const v of view.versions){
      const r=node("div","","chain-row");r.append(node("div",v.id,"source"),
        button(v.id===view.version?"当前查看版本":"打开版本",()=>select(state.key,v.id)));root.append(r);
    }
  }
}
async function detail(row,edit){
  const full=await (await api("/api/entry?"+query({entry:row.key}))).json();
  const dlg=find("detail");find("detail-title").textContent=(edit?"编辑草稿 · ":"")+(labels[row.kind]||row.kind);
  const body=find("detail-body");body.replaceChildren(node("div",full.source,"source"));
  if(edit){
    const input=node("textarea");input.value=full.text;input.setAttribute("aria-label","草稿正文");
    body.append(input,button("保存草稿",()=>{dlg.close();mutate("edit",row.key,{text:input.value})},"action"));
  }else{
    body.append(node("pre",full.text));
    if(full.raw){
      const exp=node("details");exp.append(node("summary","原始记录"),node("pre",JSON.stringify(full.raw,null,2),"raw"));body.append(exp);
    }
  }
  dlg.showModal();
}
function mutate(action,target="",extra={}){
  attempt(async ()=>{
    if(action.startsWith("native-"))toast("正在处理原生会话…");
    const res=await (await api("/api/action?"+query(),{action,target,...extra})).json();
    if(action==="native-fork"){await loadCatalog();toast(res.thread?"已创建 Codex 分支 "+res.thread:"请刷新核对新分支");if(res.thread)select("codex:"+res.thread)}
    else if(action==="native-revert"){await loadCatalog();state.version="";state.page=0;await loadView();toast("Codex 原生截断完成")}
    else{await loadView();toast(res.backup?"原生截断完成，备份位于 "+res.backup:"草稿已更新")}
  });
}
async function exportRows(){
  const res=await api("/api/export?"+query());
  const url=URL.createObjectURL(await res.blob());
  const a=node("a");a.href=url;a.download=`${state.view?.item?.id||"conversation"}.jsonl`;a.click();
  setTimeout(()=>URL.revokeObjectURL(url),3000);
}
find("close-detail").onclick=()=>find("detail").close();
find("session-query").oninput=sessions;
find("refresh").onclick=()=>attempt(async()=>{await loadCatalog(true);if(state.key)await loadView();toast("已刷新")});
attempt(()=>loadCatalog());
