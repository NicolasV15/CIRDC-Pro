// @vitest-environment jsdom
import {afterEach,beforeEach,expect,test,vi} from 'vitest';
import {act} from 'react';
import {createRoot,type Root} from 'react-dom/client';
import GithubStarNudge from '../src/GithubStarNudge';
import GithubSupportDialog from '../src/GithubSupportDialog';
import {isSupported,readNudge,recordPositiveAction,resetCountedActions,supportStorageKeys} from '../src/githubSupport';
import {setLanguage} from '../src/i18n';
import {repository,useStarCount} from '../src/githubSupportHooks';

(globalThis as any).IS_REACT_ACT_ENVIRONMENT=true;
HTMLDialogElement.prototype.showModal??=function(this:HTMLDialogElement){this.setAttribute('open','');};
HTMLDialogElement.prototype.close??=function(this:HTMLDialogElement){this.removeAttribute('open');};
let host:HTMLDivElement,root:Root;
const stopNavigation=(event:Event)=>event.preventDefault();
beforeEach(()=>{
 localStorage.clear();resetCountedActions();setLanguage('zh',false);
 host=document.createElement('div');document.body.append(host);root=createRoot(host);
 window.addEventListener('click',stopNavigation);
 vi.stubGlobal('fetch',vi.fn(async()=>({ok:true,json:async()=>({stargazers_count:1234})})));
});
afterEach(async()=>{await act(async()=>root.unmount());host.remove();window.removeEventListener('click',stopNavigation);vi.unstubAllGlobals();});
const button=(name:string)=>[...host.querySelectorAll<HTMLElement>('button,a')].find(item=>item.textContent?.trim()===name||item.getAttribute('aria-label')===name)!;

test('the nudge waits for the third action, then "later" hides it and starts the cooldown',async()=>{
 await act(async()=>root.render(<GithubStarNudge dialogOpen={false}/>));
 await act(async()=>{recordPositiveAction('read:/a');recordPositiveAction('favorite:ieee:1');});
 expect(host.querySelector('.github-nudge')).toBeNull();
 await act(async()=>{recordPositiveAction('cite:ieee:1');});
 expect(host.querySelector('aside.github-nudge')?.textContent).toContain('CIRDC Pro 对你有帮助吗？');
 await act(async()=>button('以后再说').click());
 expect(host.querySelector('.github-nudge')).toBeNull();
 expect(readNudge().snoozeUntil).toBeGreaterThan(Date.now());
});
test('the nudge never opens while the support dialog is open and starring from it is remembered',async()=>{
 await act(async()=>root.render(<GithubStarNudge dialogOpen/>));
 await act(async()=>{for(const key of ['a','b','c'])recordPositiveAction(key);});
 expect(host.querySelector('.github-nudge')).toBeNull();
 await act(async()=>root.render(<GithubStarNudge dialogOpen={false}/>));
 await act(async()=>{recordPositiveAction('d');});
 const star=button('去点 Star') as HTMLAnchorElement;
 expect(star.href).toBe('https://github.com/NicolasV15/CIRDC-Pro');expect(star.rel).toBe('noopener noreferrer');expect(star.target).toBe('_blank');
 await act(async()=>star.click());
 expect(isSupported()).toBe(true);
 expect(host.textContent).toContain('感谢支持！');
});
test('"don\'t show again" silences the nudge permanently',async()=>{
 await act(async()=>root.render(<GithubStarNudge dialogOpen={false}/>));
 await act(async()=>{for(const key of ['a','b','c'])recordPositiveAction(key);});
 await act(async()=>button('不再提示').click());
 await act(async()=>{for(const key of ['d','e','f'])recordPositiveAction(key);});
 expect(host.querySelector('.github-nudge')).toBeNull();
 expect(JSON.parse(localStorage.getItem(supportStorageKeys.nudge)!).dismissed).toBe(true);
});
test('the support dialog shows the star count, safe links, copyable bilingual text and remembers the star',async()=>{
 const writeText=vi.fn(async()=>{});
 Object.defineProperty(window,'isSecureContext',{configurable:true,value:true});
 Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText}});
 const onClose=vi.fn();
 await act(async()=>root.render(<GithubSupportDialog onClose={onClose} returnFocus={null}/>));
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});
 const dialog=host.querySelector('dialog')!;
 expect(dialog.hasAttribute('open')).toBe(true);
 expect(dialog.textContent).toContain('1,234 个 Star');
 const links=[...dialog.querySelectorAll<HTMLAnchorElement>('a')];
 expect(links.map(link=>link.href)).toEqual(['https://github.com/NicolasV15/CIRDC-Pro','https://github.com/NicolasV15/CIRDC-Pro/issues','https://github.com/NicolasV15','https://github.com/NicolasV15/CIRDC-Pro/blob/main/LICENSE']);
 expect(links.every(link=>link.target==='_blank'&&link.rel==='noopener noreferrer')).toBe(true);
 await act(async()=>button('复制推荐文案').click());
 expect(writeText).toHaveBeenCalledWith(expect.stringContaining('开源科研文献检索与阅读平台'));
 expect(dialog.textContent).toContain('已复制');
 await act(async()=>setLanguage('en',false));
 expect(dialog.querySelector('textarea')!.value).toMatch(/^CIRDC Pro is an open-source platform.*https:\/\/github\.com\/NicolasV15\/CIRDC-Pro$/);
 await act(async()=>(button('Star on GitHub') as HTMLElement).click());
 expect(isSupported()).toBe(true);
 expect(dialog.textContent).toContain('Thank you! Your Star keeps this project maintained.');
 await act(async()=>{dialog.dispatchEvent(new Event('cancel',{cancelable:true}));});
 expect(onClose).toHaveBeenCalled();
});
test('another tab choosing "don\'t show again" or starring closes the open nudge at once',async()=>{
 for(const [key,value] of [[supportStorageKeys.nudge,JSON.stringify({count:3,snoozeUntil:0,dismissed:true})],[supportStorageKeys.supported,'1']] as const){
  localStorage.clear();resetCountedActions();
  await act(async()=>root.render(<GithubStarNudge key={key} dialogOpen={false}/>));
  await act(async()=>{for(const action of ['a','b','c'])recordPositiveAction(action);});
  expect(host.querySelector('aside.github-nudge')).not.toBeNull();
  await act(async()=>{localStorage.setItem(key,value);window.dispatchEvent(new StorageEvent('storage',{key,newValue:value}));});
  expect(host.querySelector('.github-nudge')).toBeNull();
 }
});
function Count(){const count=useStarCount();return <output>{count===null?'none':count}</output>;}
test('a later mount reads the newer cache instead of an old resolved request',async()=>{
 await act(async()=>root.render(<Count/>));
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});
 expect(host.textContent).toBe('1234');
 await act(async()=>root.render(<></>));
 localStorage.setItem(supportStorageKeys.stars,JSON.stringify({repo:repository.slug,count:1300,at:Date.now()}));
 await act(async()=>root.render(<Count/>));
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,0));});
 expect(host.textContent).toBe('1300');
});
