import {Fragment,useState} from 'react';
import {t,useLanguage} from './i18n';
import {api} from './api';
import {fmt} from './format';
import Icon from './Icon';
import type {FulltextStatus,Highlighted as HighlightedValue,MatchReason,Paper,Passage,QueryInfo} from './types';
import {identifierFallbackMessages,type IdentifierFallback,type Source} from './unifiedSearch';

const fieldNames:Record<string,string>={title:'标题',authors:'作者',keywords:'关键词',abstract:'摘要',body:'正文'};
const matchNames:Record<string,string>={exact:'原句',approximate:'近似',terms:'词项',phrase:'短语'};

export function Highlighted({value}:{value:HighlightedValue}){
 const parts=[];let cursor=0;
 for(const [start,end] of value.highlights){
  if(start<cursor)continue;
  if(start>cursor)parts.push(<Fragment key={'t'+cursor}>{value.text.slice(cursor,start)}</Fragment>);
  parts.push(<mark className="hit" key={'m'+start}>{value.text.slice(start,end)}</mark>);cursor=end;
 }
 if(cursor<value.text.length)parts.push(<Fragment key="tail">{value.text.slice(cursor)}</Fragment>);
 return <>{parts}</>;
}

export function passageHref(number:string,passage:Pick<Passage,'ordinal'|'version'>,query:string,terms:string){
 return '/papers/'+number+'?'+new URLSearchParams({passage:String(passage.ordinal),...(passage.version?{v:passage.version}:{}),q:query,...(terms==='exact'?{terms}:{})});
}

export function IdentifierFallbackBanner({fallback,fieldLabels,sourceLabel,onClear}:{
 fallback?:IdentifierFallback;
 fieldLabels:Record<string,string>;
 sourceLabel:(source:Source)=>string;
 onClear?:()=>void;
}){
 const kindLabels={doi:'DOI',number:t('论文编号'),arxiv_id:t('arXiv 编号'),cnki_id:t('知网编号')};
 return <div className={fallback?'identifier-fallback-banner':undefined}>
  {fallback&&<Icon name="info"/>}
  <div className="identifier-fallback-status" role="status">
   {fallback&&<>
    <strong>{t('{kind} 直达',{kind:kindLabels[fallback.kind]})}</strong>{' '}<code>{fallback.normalized}</code>
    <div>{identifierFallbackMessages(fallback,t,sourceLabel,field=>fieldLabels[field]||field).join(' ')}</div>
   </>}
  </div>
  {onClear&&<button type="button" className="text-button" onClick={onClear}>{t('清除筛选条件')}</button>}
 </div>;
}

/** How the query was read, which equivalents were searched and what the full-text scope is. */
export default function SearchInsights({query,fulltext,field,identifierFallback,onTerm}:{query?:QueryInfo;fulltext?:FulltextStatus|null;field:string;identifierFallback?:IdentifierFallback;onTerm:(text:string)=>void}){
 useLanguage();
 const concepts=(query?.groups||[]).filter(group=>group.kind==='concept');
 const related=[...new Set(concepts.flatMap(group=>group.related||[]))];
 const lines=[];
 if(query?.doi&&!identifierFallback)lines.push(<p key="doi"><Icon name="search"/>
  <span>{t('按 DOI 精确查找：')}<code>{query.doi}</code>
   {query.match_reason==='ieee_doi_number_fallback'&&<>{' '}{t('库内 DOI 暂缺，已按文章号兜底匹配。')}</>}
  </span>
 </p>);
 if(query?.number&&!identifierFallback)lines.push(<p key="number"><Icon name="search"/>{t('按论文编号精确查找：')}<code>{query.number}</code></p>);
 for(const group of concepts){
  const others=group.equivalents||[];
  lines.push(<p key={'c'+group.text}><Icon name="link"/><strong>{group.label||group.text}</strong>{query?.terms==='exact'||!others.length?<span>{t('精确匹配原写法')}</span>:<span>{t('同时匹配 {n} 种等价写法：',{n:others.length})}<em>{others.slice(0,4).join(' · ')}{others.length>4?' …':''}</em></span>}</p>);
 }
 if(field==='body'&&identifierFallback?.bypassed_field!=='body'){
  if(!fulltext?.enabled)lines.push(<p key="scope" className="insight-warning"><Icon name="info"/>{t('正文检索尚未启用。')}</p>);
  else{
   lines.push(<p key="scope"><Icon name="book"/>{t('已索引 {n} 篇正文',{n:fmt(fulltext.documents)})}{fulltext.pending?t(' · {n} 篇待更新',{n:fmt(fulltext.pending)}):''}{fulltext.phase!=='ready'?' · '+t('目录同步中'):''}</p>);
   if(fulltext.failed)lines.push(<p key="failed" className="insight-warning"><Icon name="info"/>{t('其中 {n} 篇索引失败，{m} 篇已暂停重试。',{n:fmt(fulltext.failed),m:fmt(fulltext.blocked||0)})}</p>);
   if(query?.match)lines.push(<p key="match" className={query.match==='approximate'?'insight-warning':undefined}><Icon name={query.match==='approximate'?'info':'check'}/>{t(query.match==='exact'?'原句精确命中（忽略大小写与标点差异）。':query.match==='approximate'?'未找到精确原句，以下为包含主要检索词的相近段落。':query.match==='phrase'?'同一段落包含引号内的完整短语。':'同一段落同时包含全部检索词。')}</p>);
  }
 }
 if(!lines.length&&!related.length)return null;
 return <section className="search-insights" aria-label={t('检索说明')}>{lines}{related.length>0&&<div className="related-terms"><span>{t('相关概念：')}</span>{related.map(term=><button type="button" key={term} className="filter-chip" onClick={()=>onTerm(term)}>{term}</button>)}</div>}</section>;
}

const flagNames:Record<string,string>={exact_title:'标题完全一致',title_phrase:'标题包含完整查询',author_name:'作者姓名一致'};
export function MatchReasons({paper}:{paper:Paper}){
 useLanguage();
 const flags=Object.entries(paper.flags||{}).filter(([key,value])=>value&&(flagNames[key]||key==='exact_identifier'));
 if(!paper.reasons?.length&&!flags.length)return null;
 return <ul className="match-reasons" aria-label={t('匹配原因')}>
  {flags.map(([key,value])=><li key={key} className="match-flag">{key==='exact_identifier'?t(value==='doi'?'DOI 精确匹配':'论文编号精确匹配'):t(flagNames[key])}</li>)}
  {(paper.reasons||[]).map((reason:MatchReason)=>reason.terms.map(term=><li key={reason.field+term.query}><span>{t(fieldNames[reason.field]||reason.field)}</span>{term.matched.length?term.matched.join(' / '):term.query}{term.alias&&<em>{t('（等价写法）')}</em>}</li>))}
 </ul>;
}

export function PassageHits({paper,query,terms,onOpen}:{paper:Paper;query:string;terms:string;onOpen:(number:string,href:string)=>void}){
 useLanguage();
 const [all,setAll]=useState<Passage[]|null>(null),[next,setNext]=useState<number|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const items=all||paper.passages||[],total=paper.passage_total||items.length;
 async function load(offset=0){
  setBusy(true);setError('');
  try{const value=await api('/api/papers/'+encodeURIComponent(paper.number)+'/passages?'+new URLSearchParams({q:query,offset:String(offset),limit:'50',...(terms==='exact'?{terms}:{})}));setAll(old=>offset&&old?[...old,...value.items]:value.items);setNext(value.next_offset);}
  catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 if(!items.length)return null;
 return <div className="passage-hits">
  <ol>{items.map(passage=>{const href=passageHref(paper.number,passage,query,terms);return <li key={passage.ordinal} className={'passage-hit match-'+passage.match}>
   <div className="passage-hit-meta"><span className="passage-section">{passage.section||t('正文')}</span><span className="passage-match">{t(matchNames[passage.match]||passage.match)}</span></div>
   <p className="passage-text"><Highlighted value={passage.excerpt}/></p>
   <a className="passage-open" href={href} onClick={event=>{if(event.button!==0||event.metaKey||event.ctrlKey||event.shiftKey||event.altKey)return;event.preventDefault();onOpen(paper.number,href);}}><Icon name="book"/>{t('在正文中定位')}</a>
  </li>;})}</ol>
  {error&&<p className="error" role="alert">{t(error)}</p>}
  {(all?next!==null:total>items.length)&&<button type="button" className="text-button" disabled={busy} onClick={()=>void load(all?next||0:0)}>{busy?t('加载中…'):all?t('加载更多命中'):t('查看本文全部 {n} 处命中',{n:fmt(total)})}</button>}
 </div>;
}
