import {useEffect, useRef} from 'react';
import Icon from './Icon';
import {t, useLanguage, type Language} from './i18n';
import {
  cnkiSchoolCatalog, cnkiTierKeys, cnkiTierLabel, cnkiTrackKeys, cnkiTrackLabel, type CnkiSchool,
} from './cnkiTaxonomy';

function SchoolTable({schools, lang, label}: {schools: CnkiSchool[]; lang: Language; label: string}) {
  return <div className="venue-guide-table-wrap" role="region" tabIndex={0} aria-label={label}>
    <table className="venue-guide-table">
      <thead><tr>
        <th scope="col">{t('简称')}</th>
        <th scope="col">{t('全称与曾用名')}</th>
        <th scope="col">{t('知网单位代码')}</th>
        <th scope="col">{t('院校与院所分档')}</th>
        <th scope="col">{t('代表性研究方向')}</th>
      </tr></thead>
      <tbody>{schools.map(school => <tr key={school.key}>
        <td lang="zh">{school.short || '—'}</td>
        <th scope="row">{school.name[lang]}
          {lang === 'en' && <div lang="zh">{school.name.zh}</div>}
          {school.aliases.length > 0 && <div className="muted" lang="zh">{school.aliases.join(' · ')}</div>}
        </th>
        <td>{school.codes?.join(', ') || '—'}</td>
        <td><div className="cnki-taxonomy-badges">{school.tiers.map(key =>
          <span className="cnki-tier-badge" key={key}>{cnkiTierLabel(key, lang)}</span>
        )}</div></td>
        <td>{school.strengths.map(key => cnkiTrackLabel(key, lang)).join(' · ')}</td>
      </tr>)}</tbody>
    </table>
  </div>;
}

const trackExamples = {
  devices_process: 'FinFET · GaN · SiC · TCAD · SPAD',
  analog_power: 'ADC · PLL · SerDes · LDO · DC-DC',
  rf_mmwave: 'RFIC · MMIC · LNA · PA · VCO',
  digital_arch: 'RISC-V · SoC · FPGA · NPU · CIM',
  memory: 'SRAM · DRAM · HBM · NAND · MRAM',
  eda_test: 'STA · DFT · BIST · ATE',
  packaging_mems: '3D-IC · TSV · Chiplet · WLP · MEMS',
};

export default function CnkiSchoolGuide({onClose}: {onClose: () => void}) {
  const lang = useLanguage();
  const dialog = useRef<HTMLDialogElement>(null);
  const jumps = [
    ['cnki-guide-tiers', t('院校与院所分档')],
    ['cnki-guide-tracks', t('集成电路方向分类')],
    ['cnki-guide-schools', t('示范性微电子学院项目名录')],
    ['cnki-guide-institutes', t('中科院与重点半导体科研院所')],
  ] as const;
  const close = () => dialog.current?.close();
  useEffect(() => {
    const node = dialog.current;
    if (node && !node.open) node.showModal();
  }, []);
  const modelSchools = cnkiSchoolCatalog.filter(school => school.tiers.includes('me_28'));
  const tierNotes = [
    t('项目名录中的 9 所重点微电子高校。'),
    t('微电子 9 所及项目补充的 19 所高校。'),
    t('涵盖中科院及电子科技、航天等重点半导体科研院所。'),
    t('项目依据 1401 集成电路科学与工程一级学科博士授权点及国家集成电路产教融合创新平台设置。'),
    t('985 工程 39 所高校。'),
    t('211 工程 115 个校区条目，按机构归一为 112 所，涵盖所有 985 高校。'),
  ];
  return <dialog id="cnki-school-guide-dialog" className="venue-guide-dialog" ref={dialog}
    aria-labelledby="cnki-school-guide-title" {...{closedby: 'any'}} onClose={onClose}
    onClick={event => {
      const node = event.currentTarget;
      if ('closedBy' in HTMLDialogElement.prototype || event.target !== node) return;
      const box = node.getBoundingClientRect();
      if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) close();
    }}>
    <header className="venue-guide-header">
      <h2 id="cnki-school-guide-title">{t('微电子院校与院所指南')}</h2>
      <button className="venue-guide-close" type="button" onClick={close} aria-label={t('关闭')} autoFocus>
        <Icon name="close"/>
      </button>
    </header>
    <div className="venue-guide-scroll" tabIndex={0}>
      <p className="venue-guide-intro">{t('同一组内满足任一所选条件即可。院校分档、具体机构与研究方向之间须同时满足。')}</p>
      <nav className="venue-guide-nav" aria-label={t('跳转至指南章节')}>
        {jumps.map(([id, label]) => <button type="button" key={id} onClick={() => {
          const target = dialog.current?.querySelector<HTMLElement>('#' + id);
          target?.focus({preventScroll: true});
          target?.scrollIntoView({block: 'start'});
        }}>{label}</button>)}
      </nav>
      <section id={jumps[0][0]} tabIndex={-1}>
        <h3>{jumps[0][1]}</h3>
        <dl className="venue-guide-legend">{cnkiTierKeys.map((key, index) => <div key={key}>
          <dt><span className="cnki-tier-badge">{cnkiTierLabel(key, lang)}</span></dt>
          <dd>{tierNotes[index]}</dd>
        </div>)}</dl>
      </section>
      <section id={jumps[1][0]} tabIndex={-1}>
        <h3>{jumps[1][1]}</h3>
        <p>{t('分类依据题名、关键词、专业与中图分类号、摘要，最多标注一个主方向和一个交叉方向。')}</p>
        <div className="venue-guide-table-wrap">
          <table className="venue-guide-table cnki-guide-track-table">
            <thead><tr><th scope="col">{t('研究方向')}</th><th scope="col">{t('术语示例')}</th></tr></thead>
            <tbody>{cnkiTrackKeys.map(key => <tr key={key}>
              <th scope="row">{cnkiTrackLabel(key, lang)}</th><td>{trackExamples[key]}</td>
            </tr>)}</tbody>
          </table>
        </div>
      </section>
      <section id={jumps[2][0]} tabIndex={-1}>
        <h3>{jumps[2][1]}</h3>
        <p>{t('教高函〔2015〕6号是示范性微电子学院的政策依据。下表采用本项目的 9 所与 19 所分组口径。')}
          {' '}<a href="https://hudong.moe.gov.cn/srcsite/A08/s5664/moe_1623/s3845/201507/t20150728_196321.html"
            target="_blank" rel="noopener noreferrer">{t('教育部通知')} ↗</a>
        </p>
        <h4>{t('微电子 9 所')}</h4>
        <SchoolTable schools={modelSchools.filter(school => school.tiers.includes('me_9'))} lang={lang} label={t('微电子 9 所')}/>
        <h4>{t('项目补充的 19 所高校')}</h4>
        <SchoolTable schools={modelSchools.filter(school => !school.tiers.includes('me_9'))} lang={lang} label={t('项目补充的 19 所高校')}/>
      </section>
      <section id={jumps[3][0]} tabIndex={-1}>
        <h3>{jumps[3][1]}</h3>
        <p>{t('中国科学院大学或中国科学技术大学的授予单位带有中科院或重点院所联合培养后缀时，同时计入高校分档与中科院及重点院所分档。')}</p>
        <SchoolTable schools={cnkiSchoolCatalog.filter(school => school.tiers.includes('cas_ic'))} lang={lang} label={jumps[3][1]}/>
      </section>
    </div>
  </dialog>;
}
