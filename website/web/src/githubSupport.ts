/** GitHub support: repository links, a cached star count, the "supported" mark and the restrained
 * star nudge. Everything stays in this browser's localStorage; no request goes to the Siftra server. */
import {readMigratedStorage} from './storageMigration.ts';

export const DEFAULT_GITHUB_REPO='NicolasV15/Siftra';
export const STAR_CACHE_TTL_MS=30*60*1000;
export const STAR_FETCH_TIMEOUT_MS=4000;
export const NUDGE_THRESHOLD=3;
export const NUDGE_SNOOZE_MS=14*24*60*60*1000;
export const supportStorageKeys={stars:'siftra.github.stars',supported:'siftra.github.supported',nudge:'siftra.github.nudge'} as const;
const legacySupportStorageKeys={supported:'cirdc.github.supported',nudge:'cirdc.github.nudge'} as const;
export const supportChangeEvent='siftra-github-support';

export type KeyValueStorage=Pick<Storage,'getItem'|'setItem'|'removeItem'>;
export type GithubRepo={owner:string;repo:string;slug:string;home:string;issues:string;license:string;author:string;api:string};
export type NudgeState={count:number;snoozeUntil:number;dismissed:boolean};
export type SupportLanguage='zh'|'en';

// GitHub user/org names: letters, digits and single inner hyphens, at most 39 characters, no dots.
const ownerPattern=/^(?=.{1,39}$)[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$/;
const repoPattern=/^[A-Za-z0-9._-]{1,100}$/;
/** Accept exactly `owner/repo`, or a github.com URL (with optional `.git`, trailing slash or extra path). */
export function parseGithubRepo(value:string|null|undefined):{owner:string;repo:string}|null{
 let text=(value||'').trim();
 if(!text)return null;
 const url=text.match(/^(?:https?:\/\/)?(?:www\.)?github\.com\/(.+)$/i);
 let parts:string[];
 if(url)parts=url[1].split(/[?#]/)[0].split('/').filter(Boolean).slice(0,2);
 else{
  // Bare form is exactly two segments, so `gitlab.com/acme/site` or `host:owner/repo` never match.
  if(/[:?#\s]/.test(text))return null;
  parts=text.replace(/\/$/,'').split('/');
  if(parts.length!==2)return null;
 }
 const [owner,rawRepo]=parts;
 const repo=(rawRepo||'').replace(/\.git$/i,'');
 if(!owner||!repo||!ownerPattern.test(owner)||!repoPattern.test(repo)||repo==='.'||repo==='..')return null;
 return {owner,repo};
}
function configuredRepo():string|undefined{
 // Vite replaces `import.meta.env` at build time; tests run without it.
 try{return import.meta.env?.VITE_GITHUB_REPO;}catch{return undefined;}
}
/** Links derived from the build-time `VITE_GITHUB_REPO` override, falling back to the public repository. */
export function githubRepo(value:string|null|undefined=configuredRepo()):GithubRepo{
 const {owner,repo}=parseGithubRepo(value)||parseGithubRepo(DEFAULT_GITHUB_REPO)!;
 const home=`https://github.com/${owner}/${repo}`;
 return {owner,repo,slug:`${owner}/${repo}`,home,issues:home+'/issues',license:home+'/blob/main/LICENSE',author:`https://github.com/${owner}`,api:`https://api.github.com/repos/${owner}/${repo}`};
}

export function browserStorage():KeyValueStorage|null{
 try{return typeof localStorage==='undefined'?null:localStorage;}catch{return null;}
}
function read(storage:KeyValueStorage|null,key:string){try{return storage?.getItem(key)??null;}catch{return null;}}
function write(storage:KeyValueStorage|null,key:string,value:string){try{storage?.setItem(key,value);}catch{/* Support state is optional. */}}
function notify(){try{if(typeof window!=='undefined')window.dispatchEvent(new Event(supportChangeEvent));}catch{/* No window in tests. */}}

/** A cached count is used only for the same repository within its time to live. */
export function readCachedStars(repo:GithubRepo,storage=browserStorage(),now=Date.now()):number|null{
 try{
  const value=JSON.parse(read(storage,supportStorageKeys.stars)||'null');
  if(!value||value.repo!==repo.slug||typeof value.count!=='number'||!Number.isFinite(value.count)||value.count<0)return null;
  if(typeof value.at!=='number'||now-value.at>STAR_CACHE_TTL_MS||value.at>now+60_000)return null;
  return value.count;
 }catch{return null;}
}
type Fetcher=(url:string,init:RequestInit)=>Promise<Pick<Response,'ok'|'json'>>;
/** Read `stargazers_count`, preferring the cache. Failure, timeout, rate limits and offline all return null. */
export async function fetchStarCount(repo:GithubRepo,{fetcher=globalThis.fetch?.bind(globalThis) as Fetcher|undefined,storage=browserStorage(),now=Date.now,timeout=STAR_FETCH_TIMEOUT_MS}:{fetcher?:Fetcher|null;storage?:KeyValueStorage|null;now?:()=>number;timeout?:number}={}):Promise<number|null>{
 const cached=readCachedStars(repo,storage,now());
 if(cached!==null)return cached;
 if(!fetcher)return null;
 const controller=typeof AbortController==='undefined'?null:new AbortController();
 let timer:ReturnType<typeof setTimeout>|undefined;
 try{
  const expired=new Promise<null>(resolve=>{timer=setTimeout(()=>{controller?.abort();resolve(null);},timeout);});
  const request=(async()=>{
   const response=await fetcher(repo.api,{headers:{Accept:'application/vnd.github+json'},credentials:'omit',referrerPolicy:'no-referrer',signal:controller?.signal});
   if(!response.ok)return null;
   const count=(await response.json())?.stargazers_count;
   return typeof count==='number'&&Number.isFinite(count)&&count>=0?Math.floor(count):null;
  })().catch(()=>null);
  const count=await Promise.race([request,expired]);
  if(count!==null)write(storage,supportStorageKeys.stars,JSON.stringify({repo:repo.slug,count,at:now()}));
  return count;
 }catch{return null;}
 finally{if(timer)clearTimeout(timer);}
}
/** Compact badge text: 987, 1.2k, 12k, 1.5m. */
export function formatStarCount(count:number){
 if(count<1000)return String(count);
 const [value,unit]=count<1_000_000?[count/1000,'k']:[count/1_000_000,'m'];
 return (value<10?Math.floor(value*10)/10:Math.floor(value)).toString()+unit;
}

export function isSupported(storage=browserStorage()){return readMigratedStorage(storage,supportStorageKeys.supported,legacySupportStorageKeys.supported)==='1';}
/** Recorded when the reader follows a "Star on GitHub" link; it permanently silences the nudge. */
export function markSupported(storage=browserStorage()){write(storage,supportStorageKeys.supported,'1');notify();}

export function readNudge(storage=browserStorage()):NudgeState{
 try{
  const value=JSON.parse(readMigratedStorage(storage,supportStorageKeys.nudge,legacySupportStorageKeys.nudge)||'null');
  const number=(item:unknown)=>typeof item==='number'&&Number.isFinite(item)&&item>0?item:0;
  return {count:Math.floor(number(value?.count)),snoozeUntil:number(value?.snoozeUntil),dismissed:value?.dismissed===true};
 }catch{return {count:0,snoozeUntil:0,dismissed:false};}
}
function saveNudge(state:NudgeState,storage:KeyValueStorage|null){write(storage,supportStorageKeys.nudge,JSON.stringify(state));notify();}
export function nudgeEligible(state:NudgeState,{supported,dialogOpen=false,now=Date.now()}:{supported:boolean;dialogOpen?:boolean;now?:number}){
 return !supported&&!state.dismissed&&!dialogOpen&&now>=state.snoozeUntil&&state.count>=NUDGE_THRESHOLD;
}
const counted=new Set<string>();
/** Count one positive research action (reading full text, saving, citing, downloading).
 * A key counts once per page load so re-renders of the same reading do not inflate the total.
 * Counting stops once the reader has supported the project or turned the nudge off. */
export function recordPositiveAction(key?:string,storage=browserStorage(),now=Date.now()):NudgeState{
 const state=readNudge(storage);
 if(key){if(counted.has(key))return state;counted.add(key);}
 if(isSupported(storage)||state.dismissed||now<state.snoozeUntil)return state;
 const next={...state,count:Math.min(state.count+1,999)};
 saveNudge(next,storage);
 return next;
}
/** "Later": hide for 14 days and require fresh actions afterwards. */
export function snoozeNudge(storage=browserStorage(),now=Date.now()){
 // A permanent choice made in another tab (or a star) must survive a stale "later" click here.
 const state=readNudge(storage);
 if(state.dismissed||isSupported(storage)){saveNudge({...state,count:0},storage);return;}
 saveNudge({count:0,snoozeUntil:now+NUDGE_SNOOZE_MS,dismissed:false},storage);
}
/** "Don't show again": permanent. */
export function dismissNudge(storage=browserStorage()){saveNudge({...readNudge(storage),dismissed:true},storage);}
/** Test hook: forget page-load action keys. */
export function resetCountedActions(){counted.clear();}

/** Visible text and accessible name of the header entry. The name starts with the visible word
 * ("Star" / "已支持" / "Supported") so voice-control users can say what they see. */
export function starButtonText(translate:(key:string,values?:Record<string,string|number>)=>string,supported:boolean,stars:number|null){
 if(supported){const text=translate('已支持');return {text,label:translate('已支持：感谢支持 Siftra，查看项目链接')};}
 return {text:'Star',label:translate('Star：在 GitHub 上支持 Siftra')+(stars!==null?' · '+translate('{n} 个 Star',{n:stars}):'')};
}
/** Recommendation text in the interface language, ending with the repository link. */
export function shareText(language:SupportLanguage,repo=githubRepo()){
 return language==='en'
  ?`Siftra is an open-source platform for searching and reading research literature: IEEE and arXiv metadata, full-text reading, citation export and AI agent access in one place. Worth a look and a Star: ${repo.home}`
  :`推荐一个开源科研文献检索与阅读平台 Siftra：IEEE、arXiv 论文元数据检索、全文阅读、引用导出与 AI Agent 接入一站完成。欢迎试用并点个 Star：${repo.home}`;
}
