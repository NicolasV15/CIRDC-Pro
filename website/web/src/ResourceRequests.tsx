import {useEffect,useMemo,useRef,useState} from 'react';
import {t} from './i18n';
type API=(path:string,method?:string,data?:unknown)=>Promise<any>;
export function ResourceRequests({api,jobs=[]}:{api:API;jobs?:any[]}){
 const [value,setValue]=useState<any>(),[error,setError]=useState('');
 const loading=useRef(false);
 useEffect(()=>{
  let active=true;
  async function load(){
   if(loading.current)return;
   loading.current=true;
   try{const v=await api('/api/admin/resource-requests');if(active){setValue(v);setError('');}}
   catch{if(active)setError('接口诊断暂不可读取');}
   finally{loading.current=false;}
  }
  void load();
  const timer=setInterval(()=>{if(!document.hidden)void load();},5000);
  return()=>{active=false;clearInterval(timer);};
 },[api]);
 const jobIds=useMemo(()=>new Set(jobs.map(j=>j.id)),[jobs]);
 const requestIds=useMemo(()=>new Set((value?.requests||[]).map((r:any)=>r.id)),[value]);
 const eventIdsByRequest=useMemo(()=>{
  const map=new Map<string,string[]>();
  for(const e of value?.events||[]){
   const reqId=e?.detail?.request_id,id=e?.detail?.id;
   if(reqId&&id){const list=map.get(reqId);if(list)list.push(id);else map.set(reqId,[id]);}
  }
  return map;
 },[value]);
 return <div className="resource-node-diagnostics"><h3>{t('API 请求与回执诊断')}</h3>{error&&<p role="alert">{t(error)}</p>}
  {value&&<><h4>{t('最近回执')}</h4><table><thead><tr><th>{t('论文编号')}</th><th>{t('回执 ID')}</th><th>{t('任务 ID 与历史')}</th></tr></thead><tbody>{(value.requests||[]).map((r:any)=><tr key={r.id} id={'resource-receipt-'+r.id}><td>{r.number}</td><td><code>{r.id}</code></td><td>{Object.values(r.references_json||{}).flatMap((ref:any)=>ref?.jobs||[]).map((id:any)=><div key={id}>{jobIds.has(id)?<a href={'#resource-job-'+id}><code>{id}</code></a>:<code>{id}</code>}</div>)}<details><summary>{t('关联记录')}</summary><pre>{JSON.stringify({references:r.references_json,history:r.history,api_request_ids:eventIdsByRequest.get(r.id)||[]},null,2)}</pre></details></td></tr>)}</tbody></table>
  <h4>{t('接口错误与原始异常（已脱敏）')}</h4><table><thead><tr><th>{t('时间')}</th><th>{t('回执 ID')}</th><th>{t('详情')}</th></tr></thead><tbody>{(value.events||[]).map((e:any)=><tr key={e.id}><td>{new Date(e.at*1000).toLocaleString()}</td><td>{requestIds.has(e.target)?<a href={'#resource-receipt-'+e.target}><code>{e.target}</code></a>:<code>{e.target||'—'}</code>}</td><td><details><summary>{e.detail.phase||e.action} · {e.detail.error||e.detail.number}</summary><pre>{JSON.stringify(e.detail,null,2)}</pre></details></td></tr>)}</tbody></table></>}
 </div>;
}
