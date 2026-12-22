import test from 'node:test';
import assert from 'node:assert/strict';
import {cnkiAdvisorHref,cnkiAdvisorParameters,cnkiDocumentResponse,cnkiSearchParameters,type CnkiSearchFilters} from '../src/cnkiCitations.ts';
import {referenceLink,restoreExplicitReferenceCitations,type PaperReference} from '../src/paperReferenceData.ts';

const reference=(extra:Partial<PaperReference>):PaperReference=>({order:1,label:'1',source_id:null,text:'Citation',title:null,target_number:null,doi:null,target_kind:'scholar',target_url:null,...extra});
const filters:CnkiSearchFilters={q:'低温 CMOS',field:'all',sort:'relevance',view:'',k:'',terms:'',limit:'50',degree:'',institution:'大学 A & B',advisor:'张老师 + 李',has_fulltext:'1',major:'',clc:'',year_from:'2020',year_to:'2026'};

test('CNKI and arXiv numeric targets retain their own library even with target_number',()=>{
 for(const [prefix,kind] of [['cnki','cnki'],['arxiv','arxiv']] as const){
  const target_url='/'+prefix+'/papers/9007199254740995';
  assert.deepEqual(referenceLink(reference({target_kind:prefix+'_paper',target_number:'9007199254740995',target_url})),{href:target_url,kind});
 }
 assert.deepEqual(referenceLink(reference({target_kind:'ieee_paper',target_number:'9007199254740995'})),{href:'/papers/9007199254740995',kind:'paper'});
 assert.deepEqual(referenceLink(reference({target_url:'https://scholar.google.com/scholar?q=example'})),{href:'https://scholar.google.com/scholar?q=example',kind:'scholar'});
});

test('cross-library targets reject external, encoded, query, fragment and traversal variants',()=>{
 for(const target_url of ['//evil.invalid/cnki/papers/1','https://evil.invalid/cnki/papers/1','/cnki/papers/1?next=evil','/cnki/papers/1#x','/cnki/papers/../1','/cnki/papers/%31','/cnki/papers/1/','/cnki/papers/1\n','/arxiv/papers/abc','/arxiv/papers/1/../../admin','javascript:alert(1)']){
  assert.equal(referenceLink(reference({target_url})),undefined,target_url);
 }
 // A malformed CNKI/arXiv target must never be relabeled as an IEEE paper.
 for(const target_kind of ['cnki_paper','arxiv_paper'])assert.equal(referenceLink(reference({target_kind,target_number:'123',target_url:'//evil.invalid'})),undefined);
});

test('advisor navigation encodes both institution and exact name and clears unrelated restrictions',()=>{
 const url=new URL(cnkiAdvisorHref(filters.institution,filters.advisor),'https://example.invalid');
 assert.equal(url.pathname,'/');
 assert.deepEqual(Object.fromEntries(url.searchParams),{source:'cnki',institution:filters.institution,advisor:filters.advisor});
});

test('search, totals and pagination parameters preserve advisor/fulltext filters',()=>{
 const p=cnkiSearchParameters(filters);
 assert.equal(p.get('advisor'),filters.advisor);assert.equal(p.get('has_fulltext'),'1');
 assert.equal(p.get('institution'),filters.institution);assert.equal(p.get('year_from'),'2020');
 assert.equal(p.has('degree'),false);assert.equal(p.has('major'),false);
 for(const extra of [{totals:'only'},{totals:'defer',cursor:'next-page'}]){
  const next=cnkiSearchParameters(filters);for(const [key,value] of Object.entries(extra))next.set(key,value!);
  assert.equal(next.get('advisor'),filters.advisor);assert.equal(next.get('has_fulltext'),'1');
 }
 assert.equal(cnkiSearchParameters({...filters,advisor:'',has_fulltext:''}).has('has_fulltext'),false);
});

test('advisor aggregation uses only its declared scope rather than unrelated search restrictions',()=>{
 assert.deepEqual(Object.fromEntries(cnkiAdvisorParameters({...filters,degree:'doctoral'})),{limit:'30',institution:filters.institution,q:filters.advisor,degree:'doctoral'});
 assert.deepEqual(Object.fromEntries(cnkiAdvisorParameters({institution:'',advisor:'',degree:''})),{limit:'30'});
});

test('CNKI PDF source compatibility preserves immutable descriptor and native source names',()=>{
 const input={state:'ready',document:{source:'pdf_parse',version:'fixed-hash',body_url:'/api/cnki/papers/1/body?version=fixed-hash',toc:[{id:'intro',level:1,title:'介绍'}]}};
 const result=cnkiDocumentResponse(input);
 assert.equal(result.document.source,'cnki_pdf_parse');assert.equal(input.document.source,'pdf_parse');
 assert.equal(result.document.version,input.document.version);assert.equal(result.document.body_url,input.document.body_url);assert.equal(result.document.toc,input.document.toc);
 for(const source of ['cnki_caj_parse','cnki_pdf_parse','ieee_html','arxiv_html']){const value={document:{source}};assert.equal(cnkiDocumentResponse(value),value);}
 assert.deepEqual(cnkiDocumentResponse({state:'missing',document:null}),{state:'missing',document:null});
});

test('parsed citation markers preserve explicit orders and keyboard access without inferring plain numbers',()=>{
 function node(marker:string,tagName='A'){
  const attrs=new Map<string,string>([['target','_blank']]);const classes=new Set(['document-reference-link']);
  return {dataset:{citationOrder:marker},tagName,tabIndex:-1,attrs,classes,classList:{add:(value:string)=>classes.add(value),remove:(value:string)=>classes.delete(value)},setAttribute:(key:string,value:string)=>attrs.set(key,value),removeAttribute:(key:string)=>attrs.delete(key)};
 }
 const anchor=node('301'),span=node('7','SPAN'),invalid=['0','-1','1.5','9007199254740995','', '1e2','7x'].map(value=>node(value));
 const container={querySelectorAll:(selector:string)=>{assert.equal(selector,'[data-citation-order]');return [anchor,span,...invalid];}};
 restoreExplicitReferenceCitations(container as unknown as HTMLElement,'paper-references-1',order=>'Reference '+order);
 assert.equal(anchor.dataset.citationOrder,'301');assert.equal(anchor.attrs.get('href'),'#paper-references-1');assert.equal(anchor.attrs.get('aria-label'),'Reference 301');assert.equal(anchor.attrs.has('target'),false);
 assert(anchor.classes.has('document-citation-link'));assert(!anchor.classes.has('document-reference-link'));
 assert.equal(span.attrs.get('role'),'button');assert.equal(span.tabIndex,0);
 for(const item of invalid)assert(!item.classes.has('document-citation-link'));
 // Relabeling on language change must not erase or renumber the original markers.
 restoreExplicitReferenceCitations(container as unknown as HTMLElement,'paper-references-1',order=>'参考文献 '+order);
 assert.equal(anchor.attrs.get('aria-label'),'参考文献 301');assert.equal(span.dataset.citationOrder,'7');
});

test('CNKI filters serialize native indicator, fund and topic selections',()=>{
 const params=cnkiSearchParameters({...filters,sort:'downloads',cnki_flag:'excellent,hot',fund_filter:'nsfc',special_topic:'射频'});
 assert.equal(params.get('sort'),'downloads');
 assert.equal(params.get('cnki_flag'),'excellent,hot');
 assert.equal(params.get('fund_filter'),'nsfc');
 assert.equal(params.get('special_topic'),'射频');
});
