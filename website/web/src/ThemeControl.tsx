import {useEffect,useRef,useState,useSyncExternalStore} from 'react';
import {defaultThemePair,fontSpecs,themeSpecs,type DarkThemeId,type FontPreference,type LightThemeId,type ThemeId,type ThemePair,type ThemePreference} from './themeCatalog';
import Icon from './Icon';
import {t,useLanguage} from './i18n';
import {chooseFont,chooseTheme,chooseThemePair,dismissSyncError,useAccount} from './account';
import ImageBackdropPicker from './ImageBackdropPicker';
declare global{interface Window{SiftraTheme?:{
 getSnapshot:()=>string;getPairSnapshot?:()=>ThemePair;
 getBrowserPreference?:()=>ThemePreference;getBrowserPair?:()=>ThemePair;getBrowserFont?:()=>FontPreference;
 setAccountMode?:(active:boolean)=>void;
 setPreference:(value:ThemePreference)=>void;setPair?:(value:ThemePair)=>void;
 applyAccount:(value:string,pairValue?:string)=>void;applyAccountPair?:(value:string)=>void;
 restore:()=>void;subscribe:(listener:()=>void)=>()=>void;
 getFontSnapshot:()=>FontPreference;setFontPreference:(value:FontPreference)=>void;applyAccountFont:(value:string)=>void;restoreFont:()=>void;subscribeFont:(listener:()=>void)=>()=>void;
}}}
const subscribe=(listener:()=>void)=>window.SiftraTheme?.subscribe(listener)||(()=>{});
const getSnapshot=()=>window.SiftraTheme?.getSnapshot()||'system/plain-white';
const getPairSnapshot=():ThemePair=>window.SiftraTheme?.getPairSnapshot?.()||defaultThemePair;
const subscribeFont=(listener:()=>void)=>window.SiftraTheme?.subscribeFont(listener)||(()=>{});
const getFontSnapshot=():FontPreference=>window.SiftraTheme?.getFontSnapshot()||'serif';
const lightThemes=themeSpecs.filter(theme=>theme.scheme==='light');
const darkThemes=themeSpecs.filter(theme=>theme.scheme==='dark');
function themeLabel(theme:typeof themeSpecs[number],language:'zh'|'en'){return language==='en'?theme.english:theme.name;}
/** Theme cards shared by the appearance dialog and the account settings page. */
export function ThemeChoices({snapshot}:{snapshot:string}){
 const language=useLanguage(),pair=useThemePairSnapshot(),[preference,effective]=snapshot.split('/');
 const [pairLight,pairDark]=pair.split(':') as [LightThemeId,DarkThemeId];
 const isSystem=preference==='system';
 const effectiveTheme=themeSpecs.find(theme=>theme.id===effective)||themeSpecs.find(theme=>theme.id==='plain-white')||themeSpecs[0];
 const lightChoice=themeSpecs.find(theme=>theme.id===pairLight)||lightThemes[0];
 const darkChoice=themeSpecs.find(theme=>theme.id===pairDark)||darkThemes[0];
 const renderCard=(theme:typeof themeSpecs[number])=>{
  const isLight=theme.scheme==='light';
  const selected=isSystem?(isLight?pairLight===theme.id:pairDark===theme.id):preference===theme.id;
  const onSelect=()=>isSystem
   ?chooseThemePair(isLight?theme.id as LightThemeId:pairLight,isLight?pairDark:theme.id as DarkThemeId)
   :chooseTheme(theme.id);
  return <button type="button" className="theme-card" key={theme.id} data-theme-choice={theme.id} aria-pressed={selected} onClick={onSelect}>
   <span className={'theme-swatch swatch-'+theme.id} aria-hidden="true"><span className="theme-swatch-panel"><i/><b/><b/></span><span className="theme-swatch-accent"/></span>
   <span className="theme-card-label"><strong>{themeLabel(theme,language)}</strong><span className="theme-card-check" aria-hidden="true">{selected&&<Icon name="check"/>}</span></span>
  </button>;
 };
 return <div className="theme-choices" role="group" aria-label={t('选择主题')}>
   <label className={'theme-system-toggle'+(isSystem?' is-checked':'')}>
    <input type="checkbox" checked={isSystem} onChange={e=>chooseTheme(e.target.checked?'system':(effectiveTheme.id as ThemeId))}/>
    <span className="theme-system-copy">
     <strong>{t('跟随系统自动切换浅色 / 深色')}</strong>
     <small>{isSystem
      ?t('浅色 {light} · 深色 {dark}（当前：{current}）',{light:themeLabel(lightChoice,language),dark:themeLabel(darkChoice,language),current:themeLabel(effectiveTheme,language)})
      :t('当前固定：{theme}',{theme:themeLabel(effectiveTheme,language)})}</small>
    </span>
   </label>
   <div className="theme-group">
    <div className="theme-group-head">
     <p className="theme-group-label">{t(isSystem?'浅色主题 · 系统浅色时使用':'浅色主题')}</p>
     {isSystem&&effectiveTheme.scheme==='light'&&<span className="theme-group-active">{t('当前生效')}</span>}
    </div>
    <div className="theme-card-grid">{lightThemes.map(renderCard)}</div>
   </div>
   <div className="theme-group">
    <div className="theme-group-head">
     <p className="theme-group-label">{t(isSystem?'深色主题 · 系统深色时使用':'深色主题')}</p>
     {isSystem&&effectiveTheme.scheme==='dark'&&<span className="theme-group-active">{t('当前生效')}</span>}
    </div>
    <div className="theme-card-grid theme-card-grid-dark">{darkThemes.map(renderCard)}</div>
   </div>
  </div>;
}
/** Reading font presets shared by the appearance dialog and the account settings page. */
export function FontChoices({font}:{font:FontPreference}){
 const language=useLanguage();
 return <div className="font-card-grid" role="group" aria-label={t('选择阅读字体')}>
  {fontSpecs.map(item=><button type="button" className="font-card" key={item.id} data-font-choice={item.id} aria-pressed={font===item.id} onClick={()=>chooseFont(item.id)}>
   <span className="font-card-sample" data-font-preview={item.id} aria-hidden="true">{language==='en'?'Aa Paper':item.sample}</span>
   <span className="font-card-head"><strong>{language==='en'?item.english:item.name}</strong><span className="theme-card-check" aria-hidden="true">{font===item.id&&<Icon name="check"/>}</span></span>
   <span className="font-card-desc">{language==='en'?item.englishDesc:item.desc}</span>
  </button>)}
 </div>;
}
export function useThemeSnapshot(){return useSyncExternalStore(subscribe,getSnapshot,getSnapshot);}
export function useThemePairSnapshot(){return useSyncExternalStore(subscribe,getPairSnapshot,getPairSnapshot);}
export function useFontSnapshot(){return useSyncExternalStore(subscribeFont,getFontSnapshot,getFontSnapshot);}
function AppearanceDialog({snapshot,font,onClose}:{snapshot:string;font:FontPreference;onClose:()=>void}){
 useLanguage();const account=useAccount(),dialog=useRef<HTMLDialogElement>(null),close=useRef<HTMLButtonElement>(null);
 const isSystem=snapshot.split('/')[0]==='system';
 useEffect(()=>{const box=dialog.current;if(!box)return;const opener=document.activeElement instanceof HTMLElement?document.activeElement:null,overflow=document.body.style.overflow;box.showModal();document.body.style.overflow='hidden';close.current?.focus();return()=>{if(box.open)box.close();document.body.style.overflow=overflow;if(opener?.isConnected)opener.focus({preventScroll:true});};},[]);
 return <dialog ref={dialog} className="citation-dialog theme-dialog" aria-labelledby="theme-dialog-title" onCancel={e=>{e.preventDefault();onClose();}} onClick={e=>{if(e.target!==e.currentTarget)return;const r=e.currentTarget.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)onClose();}}>
  <header className="citation-header"><div><h2 id="theme-dialog-title">{t('外观与主题')}</h2>{account.user&&!account.syncError&&<p>{t('与你的账户同步')}</p>}</div><button type="button" ref={close} className="citation-close" aria-label={t('关闭外观设置')} onClick={onClose}><Icon name="close"/></button></header>
  <div className="citation-body">
   {account.syncError&&<p className="error appearance-sync-error" role="alert"><span>{t(account.syncError)}</span><button type="button" className="text-button" onClick={dismissSyncError}>{t('关闭')}</button></p>}
   <section className="appearance-section" aria-labelledby="appearance-theme-heading">
    <h3 className="appearance-section-title" id="appearance-theme-heading">{t('配色主题')}</h3>
    <ThemeChoices snapshot={snapshot}/>
    <p className="hint">{t(isSystem?'勾选后可直接在下方分别选择系统浅色与深色时使用的主题。':'取消勾选后固定使用单一主题；勾选即可按系统明暗自由搭配。')}</p>
   </section>
   <section className="appearance-section" aria-labelledby="appearance-font-heading">
    <h3 className="appearance-section-title" id="appearance-font-heading">{t('阅读字体')}</h3>
    <FontChoices font={font}/>
    <p className="hint">{t('影响论文标题、摘要与正文的阅读字体；界面控件保持清晰无衬线。')}</p>
   </section>
   <section className="appearance-section" aria-labelledby="appearance-backdrop-heading">
    <h3 className="appearance-section-title" id="appearance-backdrop-heading">{t('图片查看器背景')}</h3>
    <ImageBackdropPicker/>
    <p className="hint">{t('放大查看论文插图时的舞台底色；文字与按钮会按底色明暗自动调整，也可在查看器顶栏随时切换。')}</p>
   </section>
  </div>
 </dialog>;
}
export default function ThemeControl(){useLanguage();const snapshot=useThemeSnapshot(),font=useFontSnapshot(),[open,setOpen]=useState(false);
 return <><button type="button" className="appearance-trigger" aria-label={t('外观')} title={t('外观')} aria-haspopup="dialog" aria-expanded={open} onClick={()=>setOpen(true)}><Icon name="appearance"/><span>{t('外观')}</span></button>{open&&<AppearanceDialog snapshot={snapshot} font={font} onClose={()=>setOpen(false)}/>}</>;
}
