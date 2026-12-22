import {useEffect,useRef,useState} from 'react';
import {t,useLanguage} from './i18n';
import Icon from './Icon';
import {chooseFont,dismissSyncError,useAccount} from './account';
import {useFontSnapshot} from './ThemeControl';
import {type FontPreference} from './themeCatalog';
import {loadReaderLayout,normalizeReaderLayout,readerLayoutDefaults,readerLayoutPreference,readerLayoutRanges,type ReaderLayout} from './readerLayout';

const quickFontOptions:ReadonlyArray<{id:FontPreference;label:string}>=[
 {id:'serif',label:'衬线学术'},
 {id:'sans',label:'无衬线'},
 {id:'system',label:'系统原生'},
];

export function useReaderLayout(){
 const [layout,setLayout]=useState(loadReaderLayout);
 useEffect(()=>{
  const sync=(event:StorageEvent)=>{if(event.key===readerLayoutPreference||event.key===null)setLayout(loadReaderLayout());};
  window.addEventListener('storage',sync);return()=>window.removeEventListener('storage',sync);
 },[]);
 function update(patch:Partial<ReaderLayout>){const next=normalizeReaderLayout({...layout,...patch});setLayout(next);try{localStorage.setItem(readerLayoutPreference,JSON.stringify(next));}catch{/* Keep in-memory preferences when browser storage is blocked. */}}
 return {layout,update,reset:()=>update({...readerLayoutDefaults})};
}

export default function ReaderLayoutControls({layout,onChange,onReset}:{layout:ReaderLayout;onChange:(value:Partial<ReaderLayout>)=>void;onReset:()=>void}){
 useLanguage();const account=useAccount(),font=useFontSnapshot(),details=useRef<HTMLDetailsElement>(null),[position,setPosition]=useState({top:12,right:12});
 function place(){const box=details.current;if(!box?.open)return;const anchor=box.querySelector('summary')!.getBoundingClientRect(),panel=box.querySelector<HTMLElement>('.reader-layout-popover'),viewport=document.documentElement.clientWidth,width=Math.min(320,viewport-24),height=panel?.getBoundingClientRect().height||400;setPosition({top:Math.max(12,Math.min(anchor.bottom+8,innerHeight-height-12)),right:Math.min(Math.max(12,viewport-anchor.right),viewport-width-12)});}
 useEffect(()=>{const outside=(event:PointerEvent)=>{if(event.target instanceof Node&&!details.current?.contains(event.target)&&details.current)details.current.open=false;};document.addEventListener('pointerdown',outside);window.addEventListener('resize',place);return()=>{document.removeEventListener('pointerdown',outside);window.removeEventListener('resize',place);};},[]);
 return <details className="reader-layout-controls" ref={details} onToggle={place} onKeyDown={event=>{if(event.key==='Escape'&&details.current?.open){event.preventDefault();details.current.open=false;details.current.querySelector('summary')?.focus();}}}>
  <summary><Icon name="text"/><span>{t('阅读布局')}</span></summary>
  <div className="reader-layout-popover" style={position} role="group" aria-label={t('阅读布局')}>
   <div className="reader-layout-font-group" role="group" aria-label={t('阅读字体')}>
    <span className="reader-layout-label"><span>{t('阅读字体')}</span></span>
    <div className="reader-font-segmented">
     {quickFontOptions.map(option=><button key={option.id} type="button" data-reader-font={option.id} aria-pressed={font===option.id} onClick={()=>chooseFont(option.id)}>{t(option.label)}</button>)}
    </div>
    {account.syncError&&<p className="error reader-layout-sync-error" role="alert"><span>{t(account.syncError)}</span><button type="button" className="text-button" onClick={dismissSyncError}>{t('关闭')}</button></p>}
   </div>
   {(['fontScale','pageWidth','tocWidth','infoWidth'] as const).map(key=><label key={key} data-width={key}><span className="reader-layout-label"><span>{t(key==='fontScale'?'字体大小':key==='pageWidth'?'阅读宽度':key==='tocWidth'?'目录宽度':'出版信息宽度')}</span><output>{layout[key]}{key==='fontScale'?'%':' px'}</output></span><input type="range" {...readerLayoutRanges[key]} value={layout[key]} disabled={key==='infoWidth'&&!layout.infoOpen} aria-label={t(key==='fontScale'?'字体大小':key==='pageWidth'?'阅读宽度':key==='tocWidth'?'目录宽度':'出版信息宽度')} onChange={event=>onChange({[key]:Number(event.target.value)})}/></label>)}
   <label className="reader-layout-info-toggle"><input type="checkbox" checked={layout.infoOpen} onChange={event=>onChange({infoOpen:event.target.checked})}/><span>{t('显示出版信息')}</span></label>
   <button type="button" className="reader-layout-reset" onClick={onReset}>{t('恢复默认布局')}</button>
  </div>
 </details>;
}
