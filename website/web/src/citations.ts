export type CitationStyle = 'bibtex' | 'ieee' | 'gbt2025';
type Author = {firstName?: string; lastName?: string; preferredName?: string; name?: string};
export type CitationRecord = {
 articleTitle?: string; authors?: Author[]; articleContentType?: string;
 publicationTitle?: string; publicationYear?: string | number; publicationDate?: string;
 volume?: string | number; issue?: string | number; startPage?: string | number;
 endPage?: string | number; doi?: string; publisher?: string;
 source?:'ieee'|'arxiv'|'cnki';sourceId?:string;sourceVersion?:number;
 degree?:'doctoral'|'master'|'unknown';institution?:string;advisors?:string[];major?:string;cnkiUrl?:string;
};

const entities: Record<string, string> = {amp:'&',lt:'<',gt:'>',quot:'"',apos:"'",nbsp:' ',mu:'μ',micro:'µ',deg:'°',times:'×',minus:'−',plusmn:'±',alpha:'α',beta:'β',gamma:'γ',Delta:'Δ',Omega:'Ω',pi:'π',sigma:'σ'};
export function decodeTextEntities(value:string):string {
 return value.replace(/&(#x[\da-f]+|#\d+|[a-z]+);/gi,(original,key:string)=>{
   if(key[0]!=='#')return entities[key] ?? original;
   const number=key[1]?.toLowerCase()==='x'?parseInt(key.slice(2),16):parseInt(key.slice(1),10);
   return number>0&&number<=0x10ffff&&!(number>=0xd800&&number<=0xdfff)?String.fromCodePoint(number):original;
  });
}
export function citationText(value: unknown,trim=true,preserveWhitespace=false): string {
 const text=decodeTextEntities((typeof value === 'string' || typeof value === 'number' ? String(value) : '')
  .replace(/<\/?[a-z][\w:.-]*(?:\s[^<>]*?)?\s*\/?>/gi,''));
 const normalized=preserveWhitespace?text:text.replace(/[\s\u0000-\u001f]+/g,' ');
 return trim?normalized.trim():normalized;
}
function tex(value: string): string {
 const replacements: Record<string,string> = {'\\':'\\textbackslash{}','{':'\\{','}':'\\}','%':'\\%','&':'\\&','#':'\\#','_':'\\_','$':'\\$','~':'\\textasciitilde{}','^':'\\textasciicircum{}','μ':'\\ensuremath{\\mu}','µ':'\\ensuremath{\\mu}','°':'\\ensuremath{^{\\circ}}','Ω':'\\ensuremath{\\Omega}','Δ':'\\ensuremath{\\Delta}','α':'\\ensuremath{\\alpha}','β':'\\ensuremath{\\beta}','γ':'\\ensuremath{\\gamma}','π':'\\ensuremath{\\pi}','σ':'\\ensuremath{\\sigma}','×':'\\ensuremath{\\times}','±':'\\ensuremath{\\pm}','−':'-','<':'\\textless{}','>':'\\textgreater{}','≤':'\\ensuremath{\\leq}','≥':'\\ensuremath{\\geq}'};
 return [...value].map(char=>replacements[char] ?? char).join('');
}
function initials(given: string): string {
 return given.split(/\s+/).filter(Boolean).map(word=>word.split('-').map(part=>part.split('.').filter(Boolean).map(piece=>[...piece][0]+'.').join('')).join('-')).join(' ');
}
function names(record: CitationRecord) {
 return (Array.isArray(record.authors)?record.authors:[]).map(author=>{
  const first=citationText(author?.firstName),last=citationText(author?.lastName);
  const full=citationText(author?.preferredName || author?.name) || [first,last].filter(Boolean).join(' ');
  return {first,last,full};
 }).filter(author=>author.full);
}
function yearOf(record: CitationRecord) {
 const year=citationText(record.publicationYear);
 return /^\d{4}$/.test(year)?year:'';
}
function earlyDate(raw: unknown,year: string): string {
 const value=citationText(raw);
 const iso=value.match(/^(\d{4})-(\d{2})-(\d{2})(?:T.*)?$/);
 const months=['Jan.','Feb.','Mar.','Apr.','May','Jun.','Jul.','Aug.','Sep.','Oct.','Nov.','Dec.'];
 if(iso&&+iso[2]>=1&&+iso[2]<=12&&+iso[3]>=1&&+iso[3]<=31)return `${months[+iso[2]-1]} ${+iso[3]}, ${iso[1]}`;
 return value || year;
}
export function localCitationDate(date=new Date()): string {
 return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
}

/** Format only the available source metadata; Xplore document IDs are not publisher article numbers. */
export function buildCitations(record: CitationRecord,number: string,accessed=localCitationDate()) {
 if(!/^\d{1,64}$/.test(number))throw new Error('Invalid article number');
 const title=citationText(record.articleTitle),publication=citationText(record.publicationTitle),authors=names(record),year=yearOf(record);
 const kind=citationText(record.articleContentType),conference=kind==='Conferences';
 const early=/early\s*access/i.test(kind)||/^PP$/i.test(citationText(record.volume));
 const volume=early?'':citationText(record.volume),issue=early?'':citationText(record.issue);
 const start=early?'':citationText(record.startPage),end=early?'':citationText(record.endPage);
 const pages=start ? start+(end&&end!==start?'–'+end:'') : '';
 const candidate=citationText(record.doi).replace(/^(?:https?:\/\/(?:dx\.)?doi\.org\/|doi:\s*)/i,'');
 const doi=/^10\.\d+\/\S+$/.test(candidate)?candidate:'';
 const arxiv=record.source==='arxiv';
 const cnki=record.source==='cnki';
 if(arxiv&&(!/^(?:\d{4}\.\d{4,5}|[a-z][a-z.-]+\/\d{7})$/.test(record.sourceId||'')||!Number.isInteger(record.sourceVersion)||Number(record.sourceVersion)<1))throw new Error('Invalid arXiv identity');
 const sourceId=arxiv?record.sourceId+'v'+record.sourceVersion:cnki?citationText(record.sourceId):'';
 const safeCnkiUrl=cnki&&/^https:\/\/[a-z0-9.-]*cnki\.(?:net|com\.cn)\//i.test(citationText(record.cnkiUrl))?citationText(record.cnkiUrl):'';
 const url=arxiv?'https://arxiv.org/abs/'+sourceId:cnki?safeCnkiUrl:doi?'https://doi.org/'+doi:'https://ieeexplore.ieee.org/document/'+number;
 const institution=citationText(record.institution||record.publicationTitle);
 const missing: string[]=[];
 if(!title)missing.push('title');if(!authors.length)missing.push('authors');if(cnki?!institution:!publication)missing.push('publication');if(!year)missing.push('year');
 if(early&&!citationText(record.publicationDate))missing.push('online_date');

 const bibType=cnki?(record.degree==='doctoral'?'phdthesis':'mastersthesis'):conference?'inproceedings':/^(Journals|Magazines|Early Access Articles)$/i.test(kind)||early?'article':'misc';
 const fields: [string,string][]=[];
 if(authors.length)fields.push(['author',authors.map(author=>author.first&&author.last?tex(author.last)+', '+tex(author.first):'{'+tex(author.full)+'}').join(' and ')]);
 if(title)fields.push(['title','{'+tex(title)+'}']);
 if(cnki){
  if(institution)fields.push(['school','{'+tex(institution)+'}']);
  if(year)fields.push(['year',year]);
  const noteParts=[record.advisors?.length?'导师: '+record.advisors.join(', '):'',citationText(record.major)].filter(Boolean);
  if(noteParts.length)fields.push(['note','{'+tex(noteParts.join('; '))+'}']);
  if(doi)fields.push(['doi',tex(doi)]);
  if(url)fields.push(['url',tex(url)]);
 }else{
  if(publication)fields.push([conference?'booktitle':bibType==='article'?'journal':'howpublished',tex(publication)]);
  if(year)fields.push(['year',year]);if(volume)fields.push(['volume',tex(volume)]);if(issue)fields.push(['number',tex(issue)]);
  if(pages)fields.push(['pages',tex(pages.replace('–','--'))]);
  if(conference&&citationText(record.publisher))fields.push(['publisher',tex(citationText(record.publisher))]);
  if(early)fields.push(['note','Early Access']);if(doi)fields.push(['doi',tex(doi)]);fields.push(['url',tex(url)]);
  if(arxiv){fields.push(['archivePrefix','arXiv'],['eprint',sourceId]);}
 }
 const citeKey=arxiv?'arxiv'+sourceId.replace(/[^a-zA-Z0-9]/g,'_'):cnki?'cnki'+(sourceId||number).replace(/[^a-zA-Z0-9]/g,'_'):'ieee'+number;
 const bibtex=`@${bibType}{${citeKey},\n`+fields.map(([key,value])=>`  ${key} = {${value}}`).join(',\n')+'\n}';

 const ieeeNames=authors.map(author=>author.first&&author.last?initials(author.first)+' '+author.last:author.full);
 const ieeeAuthors=ieeeNames.length>6?ieeeNames[0]+' et al.':ieeeNames.length>1?ieeeNames.slice(0,-1).join(', ')+(ieeeNames.length>2?', and ':' and ')+ieeeNames.at(-1):ieeeNames[0]||'';
 const ieeeParts=cnki?[record.degree==='doctoral'?'Ph.D. dissertation':record.degree==='master'?'M.S. thesis':'Dissertation/Thesis',institution,year]:[publication?(conference?'in ':'')+publication:''];
 if(!cnki){
  if(early)ieeeParts.push('early access');
  if(volume)ieeeParts.push('vol. '+volume);if(issue)ieeeParts.push('no. '+issue);
  if(pages)ieeeParts.push((start===end||!end?'p. ':'pp. ')+pages);
  const date=early?earlyDate(record.publicationDate,year):conference?year:citationText(record.publicationDate)||year;
  if(date)ieeeParts.push(date);
 }
 const ieee=(ieeeAuthors?ieeeAuthors+', ':'')+(title?'“'+title+',” ':'')+ieeeParts.filter(Boolean).join(', ')+(doi?', doi: '+doi+'.':url?'. [Online]. Available: '+url:'.');

 const gbtNames=authors.slice(0,3).map(author=>author.first&&author.last?author.last.toUpperCase()+' '+initials(author.first).replace(/[.-]/g,' ').replace(/\s+/g,' ').trim():author.full);
 if(authors.length>3)gbtNames.push('et al.');
 let gbt=gbtNames.length?gbtNames.join(', ')+'. ':'';
 if(title)gbt+=title;
 gbt+=cnki?'[D]. ':arxiv?'[EB/OL]. ':conference?'[C]//':early?'[J/OL]. ':'[J]. ';
 gbt+=cnki?institution:publication;
 if(year)gbt+=((cnki?institution:publication)?', ':'')+year;
 if(!cnki){
  if(volume)gbt+=', '+volume;if(issue)gbt+='('+issue+')';if(pages)gbt+=': '+pages;
  if(early&&/^\d{4}-\d{2}-\d{2}$/.test(accessed))gbt+='['+accessed+']';
 }
 gbt+='.';
 if(doi)gbt+=' DOI: '+doi+'.';else if((arxiv||early||!publication)&&!cnki&&url)gbt+=' '+url;
 return {values:{bibtex,ieee,gbt2025:gbt},missing,earlyAccess:early,unstructuredAuthors:authors.some(author=>!author.first||!author.last)};
}
