import {recoveryLabel,terminal,type Feedback} from './resourceRecovery.ts';
import type {ReadingResource} from './types.ts';

export const PDF_CHECK_NOTICE_DELAY_MS=250;

export function resourceHref(value:unknown){
 if(typeof value!=='string'||!value.startsWith('/api/resources/'))return undefined;
 if(value.includes('..')||value.includes('\\')||/[\u0000-\u001f\s]/.test(value))return undefined;
 return value;
}

export function readingHref(item:ReadingResource){
 return resourceHref(item.reader_href)||resourceHref(item.href);
}

export function isPdfResource(item:ReadingResource){
 return item.media_type?.split(';')[0].trim().toLowerCase()==='application/pdf';
}

export function resolveCachedPdfHref(items?:ReadingResource[]){
 const pdf=(items||[]).find(item=>
  item.kind!=='document'&&
  item.kind!=='pdf-acquisition'&&
  isPdfResource(item)&&
  item.readable!==false&&
  (!item.state||item.state==='ready')&&
  Boolean(readingHref(item))
 );
 return pdf?readingHref(pdf):undefined;
}

export function resolvePdfAcquisitionHref(items?:ReadingResource[]){
 const acquisition=(items||[]).find(item=>item.kind==='pdf-acquisition'&&typeof item.href==='string'&&item.href.startsWith('/api/content/'));
 return acquisition?.href;
}

export type PdfButtonMode='ready'|'checking_placeholder'|'checking'|'check_failed'|'acquire'|'submitting'|'active'|'retry'|'terminal';

export interface PdfButtonState{
 mode:PdfButtonMode;
 label:string;
 href?:string;
 disabled:boolean;
 busy:boolean;
 announcement:string;
}

export function describePdfButtonState(params:{
 value?:any;
 requestFailure?:Feedback;
 checking:boolean;
 slowCheck:boolean;
 submitting:boolean;
 submittedState?:Feedback;
}):PdfButtonState{
 const {value,requestFailure,checking,slowCheck,submitting,submittedState}=params;
 const readyHref=value?.state==='ready'?(resourceHref(value.reader_url)||resourceHref(value.download_url)):undefined;
 if(readyHref){
  return {mode:'ready',label:'阅读 PDF',href:readyHref,disabled:false,busy:false,announcement:'PDF 已就绪，可点击阅读'};
 }
 if(!value&&requestFailure){
  if(checking)return {mode:'checking',label:'正在检查 PDF…',disabled:true,busy:true,announcement:'正在检查 PDF 可用性…'};
  return {mode:'check_failed',label:'重新检查 PDF',disabled:false,busy:false,announcement:'PDF 状态检查失败，可重试检查'};
 }
 if(!value){
  if(slowCheck)return {mode:'checking',label:'正在检查 PDF…',disabled:true,busy:true,announcement:'正在检查 PDF 可用性…'};
  return {mode:'checking_placeholder',label:'',disabled:true,busy:true,announcement:''};
 }
 if(value.state==='ready'){
  if(checking)return {mode:'checking',label:'正在检查 PDF…',disabled:true,busy:true,announcement:'正在检查 PDF 可用性…'};
  return {mode:'check_failed',label:'重新检查 PDF',disabled:false,busy:false,announcement:'PDF 状态检查失败，可重试检查'};
 }
 if(submitting){
  const submittedLabel=submittedState?recoveryLabel(submittedState):'';
  return {mode:'submitting',label:submittedLabel||'正在提交…',disabled:true,busy:true,announcement:'已提交 PDF 获取请求'};
 }
 if(terminal(value)||terminal(requestFailure)){
  const label=recoveryLabel(value);
  const text=value?.state==='unavailable'?(value.unavailable_reason==='institution_not_licensed'?'无可获取 PDF（机构未授权）':'无可获取 PDF'):(label||'获取已停止');
  return {mode:'terminal',label:text,disabled:true,busy:false,announcement:'已确认当前无可获取的 PDF'};
 }
 const backgroundPending=value?.state==='pending'&&value?.foreground===false;
 if(backgroundPending){
  return {mode:'acquire',label:'获取 PDF',disabled:false,busy:false,announcement:'当前暂无本地 PDF，可点击获取'};
 }
 const active=Boolean(value?.next_action==='wait'||['pending','queued','fetching'].includes(value?.state)||requestFailure?.next_action==='wait');
 const label=recoveryLabel(value);
 if(active){
  return {
   mode:'active',
   label:label||(requestFailure?.next_action==='wait'?'正在确认状态…':'获取 PDF'),
   disabled:true,
   busy:true,
   announcement:'正在等待 PDF 任务更新'
  };
 }
 if(value?.state==='failed'){
  return {mode:'retry',label:label||'重试获取 PDF',disabled:false,busy:false,announcement:'PDF 获取未完成，可点击重试'};
 }
 return {mode:'acquire',label:label||'获取 PDF',disabled:false,busy:false,announcement:'当前暂无本地 PDF，可点击获取'};
}
