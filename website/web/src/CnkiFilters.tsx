import {useEffect,useId,useState} from 'react';
import {api} from './api';
import {fmt} from './format';
import {t} from './i18n';
import {cnkiAdvisorParameters} from './cnkiCitations';
import CnkiTierAndTrackFilter from './CnkiTierAndTrackFilter';
import type {CnkiTaxonomyFilters, CnkiTaxonomyOverview} from './cnkiTaxonomy';
import type {UnifiedFilters} from './unifiedSearch';

type Advisor={institution:string;advisor:string;total:number;doctoral:number;master:number;year_from:number|null;year_to:number|null;top_keywords:{name:string}[];top_majors:{name:string}[]};
export const cnkiFlagLabels=()=>({
 excellent:t('优秀论文'),highly_cited:t('高被引'),hot:t('热点论文'),online_first:t('网络首发'),
});
export const cnkiFundFilterLabels=()=>({
 any:t('任意基金资助'),national:t('国家级基金'),nsfc:t('国家自然科学基金 (NSFC)'),provincial:t('省部级基金'),
});
export type CnkiFilterOverview=CnkiTaxonomyOverview&{
 majors?:{name:string}[];
 flag_counts?:Partial<Record<keyof ReturnType<typeof cnkiFlagLabels>,number>>;
 fund_counts?:Partial<Record<keyof ReturnType<typeof cnkiFundFilterLabels>,number>>;
 special_topics?:{name:string;count:number}[];
};
/** CNKI conditions share the unified page's apply/reset and URL state. Lineage reads only stored metadata. */
export default function CnkiFilters({filters,applied,overview,defaultOpen,formId,onApply,onChange,onAdvisor}:{
 filters:UnifiedFilters; applied:UnifiedFilters; overview?:CnkiFilterOverview;
 defaultOpen:boolean; formId:string; onApply:(patch:Partial<CnkiTaxonomyFilters>)=>void;
 onChange:(key:keyof UnifiedFilters,value:string)=>void; onAdvisor:(institution:string,advisor:string)=>void;
}){
 const id=useId(),[open,setOpen]=useState(false),[items,setItems]=useState<Advisor[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState(''),[retry,setRetry]=useState(0);
 useEffect(()=>{
  if(!open)return;const controller=new AbortController();let active=true;setBusy(true);setError('');setItems([]);
  void api('/api/cnki/advisors?'+cnkiAdvisorParameters(applied),'GET',undefined,controller.signal)
   .then(value=>{if(active)setItems(value.items);}).catch(reason=>{if(active&&!controller.signal.aborted)setError((reason as Error).message);})
   .finally(()=>{if(active)setBusy(false);});
  return()=>{active=false;controller.abort();};
 },[open,applied.institution,applied.advisor,applied.degree,retry]);
 const flagLabels=cnkiFlagLabels(),fundLabels=cnkiFundFilterLabels();
 const flags=Object.keys(flagLabels) as (keyof typeof flagLabels)[];
 const selectedFlags=new Set(filters.cnki_flag.split(',').map(key=>key.trim()));
 function toggleFlag(key:keyof typeof flagLabels,checked:boolean){
  onChange('cnki_flag',flags.filter(flag=>flag===key?checked:selectedFlags.has(flag)).join(','));
 }
 return <section className="filter-source-group cnki-filters" aria-label={t('知网硕博')}>
  <h2 className="filter-source-heading">{t('知网硕博')}</h2>
  <CnkiTierAndTrackFilter filters={filters} overview={overview} defaultOpen={defaultOpen} onApply={onApply}/>
  <label>{t('学位级别')}<select form={formId} name="degree" value={filters.degree} onChange={e=>onChange('degree',e.target.value)}><option value="">{t('全部')}</option><option value="doctoral">{t('博士')}</option><option value="master">{t('硕士')}</option></select></label>
  {(['institution','advisor','major','clc'] as const).map(key=><label key={key}>{t({institution:'学位授予单位',advisor:'导师',major:'学科专业',clc:'中图分类号'}[key])}<input form={formId} name={key} value={filters[key]} list={key==='institution'||key==='major'?id+'-'+key:undefined} onChange={e=>onChange(key,e.target.value)} maxLength={key==='clc'?32:120}/></label>)}
  <datalist id={id+'-institution'}>{Array.from(new Set(overview?.institutions?.map(item=>item.name))).map(name=><option key={name} value={name}/>)}</datalist>
  <datalist id={id+'-major'}>{overview?.majors?.map(item=><option key={item.name} value={item.name}/>)}</datalist>
  <label className="cnki-fulltext-filter"><input type="checkbox" form={formId} name="has_fulltext" checked={filters.has_fulltext==='1'} onChange={e=>onChange('has_fulltext',e.target.checked?'1':'')}/><span>{t('仅显示全文可用论文')}</span></label>
  <fieldset className="cnki-native-filters">
   <legend>{t('重要指标与资助')}</legend>
   <div className="cnki-flag-checks">{flags.map(key=>{
    const count=overview?.flag_counts?.[key];
    return <label key={key}>
     <input type="checkbox" form={formId} name="cnki_flag" value={key} checked={selectedFlags.has(key)} onChange={event=>toggleFlag(key,event.target.checked)}/>
     <span>{flagLabels[key]}</span>{count!=null&&<span className="cnki-filter-count">{fmt(count)}</span>}
    </label>;
   })}</div>
   <label>{t('基金资助')}
    <select form={formId} name="fund_filter" value={filters.fund_filter} onChange={event=>onChange('fund_filter',event.target.value)}>
     <option value="">{t('全部')}</option>
     {filters.fund_filter&&!Object.keys(fundLabels).includes(filters.fund_filter)&&<option value={filters.fund_filter}>{filters.fund_filter}</option>}
     {(Object.keys(fundLabels) as (keyof typeof fundLabels)[]).map(key=>{
      const count=overview?.fund_counts?.[key];
      return <option key={key} value={key}>{fundLabels[key]}{count==null?'':' ('+fmt(count)+')'}</option>;
     })}
    </select>
   </label>
   <label>{t('专题栏目')}
    <input form={formId} name="special_topic" list={id+'-topic'} value={filters.special_topic} maxLength={80} onChange={event=>onChange('special_topic',event.target.value)}/>
   </label>
   <datalist id={id+'-topic'}>{overview?.special_topics?.map(({name,count})=><option key={name} value={name} label={name+' ('+fmt(count)+')'}/>)}</datalist>
  </fieldset>
  <details className="cnki-advisors" open={open} onToggle={event=>setOpen(event.currentTarget.open)}>
   <summary>{t('高校-导师硕博谱系')}</summary>
   {open&&<div className="cnki-advisors-content" aria-busy={busy}>
    {busy&&<p role="status">{t('正在读取导师谱系…')}</p>}
    {error&&<p className="error" role="alert">{t(error)} <button type="button" onClick={()=>setRetry(value=>value+1)}>{t('重试')}</button></p>}
    {!busy&&!error&&(!items.length?<p>{t('当前范围暂无导师谱系记录')}</p>:<ul className="cnki-advisor-list">{items.map(item=><li key={JSON.stringify([item.institution,item.advisor])}>
     <button type="button" className="text-button" onClick={()=>onAdvisor(item.institution,item.advisor)}>{item.institution} · {item.advisor}</button>
     <p>{t('共 {n} 条',{n:item.total})} · {t('博士 / 硕士')} {item.doctoral} / {item.master}</p>
     <p>{[item.year_from,item.year_to].filter(Boolean).join('–')}</p>
     <p>{[...(item.top_majors||[]),...(item.top_keywords||[])].map(value=>value.name).join(' · ')}</p>
    </li>)}</ul>)}
   </div>}
  </details>
 </section>;
}
