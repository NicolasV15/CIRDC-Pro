import assert from 'node:assert/strict';
import {test} from 'node:test';
import fs from 'node:fs';
import vm from 'node:vm';
import {fontSpecs,themeSpecs} from '../src/themeCatalog.ts';
import {readMigratedStorage} from '../src/storageMigration.ts';
import {ResourceFlow,clientIdKey} from '../src/resourceRecovery.ts';
import {isSupported,readNudge,supportStorageKeys} from '../src/githubSupport.ts';
import {loadReaderLayout,readerLayoutPreference} from '../src/readerLayout.ts';

function memoryStorage(initial:Record<string,string>={},options:{readonly?:boolean;blocked?:boolean}={}){
 const map=new Map<string,string>(Object.entries(initial));
 return {
  map,
  getItem:(key:string)=>{if(options.blocked)throw Error('blocked');return map.get(key)??null;},
  setItem:(key:string,value:string)=>{if(options.blocked||options.readonly)throw Error('readonly');map.set(key,String(value));},
  removeItem:(key:string)=>{map.delete(key);},
  clear:()=>{map.clear();},
 };
}

const themeSource=fs.readFileSync(new URL('../themeRuntime.js',import.meta.url),'utf8')
 .replace('/*THEME_CONFIG*/',JSON.stringify(themeSpecs.map(theme=>({...theme,icon:'/assets/favicon-'+theme.id+'.svg'}))))
 .replace('/*FONT_CONFIG*/',JSON.stringify(fontSpecs.map(f=>f.id)));

function runThemeRuntime(initial:Record<string,string>,{dark=false,readonly=false}:{dark?:boolean;readonly?:boolean}={}){
 const storage=memoryStorage(initial,{readonly});
 const icon={href:'',type:''},meta={content:'',name:'theme-color'},root={dataset:{} as Record<string,string>,style:{} as Record<string,string>};
 const document={documentElement:root,title:'Siftra',querySelector:(selector:string)=>selector.startsWith('link')?icon:meta,createElement:()=>meta,head:{appendChild:()=>{}}};
 const media={matches:dark,addEventListener:()=>{}};
 const window={matchMedia:()=>media,addEventListener:()=>{}} as any;
 vm.runInNewContext(themeSource,{window,document,localStorage:storage,Set});
 return {api:window.SiftraTheme,root,storage};
}

test('readMigratedStorage copies legacy cirdc.* value to siftra.* only when new key is missing or empty',()=>{
 const storage=memoryStorage({'cirdc.example':'legacy-val'});
 assert.equal(readMigratedStorage(storage,'siftra.example','cirdc.example'),'legacy-val');
 assert.equal(storage.map.get('siftra.example'),'legacy-val');

 // Existing non-empty siftra.* key wins over legacy value without overwriting.
 const both=memoryStorage({'siftra.example':'new-val','cirdc.example':'legacy-val'});
 assert.equal(readMigratedStorage(both,'siftra.example','cirdc.example'),'new-val');
 assert.equal(both.map.get('siftra.example'),'new-val');

 // Empty siftra.* key falls back to legacy and migrates silently.
 const emptyNew=memoryStorage({'siftra.example':'','cirdc.example':'legacy-val'});
 assert.equal(readMigratedStorage(emptyNew,'siftra.example','cirdc.example'),'legacy-val');
 assert.equal(emptyNew.map.get('siftra.example'),'legacy-val');

 // Read-only storage still returns legacy value without throwing.
 const readonly=memoryStorage({'cirdc.example':'legacy-val'},{readonly:true});
 assert.equal(readMigratedStorage(readonly,'siftra.example','cirdc.example'),'legacy-val');

 // Blocked storage fails gracefully to null.
 const blocked=memoryStorage({'cirdc.example':'legacy-val'},{blocked:true});
 assert.equal(readMigratedStorage(blocked,'siftra.example','cirdc.example'),null);
});

test('themeRuntime silently migrates cirdc.ui.theme.v1, cirdc.ui.theme-pair.v1 and cirdc.ui.font.v1',()=>{
 const migrated=runThemeRuntime({
  'cirdc.ui.theme.v1':'midnight',
  'cirdc.ui.theme-pair.v1':'paper:espresso',
  'cirdc.ui.font.v1':'sans',
 });
 assert.equal(migrated.root.dataset.theme,'midnight');
 assert.equal(migrated.api.getSnapshot(),'midnight/midnight');
 assert.equal(migrated.api.getPairSnapshot(),'paper:espresso');
 assert.equal(migrated.api.getFontSnapshot(),'sans');
 assert.equal(migrated.storage.map.get('siftra.ui.theme.v1'),'midnight');
 assert.equal(migrated.storage.map.get('siftra.ui.theme-pair.v1'),'paper:espresso');
 assert.equal(migrated.storage.map.get('siftra.ui.font.v1'),'sans');

 // System preference with migrated theme pair applies the migrated dark theme in dark mode.
 const systemPair=runThemeRuntime({
  'cirdc.ui.theme.v1':'system',
  'cirdc.ui.theme-pair.v1':'slate:forest',
 },{dark:true});
 assert.equal(systemPair.root.dataset.theme,'forest');
 assert.equal(systemPair.storage.map.get('siftra.ui.theme.v1'),'system');
 assert.equal(systemPair.storage.map.get('siftra.ui.theme-pair.v1'),'slate:forest');

 // Existing siftra.* values take precedence over legacy cirdc.* keys.
 const existing=runThemeRuntime({
  'siftra.ui.theme.v1':'lavender',
  'cirdc.ui.theme.v1':'midnight',
  'siftra.ui.theme-pair.v1':'sand:graphite',
  'cirdc.ui.theme-pair.v1':'paper:espresso',
  'siftra.ui.font.v1':'system',
  'cirdc.ui.font.v1':'sans',
 });
 assert.equal(existing.root.dataset.theme,'lavender');
 assert.equal(existing.api.getPairSnapshot(),'sand:graphite');
 assert.equal(existing.api.getFontSnapshot(),'system');
 assert.equal(existing.storage.map.get('siftra.ui.theme.v1'),'lavender');
 assert.equal(existing.storage.map.get('siftra.ui.theme-pair.v1'),'sand:graphite');

 // Read-only storage still applies legacy theme and pair without failing.
 const readonly=runThemeRuntime({
  'cirdc.ui.theme.v1':'forest',
  'cirdc.ui.theme-pair.v1':'paper:espresso',
 },{readonly:true});
 assert.equal(readonly.root.dataset.theme,'forest');
 assert.equal(readonly.api.getPairSnapshot(),'paper:espresso');
});

test('ResourceFlow silently migrates cirdc.client-id to siftra.client-id without changing client identity',async()=>{
 const originalLocal=Object.getOwnPropertyDescriptor(globalThis,'localStorage');
 const originalSession=Object.getOwnPropertyDescriptor(globalThis,'sessionStorage');
 try{
  const legacyId='legacy-client-id-1234';
  const local=memoryStorage({'cirdc.client-id':legacyId});
  const session=memoryStorage();
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:local});
  Object.defineProperty(globalThis,'sessionStorage',{configurable:true,value:session});
  const bodies:any[]=[];
  const flow=new ResourceFlow('/api/content/100','content',async(_path,_method,data)=>{
   bodies.push(data);
   return {request_id:'b'.repeat(32)};
  });
  await flow.submit();
  assert.equal(bodies[0].client_id,legacyId);
  assert.equal(local.map.get(clientIdKey),legacyId);

  // When siftra.client-id is already present, it is preferred over cirdc.client-id.
  const localBoth=memoryStorage({'siftra.client-id':'siftra-id-9999','cirdc.client-id':legacyId});
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:localBoth});
  const flow2=new ResourceFlow('/api/content/101','pdf',async(_path,_method,data)=>{
   bodies.push(data);
   return {request_id:'c'.repeat(32)};
  });
  await flow2.submit();
  assert.equal(bodies[1].client_id,'siftra-id-9999');
  assert.equal(localBoth.map.get(clientIdKey),'siftra-id-9999');
 }finally{
  if(originalLocal)Object.defineProperty(globalThis,'localStorage',originalLocal);else Reflect.deleteProperty(globalThis,'localStorage');
  if(originalSession)Object.defineProperty(globalThis,'sessionStorage',originalSession);else Reflect.deleteProperty(globalThis,'sessionStorage');
 }
});

test('GitHub support and reader layout migrate legacy cirdc.* storage keys silently',()=>{
 const ghStorage=memoryStorage({
  'cirdc.github.supported':'1',
  'cirdc.github.nudge':JSON.stringify({count:2,snoozeUntil:0,dismissed:true}),
 });
 assert.equal(isSupported(ghStorage),true);
 assert.equal(ghStorage.map.get(supportStorageKeys.supported),'1');
 assert.deepEqual(readNudge(ghStorage),{count:2,snoozeUntil:0,dismissed:true});
 assert.equal(ghStorage.map.get(supportStorageKeys.nudge),JSON.stringify({count:2,snoozeUntil:0,dismissed:true}));

 const originalLocal=Object.getOwnPropertyDescriptor(globalThis,'localStorage');
 try{
  const layoutStorage=memoryStorage({'cirdc.reader.layout.v1':JSON.stringify({pageWidth:1600,tocWidth:240,infoWidth:200,infoOpen:false,fontScale:115})});
  Object.defineProperty(globalThis,'localStorage',{configurable:true,value:layoutStorage});
  const loaded=loadReaderLayout();
  assert.equal(loaded.pageWidth,1600);
  assert.equal(loaded.infoOpen,false);
  assert.equal(loaded.fontScale,115);
  assert.ok(layoutStorage.map.get(readerLayoutPreference));
 }finally{
  if(originalLocal)Object.defineProperty(globalThis,'localStorage',originalLocal);else Reflect.deleteProperty(globalThis,'localStorage');
 }
});
