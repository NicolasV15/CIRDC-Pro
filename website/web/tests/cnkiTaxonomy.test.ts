import {test} from 'node:test';
import assert from 'node:assert/strict';
import {
  cnkiInstitutionLimit, cnkiSchoolCatalog, cnkiTaxonomyHref, cnkiTierLabel, cnkiTrackLabel, compactCnkiTiers,
  matchingCnkiSchools, selectedCnkiInstitutions, selectedCnkiTiers, selectedCnkiTracks,
  toggleCnkiInstitution, toggleCnkiTier, toggleCnkiTrack,
} from '../src/cnkiTaxonomy.ts';
import {cnkiSearchParameters} from '../src/cnkiCitations.ts';

test('the curated school roster matches the filter tiers and supports aliases and codes', () => {
  assert.equal(cnkiSchoolCatalog.filter(s => s.tiers.includes('me_9')).length, 9);
  assert.equal(cnkiSchoolCatalog.filter(s => s.tiers.includes('me_28')).length, 28);
  assert.equal(cnkiSchoolCatalog.filter(s => s.tiers.includes('cas_ic')).length, 25);
  assert.equal(matchingCnkiSchools('成电')[0].key, 'gdzku');
  assert.equal(matchingCnkiSchools('gKtYj')[0].key, 'gdzxs');
  assert.equal(matchingCnkiSchools('Xidian')[0].key, 'gxadu');
  assert.equal(matchingCnkiSchools('微电子所')[0].key, 'gwdzs');
  const live = [
    {name: '南京工学院', inst_key: 'gdnau', count: 3},
    {name: '东南大学', inst_key: 'gdnau', count: 2},
    {name: '馆藏测试所', inst_key: 'live', count: 1},
  ];
  assert.equal(matchingCnkiSchools('南京工学院', live)[0].count, 5);
  assert.equal(matchingCnkiSchools('馆藏测试所', live)[0].key, 'live');
});

test('taxonomy selections are deduplicated, bounded, and removable individually', () => {
  assert.deepEqual(selectedCnkiTiers('proj_211, me_9, me_9,invalid'), ['me_9', 'proj_211']);
  assert.deepEqual(selectedCnkiTracks('analog_power,invalid,rf_mmwave'), ['analog_power', 'rf_mmwave']);
  assert.equal(toggleCnkiTier('me_9,proj_211', 'proj_211'), 'me_9');
  assert.equal(toggleCnkiTrack('analog_power', 'rf_mmwave'), 'analog_power,rf_mmwave');
  assert.equal(toggleCnkiInstitution('gqhau,东南大学', 'gqhau'), 'gdnau');
  assert.equal(toggleCnkiInstitution('南京工学院,gdnau', 'gdnau'), '');
  const full = Array.from({length: cnkiInstitutionLimit}, (_, i) => 'school' + i).join(',');
  assert.equal(selectedCnkiInstitutions(toggleCnkiInstitution(full, 'overflow')).length, cnkiInstitutionLimit);
});

test('row badges compact nested tiers and use source-scoped URL encoding', () => {
  const tiers = ['me_9', 'me_28', 'ic_phd', 'proj_985', 'proj_211'] as const;
  assert.deepEqual(compactCnkiTiers(tiers), ['me_9', 'ic_phd', 'proj_985']);
  assert.deepEqual(compactCnkiTiers(tiers, ['me_28','proj_211']), tiers);
  assert.equal(cnkiTierLabel('me_9', 'zh'), '微电子 9 所');
  assert.equal(cnkiTrackLabel('rf_mmwave', 'en'), 'RF, mmWave & THz IC');
  const url = new URL(cnkiTaxonomyHref('inst_any', '东南大学'), 'https://example.com');
  assert.equal(url.searchParams.get('sources'), 'cnki');
  assert.equal(url.searchParams.get('inst_any'), '东南大学');
  const params = cnkiSearchParameters({
    q:'',field:'all',sort:'',view:'',k:'',terms:'',limit:'20',degree:'',institution:'',advisor:'',
    has_fulltext:'',major:'',clc:'',year_from:'',year_to:'',
    inst_any:'东南大学',inst_tiers:'me_9',ic_tracks:'rf_mmwave',
  });
  assert.equal(params.get('inst_any'), '东南大学');
  assert.equal(params.get('inst_tiers'), 'me_9');
  assert.equal(params.get('ic_tracks'), 'rf_mmwave');
});
