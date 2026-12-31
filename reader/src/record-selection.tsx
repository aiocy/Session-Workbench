import {useEffect,useMemo,useState} from "react";
import {Button} from "@/components/ui/button";

export type SelectableRecord={key:string;kind:string;text:string;time:string;source:string};
const PAGE_SIZE=100;
const labels:Record<string,string>={user:"用户",assistant:"助手",error:"失败 / 警告",tool:"工具",reasoning:"执行摘要",system:"系统"};

export function RecordSelectionPanel({rows,restore=false,onInspect,onApply,loading=false}:{
  rows:SelectableRecord[];restore?:boolean;onInspect?:(row:SelectableRecord)=>void;
  onApply:(keys:string[])=>Promise<boolean>;loading?:boolean;
}){
  const [selected,setSelected]=useState(new Set<string>());
  const [page,setPage]=useState(0);
  const [search,setSearch]=useState("");
  const [working,setWorking]=useState(false);
  const filtered=useMemo(()=>{
    const needle=search.trim().toLocaleLowerCase();
    return needle?rows.filter(row=>(row.text+" "+row.source).toLocaleLowerCase().includes(needle)):rows;
  },[rows,search]);
  const last=Math.max(0,Math.ceil(filtered.length/PAGE_SIZE)-1);
  const current=Math.min(last,page);
  const visible=filtered.slice(current*PAGE_SIZE,(current+1)*PAGE_SIZE);
  const all=filtered.length>0&&filtered.every(row=>selected.has(row.key));
  useEffect(()=>{
    const keys=new Set(rows.map(row=>row.key));
    setSelected(previous=>new Set([...previous].filter(key=>keys.has(key))));
  },[rows]);
  function toggle(key:string,checked:boolean){
    setSelected(previous=>{
      const next=new Set(previous);
      if(checked)next.add(key);else next.delete(key);
      return next;
    });
  }
  async function apply(){
    if(!selected.size||working)return;
    if(!restore&&!confirm(`从工作台删除选中的 ${selected.size} 条记录？可以在「已删除」里恢复。`))return;
    setWorking(true);
    try{if(await onApply([...selected]))setSelected(new Set());}
    finally{setWorking(false);}
  }
  return <section className="workbench-record-panel" aria-label={restore?"已删除记录":"报错与警告"}>
    <div className="workbench-record-toolbar">
      <label><input type="checkbox" checked={all} onChange={e=>{
        const checked=e.target.checked;
        setSelected(previous=>{
          const next=new Set(previous);
          for(const row of filtered){if(checked)next.add(row.key);else next.delete(row.key);}
          return next;
        });
      }}/>全选当前筛选</label>
      <input type="search" aria-label="筛选记录" placeholder={restore?"搜索已删除记录":"筛选报错正文或来源"} value={search}
        onChange={e=>{setSearch(e.target.value);setPage(0);}}/>
      <span>{filtered.length} 条 · 已选 {selected.size}</span>
      <Button size="sm" disabled={working||!selected.size} onClick={()=>void apply()}>{restore?"恢复所选":"从工作台删除所选"}</Button>
    </div>
    <div className="workbench-record-list">
      {!visible.length&&<p>{loading?"正在读取记录…":restore?"没有已删除的记录。":"当前筛选没有报错或警告。"}</p>}
      {visible.map(row=><article className="workbench-record" key={row.key}>
        <header><label><input type="checkbox" checked={selected.has(row.key)}
          onChange={e=>toggle(row.key,e.target.checked)}/>{labels[row.kind]||row.kind}</label>
          <span title={row.source}>{[row.time.replace("T"," ").slice(0,19),row.source].filter(Boolean).join(" · ")}</span>
          {onInspect&&<Button size="sm" variant="ghost" onClick={()=>onInspect(row)}>原始记录</Button>}
        </header>
        <pre>{row.text}</pre>
      </article>)}
    </div>
    {last>0&&<div className="workbench-record-pages"><span>第 {current+1} / {last+1} 页</span>
      <Button size="sm" variant="ghost" disabled={current===0} onClick={()=>setPage(current-1)}>上一页</Button>
      <Button size="sm" variant="ghost" disabled={current===last} onClick={()=>setPage(current+1)}>下一页</Button>
    </div>}
  </section>;
}
