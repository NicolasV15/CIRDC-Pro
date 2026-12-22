import assert from 'node:assert/strict';
import {test} from 'node:test';
import {buildReadingResourceMetrics,buildSourceStatCards,validCount} from '../src/homeOverview.ts';
import type {Overview} from '../src/types.ts';

test('validCount only accepts non-negative integers and keeps zero distinct from missing',()=>{
 assert.equal(validCount(0),0);
 assert.equal(validCount(7362537),7362537);
 for(const bad of [undefined,null,-1,1.5,NaN,'0'])assert.equal(validCount(bad),null);
});

test('buildSourceStatCards builds 3 source cards and preserves explicit zeros vs missing counts',()=>{
 const full=buildSourceStatCards({
  overview:{papers:7362537,field_states:[],venues:[],sampled_at:'2026-11-29T00:00:00Z'},
  arxiv:3269971,
  cnki:{papers_total:3183,fulltext_ready_total:5}
 });
 assert.deepEqual(full,[
  {id:'ieee',labelKey:'IEEE 论文',count:7362537},
  {id:'arxiv',labelKey:'arXiv 论文',count:3269971},
  {id:'cnki',labelKey:'知网硕博论文',count:3183,fulltextReady:5,showFulltextLine:true}
 ]);

 const zeros=buildSourceStatCards({
  overview:{papers:0,field_states:[],venues:[],sampled_at:'2026-11-29T00:00:00Z'},
  arxiv:0,
  cnki:{papers_total:0,fulltext_ready_total:0}
 });
 assert.equal(zeros[0].count,0);
 assert.equal(zeros[1].count,0);
 assert.equal(zeros[2].count,0);
 assert.equal(zeros[2].fulltextReady,0);
 assert.equal(zeros[2].showFulltextLine,true);

 const missing=buildSourceStatCards({overview:undefined,arxiv:null,cnki:null});
 assert.deepEqual(missing,[
  {id:'ieee',labelKey:'IEEE 论文',count:null},
  {id:'arxiv',labelKey:'arXiv 论文',count:null},
  {id:'cnki',labelKey:'知网硕博论文',count:null,fulltextReady:null,showFulltextLine:false}
 ]);
});

test('buildReadingResourceMetrics computes PDF and curated body independently without falling back to whole DB for curated body',()=>{
 const overview:Overview={
  papers:7362537,
  field_states:[],
  venues:[],
  sampled_at:'2026-11-29T00:00:00Z',
  resource_coverage:[
   {id:'local-library',numerator:199598,denominator:7362537,status:'ready',note_i18n:{zh:'PDF 说明',en:'PDF note'}},
   {id:'article-content',numerator:42639,denominator:199503,status:'ready',note_i18n:{zh:'精选范围说明',en:'Curated scope note'}}
  ]
 };
 const metrics=buildReadingResourceMetrics(overview,'zh-CN');
 assert.equal(metrics[0].count,199598);
 assert.equal(metrics[0].denominator,7362537);
 assert.equal(metrics[0].rate,'2.71%');
 assert.equal(metrics[0].denominatorKind,'ieee');
 assert.equal(metrics[1].count,42639);
 assert.equal(metrics[1].denominator,199503);
 assert.equal(metrics[1].rate,'21.37%');
 assert.equal(metrics[1].denominatorKind,'curated');
 assert.equal(metrics[1].note_i18n?.zh,'精选范围说明');

 // Known count with missing curated denominator keeps count but omits percentage (never falls back to 7,362,537).
 const missingDenom:Overview={
  ...overview,
  resource_coverage:[
   {id:'local-library',numerator:0,denominator:7362537,status:'ready'},
   {id:'article-content',numerator:42639,status:'ready'}
  ]
 };
 const partial=buildReadingResourceMetrics(missingDenom,'en-US');
 assert.equal(partial[0].count,0);
 assert.equal(partial[0].rate,'0.00%');
 assert.equal(partial[1].count,42639);
 assert.equal(partial[1].denominator,null);
 assert.equal(partial[1].rate,null);

 // Missing/failed overview yields null counts for both metrics.
 const failed=buildReadingResourceMetrics(undefined,'zh-CN');
 assert.equal(failed[0].count,null);
 assert.equal(failed[1].count,null);
});
