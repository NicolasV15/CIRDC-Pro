import assert from 'node:assert/strict';
import {test} from 'node:test';
import {backdropTone,contrastRatio,isCustomBackdrop,normalizeImageBackdrop,parseColor,relativeLuminance,resolveBackdropPalette} from '../src/imageBackdrop.ts';

test('backdrop values are validated and lower-cased like the account API',()=>{
 for(const value of ['auto','white','gray','dark','#1a2b3c'])assert.equal(normalizeImageBackdrop(value),value);
 assert.equal(normalizeImageBackdrop(' #ABCDEF '),'#abcdef');
 for(const value of ['#fff','rgb(1,2,3)','javascript:alert(1)','black','',null,7])assert.equal(normalizeImageBackdrop(value),null);
 assert.equal(isCustomBackdrop('#00ff00'),true);assert.equal(isCustomBackdrop('dark'),false);
});

test('colours parse from hex and rgb forms and luminance follows WCAG',()=>{
 assert.equal(parseColor('#FfF'),'#ffffff');assert.equal(parseColor('rgb(12, 13, 16)'),'#0c0d10');assert.equal(parseColor('rgba(255 0 0 / .5)'),'#ff0000');
 assert.equal(parseColor('var(--x)'),null);
 assert.equal(relativeLuminance('#ffffff'),1);assert.equal(relativeLuminance('#000000'),0);
 assert.ok(Math.abs(contrastRatio('#000000','#ffffff')-21)<1e-9);
});

test('the control tone keeps the higher contrast for any background',()=>{
 assert.equal(backdropTone('#ffffff'),'light');assert.equal(backdropTone('#f5e6c8'),'light');assert.equal(backdropTone('#ff0000'),'light');
 assert.equal(backdropTone('#0c0d10'),'dark');assert.equal(backdropTone('#3a1f5d'),'dark');assert.equal(backdropTone('#1565c0'),'dark');
 for(const hex of ['#777777','#808080','#2e7d32','#c62828','#ffd54f','#00838f']){
  const palette=resolveBackdropPalette(hex as `#${string}`);
  for(const token of ['--viewer-ink','--viewer-muted','--viewer-caption'])assert.ok(contrastRatio(palette.bg,palette.vars[token])>=4.5,hex+token);
 }
});

test('presets use stylesheet tokens while auto and custom colours inject inline variables',()=>{
 assert.deepEqual(resolveBackdropPalette('dark'),{key:'dark',bg:'#0c0d10',mat:'#24272d',tone:'dark',vars:{}});
 assert.equal(resolveBackdropPalette('gray').tone,'light');
 assert.equal(resolveBackdropPalette('auto',{scheme:'dark',bg:''}).key,'dark');
 assert.equal(resolveBackdropPalette('auto',{scheme:'light'}).key,'white');
 const themed=resolveBackdropPalette('auto',{scheme:'dark',bg:'#1b1d22'});
 assert.equal(themed.key,'custom');assert.equal(themed.tone,'dark');assert.equal(themed.vars['--viewer-bg'],'#1b1d22');
 assert.match(themed.vars['--viewer-top-scrim'],/rgba\(27,29,34,0\.95\)/);
});
