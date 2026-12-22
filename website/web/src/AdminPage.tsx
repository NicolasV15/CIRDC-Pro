import {useEffect,useRef,useState,type ReactNode} from 'react';
import {t,locale,stageLabel,auditLabel} from './i18n';
import {api,ApiError} from './api';
import {fmt,time,statusNames} from './format';
import Icon,{type IconName} from './Icon';
import {ResourceSettings} from './ResourceSettings';
import MaintenanceStatus from './MaintenanceStatus';
import {IndexStatus,OverviewCards} from './Overview';
import type {Index} from './types';
import CnkiAdminDesk from './CnkiAdminDesk';
import './admin.css';

export function Badge({state}:{state:string}){return <span className={'badge '+state}>{t(statusNames[state]||state)}</span>;}
type Section='overview'|'jobs'|'index'|'resources'|'cnki'|'accounts'|'audit';
const sections:[Section,string,IconName][]=[['overview','概览','database'],['jobs','更新作业','server'],['index','索引与预检','search'],['resources','资料与采集','file'],['cnki','知网投递与分片','download'],['accounts','账户','user'],['audit','审计记录','book']];
function sectionFromHash():Section{const value=location.hash.slice(1) as Section;return sections.some(([key])=>key===value)?value:'overview';}
type Confirm={key:string;label:string;run:()=>Promise<void>};

/** One button that asks again before an action that changes jobs or accounts. */
function ConfirmButton({id,confirm,setConfirm,label,confirmLabel,disabled,primary,describedBy,onConfirm}:{id:string;confirm:Confirm|null;setConfirm:(value:Confirm|null)=>void;label:string;confirmLabel:string;disabled?:boolean;primary?:boolean;describedBy?:string;onConfirm:()=>Promise<void>}){
 if(confirm?.key===id)return <span className="admin-confirm" role="group" aria-label={confirmLabel}><button type="button" className="danger" disabled={disabled} aria-describedby={describedBy} onClick={()=>{setConfirm(null);void onConfirm();}}>{confirmLabel}</button><button type="button" onClick={()=>setConfirm(null)}>{t('取消')}</button></span>;
 return <button type="button" className={primary?'primary':undefined} disabled={disabled} aria-describedby={describedBy} onClick={()=>setConfirm({key:id,label:confirmLabel,run:onConfirm})}>{label}</button>;
}
function compatibilityNotice(compat:any,coordinatorManaged:boolean):string{
 if(coordinatorManaged||compat?.code==='coordinator_managed')return t('当前由协调器统一托管维护任务，网页兼容引擎不可执行启动、恢复或重试；请改用采集与补全面板或根维护引擎。');
 if(!compat||compat.executable)return '';
 if(compat.owner==='historical_repair'||compat.code==='historical_repair_job')return t('该作业属于历史修复或受控模式任务，归属冻结运行环境 / 协调器，网页兼容引擎禁止接管。');
 if(compat.code==='collecting_run')return t('该作业当前处于分布式采集状态，归属根维护引擎 / 协调器，网页兼容引擎不可接管。');
 if(compat.code==='unsupported_stage')return t('该作业阶段超出网页兼容引擎支持范围，归属根维护引擎 / 协调器，网页管理端仅支持只读查看。');
 if(compat.code==='unsupported_task_kinds')return t('该作业包含网页兼容引擎不支持的任务类型，归属根维护引擎，请在根维护引擎中恢复或重试。');
 if(compat.code==='dirty_exports')return t('该作业存在根维护引擎延迟导出记录，归属根维护引擎，网页兼容引擎不可接管或标记完成。');
 if(compat.code==='unsupported_workers'||compat.code==='root_engine_params'||compat.code==='unsupported_params'||compat.owner==='root_engine')return t('该作业使用根维护引擎专有参数或多并发配置，归属根维护引擎，请在根维护引擎中恢复或重试。');
 return t('该作业超出网页兼容引擎可执行范围，网页管理端仅保留只读查询，请在对应维护引擎中操作。');
}
function Summary({label,value,state,detail,onOpen}:{label:string;value:ReactNode;state?:string;detail?:ReactNode;onOpen?:()=>void}){
 return <section className="panel admin-summary"><h3>{label}</h3><div className="admin-summary-value">{value}{state&&<Badge state={state}/>}</div>{detail&&<p className="muted">{detail}</p>}{onOpen&&<button type="button" className="text-button" onClick={onOpen}>{t('查看')}<Icon name="right"/></button>}</section>;
}

export default function AdminPage({current}:{current?:string}){
 const [section,setSection]=useState<Section>(sectionFromHash),[jobs,setJobs]=useState<any[]|null>(null),[selected,setSelected]=useState(''),[job,setJob]=useState<any>(),[index,setIndex]=useState<Index>();
 const [error,setError]=useState(''),[notice,setNotice]=useState<{key:string;values?:Record<string,string>}|null>(null),[busy,setBusy]=useState(false),[log,setLog]=useState(''),[diagnostics,setDiagnostics]=useState<any>(),[preview,setPreview]=useState<any>();
 const [params,setParams]=useState({stage:'all',publication:'',year:''}),[users,setUsers]=useState<any[]|null>(null),[events,setEvents]=useState<any[]|null>(null),[maintenance,setMaintenance]=useState<any>(),[maintenanceManaged,setMaintenanceManaged]=useState(false);
 const [username,setUsername]=useState(''),[newPassword,setNewPassword]=useState(''),[filter,setFilter]=useState(''),[confirm,setConfirm]=useState<Confirm|null>(null);
 const selectedRef=useRef(selected);selectedRef.current=selected;
 const refreshSeq=useRef(0),logSeq=useRef(0),refreshing=useRef(false);
 async function refresh(targetId?:string){
  const seq=++refreshSeq.current;
  refreshing.current=true;
  try{
   const [j,o]=await Promise.all([api('/api/admin/runs'),api('/api/admin/overview')]);
   if(seq!==refreshSeq.current)return;
   setJobs(j.items);setMaintenanceManaged(Boolean(j.maintenance_managed));setIndex(o.index);
   const id=targetId??(selectedRef.current||j.items[0]?.id||'');
   if(id){
    if(selectedRef.current!==id){selectedRef.current=id;setSelected(id);}
    const detail=await api('/api/admin/runs/'+id);
    if(seq!==refreshSeq.current)return;
    setJob(detail);
   }else setJob(undefined);
  }catch(e){
   if(seq===refreshSeq.current)setError((e as Error).message);
  }finally{
   if(seq===refreshSeq.current)refreshing.current=false;
  }
 }
 useEffect(()=>{
  void refresh();
  const timer=setInterval(()=>{if(!document.hidden&&!refreshing.current)void refresh();},5000);
  return()=>{refreshSeq.current++;clearInterval(timer);};
 },[]);
 async function accounts(){try{const [u,a]=await Promise.all([api('/api/admin/users'),api('/api/admin/audit')]);setUsers(u.items);setEvents(a.items);}catch(e){setError((e as Error).message);}}
 useEffect(()=>{void accounts();void api('/api/admin/maintenance').then(setMaintenance).catch(()=>setMaintenance(null));},[]);
 useEffect(()=>{const pop=()=>setSection(sectionFromHash());window.addEventListener('hashchange',pop);return()=>window.removeEventListener('hashchange',pop);},[]);
 function open(next:Section){setSection(next);setNotice(null);setError('');setConfirm(null);if(location.hash!=='#'+next)history.pushState({},'','#'+next);document.getElementById('admin-section-title')?.focus();}
 async function operation(action:string){setBusy(true);setError('');setNotice(null);try{
  const r=await api('/api/admin/actions/'+action,'POST',action==='resume'||action==='retry'?{run_id:selected}:params);
  if(action==='plan')setPreview(r);
  else if(action==='doctor')setDiagnostics(r);
  else{setNotice({key:'作业已提交：{id}',values:{id:r.run_id||selected}});setPreview(undefined);await refresh();}
 }catch(e){
  const compatCodes=new Set(['coordinator_managed','historical_repair_job','collecting_run','unsupported_stage','unsupported_task_kinds','dirty_exports','unsupported_workers','root_engine_params','unsupported_params']);
  if(e instanceof ApiError&&e.value?.code&&compatCodes.has(e.value.code)){
   const reason=compatibilityNotice({executable:false,code:e.value.code,owner:e.value.owner},e.value.code==='coordinator_managed');
   setError(reason||e.message);
  }else setError((e as Error).message);
 }finally{setBusy(false);}}
 async function userAction(action:string,name=username,active?:boolean){setError('');setNotice(null);try{
  await api('/api/admin/users/'+action,'POST',{username:name,password:newPassword,...(active!==undefined?{active}:{})});
  setNewPassword('');setNotice({key:'账户操作已完成。'});await accounts();
 }catch(e){setError((e as Error).message);}}
 const coordinatorManaged=maintenanceManaged||Boolean(maintenance&&maintenance.state!=='disabled'&&maintenance.service);
 const running=!!job&&['running','queued'].includes(job.status)&&job.observed_status!=='interrupted',latest=jobs?.[0];
 const jobIncompatible=Boolean((job?.compatibility&&!job.compatibility.executable)||coordinatorManaged);
 const jobCompatText=jobIncompatible?compatibilityNotice(job?.compatibility,coordinatorManaged):'';
 const startCompatText=coordinatorManaged?compatibilityNotice({executable:false,code:'coordinator_managed',owner:'coordinator'},true):'';
 const resumeDisabled=busy||running||jobIncompatible||job?.actions?.resume?.executable===false;
 const retryDisabled=busy||running||jobIncompatible||job?.actions?.retry?.executable===false;
 const failing=(jobs||[]).filter(j=>['failed','blocked','interrupted'].includes(j.status)).length;
 const visibleUsers=(users||[]).filter(u=>!filter||u.username.includes(filter.trim().toLowerCase()));
 const title=sections.find(([key])=>key===section)![1];
 return <main id="main" className="workspace admin-workspace admin-shell">
  <nav className="admin-nav" aria-label={t('工作台分区')}><span className="admin-nav-scope"><Icon name="lock"/>{t('仅本机管理入口')}</span>
   {sections.map(([key,label,icon])=><a key={key} href={'#'+key} aria-current={section===key?'page':undefined} onClick={e=>{e.preventDefault();open(key);}}><Icon name={icon}/>{t(label)}{key==='jobs'&&failing>0&&<span className="count-badge admin-alert">{failing}</span>}</a>)}
  </nav>
  <div className="admin-content">
   <header className="admin-heading"><h1 id="admin-section-title" tabIndex={-1}>{t(title)}</h1></header>
   {error&&<div className="error-box" role="alert">{t(error)}</div>}{notice&&<div className="notice" role="status">{t(notice.key,notice.values)}</div>}
   {section==='overview'&&<div className="admin-summaries">
    <Summary label={t('最新作业')} value={latest?<code>{latest.id.slice(0,8)}</code>:t('暂无作业')} state={latest?.status} detail={latest?time(latest.created_at):undefined} onOpen={()=>open('jobs')}/>
    <Summary label={t('失败或受限作业')} value={fmt(failing)} onOpen={()=>open('jobs')}/>
    <Summary label={t('搜索索引')} value={index?.overview?fmt(index.overview.papers):'—'} state={index?.phase} detail={t('索引中的论文记录')} onOpen={()=>open('index')}/>
    <Summary label={t('采集与补全')} value={maintenance?.service||t('未配置')} detail={maintenance?t('待提交结果 {n}',{n:String(maintenance.pending_results??'—')}):maintenance===null?t('暂时无法读取采集状态'):undefined} onOpen={()=>open('resources')}/>
    <Summary label={t('网站账户')} value={users?fmt(users.length):'—'} detail={users?t('自主注册 {self} · 已停用 {disabled}',{self:String(users.filter(u=>u.origin==='self').length),disabled:String(users.filter(u=>!u.active).length)}):undefined} onOpen={()=>open('accounts')}/>
   </div>}
   {section==='jobs'&&<div className="admin-grid"><aside className="admin-aside">
    <section className="panel"><h2>{t('启动更新')}</h2>
     <label>{t('更新阶段')}<select value={params.stage} onChange={e=>{setParams({...params,stage:e.target.value});setPreview(undefined);}}>{[['all',t('全部阶段')],['catalog',t('刊会目录')],['metadata',t('论文元数据')],['enrich',t('摘要与关键词')]].map(([v,l])=><option value={v} key={v}>{l}</option>)}</select></label>
     <label>{t('刊会编号')}<input inputMode="numeric" value={params.publication} placeholder={t('留空表示全部')} onChange={e=>{setParams({...params,publication:e.target.value});setPreview(undefined);}}/></label>
     <label>{t('年份')}<input type="number" value={params.year} placeholder={t('留空表示全部')} onChange={e=>{setParams({...params,year:e.target.value});setPreview(undefined);}}/></label>
     <button className="wide" disabled={busy} onClick={()=>void operation('plan')}>{t('预览更新范围')}</button>
     {startCompatText&&<p id="admin-start-compat-reason" className="hint">{startCompatText}</p>}
     {preview&&<><div className="preview"><p><span>{t('范围：')}</span>{params.publication||t('全部刊会')} / {params.year||t('全部年份')} / {stageLabel(params.stage)}</p><p>{t('期刊 ')}{fmt(preview.journals)}{t(' · 会议系列 ')}{fmt(preview.conference_series)}</p><p>{t('历史元数据文件 ')}{fmt(preview.existing_article_files)}</p></div>
      <ConfirmButton id="update" confirm={confirm} setConfirm={setConfirm} primary disabled={busy||coordinatorManaged} describedBy={startCompatText?'admin-start-compat-reason':undefined} label={t('按此范围启动后台作业')} confirmLabel={t('确认启动后台作业')} onConfirm={()=>operation('update')}/></>}
    </section>
    <section className="panel jobs-list"><h2>{t('最近作业')}</h2>{jobs===null?<p className="muted" role="status">{t('正在读取…')}</p>:!jobs.length?<p className="muted">{t('暂无更新作业。')}</p>:jobs.map(j=><button key={j.id} type="button" className={'job-option '+(j.id===selected?'selected':'')} aria-pressed={j.id===selected} onClick={()=>{selectedRef.current=j.id;setSelected(j.id);setLog('');logSeq.current++;setConfirm(null);void refresh(j.id);}}><span className="job-option-top"><Badge state={j.status}/><small>{time(j.created_at)}</small></span><code>{j.id}</code></button>)}</section>
   </aside><section className="panel job-detail"><div className="section-heading"><h2>{t('作业详情')}</h2>{job&&<Badge state={job.observed_status||job.status}/>}</div>{job?<>
    <code className="job-id">{job.id}</code><p className="muted">{t('心跳 ')}{time(job.heartbeat)}{t(' · 阶段 ')}{stageLabel(job.params?.stage||'all')}</p>
    <div className="job-counts">{['done','pending','failed','blocked','deferred'].map(k=><div key={k} className={'job-count job-count-'+k}><span>{t(statusNames[k]||k)}</span><strong>{fmt(job.counts?.[k])}</strong></div>)}</div>
    <p className="hint">{t('单位：任务数')}</p>
    {job.error&&<div className="error-box">{t(job.error)}</div>}
    {jobCompatText&&<p id="admin-job-compat-reason" className="hint">{jobCompatText}</p>}
    <div className="actions">
     <ConfirmButton id="resume" confirm={confirm} setConfirm={setConfirm} disabled={resumeDisabled} describedBy={jobCompatText?'admin-job-compat-reason':undefined} label={t('恢复待办任务')} confirmLabel={t('确认恢复待办任务')} onConfirm={()=>operation('resume')}/>
     <ConfirmButton id="retry" confirm={confirm} setConfirm={setConfirm} disabled={retryDisabled} describedBy={jobCompatText?'admin-job-compat-reason':undefined} label={t('重试失败 / 受限任务')} confirmLabel={t('确认重试失败 / 受限任务')} onConfirm={()=>operation('retry')}/>
     <button onClick={()=>{const req=++logSeq.current,id=selected;void api('/api/admin/runs/'+id+'/logs').then(r=>{if(req===logSeq.current&&selectedRef.current===id)setLog(r.log);}).catch(e=>{if(req===logSeq.current)setError(e.message);});}}>{t('读取运行日志')}</button>
    </div>
    <details><summary>{t('已导入 / 已抓取记录统计')}</summary><pre>{JSON.stringify(job.stats,null,2)}</pre></details>
    <h3>{t('失败与受限记录')}</h3>{!job.errors?.length?<p className="muted">{t('当前没有失败记录。')}</p>:<div className="table-scroll"><table><thead><tr><th>{t('阶段 / 任务')}</th><th>{t('状态')}</th><th>{t('原因')}</th></tr></thead><tbody>{job.errors.map((e:any,i:number)=><tr key={i}><td>{stageLabel(e.kind)}<br/><code>{e.task_key}</code></td><td><Badge state={e.status}/></td><td>{t(e.error)}</td></tr>)}</tbody></table></div>}
    {!!job.deferred?.length&&<details><summary>{t('待后续发布的目录任务')}</summary><pre>{JSON.stringify(job.deferred,null,2)}</pre></details>}
    {log&&<details open><summary>{t('日志末尾（最多 64 KiB）')}</summary><pre>{log}</pre></details>}
   </>:<p className="muted">{jobs===null?t('正在读取…'):t('暂无更新作业。')}</p>}</section></div>}
   {section==='index'&&<><OverviewCards overview={index?.overview}/><div className="admin-grid admin-grid-index"><section className="admin-column"><IndexStatus index={index}/><section className="panel"><h2>{t('服务预检')}</h2><p className="muted">{t('检查数据库、目录与迁移状态。')}</p><button disabled={busy} onClick={()=>void operation('doctor')}>{t('执行预检')}</button>{diagnostics&&<pre>{JSON.stringify(diagnostics,null,2)}</pre>}</section></section>
    <section className="panel"><h2>{t('字段覆盖')}</h2>{!index?.overview?.field_states?.length?<p className="muted">{t('暂无字段统计。')}</p>:<div className="table-scroll"><table><thead><tr><th>{t('摘要')}</th><th>{t('关键词')}</th><th className="numeric">{t('论文数')}</th></tr></thead><tbody>{index.overview.field_states.map((s,i)=><tr key={i}><td><Badge state={s.abstract_state}/></td><td><Badge state={s.keywords_state}/></td><td className="numeric">{fmt(s.n)}</td></tr>)}</tbody></table></div>}<p className="hint">{t('采样时间：')}{time(index?.overview?.sampled_at)}</p></section></div></>}
   {section==='resources'&&<div className="admin-stack"><MaintenanceStatus api={api}/><ResourceSettings api={api}/></div>}
   {section==='cnki'&&<CnkiAdminDesk/>}
   {section==='accounts'&&<div className="admin-grid"><aside className="admin-aside"><section className="panel"><h2>{t('新增读者 / 重置密码')}</h2><label>{t('用户名')}<input value={username} onChange={e=>setUsername(e.target.value)} autoComplete="off"/></label><label>{t('初始 / 重置密码')}<input value={newPassword} onChange={e=>setNewPassword(e.target.value)} type="password" minLength={8} autoComplete="new-password"/></label><p className="hint">{t('新建或重置后须在首次登录时改密。')}</p>
    <div className="actions"><button className="primary" disabled={!username||newPassword.length<8} onClick={()=>void userAction('create')}>{t('新增读者')}</button><ConfirmButton id={'reset:'+username} confirm={confirm} setConfirm={setConfirm} disabled={!username||newPassword.length<8} label={t('重置密码')} confirmLabel={t('确认重置 {name} 的密码',{name:username})} onConfirm={()=>userAction('reset')}/></div></section></aside>
    <section className="panel admin-column"><div className="section-heading"><h2>{t('网站账户')}</h2><input className="admin-filter" type="search" aria-label={t('按用户名筛选账户')} placeholder={t('筛选用户名')} value={filter} onChange={e=>setFilter(e.target.value)}/></div>
     {users===null?<p className="muted" role="status">{t('正在读取…')}</p>:!visibleUsers.length?<p className="muted">{t('没有匹配的账户。')}</p>:<div className="table-scroll"><table><thead><tr><th>{t('用户名')}</th><th>{t('权限')}</th><th>{t('来源')}</th><th>{t('状态')}</th><th>{t('操作')}</th></tr></thead><tbody>{visibleUsers.map(u=><tr key={u.username}><td><button type="button" className="text-button" onClick={()=>setUsername(u.username)}>{u.username}</button></td><td>{u.role==='admin'?t('管理员'):t('读者')}</td><td>{u.origin==='self'?t('自主注册'):t('管理员开通')}</td><td><span className={'badge '+(u.active?'complete':'paused')}>{u.active?t('已启用'):t('已禁用')}</span>{u.must_change?t(' · 待改密'):''}</td>
      <td>{u.username===current?<span className="muted">{t('当前账户')}</span>:u.active?<ConfirmButton id={'disable:'+u.username} confirm={confirm} setConfirm={setConfirm} label={t('禁用')} confirmLabel={t('确认禁用')} onConfirm={()=>userAction('active',u.username,false)}/>:<button type="button" className="compact" onClick={()=>void userAction('active',u.username,true)}>{t('启用')}</button>}</td></tr>)}</tbody></table></div>}</section></div>}
   {section==='audit'&&<section className="panel"><h2>{t('最近管理操作')}</h2>{events===null?<p className="muted" role="status">{t('正在读取…')}</p>:!events.length?<p className="muted">{t('暂无记录。')}</p>:<div className="table-scroll"><table><thead><tr><th>{t('时间')}</th><th>{t('操作者')}</th><th>{t('动作')}</th><th>{t('对象')}</th></tr></thead><tbody>{events.map(e=><tr key={e.id}><td>{new Date(e.at*1000).toLocaleString(locale())}</td><td>{e.actor}</td><td>{auditLabel(e.action)}</td><td>{e.target}</td></tr>)}</tbody></table></div>}</section>}
  </div>
 </main>;
}
