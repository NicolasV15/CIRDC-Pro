import {cnkiTaxonomyKeys, type CnkiTaxonomyFilters, type CnkiTierKey, type CnkiTrack} from './cnkiTaxonomy.ts';
import type {CitationRecord} from './citations';

export type CnkiNativeFlag = 'excellent_thesis' | 'highly_cited' | 'hot_paper' | 'online_first';
export type CnkiFundLevel = 'national' | 'provincial' | 'other';
export type CnkiFund = {name: string; grant_no?: string | null; level: CnkiFundLevel};
export type CnkiAdvisorRank = {name: string; role: 'primary' | 'co_advisor'};

export type CnkiThesis = {
  paper_id: string;
  cnki_id: string;
  abstract_state?: 'pending' | 'preview' | 'complete';
  has_document?: boolean;
  has_fulltext?: boolean;
  degree?: 'doctoral' | 'master' | 'unknown';
  title: string;
  author?: string;
  advisors?: string[];
  institution?: string;
  institution_key?: string;
  institution_tiers?: CnkiTierKey[];
  ic_tracks?: CnkiTrack[];
  major?: string;
  degree_year?: number | null;
  year?: number | null;
  doi?: string | null;
  cnki_url?: string | null;
  db_code?: string;
  source_database?: string;
  source_database_label?: string | null;
  quote_count?: number | null;
  download_count?: number | null;
  pcsi?: number | null;
  native_flags?: CnkiNativeFlag[];
  fund?: string | null;
  funds?: CnkiFund[];
  fund_level?: CnkiFundLevel | null;
  album?: string | null;
  special_topic?: string | null;
  sub_topic?: string | null;
  degree_type?: string | null;
  advisor_ranks?: CnkiAdvisorRank[];
  publish_date?: string | null;
  defense_date?: string | null;
  pages?: string | null;
  page_count?: number | null;
  file_size_kb?: number | null;
  issn_or_cn?: string | null;
  issue_code?: string | null;
  language?: string | null;
  clc_codes?: string[];
};

export function cnkiCitationRecord(thesis: CnkiThesis): CitationRecord {
  const year = thesis.degree_year ?? thesis.year ?? undefined;
  const authors = thesis.author
    ? thesis.author.split(/[;；,，]+/).map(s => s.trim()).filter(Boolean).map(name => ({preferredName: name}))
    : [];
  return {
    source: 'cnki',
    sourceId: thesis.cnki_id,
    articleTitle: thesis.title,
    authors,
    publicationTitle: thesis.institution || '',
    institution: thesis.institution || '',
    advisors: thesis.advisors || [],
    major: thesis.major || '',
    degree: thesis.degree || 'unknown',
    articleContentType: thesis.degree === 'doctoral' ? 'Doctoral Dissertation' : thesis.degree === 'master' ? 'Master Thesis' : 'Dissertation/Thesis',
    publicationYear: year,
    doi: thesis.doi || undefined,
    cnkiUrl: thesis.cnki_url || undefined,
  };
}

export type CnkiSearchFilters=Partial<CnkiTaxonomyFilters>&{q:string;field:string;sort:string;view:string;k:string;terms:string;limit:string;degree:string;institution:string;advisor:string;has_fulltext:string;major:string;clc:string;cnki_flag?:string;fund_filter?:string;special_topic?:string;year_from:string;year_to:string};
export const cnkiFilterKeys=['q','field','sort','view','k','terms','limit','degree','institution','advisor','has_fulltext','major','clc','cnki_flag','fund_filter','special_topic','year_from','year_to',...cnkiTaxonomyKeys] as const;
export function cnkiSearchParameters(filters:CnkiSearchFilters){
 return new URLSearchParams(Object.fromEntries(cnkiFilterKeys.filter(key=>!!filters[key]).map(key=>[key,filters[key]||''])));
}
export function cnkiAdvisorHref(institution:string,advisor:string){
 return '/?'+new URLSearchParams({source:'cnki',institution,advisor});
}
export function cnkiAdvisorParameters(filters:Pick<CnkiSearchFilters,'institution'|'advisor'|'degree'>){
 const p=new URLSearchParams({limit:'30'});
 if(filters.institution)p.set('institution',filters.institution);
 if(filters.advisor)p.set('q',filters.advisor);
 if(filters.degree)p.set('degree',filters.degree);
 return p;
}
// WO-3's native PDF parser uses the shared legacy name; scope its alias to CNKI.
export function cnkiDocumentResponse(value:any){
 return value?.document?.source==='pdf_parse'?{...value,document:{...value.document,source:'cnki_pdf_parse'}}:value;
}
