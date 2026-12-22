// @vitest-environment jsdom
import {act} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import {afterEach,beforeEach,expect,test,vi} from 'vitest';
import {setLanguage} from '../src/i18n';
import AbstractPreview from '../src/AbstractPreview';
import {DocumentReader} from '../src/DocumentReader';

let host:HTMLDivElement,root:Root;
const restores:Array<()=>void>=[];

function define(target:object,key:string,descriptor:PropertyDescriptor){
 const previous=Object.getOwnPropertyDescriptor(target,key);
 Object.defineProperty(target,key,{configurable:true,...descriptor});
 restores.push(()=>{if(previous)Object.defineProperty(target,key,previous);else delete (target as any)[key];});
}

function makeRect(x:number,y:number,width:number,height:number):DOMRect{
 return {x,y,width,height,top:y,left:x,right:x+width,bottom:y+height,toJSON:()=>({})} as DOMRect;
}

class FakeResizeObserver{
 static instances:FakeResizeObserver[]=[];
 callback:ResizeObserverCallback;
 targets=new Set<Element>();
 disconnected=false;
 constructor(callback:ResizeObserverCallback){this.callback=callback;FakeResizeObserver.instances.push(this);}
 observe(target:Element){this.targets.add(target);}
 unobserve(target:Element){this.targets.delete(target);}
 disconnect(){this.disconnected=true;this.targets.clear();}
 trigger(){if(!this.disconnected)this.callback([],this as unknown as ResizeObserver);}
}

class FakeMutationObserver{
 static instances:FakeMutationObserver[]=[];
 callback:MutationCallback;
 targets=new Set<Node>();
 disconnected=false;
 constructor(callback:MutationCallback){this.callback=callback;FakeMutationObserver.instances.push(this);}
 observe(target:Node){this.targets.add(target);}
 disconnect(){this.disconnected=true;this.targets.clear();}
 takeRecords(){return [];}
 trigger(){if(!this.disconnected)this.callback([],this as unknown as MutationObserver);}
}

class FakeIntersectionObserver{
 static instances:FakeIntersectionObserver[]=[];
 callback:IntersectionObserverCallback;
 options?:IntersectionObserverInit;
 targets=new Set<Element>();
 disconnected=false;
 constructor(callback:IntersectionObserverCallback,options?:IntersectionObserverInit){
  this.callback=callback;this.options=options;FakeIntersectionObserver.instances.push(this);
 }
 observe(target:Element){this.targets.add(target);}
 unobserve(target:Element){this.targets.delete(target);}
 disconnect(){this.disconnected=true;this.targets.clear();}
 takeRecords(){return [];}
 trigger(isIntersecting:boolean){
  if(this.disconnected)return;
  const entries=Array.from(this.targets,target=>({isIntersecting,target} as IntersectionObserverEntry));
  this.callback(entries,this as unknown as IntersectionObserver);
 }
}

let nextFrameId=1;
let pendingFrames=new Map<number,FrameRequestCallback>();
let cancelledFrames:number[]=[];

function flushFrames(limit=1){
 for(let i=0;i<limit;i++){
  const batch=Array.from(pendingFrames.entries());
  if(!batch.length)break;
  pendingFrames.clear();
  for(const [,cb] of batch)cb(performance.now());
 }
}

beforeEach(()=>{
 setLanguage('zh',false);localStorage.clear();
 FakeResizeObserver.instances=[];FakeMutationObserver.instances=[];FakeIntersectionObserver.instances=[];
 nextFrameId=1;pendingFrames=new Map();cancelledFrames=[];
 vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT',true);
 vi.stubGlobal('matchMedia',()=>({matches:true,addEventListener:vi.fn(),removeEventListener:vi.fn()}));
 vi.stubGlobal('ResizeObserver',FakeResizeObserver);
 vi.stubGlobal('MutationObserver',FakeMutationObserver);
 vi.stubGlobal('IntersectionObserver',undefined);
 vi.stubGlobal('requestAnimationFrame',(cb:FrameRequestCallback)=>{const id=nextFrameId++;pendingFrames.set(id,cb);return id;});
 vi.stubGlobal('cancelAnimationFrame',(id:number)=>{cancelledFrames.push(id);pendingFrames.delete(id);});
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
});

afterEach(async()=>{
 await act(async()=>root.unmount());host.remove();
 while(restores.length)restores.pop()!();
 vi.unstubAllGlobals();vi.restoreAllMocks();
});

function installAbstractLayoutMock({width=600,lineHeight=24,charsPerLine=60}:{width?:number;lineHeight?:number;charsPerLine?:number}){
 let currentWidth=width;
 let measureProbes=0;
 let fitCount=0;
 const origGetComputedStyle=window.getComputedStyle;
 vi.spyOn(window,'getComputedStyle').mockImplementation((el:Element,pseudo?:string|null)=>{
  const style=origGetComputedStyle.call(window,el,pseudo);
  if(el.classList.contains('abstract-measure')){
   return new Proxy(style,{get(target,prop){return prop==='lineHeight'?lineHeight+'px':Reflect.get(target,prop);}});
  }
  return style;
 });
 define(HTMLElement.prototype,'getBoundingClientRect',{
  value:function(this:HTMLElement){
   if(this.classList.contains('abstract-preview'))return makeRect(0,0,currentWidth,lineHeight*2);
   if(this.classList.contains('abstract-measure')&&!this.classList.contains('abstract-source')){
    const hasTail=!!this.querySelector('.abstract-tail');
    if(!hasTail)fitCount++;
    else measureProbes++;
    const textLen=(this.textContent||'').length;
    const lines=Math.max(1,Math.ceil(textLen/charsPerLine));
    return makeRect(0,0,currentWidth,lines*lineHeight);
   }
   return makeRect(0,0,0,0);
  }
 });
 return {
  setWidth(next:number){currentWidth=next;},
  get measureProbes(){return measureProbes;},
  get fitCount(){return fitCount;},
  resetCounts(){measureProbes=0;fitCount=0;},
 };
}

test('AbstractPreview defers measurement via IntersectionObserver with 200px rootMargin and keeps 2-line clamp before first measurement',async()=>{
 vi.stubGlobal('IntersectionObserver',FakeIntersectionObserver);
 const layout=installAbstractLayoutMock({width:600,lineHeight:24,charsPerLine:60});
 const preview='A '.repeat(190)+'end.';
 const fetcher=vi.fn(async()=>({paper:{record:{abstract:preview}}}));
 await act(async()=>root.render(<AbstractPreview number="1001" preview={preview} fetcher={fetcher}/>));

 expect(FakeIntersectionObserver.instances).toHaveLength(1);
 expect(FakeIntersectionObserver.instances[0].options).toEqual({rootMargin:'200px 0px'});
 expect(layout.fitCount).toBe(0);
 expect(FakeResizeObserver.instances).toHaveLength(0);
 expect(FakeMutationObserver.instances).toHaveLength(0);

 const snippet=host.querySelector<HTMLParagraphElement>('p[data-copy-content="abstract"]')!;
 expect(snippet.style.overflow).toBe('hidden');
 expect(snippet.querySelector('.abstract-copy')?.getAttribute('data-copy-source-html')).toBe(preview.trim());
 expect(snippet.querySelector('.abstract-copy')?.getAttribute('data-copy-source-mode')).toBe('prefix');

 // Still off-screen -> remains unmeasured.
 await act(async()=>{FakeIntersectionObserver.instances[0].trigger(false);});
 expect(layout.fitCount).toBe(0);

 // Enters viewport / 200px preload zone -> disconnects IO, measures, removes clamp, renders expand button.
 await act(async()=>{FakeIntersectionObserver.instances[0].trigger(true);});
 expect(FakeIntersectionObserver.instances[0].disconnected).toBe(true);
 expect(layout.fitCount).toBe(1);
 expect(snippet.style.overflow).toBe('');
 const button=host.querySelector<HTMLButtonElement>('button.abstract-toggle')!;
 expect(button).not.toBeNull();
 expect(button.getAttribute('aria-expanded')).toBe('false');
 expect(button.getAttribute('aria-controls')).toBe(snippet.id);
});

test('AbstractPreview converges binary search in 2-4 probes to the exact 2-line cutoff when IntersectionObserver is unavailable',async()=>{
 const layout=installAbstractLayoutMock({width:600,lineHeight:24,charsPerLine:60});
 // 400 chars: 2 lines hold 120 chars; tail "… 展开摘要" is 6 chars -> exact cutoff is 114.
 const preview='a'.repeat(400);
 const fetcher=vi.fn(async()=>({paper:{record:{abstract:preview}}}));
 await act(async()=>root.render(<AbstractPreview number="1002" preview={preview} fetcher={fetcher}/>));

 expect(layout.fitCount).toBe(1);
 expect(layout.measureProbes).toBeGreaterThanOrEqual(2);
 expect(layout.measureProbes).toBeLessThanOrEqual(4);
 const displayed=host.querySelector('p[data-copy-content="abstract"] .abstract-copy')!.textContent!;
 expect(displayed.length).toBe(114);
});

test('AbstractPreview skips collapsed observers and fit() when expanded and caches unchanged width/content measurements',async()=>{
 const layout=installAbstractLayoutMock({width:600,lineHeight:24,charsPerLine:60});
 const preview='b'.repeat(400);
 const fetcher=vi.fn(async()=>({paper:{record:{abstract:'b'.repeat(500)}}}));
 await act(async()=>root.render(<AbstractPreview number="1003" preview={preview} fetcher={fetcher}/>));

 expect(layout.fitCount).toBe(1);
 const collapsedResize=FakeResizeObserver.instances[0];
 const collapsedMutation=FakeMutationObserver.instances[0];
 expect(collapsedResize.disconnected).toBe(false);
 expect(collapsedMutation.disconnected).toBe(false);

 // Trigger ResizeObserver with same width -> cache hit skips redundant fit().
 await act(async()=>{collapsedResize.trigger();flushFrames(2);});
 expect(layout.fitCount).toBe(1);

 // Expand abstract -> collapsed observers disconnect, no collapsed fit() runs.
 const toggle=host.querySelector<HTMLButtonElement>('button.abstract-toggle')!;
 await act(async()=>{toggle.click();});
 await act(async()=>{await Promise.resolve();});
 expect(collapsedResize.disconnected).toBe(true);
 expect(collapsedMutation.disconnected).toBe(true);
 expect(layout.fitCount).toBe(1);

 // Collapse back at same width -> cache hit skips redundant fit().
 const collapse=host.querySelector<HTMLButtonElement>('button.abstract-toggle')!;
 await act(async()=>{collapse.click();});
 expect(layout.fitCount).toBe(1);

 // Change width and trigger ResizeObserver -> cache miss re-runs fit().
 layout.setWidth(480);
 const nextResize=FakeResizeObserver.instances.find(inst=>!inst.disconnected)!;
 await act(async()=>{nextResize.trigger();flushFrames(2);});
 expect(layout.fitCount).toBe(2);

 // MutationObserver invalidates cache even when width is unchanged.
 const nextMutation=FakeMutationObserver.instances.find(inst=>!inst.disconnected)!;
 await act(async()=>{nextMutation.trigger();flushFrames(2);});
 expect(layout.fitCount).toBe(3);
});

test('DocumentReader renders math in rAF batches of 40, avoids per-formula ResizeObservers, updates overflow after completion, and cancels on unmount',async()=>{
 const formulaCount=95;
 const items=Array.from({length:formulaCount},(_,i)=>{
  if(i===50)return `<span class="doc-math" id="m-${i}">\\[x_{${i}}^2\\]</span>`;
  return `<span class="doc-math" id="m-${i}">\\(x_{${i}}\\)</span>`;
 });
 const body=`<section><div><h3 id="alg1">Algorithm 1 Test</h3><div><span>1:</span><p>Compute <span class="doc-math" id="alg-m">\\(a+b\\)</span></p></div><div><span>2:</span><p>Done</p></div></div><p>${items.join(' ')}</p></section>`;

 define(HTMLElement.prototype,'clientWidth',{get(){return this.classList.contains('document-body')?400:this.classList.contains('document-algorithm-content')?300:0;}});
 define(HTMLElement.prototype,'getBoundingClientRect',{
  value:function(this:HTMLElement){
   if(this.classList.contains('katex')){
    const parent=this.closest<HTMLElement>('.doc-math');
    const wide=parent?.id==='m-90'||parent?.id==='m-50';
    return makeRect(0,0,wide?600:40,20);
   }
   return makeRect(0,0,400,200);
  }
 });

 vi.stubGlobal('fetch',vi.fn(async(path:string)=>{
  if(path==='/api/content/99/body')return new Response(body);
  throw Error('Unexpected request '+path);
 }));
 const fetcher=vi.fn(async()=>({state:'ready',document:{version:'v1',body_url:'/api/content/99/body',source:'ieee_html',toc:[],assets_ready:0,assets_total:0,fetched_at:null}}));

 await act(async()=>{root.render(<DocumentReader resource={{href:'/api/content/99'}} fetcher={fetcher} automatic={false}/>);});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});

 // First 40 formulas render synchronously (alg-m + m-0..m-38 = 40 total).
 const renderedCount=()=>host.querySelectorAll('.doc-math .katex').length;
 expect(renderedCount()).toBe(40);
 expect(host.querySelector('#m-0')?.getAttribute('data-copy-tex')).toBe('x_{0}');
 expect(host.querySelector('#m-0')?.getAttribute('data-copy-display')).toBe('inline');

 // ResizeObserver must NOT observe individual formula .base nodes.
 const observed=FakeResizeObserver.instances.flatMap(inst=>Array.from(inst.targets));
 expect(observed.some(el=>el.classList.contains('document-body'))).toBe(true);
 expect(observed.some(el=>el.classList.contains('document-algorithm-content'))).toBe(true);
 expect(observed.some(el=>el.classList.contains('base')||el.classList.contains('katex')||el.classList.contains('doc-math'))).toBe(false);

 // Next frame renders batch 2 (40 more -> 80 total).
 await act(async()=>{flushFrames(1);});
 expect(renderedCount()).toBe(80);
 expect(host.querySelector('#m-50')?.getAttribute('data-copy-display')).toBe('block');

 // Next frame renders remaining 16 (total 96 including alg-m) and schedules overflow check.
 await act(async()=>{flushFrames(1);});
 expect(renderedCount()).toBe(formulaCount+1);
 // Flush scheduled overflow check frame.
 await act(async()=>{flushFrames(1);});
 expect(host.querySelector('#m-90')?.classList.contains('math-overflow')).toBe(true);
 // Block equation m-50 must NOT get math-overflow even though its katex box is wide.
 expect(host.querySelector('#m-50')?.classList.contains('math-overflow')).toBe(false);
 expect(host.querySelector('#m-0')?.classList.contains('math-overflow')).toBe(false);
});

test('DocumentReader cancels pending batched math frames on body change and unmount',async()=>{
 const makeBody=(prefix:string,count:number)=>`<section><p>${Array.from({length:count},(_,i)=>`<span class="doc-math">\\(${prefix}_{${i}}\\)</span>`).join(' ')}</p></section>`;
 vi.stubGlobal('fetch',vi.fn(async(path:string)=>new Response(path.includes('101')?makeBody('z',10):makeBody('y',90))));
 const fetcher=vi.fn(async(path:string)=>({state:'ready',document:{version:path,body_url:path+'/body',source:'ieee_html',toc:[],assets_ready:0,assets_total:0,fetched_at:null}}));

 await act(async()=>{root.render(<DocumentReader resource={{href:'/api/content/100'}} fetcher={fetcher} automatic={false}/>);});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});

 expect(host.querySelectorAll('.doc-math .katex').length).toBe(40);
 const framesBeforeSwitch=cancelledFrames.length;
 expect(pendingFrames.size).toBeGreaterThan(0);

 // Switch to a different body before pending math batches run -> cancels previous pending frame.
 await act(async()=>{root.render(<DocumentReader resource={{href:'/api/content/101'}} fetcher={fetcher} automatic={false}/>);});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});
 expect(cancelledFrames.length).toBeGreaterThan(framesBeforeSwitch);
 expect(host.querySelectorAll('.doc-math .katex').length).toBe(10);

 // Switch back to long body and unmount before flushing -> cancels pending frame.
 await act(async()=>{root.render(<DocumentReader resource={{href:'/api/content/102'}} fetcher={fetcher} automatic={false}/>);});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});
 expect(host.querySelectorAll('.doc-math .katex').length).toBe(40);
 const framesBeforeUnmount=cancelledFrames.length;
 await act(async()=>{root.unmount();});
 expect(cancelledFrames.length).toBeGreaterThan(framesBeforeUnmount);
 expect(pendingFrames.size).toBe(0);
});
