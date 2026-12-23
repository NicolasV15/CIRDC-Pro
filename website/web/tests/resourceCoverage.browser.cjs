/* Fixture-only multi-metric acceptance. Set PLAYWRIGHT_MODULE, optionally
 * PLAYWRIGHT_CHROMIUM_EXECUTABLE and SIFTRA_BROWSER_OUTPUT. All requests mocked. */
const {serveUnifiedFromLegacy}=require('./unifiedFixture.cjs');
const fs=require('node:fs/promises'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
/** Phones keep the language switch in the header menu. */
async function chooseLanguage(page,lang){const menu=page.locator('.header-more-trigger');if(await menu.isVisible())await menu.click();await page.locator(`.app-header .language-switch button[lang="${lang}"]`).click();}
const root=path.resolve(__dirname,'../../src/siftra/web/static'),origin='http://coverage-fixture.test';
const types={'.html':'text/html','.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.woff2':'font/woff2','.woff':'font/woff'};
async function main(){const browser=await chromium.launch({headless:true,...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE?{executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE}:{})}),reports=[];
try{for(const profile of [{name:'desktop',width:1440,height:1000},{name:'mobile',width:390,height:844,touch:true},{name:'narrow-dark',width:320,height:760,touch:true,dark:true}]){
 const context=await browser.newContext({viewport:{width:profile.width,height:profile.height},locale:'zh-CN',isMobile:!!profile.touch,hasTouch:!!profile.touch,colorScheme:profile.dark?'dark':'light'}),blocked=[],errors=[];let mode='ready';await context.addInitScript(()=>localStorage.setItem('siftra.ui.language','zh'));
 await context.route('**/*',async route=>{const req=route.request(),u=new URL(req.url()),p=u.pathname;if(req.method()!=='GET'||u.origin!==origin){blocked.push(req.method()+' '+p);return route.abort();}
 if(p==='/')return route.fulfill({contentType:'text/html',body:await fs.readFile(root+'/index.html')});if(p.startsWith('/assets/'))return route.fulfill({contentType:types[path.extname(p)]||'application/octet-stream',body:await fs.readFile(root+p)});
 if(p==='/api/auth/session')return route.fulfill({json:{interface:'reader',authentication_required:false,user:null,csrf:''}});
 if(p==='/api/overview')return route.fulfill({json:{index:{phase:'ready',year_range:{min:1884,max:2027},overview:{papers:7350374,venues:[{kind:'Journals',n:1234},{kind:'Conferences',n:9876}],field_states:[],resource_coverage:[{id:'pdf',label_i18n:{zh:'全部论文 PDF 覆盖率',en:'All-paper PDF coverage'},numerator:199234,denominator:7350374,institution_not_licensed:225,status:'ready',sampled_at:'2026-11-02T00:00:00Z'},{id:'body',label_i18n:{zh:'精选正文覆盖率',en:'Curated full-text coverage'},numerator:mode==='unavailable'?null:mode==='zero'?0:5,denominator:mode==='unavailable'?null:100,status:mode==='unavailable'?'unavailable':'ready',sampled_at:'2026-11-02T00:00:00Z',note_i18n:{zh:'按精选范围内记录计算。',en:'Computed over curated-scope records.'}}]}}}});
 if(p==='/api/papers')return route.fulfill({json:{items:[{number:'83000805',title:'Fixture',year:2026,kind:'Journals',venue:'4',authors:'',author_refs:[],publication:'Fixture',snippet:'Cached summary',resources:[]}],total:u.searchParams.has('q')?1:100,next_cursor:null,partial:false}});
 blocked.push(p);return route.abort();});
 await serveUnifiedFromLegacy(context);
 const page=await context.newPage();page.setDefaultTimeout(12000);page.on('pageerror',e=>errors.push(e.message));
 await page.goto(origin+'/',{waitUntil:'networkidle'});
 const stats=page.locator('.stats');
 assert.equal(await stats.locator('.stat').count(),5,'Source and reading resource counts are peers');
 assert.equal(await page.locator('.reading-resources-toggle,.reading-resources-panel').count(),0);
 const panel=page.locator('.home-overview-stats');
 const pdf=panel.locator('[data-metric="pdf"]'),body=panel.locator('[data-metric="body"]');
 assert.equal(await pdf.locator('.reading-resource-value').innerText(),'199,234 篇');
 assert.match(await pdf.locator('.reading-resource-meta').innerText(),/2\.71%/);
 assert.match(await pdf.getAttribute('title'),/7,350,374/);
 assert.equal(await body.locator('.reading-resource-value').innerText(),'5 篇');
 assert.match(await body.locator('.reading-resource-meta').innerText(),/5\.00%/);
 assert.match(await body.getAttribute('title'),/100/);
 assert.match(await body.getAttribute('title'),/按精选范围内记录计算。/);
 assert(!await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth));
 if((process.env.SIFTRA_BROWSER_OUTPUT||process.env.CIRDC_BROWSER_OUTPUT))await page.locator('.reader-hero').screenshot({path:path.join((process.env.SIFTRA_BROWSER_OUTPUT||process.env.CIRDC_BROWSER_OUTPUT),'coverage-'+profile.name+'.png')});
 await page.getByRole('textbox',{name:'搜索论文',exact:true}).fill('Filtered');await page.locator('.search-box').evaluate(el=>el.requestSubmit());await page.waitForTimeout(150);assert.match(await body.locator('.reading-resource-meta').innerText(),/5\.00%/);
 await chooseLanguage(page,'en');
 assert.equal(await panel.getByText('IEEE curated full text',{exact:true}).count(),1);
 assert.equal(await panel.getByText('IEEE PDF',{exact:true}).count(),1);
 assert.match(await body.getAttribute('title'),/Computed over curated-scope records/);
 mode='unavailable';await page.reload({waitUntil:'networkidle'});
 assert.equal(await page.locator('[data-metric="body"] .reading-resource-value').innerText(),'暂不可用');
 assert.match(await page.locator('[data-metric="pdf"] .reading-resource-meta').innerText(),/2\.71%/);
 mode='zero';await page.reload({waitUntil:'networkidle'});
 assert.equal(await page.locator('[data-metric="body"] .reading-resource-value').innerText(),'0 篇');
 assert.match(await page.locator('[data-metric="body"] .reading-resource-meta').innerText(),/0\.00%/);
 assert.deepEqual(blocked,[]);assert.deepEqual(errors,[]);
 reports.push({profile:profile.name,metrics:2,cards:5,inlineResources:true,scopedDenominator:true,independentCounts:true,unavailableIsNotZero:true,verifiedZero:true,filtersDoNotChangeScope:true,bilingual:true,realApiRequests:0,collectionRequests:0});
 console.log(JSON.stringify(reports.at(-1)));await context.close();
}}finally{await browser.close();}if((process.env.SIFTRA_BROWSER_OUTPUT||process.env.CIRDC_BROWSER_OUTPUT))await fs.writeFile(path.join((process.env.SIFTRA_BROWSER_OUTPUT||process.env.CIRDC_BROWSER_OUTPUT),'coverage-browser-result.json'),JSON.stringify({reports},null,2)+'\n');}
main().catch(error=>{console.error(error);process.exitCode=1});
