import assert from 'node:assert/strict';
import {test} from 'node:test';
import fs from 'node:fs';
import vm from 'node:vm';
import {fontSpecs,themeSpecs,themeTokens,contrast,buildThemeCss} from '../src/themeCatalog.ts';
const source=fs.readFileSync(new URL('../themeRuntime.js',import.meta.url),'utf8')
 .replace('/*THEME_CONFIG*/',JSON.stringify(themeSpecs.map(theme=>({...theme,icon:"/assets/favicon-"+theme.id+".svg"}))))
 .replace('/*FONT_CONFIG*/',JSON.stringify(fontSpecs.map(f=>f.id)));
function runtime({dark=false,saved=null,savedPair=null,savedFont=null,blocked=false}:{dark?:boolean;saved?:string|null;savedPair?:string|null;savedFont?:string|null;blocked?:boolean}={}){
 const events=new Map<string,(e:any)=>void>(),mediaEvents=new Map<string,()=>void>(),memory=new Map<string,string>();
 if(saved!==null)memory.set('siftra.ui.theme.v1',saved);
 if(savedPair!==null)memory.set('siftra.ui.theme-pair.v1',savedPair);
 if(savedFont!==null)memory.set('siftra.ui.font.v1',savedFont);
 const icon={href:'',type:''},meta={content:'',name:'theme-color'},root={dataset:{} as Record<string,string>,style:{} as Record<string,string>};
 const document={documentElement:root,title:'123-Paper title',querySelector:(selector:string)=>selector.startsWith('link')?icon:meta,createElement:()=>meta,head:{appendChild:()=>{}}};
 const media={matches:dark,addEventListener:(name:string,fn:()=>void)=>mediaEvents.set(name,fn)};
 const window={matchMedia:()=>media,addEventListener:(name:string,fn:(e:any)=>void)=>events.set(name,fn)} as any;
 const localStorage={getItem:(key:string)=>{if(blocked)throw Error('blocked');return memory.get(key)??null;},setItem:(key:string,value:string)=>{if(blocked)throw Error('blocked');memory.set(key,value);}};
 vm.runInNewContext(source,{window,document,localStorage,Set});return {api:window.SiftraTheme,root,document,meta,icon,media,mediaEvents,events,memory};
}
test('ten palettes keep every normal role and scrollbar readable on intended backgrounds',()=>{
 assert.equal(themeSpecs.length,10);assert.equal(new Set(themeSpecs.map(t=>t.id)).size,10);
 assert.equal(themeSpecs.filter(t=>t.scheme==='light').length,6);
 assert.equal(themeSpecs.filter(t=>t.scheme==='dark').length,4);
 const keys=Object.keys(themeTokens(themeSpecs[0])).sort();
 for(const spec of themeSpecs){const p=themeTokens(spec);assert.deepEqual(Object.keys(p).sort(),keys);assert(contrast(p.text,p.surface)>=4.5,spec.id+' text/surface');assert(contrast(p.accent,p.surface)>=4.5,spec.id+' accent/surface');assert(contrast(p['on-accent'],p.accent)>=4.5,spec.id+' on-accent/accent');assert(contrast(p['on-accent'],p['accent-hover'])>=4.5,spec.id+' on-accent/accent-hover');assert(contrast(p['border-strong'],p.surface)>=3,spec.id+' border-strong/surface');
  assert(contrast(p['scrollbar-thumb'],p['scrollbar-track'])>=3,spec.id+' scrollbar-thumb/track');
  assert(contrast(p['scrollbar-thumb'],p.surface)>=3,spec.id+' scrollbar-thumb/surface');
  assert(contrast(p['scrollbar-thumb'],p.bg)>=3,spec.id+' scrollbar-thumb/bg');
  for(const role of ['muted','faint'])for(const background of ['bg','surface','surface-alt','hover','selected','success-bg','warning-bg','error-bg','info-bg'])assert(contrast(p[role],p[background])>=4.5,spec.id+' '+role+' / '+background);
  for(const state of ['success','warning','error','info'])assert(contrast(p[state+'-fg'],p[state+'-bg'])>=4.5,spec.id+' '+state);
 }
 assert(buildThemeCss().includes(':root:not([data-theme])'));assert(buildThemeCss().includes('.swatch-graphite'));assert(buildThemeCss().includes('.swatch-forest'));
});
test('first paint defaults to system pair and serif font; valid preferences restore and invalid values are rejected',()=>{
 for(const dark of [false,true]){const r=runtime({dark});assert.equal(r.root.dataset.theme,dark?'graphite':'plain-white');assert.equal(r.root.dataset.themePair,'plain-white:graphite');assert.equal(r.root.dataset.font,'serif');assert.equal(r.api.getSnapshot(),'system/'+r.root.dataset.theme);assert.equal(r.api.getPairSnapshot(),'plain-white:graphite');assert.equal(r.api.getFontSnapshot(),'serif');assert.equal(r.document.title,'123-Paper title');assert.equal(r.icon.href,'/assets/favicon-'+r.root.dataset.theme+'.svg');assert.equal(r.icon.type,'image/svg+xml');}
 const restored=runtime({dark:true,saved:'system',savedPair:'paper:espresso',savedFont:'sans'});assert.equal(restored.root.dataset.theme,'espresso');assert.equal(restored.root.style.colorScheme,'dark');assert.equal(restored.root.dataset.font,'sans');
 const invalid=runtime({saved:'url(javascript:bad)',savedPair:'graphite:paper',savedFont:'comic-sans'});assert.equal(invalid.root.dataset.theme,'plain-white');assert.equal(invalid.api.getPairSnapshot(),'plain-white:graphite');assert.equal(invalid.root.dataset.font,'serif');
});
test('system mode follows custom light/dark pair; fixed themes ignore OS changes; font switching notifies independently',()=>{
 const r=runtime();let count=0,fontCount=0;const stop=r.api.subscribe(()=>count++);const stopFont=r.api.subscribeFont(()=>fontCount++);
 r.api.setPair('slate:forest');assert.equal(r.root.dataset.theme,'slate');assert.equal(r.memory.get('siftra.ui.theme-pair.v1'),'slate:forest');
 r.media.matches=true;r.mediaEvents.get('change')!();assert.equal(r.root.dataset.theme,'forest');
 r.api.setPreference('midnight');assert.equal(r.memory.get('siftra.ui.theme.v1'),'midnight');assert.equal(r.meta.content,'#111827');assert.equal(r.icon.href,'/assets/favicon-midnight.svg');
 r.media.matches=false;r.mediaEvents.get('change')!();assert.equal(r.root.dataset.theme,'midnight');
 r.api.setPreference('system');assert.equal(r.root.dataset.theme,'slate');assert.equal(count,4);stop();r.api.setPreference('paper');assert.equal(count,4);
 r.api.setFontPreference('sans');assert.equal(r.root.dataset.font,'sans');assert.equal(r.memory.get('siftra.ui.font.v1'),'sans');assert.equal(fontCount,1);
 r.api.applyAccountFont('system');assert.equal(r.root.dataset.font,'system');assert.equal(r.memory.get('siftra.ui.font.v1'),'sans');assert.equal(fontCount,2);
 r.api.restoreFont();assert.equal(r.root.dataset.font,'sans');assert.equal(fontCount,3);
 stopFont();r.api.setFontPreference('serif');assert.equal(fontCount,3);
});
test('storage events sync anonymous tabs, stay isolated while signed in, and blocked storage preserves memory snapshots across sign-out',()=>{
 const r=runtime();
 r.events.get('storage')!({key:'siftra.ui.theme.v1',newValue:'lavender'});assert.equal(r.root.dataset.theme,'lavender');
 r.events.get('storage')!({key:'siftra.ui.theme-pair.v1',newValue:'sand:espresso'});assert.equal(r.api.getPairSnapshot(),'sand:espresso');
 r.events.get('storage')!({key:'siftra.ui.font.v1',newValue:'system'});assert.equal(r.root.dataset.font,'system');
 // Signed-in mode ignores anonymous storage overwrites, but sign-out restores latest anonymous values.
 r.api.applyAccount('midnight','paper:forest');r.api.applyAccountFont('sans');
 r.memory.set('siftra.ui.theme.v1','paper');r.events.get('storage')!({key:'siftra.ui.theme.v1',newValue:'paper'});
 r.memory.set('siftra.ui.font.v1','serif');r.events.get('storage')!({key:'siftra.ui.font.v1',newValue:'serif'});
 assert.equal(r.root.dataset.theme,'midnight');assert.equal(r.root.dataset.font,'sans');
 r.api.restore();r.api.restoreFont();
 assert.equal(r.root.dataset.theme,'paper');assert.equal(r.root.dataset.font,'serif');
 r.memory.clear();r.events.get('storage')!({key:null});assert.equal(r.api.getSnapshot(),'system/plain-white');assert.equal(r.api.getPairSnapshot(),'plain-white:graphite');assert.equal(r.api.getFontSnapshot(),'serif');
 // Blocked storage preserves anonymous in-memory selections across account sign-in and sign-out.
 const blocked=runtime({blocked:true,dark:true});
 blocked.api.setPair('slate:espresso');blocked.api.setPreference('forest');blocked.api.setFontPreference('sans');
 assert.equal(blocked.root.dataset.theme,'forest');assert.equal(blocked.root.dataset.font,'sans');
 blocked.api.applyAccount('midnight','paper:graphite');blocked.api.applyAccountFont('system');
 assert.equal(blocked.root.dataset.theme,'midnight');assert.equal(blocked.root.dataset.font,'system');
 blocked.api.restore();blocked.api.restoreFont();
 assert.equal(blocked.root.dataset.theme,'forest');assert.equal(blocked.api.getPairSnapshot(),'slate:espresso');assert.equal(blocked.root.dataset.font,'sans');
});
