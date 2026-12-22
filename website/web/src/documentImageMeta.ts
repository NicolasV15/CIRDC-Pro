// Figure labels, captions and download names for images in the document reader.
// The pure helpers run under Node tests; the DOM helpers only touch the DOM when called.

export type DocumentImageSource='ieee'|'arxiv'|'cnki';
/** Paper fields used to name downloaded figures; every field is optional. */
export type DocumentImagePaperMeta={source:DocumentImageSource;year?:string|number|null;venue?:string|null;id?:string|null;title?:string|null};
/** `key` is the filename form (`Fig3a`, `图3-1`); `display` is the human form (`Fig. 3a`, `图 3-1`). */
export type FigureLabel={key:string;display:string};
/** `caption` is plain text (alt fallback, labels, tests); `richCaption` keeps the reader's formatting and rendered formulas. */
export type DocumentImageInfo={src:string;alt:string;caption:string;label:FigureLabel|null;width:number;height:number;richCaption?:DocumentFragment|null};

const kinds:Record<string,{key:string;display:string}>={fig:{key:'Fig',display:'Fig. '},tab:{key:'Table',display:'Table '},'图':{key:'图',display:'图 '},'表':{key:'表',display:'表 '}};
const labelPattern=/^[\s([{【「]*(?:(fig(?:ure)?\.?|tab(?:le)?\.?)|(图|表))\s*(S?\d+(?:[-.]\d+)*)(?:([a-z])(?![a-z])|\s*[(（]([a-z])[)）])?/i;

/** Reads a leading figure or table number: `Fig. 3`, `Figure 3a`, `FIG. 12`, `图 3`, `图3-1`, `Table II` is ignored. */
export function figureLabel(text:string|null|undefined):FigureLabel|null{
 const value=(text||'').normalize('NFKC').replace(/[\u2010-\u2015\u2212]/g,'-');
 const match=value.match(labelPattern);if(!match)return null;
 const kind=match[1]?kinds[match[1].slice(0,3).toLowerCase()]:kinds[match[2]];
 const number=match[3].replace(/^s/,'S'),letter=(match[4]||match[5]||'').toLowerCase();
 return {key:kind.key+number+letter,display:kind.display+number+letter};
}

/** Adds a sub-figure letter, e.g. `(a)` under `Fig. 3`, when the label has none. */
function withSubfigure(label:FigureLabel,captions:string[]){
 if(/[a-z]$/i.test(label.key))return label;
 const letter=captions.map(caption=>caption.match(/^\s*[(（]([a-z])[)）]/i)?.[1]).find(Boolean)?.toLowerCase();
 return letter?{key:label.key+letter,display:label.display+letter}:label;
}

const controls=/[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u2069\ufeff]/g;
const illegal=/[/\\:*?"<>|]/g;
/** Makes one filename segment OS-safe; separators collapse to `_`. Dots survive only with `keepDots`. */
export function sanitizeFilenameSegment(value:string,keepDots=false){
 return value.normalize('NFC').replace(controls,' ').replace(illegal,' ')
  .replace(keepDots?/[^\p{L}\p{M}\p{N}.\-]+/gu:/[^\p{L}\p{M}\p{N}\-]+/gu,'_')
  .replace(/[_.-]*_[_.-]*/g,'_').replace(/^[_.\-\s]+|[_.\-\s]+$/g,'');
}

const encoder=new TextEncoder();
const byteLength=(value:string)=>encoder.encode(value).length;
function trimToBytes(value:string,budget:number){let used=0,result='';for(const char of value){const size=byteLength(char);if(used+size>budget)break;result+=char;used+=size;}return result.replace(/[_.\-]+$/g,'');}
const han=/\p{Script=Han}/u;
const breakWords=new Set(['with','for','using','based','via','in','on','through','toward','towards','by','under','from']);

/** A readable short form of a paper title: `A Low-Power SAR ADC With …` → `LowPower_SAR_ADC`. */
export function shortPaperTitle(title:string|null|undefined,maxBytes=60){
 let value=(title||'').normalize('NFKC').replace(/<[^>]*>/g,'').replace(/\\mu(?![a-zA-Z])\s*/g,'u').replace(/\\[a-zA-Z]+\s*/g,' ').replace(/[$^{}]/g,'').replace(/~/g,' ').replace(/['’`]/g,'').replace(/&[a-z]+;/gi,' ').replace(/\s+/g,' ').trim();
 if(!value)return '';
 const colon=value.match(/^([^:：]{2,}?)\s*[:：]/);if(colon)value=colon[1];
 value=value.replace(/([\p{L}\p{N}])-(?=[\p{L}\p{N}])/gu,'$1');
 if(han.test(value))return trimToBytes(sanitizeFilenameSegment(value),Math.min(maxBytes,66));
 // Decimal points such as `0.5V` stay; other dots and punctuation separate words.
 const words=value.split(/\s+/).flatMap(word=>sanitizeFilenameSegment(word,true).replace(/(?<!\d)\.|\.(?!\d)/g,'_').split('_')).filter(Boolean);
 while(words.length>1&&/^(?:a|an|the)$/i.test(words[0]))words.shift();
 const cut=words.findIndex((word,index)=>index>=2&&breakWords.has(word.toLowerCase()));
 const kept=cut>0?words.slice(0,cut):words;
 let result='';for(const word of kept.slice(0,6)){const next=result?result+'_'+word:word;if(byteLength(next)>maxBytes)break;result=next;}
 return result||trimToBytes(kept[0]||'',maxBytes);
}

function filenameYear(value:unknown){return String(value??'').match(/(?:^|\D)((?:18|19|20|21)\d\d)(?!\d)/)?.[1]||'';}
function venueSegment(meta:DocumentImagePaperMeta){
 const id=sanitizeFilenameSegment(String(meta.id||''),true);
 if(meta.source==='arxiv')return id?'arXiv'+id.replace(/^arxiv[_:]?/i,''):'arXiv';
 if(meta.source==='cnki')return 'CNKI';
 const venue=sanitizeFilenameSegment(String(meta.venue||''),true);
 return venue||(id?'IEEE_'+id:'IEEE');
}
/** Zero-padded order used when a figure has no number: `img01`, `img02`. */
export function sequentialImageKey(index:number,total=index+1){return 'img'+String(index+1).padStart(Math.max(2,String(Math.max(total,index+1)).length),'0');}

const extensions:Record<string,string>={'image/png':'.png','image/jpeg':'.jpg','image/jpg':'.jpg','image/pjpeg':'.jpg','image/webp':'.webp','image/svg+xml':'.svg','image/gif':'.gif','image/avif':'.avif','image/bmp':'.bmp'};
/** File extension from the downloaded MIME type, else the URL path, else `.png`. */
export function imageExtension(mime?:string|null,url?:string|null){
 const type=(mime||'').split(';')[0].trim().toLowerCase();
 if(extensions[type])return extensions[type];
 let path='';try{path=new URL(url||'','http://localhost').pathname;}catch{path=url||'';}
 const ext=path.match(/\.(png|jpe?g|webp|svg|gif|avif|bmp)$/i)?.[1].toLowerCase();
 return ext?'.'+(ext==='jpeg'?'jpg':ext):'.png';
}

/** `年份_刊会或编号_短标题_图号.扩展名`, for example `2024_JSSC_LowPower_SAR_ADC_Fig3.png`. */
export function imageFilename(meta:DocumentImagePaperMeta|undefined,label:FigureLabel|null,index:number,total:number,extension='.png'){
 const figure=sanitizeFilenameSegment(label?.key||'',true)||sequentialImageKey(index,total);
 const head=meta?[filenameYear(meta.year),venueSegment(meta)].filter(Boolean):[];
 const fixed=[...head,figure].join('_');
 const title=meta?shortPaperTitle(meta.title,Math.max(0,Math.min(60,180-byteLength(fixed)))):'';
 const stem=[...head,title,figure].filter(Boolean).join('_').replace(/_+/g,'_');
 const ext=/^\.[a-z0-9]{2,5}$/i.test(extension)?extension.toLowerCase():'.png';
 return trimToBytes(stem,200)+ext;
}

const genericAlt=/^(?:img|image|images|figure|fig|graphic|graphics|picture|photo|icon|图片|图像|插图|图)[\s_\-.]*\d*$/i;
/** Alternative text worth showing as a caption: not empty, a file name, a URL or a placeholder. */
export function meaningfulAlt(alt:string|null|undefined,placeholders:string[]=[]){
 const value=(alt||'').replace(/\s+/g,' ').trim();
 if(value.length<2||genericAlt.test(value)||placeholders.includes(value))return '';
 if(/\.(png|jpe?g|gif|webp|svg|bmp|tiff?|eps)$/i.test(value)||/^(?:https?:|data:|blob:|\/)/i.test(value))return '';
 return value;
}

/** Visible caption text: formulas read as their TeX source, controls and hidden MathML are skipped. */
export function captionText(node:Element){
 const clone=node.cloneNode(true) as Element;
 for(const math of clone.querySelectorAll<HTMLElement>('.doc-math')){const tex=math.dataset.copyTex;if(tex)math.replaceWith(clone.ownerDocument.createTextNode('$'+tex+'$'));}
 for(const hidden of clone.querySelectorAll('button,script,style,.katex-mathml,.document-math-source,[aria-hidden="true"]'))hidden.remove();
 return (clone.textContent||'').replace(/\s+/g,' ').trim();
}

const captionSelector=':scope>figcaption,:scope>.figcaption,:scope>.ltx_caption,:scope>.caption,:scope>.fig-caption';
/** Caption elements around an image with their text, innermost first, up to the document body. */
function captionEntries(img:Element){
 const entries:Array<{text:string;node:Element}>=[];let node=img.parentElement,depth=0;
 while(node&&depth<6&&!node.classList.contains('document-body')){
  for(const caption of node.querySelectorAll(captionSelector)){if(caption.contains(img))continue;const text=captionText(caption);if(text&&!entries.some(entry=>entry.text===text))entries.push({text,node:caption});}
  node=node.parentElement;depth++;
 }
 return entries;
}
/** Captions around an image, innermost first, up to the document body. */
export function imageCaptions(img:Element){return captionEntries(img).map(entry=>entry.text);}

// Rich captions: rendered formulas and inline formatting stay; controls, embeds, links and ids go.
const dropSelector='button,script,style,link,meta,iframe,frame,object,embed,form,input,textarea,select,option,label,video,audio,canvas,img,picture,source,track,template,noscript,dialog,figure,table,foreignObject,animate,animateMotion,animateTransform,set,use,image,.document-math-source,[data-copy-ui],[data-copy-source-widget],[hidden]';
const dropAttributes=new Set(['id','href','xlink:href','src','srcset','action','formaction','for','name','tabindex','contenteditable','draggable','autofocus','target','rel','ping','aria-controls','aria-describedby','aria-labelledby','aria-owns','aria-expanded','role']);
function cleanAttributes(el:Element){
 const inKatex=!!el.closest('.katex');
 for(const attribute of Array.from(el.attributes)){
  const name=attribute.name.toLowerCase();
  if(name.startsWith('on')||dropAttributes.has(name)||(name==='style'&&(!inKatex||/url\s*\(|expression\s*\(|@import|position\s*:\s*fixed|z-index/i.test(attribute.value))))el.removeAttribute(attribute.name);
 }
}
/** A detached, cleaned copy of one caption element's contents, safe to show inside the viewer. */
export function richCaptionContent(node:Element):DocumentFragment{
 const doc=node.ownerDocument,clone=node.cloneNode(true) as Element;
 for(const drop of Array.from(clone.querySelectorAll(dropSelector)))drop.remove();
 // Links become plain spans so a click inside the viewer never leaves the figure.
 for(const link of Array.from(clone.querySelectorAll('a'))){
  const span=doc.createElement('span');span.className='doc-viewer-caption-link';
  for(const attribute of Array.from(link.attributes))if(attribute.name.startsWith('data-copy-'))span.setAttribute(attribute.name,attribute.value);
  span.append(...Array.from(link.childNodes));link.replaceWith(span);
 }
 for(const el of Array.from(clone.querySelectorAll('*')))cleanAttributes(el);
 const fragment=doc.createDocumentFragment();fragment.append(...Array.from(clone.childNodes));
 return fragment;
}
/** Several captions (figure, then sub-figure) as one fragment, one caption per line. */
function combinedRichCaption(nodes:Element[]){
 if(!nodes.length)return null;
 const doc=nodes[0].ownerDocument,fragment=doc.createDocumentFragment();
 nodes.forEach((node,index)=>{
  if(index)fragment.append(doc.createElement('br'));
  const part=doc.createElement('span');part.className='doc-viewer-caption-part';part.append(richCaptionContent(node));fragment.append(part);
 });
 return fragment;
}

/** Everything the viewer shows or names for one loaded image. */
export function describeDocumentImage(img:HTMLImageElement,placeholders:string[]=[]):DocumentImageInfo{
 const entries=captionEntries(img),captions=entries.map(entry=>entry.text);
 const labelled=captions.findIndex(caption=>figureLabel(caption));
 const alt=meaningfulAlt(img.getAttribute('alt'),placeholders);
 let label:FigureLabel|null=null;
 if(labelled>=0)label=withSubfigure(figureLabel(captions[labelled])!,captions.slice(0,labelled));
 else label=figureLabel(alt);
 const ordered=[...captions].reverse();
 const caption=ordered.length?ordered.join('\n'):alt;
 const richCaption=combinedRichCaption([...entries].reverse().map(entry=>entry.node));
 return {src:img.currentSrc||img.src,alt:img.getAttribute('alt')||'',caption,label,width:img.naturalWidth,height:img.naturalHeight,richCaption};
}

/** Loaded, non-failed images inside a container, in document order. */
export function viewerImages(container:ParentNode){
 return Array.from(container.querySelectorAll<HTMLImageElement>('img:not([data-failed="1"])')).filter(img=>img.complete&&img.naturalWidth>0);
}
