// Image viewer backdrop preference: presets, a theme-following mode and any custom `#rrggbb`.
// Pure helpers run under Node tests; the store reads `localStorage` and the document only when called.
import {useSyncExternalStore} from 'react';
import {readMigratedLocalStorage} from './storageMigration.ts';

export type ImageBackdrop='auto'|'white'|'gray'|'dark'|`#${string}`;
export type BackdropPreset='white'|'gray'|'dark';
export type BackdropTone='light'|'dark';
/** `key` selects the stylesheet rules; `vars` are inline overrides used by `auto` and custom colours. */
export type BackdropPalette={key:BackdropPreset|'custom';bg:string;mat:string;tone:BackdropTone;vars:Record<string,string>};
export type ThemeBackdropContext={bg:string;scheme:BackdropTone};

export const defaultImageBackdrop:ImageBackdrop='white';
export const defaultCustomBackdrop='#2e3a48';
export const backdropPresets:Record<BackdropPreset,{bg:string;mat:string;tone:BackdropTone}>={
 white:{bg:'#ffffff',mat:'#ffffff',tone:'light'},
 gray:{bg:'#e6e7ea',mat:'#e6e7ea',tone:'light'},
 dark:{bg:'#0c0d10',mat:'#24272d',tone:'dark'},
};
const valuePattern=/^(auto|white|gray|dark|#[0-9a-f]{6})$/;
const storageKey='siftra.image-viewer.backdrop',legacyStorageKey='cirdc.image-viewer.backdrop',customKey='siftra.image-viewer.backdrop-custom',legacyCustomKey='cirdc.image-viewer.backdrop-custom';
// Text colours used on custom backgrounds; picking the tone with the higher contrast keeps every colour readable.
// Pure black and white guarantee at least 4.58:1 against any background (WCAG AA for normal text).
const softInk='#0b0d12',lightInk='#000000',darkInk='#ffffff';

/** Lower-cases and validates a stored or remote value; anything else is `null`. */
export function normalizeImageBackdrop(value:unknown):ImageBackdrop|null{
 if(typeof value!=='string')return null;
 const text=value.trim().toLowerCase();
 return valuePattern.test(text)?text as ImageBackdrop:null;
}
export function isCustomBackdrop(value:unknown):value is `#${string}`{return typeof value==='string'&&/^#[0-9a-f]{6}$/.test(value);}

/** `#rgb`, `#rrggbb` or `rgb()/rgba()` to lower-case `#rrggbb`; transparency is ignored. */
export function parseColor(value:string|null|undefined):string|null{
 const text=(value||'').trim().toLowerCase();
 let match=text.match(/^#([0-9a-f]{3})$/);
 if(match)return '#'+match[1].split('').map(c=>c+c).join('');
 match=text.match(/^#([0-9a-f]{6})(?:[0-9a-f]{2})?$/);
 if(match)return '#'+match[1];
 match=text.match(/^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/);
 if(match)return '#'+match.slice(1,4).map(n=>Math.round(Math.min(255,Math.max(0,Number(n)))).toString(16).padStart(2,'0')).join('');
 return null;
}
function channels(hex:string){const n=Number.parseInt(hex.slice(1),16);return [(n>>16)&255,(n>>8)&255,n&255];}
/** WCAG 2 relative luminance of a `#rrggbb` colour, 0 (black) to 1 (white). */
export function relativeLuminance(hex:string){
 const [r,g,b]=channels(parseColor(hex)||'#000000').map(v=>{const c=v/255;return c<=0.04045?c/12.92:((c+0.055)/1.055)**2.4;});
 return 0.2126*r+0.7152*g+0.0722*b;
}
export function contrastRatio(a:string,b:string){const x=relativeLuminance(a),y=relativeLuminance(b);return (Math.max(x,y)+0.05)/(Math.min(x,y)+0.05);}
/** Light backgrounds get dark controls; the switch sits where black and white text have equal contrast (about L 0.18). */
export function backdropTone(hex:string):BackdropTone{return contrastRatio(hex,lightInk)>=contrastRatio(hex,darkInk)?'light':'dark';}

function rgba(hex:string,alpha:number){const [r,g,b]=channels(hex);return `rgba(${r},${g},${b},${alpha})`;}
function customPalette(hex:string):BackdropPalette{
 const tone=backdropTone(hex),light=tone==='light';
 // Softer greys are used only where they still reach 4.5:1 on this background.
 const readable=(preferred:string,fallback:string)=>contrastRatio(hex,preferred)>=4.5?preferred:fallback;
 const ink=light?readable(softInk,lightInk):darkInk;
 return {key:'custom',bg:hex,mat:hex,tone,vars:{
  '--viewer-bg':hex,'--viewer-mat':hex,
  '--viewer-ink':ink,'--viewer-muted':readable(light?'#343a46':'#d5d9e0',ink),'--viewer-caption':readable(light?'#161a22':'#eef0f4',ink),
  '--viewer-top-scrim':`linear-gradient(${rgba(hex,.95)} 0,${rgba(hex,.7)} 60%,${rgba(hex,0)})`,
  '--viewer-bottom-scrim':`linear-gradient(${rgba(hex,0)},${rgba(hex,.7)} 40%,${rgba(hex,.95)})`,
 }};
}
/** The colours and control tone for a preference; `auto` follows the page theme background. */
export function resolveBackdropPalette(value:ImageBackdrop,theme:Partial<ThemeBackdropContext>={}):BackdropPalette{
 if(value==='white'||value==='gray'||value==='dark')return {key:value,...backdropPresets[value],vars:{}};
 if(value==='auto'){
  const bg=parseColor(theme.bg);
  if(bg)return customPalette(bg);
  const preset=theme.scheme==='dark'?'dark':'white';
  return {key:preset,...backdropPresets[preset],vars:{}};
 }
 const hex=parseColor(value);
 return hex?customPalette(hex):{key:'white',...backdropPresets.white,vars:{}};
}

// Store: browser choice in localStorage; while signed in the account value overrides it in memory.
const listeners=new Set<()=>void>();
let accountMode=false,accountValue:ImageBackdrop|null=null,accountCustom:`#${string}`|null=null;
let browserFallback:ImageBackdrop|null=null,browserCustomFallback:`#${string}`|null=null;
function emit(){listeners.forEach(listener=>listener());}
function write(key:string,value:string){try{localStorage.setItem(key,value);return true;}catch{return false;}}
export function getBrowserImageBackdrop():ImageBackdrop{
 if(browserFallback)return browserFallback;
 return normalizeImageBackdrop(readMigratedLocalStorage(storageKey,legacyStorageKey))||defaultImageBackdrop;
}
export function getImageBackdrop():ImageBackdrop{return accountMode&&accountValue?accountValue:getBrowserImageBackdrop();}
/** The last custom colour, so “Custom” can be re-applied with one click. */
export function getCustomBackdrop():`#${string}`{
 const current=getImageBackdrop();if(isCustomBackdrop(current))return current;
 if(accountMode&&accountCustom)return accountCustom;
 if(browserCustomFallback)return browserCustomFallback;
 const saved=normalizeImageBackdrop(readMigratedLocalStorage(customKey,legacyCustomKey));
 return isCustomBackdrop(saved)?saved:defaultCustomBackdrop as `#${string}`;
}
function rememberBrowserCustom(value:ImageBackdrop){
 if(!isCustomBackdrop(value))return;
 browserCustomFallback=write(customKey,value)?null:value;
}
export function setBrowserImageBackdrop(value:ImageBackdrop){
 const next=normalizeImageBackdrop(value);if(!next)return;
 rememberBrowserCustom(next);
 browserFallback=write(storageKey,next)?null:next;
 emit();
}
/** Entering account mode starts from the browser choice until the account answers. */
export function setImageBackdropAccountMode(active:boolean){
 accountMode=active;accountValue=active?getBrowserImageBackdrop():null;
 if(!active)accountCustom=null;
 emit();
}
export function applyAccountImageBackdrop(value:unknown){
 const next=normalizeImageBackdrop(value);if(!next)return;
 accountMode=true;accountValue=next;
 if(isCustomBackdrop(next))accountCustom=next;
 emit();
}
export function restoreImageBackdrop(){accountMode=false;accountValue=null;accountCustom=null;emit();}
export function subscribeImageBackdrop(listener:()=>void){listeners.add(listener);return()=>{listeners.delete(listener);};}
if(typeof window!=='undefined'&&typeof window.addEventListener==='function'){
 window.addEventListener('storage',event=>{if(event.key===storageKey||event.key===null)emit();});
}
export function useImageBackdrop(){return useSyncExternalStore(subscribeImageBackdrop,getImageBackdrop,getImageBackdrop);}

// Page theme context for `auto`: background colour and light/dark scheme of the root element.
function themeSnapshot(){
 if(typeof document==='undefined')return 'light|';
 const root=document.documentElement;let bg='',scheme=root.style.colorScheme||'';
 try{const style=getComputedStyle(root);bg=style.getPropertyValue('--theme-bg').trim();scheme=scheme||style.colorScheme||'';}catch{/* no layout */}
 return (scheme.includes('dark')?'dark':'light')+'|'+bg;
}
function subscribeTheme(listener:()=>void){
 if(typeof MutationObserver==='undefined'||typeof document==='undefined')return()=>{};
 const observer=new MutationObserver(listener);
 observer.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme','data-theme-pair','style','class']});
 return()=>observer.disconnect();
}
export function useThemeBackdropContext():ThemeBackdropContext{
 const snapshot=useSyncExternalStore(subscribeTheme,themeSnapshot,themeSnapshot);
 const [scheme,bg]=snapshot.split('|') as [BackdropTone,string];
 return {scheme,bg};
}
