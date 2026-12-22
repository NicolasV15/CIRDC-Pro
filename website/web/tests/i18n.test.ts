import assert from 'node:assert/strict';
import {test,beforeEach} from 'node:test';
import fs from 'node:fs';
import ts from 'typescript';
import {identifierFallbackMessages,type IdentifierFallback} from '../src/unifiedSearch.ts';
const memory=new Map<string,string>();
const events=new Map<string,(event:any)=>void>();
const storage={getItem:(key:string)=>memory.get(key)||null,setItem:(key:string,value:string)=>{memory.set(key,value)}};
Object.assign(globalThis,{localStorage:storage,document:{documentElement:{lang:''},title:''},window:{addEventListener:(key:string,callback:(event:any)=>void)=>events.set(key,callback)}});
const {t,setLanguage,locale,errorMessage,localizedText,stageLabel,auditLabel,keywordGroupLabel,contentTypeLabel,resolveLanguagePreference}=await import('../src/i18n.ts');
beforeEach(()=>{setLanguage('zh');});
test('browser language matching uses the first supported locale and honors explicit preferences',()=>{
 for(const [languages,expected] of [
  [['zh-CN'],'zh'],[['zh-TW'],'zh'],[['ZH_Hant_HK','en-US'],'zh'],
  [['en-US'],'en'],[['en-GB','zh-CN'],'en'],[['ja-JP','en-CA','zh-CN'],'en'],
  [['fr-FR','zh-Hans'],'zh'],[['ja-JP'],'zh'],[[],'zh']
 ] as const)assert.equal(resolveLanguagePreference(null,languages),expected);
 assert.equal(resolveLanguagePreference('zh',['en-US']),'zh');
 assert.equal(resolveLanguagePreference('en',['zh-CN']),'en');
 assert.equal(resolveLanguagePreference('invalid',['en-US']),'en');
});
test('system language changes apply only without a manual preference and clearing storage restores automatic selection',()=>{
 const original=Object.getOwnPropertyDescriptor(globalThis,'navigator');let languages=['en-US'];
 Object.defineProperty(globalThis,'navigator',{configurable:true,value:{get languages(){return languages},get language(){return languages[0]}}});
 try{
  events.get('storage')!({key:'cirdc.ui.language',newValue:null});assert.equal(locale(),'en-US');
  languages=['zh-TW'];events.get('languagechange')!({});assert.equal(locale(),'zh-CN');
  setLanguage('en');languages=['zh-CN'];events.get('languagechange')!({});assert.equal(locale(),'en-US');
  events.get('storage')!({key:'unrelated',newValue:'zh'});assert.equal(locale(),'en-US');
  events.get('storage')!({key:null,newValue:null});assert.equal(locale(),'zh-CN');
 }finally{if(original)Object.defineProperty(globalThis,'navigator',original);else Reflect.deleteProperty(globalThis,'navigator');}
});
test('switching localizes labels, document language and dates while persisting preference',()=>{
 assert.equal(t('关键词'),'关键词');setLanguage('en');assert.equal(t('关键词'),'Keywords');assert.equal(document.documentElement.lang,'en');assert.equal(document.title,'CIRDC Pro · Literature database');assert.equal(locale(),'en-US');assert.equal(memory.get('cirdc.ui.language'),'en');setLanguage('zh');assert.equal(t('Keywords'),'关键词');assert.equal(document.documentElement.lang,'zh-CN');
});
test('visible notices and errors can change language after they were created',()=>{
 setLanguage('en');const template=t('作业已提交：{id}');assert(t(template,{id:'job-123'}).includes('Job submitted: job-123'));const error=errorMessage({error:'invalid_credentials',message:'用户名或密码不正确。'});assert.equal(t(error),'The username or password is incorrect.');setLanguage('zh');assert(t(template,{id:'job-123'}).includes('作业已提交：job-123'));assert.equal(t(error),'用户名或密码不正确。');
});
test('provider labels, status categories and metadata labels use the selected language',()=>{
 setLanguage('en');assert.equal(localizedText({zh:'本地原文',en:'Local original'}),'Local original');assert.equal(stageLabel('enrich'),'Abstracts and keywords');assert.equal(auditLabel('account_create'),'Account created');assert.equal(contentTypeLabel('Journals'),'Journals');assert.equal(keywordGroupLabel('IEEE Keywords'),'IEEE keywords');assert.equal(t('访问受限 / 已暂停'),'Access restricted / paused');assert.equal(t('No data at source'),'No data at source');
});
test('storage events update open tabs and disabled browser storage still permits switching',()=>{
 events.get('storage')!({key:'cirdc.ui.language',newValue:'en'});assert.equal(t('摘要'),'Abstract');const original=storage.setItem;storage.setItem=()=>{throw Error('blocked')};try{setLanguage('zh');assert.equal(t('摘要'),'摘要')}finally{storage.setItem=original}
});
test('source content and technical identifiers are preserved',()=>{
 for(const lang of ['en','zh'] as const){setLanguage(lang);assert.equal(t('RF & AI / 5G+'),'RF & AI / 5G+');assert.equal(t('37089502274'),'37089502274');assert.equal(localizedText(undefined,'Unknown provider label'),'Unknown provider label');}
});
test('exact-identifier lookup and each fallback explanation are bilingual',()=>{
 const fallback:IdentifierFallback={kind:'doi',normalized:'10.1109/EXAMPLE.12345',
  reasons:['source_unselected','field_bypassed','filters_bypassed','ieee_doi_number_fallback'],
  bypassed_filters:['year_from'],bypassed_field:'body',matched_sources:['ieee'],unselected_sources:['ieee']};
 const reasons=()=>identifierFallbackMessages(fallback,t,()=> 'IEEE',()=>t('正文'));
 assert.deepEqual(reasons(),[
  '已直达未勾选来源 IEEE 的论文。',
  '本次检索已临时忽略筛选条件，左侧配置已保留。',
  '已忽略字段限制（正文），按精确标识查找。',
  '该 IEEE 论文库内 DOI 暂缺，已按文章号兜底匹配。',
 ]);
 assert.equal(t('{kind} 直达',{kind:'DOI'}),'DOI 直达');
 setLanguage('en');
 assert.deepEqual(reasons(),[
  'Found matches in unselected sources (IEEE).',
  'Bypassed the filters for this search. Your sidebar settings are preserved.',
  'Bypassed the field restriction (Full text) to match the exact identifier.',
  'The DOI for this IEEE paper is missing from the index. Matched by article number.',
 ]);
 assert.deepEqual(['DOI','论文编号','arXiv 编号','知网编号'].map(key=>t('{kind} 直达',{kind:t(key)})),
  ['DOI match','Paper number match','arXiv ID match','CNKI ID match']);
 assert.equal(t('清除筛选条件'),'Clear filters');
 assert.equal(t('库内 DOI 暂缺，已按文章号兜底匹配。'),'The DOI is missing from the index. Matched by article number.');
});
test('citations keep the approved Chinese paper wording and the English Citations title',()=>{
 assert.equal(t('被引论文'),'被引论文');assert.equal(t('更新被引论文'),'更新被引论文');
 setLanguage('en');assert.equal(t('被引论文'),'Citations');assert.equal(t('展开被引论文'),'Expand citations');assert.equal(t('更新被引论文'),'Update citations');
});
test('all Chinese UI literals are localized and all static translation calls have English values',()=>{
 setLanguage('en');const missing:string[]=[];let count=0;for(const file of ['AdditionalVenueTag.tsx','SelectionCopyToolbar.tsx','PaperSearchBar.tsx','BackToTop.tsx','CitationPanel.tsx','PaperCitations.tsx','PaperReferences.tsx','AbstractPreview.tsx','ScientificTitle.tsx','TitleFormula.tsx','ReaderLayoutControls.tsx','ThemeControl.tsx','PageSizeControl.tsx','PaperSelectionToolbar.tsx','BatchDownloadDialog.tsx','CitationDialog.tsx','main.tsx','AppHeader.tsx','AuthPages.tsx','ReaderPage.tsx','PaperSearchControls.tsx','CnkiNativeBadges.tsx','CnkiMetadataTable.tsx','CnkiTierAndTrackFilter.tsx','CnkiSchoolGuide.tsx','CnkiTrackBadges.tsx','CnkiFilters.tsx','CnkiPage.tsx','CnkiAdminDesk.tsx','PaperDetail.tsx','AdminPage.tsx','Overview.tsx','AgentAccessPage.tsx','SearchInsights.tsx','MetadataMaintenance.tsx','MaintenanceStatus.tsx','VenueTags.tsx','AuthorSearch.tsx','AuthorProfile.tsx','DocumentReader.tsx','DocumentImageViewer.tsx','PdfAcquisition.tsx','ResourceSettings.tsx','ResourceRequests.tsx','ArxivPage.tsx','ArxivResources.tsx','ArxivCategoryFilter.tsx','AccountPage.tsx','FavoritesPage.tsx','FavoriteArchiveDialog.tsx','FavoriteButton.tsx','GithubSupportDialog.tsx','GithubStarNudge.tsx']){const source=ts.createSourceFile(file,fs.readFileSync(new URL('../src/'+file,import.meta.url),'utf8'),ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
 function walk(node:ts.Node){if(ts.isJsxText(node)&&/[\u3400-\u9fff]/.test(node.text))missing.push(node.text);if(ts.isJsxAttribute(node)&&node.initializer&&ts.isStringLiteral(node.initializer)&&/[\u3400-\u9fff]/.test(node.initializer.text))missing.push(node.initializer.text);if(ts.isCallExpression(node)&&node.expression.getText(source)==='t'&&node.arguments[0]&&ts.isStringLiteral(node.arguments[0])){count++;const key=node.arguments[0].text;if(key.trim()!=='中文'&&/[\u3400-\u9fff]/.test(key)&&/[\u3400-\u9fff]/.test(t(key)))missing.push(key);}ts.forEachChild(node,walk)}walk(source);}assert(count>200);assert.deepEqual(missing,[]);
});

test('CNKI native export guidance and catalog labels are localized',()=>{
 setLanguage('en');
 const admin=fs.readFileSync(new URL('../src/CnkiAdminDesk.tsx',import.meta.url),'utf8');
 const guidance=admin.match(/t\('(推荐使用知网[^']+)'\)/)?.[1];
 assert.ok(guidance);
 assert.match(t(guidance),/CNKI Custom Export → Select All Fields/);
 assert.equal(t('CMFD 优秀硕士库'),"CMFD Master's Theses Collection");
 assert.equal(t('中国优秀硕士学位论文全文数据库'),"China Outstanding Master's Theses Full-text Database");
 setLanguage('zh');
 assert.equal(t(guidance),guidance);
 assert.equal(t('优秀论文'),'优秀论文');
});

test('reverse lookup and errorMessage cover translations added via late Object.assign blocks',()=>{
 setLanguage('zh');
 assert.equal(errorMessage({message:'That username is already taken.'}),'该用户名已被使用。');
 assert.equal(t('Sign in to CIRDC Pro'),'登录 CIRDC Pro');
 assert.equal(t('Search sources'),'检索来源');
 assert.equal(t('Image copied'),'已复制图片');
});

test('the GitHub star entry name always contains its visible word in both languages',async()=>{
 const {starButtonText}=await import('../src/githubSupport.ts');
 for(const lang of ['zh','en'] as const){
  setLanguage(lang);
  for(const stars of [null,1234]){const {text,label}=starButtonText(t,false,stars);assert.equal(text,'Star');assert(label.startsWith('Star'),label);if(stars)assert(label.includes('1234'));}
  const supported=starButtonText(t,true,99);
  assert.equal(supported.text,lang==='zh'?'已支持':'Supported');assert(supported.label.startsWith(supported.text),supported.label);
  if(lang==='en')assert.doesNotMatch(supported.label+starButtonText(t,false,5).label,/[\u3400-\u9fff]/);
 }
});
