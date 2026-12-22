// Download and clipboard actions for the document image viewer.
import {imageExtension} from './documentImageMeta';

export async function fetchImageBlob(src:string){
 const response=await fetch(src,{credentials:'same-origin'});
 if(!response.ok)throw Error('image_fetch_failed');
 return response.blob();
}

/** Saves a same-origin image under `name(extension)`; returns the final filename. */
export async function downloadImage(src:string,name:(extension:string)=>string){
 const blob=await fetchImageBlob(src),filename=name(imageExtension(blob.type,src));
 const url=URL.createObjectURL(blob),link=document.createElement('a');
 link.href=url;link.download=filename;link.rel='noopener';link.hidden=true;
 document.body.append(link);
 try{link.click();}finally{link.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}
 return filename;
}

function loadImage(url:string){
 return new Promise<HTMLImageElement>((resolve,reject)=>{const image=new Image();image.onload=()=>resolve(image);image.onerror=()=>reject(Error('image_decode_failed'));image.src=url;});
}
/** Redraws any browser-decodable image as PNG; SVG without intrinsic size uses the displayed size. */
export async function rasterizeToPng(blob:Blob,fallback?:{width:number;height:number}){
 const url=URL.createObjectURL(blob);
 try{
  const image=await loadImage(url);
  let width=image.naturalWidth||fallback?.width||0,height=image.naturalHeight||fallback?.height||0;
  if(!width||!height)throw Error('image_size_unknown');
  const scale=Math.min(1,8192/Math.max(width,height));width=Math.round(width*scale);height=Math.round(height*scale);
  const canvas=document.createElement('canvas');canvas.width=width;canvas.height=height;
  const context=canvas.getContext('2d');if(!context)throw Error('canvas_unavailable');
  context.drawImage(image,0,0,width,height);
  return await new Promise<Blob>((resolve,reject)=>canvas.toBlob(value=>value?resolve(value):reject(Error('png_encode_failed')),'image/png'));
 }finally{URL.revokeObjectURL(url);}
}

export function canCopyImage(){
 return typeof (globalThis as any).ClipboardItem==='function'&&typeof navigator!=='undefined'&&typeof navigator.clipboard?.write==='function';
}
/** Copies the image as PNG. The PNG is passed as a promise so Safari keeps the user gesture. */
export async function copyImageToClipboard(src:string,fallback?:{width:number;height:number}){
 if(!canCopyImage())throw Error('clipboard_image_unsupported');
 const png=fetchImageBlob(src).then(blob=>blob.type==='image/png'?blob:rasterizeToPng(blob,fallback));
 const Item=(globalThis as any).ClipboardItem;
 png.catch(()=>undefined);
 await navigator.clipboard.write([new Item({'image/png':png})]);
}

export async function copyText(text:string){
 if(typeof navigator.clipboard?.writeText!=='function')throw Error('clipboard_text_unsupported');
 await navigator.clipboard.writeText(text);
}
