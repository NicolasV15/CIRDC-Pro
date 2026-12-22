import {useEffect,useState,useSyncExternalStore} from 'react';
import {fetchStarCount,githubRepo,isSupported,readCachedStars,supportChangeEvent,supportStorageKeys} from './githubSupport';

export const repository=githubRepo();
function subscribe(listener:()=>void){
 const storage=(event:StorageEvent)=>{if(event.key===null||Object.values(supportStorageKeys).includes(event.key as never))listener();};
 window.addEventListener(supportChangeEvent,listener);window.addEventListener('storage',storage);
 return()=>{window.removeEventListener(supportChangeEvent,listener);window.removeEventListener('storage',storage);};
}
/** Whether this browser followed a "Star on GitHub" link; shared by the header, dialog and nudge. */
export function useSupported(){return useSyncExternalStore(subscribe,()=>isSupported(),()=>false);}
let pending:Promise<number|null>|null=null;
/** Star count or null. One request per page load at most; failures stay silent and hide the number. */
export function useStarCount(){
 const [count,setCount]=useState<number|null>(()=>readCachedStars(repository));
 useEffect(()=>{
  let active=true;
  // `pending` only joins an in-flight request; a later mount reads the (possibly newer) cache again.
  pending??=fetchStarCount(repository).finally(()=>{pending=null;});
  void pending.then(value=>{if(active&&value!==null)setCount(value);});
  return()=>{active=false;};
 },[]);
 return count;
}
