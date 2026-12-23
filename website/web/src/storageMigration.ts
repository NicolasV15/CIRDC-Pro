export type StorageLike=Pick<Storage,'getItem'|'setItem'>;

/**
 * Read `nextKey` from browser storage. When absent or empty and `legacyKey` has a value,
 * silently copy the legacy value into `nextKey` so returning users keep preferences seamlessly.
 */
export function readMigratedStorage(storage:StorageLike|null|undefined,nextKey:string,legacyKey:string):string|null{
 if(!storage)return null;
 try{
  const current=storage.getItem(nextKey);
  if(current!==null&&current!=='')return current;
  const legacy=storage.getItem(legacyKey);
  if(legacy!==null&&legacy!==''){
   try{storage.setItem(nextKey,legacy);}catch{/* Storage may be read-only or full. */}
   return legacy;
  }
  return current;
 }catch{
  return null;
 }
}

export function readMigratedLocalStorage(nextKey:string,legacyKey:string):string|null{
 try{return typeof localStorage==='undefined'?null:readMigratedStorage(localStorage,nextKey,legacyKey);}catch{return null;}
}

export function readMigratedSessionStorage(nextKey:string,legacyKey:string):string|null{
 try{return typeof sessionStorage==='undefined'?null:readMigratedStorage(sessionStorage,nextKey,legacyKey);}catch{return null;}
}
