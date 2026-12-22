import {useEffect,useState} from 'react';
import {api} from './api';
import {t,useLanguage} from './i18n';

type CrossLink={
 target_kind:'arxiv'|'ieee'|'cnki';
 target_id:string;
 relation_type:'preprint_of'|'published_as'|'cites'|'cited_by';
 verified:0|1;
 match_method:string;
 target_paper_id?:string;
 target_title?:string;
 target_year?:number|null;
 target_publication?:string;
};

const matchLabels:Record<string,string>={
 l1_doi_exact:'DOI 精确对齐',
 l1_journal_ref_doi:'期刊引用 DOI 匹配',
 l2_title_author_fingerprint:'标题与作者核验',
};
const numberPattern=/^[0-9]{1,64}$/;
const arxivIdPattern=/^(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z.-]+\/[0-9]{7})$/;

export default function CrossLinkedVersions({source,paperId}:{source:'ieee'|'arxiv';paperId:string}){
 useLanguage();
 const [result,setResult]=useState<{path:string;links:CrossLink[]}|null>(null);
 const path=`/api/${source==='arxiv'?'arxiv/':''}papers/${encodeURIComponent(paperId)}/cross-links`;
 useEffect(()=>{
  const controller=new AbortController();
  void api(path,'GET',undefined,controller.signal).then(value=>{
   if(!controller.signal.aborted&&Array.isArray(value.links))setResult({path,links:value.links});
  }).catch(()=>{/* Cross-links are optional for the paper reader. */});
  return()=>controller.abort();
 },[path]);

 const fromIeee=source==='ieee';
 const versions=result?.path===path?result.links.filter(link=>link.verified===1&&(
  fromIeee?link.target_kind==='arxiv'&&link.relation_type==='published_as'&&arxivIdPattern.test(link.target_id)
          :link.target_kind==='ieee'&&link.relation_type==='preprint_of'&&numberPattern.test(link.target_id)
 )):[];
 if(!versions.length)return null;

 return <section className="cross-linked-versions" data-copy-ignore>
  <h2>{t('关联版本')}</h2>
  <ul>{versions.map(link=>{
   const href=fromIeee
    ?link.target_paper_id&&numberPattern.test(link.target_paper_id)?`/arxiv/papers/${link.target_paper_id}`:`https://arxiv.org/abs/${link.target_id}`
    :`/papers/${link.target_id}`;
   const label=fromIeee?t('arXiv 预印本 {id}',{id:link.target_id}):t('IEEE 正式发表版本');
   const title=link.target_title||(fromIeee?'':link.target_id);
   const details=[link.target_publication,link.target_year,t(matchLabels[link.match_method]||'已核验关联')].filter(Boolean).join(' · ');
   return <li key={link.target_id}>
    <a href={href}><span>{label}</span>{title&&<span className="cross-linked-title">{title}</span>}</a>
    <p>{details}</p>
   </li>;
  })}</ul>
 </section>;
}
