// Image viewer backdrop choices shared by the appearance dialog and the account settings page.
import type {CSSProperties} from 'react';
import Icon from './Icon';
import {t,useLanguage} from './i18n';
import {chooseImageBackdrop} from './account';
import {getCustomBackdrop,isCustomBackdrop,resolveBackdropPalette,useImageBackdrop,useThemeBackdropContext,type BackdropPalette,type ImageBackdrop} from './imageBackdrop';
import './imageBackdropPicker.css';

type Choice={value:'auto'|'white'|'gray'|'dark'|'custom';name:string;desc:string};
const choices:Choice[]=[
 {value:'auto',name:'跟随主题',desc:'随页面主题明暗切换'},
 {value:'white',name:'白底',desc:'纯白，适合线稿与图表'},
 {value:'gray',name:'浅灰',desc:'柔和浅灰，减轻眩光'},
 {value:'dark',name:'深色',desc:'暗房深色，突出照片'},
 {value:'custom',name:'自定义',desc:'任选一种颜色'},
];
/** Inline preview colours for a palette; the ink follows the computed light/dark tone. */
export function previewStyle(palette:BackdropPalette):CSSProperties{
 return {'--preview-bg':palette.bg,'--preview-mat':palette.mat,'--preview-ink':palette.tone==='light'?'#15181e':'#eceef2'} as CSSProperties;
}

export default function ImageBackdropPicker(){
 useLanguage();
 const value=useImageBackdrop(),theme=useThemeBackdropContext(),custom=getCustomBackdrop();
 const selected=isCustomBackdrop(value)?'custom':value;
 const pick=(next:ImageBackdrop)=>chooseImageBackdrop(next);
 return <div className="backdrop-picker" role="group" aria-label={t('图片查看器背景')}>
  {choices.map(choice=>{
   const target:ImageBackdrop=choice.value==='custom'?custom:choice.value;
   const palette=resolveBackdropPalette(target,theme),active=selected===choice.value;
   return <div className={'backdrop-card'+(active?' is-active':'')+(choice.value==='custom'?' is-custom':'')} key={choice.value} data-backdrop-choice={choice.value}>
    <button type="button" className="backdrop-card-main" aria-pressed={active} onClick={()=>pick(target)}>
     <span className="backdrop-card-preview" style={previewStyle(palette)} aria-hidden="true">
      <i/><b/><b/>{choice.value==='auto'&&<em className="backdrop-card-badge">A</em>}
     </span>
     <span className="backdrop-card-head"><strong>{t(choice.name)}</strong><span className="theme-card-check" aria-hidden="true">{active&&<Icon name="check"/>}</span></span>
     <span className="backdrop-card-desc">{choice.value==='custom'?<code>{custom.toUpperCase()}</code>:t(choice.desc)}</span>
    </button>
    {choice.value==='custom'&&<label className="backdrop-card-color" title={t('选择自定义颜色')}>
     <input type="color" value={custom} aria-label={t('选择自定义颜色')} onChange={event=>pick(event.currentTarget.value as ImageBackdrop)}/>
     <span className="backdrop-card-color-dot" style={{background:custom}} aria-hidden="true"/>
    </label>}
   </div>;
  })}
 </div>;
}
