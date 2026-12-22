import {test} from 'node:test';
import assert from 'node:assert/strict';
import {blankFilters,clearIdentifierFallbackFilters,effectiveSort,fieldOnlySource,fieldsFor,filtersFromSearch,identifierFallbackMessages,mergeSourceState,paperKey,parseIdentifierFallback,parsePaperKey,requestParams,searchHref,selectedSources,toggleSource,unavailableSources,type IdentifierFallback} from '../src/unifiedSearch.ts';

const exactDoi={
 kind:'doi',
 normalized:'10.1109/EXAMPLE.12345',
 reasons:['source_unselected','field_bypassed','filters_bypassed','ieee_doi_number_fallback'],
 bypassed_filters:['year_from','category'],
 bypassed_field:'categories',
 matched_sources:['ieee'],
 unselected_sources:['ieee'],
 match_reason:null,
} satisfies IdentifierFallback;

test('optional exact-identifier metadata can be read from the API or a saved search',()=>{
 assert.equal(parseIdentifierFallback(undefined),undefined);
 const payload=JSON.parse(JSON.stringify({identifier_fallback:exactDoi}));
 assert.deepEqual(parseIdentifierFallback(payload.identifier_fallback),exactDoi);
 const {match_reason,...withoutMatchReason}=exactDoi;
 assert.deepEqual(parseIdentifierFallback(withoutMatchReason),withoutMatchReason);
 for(const invalid of [null,{...exactDoi,kind:'url'},{...exactDoi,normalized:12},
  {...exactDoi,matched_sources:['unknown']},{...exactDoi,bypassed_filters:'year_from'}]){
  assert.throws(()=>parseIdentifierFallback(invalid),/invalid_identifier_fallback/);
 }
});

test('each fallback reason contributes a short message with its source or field label',()=>{
 const translate=(key:string,values:Record<string,string>={})=>key.replace(/\{(\w+)\}/g,(_,name)=>values[name]);
 const summary=(fallback:IdentifierFallback)=>identifierFallbackMessages(fallback,translate,()=> 'IEEE',()=> '学科分类');
 assert.deepEqual(summary(exactDoi),[
  '已直达未勾选来源 IEEE 的论文。',
  '本次检索已临时忽略筛选条件，左侧配置已保留。',
  '已忽略字段限制（学科分类），按精确标识查找。',
  '该 IEEE 论文库内 DOI 暂缺，已按文章号兜底匹配。',
 ]);
 const scoped:IdentifierFallback={...exactDoi,reasons:[],unselected_sources:[],bypassed_filters:[],bypassed_field:null};
 assert.deepEqual(summary(scoped),[]);
 assert.deepEqual(summary({...scoped,match_reason:'ieee_doi_number_fallback'}),[
  '该 IEEE 论文库内 DOI 暂缺，已按文章号兜底匹配。',
 ]);
});

test('clearing exact-lookup conflicts keeps the input and merges the matched sources',()=>{
 const f={...blankFilters('25'),sources:'arxiv',field:'categories',q:'https://doi.org/10.1109/EXAMPLE.12345',
  year_from:'2024',kind:'Journals',venue_tags:'jssc',category:'eess.SP',advisor:'王老师',
  sort:'year',view:'top',k:'20',terms:'exact'};
 const snapshot={...f};
 const cleared=clearIdentifierFallbackFilters(f,exactDoi);
 assert.deepEqual(cleared,{...blankFilters('25'),q:f.q,sources:'ieee,arxiv',sort:'year',view:'top',k:'20',terms:'exact'});
 assert.deepEqual(f,snapshot);
 const params=requestParams(cleared,()=>[]);
 assert.equal(params.get('q'),f.q);
 assert.equal(params.get('field'),'all');
 assert.equal(params.has('year_from'),false);
 assert.equal(params.has('category'),false);
 assert.equal(clearIdentifierFallbackFilters(f,{...exactDoi,unselected_sources:[]}).sources,'arxiv');
 assert.equal(clearIdentifierFallbackFilters({...f,sources:'cnki',sort:'cited'},exactDoi).sort,'');
});

test('both sources are checked by default and one always stays checked',()=>{
 assert.deepEqual(selectedSources(''),['ieee','arxiv']);
 assert.deepEqual(selectedSources('arxiv,ieee'),['ieee','arxiv']);
 assert.deepEqual(selectedSources('bogus'),['ieee','arxiv']);
 assert.equal(toggleSource('ieee,arxiv','ieee',false),'arxiv');
 assert.equal(toggleSource('arxiv','arxiv',false),'arxiv');
 assert.equal(toggleSource('arxiv','ieee',true),'ieee,arxiv');
});

test('fields follow the checked sources and single-source fields are named',()=>{
 assert.deepEqual(fieldsFor(['ieee','arxiv']),['all','title','authors','keywords','abstract','body','categories']);
 assert.deepEqual(fieldsFor(['ieee']),['all','title','authors','keywords','abstract','body']);
 assert.deepEqual(fieldsFor(['arxiv']),['all','title','authors','abstract','categories']);
 assert.equal(fieldOnlySource('keywords',['ieee','arxiv']),'ieee');
 assert.equal(fieldOnlySource('categories',['ieee','arxiv']),'arxiv');
 assert.equal(fieldOnlySource('keywords',['ieee']),null);
 assert.equal(fieldOnlySource('title',['ieee','arxiv']),null);
});

test('the URL keeps only conditions of checked sources and maps the retired arXiv mode',()=>{
 const legacy=filtersFromSearch('?source=arxiv&q=adc&field=keywords','25');
 assert.equal(legacy.sources,'arxiv');assert.equal(legacy.field,'all');assert.equal(legacy.q,'adc');
 const f={...blankFilters('25'),sources:'arxiv',q:'adc',category:'eess.SP',venue_tags:'jssc',kind:'Journals',year_from:'2024'};
 assert.equal(searchHref(f),'/?sources=arxiv&q=adc&field=all&limit=25&year_from=2024&category=eess.SP');
 const both=requestParams({...f,sources:'ieee,arxiv'},tags=>tags?['4','81']:[]);
 assert.equal(both.get('venue_any'),'4,81');assert.equal(both.get('kind'),'Journals');assert.equal(both.get('category'),'eess.SP');assert.equal(both.has('venue_tags'),false);
 assert.equal(requestParams({...f,sources:'ieee'},()=>['4']).has('category'),false);
});

test('without a query the order is newest first unless chosen',()=>{
 assert.equal(effectiveSort({q:'',sort:''}),'year');
 assert.equal(effectiveSort({q:'adc',sort:''}),'relevance');
 assert.equal(effectiveSort({q:'adc',sort:'year'}),'year');
});

test('row keys keep equal numeric ids from different sources apart',()=>{
 assert.notEqual(paperKey('ieee','12'),paperKey('arxiv','12'));
 assert.deepEqual(parsePaperKey(paperKey('arxiv','12')),{source:'arxiv',id:'12'});
 assert.deepEqual(parsePaperKey('10234567'),{id:'10234567'});
 assert.deepEqual(unavailableSources({ieee:{status:'ok',total:3},arxiv:{status:'error',total:null}}),['arxiv']);
 assert.deepEqual(unavailableSources({ieee:{status:'ok',total:3},arxiv:{status:'skipped_field',total:null}}),[]);
});

test('configured CNKI joins defaults, legacy links and source-specific filters',()=>{
 const available=['ieee','arxiv','cnki'] as const;
 const initial=blankFilters('25',[...available]);
 assert.equal(initial.sources,'ieee,arxiv,cnki');
 const legacy=filtersFromSearch('?source=cnki&advisor=王老师&institution=示例大学','25',[...available]);
 assert.equal(legacy.sources,'cnki');
 assert.deepEqual(fieldsFor(['cnki']),['all','title','authors','keywords','abstract','body','advisor','institution','major','clc']);
 const params=requestParams({...legacy,has_fulltext:'1',degree:'doctoral',category:'cs.AR',venue:'4'},()=>[]);
 assert.equal(params.get('advisor'),'王老师');assert.equal(params.get('has_fulltext'),'1');
 assert.equal(params.has('category'),false);assert.equal(params.has('venue'),false);
 const hidden=filtersFromSearch('?sources=cnki&degree=doctoral','25',['ieee','arxiv']);
 assert.equal(hidden.sources,'ieee,arxiv');assert.equal(requestParams(hidden,()=>[]).has('degree'),false);
 assert.deepEqual(parsePaperKey('cnki:12'),{source:'cnki',id:'12'});
 assert.notEqual(paperKey('cnki',12),paperKey('ieee',12));
 assert.equal(fieldOnlySource('keywords',['ieee','arxiv','cnki']),null);
 assert.equal(fieldOnlySource('body',['ieee','arxiv','cnki']),null);
 assert.equal(fieldOnlySource('body',['arxiv','cnki']),'cnki');
});

test('CNKI native filters travel together and metric sorts require a single CNKI source in the UI',()=>{
 const sources= ['ieee','arxiv','cnki'] as const;
 const url='?sources=cnki&sort=cited&cnki_flag=excellent,hot&fund_filter=nsfc&special_topic=微电子学';
 const filters=filtersFromSearch(url,'25',[...sources]);
 const params=requestParams(filters,()=>[]);
 assert.equal(params.get('sort'),'cited');
 assert.equal(params.get('cnki_flag'),'excellent,hot');
 assert.equal(params.get('fund_filter'),'nsfc');
 assert.equal(params.get('special_topic'),'微电子学');
 const mixed=filtersFromSearch(url.replace('sources=cnki','sources=ieee,cnki'),'25',[...sources]);
 assert.equal(mixed.sort,'');
 assert.equal(requestParams(mixed,()=>[]).get('sort'),'year');
 const ieee=requestParams({...filters,sources:'ieee',sort:''},()=>[]);
 for(const key of ['cnki_flag','fund_filter','special_topic'])assert.equal(ieee.has(key),false);
});

test('CNKI taxonomy survives link restoration and stays scoped to checked CNKI',()=>{
 const available=['ieee','arxiv','cnki'] as const;
 const filters=filtersFromSearch('?sources=cnki&inst_tiers=me_9%2Cproj_985&inst_any=gqhau%2C东南大学&ic_tracks=rf_mmwave','25',[...available]);
 const params=requestParams(filters,()=>[]);
 assert.equal(params.get('inst_tiers'),'me_9,proj_985');
 assert.equal(params.get('inst_any'),'gqhau,东南大学');
 assert.equal(params.get('ic_tracks'),'rf_mmwave');
 assert.deepEqual(filtersFromSearch(searchHref(filters).slice(1),'25',[...available]),filters);
 const hidden=requestParams({...filters,sources:'ieee,arxiv'},()=>[]);
 for(const key of ['inst_tiers','inst_any','ic_tracks'])assert.equal(hidden.has(key),false);
});

test('unavailableSources detects both legacy error status and temporary_error lifecycle state',()=>{
 assert.deepEqual(
  unavailableSources({
   ieee:{status:'ok',state:'ok',total:3},
   arxiv:{status:'ok',state:'temporary_error',total:null,retryable:true},
   cnki:{status:'error',state:'temporary_error',total:null,retryable:true},
  }),
  ['arxiv','cnki'],
 );
 assert.deepEqual(
  unavailableSources({
   ieee:{status:'ok',state:'exhausted',total:3,exhausted:true},
   arxiv:{status:'unconfigured',state:'unconfigured',total:null},
   cnki:{status:'skipped_field',state:'skipped_field',total:null},
  }),
  [],
 );
});

test('mergeSourceState preserves failures, mid-pagination recovery, and downstream partial across pages',()=>{
 // Page 1: CNKI temporarily fails while IEEE succeeds.
 const page1=mergeSourceState(undefined,{
  sources:{
   ieee:{status:'ok',state:'ok',total:null,total_exact:false,exhausted:false,partial:false,retryable:false},
   cnki:{status:'error',state:'temporary_error',total:null,total_exact:false,exhausted:false,partial:false,retryable:true,error:'search_busy'},
  },
  notes:[],
  partial:true,
 },false);
 assert.deepEqual(page1.unavailable,['cnki']);
 assert.deepEqual(page1.recovered,[]);
 assert.deepEqual(page1.partialSources,[]);
 assert.equal(page1.partial,true);

 // Page 2 (still failing): keeps CNKI unavailable without losing warning.
 const page2StillFailed=mergeSourceState(page1,{
  sources:{
   ieee:{status:'ok',state:'exhausted',total:null,total_exact:false,exhausted:true,partial:false,retryable:false},
   cnki:{status:'error',state:'temporary_error',total:null,total_exact:false,exhausted:false,partial:false,retryable:true,error:'search_busy'},
  },
  notes:[],
  partial:true,
 },true);
 assert.deepEqual(page2StillFailed.unavailable,['cnki']);
 assert.deepEqual(page2StillFailed.recovered,[]);
 assert.equal(page2StillFailed.partial,true);

 // Page 2 (missing CNKI entry in payload): never silently drops prior failure.
 const page2Omitted=mergeSourceState(page1,{
  sources:{ieee:{status:'ok',state:'exhausted',total:null}},
  notes:[],
  partial:false,
 },true);
 assert.deepEqual(page2Omitted.unavailable,['cnki']);
 assert.equal(page2Omitted.partial,true);

 // Page 2 (CNKI recovers mid-pagination): clears unavailable and surfaces recovery notice.
 const page2Recovered=mergeSourceState(page1,{
  sources:{
   ieee:{status:'ok',state:'exhausted',total:null,exhausted:true,partial:false},
   cnki:{status:'ok',state:'ok',total:null,exhausted:false,partial:false,recovered:true},
  },
  notes:[{source:'cnki',code:'source_recovered_mid_pagination'}],
  partial:false,
 },true);
 assert.deepEqual(page2Recovered.unavailable,[]);
 assert.deepEqual(page2Recovered.recovered,['cnki']);
 assert.equal(page2Recovered.partial,false);
 assert.equal(page2Recovered.notes.some(n=>n.source==='cnki'&&n.code==='source_recovered_mid_pagination'),true);

 // Page 3 (normal continuation after recovery): retains mid-pagination recovery banner.
 const page3AfterRecovery=mergeSourceState(page2Recovered,{
  sources:{
   ieee:{status:'ok',state:'exhausted',total:null,exhausted:true,partial:false},
   cnki:{status:'ok',state:'exhausted',total:null,exhausted:true,partial:false},
  },
  notes:[],
  partial:false,
 },true);
 assert.deepEqual(page3AfterRecovery.unavailable,[]);
 assert.deepEqual(page3AfterRecovery.recovered,['cnki']);
 assert.equal(page3AfterRecovery.sources.cnki?.recovered,true);
 assert.equal(page3AfterRecovery.notes.some(n=>n.source==='cnki'&&n.code==='source_recovered_mid_pagination'),true);

 // Downstream partial coverage propagates and persists across pages.
 const partialPage1=mergeSourceState(undefined,{
  sources:{
   ieee:{status:'ok',state:'ok',total:10,total_exact:true,partial:true},
   arxiv:{status:'ok',state:'ok',total:4,total_exact:true,partial:false},
  },
  notes:[{source:'ieee',code:'source_partial'}],
  partial:true,
 },false);
 assert.deepEqual(partialPage1.unavailable,[]);
 assert.deepEqual(partialPage1.partialSources,['ieee']);
 assert.equal(partialPage1.partial,true);

 const partialPage2=mergeSourceState(partialPage1,{
  sources:{
   ieee:{status:'ok',state:'exhausted',total:null,partial:false},
   arxiv:{status:'ok',state:'exhausted',total:null,partial:false},
  },
  notes:[],
  partial:false,
 },true);
 assert.deepEqual(partialPage2.partialSources,['ieee']);
 assert.equal(partialPage2.partial,true);
 assert.equal(partialPage2.notes.some(n=>n.source==='ieee'&&n.code==='source_partial'),true);

 // Fresh search (append=false) resets prior failure, recovery, and partial state.
 const fresh=mergeSourceState(page3AfterRecovery,{
  sources:{
   ieee:{status:'ok',state:'ok',total:3,total_exact:true,partial:false},
   cnki:{status:'ok',state:'ok',total:2,total_exact:true,partial:false},
  },
  notes:[],
  partial:false,
 },false);
 assert.deepEqual(fresh.unavailable,[]);
 assert.deepEqual(fresh.recovered,[]);
 assert.deepEqual(fresh.partialSources,[]);
 assert.equal(fresh.partial,false);
});
