import {useEffect,useSyncExternalStore} from 'react';
import {api} from './api';
import {accountState,signInHref} from './account';
import {recordPositiveAction} from './githubSupport';

/** Favorite identity: IEEE by article number; arXiv by internal ID and a pinned version ('latest' from lists). */
export type FavoriteTarget={source:'ieee'|'cnki';paperId:string}|{source:'arxiv';paperId:string;version:number|'latest'};
export type FavoriteState={id:number|null;versions?:Record<string,number>};
const known=new Map<string,FavoriteState>(),fetched=new Set<string>(),listeners=new Set<()=>void>();
let revision=0;
function changed(){revision++;listeners.forEach(listener=>listener());}
function subscribe(listener:()=>void){listeners.add(listener);return()=>{listeners.delete(listener);};}
/** List rows ask about any version of an arXiv paper; the detail page asks about the selected version. */
export function favoriteKey(target:FavoriteTarget){return target.source==='arxiv'&&target.version!=='latest'?`arxiv:${target.paperId}:${target.version}`:`${target.source}:${target.paperId}`;}
export function useFavoriteRevision(){return useSyncExternalStore(subscribe,()=>revision,()=>revision);}
export function favoriteState(target:FavoriteTarget){return known.get(favoriteKey(target));}
export function forgetFavorites(){known.clear();fetched.clear();changed();}

/** Load the saved state of unseen papers for the signed-in reader in chunks of at most 200 keys. */
export function useFavoriteStates(targets:FavoriteTarget[],signedIn:boolean){
 const missing=[...new Set(targets.map(favoriteKey))].filter(key=>!fetched.has(key));
 const missingKey=missing.join(',');
 useEffect(()=>{
  if(!signedIn||!missingKey)return;let active=true;
  const all=missingKey.split(',');
  const chunks:string[][]=[];
  for(let i=0;i<all.length;i+=200)chunks.push(all.slice(i,i+200));
  void Promise.all(chunks.map(chunk=>api('/api/me/favorites/state?keys='+encodeURIComponent(chunk.join(','))))).then(values=>{
   if(!active)return;
   for(const value of values)
    for(const [key,entry] of Object.entries(value.items as Record<string,number|null|{versions:Record<string,number>}>)){
     known.set(key,entry&&typeof entry==='object'?{id:Object.values(entry.versions)[0]??null,versions:entry.versions}:{id:entry});
     fetched.add(key);
    }
   changed();
  }).catch(()=>{/* The buttons stay usable; saving reports its own errors. */});
  return()=>{active=false;};
 },[missingKey,signedIn]);
}

export function isFavorite(state:FavoriteState|undefined){return !!state&&(state.id!==null||!!state.versions&&Object.keys(state.versions).length>0);}

/** Save or remove a favorite. Anonymous readers go to sign-in and come back; nothing is saved on their behalf. */
export async function toggleFavorite(target:FavoriteTarget){
 if(!accountState().user){location.href=signInHref();return;}
 const key=favoriteKey(target),state=known.get(key);
 if(isFavorite(state)){
  const ids=state!.versions?Object.values(state!.versions):[state!.id!];
  await api('/api/me/favorites/remove','POST',{ids});
  for(const [existing,entry] of known){
   if(existing!==key&&!existing.startsWith(`${target.source}:${target.paperId}:`)&&existing!==`${target.source}:${target.paperId}`)continue;
   const versions=entry.versions&&Object.fromEntries(Object.entries(entry.versions).filter(([,id])=>!ids.includes(id)));
   known.set(existing,{id:entry.id!==null&&ids.includes(entry.id)?(versions&&Object.values(versions)[0])??null:entry.id,...(versions?{versions}:{})});
  }
 }else{
  const item=target.source==='arxiv'?{source:'arxiv',paper_id:target.paperId,version:target.version}:{source:target.source,paper_id:target.paperId};
  const value=await api('/api/me/favorites','POST',{items:[item]});
  for(const [saved,id] of Object.entries(value.items as Record<string,number>)){
   known.set(saved,{id});
   fetched.add(saved);
   if(target.source==='arxiv'){const list=known.get(`arxiv:${target.paperId}`);known.set(`arxiv:${target.paperId}`,{id,versions:{...list?.versions,[saved.split(':')[2]]:id}});}
  }
  recordPositiveAction('favorite:'+key);
 }
 changed();
}
