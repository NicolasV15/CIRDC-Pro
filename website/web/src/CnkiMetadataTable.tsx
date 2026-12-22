import type {ReactNode} from 'react';
import CnkiNativeBadges from './CnkiNativeBadges';
import {cnkiAdvisorHref,type CnkiAdvisorRank,type CnkiThesis} from './cnkiCitations';
import {fmt} from './format';
import {locale,localizedText,t} from './i18n';

type Props = {paper: CnkiThesis; advisorLinks: ReadonlyMap<string, ReactNode>; degreeLabel: string};

function formatKB(size:number){
 return size>=1024
  ?new Intl.NumberFormat(locale(),{maximumFractionDigits:2}).format(size/1024)+' MB'
  :fmt(size)+' KB';
}

export default function CnkiMetadataTable({paper,advisorLinks,degreeLabel}:Props){
 const ranks=paper.advisor_ranks?.length?paper.advisor_ranks:(paper.advisors||[]).map((name,index):CnkiAdvisorRank=>({
  name,role:index===0?'primary':'co_advisor',
 }));
 const advisors=ranks.length>0&&<ul className="cnki-advisor-ranks">{ranks.map(({name,role})=><li key={name}>
  {advisorLinks.get(name)??<a href={cnkiAdvisorHref(paper.institution||'',name)}>{name}</a>}
  <small>{role==='primary'?t('第一导师'):t('合作导师')}</small>
 </li>)}</ul>;
 const source=paper.source_database_label||paper.db_code||paper.source_database;
 const language=paper.language==='zh'||paper.language==='中文'?localizedText({zh:'中文',en:'Chinese'})
  :paper.language==='en'||paper.language==='英文'?t('英文'):paper.language;
 const rows:[string,ReactNode][]=[
  [t('知网编号'),paper.cnki_id],
  [t('来源数据库'),source&&t(source)],
  [t('学位级别'),degreeLabel],
  [t('具体学位'),paper.degree_type],
  [t('学位授予单位'),paper.institution],
  [t('导师'),advisors],
  [t('学科专业'),paper.major],
  [t('专辑'),paper.album],
  [t('专题'),paper.special_topic],
  [t('子栏目'),paper.sub_topic],
  [t('授予年份'),paper.degree_year],
  [t('网络出版日期'),paper.publish_date],
  [t('答辩日期'),paper.defense_date],
  [t('中图分类号'),paper.clc_codes?.join(' · ')],
  [t('页数'),paper.pages||(paper.page_count!=null?fmt(paper.page_count):null)],
  [t('文件大小'),paper.file_size_kb==null?null:formatKB(paper.file_size_kb)],
  [t('期号'),paper.issue_code],
  [t('标准刊号'),paper.issn_or_cn],
  [t('语种'),language],
  ['DOI',paper.doi],
  [t('知网被引'),paper.quote_count==null?null:fmt(paper.quote_count)],
  [t('知网下载'),paper.download_count==null?null:fmt(paper.download_count)],
  ['PCSI',paper.pcsi==null?null:String(paper.pcsi)],
 ];
 return <>
  <CnkiNativeBadges paper={paper} variant="detail"/>
  {(Boolean(paper.funds?.length)||paper.fund)&&<div className="cnki-funding">
   <h3>{t('基金资助')}</h3>
   {paper.funds?.length?<ul className="cnki-fund-list">{paper.funds.map(fund=><li className="cnki-fund-pill" key={JSON.stringify([fund.name,fund.grant_no])}>
    <span>{fund.name}{fund.grant_no&&<> ({fund.grant_no})</>}</span>
    <span className={'cnki-badge is-fund-'+fund.level}>{fund.level==='national'?t('国家级基金'):fund.level==='provincial'?t('省部级基金'):t('其他基金')}</span>
   </li>)}</ul>:<p>{paper.fund}</p>}
  </div>}
  <dl>{rows.map(([label,value])=><div className="bibliographic-row" key={label}><dt>{label}</dt><dd>{value||'—'}</dd></div>)}</dl>
 </>;
}
