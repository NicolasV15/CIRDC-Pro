import React from 'react';
import {t,locale,localizedText} from './i18n';
import {coverageDisplay} from './resourceCoverage';
import {buildReadingResourceMetrics,buildSourceStatCards,type CnkiOverviewCount} from './homeOverview';
import {fmt,time} from './format';
import type {Index,Overview} from './types';

export type {CnkiOverviewCount};

/** Admin index overview cards; kept separate from the reader homepage layout. */
export function OverviewCards({overview,compact=false,arxiv,cnki}:{overview?:Overview;compact?:boolean;arxiv?:number|null;cnki?:CnkiOverviewCount|null}){
 if(!overview)return null;
 const n=(kind:string)=>overview.venues.find(v=>v.kind===kind)?.n||0;
 const metrics=overview.resource_coverage?.length?overview.resource_coverage:[undefined];
 const cells:{label:string;value:string;hint?:string;tooltip?:string;coverage?:boolean;showHint?:boolean}[]=arxiv!==undefined?[{label:t('IEEE 论文'),value:fmt(overview.papers)},{label:t('arXiv 论文'),value:arxiv===null?'—':fmt(arxiv)}]:[{label:t('论文记录'),value:fmt(overview.papers)},{label:t('期刊'),value:fmt(n('Journals'))},{label:t('会议系列'),value:fmt(n('Conferences'))}];
 if(arxiv!==undefined&&cnki!==undefined){
  const hint=typeof cnki?.fulltext_ready_total==='number'?t('全文就绪 {n} 篇',{n:fmt(cnki.fulltext_ready_total)}):undefined;
  cells.push({label:t('知网硕博'),value:cnki===null||cnki.papers_total===null?'—':fmt(cnki.papers_total),hint,tooltip:hint,showHint:true});
 }
 for(const metric of metrics){
  const coverage=coverageDisplay(metric,overview.papers,locale());
  const label=metric?localizedText(metric.label_i18n,metric.label||t('阅读资料覆盖率')):t('阅读资料覆盖率');
  const hint=coverage.count===null?t('统计暂不可用'):typeof coverage.denominator==='number'?fmt(coverage.count)+' / '+fmt(coverage.denominator):t('已关联 {n} 篇',{n:fmt(coverage.count)});
  const explanation=metric?localizedText(metric.note_i18n,metric.note||''):'';
  const tooltip=[explanation,coverage.count===null?'':hint,metric?.sampled_at?t('登记时间：')+time(metric.sampled_at):''].filter(Boolean).join(' · ');
  cells.push({label,value:coverage.rate,hint,tooltip,coverage:true});
 }
 return <div className={'stats'+(compact?' stats-compact':'')} role="group" aria-label={t('数据库概览')} tabIndex={compact?0:undefined} style={{'--overview-columns':cells.length} as React.CSSProperties}>{cells.map((cell,index)=><div className={'stat'+(cell.coverage?' stat-coverage':'')} key={index} title={cell.tooltip||cell.hint||undefined}><span>{cell.label}</span><strong>{cell.value}</strong>{cell.hint&&(!compact||cell.coverage||cell.showHint)&&<small>{cell.hint}</small>}</div>)}</div>;
}

export function HomeOverview({overview,arxiv,cnki}:{overview?:Overview;arxiv?:number|null;cnki?:CnkiOverviewCount|null}){
 const sourceCards=buildSourceStatCards({overview,arxiv,cnki});
 const resourceMetrics=buildReadingResourceMetrics(overview,locale());
 return <div className="home-overview-controls">
  <div className="stats stats-compact home-overview-stats" role="group" aria-label={t('数据库概览')} tabIndex={0} style={{'--overview-columns':sourceCards.length+resourceMetrics.length} as React.CSSProperties}>
   {sourceCards.map(card=>{
    const valueText=card.count!==null?t('{n} 篇',{n:fmt(card.count)}):t('暂不可用');
    const subText=card.showFulltextLine?(card.fulltextReady!==null&&card.fulltextReady!==undefined?t('{n} 篇全文就绪',{n:fmt(card.fulltextReady)}):t('全文就绪暂不可用')):undefined;
    return <div className={'stat'+(card.count===null?' is-unavailable':'')} key={card.id} title={t('已索引的元数据记录数')}>
     <span>{t(card.labelKey)}</span>
     <strong>{valueText}</strong>
     {subText&&<small>{subText}</small>}
    </div>;
   })}
   {resourceMetrics.map(metric=>{
    const countText=metric.count!==null?t('{n} 篇',{n:fmt(metric.count)}):t('暂不可用');
    const scopeText=metric.count===null?undefined:metric.rate&&metric.denominator!==null
     ?(metric.denominatorKind==='ieee'
      ?t('覆盖率 {rate} · 分母：{denominator} 篇 IEEE 论文',{rate:metric.rate,denominator:fmt(metric.denominator)})
      :t('覆盖率 {rate} · 分母：{denominator} 篇精选范围内记录',{rate:metric.rate,denominator:fmt(metric.denominator)}))
     :t('覆盖率暂不可用');
    const note=localizedText(metric.note_i18n,metric.note||'');
    const hint=[scopeText,note].filter(Boolean).join(' · ');
    return <div className={'stat stat-coverage reading-resource-card'+(metric.count===null?' is-unavailable':'')} key={metric.id} data-metric={metric.id} title={hint||undefined}>
     <span className="reading-resource-label">{t(metric.labelKey)}</span>
     <strong className="reading-resource-value">{countText}</strong>
     {scopeText&&<small className="reading-resource-meta">{metric.rate?t('覆盖率 {rate}',{rate:metric.rate}):scopeText}</small>}
    </div>;
   })}
  </div>
 </div>;
}

export function IndexStatus({index}:{index?:Index}){
 if(!index)return null;
 const total=index.overview?.papers||0,finished=index.phase==='ready',stale=!index.checked_at||Date.now()-new Date(index.checked_at).getTime()>120000;
 const ready=finished&&!index.error&&!stale;
 const title=index.error?t('搜索同步异常'):stale?t('同步检查已过期'):finished?t('搜索索引已同步'):t('搜索索引正在构建');
 return <section className={'index-status'+(ready?' synced':'')} aria-label={t('搜索索引')}><div className="index-status-heading"><span className="status-dot" aria-hidden="true"/><strong>{title}</strong></div><span className="index-status-count">{fmt(index.indexed)} / {fmt(total)}{t(' 条 · 积压 ')}{fmt(index.backlog)}{t(' 条')}</span>{!finished&&<div className="progress"><i style={{width:Math.min(100,(index.indexed||0)/Math.max(total,1)*100)+'%'}}/></div>}{!ready&&<p>{!finished?t('当前搜索仅覆盖已索引记录；按论文编号可直接查询数据库。'):t('搜索可能尚未包含最近变更；详情仍直接读取数据库。')}</p>}<small>{t('同步检查：')}{time(index.checked_at)}</small></section>;
}
