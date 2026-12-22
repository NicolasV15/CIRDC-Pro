export const cnkiTiers = {
  me_9: {zh: '微电子 9 所', en: '9 Microelectronics Schools'},
  me_28: {zh: '微电子 28 所', en: '28 Microelectronics Schools'},
  cas_ic: {zh: '中科院与重点院所', en: 'CAS & Key Institutes'},
  ic_phd: {zh: 'IC 一级博士点', en: 'IC Doctoral Programs'},
  proj_985: {zh: '985 高校', en: 'Project 985'},
  proj_211: {zh: '211 高校', en: 'Project 211'},
} as const;

export const cnkiIcTracks = {
  devices_process: {zh: '器件、材料与工艺', en: 'Devices, Materials & Process'},
  analog_power: {zh: '模拟与电源管理电路', en: 'Analog, Mixed-Signal & Power IC'},
  rf_mmwave: {zh: '射频、毫米波与太赫兹', en: 'RF, mmWave & THz IC'},
  digital_arch: {zh: '数字、处理器与 AI / 存算架构', en: 'Digital IC, Processors & AI/CIM'},
  memory: {zh: '存储器芯片与技术', en: 'Memory Chips & Technologies'},
  eda_test: {zh: 'EDA 方法与测试验证', en: 'EDA Methodology & Test/DFT'},
  packaging_mems: {zh: '先进封装、3D-IC 与 MEMS', en: 'Advanced Packaging, 3D-IC & MEMS'},
} as const;

export type CnkiTierKey = keyof typeof cnkiTiers;
export type CnkiTrackKey = keyof typeof cnkiIcTracks;
export type CnkiTrack = {key: CnkiTrackKey; is_primary: boolean};
export type CnkiTaxonomyFilters = {inst_tiers: string; inst_any: string; ic_tracks: string};
export const cnkiTaxonomyKeys = ['inst_tiers', 'inst_any', 'ic_tracks'] as const;
export const cnkiTierKeys = Object.keys(cnkiTiers) as CnkiTierKey[];
export const cnkiTrackKeys = Object.keys(cnkiIcTracks) as CnkiTrackKey[];
export const cnkiInstitutionLimit = 32;
type Language = 'zh' | 'en';
type Bilingual = {zh: string; en: string};
export type CnkiSchool = {
  key: string; name: Bilingual; short?: string; codes?: readonly string[];
  aliases: readonly string[]; tiers: readonly CnkiTierKey[]; strengths: readonly CnkiTrackKey[]; count?: number;
};
export type CnkiOverviewInstitution = {name: string; inst_key?: string; unit_code?: string | null; tiers?: CnkiTierKey[]; count: number};
export type CnkiTaxonomyOverview = {
  institutions?: CnkiOverviewInstitution[];
  tier_counts?: Record<CnkiTierKey, number>;
  track_counts?: Record<CnkiTrackKey, number>;
  tier_institutions?: Record<CnkiTierKey, CnkiOverviewInstitution[]>;
};

type SchoolFields = readonly [
  zh: string, en: string, short: string, codes: string, aliases: string,
  tiers: string, strengths?: string,
];

// Catalog entries follow the Phase 5 institution roster. Strengths are representative research areas.
const schools: readonly SchoolFields[] = [
  ["清华大学", "Tsinghua University", "清华", "gqhau", "清华", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power digital_arch eda_test"],
  ["北京大学", "Peking University", "北大", "gbjdu", "北大", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power digital_arch"],
  ["复旦大学", "Fudan University", "复旦", "gfduu", "复旦", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power rf_mmwave"],
  ["上海交通大学", "Shanghai Jiao Tong University", "上海交大", "gshju", "上海交大 上交", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power eda_test packaging_mems"],
  ["电子科技大学", "University of Electronic Science and Technology of China", "成电", "gdzku", "成电 成都电讯工程学院", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power rf_mmwave"],
  ["西安电子科技大学", "Xidian University", "西电", "gxadu", "西电 西安电子科技学院 西北电讯工程学院 中国人民解放军军事电信工程学院", "me_9 me_28 ic_phd proj_211", "analog_power rf_mmwave eda_test"],
  ["东南大学", "Southeast University", "东南", "gdnau", "东南 南京工学院", "me_9 me_28 ic_phd proj_985 proj_211", "analog_power rf_mmwave packaging_mems"],
  ["中国科学技术大学", "University of Science and Technology of China", "中科大", "gzkju", "中科大 中国科大", "me_9 me_28 ic_phd proj_985 proj_211", "devices_process analog_power digital_arch"],
  ["中国科学院大学", "University of Chinese Academy of Sciences", "国科大", "gkxgs", "国科大 中国科学院研究生院 中国科学院研究生大学", "me_9 me_28 ic_phd", "devices_process rf_mmwave digital_arch"],
  ["浙江大学", "Zhejiang University", "浙大", "gzjdx", "浙大", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power digital_arch"],
  ["南京大学", "Nanjing University", "南大", "gnjdu", "南大", "me_28 ic_phd proj_985 proj_211", "devices_process rf_mmwave packaging_mems"],
  ["华中科技大学", "Huazhong University of Science and Technology", "华科", "ghzku", "华科 华中理工大学 华中工学院", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["北京航空航天大学", "Beihang University", "北航", "gbhdu", "北航 北京航空学院", "me_28 ic_phd proj_985 proj_211", "rf_mmwave digital_arch packaging_mems"],
  ["北京理工大学", "Beijing Institute of Technology", "北理工", "gbjlu", "北理工 北京工业学院", "me_28 ic_phd proj_985 proj_211", "analog_power rf_mmwave digital_arch"],
  ["北京工业大学", "Beijing University of Technology", "北工大", "gbjgu", "北工大", "me_28 ic_phd proj_211", "devices_process packaging_mems"],
  ["天津大学", "Tianjin University", "天大", "gtjdu", "天大 北洋大学", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["大连理工大学", "Dalian University of Technology", "大工", "gdllu", "大工 大连工学院", "me_28 ic_phd proj_985 proj_211", "devices_process packaging_mems"],
  ["同济大学", "Tongji University", "同济", "gtjdx", "同济", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["华东师范大学", "East China Normal University", "华东师大", "ghdsu", "华东师大 华东师范", "me_28 ic_phd proj_985 proj_211", "devices_process digital_arch packaging_mems"],
  ["合肥工业大学", "Hefei University of Technology", "合工大", "ghfgu", "合工大", "me_28 ic_phd proj_211", "analog_power eda_test packaging_mems"],
  ["福州大学", "Fuzhou University", "福大", "gfzdu", "福大", "me_28 ic_phd proj_211", "devices_process analog_power packaging_mems"],
  ["厦门大学", "Xiamen University", "厦大", "gxmdu", "厦大", "me_28 ic_phd proj_985 proj_211", "devices_process packaging_mems"],
  ["山东大学", "Shandong University", "山大", "gshdu", "山大 山东大学威海分校", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["中山大学", "Sun Yat-sen University", "中大", "gzsdu", "中大", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power"],
  ["华南理工大学", "South China University of Technology", "华工", "ghngu", "华工 华南工学院", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["西北工业大学", "Northwestern Polytechnical University", "西工大", "gxbgu", "西工大", "me_28 ic_phd proj_985 proj_211", "rf_mmwave digital_arch eda_test"],
  ["西安交通大学", "Xi’an Jiaotong University", "西交大", "gxjtu", "西交大", "me_28 ic_phd proj_985 proj_211", "devices_process analog_power packaging_mems"],
  ["国防科技大学", "National University of Defense Technology", "国科防大", "ggfku", "国科防大 国防科大 中国人民解放军国防科技大学 国防科学技术大学 中国人民解放军国防科学技术大学", "me_28 ic_phd proj_985 proj_211", "rf_mmwave digital_arch eda_test"],
  ["中国科学院微电子研究所", "Institute of Microelectronics, CAS", "微电子研究所", "gwdzs", "微电子研究所 微电子所 中国科学院微电子中心", "cas_ic", "devices_process eda_test packaging_mems"],
  ["中国科学院半导体研究所", "Institute of Semiconductors, CAS", "半导体研究所", "gbdts", "半导体研究所 半导体所", "cas_ic", "devices_process rf_mmwave"],
  ["中国科学院上海微系统与信息技术研究所", "Shanghai Institute of Microsystem and Information Technology, CAS", "上海微系统所", "gshyj", "上海微系统所 中国科学院上海冶金研究所 上海冶金所", "cas_ic", "devices_process rf_mmwave packaging_mems"],
  ["中国科学院计算技术研究所", "Institute of Computing Technology, CAS", "计算技术研究所", "gjsjs", "计算技术研究所 计算所", "cas_ic", "digital_arch memory eda_test"],
  ["中国科学院上海技术物理研究所", "Shanghai Institute of Technical Physics, CAS", "上海技物所", "gshjw", "上海技物所", "cas_ic", "devices_process rf_mmwave"],
  ["中国科学院光电技术研究所", "Institute of Optics and Electronics, CAS", "光电技术研究所", "ggdjs", "光电技术研究所 光电所", "cas_ic", "rf_mmwave packaging_mems"],
  ["中国科学院空天信息创新研究院", "Aerospace Information Research Institute, CAS", "空天院", "gdzxs gktyj", "空天院 中国科学院电子学研究所 中国科学院光电研究院", "cas_ic", "rf_mmwave packaging_mems"],
  ["中国科学院西安光学精密机械研究所", "Xi’an Institute of Optics and Precision Mechanics, CAS", "西安光机所", "gxagj", "西安光机所 西光所", "cas_ic", "devices_process rf_mmwave"],
  ["中国科学院上海光学精密机械研究所", "Shanghai Institute of Optics and Fine Mechanics, CAS", "上海光机所", "", "上海光机所 上光所", "cas_ic", "devices_process rf_mmwave"],
  ["中国科学院长春光学精密机械与物理研究所", "Changchun Institute of Optics, Fine Mechanics and Physics, CAS", "长春光机所", "", "长春光机所", "cas_ic", "devices_process rf_mmwave"],
  ["中国科学院自动化研究所", "Institute of Automation, CAS", "自动化研究所", "gzdhs", "自动化研究所 自动化所", "cas_ic", "digital_arch packaging_mems"],
  ["中国科学院物理研究所", "Institute of Physics, CAS", "物理研究所", "gwlsu", "物理研究所 物理所", "cas_ic", "devices_process memory"],
  ["中国科学院合肥物质科学研究院", "Hefei Institutes of Physical Science, CAS", "合肥物质院", "ghfwz", "合肥物质院", "cas_ic", "devices_process packaging_mems"],
  ["中国科学院深圳先进技术研究院", "Shenzhen Institutes of Advanced Technology, CAS", "深圳先进技术研究院", "gszxj", "深圳先进技术研究院 深圳先进院", "cas_ic", "digital_arch packaging_mems"],
  ["中国电子科技集团公司第十三研究所", "CETC 13th Research Institute", "中国电科13所", "", "中国电科13所 河北半导体研究所", "cas_ic", "devices_process rf_mmwave"],
  ["中国电子科技集团公司第二十四研究所", "CETC 24th Research Institute", "中国电科24所", "", "中国电科24所 重庆声光电研究所", "cas_ic", "analog_power rf_mmwave"],
  ["中国电子科技集团公司第三十八研究所", "CETC 38th Research Institute", "中国电科38所", "", "中国电科38所", "cas_ic", "rf_mmwave digital_arch"],
  ["中国电子科技集团公司第四十七研究所", "CETC 47th Research Institute", "中国电科47所", "", "中国电科47所 东北微电子研究所", "cas_ic", "devices_process memory"],
  ["中国电子科技集团公司第五十五研究所", "CETC 55th Research Institute", "中国电科55所", "", "中国电科55所 南京电子器件研究所", "cas_ic", "devices_process rf_mmwave"],
  ["中国电子科技集团公司第五十八研究所", "CETC 58th Research Institute", "中国电科58所", "", "中国电科58所 无锡微电子科研中心", "cas_ic", "memory eda_test"],
  ["中国电子科技集团公司电子科学研究院", "China Academy of Electronics Science, CETC", "中国电科电子科学研究院", "", "中国电科电子科学研究院", "cas_ic", "rf_mmwave eda_test"],
  ["中国空间技术研究院", "China Academy of Space Technology", "北京微电子技术研究所", "", "北京微电子技术研究所 航天772所 北京时代民芯", "cas_ic", "analog_power digital_arch packaging_mems"],
  ["中国运载火箭技术研究院", "China Academy of Launch Vehicle Technology", "航天一院", "ghtdy", "航天一院 704所 航天704所", "cas_ic", "analog_power rf_mmwave eda_test"],
  ["中国工程物理研究院", "China Academy of Engineering Physics", "中物院", "", "中物院 微系统与太赫兹研究中心 中国工程物理研究院微系统与太赫兹研究中心", "cas_ic", "rf_mmwave packaging_mems"],
  ["电信科学技术研究院", "China Academy of Telecommunications Technology", "", "", "", "cas_ic", "rf_mmwave digital_arch"],
  ["北京邮电大学", "Beijing University of Posts and Telecommunications", "北邮", "gbydu", "北邮 北京邮电学院", "ic_phd proj_211"],
  ["南京邮电大学", "Nanjing University of Posts and Telecommunications", "南邮", "gnjyu", "南邮 南京邮电学院", "ic_phd"],
  ["杭州电子科技大学", "Hangzhou Dianzi University", "杭电", "ghdzu", "杭电 杭州电子工业学院", "ic_phd"],
  ["重庆邮电大学", "Chongqing University of Posts and Telecommunications", "重邮", "gcqyu", "重邮 重庆邮电学院", "ic_phd"],
  ["广东工业大学", "Guangdong University of Technology", "广工", "ggdgu", "广工 广东工学院", "ic_phd"],
  ["深圳大学", "Shenzhen University", "深大", "gszdu", "深大", "ic_phd"],
  ["上海大学", "Shanghai University", "上大", "gshau", "上大", "ic_phd proj_211"],
  ["吉林大学", "Jilin University", "吉大", "gjlin", "吉大 长春地质学院 长春科技大学", "ic_phd proj_985 proj_211"],
  ["哈尔滨工业大学", "Harbin Institute of Technology", "哈工大", "ghgdu", "哈工大 哈尔滨工业大学深圳校区", "ic_phd proj_985 proj_211"],
  ["湖南大学", "Hunan University", "湖大", "ghndu", "湖大", "ic_phd proj_985 proj_211"],
  ["中南大学", "Central South University", "中南", "gzhnu", "中南 中南工业大学 中南矿冶学院", "ic_phd proj_985 proj_211"],
  ["四川大学", "Sichuan University", "川大", "gscdu", "川大 四川联合大学", "ic_phd proj_985 proj_211"],
  ["武汉大学", "Wuhan University", "武大", "gwhdu", "武大", "ic_phd proj_985 proj_211"],
  ["南开大学", "Nankai University", "南开", "gnkdu", "南开", "ic_phd proj_985 proj_211"],
  ["重庆大学", "Chongqing University", "重大", "gcqdu", "重大", "ic_phd proj_985 proj_211"],
  ["北京交通大学", "Beijing Jiaotong University", "北交大", "gbjtu", "北交大 北方交通大学", "ic_phd proj_211"],
  ["北京科技大学", "University of Science and Technology Beijing", "北科大", "gbjku", "北科大 北京钢铁学院", "ic_phd proj_211"],
  ["南京理工大学", "Nanjing University of Science and Technology", "南理工", "gnjlu", "南理工 华东工学院", "ic_phd proj_211"],
  ["南京航空航天大学", "Nanjing University of Aeronautics and Astronautics", "南航", "gnjhu", "南航 南京航空学院", "ic_phd proj_211"],
  ["西安理工大学", "Xi’an University of Technology", "西理工", "gxalu", "西理工 陕西机械学院", "ic_phd"],
  ["哈尔滨工程大学", "Harbin Engineering University", "哈工程", "ghgcu", "哈工程 哈尔滨船舶工程学院", "ic_phd proj_211"],
  ["武汉理工大学", "Wuhan University of Technology", "武理工", "gwhlu", "武理工 武汉工业大学", "ic_phd proj_211"],
  ["西南交通大学", "Southwest Jiaotong University", "西南交大", "gxnju", "西南交大 唐山铁道学院", "ic_phd proj_211"],
  ["华北电力大学", "North China Electric Power University", "华电", "ghbbu", "华电 北京电力学院", "proj_211"],
  ["华南师范大学", "South China Normal University", "华南师大", "ghnsu", "华南师大", "proj_211"],
  ["华中师范大学", "Central China Normal University", "华中师大", "ghzsu", "华中师大", "proj_211"],
  ["东华大学", "Donghua University", "中国纺织大学", "gdhuu", "中国纺织大学 华东纺织工学院", "proj_211"],
  ["华东理工大学", "East China University of Science and Technology", "华理", "", "华理 华东化工学院", "proj_211"],
  ["中国地质大学", "China University of Geosciences", "中国地质大学北京", "", "中国地质大学北京 中国地质大学武汉", "proj_211"],
  ["中国矿业大学", "China University of Mining and Technology", "中国矿业大学北京", "", "中国矿业大学北京 中国矿业大学徐州", "proj_211"],
  ["中国石油大学", "China University of Petroleum", "中国石油大学北京", "", "中国石油大学北京 中国石油大学华东", "proj_211"],
  ["空军军医大学", "Air Force Medical University", "第四军医大学", "", "第四军医大学 中国人民解放军空军军医大学 中国人民解放军第四军医大学", "proj_211"],
  ["海军军医大学", "Naval Medical University", "第二军医大学", "", "第二军医大学 中国人民解放军海军军医大学 中国人民解放军第二军医大学", "proj_211"],
  ["兰州大学", "Lanzhou University", "", "", "", "proj_985 proj_211"],
  ["东北大学", "Northeastern University", "", "", "", "proj_985 proj_211"],
  ["中国海洋大学", "China Ocean University", "", "", "", "proj_985 proj_211"],
];

export const cnkiSchoolCatalog: CnkiSchool[] = schools.map(([zh, en, short, codes, aliases, tiers, strengths]) => ({
  key: codes.split(' ')[0] || zh, name: {zh, en}, short, codes: codes ? codes.split(' ') : [],
  aliases: aliases ? aliases.split(' ') : [], tiers: tiers.split(' ') as CnkiTierKey[],
  strengths: strengths ? strengths.split(' ') as CnkiTrackKey[] : [],
}));

function csv(value: string) {
  return [...new Set(value.split(',').map(key => key.trim()).filter(Boolean))];
}

export function selectedCnkiTiers(value: string) {
  const keys = csv(value);
  return cnkiTierKeys.filter(key => keys.includes(key));
}

export function selectedCnkiTracks(value: string) {
  const keys = csv(value);
  return cnkiTrackKeys.filter(key => keys.includes(key));
}

export function selectedCnkiInstitutions(value: string) {
  const keys = csv(value).filter(key => key.length <= 120).map(canonicalSchoolKey);
  return [...new Set(keys)].slice(0, cnkiInstitutionLimit);
}

function toggle<T extends string>(selected: readonly T[], key: T) {
  return selected.includes(key) ? selected.filter(value => value !== key) : [...selected, key];
}

export function toggleCnkiTier(value: string, key: CnkiTierKey) {
  return selectedCnkiTiers(toggle(selectedCnkiTiers(value), key).join(',')).join(',');
}

export function toggleCnkiTrack(value: string, key: CnkiTrackKey) {
  return selectedCnkiTracks(toggle(selectedCnkiTracks(value), key).join(',')).join(',');
}

export function toggleCnkiInstitution(value: string, key: string) {
  return selectedCnkiInstitutions(toggle(selectedCnkiInstitutions(value), canonicalSchoolKey(key)).join(',')).join(',');
}

export function cnkiTierLabel(key: CnkiTierKey, lang: Language) {
  return cnkiTiers[key]?.[lang] ?? key;
}

export function cnkiTrackLabel(key: CnkiTrackKey, lang: Language) {
  return cnkiIcTracks[key]?.[lang] ?? key;
}

function fold(value: string) {
  return value.normalize('NFKC').toLowerCase().replace(/\s/g, '');
}

const schoolNames = new Map(cnkiSchoolCatalog.flatMap(school =>
  [school.key, school.name.zh, ...(school.codes ?? []), ...school.aliases].map(value => [fold(value), school] as const)
));

function canonicalSchoolKey(value: string) {
  return schoolNames.get(fold(value))?.key ?? value;
}

export function cnkiInstitutionLabel(key: string, lang: Language, live: readonly CnkiOverviewInstitution[] = []) {
  const school = schoolNames.get(fold(key));
  return school?.name[lang] ?? live.find(row => (row.inst_key || row.unit_code || row.name) === key)?.name ?? key;
}

export function matchingCnkiSchools(query: string, live: readonly CnkiOverviewInstitution[] = []) {
  const items = new Map(cnkiSchoolCatalog.map(school => [school.key, {...school}]));
  for (const row of live) {
    const key = row.inst_key || row.unit_code || row.name;
    const curated = schoolNames.get(fold(key)) ?? schoolNames.get(fold(row.name));
    const previous = items.get(curated?.key ?? key);
    const item: CnkiSchool = previous ?? {
      key, name: {zh: row.name, en: row.name}, aliases: [], tiers: [], strengths: [],
    };
    items.set(item.key, {
      ...item, count: (item.count ?? 0) + row.count,
      aliases: [...new Set([...item.aliases, row.name, key, row.unit_code || ''].filter(Boolean))],
      tiers: cnkiTierKeys.filter(tier => item.tiers.includes(tier) || row.tiers?.includes(tier)),
    });
  }
  const wanted = fold(query);
  return [...items.values()].filter(school =>
    [school.key, school.name.zh, school.name.en, school.short ?? '', ...(school.codes ?? []), ...school.aliases]
      .some(text => fold(text).includes(wanted))
  );
}

export function compactCnkiTiers(tiers: readonly CnkiTierKey[], selected: readonly CnkiTierKey[] = []) {
  return cnkiTierKeys.filter(key => tiers.includes(key)
    && (key !== 'me_28' || !tiers.includes('me_9') || selected.includes(key))
    && (key !== 'proj_211' || !tiers.includes('proj_985') || selected.includes(key)));
}

export function cnkiTaxonomyHref(filter: keyof CnkiTaxonomyFilters, key: string) {
  return '/?' + new URLSearchParams({sources: 'cnki', [filter]: key});
}
