/* Fixture-only acceptance for both reader routes at desktop and mobile widths. */
const assert=require('node:assert/strict');
const fs=require('node:fs/promises');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');

const origin='https://cross-links.example.test';
const staticRoot=path.resolve(__dirname,'../../src/siftra/web/static');
const types={'.js':'text/javascript','.css':'text/css','.svg':'image/svg+xml','.woff2':'font/woff2'};
const ieee='/papers/12345678',arxiv='/arxiv/papers/41',unlinked='/papers/87654321';
const arxivLink={target_kind:'arxiv',target_id:'2401.12345',target_paper_id:'41',target_title:'An amplifier preprint',
 relation_type:'published_as',verified:1,match_method:'l1_doi_exact',target_year:2024};
const ieeeLink={target_kind:'ieee',target_id:'12345678',target_title:'AmplifierMeasurements'.repeat(8),
 relation_type:'preprint_of',verified:1,match_method:'l2_title_author_fingerprint',target_publication:'Example Journal',target_year:2025};
const themes=['classic-green','plain-white','graphite','paper','midnight','lavender'];

async function main(){
 const browser=await chromium.launch({headless:true});
 try{
  for(const width of [1440,390,320]){
   const context=await browser.newContext({viewport:{width,height:900},locale:'zh-CN'});
   const errors=[],unexpected=[];
   await context.route('**/*',async route=>{
    const request=route.request(),url=new URL(request.url()),p=url.pathname;
    if(url.origin!==origin||request.method()!=='GET'){unexpected.push(request.url());return route.abort();}
    if([ieee,arxiv,unlinked].includes(p))return route.fulfill({path:path.join(staticRoot,'index.html'),contentType:'text/html'});
    if(p.startsWith('/assets/'))return route.fulfill({body:await fs.readFile(path.join(staticRoot,p)),contentType:types[path.extname(p)]});
    if(p==='/api/auth/session')return route.fulfill({json:{interface:'reader',authentication_required:false,user:null}});
    if(p==='/api/overview')return route.fulfill({json:{index:{phase:'ready'}}});
    if(p===`/api${ieee}`||p===`/api${unlinked}`)return route.fulfill({json:{paper:{number:p.split('/').at(-1),record:{articleTitle:'Amplifier measurements',abstract:'Example abstract.',authors:[],keywords:{}},resources:[]}}});
    if(p===`/api${arxiv}`)return route.fulfill({json:{paper:{paper_id:'41',arxiv_id:'2401.12345',title:'An amplifier preprint',abstract:'Example preprint.',authors_raw:'Fixture Author',versions:[{version:1,version_date:'2024-01-02'}]}}});
    if(p===`/api${ieee}/cross-links`)return route.fulfill({json:{links:[arxivLink]}});
    if(p===`/api${arxiv}/cross-links`)return route.fulfill({json:{links:[ieeeLink]}});
    if(p===`/api${unlinked}/cross-links`)return route.fulfill({json:{links:[]}});
    if(p===`/api${arxiv}/versions/1/resources`)return route.fulfill({json:{state:'not_packaged',resources:{}}});
    if(p.endsWith('/metadata/status'))return route.fulfill({json:{state:'disabled'}});
    if(/\/(references|citations|patent-citations)$/.test(p))return route.fulfill({json:{state:'disabled',items:[],total:0}});
    unexpected.push(p);return route.abort();
   });
   const page=await context.newPage();
   page.setDefaultTimeout(10000);
   page.on('pageerror',error=>errors.push(error.message));
   const card=page.locator('.cross-linked-versions');
   async function checkThemes(){
    for(const theme of themes){
     await page.evaluate(theme=>window.SiftraTheme.setPreference(theme),theme);
     assert(await card.evaluate((node,theme)=>{
      const style=getComputedStyle(node);
      return document.documentElement.dataset.theme===theme&&document.documentElement.scrollWidth<=innerWidth&&
       node.scrollWidth<=node.clientWidth&&style.backgroundColor===getComputedStyle(node).getPropertyValue('--theme-surface').trim()
        .replace(/^#([0-9A-F]{6})$/i,(_hex,digits)=>`rgb(${digits.match(/../g).map(n=>parseInt(n,16)).join(', ')})`);
     },theme),`Overflow or incorrect theme at ${width}px on ${page.url()} with ${theme}`);
    }
   }
   await page.goto(origin+ieee);
   await card.getByRole('heading',{name:'关联版本'}).waitFor();
   await checkThemes();
   const arxivAnchor=card.getByRole('link',{name:/arXiv 预印本 2401\.12345/});
   await arxivAnchor.focus();
   await Promise.all([page.waitForURL(`${origin}${arxiv}?v=1`),page.keyboard.press('Enter')]);
   await card.getByRole('link',{name:/IEEE 正式发表版本/}).waitFor();
   await checkThemes();
   const menu=page.locator('.header-more-trigger');
   if(await menu.isVisible())await menu.click();
   await page.locator('.app-header .language-switch button[lang="en"]').click();
   await card.getByRole('heading',{name:'Cross-Linked Version'}).waitFor();
   assert.match(await card.innerText(),/Example Journal · 2025 · Verified by title and authors/);
   await checkThemes();
   const ieeeAnchor=card.getByRole('link',{name:/IEEE published version/});
   await Promise.all([page.waitForURL(origin+ieee),ieeeAnchor.click()]);
   await card.getByRole('link',{name:/arXiv preprint 2401\.12345/}).waitFor();
   await checkThemes();
   const response=page.waitForResponse(origin+`/api${unlinked}/cross-links`);
   await page.goto(origin+unlinked);
   await response;
   await card.waitFor({state:'detached'});
   assert.deepEqual(errors,[]);
   assert.deepEqual(unexpected,[]);
   console.log(`${width}px: IEEE ↔ arXiv, both languages, six themes, empty state and zero horizontal overflow`);
   await context.close();
  }
 }finally{await browser.close();}
}

main().catch(error=>{console.error(error);process.exitCode=1;});
