// @vitest-environment jsdom
import {beforeEach,describe,expect,test} from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fontSpecs,themeSpecs} from '../src/themeCatalog';

type Deferred<T>={promise:Promise<T>;resolve:(v:T)=>void;reject:(e:unknown)=>void};
function defer<T>():Deferred<T>{let resolve!:any,reject!:any;const promise=new Promise<T>((res,rej)=>{resolve=res;reject=rej;});return {promise,resolve,reject};}

const memory=new Map<string,string>();
const windowListeners=new Map<string,Array<(e:any)=>void>>();
const storageMock={
 getItem:(key:string)=>memory.get(key)??null,
 setItem:(key:string,value:string)=>{memory.set(key,value);},
 removeItem:(key:string)=>{memory.delete(key);},
 clear:()=>{memory.clear();},
};
Object.defineProperty(window,'localStorage',{configurable:true,value:storageMock});
Object.defineProperty(window,'matchMedia',{configurable:true,value:()=>({matches:false,addEventListener:()=>{},removeEventListener:()=>{}})});
const origAddEventListener=window.addEventListener.bind(window);
window.addEventListener=((type:string,fn:any,opts?:any)=>{
 const list=windowListeners.get(type)||[];
 list.push(fn);
 windowListeners.set(type,list);
 return origAddEventListener(type,fn,opts);
}) as any;

const runtimeSrc=fs.readFileSync(path.resolve(process.cwd(),'themeRuntime.js'),'utf8')
 .replace('/*THEME_CONFIG*/',JSON.stringify(themeSpecs.map(t=>({...t,icon:'/assets/favicon-'+t.id+'.svg'}))))
 .replace('/*FONT_CONFIG*/',JSON.stringify(fontSpecs.map(f=>f.id)));
vm.runInNewContext(runtimeSrc,{window,document,localStorage:storageMock,Set});

const {setAccount,chooseFont,chooseTheme,chooseThemePair,chooseImageBackdrop,accountState}=await import('../src/account');
const {getImageBackdrop}=await import('../src/imageBackdrop');
const backdropKey='siftra.image-viewer.backdrop';

function jsonResponse(body:unknown,status=200){
 return {ok:status>=200&&status<300,status,headers:{get:()=>null},json:async()=>body} as any;
}

const alice={username:'alice',role:'reader' as const,must_change:false,csrf:'tok'};

describe('account preference synchronization ordering',()=>{
 beforeEach(()=>{
  setAccount(null,true,true);
  memory.clear();
  window.SiftraTheme!.restore();
  window.SiftraTheme!.restoreFont();
  window.SiftraTheme!.setPreference('system');
  window.SiftraTheme!.setPair!('plain-white:graphite');
  window.SiftraTheme!.setFontPreference('serif');
 });

 test('clicks during initial GET neither pollute anonymous storage nor get overwritten by stale GET response',async()=>{
  const getDeferred=defer<any>();
  const puts:Array<Record<string,unknown>>=[];
  (globalThis as any).fetch=async(url:string,init?:any)=>{
   expect(url).toBe('/api/me/settings');
   if(!init?.method||init.method==='GET')return getDeferred.promise;
   puts.push(JSON.parse(init.body));
   return jsonResponse({settings:{theme:'midnight',theme_pair:'paper:forest',language:'zh',font:'sans'}});
  };
  setAccount(alice,true,true);
  chooseFont('sans');
  chooseThemePair('paper','forest');
  expect(memory.get('siftra.ui.font.v1')).toBe('serif');
  expect(memory.get('siftra.ui.theme-pair.v1')).toBe('plain-white:graphite');
  expect(document.documentElement.dataset.font).toBe('sans');
  expect(document.documentElement.dataset.themePair).toBe('paper:forest');

  getDeferred.resolve(jsonResponse({settings:{theme:'midnight',theme_pair:'slate:espresso',language:'zh',font:'system'}}));
  await new Promise(r=>setTimeout(r,20));

  expect(document.documentElement.dataset.theme).toBe('midnight');
  expect(document.documentElement.dataset.font).toBe('sans');
  expect(document.documentElement.dataset.themePair).toBe('paper:forest');
  expect(puts).toEqual([{font:'sans',theme_pair:'paper:forest'}]);
 });

 test('stale GET arriving after sign-out is discarded and subsequent anonymous clicks never PUT',async()=>{
  const getDeferred=defer<any>();
  const puts:Array<unknown>=[];
  (globalThis as any).fetch=async(_url:string,init?:any)=>{
   if(!init?.method||init.method==='GET')return getDeferred.promise;
   puts.push(init.body);
   return jsonResponse({settings:{}});
  };
  setAccount(alice,true,true);
  setAccount(null,true,true);
  getDeferred.resolve(jsonResponse({settings:{theme:'midnight',font:'system',language:'en'}}));
  await new Promise(r=>setTimeout(r,20));

  expect(document.documentElement.dataset.theme).toBe('plain-white');
  expect(document.documentElement.dataset.font).toBe('serif');
  chooseFont('sans');
  await new Promise(r=>setTimeout(r,10));
  expect(puts.length).toBe(0);
  expect(memory.get('siftra.ui.font.v1')).toBe('sans');
 });

 test('concurrent clicks during in-flight initial PUT are serialized and merged without out-of-order overwrite',async()=>{
  const firstPut=defer<any>();
  const puts:Array<Record<string,unknown>>=[];
  (globalThis as any).fetch=async(_url:string,init?:any)=>{
   if(!init?.method||init.method==='GET')return jsonResponse({settings:{theme:null,theme_pair:null,language:null,font:null}});
   const body=JSON.parse(init.body);
   puts.push(body);
   if(puts.length===1)return firstPut.promise;
   return jsonResponse({settings:body});
  };
  setAccount(alice,true,true);
  await new Promise(r=>setTimeout(r,10));
  expect(puts.length).toBe(1);
  chooseFont('sans');
  chooseFont('system');
  chooseTheme('forest');
  expect(puts.length).toBe(1);

  firstPut.resolve(jsonResponse({settings:puts[0]}));
  await new Promise(r=>setTimeout(r,20));
  expect(puts.length).toBe(2);
  expect(puts[1]).toEqual({font:'system',theme:'forest'});
  expect(document.documentElement.dataset.font).toBe('system');
  expect(document.documentElement.dataset.theme).toBe('forest');
  expect(accountState().syncError).toBe('');
 });

 test('peer tab sync signal refreshes signed-in account preferences without affecting other users',async()=>{
  let serverSettings={theme:'paper',theme_pair:'paper:forest',language:'zh',font:'serif'};
  (globalThis as any).fetch=async(_url:string,init?:any)=>{
   if(!init?.method||init.method==='GET')return jsonResponse({settings:serverSettings});
   return jsonResponse({settings:serverSettings});
  };
  setAccount(alice,true,true);
  await new Promise(r=>setTimeout(r,20));
  expect(document.documentElement.dataset.font).toBe('serif');

  serverSettings={theme:'midnight',theme_pair:'slate:espresso',language:'zh',font:'system'};
  for(const fn of windowListeners.get('storage')||[]){
   fn({key:'siftra.ui.account-sync.v1',newValue:JSON.stringify({user:'bob',tabId:'other',ts:Date.now()})});
  }
  await new Promise(r=>setTimeout(r,20));
  expect(document.documentElement.dataset.font).toBe('serif');

  for(const fn of windowListeners.get('storage')||[]){
   fn({key:'siftra.ui.account-sync.v1',newValue:JSON.stringify({user:'alice',tabId:'peer-tab',ts:Date.now()})});
  }
  await new Promise(r=>setTimeout(r,20));
  expect(document.documentElement.dataset.theme).toBe('midnight');
  expect(document.documentElement.dataset.themePair).toBe('slate:espresso');
  expect(document.documentElement.dataset.font).toBe('system');
 });
 test('image viewer backdrop follows the account, saves changes and restores the browser choice on sign-out',async()=>{
  memory.set(backdropKey,'gray');
  const puts:Array<Record<string,unknown>>=[];
  (globalThis as any).fetch=async(_url:string,init?:any)=>{
   if(!init?.method||init.method==='GET')return jsonResponse({settings:{theme:'paper',theme_pair:'paper:forest',language:'zh',font:'serif',image_backdrop:'#1a2b3c'}});
   const body=JSON.parse(init.body);puts.push(body);return jsonResponse({settings:body});
  };
  setAccount(alice,true,true);
  await new Promise(r=>setTimeout(r,20));
  expect(getImageBackdrop()).toBe('#1a2b3c');
  expect(memory.get(backdropKey)).toBe('gray');
  chooseImageBackdrop('dark');
  await new Promise(r=>setTimeout(r,20));
  expect(puts).toEqual([{image_backdrop:'dark'}]);
  expect(getImageBackdrop()).toBe('dark');
  expect(memory.get(backdropKey)).toBe('gray');
  setAccount(null,true,true);
  expect(getImageBackdrop()).toBe('gray');
  chooseImageBackdrop('auto');
  await new Promise(r=>setTimeout(r,10));
  expect(memory.get(backdropKey)).toBe('auto');
  expect(puts.length).toBe(1);
 });

 test('an empty account adopts the browser backdrop, and a missing or invalid remote value keeps the current one',async()=>{
  memory.set(backdropKey,'#ABCDEF');
  const puts:Array<Record<string,unknown>>=[];
  let remote:Record<string,unknown>={theme:null,theme_pair:null,language:null,font:null,image_backdrop:null};
  (globalThis as any).fetch=async(_url:string,init?:any)=>{
   if(!init?.method||init.method==='GET')return jsonResponse({settings:remote});
   const body=JSON.parse(init.body);puts.push(body);return jsonResponse({settings:body});
  };
  setAccount(alice,true,true);
  await new Promise(r=>setTimeout(r,20));
  expect(puts.length).toBe(1);
  expect(puts[0].image_backdrop).toBe('#abcdef');
  expect(getImageBackdrop()).toBe('#abcdef');
  setAccount(null,true,true);
  remote={theme:'paper',theme_pair:null,language:'zh',font:'serif',image_backdrop:'url(javascript:alert(1))'};
  memory.set(backdropKey,'white');
  setAccount(alice,true,true);
  await new Promise(r=>setTimeout(r,20));
  expect(getImageBackdrop()).toBe('white');
 });
});
