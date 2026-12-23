import {lazy,Suspense,useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {api,ApiError} from './api';
import CnkiNativeBadges from './CnkiNativeBadges';
import CnkiMetadataTable from './CnkiMetadataTable';
import CnkiTrackBadges from './CnkiTrackBadges';
import {cnkiCitationRecord,cnkiAdvisorHref,cnkiDocumentResponse,type CnkiThesis} from './cnkiCitations';
import {hasLocalPdf,recheckPdf,trackAcquisition,verifyPdf,type Acquisition,type Tracking} from './cnkiAcquisition';
import {t,useLanguage} from './i18n';
import ScientificTitle from './ScientificTitle';
import AbstractText from './AbstractText';
import ReaderLayoutControls,{useReaderLayout} from './ReaderLayoutControls';
import SelectionCopy from './SelectionCopy';
import Icon from './Icon';
import PaperSearchBar from './PaperSearchBar';
import BackToTop from './BackToTop';
import {PaperPdfLink,PaperSourceLink} from './PaperResourceLinks';
import FavoriteButton from './FavoriteButton';
import {useFavoriteStates} from './favorites';
import {useAccount} from './account';
import PaperReferences from './PaperReferences';
import type {ReferenceJump} from './paperReferenceData';
import type {FocusResult,PassageFocus} from './passageLocate';
import type {Passage} from './types';
import type {DocumentImagePaperMeta} from './documentImageMeta';
import './cnki.css';

const DocumentReader=lazy(()=>import('./DocumentReader').then(m=>({default:m.DocumentReader})));
const documentFetcher=async(path:string)=>cnkiDocumentResponse(await api(path));

const CitationDialog=lazy(()=>import('./CitationDialog'));

function acquisitionLabel(state:string,phase?:Tracking['phase']){
 switch(state){
  case 'queued':return t('全文等待获取');
  case 'downloading':return t('正在获取全文');
  case 'staged':return t('全文已接收，等待转换');
  case 'converting':return t('正在转换全文');
  case 'ready':
   if(phase==='error')return t('本地 PDF 核验失败，请稍后重新核验。');
   if(phase==='exhausted')return t('本地 PDF 仍不可读，已停止自动核验。');
   return t('获取任务已完成，正在核验本地 PDF。');
  case 'challenge_paused':return t('知网验证挂起，请联系管理员');
  case 'unsupported_drm':return t('文件受 DRM 保护，无法转换');
  case 'unavailable':return t('全文暂不可获取');
  case 'failed':return t('全文获取失败');
  case 'not_configured':return t('全文按需获取尚未配置');
  default:return '';
 }
}

function acquisitionFailure(error:unknown):Acquisition{
 if(error instanceof ApiError && typeof error.value.state==='string')return error.value as Acquisition;
 return {state:'unavailable',retry_after:5,next_action:'wait'};
}

type DetailThesis=CnkiThesis&{
 title_en?:string|null;
 keywords?:string[];
 keywords_en?:string[];
 abstract?:string;
 abstract_en?:string|null;
 filename?:string|null;
 metadata_source?:string;
 acquisition?:Acquisition;
 resources?:{resources?:{pdf?:{state:string};document?:{state:string}}};
};

function degreeLabel(degree?:string){
 if(degree==='doctoral')return t('博士论文');
 if(degree==='master')return t('硕士论文');
 return t('学位论文');
}

function safeCnkiHref(url?:string|null){
 if(!url)return '';
 return /^https:\/\/[a-z0-9.-]*cnki\.(?:net|com\.cn)\//i.test(url)?url:'';
}

export default function CnkiPage(){
 return <CnkiDetail/>;
}

type CitingPaper={source:'cnki'|'ieee';target_url:string;title:string;author?:string;authors?:string|string[];
 institution?:string;publication?:string;year?:number;raw_text?:string};
type CitedBy={scope:string;total:number;cnki_citing:CitingPaper[];ieee_citing:CitingPaper[]};

function CitedByPanel({base}:{base:string}){
 const [data,setData]=useState<CitedBy|null>(null),[expanded,setExpanded]=useState(false),[failed,setFailed]=useState(false);
 useEffect(()=>{
  let active=true;
  void api(base+'/cited-by').then(value=>{if(active)setData(value);}).catch(()=>{if(active)setFailed(true);});
  return()=>{active=false;};
 },[base]);
 return <section className="panel cnki-cited-by-panel" aria-label={t('被引文献')}>
  <div className="section-heading references-heading"><h2><button type="button" className="reference-toggle"
   aria-expanded={expanded} aria-controls="cnki-cited-by" title={expanded?t('收起被引文献'):t('展开被引文献')}
   onClick={()=>setExpanded(!expanded)}>{data?t('被引文献（馆藏施引 {n}）',{n:String(data.total)}):t('被引文献')}</button></h2></div>
  <div id="cnki-cited-by" hidden={!expanded}>
   <p className="muted cnki-cited-by-scope">{t('馆藏已入库文献施引关系')}</p>
   {failed?<p role="status">{t('被引文献暂不可读取。')}</p>:!data?<p role="status">{t('正在读取被引文献…')}</p>
    :data.total===0?<p className="muted">{t('暂无馆藏文献施引记录。')}</p>
    :<ol className="reference-list cnki-cited-by-list">{[...data.cnki_citing,...data.ieee_citing].map(item=><li key={item.target_url}>
      <span className="source-badge" data-source={item.source}>{item.source==='cnki'?t('知网硕博'):t('IEEE 论文')}</span>{' '}
      <a href={item.target_url}><ScientificTitle value={item.title} fallback={t('未提供标题')}/></a>
      <p className="muted">{[item.author||(Array.isArray(item.authors)?item.authors.join(', '):item.authors),item.institution||item.publication,item.year].filter(Boolean).join(' · ')}</p>
      {item.raw_text&&<p>{item.raw_text}</p>}
     </li>)}</ol>}
  </div>
 </section>;
}

type BodyHit=Passage&{text:string;ranges:[number,number][]};
type HitPage={items:BodyHit[];total:number;state:string;query:{alternatives:string[][]};next_offset:number|null};

// Map the indexer's character ranges onto inline text nodes. The shared reader's
// word matcher alone cannot highlight a Chinese term inside an unspaced sentence.
function highlightBodyHit(block:Element,hit:BodyHit){
 if(typeof Highlight==='undefined'||!globalThis.CSS?.highlights)return;
 const points:{node:Text;offset:number;length:number}[]=[],chars:string[]=[];
 const walk=(node:Node)=>{
  if(node instanceof Text){
   let offset=0;
   for(const c of node.data){
    if(c.trim()){points[chars.length]={node,offset,length:c.length};chars.push(c);}
    offset+=c.length;
   }
  }else if(node instanceof Element){
   if(node.matches('.doc-math')){chars.push('⋯');return;}
   if(node.matches('.document-math-source,.document-section-number,script,style'))return;
   node.childNodes.forEach(walk);
  }
 };
 walk(block);
 if(chars.join('')!==hit.text.replace(/\s/gu,''))return;
 const offsets=[0];
 for(const c of hit.text)offsets.push(offsets[offsets.length-1]+Number(!!c.trim()));
 const ranges:Range[]=[];
 for(const [start,end] of hit.ranges){
  const from=points[offsets[start]],to=points[offsets[end]-1];
  if(!from||!to)continue;
  const range=new Range();
  range.setStart(from.node,from.offset);range.setEnd(to.node,to.offset+to.length);ranges.push(range);
 }
 if(ranges.length)CSS.highlights.set('siftra-passage',new Highlight(...ranges));
}

function CnkiReader({base,paperId,paperMeta,onReady,onReference}:{base:string;paperId:string;paperMeta?:DocumentImagePaperMeta;onReady?:()=>void;onReference:(order:number,source:HTMLElement)=>void}){
 const container=useRef<HTMLDivElement>(null);
 const [locate,setLocate]=useState(()=>{
  const params=new URLSearchParams(location.search),q=(params.get('q')||'').trim(),raw=params.get('passage')??params.get('ordinal');
  return q&&raw!==null?{q,ordinal:Number(raw),terms:params.get('terms')==='exact'?'exact':'expand'}:null;
 });
 const [request,setRequest]=useState({offset:0,index:0,initial:true});
 const [page,setPage]=useState<(HitPage&{offset:number})|null>(null),[index,setIndex]=useState(0);
 const [result,setResult]=useState<FocusResult|null>(null),[error,setError]=useState('');
 useEffect(()=>{
  let active=true;
  if(!locate)return;
  const {q,terms,ordinal}=locate;
  async function load(){
   setError('');setPage(null);setResult(null);
   const fetchPage=(offset:number):Promise<HitPage>=>api(base+'/passages?'+new URLSearchParams({q,terms,limit:'200',offset:String(offset)}));
   let offset=request.offset;
   const first=await fetchPage(offset);
   let value=first,position=request.index;
   if(request.initial){
    while(active&&value.next_offset!==null&&value.items.length&&value.items[value.items.length-1].ordinal<ordinal){
     offset=value.next_offset;value=await fetchPage(offset);
    }
    position=value.items.findIndex(hit=>hit.ordinal===ordinal);
    if(position<0){offset=0;value=first;position=0;}
   }else if(value.items.length){
    position=Math.max(0,Math.min(position,value.items.length-1));
   }
   if(active){setPage({...value,offset});setIndex(position);}
  }
  void load().catch(e=>{if(active)setError((e as Error).message);});
  return()=>{active=false;};
 },[base,locate,request]);
 const hit=locate?page?.items[index]:undefined;
 const focus=useMemo<PassageFocus|null>(()=>hit&&page?{ordinal:hit.ordinal,version:hit.version,fingerprint:hit.fingerprint,
  alternatives:page.query.alternatives.flat().map(option=>option.split(' ')),token:page.offset+index+1}:null,[page,index,hit]);
 const focused=useCallback((value:FocusResult)=>{
  setResult(value);
  const block=container.current?.querySelector('.document-passage-focus');
  if(value.status!=='missing'&&hit&&block)highlightBodyHit(block,hit);
 },[hit]);
 useEffect(()=>{
  if(!hit)return;
  const url=new URL(location.href);url.searchParams.set('passage',String(hit.ordinal));url.searchParams.set('v',hit.version);
  url.hash=hit.section_id||'reader';history.replaceState(history.state,'',url);
 },[hit]);
 function move(step:number){
  if(!page)return;
  const next=index+step;
  if(next>=0&&next<page.items.length)setIndex(next);
  else if(step>0&&page.next_offset!==null)setRequest({offset:page.next_offset,index:0,initial:false});
  else if(step<0&&page.offset>0)setRequest({offset:Math.max(0,page.offset-200),index:199,initial:false});
 }
 function close(){
  setLocate(null);setResult(null);
  const url=new URL(location.href);
  for(const key of ['passage','ordinal','v'])url.searchParams.delete(key);
  url.hash='';history.replaceState(history.state,'',url);
 }
 return <div ref={container} id="reader"><Suspense fallback={<p role="status">{t('正在加载正文…')}</p>}>
  <DocumentReader resource={{href:base+'/document'}} fetcher={documentFetcher} paperNumber={paperId} paperMeta={paperMeta} onReady={onReady} onReference={onReference}
   automatic={false} focus={focus} onFocusResult={focused}/>
 </Suspense>
 {locate&&<div className="passage-navigator" role="region" aria-label={t('正文命中')}>
  <span className="passage-navigator-label"><Icon name="search"/>{t('正文命中')}</span>
  {error?<span className="error" role="status">{t(error)}</span>:!page?<span>{t('正在读取命中…')}</span>
   :page.state==='disabled'?<span>{t('正文检索尚未启用。')}</span>
   :page.state!=='indexed'?<span>{t('本文正文已获取，但尚未建立检索索引。')}</span>
   :!hit?<span>{t('当前正文中没有该查询的命中。')}</span>:<>
   <button type="button" className="compact" aria-label={t('上一处命中')} disabled={page.offset+index===0} onClick={()=>move(-1)}><Icon name="left"/></button>
   <span className="passage-count" aria-live="polite">{page.offset+index+1} / {page.total}</span>
   <button type="button" className="compact" aria-label={t('下一处命中')} disabled={page.offset+index+1>=page.total} onClick={()=>move(1)}><Icon name="right"/></button>
   {hit.section&&<span className="passage-section">{hit.section}</span>}
  </>}
  {result?.status==='relocated'&&<span className="passage-notice">{t('正文版本已更新，已按段落文字重新定位。')}</span>}
  {result?.status==='missing'&&<span className="passage-notice">{t('当前显示的正文中未找到该段落。')}</span>}
  <button type="button" className="ghost compact" onClick={close}><Icon name="close"/>{t('退出定位')}</button>
 </div>}
 </div>;
}

function CnkiDetail(){
 useLanguage();
 const params=new URLSearchParams(location.search),initialQuery=params.get('q')||'';
 const paperId=location.pathname.match(/^\/cnki\/papers\/(\d+)$/)?.[1];
 useFavoriteStates(paperId?[{source:'cnki',paperId}]:[],!!useAccount().user);
 const [paper,setPaper]=useState<DetailThesis|null>(null);
 const base='/api/cnki/papers/'+paperId;
 const pdfReady=hasLocalPdf(paper);
 const [tracking,setTracking]=useState<Tracking|null>(null);
 const acquisition=tracking?.receipt;
 const [submitting,setSubmitting]=useState(false);
 const [hash,setHash]=useState(()=>location.hash);
 const pdfPage=/^#pdf-reader&page=([1-9][0-9]*)$/.exec(hash)?.[1];

 const [referenceJump,setReferenceJump]=useState<ReferenceJump|null>(null);
 const handleReferenceJump=useCallback((order:number,source:HTMLElement)=>setReferenceJump(previous=>({order,source,token:(previous?.token||0)+1})),[]);
 const [citationOpen,setCitationOpen]=useState(false);
 const [error,setError]=useState('');
 const [abstractExpanded,setAbstractExpanded]=useState(true);
 const [abstractEnExpanded,setAbstractEnExpanded]=useState(true);
 const pageTop=useRef<HTMLHeadingElement>(null);
 const documentReady=paper?.resources?.resources?.document?.state==='ready';
 const scrollToReader=useCallback(()=>{
  if(location.hash==='#reader')document.getElementById('reader')?.scrollIntoView({block:'start'});
 },[]);
 useEffect(()=>{if(documentReady)scrollToReader();},[documentReady,scrollToReader]);
 const {layout,update,reset}=useReaderLayout();

 useEffect(()=>{
  let active=true;
  setError('');
  setPaper(null);setTracking(null);
  void api(base)
   .then(v=>{
    if(!active)return;
    setPaper(v.paper);
    if(!hasLocalPdf(v.paper)&&v.paper.acquisition)setTracking(trackAcquisition(v.paper.acquisition));
   })
   .catch(e=>{if(active)setError((e as Error).message);});
  return()=>{active=false;};
 },[base]);
 useEffect(()=>{
  const updateHash=()=>setHash(location.hash);
  window.addEventListener('hashchange',updateHash);
  return()=>window.removeEventListener('hashchange',updateHash);
 },[]);

 const acquisitionState=acquisition?.state||'not_fetched';
 const requestId=acquisition?.request_id;
 const polling=tracking?.phase==='polling';
 const checking=tracking?.phase==='checking'||tracking?.phase==='manual';
 const actionDisabled=submitting||polling||checking||acquisitionState==='unsupported_drm';
 const delay=Math.max(2,Math.min(10,acquisition?.retry_after_seconds||acquisition?.retry_after||5))*1000;

 useEffect(()=>{
  if(pdfReady||!paperId||!tracking||(!polling&&!checking))return;
  const current=tracking;
  let controller:AbortController|undefined,timer:number|undefined;
  function cancel(){
   window.clearTimeout(timer);
   controller?.abort();
  }
  async function poll(){
   if(document.hidden)return;
   const request=new AbortController();
   controller=request;
   const {signal}=request;
   if(checking)timer=window.setTimeout(()=>{
    request.abort();
    setTracking(verifyPdf(current,null));
   },12000);
   try{
    if(checking){
     const value=await api(base,'GET',undefined,signal);
     if(signal.aborted)return;
     if(value?.paper)setPaper(value.paper);
     setTracking(verifyPdf(current,value?.paper??null));
    }else{
     const url=requestId?'/api/cnki/requests/'+encodeURIComponent(requestId):base+'/resources';
     const value=await api(url,'GET',undefined,signal);
     if(signal.aborted)return;
     const result:Acquisition=requestId?value:value.acquisition;
     setTracking(trackAcquisition(result,current));
    }
   }catch(error){
    if(signal.aborted)return;
    const failure=acquisitionFailure(error);
    if(checking){
     const detail=failure.state==='ready'?null:{acquisition:failure};
     setTracking(verifyPdf(current,detail));
    }else{
     setTracking(trackAcquisition(failure,current));
    }
   }finally{
    if(!signal.aborted)window.clearTimeout(timer);
   }
  }
  function onVisibility(){
   cancel();
   const immediate=checking&&(current.checks===0||current.phase==='manual');
   if(!document.hidden)timer=window.setTimeout(()=>void poll(),immediate?0:delay);
  }
  document.addEventListener('visibilitychange',onVisibility);
  onVisibility();
  return()=>{
   cancel();
   document.removeEventListener('visibilitychange',onVisibility);
  };
 },[base,paperId,pdfReady,polling,checking,requestId,delay,tracking]);

 async function handleFulltext(){
  if(actionDisabled||pdfReady)return;
  if(tracking&&acquisitionState==='ready'){
   setTracking(recheckPdf(tracking));
   return;
  }
  setSubmitting(true);
  try{
   setTracking(trackAcquisition(await api(base+'/resources/ensure','POST',{retry:acquisitionState==='failed'})));
  }catch(error){
   setTracking(trackAcquisition(acquisitionFailure(error)));
  }finally{
   setSubmitting(false);
  }
 }

 const citationFetcher=useCallback(async(path:string)=>{
  if(!paper||path!=='/api/papers/'+paper.paper_id)throw Error('invalid_cnki_paper_request');
  return {paper:{number:String(paper.paper_id),record:cnkiCitationRecord(paper)}};
 },[paper]);

 const informationId='cnki-information-'+paperId;
 const externalHref=safeCnkiHref(paper?.cnki_url);
 const advisors=(paper?.advisors||[]).filter(Boolean);
 const advisorLinks=new Map(advisors.map(name=>[name,<a href={cnkiAdvisorHref(paper?.institution||'',name)}>{name}</a>]));
 const keywords=[...(paper?.keywords||[]),...(paper?.keywords_en||[])].filter((v,i,a)=>v&&a.indexOf(v)===i);

 return <><main id="main" className="workspace detail-page cnki-page" data-copy-scope style={{'--reader-page-width':layout.pageWidth+'px','--reader-toc-width':layout.tocWidth+'px','--reader-font-scale':layout.fontScale/100,'--publication-column-width':(layout.infoOpen?layout.infoWidth:44)+'px'} as React.CSSProperties}>
  {error&&<p role="alert" className="error">{t(error)}</p>}
  {!paper&&!error?<p role="status">{t('正在读取论文…')}</p>:paper&&<>
   <div className="detail-toolbar">
    <button type="button" className="back" onClick={()=>{const back=new URLSearchParams(params);if(!back.has('sources'))back.set('sources','cnki');back.delete('source');back.set('restore','1');location.href='/?'+back;}}><Icon name="back"/>{t('返回检索')}</button>
    <PaperSearchBar number={paper.cnki_id} initialQuery={initialQuery} onSearch={q=>{location.href='/?'+new URLSearchParams({source:'cnki',q});}}/>
    <ReaderLayoutControls layout={layout} onChange={update} onReset={reset}/>
   </div>
   <header className="detail-header">
    <p className="detail-kicker" data-copy-ignore>
     <span className={'cnki-degree-badge'+(paper.degree==='doctoral'?' is-doctoral':'')}>{degreeLabel(paper.degree)}</span>
     {paper.institution&&<> · {paper.institution}</>}
     {paper.degree_year&&<> · {paper.degree_year}</>}
     {paper.cnki_id&&<> · {paper.cnki_id}</>}
    </p>
    <h1 ref={pageTop} tabIndex={-1} data-copy-content="title"><ScientificTitle value={paper.title}/></h1>
    {paper.title_en&&<p className="cnki-title-en">{paper.title_en}</p>}
    <p className="authors cnki-detail-authors" data-copy-content="authors">
     {paper.author||t('未知作者')}
     {advisors.length>0&&<span className="muted"> · {t('导师')}：{advisors.map((name,index)=><span key={name}>{index>0?'、':''}{advisorLinks.get(name)}</span>)}</span>}
    </p>
    <CnkiNativeBadges paper={paper} variant="detail"/>
    <CnkiTrackBadges tiers={paper.institution_tiers} tracks={paper.ic_tracks}/>
    <div className="detail-record-toolbar"><div className="detail-record-actions">
     <button type="button" className="detail-citation-trigger" aria-label={t('获取引用格式：')+paper.title} onClick={()=>setCitationOpen(true)}><Icon name="quote"/>{t('引用')}</button>
     <FavoriteButton target={{source:'cnki',paperId:String(paper.paper_id)}} title={paper.title} detail/>
     {pdfReady?<PaperPdfLink href={base+'/pdf/reader'}/>:<button type="button" className="primary"
      aria-disabled={actionDisabled} onClick={()=>void handleFulltext()}>
      <Icon name="file"/>{acquisitionState==='ready'?t('重新核验 PDF'):acquisitionState==='failed'?t('重试获取全文'):t('获取全文 (PDF / CAJ)')}</button>}
     {externalHref&&<PaperSourceLink href={externalHref} label={t('知网原文页')}/>}
    </div></div>
    <div className="cnki-acquisition-status" role="status" aria-live="polite">
     {pdfReady?(tracking?.phase==='confirmed'?t('全文已就绪'):''):acquisitionLabel(acquisitionState,tracking?.phase)}
     {!pdfReady&&acquisitionState==='queued'&&acquisition?.queue_position
      ?' · '+t('排队位置 {position}',{position:acquisition.queue_position}):null}
    </div>
    {pdfReady&&pdfPage&&<p className="cnki-pdf-jump" id="pdf-reader">
     <a href={base+'/files/pdf#page='+pdfPage} target="_blank" rel="noopener noreferrer">{t('打开 PDF 第 {page} 页',{page:pdfPage})}</a>
    </p>}
   </header>
   <div className="detail-grid">
    <section className="detail-main" aria-label={t('论文内容')}>
     <section className="panel abstract-panel">
      <div className="section-heading references-heading">
       <h2><button type="button" className="reference-toggle" aria-label={abstractExpanded?t('收起摘要'):t('展开摘要')} aria-controls="cnki-abstract" aria-expanded={abstractExpanded} onClick={()=>setAbstractExpanded(v=>!v)}>{t('摘要')}</button></h2>
      </div>
      <div id="cnki-abstract" hidden={!abstractExpanded}>
       <p className="abstract" data-copy-content="abstract"><AbstractText value={paper.abstract||t('暂无摘要')}/></p>
       {paper.abstract_state==='preview'&&<p className="cnki-abstract-preview" data-copy-ignore>{t('当前为题录预览摘要，导入全文后自动补全完整摘要')}</p>}
       {keywords.length>0&&<div className="cnki-keywords" aria-label={t('关键词')}>{keywords.map(kw=><a key={kw} className="cnki-keyword-chip" href={'/?'+new URLSearchParams({source:'cnki',q:kw})}>{kw}</a>)}</div>}
      </div>
     </section>
     {paper.abstract_en&&<section className="panel abstract-panel">
      <div className="section-heading references-heading">
       <h2><button type="button" className="reference-toggle" aria-label={abstractEnExpanded?t('收起英文摘要'):t('展开英文摘要')} aria-controls="cnki-abstract-en" aria-expanded={abstractEnExpanded} onClick={()=>setAbstractEnExpanded(v=>!v)}>{t('英文摘要')}</button></h2>
      </div>
      <div id="cnki-abstract-en" hidden={!abstractEnExpanded}>
       <p className="abstract"><AbstractText value={paper.abstract_en}/></p>
      </div>
     </section>}
     {documentReady&&<CnkiReader key={base} base={base} paperId={String(paper.paper_id)} paperMeta={{source:'cnki',year:paper.degree_year??paper.year,id:String(paper.paper_id),title:paper.title}} onReady={scrollToReader} onReference={handleReferenceJump}/>}
     <PaperReferences key={base+':'+pdfReady} number={String(paper.paper_id)} fetcher={api} basePath={base+'/references'} jump={referenceJump}/>
     <CitedByPanel key={base} base={base}/>
    </section>
    <aside className={'publication-sidebar'+(!layout.infoOpen?' is-collapsed':'')}>
     {!layout.infoOpen&&<button type="button" className="publication-sidebar-rail" aria-label={t('展开学位信息')} aria-expanded={false} aria-controls={informationId} onClick={()=>update({infoOpen:true})}><Icon name="right"/><span className="publication-sidebar-rail-label">{t('学位信息')}</span></button>}
     <div id={informationId} className="panel bibliographic" hidden={!layout.infoOpen}>
      <div className="publication-sidebar-heading">
       <h2>{t('学位信息')}</h2>
       <button type="button" className="publication-sidebar-toggle" aria-label={t('收起学位信息')} aria-expanded={true} aria-controls={informationId} onClick={()=>update({infoOpen:false})}><Icon name="right"/></button>
      </div>
      <CnkiMetadataTable paper={paper} advisorLinks={advisorLinks} degreeLabel={degreeLabel(paper.degree)}/>
     </div>
    </aside>
   </div>
   <BackToTop target={pageTop}/>
  </>}
 </main><SelectionCopy/>{citationOpen&&paper&&<Suspense fallback={<p className="hint" role="status">{t('正在生成引用…')}</p>}><CitationDialog numbers={[String(paper.paper_id)]} fetcher={citationFetcher} filenamePrefix="cnki" onClose={()=>setCitationOpen(false)}/></Suspense>}</>;
}
