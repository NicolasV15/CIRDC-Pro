import {useSyncExternalStore} from 'react';
import {api} from './api';
import {resolveLanguagePreference,setLanguage,currentLanguage,type Language} from './i18n';
import type {User} from './types';
import {applyAccountImageBackdrop,getBrowserImageBackdrop,restoreImageBackdrop,setBrowserImageBackdrop,setImageBackdropAccountMode,type ImageBackdrop} from './imageBackdrop';
import {defaultThemePair,type DarkThemeId,type FontPreference,type LightThemeId,type ThemePair,type ThemePreference} from './themeCatalog';
import {readMigratedLocalStorage} from './storageMigration.ts';

/** The signed-in reader shared by the header, favorites and settings pages. */
type State={user:User|null;publicReader:boolean;registration:boolean;syncError:string};
let state:State={user:null,publicReader:false,registration:false,syncError:''};
const listeners=new Set<()=>void>();
function update(next:Partial<State>){state={...state,...next};listeners.forEach(listener=>listener());}
export function useAccount(){return useSyncExternalStore(subscribe,()=>state,()=>state);}
function subscribe(listener:()=>void){listeners.add(listener);return()=>{listeners.delete(listener);};}
export function accountState(){return state;}
export function setAccount(user:User|null,publicReader:boolean,registration:boolean){
 const previous=state.user?.username,previousMustChange=!!state.user?.must_change;
 update({user,publicReader,registration});
 const canSync=!!user&&!user.must_change;
 const wasSyncing=!!previous&&!previousMustChange;
 if(canSync&&(!wasSyncing||previous!==user.username))void startPreferences(user.username);
 else if(!canSync&&wasSyncing)endPreferences();
}

/** A same-site path to return to after signing in; anything else falls back to the home page. */
export function returnPath(value:string|null){return value&&/^\/(?!\/)[^\s\\]*$/.test(value)&&!value.startsWith('/api/')?value:'/';}
export function signInHref(path=location.pathname+location.search){return '/login?next='+encodeURIComponent(path);}

// Theme, system pair, reading font, language and image viewer backdrop follow the account while
// signed in; anonymous browser choices stay isolated and are restored on sign-out.
type SettingsPatch={theme?:ThemePreference;theme_pair?:ThemePair;language?:Language;font?:FontPreference;image_backdrop?:ImageBackdrop};
const accountSyncKey='siftra.ui.account-sync.v1';
const tabId=Math.random().toString(36).slice(2);
let sessionSeq=0;
let peerRefreshSeq=0;
const seenPeerNonces=new Set<string>();
let activeUser:string|null=null;
let phase:'idle'|'loading'|'ready'='idle';
let pendingPatch:SettingsPatch={};
let saving=false;
let syncChannel:BroadcastChannel|null=null;

function browserTheme():ThemePreference{
 return (window.SiftraTheme?.getBrowserPreference?.()||(window.SiftraTheme?.getSnapshot()||'system/plain-white').split('/')[0]||'system') as ThemePreference;
}
function browserPair():ThemePair{
 return (window.SiftraTheme?.getBrowserPair?.()||window.SiftraTheme?.getPairSnapshot?.()||defaultThemePair) as ThemePair;
}
function browserFont():FontPreference{
 return (window.SiftraTheme?.getBrowserFont?.()||window.SiftraTheme?.getFontSnapshot?.()||'serif') as FontPreference;
}
function storedLanguage(){return resolveLanguagePreference(readMigratedLocalStorage('siftra.ui.language','cirdc.ui.language'));}

function applyRemoteSettings(settings:SettingsPatch,skipPending:boolean){
 const hasPendingTheme=skipPending&&'theme' in pendingPatch;
 const hasPendingPair=skipPending&&'theme_pair' in pendingPatch;
 const hasPendingFont=skipPending&&'font' in pendingPatch;
 const hasPendingLanguage=skipPending&&'language' in pendingPatch;
 const hasPendingBackdrop=skipPending&&'image_backdrop' in pendingPatch;
 const remotePair=!hasPendingPair&&settings.theme_pair?settings.theme_pair:undefined;
 if(!hasPendingTheme&&settings.theme)window.SiftraTheme?.applyAccount(settings.theme,remotePair);
 else if(remotePair)window.SiftraTheme?.applyAccountPair?.(remotePair);
 if(!hasPendingFont&&settings.font)window.SiftraTheme?.applyAccountFont(settings.font);
 if(!hasPendingLanguage&&settings.language)setLanguage(settings.language,false);
 if(!hasPendingBackdrop&&settings.image_backdrop)applyAccountImageBackdrop(settings.image_backdrop);
}

function broadcastAccountSync(username:string){
 const payload={user:username,tabId,ts:Date.now(),nonce:Math.random().toString(36).slice(2)};
 try{syncChannel?.postMessage(payload);}catch{/* BroadcastChannel is optional. */}
 try{localStorage.setItem(accountSyncKey,JSON.stringify(payload));}catch{/* Storage may be blocked. */}
}

async function refreshFromPeer(seq:number){
 const req=++peerRefreshSeq;
 try{
  const {settings}=await api('/api/me/settings');
  if(seq!==sessionSeq||req!==peerRefreshSeq||phase!=='ready')return;
  applyRemoteSettings(settings||{},true);
 }catch{/* Peer refresh is best-effort; keep current view. */}
}

function handlePeerSignal(raw:unknown){
 if(!activeUser||phase!=='ready'||saving||Object.keys(pendingPatch).length>0)return;
 let data:any=raw;
 if(typeof raw==='string'){try{data=JSON.parse(raw);}catch{return;}}
 if(!data||typeof data!=='object'||data.tabId===tabId||data.user!==activeUser)return;
 if(typeof data.nonce==='string'&&data.nonce){
  if(seenPeerNonces.has(data.nonce))return;
  seenPeerNonces.add(data.nonce);
  if(seenPeerNonces.size>64){const oldest=seenPeerNonces.values().next().value;if(oldest)seenPeerNonces.delete(oldest);}
 }
 void refreshFromPeer(sessionSeq);
}

if(typeof BroadcastChannel!=='undefined'){
 try{
  syncChannel=new BroadcastChannel('siftra.account.settings.v1');
  syncChannel.onmessage=event=>handlePeerSignal(event.data);
 }catch{syncChannel=null;}
}
if(typeof window!=='undefined'&&typeof window.addEventListener==='function'){
 window.addEventListener('storage',event=>{
  if(event.key===accountSyncKey&&event.newValue)handlePeerSignal(event.newValue);
 });
}

async function flushSaves(seq:number){
 if(saving||phase!=='ready'||seq!==sessionSeq)return;
 saving=true;
 try{
  while(seq===sessionSeq&&phase==='ready'){
   const keys=Object.keys(pendingPatch) as Array<keyof SettingsPatch>;
   if(keys.length===0)break;
   const batch:SettingsPatch={...pendingPatch};
   pendingPatch={};
   try{
    await api('/api/me/settings','PUT',batch);
    if(seq!==sessionSeq)return;
    update({syncError:''});
    if(activeUser)broadcastAccountSync(activeUser);
   }catch{
    if(seq!==sessionSeq)return;
    update({syncError:'偏好未能保存到账户，本次更改仅在当前页面生效。'});
   }
  }
 }finally{
  if(seq===sessionSeq)saving=false;
 }
}

function queueAccountPatch(patch:SettingsPatch){
 peerRefreshSeq+=1;
 pendingPatch={...pendingPatch,...patch};
 if(phase==='ready')void flushSaves(sessionSeq);
}

async function startPreferences(username:string){
 sessionSeq+=1;
 const seq=sessionSeq;
 activeUser=username;
 phase='loading';
 pendingPatch={};
 saving=false;
 const initialBrowser:SettingsPatch={
  theme:browserTheme(),
  theme_pair:browserPair(),
  language:currentLanguage(),
  font:browserFont(),
  image_backdrop:getBrowserImageBackdrop(),
 };
 window.SiftraTheme?.setAccountMode?.(true);
 setImageBackdropAccountMode(true);
 try{
  const {settings}=await api('/api/me/settings');
  if(seq!==sessionSeq)return;
  phase='ready';
  const empty=!settings.theme&&!settings.theme_pair&&!settings.language&&!settings.font&&!settings.image_backdrop;
  if(empty){
   pendingPatch={...initialBrowser,...pendingPatch};
   await flushSaves(seq);
   return;
  }
  applyRemoteSettings(settings,true);
  update({syncError:''});
  if(Object.keys(pendingPatch).length>0)await flushSaves(seq);
 }catch{
  if(seq!==sessionSeq)return;
  phase='ready';
  update({syncError:'暂时无法读取账户偏好，当前使用此浏览器的设置。'});
  if(Object.keys(pendingPatch).length>0)await flushSaves(seq);
 }
}

function endPreferences(){
 sessionSeq+=1;
 activeUser=null;
 phase='idle';
 pendingPatch={};
 saving=false;
 window.SiftraTheme?.restore();
 window.SiftraTheme?.restoreFont();
 restoreImageBackdrop();
 setLanguage(storedLanguage(),false);
 update({syncError:''});
}

function inAccountSession(){return activeUser!==null&&(phase==='loading'||phase==='ready');}

export function chooseTheme(value:ThemePreference){
 if(inAccountSession()){window.SiftraTheme?.applyAccount(value);queueAccountPatch({theme:value});}
 else window.SiftraTheme?.setPreference(value);
}
export function chooseThemePair(light:LightThemeId,dark:DarkThemeId){
 const pair=`${light}:${dark}` as ThemePair;
 if(inAccountSession()){window.SiftraTheme?.applyAccountPair?.(pair);queueAccountPatch({theme_pair:pair});}
 else window.SiftraTheme?.setPair?.(pair);
}
export function chooseFont(value:FontPreference){
 if(inAccountSession()){window.SiftraTheme?.applyAccountFont(value);queueAccountPatch({font:value});}
 else window.SiftraTheme?.setFontPreference(value);
}
export function chooseLanguage(value:Language){
 if(inAccountSession()){setLanguage(value,false);queueAccountPatch({language:value});}
 else setLanguage(value);
}
export function chooseImageBackdrop(value:ImageBackdrop){
 if(inAccountSession()){applyAccountImageBackdrop(value);queueAccountPatch({image_backdrop:value});}
 else setBrowserImageBackdrop(value);
}
export function dismissSyncError(){update({syncError:''});}
