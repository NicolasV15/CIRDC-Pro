import {coverageDisplay,type ResourceCoverage} from './resourceCoverage.ts';
import type {Overview} from './types.ts';

export type CnkiOverviewCount={papers_total:number|null;fulltext_ready_total?:number|null};

export function validCount(value:unknown):number|null{
 return typeof value==='number'&&Number.isInteger(value)&&value>=0?value:null;
}

export function findCoverageMetric(metrics:ResourceCoverage[]|undefined,ids:string[]):ResourceCoverage|undefined{
 if(!metrics?.length)return undefined;
 return metrics.find(item=>ids.includes(item.id));
}

export type SourceStatCard={
 id:'ieee'|'arxiv'|'cnki';
 labelKey:string;
 count:number|null;
 fulltextReady?:number|null;
 showFulltextLine?:boolean;
};

export function buildSourceStatCards(params:{
 overview?:Overview;
 arxiv?:number|null;
 cnki?:CnkiOverviewCount|null;
}):SourceStatCard[]{
 const ieeeCount=validCount(params.overview?.papers);
 const arxivCount=validCount(params.arxiv);
 const cnkiCount=validCount(params.cnki?.papers_total);
 const cnkiFulltext=cnkiCount!==null?validCount(params.cnki?.fulltext_ready_total):null;
 return [
  {id:'ieee',labelKey:'IEEE 论文',count:ieeeCount},
  {id:'arxiv',labelKey:'arXiv 论文',count:arxivCount},
  {id:'cnki',labelKey:'知网硕博论文',count:cnkiCount,fulltextReady:cnkiFulltext,showFulltextLine:cnkiCount!==null}
 ];
}

export type ReadingResourceMetric={
 id:'pdf'|'body';
 labelKey:string;
 count:number|null;
 denominator:number|null;
 rate:string|null;
 denominatorKind:'ieee'|'curated';
 note?:string;
 note_i18n?:Record<string,string>;
};

export function buildReadingResourceMetrics(overview:Overview|undefined,language:string):ReadingResourceMetric[]{
 const metrics=overview?.resource_coverage;
 const pdfMetric=findCoverageMetric(metrics,['local-library','pdf']);
 const bodyMetric=findCoverageMetric(metrics,['article-content','body']);

 const ieeeTotal=validCount(overview?.papers)??0;
 const pdfCoverage=coverageDisplay(pdfMetric,ieeeTotal,language);
 const pdfDenominator=validCount(pdfCoverage.denominator);
 const pdfMetricValid=pdfCoverage.count!==null&&pdfCoverage.rate!=='—'&&pdfDenominator!==null;

 // Curated full-text coverage must use the endpoint's dedicated curated-scope denominator only.
 const bodyHasDedicatedDenominator=Boolean(bodyMetric&&'denominator' in bodyMetric);
 const bodyCoverage=bodyHasDedicatedDenominator?coverageDisplay(bodyMetric,0,language):{
  count:bodyMetric?.status==='ready'?validCount(bodyMetric.numerator):null,
  denominator:null,
  rate:'—'
 };
 const bodyDenominator=validCount(bodyCoverage.denominator);
 const bodyMetricValid=bodyCoverage.count!==null&&bodyCoverage.rate!=='—'&&bodyDenominator!==null;

 return [
  {
   id:'pdf',
   labelKey:'IEEE PDF',
   count:pdfCoverage.count,
   denominator:pdfMetricValid?pdfDenominator:null,
   rate:pdfMetricValid?pdfCoverage.rate:null,
   denominatorKind:'ieee',
   note:pdfMetric?.note,
   note_i18n:pdfMetric?.note_i18n
  },
  {
   id:'body',
   labelKey:'IEEE 精选正文',
   count:bodyCoverage.count,
   denominator:bodyMetricValid?bodyDenominator:null,
   rate:bodyMetricValid?bodyCoverage.rate:null,
   denominatorKind:'curated',
   note:bodyMetric?.note,
   note_i18n:bodyMetric?.note_i18n
  }
 ];
}
