import {t, useLanguage} from './i18n';
import {
  cnkiTaxonomyHref, cnkiTierLabel, cnkiTrackLabel, compactCnkiTiers, selectedCnkiTiers, selectedCnkiTracks,
  toggleCnkiTier, toggleCnkiTrack, type CnkiTaxonomyFilters, type CnkiTierKey, type CnkiTrack,
} from './cnkiTaxonomy';

export default function CnkiTrackBadges({tiers = [], tracks = [], filters, onApply}: {
  tiers?: CnkiTierKey[]; tracks?: CnkiTrack[];
  filters?: CnkiTaxonomyFilters; onApply?: (patch: Partial<CnkiTaxonomyFilters>) => void;
}) {
  const lang = useLanguage();
  const activeTiers = selectedCnkiTiers(filters?.inst_tiers ?? '');
  const activeTracks = selectedCnkiTracks(filters?.ic_tracks ?? '');
  if (!tiers.length && !tracks.length) return null;
  const tierItems = filters ? compactCnkiTiers(tiers, activeTiers) : tiers;
  return <div className="cnki-taxonomy-badges" data-copy-ignore>
    {tierItems.map(key => {
      const label = cnkiTierLabel(key, lang);
      return onApply && filters
        ? <button className="cnki-tier-badge" key={key} type="button" aria-pressed={activeTiers.includes(key)}
            onClick={() => onApply({inst_tiers: toggleCnkiTier(filters.inst_tiers, key)})}>{label}</button>
        : <a className="cnki-tier-badge" key={key} href={cnkiTaxonomyHref('inst_tiers', key)}>{label}</a>;
    })}
    {tracks.map(({key, is_primary}) => {
      const label = cnkiTrackLabel(key, lang);
      const description = is_primary ? t('主方向 {name}', {name: label}) : t('交叉方向 {name}', {name: label});
      const className = 'cnki-track-badge' + (is_primary ? ' is-primary' : '');
      return onApply && filters
        ? <button className={className} key={key} type="button" aria-pressed={activeTracks.includes(key)}
            aria-label={description} title={description}
            onClick={() => onApply({ic_tracks: toggleCnkiTrack(filters.ic_tracks, key)})}>{label}</button>
        : <a className={className} key={key} aria-label={description} title={description}
            href={cnkiTaxonomyHref('ic_tracks', key)}>{label}</a>;
    })}
  </div>;
}
