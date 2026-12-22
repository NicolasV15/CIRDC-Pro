import {useEffect,useRef,useState} from 'react';
import {t,useLanguage} from './i18n';
import Icon from './Icon';
import {dismissNudge,isSupported,markSupported,nudgeEligible,readNudge,snoozeNudge,supportChangeEvent,supportStorageKeys} from './githubSupport';
import {repository} from './githubSupportHooks';

/** A small, non-blocking card that appears after the third positive research action.
 * It opens only in response to a new action, never on page load, and stays silent once
 * the reader has supported the project, chosen "Don't show again" or is within a snooze. */
export default function GithubStarNudge({dialogOpen}:{dialogOpen:boolean}){
 useLanguage();
 const [open,setOpen]=useState(false),[thanks,setThanks]=useState(false),dialog=useRef(dialogOpen);
 dialog.current=dialogOpen;
 useEffect(()=>{
  let last=readNudge().count;
  const change=()=>{
   const state=readNudge(),grew=state.count>last;last=state.count;
   if(grew&&nudgeEligible(state,{supported:isSupported(),dialogOpen:dialog.current}))setOpen(true);
   else if(!nudgeEligible(state,{supported:isSupported()}))setOpen(false);
  };
  // Another tab choosing "Don't show again" or starring closes this card; its counts never open it here.
  const storage=(event:StorageEvent)=>{
   if(event.key!==null&&event.key!==supportStorageKeys.nudge&&event.key!==supportStorageKeys.supported)return;
   const state=readNudge();last=Math.max(last,state.count);
   if(!nudgeEligible(state,{supported:isSupported()}))setOpen(false);
  };
  window.addEventListener(supportChangeEvent,change);window.addEventListener('storage',storage);
  return()=>{window.removeEventListener(supportChangeEvent,change);window.removeEventListener('storage',storage);};
 },[]);
 useEffect(()=>{if(dialogOpen)setOpen(false);},[dialogOpen]);
 useEffect(()=>{if(!thanks)return;const timer=setTimeout(()=>setThanks(false),4000);return()=>clearTimeout(timer);},[thanks]);
 if(thanks)return <div className="github-nudge github-nudge-thanks" role="status"><Icon name="heart"/><span>{t('感谢支持！')}</span></div>;
 if(!open||dialogOpen)return null;
 return <aside className="github-nudge" aria-labelledby="github-nudge-title">
  <div className="github-nudge-head"><span className="github-nudge-icon" aria-hidden="true"><Icon name="star"/></span><div><p id="github-nudge-title" className="github-nudge-title">{t('CIRDC Pro 对你有帮助吗？')}</p><p className="github-nudge-text">{t('它是开源项目，在 GitHub 点个 Star 就是对作者最好的支持。')}</p></div>
   <button type="button" className="github-nudge-close" aria-label={t('以后再说')} title={t('以后再说')} onClick={()=>{snoozeNudge();setOpen(false);}}><Icon name="close"/></button></div>
  <div className="github-nudge-actions">
   <a className="button primary" href={repository.home} target="_blank" rel="noopener noreferrer" onClick={()=>{markSupported();setOpen(false);setThanks(true);}}><Icon name="github"/>{t('去点 Star')}</a>
   <button type="button" onClick={()=>{snoozeNudge();setOpen(false);}}>{t('以后再说')}</button>
   <button type="button" className="text-button" onClick={()=>{dismissNudge();setOpen(false);}}>{t('不再提示')}</button>
  </div>
 </aside>;
}
