// @vitest-environment jsdom
import {act} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import {afterEach,beforeEach,expect,test,vi} from 'vitest';
import {setLanguage} from '../src/i18n';
import ReaderPage from '../src/ReaderPage';
import type {IdentifierFallback} from '../src/unifiedSearch';

const doi='10.1109/EXAMPLE.12345';
const paper={source:'ieee',number:'12345',title:'Paper found by identifier',authors:'Example Author',
 year:2022,excerpt:{field:'abstract',text:'An abstract for the matched paper.',highlights:[]}};
const fallback:IdentifierFallback={kind:'doi',normalized:doi,reasons:['source_unselected','field_bypassed','filters_bypassed'],
 bypassed_field:'categories',bypassed_filters:['year_from'],matched_sources:['ieee'],unselected_sources:['ieee']};
const result={items:[paper],query:{doi},next_cursor:null,total:1,total_exact:true,sources:{ieee:{status:'ok',total:1}}};
let host:HTMLDivElement,root:Root;
let search:(params:URLSearchParams)=>unknown;
const requests:URLSearchParams[]=[];
const frames=new Map<number,FrameRequestCallback>();
let frameId=0;

beforeEach(()=>{
 requests.length=0;frames.clear();
 setLanguage('zh',false);
 vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true);
 vi.stubGlobal('matchMedia',()=>({matches:true,addEventListener:vi.fn(),removeEventListener:vi.fn()}));
 vi.stubGlobal('requestAnimationFrame',(callback:FrameRequestCallback)=>{frames.set(++frameId,callback);return frameId;});
 vi.stubGlobal('cancelAnimationFrame',(id:number)=>frames.delete(id));
 vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
  const url=new URL(path,window.location.origin);
  if(url.pathname==='/api/search/unified'){
   requests.push(url.searchParams);
   return Response.json(search(url.searchParams));
  }
  if(url.pathname==='/api/authors'||url.pathname==='/api/venues')return Response.json({items:[],next_cursor:null});
  if(url.pathname==='/api/overview'||url.pathname==='/api/arxiv/overview')return Response.json({});
  throw Error('Unexpected request: '+path);
 }));
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
});

afterEach(async()=>{
 await act(async()=>root.unmount());host.remove();vi.unstubAllGlobals();
});

async function render(params:Record<string,string>){
 history.replaceState({},'','/?'+new URLSearchParams(params));
 await act(async()=>root.render(<ReaderPage/>));
}

test('the fallback preserves applied controls and skips counting until the user clears conflicts',async()=>{
 const q='https://doi.org/'+doi;
 search=params=>params.get('field')==='categories'?{...result,identifier_fallback:fallback}:result;
 await render({q,sources:'arxiv',field:'categories',year_from:'2023'});
 const banner=host.querySelector('.identifier-fallback-banner')!;
 expect(banner.querySelector('[role=status] code')?.textContent).toBe(doi);
 expect(banner.querySelector('svg')?.getAttribute('aria-hidden')).toBe('true');
 expect(host.querySelector('.result-toolbar')?.nextElementSibling).toBe(banner);
 expect(host.querySelector('.result-total')?.textContent).toBe('共 1 条');
 expect(frames.size).toBe(0);
 expect(requests.map(params=>params.get('totals'))).toEqual(['defer']);
 expect(new URLSearchParams(location.search).get('sources')).toBe('arxiv');
 expect(host.querySelector<HTMLSelectElement>('select[aria-label="起始年份"]')?.value).toBe('2023');
 expect([...host.querySelectorAll<HTMLInputElement>('.search-sources input')].map(input=>input.checked)).toEqual([false,true]);
 const clear=banner.querySelector<HTMLButtonElement>('button[type=button]')!;
 expect(clear.textContent).toBe('清除筛选条件');
 await act(async()=>clear.click());
 expect(requests[1].get('q')).toBe(q);
 expect(requests[1].get('field')).toBe('all');
 expect(requests[1].get('sources')).toBe('ieee,arxiv');
 expect(requests[1].has('year_from')).toBe(false);
 expect(host.querySelector('.identifier-fallback-banner')).toBeNull();
});

test('a full-text identifier result without passages shows its metadata excerpt',async()=>{
 search=()=>({...result,identifier_fallback:{...fallback,reasons:['field_bypassed'],
  bypassed_field:'body',bypassed_filters:[],unselected_sources:[]}});
 await render({q:doi,sources:'ieee',field:'body'});
 expect(host.querySelector('.match-excerpt')?.textContent).toContain(paper.excerpt.text);
 expect(host.querySelector('.passage-hits')).toBeNull();
});

test('a DOI-to-article-number match has a search insight and no author panel',async()=>{
 search=()=>({...result,query:{doi,match_reason:'ieee_doi_number_fallback',fallback_number:paper.number}});
 await render({q:doi,sources:'ieee',field:'authors'});
 expect(host.querySelector('.author-matches')).toBeNull();
 expect(host.querySelector('.identifier-fallback-banner')).toBeNull();
 expect(host.querySelector('.search-insights')?.textContent).toContain('库内 DOI 暂缺，已按文章号兜底匹配。');
});

test.each(['37089502274','Example Author'])('preserves author search for %s',async q=>{
 search=()=>({...result,items:[],query:{}});
 await render({q,sources:'ieee',field:'authors'});
 expect(host.querySelector('.author-matches')).not.toBeNull();
});
