import assert from 'node:assert/strict';
import {beforeEach,test} from 'node:test';
import {describePdfButtonState,resolveCachedPdfHref,resolvePdfAcquisitionHref} from '../src/pdfStatus.ts';

const memory=new Map<string,string>();
Object.assign(globalThis,{
 localStorage:{getItem:(k:string)=>memory.get(k)||null,setItem:(k:string,v:string)=>memory.set(k,v)},
 document:{documentElement:{lang:''},title:''},
 window:{addEventListener:()=>{}}
});
const {setLanguage,t}=await import('../src/i18n.ts');

beforeEach(()=>{setLanguage('zh');});

test('resolveCachedPdfHref prioritizes valid PDF link over pdf-acquisition and ignores unsafe or non-readable entries',()=>{
 assert.equal(
  resolveCachedPdfHref([
   {id:'article-content',kind:'document',href:'/api/content/10265269',label:'正文'},
   {id:'original-acquisition',kind:'pdf-acquisition',href:'/api/content/10265269/pdf',label:'PDF'},
   {id:'10265269',href:'/api/resources/local-library/10265269',reader_href:'/api/resources/local-library/10265269/reader',media_type:'application/pdf',label:'阅读 PDF'}
  ]),
  '/api/resources/local-library/10265269/reader'
 );
 assert.equal(
  resolvePdfAcquisitionHref([
   {id:'original-acquisition',kind:'pdf-acquisition',href:'/api/content/10265269/pdf',label:'PDF'}
  ]),
  '/api/content/10265269/pdf'
 );
 assert.equal(resolveCachedPdfHref([]),undefined);
 assert.equal(resolveCachedPdfHref([{id:'x',href:'/api/resources/local-library/1',media_type:'application/pdf',readable:false,label:'阅读 PDF'}]),undefined);
 assert.equal(resolveCachedPdfHref([{id:'x',href:'/api/resources/local-library/1',media_type:'application/pdf',state:'missing',label:'阅读 PDF'}]),undefined);
 assert.equal(resolveCachedPdfHref([{id:'x',href:'https://evil.example/a.pdf',media_type:'application/pdf',label:'阅读 PDF'}]),undefined);
 assert.equal(resolveCachedPdfHref([{id:'x',href:'/api/resources/../secret',media_type:'application/pdf',label:'阅读 PDF'}]),undefined);
});

test('describePdfButtonState preserves stable slot before slow notice and distinguishes check failures from missing PDFs',()=>{
 const initial=describePdfButtonState({checking:true,slowCheck:false,submitting:false});
 assert.equal(initial.mode,'checking_placeholder');
 assert.equal(initial.label,'');
 assert.equal(initial.disabled,true);

 const slow=describePdfButtonState({checking:true,slowCheck:true,submitting:false});
 assert.equal(slow.mode,'checking');
 assert.equal(slow.label,'正在检查 PDF…');
 assert.equal(slow.disabled,true);

 const failedStop=describePdfButtonState({requestFailure:{error:'service_unavailable',next_action:'stop'},checking:false,slowCheck:false,submitting:false});
 assert.equal(failedStop.mode,'check_failed');
 assert.equal(failedStop.label,'重新检查 PDF');
 assert.equal(failedStop.disabled,false);

 const failedWait=describePdfButtonState({requestFailure:{error:'connection_failed',next_action:'wait',retry_after_seconds:5},checking:false,slowCheck:false,submitting:false});
 assert.equal(failedWait.mode,'check_failed');
 assert.equal(failedWait.label,'重新检查 PDF');
 assert.equal(failedWait.disabled,false);

 const rechecking=describePdfButtonState({requestFailure:{error:'connection_failed',next_action:'wait'},checking:true,slowCheck:true,submitting:false});
 assert.equal(rechecking.mode,'checking');
 assert.equal(rechecking.label,'正在检查 PDF…');
});

test('describePdfButtonState reflects missing, submitting, queued, downloading, retry-wait, retry, terminal and ready states',()=>{
 assert.equal(describePdfButtonState({value:{state:'missing'},checking:false,slowCheck:false,submitting:false}).mode,'acquire');
 assert.equal(describePdfButtonState({value:{state:'unregistered'},checking:false,slowCheck:false,submitting:false}).label,'获取 PDF');

 const submitting=describePdfButtonState({value:{state:'missing'},checking:false,slowCheck:false,submitting:true});
 assert.equal(submitting.mode,'submitting');
 assert.equal(submitting.label,'正在提交…');
 assert.equal(submitting.disabled,true);

 const submittedQueued=describePdfButtonState({value:{state:'missing'},checking:false,slowCheck:false,submitting:true,submittedState:{state:'pending',phase:'ieee_pdf:queued',next_action:'wait'}});
 assert.equal(submittedQueued.mode,'submitting');
 assert.equal(submittedQueued.label,'任务已排队');

 const downloading=describePdfButtonState({value:{state:'fetching',phase:'downloading',next_action:'wait'},checking:false,slowCheck:false,submitting:false});
 assert.equal(downloading.mode,'active');
 assert.equal(downloading.label,'正在下载 PDF');
 assert.equal(downloading.disabled,true);

 const retryWait=describePdfButtonState({value:{state:'failed',phase:'retry_wait',next_action:'wait',next_retry_at:1800000000},checking:false,slowCheck:false,submitting:false});
 assert.equal(retryWait.mode,'active');
 assert.equal(retryWait.label,'等待自动重试');

 const failed=describePdfButtonState({value:{state:'failed',job:{state:'failed',error:'network_error'}},checking:false,slowCheck:false,submitting:false});
 assert.equal(failed.mode,'retry');
 assert.equal(failed.label,'重试获取 PDF');
 assert.equal(failed.disabled,false);

 const ready=describePdfButtonState({value:{state:'ready',reader_url:'/api/resources/local-library/10265269/reader'},checking:false,slowCheck:false,submitting:false});
 assert.equal(ready.mode,'ready');
 assert.equal(ready.href,'/api/resources/local-library/10265269/reader');

 const readyMissingUrl=describePdfButtonState({value:{state:'ready'},checking:false,slowCheck:false,submitting:false});
 assert.equal(readyMissingUrl.mode,'check_failed');

 const unavail=describePdfButtonState({value:{state:'unavailable',unavailable_reason:'institution_not_licensed'},checking:false,slowCheck:false,submitting:false});
 assert.equal(unavail.mode,'terminal');
 assert.equal(unavail.label,'无可获取 PDF（机构未授权）');
});

test('all pdfStatus labels and announcements have English translations',()=>{
 setLanguage('en');
 const samples=[
  describePdfButtonState({checking:true,slowCheck:true,submitting:false}),
  describePdfButtonState({requestFailure:{error:'connection_failed'},checking:false,slowCheck:false,submitting:false}),
  describePdfButtonState({value:{state:'missing'},checking:false,slowCheck:false,submitting:false}),
  describePdfButtonState({value:{state:'missing'},checking:false,slowCheck:false,submitting:true}),
  describePdfButtonState({value:{state:'fetching',phase:'downloading',next_action:'wait'},checking:false,slowCheck:false,submitting:false}),
  describePdfButtonState({value:{state:'failed'},checking:false,slowCheck:false,submitting:false}),
  describePdfButtonState({value:{state:'unavailable'},checking:false,slowCheck:false,submitting:false}),
  describePdfButtonState({value:{state:'ready',reader_url:'/api/resources/local-library/1/reader'},checking:false,slowCheck:false,submitting:false}),
 ];
 for(const s of samples){
  if(s.label)assert(!/[\u3400-\u9fff]/.test(t(s.label)),'Untranslated label: '+s.label);
  if(s.announcement)assert(!/[\u3400-\u9fff]/.test(t(s.announcement)),'Untranslated announcement: '+s.announcement);
 }
});
