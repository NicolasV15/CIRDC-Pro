export type Acquisition={
 state:string;
 request_id?:string|null;
 retry_after?:number|null;
 retry_after_seconds?:number|null;
 next_action?:string|null;
 queue_position?:number|null;
};

type PdfDetail={
 acquisition?:Acquisition;
 resources?:{resources?:{pdf?:{state:string}}};
};
export function hasLocalPdf(paper:PdfDetail|null){
 return paper?.resources?.resources?.pdf?.state==='ready';
}

const activeAcquisition=new Set(['queued','downloading','staged','converting']);
const maxPdfChecks=3;
export type Tracking={
 receipt:Acquisition;
 checks:number;
 phase:'idle'|'polling'|'checking'|'exhausted'|'error'|'manual'|'confirmed';
};

// A receipt can omit its ID (including when the local bundle has arrived).
// Keep the budget across status refreshes, even if a request returns to the queue.
export function trackAcquisition(receipt:Acquisition,previous?:Tracking):Tracking{
 const checks=previous?.checks??0;
 const request_id=receipt.request_id??previous?.receipt.request_id;
 let phase:Tracking['phase']='idle';
 if(receipt.state==='ready')phase=checks>=maxPdfChecks?'exhausted':'checking';
 else if(activeAcquisition.has(receipt.state)||
  (previous?.phase==='polling'&&receipt.state==='unavailable'&&receipt.next_action==='wait'))phase='polling';
 return {receipt:{...receipt,request_id},checks,phase};
}

export function recheckPdf(current:Tracking):Tracking{
 if(current.phase!=='error'&&current.phase!=='exhausted')return current;
 return {...current,phase:'manual'};
}

export function verifyPdf(current:Tracking,paper:PdfDetail|null):Tracking{
 if(current.phase!=='checking'&&current.phase!=='manual')return current;
 if(hasLocalPdf(paper))return {...current,phase:'confirmed'};
 const receipt=paper?.acquisition;
 if(!paper||(receipt?.state==='unavailable'&&receipt.next_action==='wait')){
  return {...current,phase:'error'};
 }
 // A manual check runs one detail GET without restarting automatic checks.
 const checks=current.phase==='manual'?maxPdfChecks:current.checks+1;
 return trackAcquisition(receipt??current.receipt,{...current,checks});
}
