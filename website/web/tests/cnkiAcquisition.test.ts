import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {hasLocalPdf,recheckPdf,trackAcquisition,verifyPdf} from '../src/cnkiAcquisition.ts';
Object.assign(globalThis,{document:{documentElement:{lang:''}},window:{addEventListener(){}}});
const {setLanguage,t}=await import('../src/i18n.ts');
setLanguage('en',false);

const source = (name:string) => readFileSync(new URL('../src/' + name, import.meta.url), 'utf8');

test('CNKI body search and the detail page agree on the physical PDF page fragment', () => {
 const reader = source('ReaderPage.tsx'), detail = source('CnkiPage.tsx');
 assert.match(reader, /!paper\.resources\?\.reading_ready&&cnkiPdfReady\(paper\)/);
 assert.match(reader, /'#pdf-reader&page='\+pdfPage/);
 assert.match(detail, /'\/files\/pdf#page='\+pdfPage/);
 assert.equal(t('在 PDF 第 {page} 页定位', {page: '18'}), 'Locate on PDF page 18');
 assert.equal(t('打开 PDF 第 {page} 页', {page: '18'}), 'Open PDF at page 18');
});

test('CNKI details submit only on demand and refresh references when the PDF arrives', () => {
 const detail = source('CnkiPage.tsx');
 assert.equal(detail.match(/'\/resources\/ensure','POST'/g)?.length, 1);
 assert.match(detail, /retry:acquisitionState==='failed'/);
 assert.match(detail, /visibilitychange/);
 assert.match(detail, /'\/api\/cnki\/requests\/'/);
 assert.match(detail, /base\+'\/resources'/);
 assert.match(detail, /<PaperReferences key=\{base\+':'\+pdfReady\}/);
 for (const message of ['全文等待获取', '正在获取全文', '全文已接收，等待转换', '正在转换全文',
  '知网验证挂起，请联系管理员', '文件受 DRM 保护，无法转换', '全文暂不可获取', '全文获取失败', '全文按需获取尚未配置']) {
  assert.match(detail, new RegExp(message));
  assert.notEqual(t(message), message);
 }
});

const missing={acquisition:{state:'ready',request_id:null},resources:{resources:{pdf:{state:'missing'}}}};
const readable={resources:{resources:{pdf:{state:'ready'}}}};
const ready=trackAcquisition({state:'ready',request_id:'request-7'});

test('coordinator readiness permits three automatic checks, then one check per click', () => {
 assert.equal(hasLocalPdf(missing),false);
 let current=ready;
 for(let i=0;i<3;i++){
  assert.equal(current.phase,'checking');
  current=verifyPdf(current,missing);
 }
 assert.equal(current.phase,'exhausted');
 assert.equal(current.receipt.request_id,'request-7');
 assert.equal(verifyPdf(current,readable),current);
 const manual=recheckPdf(current);
 assert.equal(manual.phase,'manual');
 assert.equal(recheckPdf(manual),manual);
 assert.equal(verifyPdf(manual,missing).phase,'exhausted');
 assert.equal(hasLocalPdf(readable),true);
 const success=verifyPdf(manual,readable);
 assert.equal(success.phase,'confirmed');
 assert.equal(success.receipt.request_id,'request-7');
 assert.equal(recheckPdf(success),success);
});

test('verification errors stop checks and allow manual recovery without losing the receipt', () => {
 for(const response of [null,{acquisition:{state:'unavailable',next_action:'wait'}}]){
  const error=verifyPdf(ready,response);
  assert.equal(error.phase,'error');
  assert.equal(error.receipt.request_id,'request-7');
  const manual=recheckPdf(error);
  assert.equal(verifyPdf(manual,missing).phase,'exhausted');
  assert.equal(verifyPdf(manual,readable).phase,'confirmed');
 }
 for(const message of ['获取任务已完成，正在核验本地 PDF。','本地 PDF 仍不可读，已停止自动核验。',
  '本地 PDF 核验失败，请稍后重新核验。','重新核验 PDF'])assert.notEqual(t(message),message);
});

test('new acquisition states end verification and returning to ready retains the check budget', () => {
 for(const state of ['failed','challenge_paused','unsupported_drm','not_configured','unavailable']){
  const stopped=verifyPdf(ready,{acquisition:{state}});
  assert.equal(stopped.phase,'idle');
  assert.equal(stopped.receipt.state,state);
  assert.equal(stopped.receipt.request_id,'request-7');
  assert.equal(recheckPdf(stopped),stopped);
 }
 const queued=verifyPdf(ready,{acquisition:{state:'queued'}});
 assert.equal(queued.phase,'polling');
 const resumed=trackAcquisition({state:'ready'},queued);
 assert.equal(resumed.receipt.request_id,'request-7');
 assert.equal(verifyPdf(resumed,readable).phase,'confirmed');
 assert.equal(verifyPdf(verifyPdf(resumed,missing),missing).phase,'exhausted');
});

test('CNKI admin queue exposes manual and batch actions through the CSRF-protected endpoint', () => {
 const admin = source('CnkiAdminDesk.tsx');
 assert.match(admin, /fetch\(base \+ '\/fulltext\/ensure'/);
 assert.match(admin, /'X-CSRF-Token': csrf/);
 assert.match(admin, /paper_ids: ids\.map\(Number\)/);
 assert.match(admin, /input type="checkbox"/);
 for (const message of ['全文按需队列', '触发获取', '批量重试', '全文 P0', '题录 P1']) {
  assert.match(admin, new RegExp(message));
  assert.notEqual(t(message), message);
 }
});
