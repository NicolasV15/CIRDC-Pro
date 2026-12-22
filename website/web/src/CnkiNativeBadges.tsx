import type {CnkiThesis} from './cnkiCitations';
import {fmt} from './format';
import {t} from './i18n';

type Props = {
 paper: CnkiThesis;
 variant?: 'row' | 'detail';
 onTopicClick?: (topic: string) => void;
};

export default function CnkiNativeBadges({paper,variant='row',onTopicClick}:Props){
 const flags=paper.native_flags||[];
 const badges=[
  flags.includes('excellent_thesis')&&<span key="excellent" className="cnki-badge is-excellent"><span aria-hidden="true">🏆</span> {t('优秀论文')}</span>,
  flags.includes('highly_cited')&&<span key="cited" className="cnki-badge is-highly-cited"><span aria-hidden="true">🔥</span> {t('高被引')}</span>,
  flags.includes('hot_paper')&&<span key="hot" className="cnki-badge is-hot"><span aria-hidden="true">🔥</span> {t('热点论文')}</span>,
  flags.includes('online_first')&&<span key="online" className="cnki-badge is-online-first">{t('网络首发')}</span>,
 ];
 if(paper.fund_level==='national')badges.push(<span key="fund" className="cnki-badge is-fund-national">{t('国家级基金')}</span>);
 else if(paper.fund_level==='provincial')badges.push(<span key="fund" className="cnki-badge is-fund-provincial">{t('省部级基金')}</span>);
 else if(paper.fund||paper.funds?.length)badges.push(<span key="fund" className="cnki-badge is-fund">{t('基金资助')}</span>);
 if(paper.quote_count!=null&&paper.quote_count>0)badges.push(<span key="quotes" className="cnki-metric-badge">{t('被引 {n}',{n:fmt(paper.quote_count)})}</span>);
 if(paper.download_count!=null&&paper.download_count>0)badges.push(<span key="downloads" className="cnki-metric-badge">{t('下载 {n}',{n:fmt(paper.download_count)})}</span>);
 if(variant==='detail'){
  if(paper.pcsi!=null&&paper.pcsi>0)badges.push(<span key="pcsi" className="cnki-metric-badge">PCSI {paper.pcsi}</span>);
  if(paper.db_code==='CMFD')badges.push(<span key="cmfd" className="cnki-badge is-database">{t('CMFD 优秀硕士库')}</span>);
 }
 const topic=paper.special_topic;
 if(topic){
  badges.push(onTopicClick
   ?<button type="button" key="topic" className="cnki-badge is-topic" onClick={()=>onTopicClick(topic)}>{topic}</button>
   :<span key="topic" className="cnki-badge is-topic">{topic}</span>);
 }
 if(!badges.some(Boolean))return null;
 return <div className="cnki-native-badges" data-copy-ignore>{badges}</div>;
}
