import {useEffect,useRef,useState} from 'react';
import {t,useLanguage} from './i18n';
import Icon from './Icon';
import {markSupported,shareText} from './githubSupport';
import {repository,useStarCount,useSupported} from './githubSupportHooks';

/** Project support dialog: star link, feedback links and a copyable recommendation. */
export default function GithubSupportDialog({onClose,returnFocus}:{onClose:()=>void;returnFocus:HTMLElement|null}){
 const language=useLanguage(),supported=useSupported(),stars=useStarCount();
 const dialog=useRef<HTMLDialogElement>(null),close=useRef<HTMLButtonElement>(null),field=useRef<HTMLTextAreaElement>(null);
 const [thanks,setThanks]=useState(false),[notice,setNotice]=useState<'copied'|'selected'|''>('');
 const text=shareText(language,repository);
 useEffect(()=>{
  const box=dialog.current;if(!box)return;
  const opener=returnFocus??(document.activeElement instanceof HTMLElement?document.activeElement:null),overflow=document.body.style.overflow;
  box.showModal();document.body.style.overflow='hidden';close.current?.focus();
  return()=>{if(box.open)box.close();document.body.style.overflow=overflow;if(opener?.isConnected)opener.focus({preventScroll:true});};
 },[]);
 useEffect(()=>setNotice(''),[language]);
 async function copy(){
  setNotice('');
  if(window.isSecureContext&&navigator.clipboard?.writeText){try{await navigator.clipboard.writeText(text);setNotice('copied');return;}catch{/* Fall back to the selected text below. */}}
  field.current?.focus();field.current?.select();
  try{if(document.execCommand('copy')){setNotice('copied');return;}}catch{/* Keep the text selected for manual copying. */}
  setNotice('selected');
 }
 function starred(){markSupported();setThanks(true);}
 return <dialog id="github-support-dialog" className="citation-dialog github-support-dialog" ref={dialog} aria-labelledby="github-support-title" aria-describedby="github-support-intro" onCancel={event=>{event.preventDefault();onClose();}} onClick={event=>{if(event.target!==event.currentTarget)return;const rect=event.currentTarget.getBoundingClientRect();if(event.clientX<rect.left||event.clientX>rect.right||event.clientY<rect.top||event.clientY>rect.bottom)onClose();}}>
  <header className="citation-header github-support-header">
   <div className="github-support-heading"><span className="github-support-mark" aria-hidden="true"><Icon name="github"/></span><div><h2 id="github-support-title">{t('支持 CIRDC Pro')}</h2><p className="github-support-repo">{repository.slug}{stars!==null&&<span className="github-support-stars"><Icon name="starFilled"/>{t('{n} 个 Star',{n:stars.toLocaleString(language==='zh'?'zh-CN':'en-US')})}</span>}</p></div></div>
   <button ref={close} type="button" className="citation-close" aria-label={t('关闭')} onClick={onClose}><Icon name="close"/></button>
  </header>
  <div className="citation-body github-support-body">
   <p id="github-support-intro" className="github-support-intro">{t('CIRDC Pro 是一个开源的科研文献检索与阅读平台。如果它对你的研究有帮助，欢迎在 GitHub 上点个 Star，让更多同行发现它。')}</p>
   <div className="github-support-primary">
    <a className="button primary" href={repository.home} target="_blank" rel="noopener noreferrer" onClick={starred}><Icon name={supported?'starFilled':'star'}/>{t('去 GitHub 点 Star')}<Icon name="external" className="icon-trailing"/></a>
    <p className={'github-support-thanks'+(thanks||supported?' is-visible':'')} role="status">{thanks?t('感谢支持！你的 Star 是我们持续维护的动力。'):supported?t('你已支持过本项目，感谢！'):''}</p>
   </div>
   <ul className="github-support-links">
    <li><a href={repository.issues} target="_blank" rel="noopener noreferrer"><Icon name="issue"/><span>{t('提 Issue / 反馈建议')}</span><Icon name="external" className="icon-trailing"/></a></li>
    <li><a href={repository.author} target="_blank" rel="noopener noreferrer"><Icon name="user"/><span>{t('作者主页（{name}）',{name:repository.owner})}</span><Icon name="external" className="icon-trailing"/></a></li>
    <li><a href={repository.license} target="_blank" rel="noopener noreferrer"><Icon name="file"/><span>{t('开源协议（CC BY 4.0）')}</span><Icon name="external" className="icon-trailing"/></a></li>
   </ul>
   <section className="github-support-share" aria-labelledby="github-support-share-title">
    <div className="github-support-share-heading"><h3 id="github-support-share-title"><Icon name="share"/>{t('推荐给同行')}</h3><button type="button" className={notice==='copied'?'is-copied':undefined} onClick={()=>void copy()}><Icon name={notice==='copied'?'check':'copy'}/>{t('复制推荐文案')}</button></div>
    <textarea ref={field} readOnly value={text} rows={3} spellCheck={false} aria-label={t('推荐文案')}/>
    <span className={'github-support-copy-status'+(notice?' is-'+notice:'')} role="status">{notice?t(notice==='copied'?'已复制':'已选中文本，请手动复制。'):''}</span>
   </section>
  </div>
 </dialog>;
}
