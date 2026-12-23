import {cnkiTaxonomyKeys, type CnkiTaxonomyFilters} from './cnkiTaxonomy.ts';
import type {SearchOptions} from './searchOptions';
export type Source='ieee'|'arxiv'|'cnki';
export const allSources:Source[]=['ieee','arxiv','cnki'];
export function configuredSources():Source[]{return typeof document!=='undefined'&&document.querySelector('meta[name="siftra-cnki"][content="enabled"],meta[name="cirdc-cnki"][content="enabled"]')?[...allSources]:['ieee','arxiv'];}
const identifierKinds=['doi','number','arxiv_id','cnki_id'] as const;
const identifierReasons=['source_unselected','field_bypassed','filters_bypassed','ieee_doi_number_fallback'] as const;
export type IdentifierFallback={
 kind:typeof identifierKinds[number];
 normalized:string;
 reasons:Array<typeof identifierReasons[number]>;
 bypassed_filters:string[];
 bypassed_field:string|null;
 matched_sources:Source[];
 unselected_sources:Source[];
 match_reason?:'ieee_doi_number_fallback'|null;
};

export function parseIdentifierFallback(value:unknown):IdentifierFallback|undefined{
 if(value===undefined)return undefined;
 if(!value||typeof value!=='object')throw Error('invalid_identifier_fallback');
 const fallback=value as Partial<IdentifierFallback>;
 if(!fallback.kind||!identifierKinds.includes(fallback.kind)
  ||typeof fallback.normalized!=='string'||!fallback.normalized
  ||!Array.isArray(fallback.reasons)||!fallback.reasons.every(reason=>identifierReasons.includes(reason))
  ||!Array.isArray(fallback.bypassed_filters)||!fallback.bypassed_filters.every(key=>typeof key==='string')
  ||(fallback.bypassed_field!==null&&typeof fallback.bypassed_field!=='string')
  ||!Array.isArray(fallback.matched_sources)||!fallback.matched_sources.every(source=>allSources.includes(source))
  ||!Array.isArray(fallback.unselected_sources)||!fallback.unselected_sources.every(source=>allSources.includes(source))
  ||(fallback.match_reason!=null&&fallback.match_reason!=='ieee_doi_number_fallback')){
  throw Error('invalid_identifier_fallback');
 }
 return fallback as IdentifierFallback;
}

export function identifierFallbackMessages(
 fallback:IdentifierFallback,
 t:(key:string,values?:Record<string,string>)=>string,
 sourceLabel:(source:Source)=>string,
 fieldLabel:(field:string)=>string,
){
 const messages:string[]=[];
 if(fallback.unselected_sources.length){
  messages.push(t('已直达未勾选来源 {sources} 的论文。',{sources:fallback.unselected_sources.map(sourceLabel).join(' / ')}));
 }
 if(fallback.bypassed_filters.length)messages.push(t('本次检索已临时忽略筛选条件，左侧配置已保留。'));
 if(fallback.bypassed_field){
  messages.push(t('已忽略字段限制（{field}），按精确标识查找。',{field:fieldLabel(fallback.bypassed_field)}));
 }
 if(fallback.match_reason==='ieee_doi_number_fallback'||fallback.reasons.includes('ieee_doi_number_fallback')){
  messages.push(t('该 IEEE 论文库内 DOI 暂缺，已按文章号兜底匹配。'));
 }
 return messages;
}

/** Every key of the home page query. IEEE and arXiv filters stay in state while their source is unchecked. */
export type UnifiedFilters=SearchOptions&CnkiTaxonomyFilters&{sources:string;limit:string;year_from:string;year_to:string;
 venue_tags:string;kind:string;venue:string;abstract_state:string;keywords_state:string;author_source:string;author_id:string;author_unidentified:string;
 category:string;degree:string;institution:string;advisor:string;major:string;clc:string;has_fulltext:string;cnki_flag:string;fund_filter:string;special_topic:string};
const common=['sources','q','field','sort','view','k','terms','limit','year_from','year_to'] as const;
export const ieeeKeys=['venue_tags','kind','venue','abstract_state','keywords_state','author_source','author_id','author_unidentified'] as const;
export const arxivKeys=['category'] as const;
export const cnkiKeys=['degree','institution','advisor','major','clc','has_fulltext','cnki_flag','fund_filter','special_topic',...cnkiTaxonomyKeys] as const;
export const fieldSources:Record<string,Source[]>={all:allSources,title:allSources,authors:allSources,abstract:allSources,keywords:['ieee','cnki'],body:['ieee','cnki'],categories:['arxiv'],advisor:['cnki'],institution:['cnki'],major:['cnki'],clc:['cnki']};
const fieldOrder=['all','title','authors','keywords','abstract','body','categories','advisor','institution','major','clc'];

export function blankFilters(limit:string,available:Source[]=configuredSources()):UnifiedFilters{
 return {sources:available.join(','),q:'',field:'all',sort:'',view:'',k:'',terms:'',limit,year_from:'',year_to:'',venue_tags:'',kind:'',venue:'',abstract_state:'',keywords_state:'',author_source:'',author_id:'',author_unidentified:'',category:'',degree:'',institution:'',advisor:'',major:'',clc:'',has_fulltext:'',cnki_flag:'',fund_filter:'',special_topic:'',inst_tiers:'',inst_any:'',ic_tracks:''};
}
/** Checked sources in a stable order; an empty or unknown value means both. */
export function selectedSources(value:string):Source[]{
 const wanted=new Set(value.split(',').map(part=>part.trim().toLowerCase()));
 const chosen=allSources.filter(source=>wanted.has(source));
 return chosen.length?chosen:configuredSources();
}
/** At least one source stays checked. */
export function toggleSource(value:string,source:Source,checked:boolean){
 const current=new Set(selectedSources(value));
 if(checked)current.add(source);else if(current.size>1)current.delete(source);
 return allSources.filter(item=>current.has(item)).join(',');
}

export function clearIdentifierFallbackFilters(f:UnifiedFilters,fallback:IdentifierFallback):UnifiedFilters{
 const sources=fallback.unselected_sources.length
  ?fallback.matched_sources.reduce((selected,source)=>toggleSource(selected,source,true),f.sources)
  :f.sources;
 const sort=sources!=='cnki'&&(f.sort==='cited'||f.sort==='downloads')?'':f.sort;
 return {...blankFilters(f.limit),sources,q:f.q,sort,view:f.view,k:f.k,terms:f.terms};
}
/** Search fields offered for the checked sources. */
export function fieldsFor(sources:Source[]){
 return fieldOrder.filter(field=>fieldSources[field].some(source=>sources.includes(source)));
}
/** The source a field is limited to, when another checked source cannot match it. */
export function fieldOnlySource(field:string,sources:Source[]):Source|null{
 const supported=(fieldSources[field]||allSources).filter(source=>sources.includes(source));
 return supported.length===1&&sources.length>1?supported[0]:null;
}
/** With a query, results rank by relevance unless the reader picked dates; without one, newest first. */
export function effectiveSort(f:Pick<UnifiedFilters,'q'|'sort'>){return f.sort||(f.q.trim()?'relevance':'year');}

/** Read the home page URL; the retired `source=arxiv` mode opens with only arXiv checked. */
export function filtersFromSearch(search:string,limit:string,available:Source[]=configuredSources()):UnifiedFilters{
 const params=new URLSearchParams(search),f=blankFilters(limit,available);
 for(const key of Object.keys(f) as (keyof UnifiedFilters)[])if(params.has(key))f[key]=params.get(key)||'';
 if(!params.has('sources')&&allSources.includes(params.get('source') as Source))f.sources=params.get('source')!;
 f.sources=(selectedSources(f.sources).filter(source=>available.includes(source)).join(',')||available.join(','));
 if(!fieldsFor(selectedSources(f.sources)).includes(f.field))f.field='all';
 if(f.sources!=='cnki'&&(f.sort==='cited'||f.sort==='downloads'))f.sort='';
 return f;
}
/** Only conditions of checked sources appear in the URL and the request. */
export function activeEntries(f:UnifiedFilters){
 const sources=selectedSources(f.sources);
 const keys=[...common,...(sources.includes('ieee')?ieeeKeys:[]),...(sources.includes('arxiv')?arxivKeys:[]),...(sources.includes('cnki')?cnkiKeys:[])];
 return keys.filter(key=>!!f[key]).map(key=>[key,f[key]] as [string,string]);
}
export function searchHref(f:UnifiedFilters){return '/?'+new URLSearchParams(activeEntries(f));}
/** Request parameters; IEEE family tags become publication numbers as on the former IEEE page. */
export function requestParams(f:UnifiedFilters,venueNumbers:(tags:string)=>string[]){
 const params=new URLSearchParams(activeEntries(f).filter(([key])=>key!=='venue_tags'));
 params.set('sort',effectiveSort(f));
 if(selectedSources(f.sources).includes('ieee')){const ids=venueNumbers(f.venue_tags);if(ids.length)params.set('venue_any',ids.join(','));}
 return params;
}

/** Rows of both sources share one selection; the key names the source so equal numeric ids never collide. */
export function paperKey(source:Source,id:string|number){return source+':'+id;}
export function parsePaperKey(key:string):{source?:Source;id:string}{
 const match=/^(ieee|arxiv|cnki):(.+)$/.exec(key);
 return match?{source:match[1] as Source,id:match[2]}:{id:key};
}

export type SourceLifecycleState='ok'|'exhausted'|'unconfigured'|'skipped_field'|'not_selected'|'temporary_error';
export type SourceStatus={
 enabled?:boolean;
 selected?:boolean;
 status:string;
 state?:SourceLifecycleState|string;
 total:number|null;
 total_exact?:boolean;
 exhausted?:boolean;
 partial?:boolean;
 retryable?:boolean;
 recovered?:boolean;
 error?:string;
};
export type SourceNote={source:Source;code:string;field?:string};
export type SourceStateInput={
 sources?:Partial<Record<Source,SourceStatus>>;
 notes?:SourceNote[];
 partial?:boolean;
 recovered?:Source[];
 partialSources?:Source[];
};
export type MergedSourceState={
 sources:Partial<Record<Source,SourceStatus>>;
 notes:SourceNote[];
 unavailable:Source[];
 recovered:Source[];
 partialSources:Source[];
 partial:boolean;
};
function isSourceUnavailable(status:SourceStatus|undefined){
 return status?.status==='error'||status?.state==='temporary_error';
}
function dedupeNotes(notes:SourceNote[]):SourceNote[]{
 const seen=new Set<string>(),out:SourceNote[]=[];
 for(const note of notes){
  const key=`${note.source}:${note.code}:${note.field||''}`;
  if(seen.has(key))continue;
  seen.add(key);
  out.push(note);
 }
 return out;
}
/** Sources a reader checked that did not answer; a skipped field or unconfigured source is reported separately. */
export function unavailableSources(sources:Partial<Record<Source,SourceStatus>>|undefined):Source[]{
 return allSources.filter(source=>isSourceUnavailable(sources?.[source]));
}
export function partialSources(sources:Partial<Record<Source,SourceStatus>>|undefined,notes:SourceNote[]=[]):Source[]{
 const noted=new Set(notes.filter(note=>note.code==='source_partial').map(note=>note.source));
 return allSources.filter(source=>Boolean(sources?.[source]?.partial)||noted.has(source));
}
export function recoveredSources(sources:Partial<Record<Source,SourceStatus>>|undefined,notes:SourceNote[]=[]):Source[]{
 const noted=new Set(notes.filter(note=>note.code==='source_recovered_mid_pagination').map(note=>note.source));
 return allSources.filter(source=>!isSourceUnavailable(sources?.[source])&&(Boolean(sources?.[source]?.recovered)||noted.has(source)));
}
/** Merge source lifecycle state across pages, preserving transient failures, mid-pagination recovery, and partial coverage. */
export function mergeSourceState(
 prev:MergedSourceState|SourceStateInput|undefined,
 next:SourceStateInput|undefined,
 append:boolean,
):MergedSourceState{
 const incomingSources=next?.sources||{};
 const incomingNotes=next?.notes||[];
 if(!append||!prev){
  const sources:Partial<Record<Source,SourceStatus>>={};
  for(const source of allSources){
   const info=incomingSources[source];
   if(info)sources[source]={...info};
  }
  const unavailable=unavailableSources(sources);
  const recoveredSet=new Set<Source>([...recoveredSources(sources,incomingNotes),...(next?.recovered||[]).filter(s=>allSources.includes(s))]);
  for(const source of unavailable)recoveredSet.delete(source);
  const partialSet=new Set<Source>([...partialSources(sources,incomingNotes),...(next?.partialSources||[]).filter(s=>allSources.includes(s))]);
  const recovered=allSources.filter(source=>recoveredSet.has(source));
  const partialList=allSources.filter(source=>partialSet.has(source));
  const notes=dedupeNotes([
   ...incomingNotes.filter(note=>!(note.code==='source_recovered_mid_pagination'&&unavailable.includes(note.source))),
   ...recovered.map(source=>({source,code:'source_recovered_mid_pagination'})),
   ...partialList.map(source=>({source,code:'source_partial'})),
  ]);
  for(const source of recovered){
   if(sources[source])sources[source]={...sources[source]!,recovered:true};
  }
  for(const source of partialList){
   if(sources[source])sources[source]={...sources[source]!,partial:true};
  }
  const partial=Boolean(next?.partial)||unavailable.length>0||partialList.length>0;
  return {sources,notes,unavailable,recovered,partialSources:partialList,partial};
 }

 const prevSources=prev.sources||{};
 const prevNotes=prev.notes||[];
 const prevRecovered=new Set<Source>([...recoveredSources(prevSources,prevNotes),...(prev.recovered||[])]);
 const prevPartial=new Set<Source>([...partialSources(prevSources,prevNotes),...(prev.partialSources||[])]);
 const incomingRecovered=new Set<Source>([...recoveredSources(incomingSources,incomingNotes),...(next?.recovered||[])]);
 const incomingPartial=new Set<Source>([...partialSources(incomingSources,incomingNotes),...(next?.partialSources||[])]);

 const sources:Partial<Record<Source,SourceStatus>>={};
 const recoveredSet=new Set<Source>();
 const partialSet=new Set<Source>();

 for(const source of allSources){
  const before=prevSources[source];
  const after=incomingSources[source];
  if(!before&&!after)continue;
  const wasUnavailable=isSourceUnavailable(before);
  const nowUnavailable=isSourceUnavailable(after);
  const nowOk=after?.status==='ok'&&!nowUnavailable;
  const isPartial=prevPartial.has(source)||incomingPartial.has(source);
  if(isPartial)partialSet.add(source);

  if(!after){
   sources[source]={...before!};
   if(prevRecovered.has(source)&&!wasUnavailable)recoveredSet.add(source);
   continue;
  }

  if(nowUnavailable){
   const cleaned:SourceStatus={...after};
   delete cleaned.recovered;
   sources[source]=cleaned;
   continue;
  }

  const isRecovered=nowOk&&(wasUnavailable||prevRecovered.has(source)||incomingRecovered.has(source));
  if(isRecovered)recoveredSet.add(source);
  sources[source]={
   ...after,
   ...(isRecovered?{recovered:true}:{}),
   ...(isPartial?{partial:true}:{}),
  };
 }

 const unavailable=unavailableSources(sources);
 const recovered=allSources.filter(source=>recoveredSet.has(source)&&!unavailable.includes(source));
 const partialList=allSources.filter(source=>partialSet.has(source));
 const notes=dedupeNotes([
  ...prevNotes.filter(note=>!(note.code==='source_recovered_mid_pagination'&&unavailable.includes(note.source))),
  ...incomingNotes.filter(note=>!(note.code==='source_recovered_mid_pagination'&&unavailable.includes(note.source))),
  ...recovered.map(source=>({source,code:'source_recovered_mid_pagination'})),
  ...partialList.map(source=>({source,code:'source_partial'})),
 ]);
 const partial=Boolean(next?.partial)||unavailable.length>0||partialList.length>0;
 return {sources,notes,unavailable,recovered,partialSources:partialList,partial};
}
