import {useEffect,useRef,useState} from 'react';
import {t} from './i18n';
import Icon from './Icon';
import {ResourceFlow,queryDelay,terminal,type Feedback} from './resourceRecovery';
import {ResourceFeedback} from './ResourceFeedback';
import './pdfAcquisition.css';
import {PDF_CHECK_NOTICE_DELAY_MS,describePdfButtonState} from './pdfStatus';
type API=(path:string,method?:string,data?:unknown)=>Promise<any>;
export function PdfAcquisition({href,api,auto=false}:{href:string;api:API;auto?:boolean}){
 const [value,setValue]=useState<any>(),[requestFailure,setRequestFailure]=useState<Feedback>(),[checking,setChecking]=useState(true),[slowCheck,setSlowCheck]=useState(false),[submitting,setSubmitting]=useState(false),[submittedState,setSubmittedState]=useState<Feedback>();
 const flow=useRef<ResourceFlow|null>(null),autoSent=useRef(false),read=useRef<(delay?:number)=>Promise<void>>(async()=>{});
 const checkingRef=useRef(false),submittingRef=useRef(false),userSubmittedRef=useRef(false),pendingFocusRef=useRef(false);
 const containerRef=useRef<HTMLSpanElement>(null),actionButtonRef=useRef<HTMLButtonElement>(null),readyLinkRef=useRef<HTMLAnchorElement>(null);
 useEffect(()=>{
  const current=new ResourceFlow(href,'pdf',api);flow.current=current;
  autoSent.current=false;checkingRef.current=false;submittingRef.current=false;userSubmittedRef.current=false;pendingFocusRef.current=false;
  setValue(undefined);setRequestFailure(undefined);setChecking(true);setSlowCheck(false);setSubmitting(false);setSubmittedState(undefined);
  let timer:ReturnType<typeof setTimeout>|undefined;
  let slowTimer:ReturnType<typeof setTimeout>|undefined;
  function clearSlow(){if(slowTimer){clearTimeout(slowTimer);slowTimer=undefined;}}
  function startSlow(){clearSlow();slowTimer=setTimeout(()=>{if(!current.closed&&checkingRef.current)setSlowCheck(true);},PDF_CHECK_NOTICE_DELAY_MS);}
  function schedule(delay:number){if(!current.closed)timer=setTimeout(()=>void poll(),delay);}
  async function poll(){
   checkingRef.current=true;setChecking(true);startSlow();
   try{
    const v=await current.read();
    if(current.closed)return;
    clearSlow();checkingRef.current=false;setChecking(false);setSlowCheck(false);
    setValue(v);setSubmittedState(undefined);setRequestFailure(current.failure);
    if(!terminal(v)&&(v.next_action==='wait'||['pending','queued','fetching'].includes(v.state)))schedule(queryDelay(v));
   }catch{
    if(!current.closed){
     clearSlow();checkingRef.current=false;setChecking(false);setSlowCheck(false);
     if(!userSubmittedRef.current&&!autoSent.current)current.recover=false;
     setRequestFailure(current.failure);
     if(!terminal(current.failure)&&current.failure?.next_action==='wait')schedule(queryDelay(current.failure));
    }
   }
  }
  read.current=async(delay=0)=>{if(timer){clearTimeout(timer);timer=undefined;}if(delay)schedule(delay);else await poll();};
  void poll();
  return()=>{current.closed=true;clearSlow();if(timer)clearTimeout(timer);};
 },[href,api]);
 async function recheck(){
  if(checkingRef.current||submittingRef.current)return;
  pendingFocusRef.current=true;
  setRequestFailure(undefined);setSlowCheck(true);
  await read.current(0);
 }
 async function acquire(retry=false,automatic=false){
  const current=flow.current;
  if(!current||submittingRef.current)return;
  if(!automatic){userSubmittedRef.current=true;pendingFocusRef.current=true;}
  submittingRef.current=true;setSubmitting(true);setSubmittedState(undefined);setRequestFailure(undefined);
  let submittedOk=false;
  try{
   const response=await current.submit(retry,automatic);
   submittedOk=true;
   if(!current.closed&&response?.resources?.pdf)setSubmittedState(response.resources.pdf);
  }catch{
   if(!current.closed)setRequestFailure(current.failure);
  }finally{
   if(!current.closed){
    if(submittedOk){
     await read.current(0);
    }else if(!terminal(current.failure)&&current.failure?.next_action==='wait'){
     void read.current(queryDelay(current.failure));
    }
    submittingRef.current=false;setSubmitting(false);
   }
  }
 }
 useEffect(()=>{
  if(!auto||!value||autoSent.current||requestFailure)return;
  autoSent.current=true;
  if(value.next_action||value.deferred||!['missing','unregistered'].includes(value.state))return;
  void acquire(false,true);
 },[auto,value,requestFailure]);
 const state=describePdfButtonState({value,requestFailure,checking,slowCheck,submitting,submittedState});
 useEffect(()=>{
  const focusInside=Boolean(containerRef.current&&document.activeElement&&containerRef.current.contains(document.activeElement));
  if(state.mode==='ready'){
   if(pendingFocusRef.current||focusInside){pendingFocusRef.current=false;readyLinkRef.current?.focus({preventScroll:true});}
   return;
  }
  if(state.mode==='acquire'||state.mode==='retry'||state.mode==='check_failed'){
   if(pendingFocusRef.current&&(focusInside||document.activeElement===document.body))actionButtonRef.current?.focus({preventScroll:true});
   pendingFocusRef.current=false;
  }else if(state.mode==='terminal'){
   pendingFocusRef.current=false;
  }
 },[state.mode,state.href]);
 return <span ref={containerRef} className="pdf-acquisition">
  {state.mode==='ready'&&state.href?(
   <a ref={readyLinkRef} className="button detail-pdf-trigger" href={state.href} target="_blank" rel="noopener noreferrer"><Icon name="file"/>{t('阅读 PDF')}<Icon name="external" className="icon-trailing"/></a>
  ):state.mode==='terminal'?(
   <span className="hint">{t(state.label)}</span>
  ):state.mode==='checking_placeholder'?(
   <button type="button" className="detail-pdf-trigger pdf-check-pending" disabled aria-busy="true" aria-label={t('正在检查 PDF…')}><span className="pdf-check-placeholder" aria-hidden="true">{'\u00a0'}</span></button>
  ):state.mode==='check_failed'?(
   <button ref={actionButtonRef} type="button" className="detail-pdf-trigger pdf-check-failed" onClick={()=>void recheck()}><Icon name="refresh"/>{t(state.label)}</button>
  ):(
   <button ref={actionButtonRef} type="button" className="detail-pdf-trigger" disabled={state.disabled} aria-busy={state.busy||undefined} onClick={()=>void acquire(value?.state==='failed')}>{state.busy?<span className="spinner" aria-hidden="true"/>:<Icon name="download"/>}{t(state.label)}</button>
  )}
  <span className="sr-only" role="status" aria-live="polite">{state.announcement?t(state.announcement):''}</span>
  {(value||requestFailure)&&<ResourceFeedback value={value} request={requestFailure}/>}
 </span>;
}
