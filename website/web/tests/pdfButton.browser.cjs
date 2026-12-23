/* Browser verification for PaperDetail PDF button priority, slow/failed status checks, and acquisition lifecycle. */
const assert=require('node:assert/strict'),fs=require('node:fs/promises'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(__dirname,'../../src/siftra/web/static'),origin='http://pdf-button.test';
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2','.woff':'font/woff','.ttf':'font/ttf'};

async function run(){
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE}:{})});
 try{
  for(const width of [1440,390]){
   // 1. Cached paper (10265269 shape): detail returns BOTH local-library PDF link and pdf-acquisition, while status endpoint is delayed 2.5s.
   {
    const context=await browser.newContext({viewport:{width,height:900}}),page=await context.newPage();
    await context.addInitScript(()=>localStorage.setItem('siftra.ui.language','zh'));
    const posts=[],errors=[];let statusHits=0;
    page.on('pageerror',e=>errors.push(e.message));
    await context.route('**/*',async route=>{
     const req=route.request(),url=new URL(req.url()),p=url.pathname;
     if(req.method()!=='GET'){posts.push(p);return route.abort();}
     if(p==='/papers/10265269')return route.fulfill({contentType:'text/html',body:await fs.readFile(root+'/index.html')});
     if(p.startsWith('/assets/'))return route.fulfill({contentType:types[path.extname(p)]||'application/octet-stream',body:await fs.readFile(root+p)});
     if(p==='/api/auth/session')return route.fulfill({json:{interface:'reader',authentication_required:false,user:null,csrf:''}});
     if(p==='/api/overview')return route.fulfill({json:{index:{phase:'ready',overview:{papers:1}}}});
     if(p==='/api/papers/10265269')return route.fulfill({json:{paper:{number:'10265269',has_pdf:1,record:{articleTitle:'Sample 10265269',authors:[],abstract:'Cached.',keywords:{}},resources:[
      {id:'10265269',href:'/api/resources/local-library/10265269',reader_href:'/api/resources/local-library/10265269/reader',media_type:'application/pdf',label:'阅读 PDF'},
      {id:'article-content',kind:'document',href:'/api/content/10265269'},
      {id:'original-acquisition',kind:'pdf-acquisition',href:'/api/content/10265269/pdf'}
     ]}}});
     if(p==='/api/content/10265269/pdf'){statusHits++;await new Promise(r=>setTimeout(r,2500));return route.fulfill({json:{state:'ready',reader_url:'/api/resources/local-library/10265269/reader'}});}
     if(p==='/api/content/10265269')return route.fulfill({json:{state:'ready',document:{version:'v1',source:'ieee_html',body_url:'/api/content/10265269/html',toc:[]}}});
     if(p==='/api/content/10265269/html')return route.fulfill({contentType:'text/html',body:'<p>Body</p>'});
     if(p.endsWith('/metadata/status'))return route.fulfill({json:{state:'disabled'}});
     if(p.endsWith('/references')||p.endsWith('/citations')||p.endsWith('/patent-citations'))return route.fulfill({json:{state:'disabled',items:[],total:0,counts:{ieee:null,nonIeee:null,total:null},source_presence:'unknown'}});
     return route.abort();
    });
    await page.goto(origin+'/papers/10265269',{waitUntil:'domcontentloaded'});
    const link=page.locator('a.detail-pdf-trigger');
    await link.waitFor({timeout:1000});
    assert.equal(await link.getAttribute('href'),'/api/resources/local-library/10265269/reader');
    assert.equal(await page.getByRole('button',{name:'获取 PDF'}).count(),0);
    assert.deepEqual(posts,[]);
    assert.equal(statusHits,0);
    assert.deepEqual(errors,[]);
    await context.close();
   }

   // 2. Non-cached paper with has_pdf=1 (not trusted alone):
   //    slow check -> 503 failure -> manual recheck -> confirmed missing -> submit (no duplicate POST)
   //    -> queued -> downloading -> retry_wait -> failed -> manual retry -> ready (auto-updates without refresh).
   {
    const context=await browser.newContext({viewport:{width,height:900}}),page=await context.newPage();
    await context.addInitScript(()=>localStorage.setItem('siftra.ui.language','zh'));
    const posts=[],errors=[];
    let pdfMode='slow_fail';
    let releaseEnsure,releaseRetry;
    const ensurePending=new Promise(r=>{releaseEnsure=r;});
    const retryPending=new Promise(r=>{releaseRetry=r;});
    page.on('pageerror',e=>errors.push(e.message));
    await context.route('**/*',async route=>{
     const req=route.request(),url=new URL(req.url()),p=url.pathname;
     if(req.method()==='POST'){
      posts.push(p);
      if(p==='/api/agent/v1/papers/200/ensure'){
       if(posts.length===1){
        await ensurePending;
        pdfMode='queued';
        return route.fulfill({status:202,json:{request_id:'a'.repeat(32),resources:{pdf:{state:'pending',phase:'ieee_pdf:queued',next_action:'wait',retry_after_seconds:.2}}}});
       }
       await retryPending;
       pdfMode='ready';
       return route.fulfill({status:200,json:{request_id:'b'.repeat(32),resources:{pdf:{state:'ready'}}}});
      }
      return route.abort();
     }
     if(p==='/papers/200')return route.fulfill({contentType:'text/html',body:await fs.readFile(root+'/index.html')});
     if(p.startsWith('/assets/'))return route.fulfill({contentType:types[path.extname(p)]||'application/octet-stream',body:await fs.readFile(root+p)});
     if(p==='/api/auth/session')return route.fulfill({json:{interface:'reader',authentication_required:false,user:null,csrf:''}});
     if(p==='/api/overview')return route.fulfill({json:{index:{phase:'ready',overview:{papers:1}}}});
     if(p==='/api/papers/200')return route.fulfill({json:{paper:{number:'200',has_pdf:1,record:{articleTitle:'Missing PDF sample',authors:[],abstract:'Abstract.',keywords:{}},resources:[
      {id:'original-acquisition',kind:'pdf-acquisition',href:'/api/content/200/pdf'}
     ]}}});
     if(p==='/api/content/200/pdf'){
      if(pdfMode==='slow_fail'){await new Promise(r=>setTimeout(r,450));return route.fulfill({status:503,json:{error:'resource_service_unavailable',next_action:'stop'}});}
      if(pdfMode==='missing')return route.fulfill({json:{state:'missing'}});
      if(pdfMode==='queued')return route.fulfill({json:{state:'queued',phase:'ieee_pdf:queued',next_action:'wait',retry_after_seconds:.12}});
      if(pdfMode==='downloading')return route.fulfill({json:{state:'fetching',phase:'downloading',next_action:'wait',retry_after_seconds:.12}});
      if(pdfMode==='retry_wait')return route.fulfill({json:{state:'failed',phase:'retry_wait',next_action:'wait',next_retry_at:1800021600,retry_after_seconds:.12,retry_attempts:1,max_retry_attempts:3,job:{kind:'ieee_pdf',state:'failed',error:'network_error'}}});
      if(pdfMode==='failed')return route.fulfill({json:{state:'failed',retry_attempts:1,max_retry_attempts:3,job:{kind:'ieee_pdf',state:'failed',error:'network_error'}}});
      if(pdfMode==='ready')return route.fulfill({json:{state:'ready',reader_url:'/api/resources/local-library/200/reader'}});
     }
     if(p.startsWith('/api/agent/v1/requests/')){
      const ready=pdfMode==='ready',failed=pdfMode==='failed',retryWait=pdfMode==='retry_wait';
      return route.fulfill({json:{request_id:p.split('/').pop(),resources:{pdf:{
       state:ready?'ready':failed||retryWait?'failed':'pending',
       ...(pdfMode==='queued'?{phase:'ieee_pdf:queued'}:pdfMode==='downloading'?{phase:'downloading'}:retryWait?{phase:'retry_wait',next_retry_at:1800021600}:{}),
       next_action:ready||failed?undefined:'wait',
       retry_after_seconds:.12
      }}}});
     }
     if(p.endsWith('/metadata/status'))return route.fulfill({json:{state:'disabled'}});
     if(p.endsWith('/references')||p.endsWith('/citations')||p.endsWith('/patent-citations'))return route.fulfill({json:{state:'disabled',items:[],total:0,counts:{ieee:null,nonIeee:null,total:null},source_presence:'unknown'}});
     return route.abort();
    });

    await page.goto(origin+'/papers/200',{waitUntil:'domcontentloaded'});
    const slot=page.locator('.pdf-acquisition');
    await slot.locator('.pdf-check-pending').waitFor();
    assert.equal(await slot.getByRole('button',{name:'获取 PDF'}).count(),0);
    await slot.getByRole('button',{name:'正在检查 PDF…'}).waitFor({timeout:1000});
    await slot.getByRole('button',{name:'重新检查 PDF'}).waitFor({timeout:2000});
    assert.equal(await slot.getByRole('button',{name:'获取 PDF'}).count(),0);
    assert.deepEqual(posts,[]);

    // Retry check -> confirmed missing
    pdfMode='missing';
    await slot.getByRole('button',{name:'重新检查 PDF'}).click();
    const acquireBtn=slot.getByRole('button',{name:'获取 PDF'});
    await acquireBtn.waitFor({timeout:1500});
    assert.deepEqual(posts,[]);

    // Click Acquire -> immediate submitting feedback, prevent duplicate click, then step through queued -> downloading -> retry_wait -> failed
    await acquireBtn.focus();
    await acquireBtn.click();
    const submittingBtn=slot.getByRole('button',{name:'正在提交…'});
    await submittingBtn.waitFor({timeout:1000});
    assert(await submittingBtn.isDisabled());
    // Attempting a duplicate click on disabled button cannot trigger another POST.
    await submittingBtn.click({force:true});
    releaseEnsure();

    await slot.getByRole('button',{name:'任务已排队'}).waitFor({timeout:2000});
    pdfMode='downloading';
    await slot.getByRole('button',{name:'正在下载 PDF'}).waitFor({timeout:2000});
    pdfMode='retry_wait';
    await slot.getByRole('button',{name:'等待自动重试'}).waitFor({timeout:2000});
    pdfMode='failed';
    const retryBtn=slot.getByRole('button',{name:'重试获取 PDF'});
    await retryBtn.waitFor({timeout:2000});
    assert.equal(posts.length,1);

    // Click Retry -> submitting -> ready without page reload + keyboard focus moves to Read PDF link
    await retryBtn.focus();
    await retryBtn.click();
    await slot.getByRole('button',{name:'正在提交…'}).waitFor({timeout:1000});
    releaseRetry();

    const readyLink=page.locator('a.detail-pdf-trigger');
    await readyLink.waitFor({timeout:3000});
    assert.equal(await readyLink.getAttribute('href'),'/api/resources/local-library/200/reader');
    assert.equal(posts.length,2);
    assert.equal(await page.evaluate(()=>document.activeElement?.className.includes('detail-pdf-trigger')),true);
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.deepEqual(errors,[]);
    await context.close();
   }
  }
  console.log(JSON.stringify({ok:true,widths:[1440,390]}));
 }finally{await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
