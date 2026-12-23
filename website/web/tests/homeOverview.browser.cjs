/* Browser verification for homepage inline metadata and reading resource overview, zero/unavailable states, bilingual, and AdminPage isolation. */
const assert=require('node:assert/strict'),fs=require('node:fs/promises'),path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(__dirname,'../../src/siftra/web/static'),origin='http://home-overview.test';
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.woff2':'font/woff2','.woff':'font/woff','.ttf':'font/ttf'};

async function run(){
 const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE}:{})});
 try{
  const htmlWithCnki=(await fs.readFile(root+'/index.html','utf8')).replace('</head>','<meta name="siftra-cnki" content="enabled"></head>');
  for(const width of [1440,390,320]){
   const context=await browser.newContext({viewport:{width,height:900}}),page=await context.newPage();
   await context.addInitScript(()=>localStorage.setItem('siftra.ui.language','zh'));
   let scenario='acceptance';
   const errors=[];page.on('pageerror',e=>errors.push(e.message));
   await context.route('**/*',async route=>{
    const req=route.request(),u=new URL(req.url()),p=u.pathname;
    if(p==='/'||p==='/admin')return route.fulfill({contentType:'text/html',body:htmlWithCnki});
    if(p.startsWith('/assets/'))return route.fulfill({contentType:types[path.extname(p)]||'application/octet-stream',body:await fs.readFile(root+p)});
    if(p==='/api/auth/session'){const isAdmin=(req.headers().referer||'').includes('/admin');return route.fulfill({json:{interface:isAdmin?'admin':'reader',authentication_required:isAdmin,user:isAdmin?{username:'owner',role:'admin',must_change:false,csrf:'csrf-1'}:null,csrf:isAdmin?'csrf-1':''}});}
    if(p==='/api/overview'){
     if(scenario==='failed')return route.fulfill({status:503,json:{error:'service_unavailable'}});
     const zero=scenario==='zero';
     const missingDenom=scenario==='missing_denom';
     return route.fulfill({json:{index:{phase:'ready',year_range:{min:1884,max:2027},overview:{
      papers:zero?0:7362537,
      venues:[{kind:'Journals',n:522},{kind:'Conferences',n:10914}],
      field_states:[],
      resource_coverage:[
       {id:'local-library',numerator:zero?0:199598,denominator:missingDenom?null:zero?10:7362537,status:'ready',note_i18n:{zh:'PDF 范围说明',en:'PDF scope note'}},
       {id:'article-content',numerator:zero?0:42639,denominator:missingDenom?null:zero?10:199503,status:'ready',note_i18n:{zh:'仅统计精选范围内的记录。',en:'Counted over curated-scope records only.'}}
      ]
     }}}});
    }
    if(p==='/api/arxiv/overview'){
     if(scenario==='failed')return route.fulfill({status:503,json:{error:'service_unavailable'}});
     return route.fulfill({json:{indexed:scenario==='zero'?0:3269971,year_range:{min:1991,max:2026}}});
    }
    if(p==='/api/cnki/overview'){
     if(scenario==='failed')return route.fulfill({status:503,json:{error:'service_unavailable'}});
     const zero=scenario==='zero';
     return route.fulfill({json:{papers_total:zero?0:3183,fulltext_ready_total:zero?0:5,institutions:[],tiers:[],indicators:[],funds:[],topics:[]}});
    }
    if(p==='/api/search/unified')return route.fulfill({json:{items:[],total:0,next_cursor:null,partial:false,sources:{},source_notes:[]}});
    if(p==='/api/admin/runs')return route.fulfill({json:{items:[]}});
    if(p==='/api/admin/users')return route.fulfill({json:{items:[]}});
    if(p==='/api/admin/audit')return route.fulfill({json:{items:[]}});
    if(p==='/api/admin/maintenance')return route.fulfill({json:null});
    if(p==='/api/admin/overview')return route.fulfill({json:{index:{phase:'ready',overview:{papers:7362537,venues:[{kind:'Journals',n:522},{kind:'Conferences',n:10914}],field_states:[],resource_coverage:[{id:'local-library',label_i18n:{zh:'全部论文 PDF 覆盖率',en:'All-paper PDF coverage'},numerator:199598,denominator:7362537,status:'ready'},{id:'article-content',label_i18n:{zh:'精选正文覆盖率',en:'Curated full-text coverage'},numerator:42639,denominator:199503,status:'ready'}]}}}});
    return route.abort();
   });

   // 1. Source and resource counts share the same row on desktop; scroll on mobile.
   await page.goto(origin+'/',{waitUntil:'networkidle'});
   const cards=page.locator('.reader-hero .stats .stat');
   assert.equal(await cards.count(),5);
   assert.equal(await cards.nth(0).locator('span').innerText(),'IEEE 论文');
   assert.equal(await cards.nth(0).locator('strong').innerText(),'7,362,537 篇');
   assert.equal(await cards.nth(1).locator('span').innerText(),'arXiv 论文');
   assert.equal(await cards.nth(1).locator('strong').innerText(),'3,269,971 篇');
   assert.equal(await cards.nth(2).locator('span').innerText(),'知网硕博论文');
   assert.equal(await cards.nth(2).locator('strong').innerText(),'3,183 篇');
   assert.equal(await cards.nth(2).locator('small').innerText(),'5 篇全文就绪');

   const panel=page.locator('.home-overview-stats');
   assert.equal(await page.locator('.reading-resources-toggle,.reading-resources-panel').count(),0);
   const tops=await cards.evaluateAll(els=>els.map(el=>Math.round(el.getBoundingClientRect().top)));
   assert.equal(new Set(tops).size,1);
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-label').innerText(),'IEEE PDF');
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-value').innerText(),'199,598 篇');
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-meta').innerText(),'覆盖率 2.71%');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-label').innerText(),'IEEE 精选正文');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-value').innerText(),'42,639 篇');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-meta').innerText(),'覆盖率 21.37%');
   assert.match(await panel.locator('[data-metric="body"]').getAttribute('title'),/199,503.*仅统计精选范围内的记录。/);
   assert.match(await panel.locator('[data-metric="pdf"]').getAttribute('title'),/7,362,537/);
   assert.match(await page.locator('.app-footer').innerText(),/IEEE、arXiv 与知网硕博论文元数据与阅读资源/);
   assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));

   // Check English switch
   const menu=page.locator('.header-more-trigger');
   if(await menu.isVisible())await menu.click();
   await page.locator('.app-header .language-switch button[lang="en"]').click();
   assert.equal(await cards.nth(0).locator('span').innerText(),'IEEE papers');
   assert.equal(await cards.nth(2).locator('span').innerText(),'CNKI theses');
   assert.equal(await cards.nth(2).locator('small').innerText(),'5 full texts ready');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-label').innerText(),'IEEE curated full text');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-meta').innerText(),'Coverage 21.37%');
   assert.match(await panel.locator('[data-metric="body"]').getAttribute('title'),/199,503.*Counted over curated-scope records only/);

   // Switch back to Chinese for zero & failed checks
   if(await menu.isVisible())await menu.click();
   await page.locator('.app-header .language-switch button[lang="zh-CN"]').click();

   // 2. Explicit zeros
   scenario='zero';
   await page.reload({waitUntil:'networkidle'});
   assert.equal(await cards.nth(0).locator('strong').innerText(),'0 篇');
   assert.equal(await cards.nth(1).locator('strong').innerText(),'0 篇');
   assert.equal(await cards.nth(2).locator('strong').innerText(),'0 篇');
   assert.equal(await cards.nth(2).locator('small').innerText(),'0 篇全文就绪');
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-value').innerText(),'0 篇');
   assert.match(await panel.locator('[data-metric="pdf"] .reading-resource-meta').innerText(),/0\.00%/);
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-value').innerText(),'0 篇');
   assert.match(await panel.locator('[data-metric="body"] .reading-resource-meta').innerText(),/0\.00%/);

   // 3. Known counts with invalid/missing denominators -> show counts, omit percentages
   scenario='missing_denom';
   await page.reload({waitUntil:'networkidle'});
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-value').innerText(),'199,598 篇');
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-meta').innerText(),'覆盖率暂不可用');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-value').innerText(),'42,639 篇');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-meta').innerText(),'覆盖率暂不可用');

   // 4. Request failures -> show 暂不可用, never 0 篇
   scenario='failed';
   await page.reload({waitUntil:'networkidle'});
   assert.equal(await cards.nth(0).locator('strong').innerText(),'暂不可用');
   assert.equal(await cards.nth(1).locator('strong').innerText(),'暂不可用');
   assert.equal(await cards.nth(2).locator('strong').innerText(),'暂不可用');
   assert.equal(await panel.locator('[data-metric="pdf"] .reading-resource-value').innerText(),'暂不可用');
   assert.equal(await panel.locator('[data-metric="body"] .reading-resource-value').innerText(),'暂不可用');

   // 4. AdminPage keeps its original OverviewCards layout
   if(width===1440){
    await page.goto(origin+'/admin#index',{waitUntil:'networkidle'});
    const adminStats=page.locator('.admin-content .stats .stat');
    await adminStats.first().waitFor();
    assert.equal(await adminStats.count(),5);
    assert.equal(await adminStats.nth(0).locator('span').innerText(),'论文记录');
    assert.equal(await adminStats.nth(1).locator('span').innerText(),'期刊');
    assert.equal(await adminStats.nth(2).locator('span').innerText(),'会议系列');
    assert.equal(await adminStats.nth(3).locator('span').innerText(),'全部论文 PDF 覆盖率');
    assert.equal(await adminStats.nth(4).locator('span').innerText(),'精选正文覆盖率');
   }
   assert.deepEqual(errors,[]);
   await context.close();
  }
  console.log(JSON.stringify({ok:true,widths:[1440,390,320]}));
 }finally{await browser.close();}
}
run().catch(e=>{console.error(e);process.exitCode=1;});
