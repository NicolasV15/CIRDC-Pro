"""Deterministic CNKI institution and IC track taxonomy.

Keep this module identical to the website's standalone copy.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

VALID_INST_TIERS = ('me_9', 'me_28', 'cas_ic', 'ic_phd', 'proj_985', 'proj_211')
VALID_IC_TRACKS = (
    'devices_process', 'analog_power', 'rf_mmwave', 'digital_arch', 'memory', 'eda_test', 'packaging_mems',
)

# Membership follows the Phase 5 catalog. Institutions can belong to several tiers.
_ME_9 = tuple('清华大学 北京大学 复旦大学 上海交通大学 电子科技大学 西安电子科技大学 东南大学 中国科学技术大学 中国科学院大学'.split())
_ME_28 = _ME_9 + tuple("""
浙江大学 南京大学 华中科技大学 北京航空航天大学 北京理工大学 北京工业大学 天津大学 大连理工大学 同济大学
华东师范大学 合肥工业大学 福州大学 厦门大学 山东大学 中山大学 华南理工大学 西北工业大学 西安交通大学 国防科技大学
""".split())
_IC_PHD = _ME_28 + tuple("""
北京邮电大学 南京邮电大学 杭州电子科技大学 重庆邮电大学 广东工业大学 深圳大学 上海大学 吉林大学 哈尔滨工业大学
湖南大学 中南大学 四川大学 武汉大学 南开大学 重庆大学 北京交通大学 北京科技大学 南京理工大学 南京航空航天大学
西安理工大学 哈尔滨工程大学 武汉理工大学 西南交通大学
""".split())
_985 = tuple("""
清华大学 北京大学 中国人民大学 北京航空航天大学 北京理工大学 中国农业大学 北京师范大学 中央民族大学 南开大学 天津大学
大连理工大学 东北大学 吉林大学 哈尔滨工业大学 复旦大学 同济大学 上海交通大学 华东师范大学 南京大学 东南大学 浙江大学
中国科学技术大学 厦门大学 山东大学 中国海洋大学 武汉大学 华中科技大学 湖南大学 中南大学 国防科技大学 中山大学 华南理工大学
四川大学 电子科技大学 重庆大学 西安交通大学 西北工业大学 西北农林科技大学 兰州大学
""".split())
# The Beijing and other campuses of the three split universities share one search key each.
_211 = _985 + tuple("""
北京工业大学 北京化工大学 北京交通大学 北京科技大学 北京林业大学 北京邮电大学 北京中医药大学 北京外国语大学 中国传媒大学
对外经济贸易大学 中央财经大学 中国政法大学 中央音乐学院 中国石油大学 中国地质大学 中国矿业大学 华北电力大学 北京体育大学
河北工业大学 天津医科大学 南京航空航天大学 南京理工大学 河海大学 江南大学 南京农业大学 中国药科大学 南京师范大学 苏州大学
合肥工业大学 安徽大学 福州大学 南昌大学 郑州大学 武汉理工大学 华中农业大学 华中师范大学 中南财经政法大学 湖南师范大学
暨南大学 华南师范大学 广西大学 海南大学 西南交通大学 西南财经大学 四川农业大学 贵州大学 云南大学 西藏大学 西北大学
西安电子科技大学 长安大学 陕西师范大学 空军军医大学 海军军医大学 青海大学 宁夏大学 新疆大学 石河子大学 延边大学 东北师范大学
哈尔滨工程大学 东北农业大学 东北林业大学 华东理工大学 东华大学 上海财经大学 上海外国语大学 上海大学 太原理工大学 内蒙古大学
辽宁大学 大连海事大学 西南大学
""".split())

# Name, CNKI codes (preferred first), and alternative names found in catalog metadata.
_INSTITUTIONS = (
    ('清华大学', 'gqhau', '清华'),
    ('北京大学', 'gbjdu', '北大'),
    ('复旦大学', 'gfduu', '复旦'),
    ('上海交通大学', 'gshju', '上海交大 上交'),
    ('电子科技大学', 'gdzku', '成电 成都电讯工程学院'),
    ('西安电子科技大学', 'gxadu', '西电 西安电子科技学院 西北电讯工程学院 中国人民解放军军事电信工程学院'),
    ('东南大学', 'gdnau', '东南 南京工学院'),
    ('中国科学技术大学', 'gzkju', '中科大 中国科大'),
    ('中国科学院大学', 'gkxgs', '国科大 中国科学院研究生院 中国科学院研究生大学'),
    ('浙江大学', 'gzjdx', '浙大'),
    ('南京大学', 'gnjdu', '南大'),
    ('华中科技大学', 'ghzku', '华科 华中理工大学 华中工学院'),
    ('北京航空航天大学', 'gbhdu', '北航 北京航空学院'),
    ('北京理工大学', 'gbjlu', '北理工 北京工业学院'),
    ('北京工业大学', 'gbjgu', '北工大'),
    ('天津大学', 'gtjdu', '天大 北洋大学'),
    ('大连理工大学', 'gdllu', '大工 大连工学院'),
    ('同济大学', 'gtjdx', '同济'),
    ('华东师范大学', 'ghdsu', '华东师大 华东师范'),
    ('合肥工业大学', 'ghfgu', '合工大'),
    ('福州大学', 'gfzdu', '福大'),
    ('厦门大学', 'gxmdu', '厦大'),
    ('山东大学', 'gshdu', '山大 山东大学威海分校'),
    ('中山大学', 'gzsdu', '中大'),
    ('华南理工大学', 'ghngu', '华工 华南工学院'),
    ('西北工业大学', 'gxbgu', '西工大'),
    ('西安交通大学', 'gxjtu', '西交大'),
    ('国防科技大学', 'ggfku', '国科防大 国防科大 中国人民解放军国防科技大学 国防科学技术大学 中国人民解放军国防科学技术大学'),
    ('北京邮电大学', 'gbydu', '北邮 北京邮电学院'),
    ('南京邮电大学', 'gnjyu', '南邮 南京邮电学院'),
    ('杭州电子科技大学', 'ghdzu', '杭电 杭州电子工业学院'),
    ('重庆邮电大学', 'gcqyu', '重邮 重庆邮电学院'),
    ('广东工业大学', 'ggdgu', '广工 广东工学院'),
    ('深圳大学', 'gszdu', '深大'),
    ('上海大学', 'gshau', '上大'),
    ('吉林大学', 'gjlin', '吉大 长春地质学院 长春科技大学'),
    ('哈尔滨工业大学', 'ghgdu', '哈工大 哈尔滨工业大学深圳校区'),
    ('湖南大学', 'ghndu', '湖大'),
    ('中南大学', 'gzhnu', '中南 中南工业大学 中南矿冶学院'),
    ('四川大学', 'gscdu', '川大 四川联合大学'),
    ('武汉大学', 'gwhdu', '武大'),
    ('南开大学', 'gnkdu', '南开'),
    ('重庆大学', 'gcqdu', '重大'),
    ('北京交通大学', 'gbjtu', '北交大 北方交通大学'),
    ('北京科技大学', 'gbjku', '北科大 北京钢铁学院'),
    ('南京理工大学', 'gnjlu', '南理工 华东工学院'),
    ('南京航空航天大学', 'gnjhu', '南航 南京航空学院'),
    ('西安理工大学', 'gxalu', '西理工 陕西机械学院'),
    ('哈尔滨工程大学', 'ghgcu', '哈工程 哈尔滨船舶工程学院'),
    ('武汉理工大学', 'gwhlu', '武理工 武汉工业大学'),
    ('西南交通大学', 'gxnju', '西南交大 唐山铁道学院'),
    ('华北电力大学', 'ghbbu', '华电 北京电力学院'),
    ('华南师范大学', 'ghnsu', '华南师大'),
    ('华中师范大学', 'ghzsu', '华中师大'),
    ('东华大学', 'gdhuu', '中国纺织大学 华东纺织工学院'),
    ('华东理工大学', '', '华理 华东化工学院'),
    ('中国地质大学', '', '中国地质大学北京 中国地质大学武汉'),
    ('中国矿业大学', '', '中国矿业大学北京 中国矿业大学徐州'),
    ('中国石油大学', '', '中国石油大学北京 中国石油大学华东'),
    ('空军军医大学', '', '第四军医大学 中国人民解放军空军军医大学 中国人民解放军第四军医大学'),
    ('海军军医大学', '', '第二军医大学 中国人民解放军海军军医大学 中国人民解放军第二军医大学'),
)
_INSTITUTES = (
    ('中国科学院微电子研究所', 'gwdzs', '微电子研究所 微电子所 中国科学院微电子中心'),
    ('中国科学院半导体研究所', 'gbdts', '半导体研究所 半导体所'),
    ('中国科学院上海微系统与信息技术研究所', 'gshyj', '上海微系统所 中国科学院上海冶金研究所 上海冶金所'),
    ('中国科学院计算技术研究所', 'gjsjs', '计算技术研究所 计算所'),
    ('中国科学院上海技术物理研究所', 'gshjw', '上海技物所'),
    ('中国科学院光电技术研究所', 'ggdjs', '光电技术研究所 光电所'),
    ('中国科学院空天信息创新研究院', 'gdzxs gktyj', '空天院 中国科学院电子学研究所 中国科学院光电研究院'),
    ('中国科学院西安光学精密机械研究所', 'gxagj', '西安光机所 西光所'),
    ('中国科学院上海光学精密机械研究所', '', '上海光机所 上光所'),
    ('中国科学院长春光学精密机械与物理研究所', '', '长春光机所'),
    ('中国科学院自动化研究所', 'gzdhs', '自动化研究所 自动化所'),
    ('中国科学院物理研究所', 'gwlsu', '物理研究所 物理所'),
    ('中国科学院合肥物质科学研究院', 'ghfwz', '合肥物质院'),
    ('中国科学院深圳先进技术研究院', 'gszxj', '深圳先进技术研究院 深圳先进院'),
    ('中国电子科技集团公司第十三研究所', '', '中国电科13所 河北半导体研究所'),
    ('中国电子科技集团公司第二十四研究所', '', '中国电科24所 重庆声光电研究所'),
    ('中国电子科技集团公司第三十八研究所', '', '中国电科38所'),
    ('中国电子科技集团公司第四十七研究所', '', '中国电科47所 东北微电子研究所'),
    ('中国电子科技集团公司第五十五研究所', '', '中国电科55所 南京电子器件研究所'),
    ('中国电子科技集团公司第五十八研究所', '', '中国电科58所 无锡微电子科研中心'),
    ('中国电子科技集团公司电子科学研究院', '', '中国电科电子科学研究院'),
    ('中国空间技术研究院', '', '北京微电子技术研究所 航天772所 北京时代民芯'),
    ('中国运载火箭技术研究院', 'ghtdy', '航天一院 704所 航天704所'),
    ('中国工程物理研究院', '', '中物院 微系统与太赫兹研究中心 中国工程物理研究院微系统与太赫兹研究中心'),
    ('电信科学技术研究院', '', ''),
)

INSTITUTION_TIERS = dict(zip(VALID_INST_TIERS, (
    _ME_9, _ME_28, tuple(record[0] for record in _INSTITUTES), _IC_PHD, _985, _211,
)))
_TIERS_BY_NAME = {
    name: tuple(tier for tier, members in INSTITUTION_TIERS.items() if name in members)
    for names in INSTITUTION_TIERS.values() for name in names
}


def _fold_institution(value: str | None) -> str:
    return ''.join(unicodedata.normalize('NFKC', value or '').split()).casefold()


_NAMES = {_fold_institution(name): name for name in _TIERS_BY_NAME}
_CODES = {}
_KEYS = {}
for _name, _codes, _aliases in _INSTITUTIONS + _INSTITUTES:
    _NAMES.update({_fold_institution(alias): _name for alias in _aliases.split()})
    for _code in _codes.split():
        _CODES[_code] = _name
    _KEYS[_name] = _codes.split()[0] if _codes else _name

_AFFILIATED_UNIVERSITIES = ('中国科学院大学', '中国科学技术大学')
_CAS_NAME = re.compile(r'中国科学院(?!大学|研究生院)[^()]*(?:研究所|研究院|中心)')
_AFFILIATION_NAMES = re.compile('|'.join(
    re.escape(name) for name in sorted(
        (alias for alias, name in _NAMES.items() if 'cas_ic' in _TIERS_BY_NAME[name]),
        key=lambda name: (-len(name), name),
    )
))


def classify_institution(institution: str | None, unit_code: str | None = None) -> dict[str, Any]:
    text = _fold_institution(institution)
    code = _fold_institution(unit_code)
    base, _, suffix = text.partition('(')
    name = _NAMES.get(text) or _NAMES.get(base)
    if not name:
        for university in _AFFILIATED_UNIVERSITIES:
            if text.startswith(university):
                name, suffix = university, text[len(university):]
                break
    name = name or _CODES.get(code)
    tiers = set(_TIERS_BY_NAME.get(name, ()))
    if name in _AFFILIATED_UNIVERSITIES and (
        _AFFILIATION_NAMES.search(suffix) or _CAS_NAME.search(suffix)
        or 'cas_ic' in _TIERS_BY_NAME.get(_CODES.get(code), ())
    ):
        tiers.add('cas_ic')
    elif not name and _CAS_NAME.fullmatch(base):
        tiers.add('cas_ic')
    key = _KEYS.get(name, name) if name else code or text
    return {'inst_key': key, 'tiers': [tier for tier in VALID_INST_TIERS if tier in tiers]}


def normalize_institution_key(institution: str | None, unit_code: str | None = None) -> str:
    return classify_institution(institution, unit_code)['inst_key']


# Terms are grouped by track, with longer phrases preferred over nested matches.
IC_TRACKS = {
    'devices_process': """
        finfet gaa gaafet fdsoi soi cmos工艺 soi工艺 光刻 聚焦离子束加工 薄膜沉积 离子注入 刻蚀
        碳纳米管基 碳纳米管与石墨烯 碳纳米管-石墨烯 碳纳米管晶体管 场效应晶体管 薄膜晶体管 cmos反相器 二维半导体 igzo 氮化镓 gan hemt
        碳化硅 sic 氧化镓 异质结双极晶体管 hbt 肖特基二极管 sbd igbt 功率器件 功率半导体器件
        单片功率集成电路 光电探测器 utc-pd 雪崩光电二极管 微环调制器 硅光子 硅基光电子 光子芯片 光栅耦合器
        光子相干混频器 光学相控阵 光学真延时 硅光滤波器 硅漂移探测器 自旋神经形态器件 图像传感器 cis 有源像素传感器 maps spad tcad 器件建模 器件模型 紧凑模型
        辐射效应 抗辐射加固 临界尺寸 虚拟测量 晶圆制造 电子器件应用 量子点晶面钝化 硫化铅胶体量子点
        lithography|thin film deposition|ion implantation|plasma etching|field-effect transistor|carbon nanotube transistor|
        gallium nitride|silicon carbide|gallium oxide|schottky diode|power semiconductor device|compact model|
        silicon photonics|photodetector|active pixel sensor|image sensor|radiation hardening|wafer fabrication
    """,
    'analog_power': """
        adc tiadc oadc sar-adc dac sigma-delta delta-sigma 模数转换 模拟数字转换器 数模转换 锁相环 pll adpll dll
        时钟数据恢复 cdr 运算放大器 跨阻放大器 tia 仪表放大器 差分差值放大器 比较器 模拟前端 afe 霍尔传感器集成电路
        磁位置传感器集成电路 神经信号探测集成电路 正弦-数字转换器 serdes pam4 高速串行接口 模拟基带 波束成形接收芯片
        光电融合集成i/o芯片 ldo 低压差线性稳压器 dc-dc 开关电源 电荷泵 带隙基准 基准电压源 电源管理 栅极驱动 bms 电压陡降检测 自适应电压调节 能量采集 时间测量芯片 神经系统刺激芯片
        analog-to-digital|digital-to-analog|phase-locked loop|delay-locked loop|clock and data recovery|operational amplifier|
        transimpedance amplifier|instrumentation amplifier|analog front-end|analog front end|buck converter|boost converter|
        switched-mode power supply|charge pump|bandgap reference|gate driver|power management|low-dropout regulator
    """,
    'rf_mmwave': """
        rfic mmic 射频集成电路 射频无源芯片 射频无源器件 射频器件 微波射频电路 单片微波集成电路
        毫米波 mmwave 太赫兹 thz 低噪声放大器 lna 功率放大器 功放芯片 pa doherty 混频器 mixer
        压控振荡器 vco 移相器 倍频器 相控阵 功率合成 高功率发射机 发射链路芯片 负群时延电路 环形器 微波器件
        射频滤波器 跨频段滤波器芯片 收发一体芯片 光载无线 射频前端 射频接收前端 射频收发系统 无晶振无线通信芯片
        millimeter-wave|millimeter wave|terahertz|low-noise amplifier|power amplifier|voltage-controlled oscillator|
        frequency multiplier|phase shifter|phased array|rf front-end|rf filter|rf integrated circuit
    """,
    'digital_arch': """
        数字集成电路 低功耗数字芯片 soc 片上系统 cpu gpu npu risc-v 指令集架构 处理器 神经网络加速器 深度学习芯片
        人工智能芯片 智能处理芯片 类脑计算芯片 类脑芯片 脉冲神经网络 芯片硬件架构 硅基光计算 光电混合神经网络 存算一体 存内计算 cim pim 片上网络 noc fpga
        可重构计算 基带处理 基带芯片 信道编码 译码算法与芯片 ldpc 极化码 硬件安全 安全芯片 加密系统硬件设计 密码集成电路 硬件加密 mcu
        物理不可克隆函数 puf 抗侧信道攻击 量子芯片 数字逻辑
        system-on-chip|instruction set architecture|neural network accelerator|compute-in-memory|processing-in-memory|
        network-on-chip|reconfigurable computing|hardware security|side-channel attack|digital logic|quantum chip
    """,
    'memory': """
        sram 静态随机存储器 dram 动态随机存储器 hbm 高带宽内存 flash 闪存 nand nor 非易失性存储 忆阻器存储 rram reram
        阻变存储 mram 磁阻存储 pcram pcm 相变存储 feram fefet 铁电存储 存储器 存储控制器 ecc纠错 灵敏放大器
        high bandwidth memory|non-volatile memory|nonvolatile memory|resistive memory|phase-change memory|
        ferroelectric memory|memory controller|sense amplifier
    """,
    'eda_test': """
        电子设计自动化 eda 逻辑综合 布局布线 placement routing 静态时序分析 sta 寄生参数提取 信号完整性 si 电源完整性 pi
        电热耦合 多场耦合高效仿真 电路老化 老化预测 老化监控 可测性设计 dft bist 扫描链 芯片测试 ate 缺陷表征
        延迟测试 单元内缺陷 缺陷定位 弱缺陷检测 多场耦合仿真 片上静电放电 互连结构传输特性 电磁信息安全 良率优化 可靠性感知设计 电磁发射测量 电磁兼容 源重构 射频探针校准
        s参数测量 标准单元库 模拟电路自动综合
        electronic design automation|logic synthesis|static timing analysis|parasitic extraction|signal integrity|
        power integrity|design for test|scan chain|chip testing|yield optimization|standard cell library|fault diagnosis
    """,
    'packaging_mems': """
        三维集成电路 3d-ic 三维芯片 硅通孔 tsv ttsv 石英通孔 玻璃通孔 芯粒 chiplet 2.5d 中介层 interposer
        混合键合 键合前测试 异构集成 再分布层 rdl 先进封装 晶圆级封装 wlp wlcsp fan-out 功率合成封装 引线框架
        集成电路热管理 芯片热管理 热布局优化 硅基环路热管 微通道冷却 微小型射流散热器 集成无源器件 ipd 大功率芯片高效冷却 热界面材料
        三维螺旋电感 无源元件 mems 微机电系统 谐振器 体声波滤波芯片 体声波谐振芯片 应力传感芯片 微纳传感器
        three-dimensional integrated circuit|through-silicon via|through silicon via|hybrid bonding|heterogeneous integration|
        redistribution layer|advanced packaging|wafer-level packaging|chip cooling|microchannel cooling|integrated passive device
    """,
}

_FIELD_GROUPS = (
    (4, ('title', 'title_en')),
    (3, ('keywords', 'keywords_en')),
    (2, ('major', 'special_topic', 'sub_topic')),
    (1, ('abstract', 'abstract_en')),
)
_CLC = {
    'devices_process': r'TN3\d', 'analog_power': r'TN(?:431|792)', 'rf_mmwave': r'TN(?:45|713|722)',
    'packaging_mems': r'TN405',
}


def _compile_terms(terms):
    ascii_start, other_start = [], []
    for term in sorted(set(terms), key=lambda term: (-len(term), term)):
        if not term:
            continue
        pattern = re.escape(term)
        if term[-1].isascii():
            pattern += r'(?![A-Za-z0-9])'
        (ascii_start if term[0].isascii() else other_start).append(pattern)
    # Skip the ASCII branches at Chinese characters and inside English words.
    if ascii_start:
        other_start.append(r'(?=[A-Za-z0-9])(?<![A-Za-z0-9])(?:' + '|'.join(ascii_start) + ')')
    return re.compile('|'.join(other_start))


def _track_terms(raw):
    lines = raw.splitlines()
    boundary = next(i for i, line in enumerate(lines) if '|' in line)
    terms = ' '.join(lines[:boundary]).split()
    return terms + [phrase.strip() for phrase in ' '.join(line.strip() for line in lines[boundary:]).split('|')]


_TRACK_PATTERNS = {key: _compile_terms(_track_terms(raw)) for key, raw in IC_TRACKS.items()}
_CLC_PATTERNS = {key: re.compile('^' + pattern, re.I) for key, pattern in _CLC.items()}
_EXCLUDED = _compile_terms((
    '企业突破性技术创新', '创新生态系统', '演化博弈', '产业政策', '技术创新机制', '离心风扇', '液滴相变',
    '液滴阵列', '肿瘤模型', '肺芯片', '开放式生物芯片', '钙钛矿太阳能电池', '钙钛矿薄膜', '钙钛矿太阳能组件',
    '拟胚体', '微生物样本', '电化学发光', '生物芯片', 'sers芯片', '卫生经济', '经济政策',
    'innovation ecosystem', 'evolutionary game', 'centrifugal fan', 'droplet evaporation', 'tumor model',
    'perovskite solar cell', 'economic policy',
))
_CLEAR_IC = _compile_terms((
    '集成电路设计', '集成电路热管理', '芯片热管理', '芯片微通道冷却', '电子芯片', '三维集成电路',
    '硅基环路热管', '模拟前端', '射频集成电路', '混频器', '运算放大器', '电源管理芯片', '数字集成电路',
    '晶圆制造', '硅通孔', '芯粒', '先进封装', '逻辑综合', '布局布线', '可测性设计', '有源像素传感器',
    '场效应晶体管', 'finfet', 'gaafet', 'sram', 'dram', 'rfic', 'adc', 'ldo', 'chiplet',
    'circuit design', 'integrated circuit thermal management', 'advanced packaging', 'logic synthesis',
))


def _text(value):
    if isinstance(value, (list, tuple)):
        value = ' '.join(str(item) for item in value if item)
    return unicodedata.normalize('NFKC', str(value or '')).casefold()


def classify_ic_tracks(doc: dict[str, Any]) -> list[dict[str, Any]]:
    fields = [(weight, '\n'.join(_text(doc.get(key)) for key in keys)) for weight, keys in _FIELD_GROUPS]
    core = '\n'.join(text for _, text in fields[:2])
    if _EXCLUDED.search(core) and not _CLEAR_IC.search(core):
        return []
    clc = re.split(r'[\s,;、]+', _text(doc.get('clc_codes')))
    scores = {}
    for key, pattern in _TRACK_PATTERNS.items():
        scores[key] = sum(weight * len(set(pattern.findall(text))) for weight, text in fields)
        if key in _CLC_PATTERNS:
            scores[key] += 2 * len({code for code in clc if _CLC_PATTERNS[key].match(code)})
    ranked = [key for key in VALID_IC_TRACKS if scores[key] >= 3]
    ranked.sort(key=scores.__getitem__, reverse=True)
    results = []
    for position, key in enumerate(ranked[:2]):
        score = scores[key]
        if position == 0 or (score >= 4 and score * 100 >= scores[ranked[0]] * 45):
            results.append({'key': key, 'is_primary': position == 0, 'score': score})
    return results
