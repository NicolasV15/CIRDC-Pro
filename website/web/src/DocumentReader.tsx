import {useEffect,useId,useRef,useState} from 'react';
import katex from 'katex';
import 'katex/dist/katex.min.css';
import './arxivReader.css';
import './pdfParseControl.css';
import {t,locale} from './i18n';
import {restoreDocumentReferences} from './documentReferences';
import {restoreDocumentHeadings} from './documentHeadings';
import ScientificTitle from './ScientificTitle';
import {restoreDocumentAlgorithms} from './documentAlgorithms';
import {documentMathForDisplay} from './documentMath';
import {restoreDocumentMathSources,labelDocumentMathSources} from './documentMathSources';
import {contentLabel,contentPending,shouldEnsureContent,pdfRetryable,assetsRetryable,contentReason,contentDocumentReady} from './documentStatus';
import {ResourceFlow,queryDelay,terminal,type Feedback} from './resourceRecovery';
import {ResourceFeedback} from './ResourceFeedback';
import {restoreReferenceCitations,restoreExplicitReferenceCitations} from './paperReferenceData';
import {blockRanges,findPassage,indexPassages,type FocusResult,type PassageFocus} from './passageLocate';
import DocumentImageViewer from './DocumentImageViewer';
import {recordPositiveAction} from './githubSupport';
import {describeDocumentImage,viewerImages,type DocumentImageInfo,type DocumentImagePaperMeta} from './documentImageMeta';

type Fetcher=(path:string,method?:string,data?:unknown)=>Promise<any>;
type Resource={href:string;kind?:string};
type TocEntry={id:string;title:string;level:number};
const sidebarQuery='(min-width:1200px)';
const mathRenderBatchSize=40;
function renderDocumentMathNode(node:HTMLElement){
 let tex=node.dataset.copyTex??node.textContent??'';const display=node.dataset.copyDisplay==='block'||tex.startsWith('\\[');tex=tex.replace(/^\\[([]/,'').replace(/\\[)\]]$/,'');
 node.dataset.copyTex=tex;node.dataset.copyDisplay=display?'block':'inline';
 try{katex.render(documentMathForDisplay(tex,display),node,{displayMode:display,throwOnError:false,trust:false,strict:'ignore',output:'htmlAndMathml',maxExpand:1000});}catch{node.textContent=tex;}
}
function localURL(value:string){const u=new URL(value,location.origin);if(u.origin!==location.origin||!u.pathname.startsWith('/api/'))throw Error('Invalid resource URL');return u.pathname+u.search;}

/** Reading-text provenance; publisher HTML remains the default for IEEE documents. */
/** arXiv tables of contents repeat the page title and file the abstract at heading level 6; show them as sections. */
export function arxivToc(entries:TocEntry[],arxiv:boolean){
 if(!arxiv)return entries;
 return entries.filter((entry,index)=>!(index===0&&entry.level===1)).map(entry=>entry.level>=5&&/^abstract$/i.test(entry.title.trim())?{...entry,level:2}:entry);
}
const sourceLabels:Record<string,string>={cnki_caj_parse:'来源：CAJ 解析',cnki_pdf_parse:'来源：PDF 转换',pdf_parse:'来源：PDF 转换',arxiv_html:'来源：arXiv HTML',arxiv_source:'来源：TeX 源码转换'};
/** `paperSource` names where the paper comes from; arXiv adaptations follow it, whichever path produced the text. */
export function DocumentReader({resource,fetcher,onReady,paperNumber,onReference,focus,onFocusResult,automatic=true,paperSource='ieee',paperMeta}:{automatic?:boolean;paperMeta?:DocumentImagePaperMeta;paperSource?:'ieee'|'arxiv';resource?:Resource;fetcher:Fetcher;onReady?:()=>void;paperNumber?:string;onReference?:(order:number,source:HTMLElement)=>void;focus?:PassageFocus|null;onFocusResult?:(result:FocusResult)=>void}){
 const [expanded,setExpanded]=useState(true),contentId=useId();
 const readyCallback=useRef(onReady);useEffect(()=>{readyCallback.current=onReady;},[onReady]);
 const referenceCallback=useRef(onReference);useEffect(()=>{referenceCallback.current=onReference;},[onReference]);
 const focusCallback=useRef(onFocusResult);useEffect(()=>{focusCallback.current=onFocusResult;},[onFocusResult]);
 const [value,setValue]=useState<any>(),[body,setBody]=useState(''),[error,setError]=useState(''),[viewer,setViewer]=useState<{images:DocumentImageInfo[];index:number;trigger:HTMLImageElement}|null>(null);
 const [requestFailure,setRequestFailure]=useState<Feedback>();
 const [pdfChoice,setPdfChoice]=useState<{href:string;version:string}>(),[pdfSubmitting,setPdfSubmitting]=useState(false),[pdfError,setPdfError]=useState('');
 const pdfSubmission=useRef(false),loadedResource=useRef('');
 const selectedPDF=pdfChoice?.href===resource?.href?pdfChoice?.version:undefined;
 const [retry,setRetry]=useState(0);const retryRequested=useRef(false);
 const element=useRef<HTMLDivElement>(null),tocElement=useRef<HTMLDetailsElement>(null);const current=useRef(0);
 const scheduleMathOverflow=useRef<(()=>void)|null>(null);
 const [activeSection,setActiveSection]=useState(''),[tocOpen,setTocOpen]=useState(()=>window.matchMedia(sidebarQuery).matches);
 const [headingTitles,setHeadingTitles]=useState<Record<string,string>>({});
 const arxiv=paperSource==='arxiv'||!!value?.document?.source?.startsWith('arxiv_');
 const toc:TocEntry[]=arxivToc(Array.isArray(value?.document?.toc)?value.document.toc:[],arxiv).map((entry:TocEntry)=>({...entry,title:Object.hasOwn(headingTitles,entry.id)?headingTitles[entry.id]:entry.title}));
 const tocIds=JSON.stringify(toc.map(entry=>entry.id));
 useEffect(()=>{
  const media=window.matchMedia(sidebarQuery),change=()=>setTocOpen(media.matches);
  media.addEventListener('change',change);return()=>media.removeEventListener('change',change);
 },[]);
 useEffect(()=>{
  if(!resource)return;let active=true;let fallbackChecked=false;let timer:ReturnType<typeof setTimeout>|undefined;let version='';const request=++current.current;const controller=new AbortController();
  const href=localURL(resource.href);
  const readerFetch:Fetcher=(path,method,data)=>fetcher(path===href&&(!method||method==='GET')&&selectedPDF?href+'?version='+encodeURIComponent(selectedPDF):path,method,data);
  const flow=new ResourceFlow(href,'content',readerFetch);
  setExpanded(true);if(loadedResource.current!==resource.href){loadedResource.current=resource.href;setValue(undefined);setBody('');setPdfError('');setPdfSubmitting(false);pdfSubmission.current=false;}setError('');setRequestFailure(undefined);setHeadingTitles({});
  function schedule(delay:number){if(active)timer=setTimeout(()=>void poll(),delay);}
  function failed(){if(!active)return;const failure=flow.failure||{next_action:terminal(flow.lastValue)?'stop':'wait',retry_after_seconds:5};setRequestFailure(failure);if(!terminal(failure)&&failure.next_action==='wait')schedule(queryDelay(failure));}
  async function update(v:any){if(!active||request!==current.current||!v)return;setRequestFailure(flow.failure);
   if(v.document&&v.document.version!==version){const url=localURL(v.document.body_url);const r=await fetch(url,{credentials:'same-origin',signal:controller.signal});if(!r.ok)throw Error(t('正文暂不可读取'));const html=await r.text();if(!active||request!==current.current)return;version=v.document.version;setBody(html)}
   setValue(v);setPdfSubmitting(false);setError('');
   if(contentDocumentReady(v)&&version===v.document.version)readyCallback.current?.();
   if(contentPending(v)||['queued','fetching','body_ready'].includes(v.pdf_reparse?.state))schedule(queryDelay(v));
  }
  async function poll(){try{let v=await flow.read();if(!active||request!==current.current)return;if(v?.state==='source_no_body'&&!fallbackChecked&&automatic&&shouldEnsureContent(v)){fallbackChecked=true;await flow.submit(false);v=await flow.read();}await update(v)}catch{failed();}}
  void(async()=>{try{
   let v=await flow.read();
   if(!active)return;
   const explicitRetry=retryRequested.current;retryRequested.current=false;
   if(automatic&&shouldEnsureContent(v)||explicitRetry&&!terminal(v)){fallbackChecked=v.state==='source_no_body';await flow.submit(explicitRetry);v=await flow.read();}
   await update(v);
  }catch{failed();}})();
  return()=>{active=false;flow.closed=true;controller.abort();if(timer)clearTimeout(timer)};
 },[resource?.href,fetcher,retry,automatic,selectedPDF]);
 const pdfVersions:Array<{version:string;tier:string}>=value?.pdf_versions||[];
 const otherPDF=pdfVersions.find(v=>v.tier!==(value?.document?.tier||'standard'));
 const pdfBusy=pdfSubmitting||['queued','fetching','body_ready'].includes(value?.pdf_reparse?.state);
 async function changePDF(){
  if(!resource||pdfSubmission.current)return;
  if(otherPDF){setPdfError('');setViewer(null);setPdfChoice({href:resource.href,version:otherPDF.version});return;}
  if(pdfBusy)return;
  const request=current.current;pdfSubmission.current=true;setPdfSubmitting(true);setPdfError('');
  try{await fetcher(localURL(value.pdf_reparse.href),'POST',{version:value.document.version});if(request===current.current)setRetry(n=>n+1);}
  catch{if(request===current.current){setPdfError('Advanced 引擎解析请求未完成，请重试。');setPdfSubmitting(false);}}
  finally{if(request===current.current)pdfSubmission.current=false;}
 }
 useEffect(()=>{
  if(!element.current||!body)return;
  setHeadingTitles(restoreDocumentHeadings(element.current));
  restoreDocumentReferences(element.current);
  restoreDocumentAlgorithms(element.current);
  if(value?.document?.source==='ieee_html'||arxiv)restoreDocumentMathSources(element.current,t('查看公式源码'));
  const nodes=Array.from(element.current.querySelectorAll<HTMLElement>('.doc-math'));
  const initial=Math.min(nodes.length,mathRenderBatchSize);
  for(let i=0;i<initial;i++)renderDocumentMathNode(nodes[i]);
  if(nodes.length<=mathRenderBatchSize)return;
  let cancelled=false,frame:number|null=null,index=initial;
  const renderBatch=()=>{
   frame=null;
   if(cancelled)return;
   const end=Math.min(nodes.length,index+mathRenderBatchSize);
   for(;index<end;index++)renderDocumentMathNode(nodes[index]);
   if(index<nodes.length){frame=requestAnimationFrame(renderBatch);}
   else{scheduleMathOverflow.current?.();}
  };
  frame=requestAnimationFrame(renderBatch);
  return()=>{cancelled=true;if(frame!==null)cancelAnimationFrame(frame);};
 },[body,value?.document?.source,paperNumber,arxiv]);
 useEffect(()=>{
  const container=element.current;if(!container||!body)return;
  const reveal=()=>setExpanded(true);container.addEventListener('siftra-document-reveal',reveal);
  return()=>container.removeEventListener('siftra-document-reveal',reveal);
 },[body]);
 useEffect(()=>{
  const ready=value?.document?.assets_ready;
  if(!element.current||!arxiv||ready==null)return;
  for(const img of element.current.querySelectorAll<HTMLImageElement>('img')){
   if(img.complete&&img.naturalWidth===0&&img.src){
    try{const url=new URL(img.src,location.origin);url.searchParams.set('asset_revision',String(ready));img.src=url.pathname+url.search;}catch{/* Skip malformed image URLs. */}
   }
  }
 },[value?.document?.assets_ready,arxiv]);
 // Opening a readable full text counts once per resource toward the GitHub support nudge.
 useEffect(()=>{if(body&&resource?.href)recordPositiveAction('read:'+resource.href);},[!!body,resource?.href]);
 const referenceLocale=locale();
 useEffect(()=>{if(element.current&&body)labelDocumentMathSources(element.current,t('查看公式源码'));},[body,referenceLocale]);
 useEffect(()=>{
  if(!element.current||!body||!paperNumber||!referenceCallback.current)return;
  const source=value?.document?.source;
  if(!['ieee_html','cnki_caj_parse','cnki_pdf_parse'].includes(source))return;
  const restore=source==='ieee_html'?restoreReferenceCitations:restoreExplicitReferenceCitations;
  restore(element.current,'paper-references-'+paperNumber,order=>t('查看参考文献 {n}',{n:String(order)}));
 },[body,value?.document?.source,paperNumber,referenceLocale]);
 // Large reading fonts may make an inline formula wider than the whole article.
 useEffect(()=>{
  const container=element.current;if(!container||!body)return;
  const formulas=Array.from(container.querySelectorAll<HTMLElement>('.doc-math'));
  let frame=0,disposed=false;
  const update=()=>{
   frame=0;
   const containerWidth=container.clientWidth,cellWidths=new Map<HTMLElement,number>();
   const pending:[HTMLElement,boolean][]=[];
   for(const node of formulas){
    if(node.dataset.copyDisplay==='block'||node.querySelector('.katex-display'))continue;
    const cell=node.closest<HTMLElement>('.document-algorithm-content');
    let width=containerWidth;
    if(cell){
     const cached=cellWidths.get(cell);
     if(cached!==undefined)width=cached;
     else{const style=getComputedStyle(cell);width=cell.clientWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);cellWidths.set(cell,width);}
    }
    const math=node.querySelector<HTMLElement>('.katex');
    pending.push([node,!!math&&width>0&&math.getBoundingClientRect().width>width]);
   }
   for(const [node,overflow] of pending)node.classList.toggle('math-overflow',overflow);
  };
  const schedule=()=>{if(!disposed&&!frame)frame=requestAnimationFrame(update);};
  scheduleMathOverflow.current=schedule;
  const resize=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(schedule);
  resize?.observe(container);
  for(const cell of container.querySelectorAll<HTMLElement>('.document-algorithm-content'))resize?.observe(cell);
  window.addEventListener('resize',schedule);void document.fonts?.ready.then(()=>{if(!disposed)schedule();});schedule();
  return()=>{disposed=true;if(scheduleMathOverflow.current===schedule)scheduleMathOverflow.current=null;cancelAnimationFrame(frame);resize?.disconnect();window.removeEventListener('resize',schedule);};
 },[body]);
 // Track the section at the reading line, including fast jumps and image reflow.
 useEffect(()=>{
  const container=element.current,ids=new Set<string>(JSON.parse(tocIds));
  if(!expanded||!resource||!body||!container||!ids.size){setActiveSection('');return;}
  const headings=Array.from(container.querySelectorAll<HTMLElement>('[id]')).filter(node=>ids.has(node.id));
  if(!headings.length){setActiveSection('');return;}
  let frame=0;
  const update=()=>{
   frame=0;let active='';
   for(const heading of headings){if(heading.getBoundingClientRect().top>100)break;active=heading.id;}
   const last=headings[headings.length-1],lastBounds=last.getBoundingClientRect();
   if(window.scrollY>0&&Math.ceil(window.scrollY+window.innerHeight)>=document.documentElement.scrollHeight-2&&lastBounds.top<window.innerHeight&&lastBounds.bottom>0)active=last.id;
   setActiveSection(previous=>previous===active?previous:active);
  };
  const schedule=()=>{if(!frame)frame=requestAnimationFrame(update);};
  const resize=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(schedule);
  resize?.observe(container);
  window.addEventListener('scroll',schedule,{passive:true});window.addEventListener('resize',schedule);window.addEventListener('hashchange',schedule);
  container.addEventListener('load',schedule,true);schedule();
  return()=>{cancelAnimationFrame(frame);resize?.disconnect();window.removeEventListener('scroll',schedule);window.removeEventListener('resize',schedule);window.removeEventListener('hashchange',schedule);container.removeEventListener('load',schedule,true);};
 },[expanded,body,tocIds,resource?.href]);
 useEffect(()=>{
  const nav=tocElement.current?.querySelector('nav'),link=nav?.querySelector<HTMLElement>('[aria-current="location"]');
  if(!nav||!link)return;
  const keepVisible=()=>{
   if(!nav.clientHeight)return;
   const bounds=nav.getBoundingClientRect(),current=link.getBoundingClientRect();
   if(current.top<bounds.top)nav.scrollTop+=current.top-bounds.top-8;
   else if(current.bottom>bounds.bottom)nav.scrollTop+=current.bottom-bounds.bottom+8;
  };
  const resize=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(keepVisible);
  resize?.observe(nav);keepVisible();
  return()=>resize?.disconnect();
 },[activeSection,tocOpen]);
 const passageIndex=useRef<{body:string;container:Element;blocks:Element[];texts:string[]}|null>(null);
 // A search hit names an indexed passage; it is shown only after its words match the displayed version.
 useEffect(()=>{
  const container=element.current;
  if(!focus||!container||!body)return;
  if(!expanded){setExpanded(true);return;}
  if(!passageIndex.current||passageIndex.current.body!==body||passageIndex.current.container!==container){
   const indexed=indexPassages(container);
   passageIndex.current={body,container,...indexed};
  }
  const current=value?.document?.version??null,{blocks,texts}=passageIndex.current,index=findPassage(texts,focus.ordinal,focus.fingerprint);
  if(index<0){focusCallback.current?.({status:'missing',version:current});return;}
  const block=blocks[index],ranges=blockRanges(block,focus.alternatives);
  const registry=(globalThis as any).CSS?.highlights,Highlight=(globalThis as any).Highlight;
  block.classList.add('document-passage-focus');
  if(registry&&Highlight&&ranges.length)registry.set('siftra-passage',new Highlight(...ranges));
  const reveal=()=>block.scrollIntoView({block:'center',behavior:'auto'});
  const frame=requestAnimationFrame(reveal),until=Date.now()+2500;
  // Late images move the passage; keep it in view while they settle.
  const settle=(event:Event)=>{if(event.target instanceof HTMLImageElement&&Date.now()<until)reveal();};
  container.addEventListener('load',settle,true);
  focusCallback.current?.({status:index===focus.ordinal&&(!focus.version||focus.version===current)?'located':'relocated',version:current});
  return()=>{cancelAnimationFrame(frame);container.removeEventListener('load',settle,true);block.classList.remove('document-passage-focus');registry?.delete('siftra-passage');};
 },[focus?.token,body,expanded]);
 // A failed image is retried only after the catalog reports more completed assets.
 useEffect(()=>{
  if(!element.current)return;
  for(const img of element.current.querySelectorAll<HTMLImageElement>('img[data-content-asset]')){
   if(img.dataset.failed==='1'&&img.src&&value?.document?.assets?.some((asset:any)=>asset.id===img.dataset.contentAsset&&asset.status==='ready')){
    delete img.dataset.failed;
    try{const url=new URL(img.src,location.origin);url.searchParams.set('ready',String(value?.document?.assets_ready||0));img.src=url.toString();}catch{/* Skip malformed image URLs. */}
   }
  }
 },[value?.document?.assets_ready]);
 function activateReference(target:EventTarget|null){
  if(!['ieee_html','cnki_caj_parse','cnki_pdf_parse'].includes(value?.document?.source)||!referenceCallback.current)return false;
  const node=target instanceof Element?target.closest<HTMLElement>('.document-citation-link'):null,order=Number(node?.dataset.citationOrder);
  if(!node||!Number.isSafeInteger(order)||order<1)return false;
  referenceCallback.current(order,node);return true;
 }
 /** Opens the viewer on a figure, with every loaded figure of this document available for navigation. */
 function openViewer(node:HTMLImageElement){
  const container=element.current;if(!container)return;
  const nodes=viewerImages(container),index=nodes.indexOf(node);if(index<0)return;
  const placeholders=[t('图片暂不可用'),'图片暂不可用'];
  setViewer({images:nodes.map(img=>describeDocumentImage(img,placeholders)),index,trigger:node});
 }
 if(!resource)return null;
 return <div className={'document-reader-layout'+(expanded&&body&&toc.length?' has-toc':'')}>
{expanded&&!!body&&!!toc.length&&<details ref={tocElement} className="document-toc" open={tocOpen} onToggle={event=>setTocOpen(event.currentTarget.open)}><summary><span>{t('章节目录')}</span><span className="document-toc-current"><ScientificTitle value={toc.find(entry=>entry.id===activeSection)?.title||''}/></span></summary><nav aria-label={t('章节目录')}>{toc.map(entry=><a className={'level-'+entry.level} key={entry.id} href={'#'+entry.id} aria-current={activeSection===entry.id?'location':undefined} onClick={event=>{if(event.button===0&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&!event.shiftKey){if(!window.matchMedia(sidebarQuery).matches)setTocOpen(false);}}}><ScientificTitle value={entry.title}/></a>)}</nav></details>}
  <section className="panel document-reader" aria-label={t('文章正文')}>
  <div className="section-heading references-heading"><h2><button type="button" className="reference-toggle" aria-label={expanded?t('收起正文'):t('展开正文')} aria-controls={contentId} aria-expanded={expanded} onClick={()=>{setViewer(null);setExpanded(value=>!value);}}>{t('文章正文')}</button></h2>{expanded&&<span className={'badge '+(value?.state||'queued')}>{t(contentLabel(value))}</span>}</div>
  <div id={contentId} hidden={!expanded}>
  <p className="muted document-progress" role="status">{value?.document?<>{t(sourceLabels[value.document.source]||'来源：官网正文')}{' · '}{t('图片资源：')}{value.document.assets_ready} / {value.document.assets_total}{t(' · 获取时间：')}{value.document.fetched_at?new Date(value.document.fetched_at).toLocaleString(locale()):'—'}</>:t(value?.next_action?'':contentReason(value))}</p>
  {value?.document?.source==='pdf_parse'&&value?.pdf_reparse&&<div className="pdf-parse-control">
   <button type="button" disabled={pdfBusy&&!otherPDF} aria-describedby={contentId+'-engine-help'} onClick={()=>void changePDF()}>{t(otherPDF?(otherPDF.tier==='advanced'?'切换到 Advanced 引擎解析版本':'切换到 Standard 引擎解析版本'):pdfBusy?'Advanced 引擎解析中…':value.pdf_reparse.state==='failed'?'重试 Advanced 引擎解析':'用 Advanced 引擎重新解析')}</button>
   <div className="pdf-engine-details"><span className="muted" role="status">{t('当前引擎：')}{t(value.document.tier==='advanced'?'Advanced 引擎':'Standard 引擎')}{value.pdf_reparse.state==='failed'&&!otherPDF?' · '+t('Advanced 引擎解析失败，原版本仍可阅读。'):''}</span>
   <small id={contentId+'-engine-help'} className="muted">{t('默认使用 Standard 引擎即可，仅在图表复杂或转换问题较多时尝试 Advanced 引擎。')}</small></div>
   {pdfError&&<span className="error" role="alert">{t(pdfError)}</span>}
  </div>}
  {value?.state==='partial'&&<p className="hint">{t('部分图片暂未加载。')}</p>}
  <ResourceFeedback value={value} request={requestFailure}/>
  {error&&<p className="error" role="alert">{t(error)}</p>}
  {assetsRetryable(value)&&<button type="button" onClick={()=>{retryRequested.current=true;setRetry(n=>n+1)}}>{t('重试补齐图片')}</button>}
  {pdfRetryable(value)&&<button type="button" onClick={()=>{retryRequested.current=true;setRetry(n=>n+1)}}>{t('重试转换')}</button>}
  {!value?.next_action&&!value?.document&&value?.job?.kind==='ieee_html'&&value?.state==='failed'&&<button type="button" onClick={()=>{retryRequested.current=true;setRetry(n=>n+1)}}>{t('重试获取正文')}</button>}
   <div className="document-layout">
    {body&&<div className="document-body" data-document-source={value?.document?.source} data-paper-source={paperSource} data-copy-content="body" ref={element} dangerouslySetInnerHTML={{__html:body}} onErrorCapture={event=>{const node=event.target;if(node instanceof HTMLImageElement){node.dataset.failed='1';node.alt=t('图片暂不可用')}}} onKeyDown={event=>{const node=event.target instanceof Element?event.target.closest('.document-citation-link[role="button"]'):null;if(node&&['Enter',' '].includes(event.key)&&activateReference(node))event.preventDefault();}} onClick={event=>{const node=event.target;if(event.button===0&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&!event.shiftKey&&activateReference(node)){event.preventDefault();return;}if(node instanceof Element&&node.closest('a.document-reference-link')&&event.button===0&&!event.ctrlKey&&!event.metaKey&&!event.altKey&&!event.shiftKey&&!window.matchMedia(sidebarQuery).matches)setTocOpen(false);if(node instanceof HTMLImageElement&&node.dataset.failed!=='1'&&node.complete&&node.naturalWidth>0){event.preventDefault();openViewer(node);}}}/>}
   </div>
  {viewer&&<DocumentImageViewer key={viewer.trigger.src+':'+viewer.index} images={viewer.images} initialIndex={viewer.index} trigger={viewer.trigger} meta={paperMeta} onClose={()=>setViewer(null)}/>}
  </div>
  </section>
 </div>;
}
