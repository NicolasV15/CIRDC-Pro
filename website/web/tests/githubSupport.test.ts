import assert from 'node:assert/strict';
import {test} from 'node:test';
import {DEFAULT_GITHUB_REPO,NUDGE_SNOOZE_MS,STAR_CACHE_TTL_MS,dismissNudge,fetchStarCount,formatStarCount,githubRepo,isSupported,markSupported,nudgeEligible,parseGithubRepo,readCachedStars,readNudge,recordPositiveAction,resetCountedActions,shareText,snoozeNudge,supportStorageKeys,type KeyValueStorage} from '../src/githubSupport.ts';

function memory():KeyValueStorage&{data:Map<string,string>}{
 const data=new Map<string,string>();
 return {data,getItem:key=>data.get(key)??null,setItem:(key,value)=>{data.set(key,String(value));},removeItem:key=>{data.delete(key);}};
}
const ok=(body:unknown)=>async()=>({ok:true,json:async()=>body});

test('repository parsing accepts owner/repo and GitHub URLs and rejects other input',()=>{
 assert.deepEqual(parseGithubRepo('NicolasV15/CIRDC-Pro'),{owner:'NicolasV15',repo:'CIRDC-Pro'});
 assert.deepEqual(parseGithubRepo(' https://github.com/acme/lab-site.git '),{owner:'acme',repo:'lab-site'});
 assert.deepEqual(parseGithubRepo('https://www.github.com/acme/lab-site/tree/main?tab=readme'),{owner:'acme',repo:'lab-site'});
 assert.deepEqual(parseGithubRepo('github.com/acme/site/'),{owner:'acme',repo:'site'});
 for(const bad of ['','acme','https://gitlab.com/acme/site','gitlab.com/acme/site','gitlab.com/site','acme/site/extra','git@github.com:acme/site','javascript:alert(1)','acme/<script>','../x','acme/..','-acme/site','acme-/site','ac--me/site','a'.repeat(40)+'/site'])assert.equal(parseGithubRepo(bad),null,bad);
 assert.deepEqual(parseGithubRepo('acme/site/'),{owner:'acme',repo:'site'});
 assert.deepEqual(parseGithubRepo('a-b-c/my.repo_1'),{owner:'a-b-c',repo:'my.repo_1'});
 assert.deepEqual(parseGithubRepo('a'.repeat(39)+'/site')?.owner,'a'.repeat(39));
});
test('derived links use the default repository and honor a VITE_GITHUB_REPO override',()=>{
 const fallback=githubRepo(undefined);
 assert.equal(DEFAULT_GITHUB_REPO,'NicolasV15/CIRDC-Pro');
 assert.deepEqual(fallback,{owner:'NicolasV15',repo:'CIRDC-Pro',slug:'NicolasV15/CIRDC-Pro',home:'https://github.com/NicolasV15/CIRDC-Pro',issues:'https://github.com/NicolasV15/CIRDC-Pro/issues',license:'https://github.com/NicolasV15/CIRDC-Pro/blob/main/LICENSE',author:'https://github.com/NicolasV15',api:'https://api.github.com/repos/NicolasV15/CIRDC-Pro'});
 const custom=githubRepo('https://github.com/lab/mirror.git');
 assert.equal(custom.home,'https://github.com/lab/mirror');assert.equal(custom.author,'https://github.com/lab');assert.equal(custom.api,'https://api.github.com/repos/lab/mirror');
 assert.equal(githubRepo('not a repo').slug,DEFAULT_GITHUB_REPO);
 assert.equal(githubRepo().slug,DEFAULT_GITHUB_REPO);
});
test('star count is fetched once, cached for 30 minutes and scoped to the repository',async()=>{
 const storage=memory(),repo=githubRepo(undefined);let calls=0,now=1_000_000;
 const fetcher=async(url:string,init:RequestInit)=>{calls++;assert.equal(url,repo.api);assert.equal(init.credentials,'omit');return {ok:true,json:async()=>({stargazers_count:42})};};
 assert.equal(await fetchStarCount(repo,{fetcher,storage,now:()=>now}),42);
 assert.equal(await fetchStarCount(repo,{fetcher,storage,now:()=>now+STAR_CACHE_TTL_MS-1}),42);assert.equal(calls,1);
 assert.equal(readCachedStars(githubRepo('other/repo'),storage,now),null);
 now+=STAR_CACHE_TTL_MS+1;assert.equal(readCachedStars(repo,storage,now),null);
 assert.equal(await fetchStarCount(repo,{fetcher,storage,now:()=>now}),42);assert.equal(calls,2);
});
test('failures, rate limits, bad payloads, missing fetch and timeouts hide the number silently',async()=>{
 const repo=githubRepo(undefined);
 assert.equal(await fetchStarCount(repo,{fetcher:async()=>({ok:false,json:async()=>({message:'rate limited'})}),storage:memory()}),null);
 assert.equal(await fetchStarCount(repo,{fetcher:async()=>{throw new TypeError('Failed to fetch');},storage:memory()}),null);
 assert.equal(await fetchStarCount(repo,{fetcher:ok({stargazers_count:'many'}),storage:memory()}),null);
 assert.equal(await fetchStarCount(repo,{fetcher:ok(null),storage:memory()}),null);
 assert.equal(await fetchStarCount(repo,{fetcher:null,storage:null}),null);
 let aborted=false;
 const hanging=(_url:string,init:RequestInit)=>new Promise<never>((_resolve,reject)=>{init.signal?.addEventListener('abort',()=>{aborted=true;reject(new Error('aborted'));});});
 const storage=memory(),started=Date.now();
 assert.equal(await fetchStarCount(repo,{fetcher:hanging,storage,timeout:30}),null);
 assert(Date.now()-started<1000);assert(aborted);assert.equal(storage.data.size,0);
 const broken={getItem:()=>{throw Error('blocked');},setItem:()=>{throw Error('blocked');},removeItem:()=>{}};
 assert.equal(await fetchStarCount(repo,{fetcher:ok({stargazers_count:7}),storage:broken}),7);
});
test('star badges are compact',()=>{
 assert.deepEqual([0,987,1000,1234,12_345,999_999,1_500_000].map(formatStarCount),['0','987','1k','1.2k','12k','999k','1.5m']);
});
test('the nudge appears after three positive actions and repeated keys count once',()=>{
 resetCountedActions();const storage=memory(),now=5_000;
 recordPositiveAction('read:/a',storage,now);recordPositiveAction('read:/a',storage,now);
 assert.equal(readNudge(storage).count,1);
 recordPositiveAction('favorite:ieee:1',storage,now);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now}),false);
 recordPositiveAction('cite:ieee:1',storage,now);
 const state=readNudge(storage);
 assert.equal(state.count,3);
 assert.equal(nudgeEligible(state,{supported:false,now}),true);
 assert.equal(nudgeEligible(state,{supported:false,dialogOpen:true,now}),false);
 assert.equal(nudgeEligible(state,{supported:true,now}),false);
});
test('later snoozes for 14 days and requires fresh actions; never again is permanent',()=>{
 resetCountedActions();const storage=memory(),now=10_000;
 for(const key of ['a','b','c'])recordPositiveAction(key,storage,now);
 snoozeNudge(storage,now);
 for(const key of ['d','e','f'])recordPositiveAction(key,storage,now+NUDGE_SNOOZE_MS-1);
 assert.equal(readNudge(storage).count,0);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now:now+NUDGE_SNOOZE_MS-1}),false);
 const after=now+NUDGE_SNOOZE_MS;
 for(const key of ['g','h'])recordPositiveAction(key,storage,after);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now:after}),false);
 recordPositiveAction('i',storage,after);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now:after}),true);
 dismissNudge(storage);
 recordPositiveAction('j',storage,after*10);
 assert.equal(readNudge(storage).dismissed,true);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now:after*10}),false);
});
test('starring is remembered and silences counting; corrupt state is ignored',()=>{
 resetCountedActions();const storage=memory();
 assert.equal(isSupported(storage),false);
 markSupported(storage);
 assert.equal(isSupported(storage),true);
 for(const key of ['a','b','c','d'])recordPositiveAction(key,storage,1);
 assert.equal(readNudge(storage).count,0);
 storage.setItem(supportStorageKeys.nudge,'{not json');
 assert.deepEqual(readNudge(storage),{count:0,snoozeUntil:0,dismissed:false});
 storage.setItem(supportStorageKeys.nudge,JSON.stringify({count:-4,snoozeUntil:'soon',dismissed:'yes'}));
 assert.deepEqual(readNudge(storage),{count:0,snoozeUntil:0,dismissed:false});
});
test('recommendation text follows the interface language and links the repository',()=>{
 const repo=githubRepo(undefined),zh=shareText('zh',repo),en=shareText('en',repo);
 assert.match(zh,/开源科研文献检索与阅读平台 CIRDC Pro/);assert(zh.endsWith(repo.home));
 assert.match(en,/^CIRDC Pro is an open-source platform/);assert(en.endsWith(repo.home));
 assert.doesNotMatch(en,/[\u3400-\u9fff]/);
 assert(shareText('en',githubRepo('lab/mirror')).endsWith('https://github.com/lab/mirror'));
});
test('a stale "later" click never undoes "don\'t show again" or a star from another tab',()=>{
 resetCountedActions();const storage=memory(),now=50_000;
 for(const key of ['a','b','c'])recordPositiveAction(key,storage,now);
 dismissNudge(storage);snoozeNudge(storage,now);
 assert.equal(readNudge(storage).dismissed,true);
 for(const key of ['d','e','f'])recordPositiveAction(key,storage,now+NUDGE_SNOOZE_MS*2);
 assert.equal(nudgeEligible(readNudge(storage),{supported:false,now:now+NUDGE_SNOOZE_MS*2}),false);
 const starred=memory();markSupported(starred);snoozeNudge(starred,now);
 assert.equal(readNudge(starred).snoozeUntil,0);assert.equal(isSupported(starred),true);
});
