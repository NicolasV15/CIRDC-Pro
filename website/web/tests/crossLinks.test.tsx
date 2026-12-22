// @vitest-environment jsdom
import {act} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import {afterEach,beforeEach,expect,test,vi} from 'vitest';
import CrossLinkedVersions from '../src/CrossLinkedVersions';
import {setLanguage} from '../src/i18n';

const preprint={target_kind:'arxiv',target_id:'2401.12345',target_paper_id:'41',target_title:'An amplifier preprint',
 relation_type:'published_as',verified:1,match_method:'l1_doi_exact',target_year:2024};
const publication={target_kind:'ieee',target_id:'12345678',target_title:'Amplifier measurements',
 relation_type:'preprint_of',verified:1,match_method:'l2_title_author_fingerprint',target_year:2025,target_publication:'Example Journal'};
const response=(links:unknown[],status=200)=>new Response(JSON.stringify({links}),{status});
let host:HTMLDivElement,root:Root;
const fetcher=vi.fn();

beforeEach(()=>{
 vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true);
 vi.stubGlobal('fetch',fetcher);
 fetcher.mockReset();
 setLanguage('zh',false);
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
});

afterEach(async()=>{
 await act(async()=>root.unmount());host.remove();vi.unstubAllGlobals();
});

test('renders the IEEE to arXiv route, with an external fallback for an unknown site ID',async()=>{
 fetcher.mockResolvedValue(response([preprint,{...preprint,target_id:'hep-th/9901001',target_paper_id:undefined,target_title:undefined}]));
 await act(async()=>root.render(<CrossLinkedVersions source="ieee" paperId="12345678"/>));
 expect(fetcher).toHaveBeenCalledExactlyOnceWith('/api/papers/12345678/cross-links',expect.objectContaining({method:'GET'}));
 expect(host.querySelector('h2')?.textContent).toBe('关联版本');
 expect(host.textContent).toContain('DOI 精确对齐');
 const links=[...host.querySelectorAll('a')];
 expect(links.map(link=>link.getAttribute('href'))).toEqual(['/arxiv/papers/41','https://arxiv.org/abs/hep-th/9901001']);
 expect(links[0].textContent).toContain('arXiv 预印本 2401.12345');
 const click=vi.fn((event:Event)=>event.preventDefault());
 links[0].addEventListener('click',click);
 links[0].click();
 expect(click).toHaveBeenCalledOnce();
 await act(async()=>setLanguage('en',false));
 expect(host.querySelector('h2')?.textContent).toBe('Cross-Linked Version');
 expect(links[0].textContent).toContain('arXiv preprint 2401.12345');
 expect(host.textContent).toContain('Exact DOI match');
 expect(fetcher).toHaveBeenCalledOnce();
});

test('renders the formal IEEE publication with title, year, venue and bilingual matching method',async()=>{
 fetcher.mockResolvedValue(response([publication]));
 await act(async()=>root.render(<CrossLinkedVersions source="arxiv" paperId="41"/>));
 expect(fetcher).toHaveBeenCalledExactlyOnceWith('/api/arxiv/papers/41/cross-links',expect.objectContaining({method:'GET'}));
 expect(host.querySelector('a')?.getAttribute('href')).toBe('/papers/12345678');
 expect(host.textContent).toContain('IEEE 正式发表版本');
 expect(host.textContent).toContain('Amplifier measurements');
 expect(host.textContent).toContain('Example Journal · 2025 · 标题与作者核验');
 await act(async()=>setLanguage('en',false));
 expect(host.textContent).toContain('IEEE published version');
 expect(host.textContent).toContain('Example Journal · 2025 · Verified by title and authors');
});

test.each([
 ['empty',[],200],
 ['unavailable',[],503],
 ['unverified or unrelated',[{...preprint,verified:0},{...preprint,relation_type:'cites'}],200],
] as const)('renders no section when links are %s',async(_label,links,status)=>{
 fetcher.mockResolvedValue(response([...links],status));
 await act(async()=>root.render(<CrossLinkedVersions source="ieee" paperId="12345678"/>));
 expect(host.childNodes).toHaveLength(0);
});

test('a stale version request cannot populate another paper',async()=>{
 let finish:(value:Response)=>void=()=>{};
 fetcher.mockReturnValueOnce(new Promise<Response>(resolve=>{finish=resolve;})).mockResolvedValueOnce(response([]));
 await act(async()=>root.render(<CrossLinkedVersions source="ieee" paperId="12345678"/>));
 const signal:AbortSignal=fetcher.mock.calls[0][1].signal;
 await act(async()=>root.render(<CrossLinkedVersions source="ieee" paperId="87654321"/>));
 expect(signal.aborted).toBe(true);
 await act(async()=>finish(response([preprint])));
 expect(host.childNodes).toHaveLength(0);
});
