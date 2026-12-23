(function(config,fontIdsConfig){
 'use strict';
 var key='siftra.ui.theme.v1',pairKey='siftra.ui.theme-pair.v1',fontKey='siftra.ui.font.v1',defaultPair='plain-white:graphite';
 var legacyKey='cirdc.ui.theme.v1',legacyPairKey='cirdc.ui.theme-pair.v1',legacyFontKey='cirdc.ui.font.v1';
 var listeners=new Set(),fontListeners=new Set(),media;
 var ids=new Set(config.map(function(t){return t.id;}));
 var lightIds=new Set(config.filter(function(t){return t.scheme==='light';}).map(function(t){return t.id;}));
 var darkIds=new Set(config.filter(function(t){return t.scheme==='dark';}).map(function(t){return t.id;}));
 var fontIds=new Set(Array.isArray(fontIdsConfig)&&fontIdsConfig.length?fontIdsConfig:['serif','sans','system']);
 function normalize(value){return value==='system'||ids.has(value)?value:'system';}
 function normalizePair(value){
  if(typeof value!=='string')return defaultPair;
  var parts=value.split(':');
  if(parts.length!==2)return defaultPair;
  var l=lightIds.has(parts[0])?parts[0]:'plain-white';
  var d=darkIds.has(parts[1])?parts[1]:'graphite';
  return l+':'+d;
 }
 function normalizeFont(value){return fontIds.has(value)?value:'serif';}
 function readMigrated(nextKey,oldKey){
  var current=localStorage.getItem(nextKey);
  if(current!==null&&current!=='')return current;
  var legacy=localStorage.getItem(oldKey);
  if(legacy!==null&&legacy!==''){
   try{localStorage.setItem(nextKey,legacy);}catch(e){}
   return legacy;
  }
  return current;
 }
 var browserPreference='system',browserPair=defaultPair,browserFont='serif';
 try{browserPreference=normalize(readMigrated(key,legacyKey));}catch(e){}
 try{browserPair=normalizePair(readMigrated(pairKey,legacyPairKey));}catch(e){}
 try{browserFont=normalizeFont(readMigrated(fontKey,legacyFontKey));}catch(e){}
 var preference=browserPreference,pair=browserPair,font=browserFont,snapshot='',accountThemeMode=false,accountFontMode=false;
 try{media=window.matchMedia('(prefers-color-scheme: dark)');}catch(e){media={matches:false};}
 function apply(nextPref,nextPair){
  var prevPair=pair;
  preference=normalize(nextPref);
  pair=normalizePair(nextPair===undefined?pair:nextPair);
  var parts=pair.split(':');
  var effective=preference==='system'?(media.matches?parts[1]:parts[0]):preference;
  var theme=config.find(function(t){return t.id===effective;});
  document.documentElement.dataset.theme=effective;
  document.documentElement.dataset.themePreference=preference;
  document.documentElement.dataset.themePair=pair;
  document.documentElement.style.colorScheme=theme.scheme;
  var meta=document.querySelector('meta[name="theme-color"]');
  if(!meta){meta=document.createElement('meta');meta.name='theme-color';document.head.appendChild(meta);}
  meta.content=theme.bg;
  var icon=document.querySelector('link[rel~="icon"]');
  if(!icon){icon=document.createElement('link');icon.rel='icon';document.head.appendChild(icon);}
  icon.type='image/svg+xml';icon.href=theme.icon;
  var next=preference+'/'+effective;
  if(next!==snapshot||pair!==prevPair){snapshot=next;listeners.forEach(function(listener){listener();});}
 }
 function applyFont(nextFont){
  var normalized=normalizeFont(nextFont);
  document.documentElement.dataset.font=normalized;
  if(normalized!==font){font=normalized;fontListeners.forEach(function(listener){listener();});}
 }
 // Account methods keep browser-local anonymous preferences untouched (even when localStorage is blocked).
 window.SiftraTheme={
  getSnapshot:function(){return snapshot;},
  getPairSnapshot:function(){return pair;},
  getBrowserPreference:function(){return browserPreference;},
  getBrowserPair:function(){return browserPair;},
  getBrowserFont:function(){return browserFont;},
  setAccountMode:function(active){accountThemeMode=!!active;accountFontMode=!!active;},
  setPreference:function(value){
   browserPreference=normalize(value);
   try{localStorage.setItem(key,browserPreference);}catch(e){}
   if(!accountThemeMode)apply(browserPreference,pair);
  },
  setPair:function(value){
   browserPair=normalizePair(value);
   try{localStorage.setItem(pairKey,browserPair);}catch(e){}
   if(!accountThemeMode)apply(preference,browserPair);
  },
  applyAccount:function(value,pairValue){
   accountThemeMode=true;
   apply(value,pairValue);
  },
  applyAccountPair:function(value){
   accountThemeMode=true;
   apply(preference,value);
  },
  restore:function(){
   accountThemeMode=false;
   try{browserPreference=normalize(readMigrated(key,legacyKey));}catch(e){}
   try{browserPair=normalizePair(readMigrated(pairKey,legacyPairKey));}catch(e){}
   apply(browserPreference,browserPair);
  },
  subscribe:function(listener){listeners.add(listener);return function(){listeners.delete(listener);};},
  getFontSnapshot:function(){return font;},
  setFontPreference:function(value){
   browserFont=normalizeFont(value);
   try{localStorage.setItem(fontKey,browserFont);}catch(e){}
   if(!accountFontMode)applyFont(browserFont);
  },
  applyAccountFont:function(value){
   accountFontMode=true;
   applyFont(value);
  },
  restoreFont:function(){
   accountFontMode=false;
   try{browserFont=normalizeFont(readMigrated(fontKey,legacyFontKey));}catch(e){}
   applyFont(browserFont);
  },
  subscribeFont:function(listener){fontListeners.add(listener);return function(){fontListeners.delete(listener);};}
 };
 apply(preference,pair);
 applyFont(font);
 var systemChange=function(){if(preference==='system')apply('system',pair);};
 if(media.addEventListener)media.addEventListener('change',systemChange);else if(media.addListener)media.addListener(systemChange);
 window.addEventListener('storage',function(event){
  if(event.key===key){browserPreference=normalize(event.newValue);if(!accountThemeMode)apply(browserPreference,pair);}
  else if(event.key===pairKey){browserPair=normalizePair(event.newValue);if(!accountThemeMode)apply(preference,browserPair);}
  else if(event.key===fontKey){browserFont=normalizeFont(event.newValue);if(!accountFontMode)applyFont(browserFont);}
  else if(event.key===null){browserPreference='system';browserPair=defaultPair;browserFont='serif';if(!accountThemeMode)apply('system',defaultPair);if(!accountFontMode)applyFont('serif');}
 });
})(/*THEME_CONFIG*/,/*FONT_CONFIG*/);
