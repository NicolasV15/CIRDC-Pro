/* arXiv paper and PDF parse versions are fixtures; no production conversion is submitted. */
const fs=require('node:fs/promises'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=(process.env.SIFTRA_STATIC_ROOT||process.env.CIRDC_STATIC_ROOT)||path.resolve(__dirname,'../../src/siftra/web/static');
const origin=(process.env.SIFTRA_PDF_LIVE_ORIGIN||process.env.CIRDC_PDF_LIVE_ORIGIN)||'http://pdf-versions.test',aid='83001301',base='/api/arxiv/papers/83001301/versions/1';
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.json':'application/json','.woff2':'font/woff2','.woff':'font/woff'};
async function main(){
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE}:{})});
 try{for(const width of [1440,390,320]){
  const context=await browser.newContext({viewport:{width,height:900}}),errors=[],posts=[];
  await context.addInitScript(()=>localStorage.setItem('siftra.ui.language','zh'));
  let advanced=false,pending=false,failed=false,publisher=false,polls=0,reject=false,complete=false;
  await context.route('**/*',async route=>{
   const req=route.request(),u=new URL(req.url()),p=u.pathname;
   assert.equal(u.origin,origin);
   if(req.method()!=='GET'){
    assert.equal(p,base+'/reparse');assert.deepEqual(req.postDataJSON(),{version:'standard-v1'});posts.push(p);
    if(reject){reject=false;return route.fulfill({status:503,json:{error:'service_unavailable'}});}
    pending=true;polls=0;return route.fulfill({status:202,json:{state:'queued'}});
   }
   if(p==='/arxiv/papers/'+aid||p.startsWith('/assets/')){
    if((process.env.SIFTRA_PDF_LIVE_ORIGIN||process.env.CIRDC_PDF_LIVE_ORIGIN))return route.continue();
    return route.fulfill({contentType:p.startsWith('/arxiv/papers/')?'text/html':types[path.extname(p)]||'application/octet-stream',body:await fs.readFile(p.startsWith('/assets/')?root+p:root+'/index.html')});
   }
   if(p==='/api/auth/session')return route.fulfill({json:{interface:'reader',authentication_required:false,user:null,csrf:''}});
   if(p==='/api/overview')return route.fulfill({json:{index:{phase:'ready',overview:{papers:1,venues:[],field_states:[]}}}});
   if(p==='/api/arxiv/papers/'+aid)return route.fulfill({json:{paper:{paper_id:aid,arxiv_id:'2402.08954',title:'arXiv PDF versions fixture',authors_raw:'A. Author',abstract:'Cached abstract.',metadata:{categories:['cs.AI']},versions:[{version:1,version_date:'2026-11-01'},{version:2,version_date:'2026-12-01'}]}}});
   if(p.endsWith('/versions/2/resources')||p.endsWith('/versions/2/document'))return route.fulfill({json:{state:'ready',reading_ready:true,acquisition_complete:true,resources:{html:{state:'ready'},pdf:{state:'ready'},source:{state:'ready'}},document:{state:'ready',source:'arxiv_html',version:'native-v2',body_url:'/api/fixture-body?version=v2-native',toc:[],assets_ready:0,assets_total:0}}});
   if(p===base+'/resources')return route.fulfill({json:{state:'ready',reading_ready:true,acquisition_complete:true,resources:{html:{state:'unavailable'},pdf:{state:'ready'},source:{state:'unavailable'}},document:{source:'pdf_parse',version:'standard-v1'}}});
   if(p===base+'/document'){
    if(pending&&complete&&++polls>=3){pending=false;advanced=!failed;}
    const choice=publisher?'publisher':u.searchParams.get('version')==='advanced-v1'&&advanced?'advanced':'standard';
    const document={state:'ready',source:publisher?'arxiv_html':'pdf_parse',tier:choice,version:choice+'-v1',body_url:'/api/fixture-body?version='+choice,toc:[],assets_ready:0,assets_total:0};
    const variants=publisher?{}:{pdf_versions:[{tier:'standard',version:'standard-v1'},...(advanced?[{tier:'advanced',version:'advanced-v1'}]:[])],pdf_reparse:{href:base+'/reparse',state:pending?'fetching':advanced?'ready':failed?'failed':'missing'}};
    return route.fulfill({json:{state:'ready',retry_after_seconds:.05,document,...variants}});
   }
   if(p==='/api/fixture-body')return route.fulfill({contentType:'text/html',body:'<p>'+u.searchParams.get('version')+' cached body</p>'});
   if(p.endsWith('/metadata/status'))return route.fulfill({json:{state:'disabled'}});
   if(p.endsWith('/references')||p.endsWith('/citations')||p.endsWith('/patent-citations'))return route.fulfill({json:{number:aid,state:'disabled',group:u.searchParams.get('group')||'ieee',group_states:{ieee:'disabled',nonIeee:'disabled'},version:null,items:[],total:0,next_offset:null,source_presence:'unknown',counts:{ieee:null,nonIeee:null,total:null},stored_counts:{ieee:0,nonIeee:0,total:0}}});
   throw Error('Unexpected request '+p);
  });
  const page=await context.newPage();page.setDefaultTimeout(12000);page.on('pageerror',e=>errors.push(e.message));
  await page.goto(origin+'/arxiv/papers/'+aid+'?source=arxiv&v=1',{waitUntil:'networkidle'});
  const control=page.locator('.pdf-parse-control'),body=page.locator('.document-body');
  await control.getByRole('button',{name:'用 Advanced 引擎重新解析',exact:true}).waitFor();assert.equal(posts.length,0);assert.equal(await control.locator('.pdf-engine-details [role=status]').innerText(),'当前引擎：Standard 引擎');const help=control.locator('small');assert.equal(await help.innerText(),'默认使用 Standard 引擎即可，仅在图表复杂或转换问题较多时尝试 Advanced 引擎。');assert.equal(await control.getByRole('button').getAttribute('aria-describedby'),await help.getAttribute('id'));assert((await help.boundingBox()).y>(await control.locator('[role=status]').boundingBox()).y);
  reject=true;await control.getByRole('button').click();await control.getByRole('alert').waitFor();assert.match(await body.innerText(),/standard cached body/);
  failed=true;await control.getByRole('button').click();await control.getByRole('button',{name:'Advanced 引擎解析中…',exact:true}).waitFor();assert(await control.getByRole('button').isDisabled());complete=true;
  await control.getByRole('button',{name:'重试 Advanced 引擎解析',exact:true}).waitFor();assert.match(await body.innerText(),/standard cached body/);
  failed=false;complete=false;await control.getByRole('button').click();await control.getByRole('button',{name:'Advanced 引擎解析中…',exact:true}).waitFor();complete=true;await control.getByRole('button',{name:'切换到 Advanced 引擎解析版本',exact:true}).waitFor();assert.equal(await control.getByRole('button').count(),1);
  const count=posts.length;await page.locator('.language-switch button[lang="en"]').evaluate(el=>el.click());await control.getByRole('button',{name:'Switch to Advanced engine version',exact:true}).waitFor();await page.locator('.language-switch button[lang="zh-CN"]').evaluate(el=>el.click());await control.getByRole('button').focus();await page.keyboard.press('Enter');await page.waitForFunction(()=>document.querySelector('.document-body')?.textContent==='advanced cached body');
  await control.getByRole('button',{name:'切换到 Standard 引擎解析版本',exact:true}).click();await page.waitForFunction(()=>document.querySelector('.document-body')?.textContent==='standard cached body');assert.equal(posts.length,count);
  await control.getByRole('button').click();await control.getByRole('button',{name:'切换到 Standard 引擎解析版本',exact:true}).waitFor();
  await page.locator('.arxiv-version-switch button').filter({hasText:'v2'}).click();await page.waitForFunction(()=>document.querySelector('.document-body')?.textContent==='v2-native cached body');assert.equal(await control.count(),0);assert.equal(posts.length,count);
  await page.locator('.arxiv-version-switch button').filter({hasText:'v1'}).click();await control.getByRole('button',{name:'切换到 Advanced 引擎解析版本',exact:true}).waitFor();assert.match(await body.innerText(),/standard cached body/);
  await control.getByRole('button').click();await control.getByRole('button',{name:'切换到 Standard 引擎解析版本',exact:true}).waitFor();
  publisher=true;await control.getByRole('button').click();await page.waitForFunction(()=>document.querySelector('.document-body')?.textContent==='publisher cached body');assert.equal(await control.count(),0);assert.equal(posts.length,count);
  assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth));assert.deepEqual(errors,[]);
  console.log(JSON.stringify({width,singleButton:true,explicitPostOnly:true,retry:true,bothVersions:true,publisherPromotion:true,arxivVersionIsolation:true,posts:count}));await context.close();
 }}finally{await browser.close();}
}
main().catch(error=>{console.error(error);process.exitCode=1;});
