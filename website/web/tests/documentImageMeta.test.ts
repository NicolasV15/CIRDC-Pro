import assert from 'node:assert/strict';
import {test} from 'node:test';
import {figureLabel,imageExtension,imageFilename,meaningfulAlt,sanitizeFilenameSegment,sequentialImageKey,shortPaperTitle} from '../src/documentImageMeta.ts';

test('figure labels normalize English, Chinese, sub-figure and table numbering',()=>{
 const cases:Array<[string,string,string]>=[
  ['Fig. 3','Fig3','Fig. 3'],['Figure 3a','Fig3a','Fig. 3a'],['FIG. 12','Fig12','Fig. 12'],['Fig.3. Block diagram of the ADC','Fig3','Fig. 3'],
  ['Figure 10a. Measured spectrum','Fig10a','Fig. 10a'],['Fig. 4 (b) Eye diagram','Fig4b','Fig. 4b'],['Fig. S2 Supplementary','FigS2','Fig. S2'],
  ['图 3','图3','图 3'],['图3-1 系统框图','图3-1','图 3-1'],['图 2.4 版图','图2.4','图 2.4'],['图 3（b） 波形','图3b','图 3b'],['图３','图3','图 3'],
  ['Table 2: Comparison','Table2','Table 2'],['表 4-2 性能对比','表4-2','表 4-2'],['Fig. 5–2 split','Fig5-2','Fig. 5-2'],
 ];
 for(const [text,key,display] of cases)assert.deepEqual(figureLabel(text),{key,display},text);
});

test('figure labels ignore prose, attached words and missing numbers',()=>{
 for(const text of ['As shown in Fig. 3, the loop','Figure','Fig. A block','Table II','图片 3','',undefined,null])assert.equal(figureLabel(text),null,String(text));
 assert.deepEqual(figureLabel('Fig. 3 A block diagram'),{key:'Fig3',display:'Fig. 3'});
 assert.deepEqual(figureLabel('Figure 3ab'),{key:'Fig3',display:'Fig. 3'});
});

test('sanitization removes OS-illegal and control characters and collapses separators',()=>{
 assert.equal(sanitizeFilenameSegment(' a/b\\c:d*e?f"g<h>i|j\u0007k \u202e l '),'a_b_c_d_e_f_g_h_i_j_k_l');
 assert.equal(sanitizeFilenameSegment('__..--Low  Power--__'),'Low_Power');
 assert.equal(sanitizeFilenameSegment('2403.01234v2',true),'2403.01234v2');
 assert.equal(sanitizeFilenameSegment('2403.01234v2'),'2403_01234v2');
 assert.equal(sanitizeFilenameSegment('低功耗 SAR ADC 设计'),'低功耗_SAR_ADC_设计');
 assert.equal(sanitizeFilenameSegment('\u0000\u001f'),'');
});

test('short titles keep the subject words and stay bounded',()=>{
 assert.equal(shortPaperTitle('A Low-Power SAR ADC With Dynamic Comparator'),'LowPower_SAR_ADC');
 assert.equal(shortPaperTitle('A 0.5-V 10-bit 1-MS/s SAR ADC in 28-nm CMOS'),'0.5V_10bit_1MS_s_SAR_ADC');
 assert.equal(shortPaperTitle('NeuroSim: A Circuit-Level Macro Model'),'NeuroSim');
 assert.equal(shortPaperTitle('The <i>K</i>-band PLL'),'Kband_PLL');
 assert.equal(shortPaperTitle('$\\mu$W-Level Sensor Front-End for IoT'),'uWLevel_Sensor_FrontEnd');
 assert.equal(shortPaperTitle('低功耗SAR ADC设计'),'低功耗SAR_ADC设计');
 const long=shortPaperTitle('基于28nm工艺的高速低功耗逐次逼近型模数转换器的设计与实现研究');
 assert.ok(long.startsWith('基于28nm工艺的'));assert.ok(new TextEncoder().encode(long).length<=60);
 assert.equal(shortPaperTitle('One Two Three Four Five Six Seven Eight'),'One_Two_Three_Four_Five_Six');
 const words=shortPaperTitle('Ultra Wideband Reconfigurable Transceiver Architecture Exploration Methodology Extended Edition');
 assert.equal(words,'Ultra_Wideband_Reconfigurable_Transceiver_Architecture');assert.ok(words.length<=60);
 assert.equal(shortPaperTitle(''),'');assert.equal(shortPaperTitle(null),'');
});

test('download filenames follow year, venue or identifier, short title and figure number',()=>{
 const fig3=figureLabel('Fig. 3');
 assert.equal(imageFilename({source:'ieee',year:2024,venue:'JSSC',id:'10452312',title:'A Low-Power SAR ADC With Dynamic Comparator'},fig3,2,12,'.png'),'2024_JSSC_LowPower_SAR_ADC_Fig3.png');
 assert.equal(imageFilename({source:'ieee',year:'2024',id:'10452312',title:'A Low-Power SAR ADC With Dynamic Comparator'},fig3,2,12,'.png'),'2024_IEEE_10452312_LowPower_SAR_ADC_Fig3.png');
 assert.equal(imageFilename({source:'arxiv',year:'2024-03-02T10:00:00Z',id:'2403.01234v2',title:'Low-Power SAR ADC for Edge AI'},figureLabel('Figure 3'),2,12,'.png'),'2024_arXiv2403.01234v2_LowPower_SAR_ADC_Fig3.png');
 assert.equal(imageFilename({source:'cnki',year:2024,id:'99',title:'低功耗SAR ADC设计'},figureLabel('图3 系统框图'),2,12,'.png'),'2024_CNKI_低功耗SAR_ADC设计_图3.png');
 assert.equal(imageFilename({source:'cnki',year:2021,title:'某某研究'},figureLabel('图3-1'),0,4,'.jpg'),'2021_CNKI_某某研究_图3-1.jpg');
 assert.equal(imageFilename({source:'arxiv',id:'hep-th/9901001v1',title:'Strings'},null,0,3,'.svg'),'arXivhep-th_9901001v1_Strings_img01.svg');
});

test('figures without numbers use zero-padded order and missing metadata is skipped',()=>{
 assert.equal(sequentialImageKey(0,12),'img01');assert.equal(sequentialImageKey(8,9),'img09');assert.equal(sequentialImageKey(4,150),'img005');
 assert.equal(imageFilename(undefined,null,1,5,'.png'),'img02.png');
 assert.equal(imageFilename({source:'ieee'},null,0,1,'.webp'),'IEEE_img01.webp');
 assert.equal(imageFilename({source:'ieee',year:'n.d.',venue:'ISSCC',title:'   '},figureLabel('Fig. 1'),0,1),'ISSCC_Fig1.png');
 assert.equal(imageFilename({source:'ieee',venue:'JSSC'},null,0,1,'bad ext'),'JSSC_img01.png');
});

test('long titles are truncated so the whole filename stays OS-safe',()=>{
 const title=Array.from({length:40},(_,i)=>'Word'+i).join(' ');
 const name=imageFilename({source:'ieee',year:2020,venue:'TCAS-I',title},figureLabel('Fig. 7'),0,1,'.png');
 assert.match(name,/^2020_TCAS-I_Word0_Word1_.*_Fig7\.png$/);
 assert.ok(new TextEncoder().encode(name).length<=205);
 assert.doesNotMatch(name,/[/\\:*?"<>|\u0000-\u001f]/);
 const cjk=imageFilename({source:'cnki',year:2022,title:'超'.repeat(200)},figureLabel('图 9'),0,1,'.png');
 assert.match(cjk,/^2022_CNKI_超+_图9\.png$/);assert.ok(new TextEncoder().encode(cjk).length<=205);
});

test('image extensions come from MIME type, then URL path, then PNG',()=>{
 assert.equal(imageExtension('image/png'),'.png');assert.equal(imageExtension('image/jpeg'),'.jpg');
 assert.equal(imageExtension('image/webp'),'.webp');assert.equal(imageExtension('image/svg+xml; charset=utf-8'),'.svg');
 assert.equal(imageExtension('image/gif'),'.gif');
 assert.equal(imageExtension('application/octet-stream','/api/assets/fig.JPEG?ready=3'),'.jpg');
 assert.equal(imageExtension('','https://example.org/a/b.svg#x'),'.svg');
 assert.equal(imageExtension(null,'/api/assets/42'),'.png');
});

test('alternative text counts as a caption only when meaningful',()=>{
 assert.equal(meaningfulAlt('Block diagram of the receiver'),'Block diagram of the receiver');
 for(const alt of ['','  ','img','Image 3','figure','图片','fig3.png','/api/assets/1','https://x.org/a','x'])assert.equal(meaningfulAlt(alt),'',alt);
 assert.equal(meaningfulAlt('图片暂不可用',['图片暂不可用']),'');
});
