import React,{useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {t} from './i18n';
import {AbstractPartContent} from './AbstractText';
import type {TitlePart} from './titleMath';
import {abstractParts,abstractPrefix,abstractUnits} from './abstractMath';

function Copy({parts,limit,wide,source}:{parts:TitlePart[];limit?:number;wide:Set<number>;source?:string}){
 const visible=limit===undefined?parts:abstractPrefix(parts,limit);
 return <span className="abstract-copy" data-copy-source-html={source?.trim()} data-copy-source-mode={source===undefined?undefined:'prefix'}>{visible.map((part,index)=><span key={index} data-abstract-part={index} className={part.type==='math'?'abstract-math'+(wide.has(index)?' math-overflow':''):undefined}><AbstractPartContent part={part}/></span>)}</span>;
}

function estimateTailWidth(label:string,lineHeight:number){
 let units=0.9;
 for(const ch of label)units+=(ch.codePointAt(0)||0)>0x7f?0.62:0.36;
 return units*lineHeight;
}

function estimateRangeLimit(content:HTMLElement,parts:TitlePart[],fullRect:DOMRect,lineHeight:number,maxHeight:number,tailWidth:number,width:number){
 const limitY=fullRect.top+maxHeight,line1CutoffY=fullRect.top+lineHeight*0.75,line2CutoffX=fullRect.left+Math.max(0,width-tailWidth);
 const range=content.ownerDocument.createRange();
 if(typeof range.getClientRects!=='function')return null;
 let units=0;
 for(let i=0;i<parts.length;i++){
  const node=content.children[i] as HTMLElement|undefined;if(!node)return null;
  const part=parts[i];
  if(part.type==='math'){
   const rect=node.getBoundingClientRect();
   if(rect.width===0&&rect.height===0)return null;
   if(rect.bottom>limitY||(rect.top>=line1CutoffY&&rect.right>line2CutoffX))return units;
   units+=1;
   continue;
  }
  const holder=part.script?node.querySelector(part.script):node,textNode=holder?.firstChild;
  if(!textNode||textNode.nodeType!==Node.TEXT_NODE)return null;
  const nodeRect=node.getBoundingClientRect();
  if(nodeRect.width===0&&nodeRect.height===0)return null;
  const chars=Array.from(part.value);
  if(nodeRect.bottom<=fullRect.top+lineHeight*1.2){units+=chars.length;continue;}
  const offsets:number[]=[0];
  for(const ch of chars)offsets.push(offsets[offsets.length-1]+ch.length);
  let lo=0,hi=chars.length;
  while(lo<hi){
   const mid=Math.ceil((lo+hi)/2);
   range.setStart(textNode,0);range.setEnd(textNode,offsets[mid]);
   const rects=range.getClientRects();
   if(!rects.length)return null;
   let last=rects[rects.length-1];
   for(let j=rects.length-1;j>=0;j--){if(rects[j].width>0||rects[j].height>0){last=rects[j];break;}}
   if(last.width===0&&last.height===0)return null;
   if(last.bottom<=limitY&&(last.top<line1CutoffY||last.right<=line2CutoffX))lo=mid;
   else hi=mid-1;
  }
  if(lo<chars.length)return units+lo;
  units+=chars.length;
 }
 return units;
}

const EMPTY_WIDE=new Set<number>();

export default function AbstractPreview({number,preview,fetcher}:{number:string;preview:string;fetcher:(path:string)=>Promise<any>}){
 const [expanded,setExpanded]=useState(false),[full,setFull]=useState<string|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const parts=useMemo(()=>abstractParts(preview),[preview]),fullParts=useMemo(()=>abstractParts(full??preview),[full,preview]);
 const size=useMemo(()=>abstractUnits(parts),[parts]),[limit,setLimit]=useState(size),[truncated,setTruncated]=useState(false),[wideKey,setWideKey]=useState('');
 const [measuredParts,setMeasuredParts]=useState<TitlePart[]|null>(null);
 const measured=measuredParts===parts;
 const wide=useMemo(()=>new Set(wideKey?wideKey.split(',').map(Number):[]),[wideKey]);
 const host=useRef<HTMLDivElement>(null),source=useRef<HTMLParagraphElement>(null),loading=useRef(false),mounted=useRef(true),id=React.useId(),expandLabel=t('展开摘要');
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
 const lastMeasured=useRef<{width:number;parts:TitlePart[];size:number;expandLabel:string}|null>(null);
 const everVisible=useRef(false);
 useLayoutEffect(()=>{
  if(expanded)return;
  let frame=0,disposed=false,activated=false;
  let resize:ResizeObserver|undefined,mutation:MutationObserver|undefined,intersection:IntersectionObserver|undefined;
  function fit(){
   frame=0;const container=host.current,original=source.current;
   if(!container||!original)return;
   const width=container.getBoundingClientRect().width;if(!width)return;
   const cached=lastMeasured.current;
   if(cached&&cached.width===width&&cached.parts===parts&&cached.size===size&&cached.expandLabel===expandLabel){
    setMeasuredParts(parts);
    return;
   }
   const fragments=Array.from(original.querySelector('.abstract-copy')!.children) as HTMLElement[],oversized:number[]=[];
   const overflows=fragments.map((node,index)=>{
    const math=node.querySelector<HTMLElement>('.katex'),overflow=!!math&&math.getBoundingClientRect().width>width+.5;
    if(overflow)oversized.push(index);
    return [node,overflow] as const;
   });
   for(const [node,overflow] of overflows)node.classList.toggle('math-overflow',overflow);
   setWideKey(oversized.join(','));
   const measure=document.createElement('p');measure.className='snippet abstract-measure';measure.style.width=width+'px';measure.setAttribute('aria-hidden','true');
   const content=document.createElement('span');content.className='abstract-copy';measure.append(content);container.append(measure);
   function show(units:number){
    content.replaceChildren();const prefix=abstractPrefix(parts,units);
    prefix.forEach((part,index)=>{const node=fragments[index].cloneNode(true) as HTMLElement;if(part.type==='text')(part.script?node.querySelector(part.script)!:node).textContent=part.value;content.append(node);});
   }
   let maxHeight=0;
   function fits(units:number){show(units);return measure.getBoundingClientRect().height<=maxHeight;}
   try{
    show(size);
    const lineHeight=parseFloat(getComputedStyle(measure).lineHeight);
    maxHeight=lineHeight*2+.5;
    const fullRect=measure.getBoundingClientRect(),fullHeight=fullRect.height;
    const needsTail=fullHeight>maxHeight||preview.length>=400;setTruncated(needsTail);
    if(!needsTail){setLimit(size);lastMeasured.current={width,parts,size,expandLabel};setMeasuredParts(parts);return;}
    const hasLineHeight=Number.isFinite(lineHeight)&&lineHeight>0;
    const tailWidth=hasLineHeight?estimateTailWidth(expandLabel,lineHeight):0;
    const rangeEst=fullHeight>maxHeight&&hasLineHeight?estimateRangeLimit(content,parts,fullRect,lineHeight,maxHeight,tailWidth,width):null;
    const tail=document.createElement('span');tail.className='abstract-tail';tail.append(document.createTextNode('… '));
    const label=document.createElement('span');label.className='abstract-toggle';label.textContent=expandLabel;tail.append(label);measure.append(tail);
    if(fullHeight<=maxHeight&&measure.getBoundingClientRect().height<=maxHeight){
     setLimit(size);lastMeasured.current={width,parts,size,expandLabel};setMeasuredParts(parts);return;
    }
    let lower=0,upper=Math.max(0,size-1);
    if(upper>0&&hasLineHeight){
     let est=0,initialStep=4;
     if(rangeEst!==null){
      est=Math.max(0,Math.min(upper,rangeEst));
      initialStep=2;
     }else{
      const tailRatio=Math.min(0.85,tailWidth/width),targetLines=Math.max(0.4,2-tailRatio);
      const aspectUpper=Math.ceil(targetLines*(width/(lineHeight*0.25)));
      const lines=fullHeight/lineHeight;
      const lineEst=lines>2?Math.round(size*(targetLines/Math.max(2,lines-0.5))):Math.max(0,size-Math.ceil(tailRatio*size/Math.max(1,lines)));
      est=Math.max(0,Math.min(upper,lineEst,aspectUpper));
      initialStep=3;
     }
     if(est>lower&&est<=upper){
      if(fits(est)){
       lower=est;let step=initialStep;
       while(lower<upper){const probe=Math.min(upper,lower+step);if(fits(probe)){lower=probe;step*=2;}else{upper=probe-1;break;}}
      }else{
       upper=est-1;let step=initialStep;
       while(lower<upper){const probe=Math.max(lower+1,upper-step+1);if(fits(probe)){lower=probe;break;}else{upper=probe-1;step*=2;}}
      }
     }
    }
    while(lower<upper){const middle=Math.ceil((lower+upper)/2);if(fits(middle))lower=middle;else upper=middle-1;}
    setLimit(lower);lastMeasured.current={width,parts,size,expandLabel};setMeasuredParts(parts);
   }finally{measure.remove();}
  }
  const schedule=()=>{if(!disposed&&!frame)frame=requestAnimationFrame(fit);};
  const invalidate=()=>{lastMeasured.current=null;schedule();};
  const activate=()=>{
   if(disposed||activated)return;
   activated=true;
   intersection?.disconnect();intersection=undefined;
   fit();
   if(typeof ResizeObserver!=='undefined'){resize=new ResizeObserver(schedule);if(host.current)resize.observe(host.current);}
   if(typeof MutationObserver!=='undefined'){mutation=new MutationObserver(invalidate);if(source.current)mutation.observe(source.current,{childList:true,subtree:true});}
   if(document.fonts){
    if(document.fonts.status!=='loaded')void document.fonts.ready?.then(invalidate);
    document.fonts.addEventListener?.('loadingdone',invalidate);
   }
  };
  if(typeof IntersectionObserver==='undefined'||everVisible.current){
   activate();
  }else if(host.current){
   intersection=new IntersectionObserver(entries=>{
    if(entries.some(entry=>entry.isIntersecting)){everVisible.current=true;activate();}
   },{rootMargin:'200px 0px'});
   intersection.observe(host.current);
  }
  return()=>{disposed=true;if(frame)cancelAnimationFrame(frame);intersection?.disconnect();resize?.disconnect();mutation?.disconnect();document.fonts?.removeEventListener?.('loadingdone',invalidate);};
 },[expanded,parts,size,preview.length,expandLabel]);
 // Full summaries may contain formulas beyond the preview's first 400 characters.
 const expandedCopy=useRef<HTMLParagraphElement>(null);
 useEffect(()=>{
  const node=expandedCopy.current;if(!expanded||!node)return;
  let frame=0,disposed=false;
  const update=()=>{
   frame=0;const width=node.clientWidth;
   const pending=Array.from(node.querySelectorAll<HTMLElement>('.abstract-math')).map(part=>{
    const math=part.querySelector<HTMLElement>('.katex');
    return [part,!!math&&math.getBoundingClientRect().width>width+.5] as const;
   });
   for(const [part,overflow] of pending)part.classList.toggle('math-overflow',overflow);
  };
  const schedule=()=>{if(!disposed&&!frame)frame=requestAnimationFrame(update);};
  const resize=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(schedule);resize?.observe(node);
  const mutation=typeof MutationObserver==='undefined'?undefined:new MutationObserver(schedule);mutation?.observe(node,{childList:true,subtree:true});
  void document.fonts?.ready?.then(schedule);document.fonts?.addEventListener?.('loadingdone',schedule);schedule();
  return()=>{disposed=true;cancelAnimationFrame(frame);resize?.disconnect();mutation?.disconnect();document.fonts?.removeEventListener?.('loadingdone',schedule);};
 },[expanded,fullParts]);
 async function readFull(){
  if(loading.current)return;loading.current=true;setBusy(true);setError('');
  try{const value=await fetcher('/api/papers/'+encodeURIComponent(number));if(mounted.current)setFull(typeof value.paper.record.abstract==='string'?value.paper.record.abstract:'');}
  catch(e){if(mounted.current)setError((e as Error).message);}finally{loading.current=false;if(mounted.current)setBusy(false);}
 }
 function toggle(){const opening=!expanded;setExpanded(opening);if(opening&&full===null&&!loading.current)void readFull();}
 const showTail=expanded||(measured&&truncated);
 const collapsedStyle=!expanded&&!measured?{display:'-webkit-box',WebkitBoxOrient:'vertical' as const,WebkitLineClamp:2,overflow:'hidden'}:undefined;
 return <div className="abstract-preview" ref={host}>
  {!expanded&&<p className="snippet abstract-source abstract-measure" ref={source} aria-hidden="true"><Copy parts={parts} wide={wide}/></p>}
  <p id={id} ref={expandedCopy} data-copy-content="abstract" className={'snippet'+(expanded?' expanded':'')} style={collapsedStyle}><Copy parts={expanded?fullParts:parts} limit={expanded||!measured?undefined:limit} wide={expanded?EMPTY_WIDE:wide} source={expanded?full??preview:preview}/>{showTail&&<span className="abstract-tail">{expanded?' ':<span aria-hidden="true">… </span>}<button type="button" className="abstract-toggle" aria-expanded={expanded} aria-controls={id} onClick={toggle}>{expanded?t('收起摘要'):expandLabel}</button></span>}</p>
  {expanded&&busy&&<p className="hint abstract-loading" role="status">{t('正在读取完整摘要…')}</p>}
  {expanded&&error&&<div className="abstract-error" role="alert"><p className="error">{t(error)}</p><button type="button" onClick={()=>void readFull()}>{t('重试加载摘要')}</button></div>}
 </div>;
}
