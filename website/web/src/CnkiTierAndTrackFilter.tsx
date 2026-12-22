import {lazy, memo, Suspense, useMemo, useState} from 'react';
import Icon from './Icon';
import {fmt} from './format';
import {t, useLanguage} from './i18n';
import {
  cnkiInstitutionLabel, cnkiInstitutionLimit, cnkiTierKeys, cnkiTierLabel, cnkiTrackKeys, cnkiTrackLabel,
  matchingCnkiSchools, selectedCnkiInstitutions, selectedCnkiTiers, selectedCnkiTracks,
  toggleCnkiInstitution, toggleCnkiTier, toggleCnkiTrack, type CnkiTaxonomyFilters, type CnkiTaxonomyOverview,
} from './cnkiTaxonomy';

const CnkiSchoolGuide = lazy(() => import('./CnkiSchoolGuide'));

function Choice({label, count, pressed, disabled, onClick}: {
  label: string; count?: number; pressed: boolean; disabled?: boolean; onClick: () => void;
}) {
  return <button type="button" className="venue-family-choice cnki-taxonomy-choice"
    aria-pressed={pressed} disabled={disabled} onClick={onClick}>
    {pressed && <Icon name="check"/>}
    {label}
    {count !== undefined && <span className="cnki-taxonomy-count" aria-label={t('{n} 篇论文', {n: fmt(count)})}>{fmt(count)}</span>}
  </button>;
}

const CnkiTierAndTrackFilter = memo(function CnkiTierAndTrackFilter({filters, overview, defaultOpen, onApply}: {
  filters: CnkiTaxonomyFilters; overview?: CnkiTaxonomyOverview | null; defaultOpen: boolean;
  onApply: (patch: Partial<CnkiTaxonomyFilters>) => void;
}) {
  const lang = useLanguage();
  const tracks = useMemo(() => selectedCnkiTracks(filters.ic_tracks), [filters.ic_tracks]);
  const tiers = useMemo(() => selectedCnkiTiers(filters.inst_tiers), [filters.inst_tiers]);
  const institutions = useMemo(() => selectedCnkiInstitutions(filters.inst_any), [filters.inst_any]);
  const [trackOpen, setTrackOpen] = useState(defaultOpen || tracks.length > 0);
  const [tierOpen, setTierOpen] = useState(tiers.length + institutions.length > 0);
  const [guideOpen, setGuideOpen] = useState(false);
  const [query, setQuery] = useState('');
  const schools = useMemo(() => matchingCnkiSchools(query, overview?.institutions), [query, overview?.institutions]);
  const schoolGroups = useMemo(() => [...cnkiTierKeys, 'other' as const].map(tier => ({
    tier, schools: schools.filter(school => (school.tiers[0] ?? 'other') === tier),
  })).filter(group => group.schools.length > 0), [schools]);
  const searchLabel = t('查找高校或院所');
  const guideLabel = t('微电子院校与院所指南');

  return <>
    <details className="venue-family-filter cnki-track-filter" open={trackOpen}
      onToggle={event => setTrackOpen(event.currentTarget.open)}>
      <summary>
        <span className="venue-family-heading">{t('集成电路方向分类')}</span>
        {tracks.length > 0 && <small>{t('已选 {n} 个方向', {n: tracks.length})}</small>}
        <Icon name="down" className="disclosure-caret"/>
      </summary>
      <div className="venue-family-body">
        <div className="venue-family-choices" role="group" aria-label={t('集成电路方向分类')}>
          {cnkiTrackKeys.map(key => <Choice key={key} label={cnkiTrackLabel(key, lang)}
            count={overview?.track_counts?.[key]} pressed={tracks.includes(key)}
            onClick={() => onApply({ic_tracks: toggleCnkiTrack(filters.ic_tracks, key)})}/>)}
        </div>
        <div className="venue-family-actions">
          <button type="button" className="text-button" disabled={tracks.length === cnkiTrackKeys.length}
            onClick={() => onApply({ic_tracks: cnkiTrackKeys.join(',')})}>{t('选择全部方向')}</button>
          <button type="button" className="text-button" disabled={!tracks.length}
            onClick={() => onApply({ic_tracks: ''})}>{t('清除方向分类')}</button>
        </div>
      </div>
    </details>
    <details className="venue-family-filter cnki-tier-filter" open={tierOpen}
      onToggle={event => setTierOpen(event.currentTarget.open)}>
      <summary>
        <span className="venue-family-heading">
          {t('微电子院校与院所分档')}
          <button type="button" className="venue-guide-trigger" aria-label={guideLabel} title={guideLabel}
            aria-haspopup="dialog" aria-controls={guideOpen ? 'cnki-school-guide-dialog' : undefined}
            onClick={event => {
              event.preventDefault();
              event.stopPropagation();
              event.currentTarget.focus();
              setGuideOpen(true);
            }}><Icon name="info"/></button>
        </span>
        {tiers.length + institutions.length > 0 && <small>
          {t('已选 {tiers} 个分档、{schools} 所机构', {tiers: tiers.length, schools: institutions.length})}
        </small>}
        <Icon name="down" className="disclosure-caret"/>
      </summary>
      <div className="venue-family-body">
        <div className="venue-family-choices" role="group" aria-label={t('微电子院校与院所分档')}>
          {cnkiTierKeys.map(key => <Choice key={key} label={cnkiTierLabel(key, lang)}
            count={overview?.tier_counts?.[key]} pressed={tiers.includes(key)}
            onClick={() => onApply({inst_tiers: toggleCnkiTier(filters.inst_tiers, key)})}/>)}
        </div>
        <input className="venue-family-search cnki-school-search" type="search" aria-label={searchLabel}
          placeholder={t('查找高校或院所，如 清华、成电、西电、微电子所')}
          value={query} onChange={event => setQuery(event.target.value)}/>
        <div className="cnki-school-choices">
          {schoolGroups.map(group => <div className="venue-family-group" key={group.tier}>
            <h3>{group.tier === 'other' ? t('其他馆藏机构') : cnkiTierLabel(group.tier, lang)}</h3>
            <div className="venue-family-choices">
              {group.schools.map(school => <Choice key={school.key} label={school.name[lang]}
                count={overview?.institutions ? school.count ?? 0 : undefined}
                pressed={institutions.includes(school.key)}
                disabled={institutions.length >= cnkiInstitutionLimit && !institutions.includes(school.key)}
                onClick={() => onApply({inst_any: toggleCnkiInstitution(filters.inst_any, school.key)})}/>)}
            </div>
          </div>)}
          {!schoolGroups.length && <p className="muted">{t('没有匹配的高校或院所。')}</p>}
        </div>
        <div className="venue-family-actions">
          <button type="button" className="text-button" disabled={!tiers.length && !institutions.length}
            onClick={() => onApply({inst_tiers: '', inst_any: ''})}>{t('清除院校与分档')}</button>
        </div>
        {institutions.length >= cnkiInstitutionLimit && <p className="hint" role="status">
          {t('最多选择 {n} 所机构', {n: cnkiInstitutionLimit})}
        </p>}
        {tiers.length + institutions.length > 0 && <div className="venue-selection" role="status">
          <div className="venue-selection-items">
            {tiers.map(key => <strong key={key}>{cnkiTierLabel(key, lang)}</strong>)}
            {institutions.map(key => <strong key={key}>{cnkiInstitutionLabel(key, lang, overview?.institutions)}</strong>)}
          </div>
        </div>}
      </div>
    </details>
    {guideOpen && <Suspense fallback={<p className="hint" role="status">{t('正在加载院校指南…')}</p>}>
      <CnkiSchoolGuide onClose={() => setGuideOpen(false)}/>
    </Suspense>}
  </>;
});

export default CnkiTierAndTrackFilter;
