"""Deterministic CJK + English tokenization and bilingual IC concept expansion for FTS5."""
import re
import unicodedata

CJK_CHAR = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]')
SEGMENT = re.compile(r'[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]+|[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)*')
QUOTED = re.compile(r'"([^"]+)"|“([^”]+)”|「([^」]+)」')

# Explicit, unambiguous bilingual equivalents for IC / semiconductor dissertations.
CONCEPTS = [
    {'id': 'adc', 'label': 'ADC / 模数转换器', 'forms': ['ADC', '模数转换器', '模拟数字转换器', 'analog-to-digital converter']},
    {'id': 'sar-adc', 'label': 'SAR ADC / 逐次逼近型模数转换器', 'forms': ['SAR ADC', '逐次逼近型模数转换器', '逐次逼近模数转换器', '逐次逼近ADC', '逐次逼近型ADC']},
    {'id': 'dac', 'label': 'DAC / 数模转换器', 'forms': ['DAC', '数模转换器', '数字模拟转换器', 'digital-to-analog converter']},
    {'id': 'delta-sigma', 'label': 'ΔΣ / Sigma-Delta 调制器', 'forms': ['Delta-Sigma', 'Sigma-Delta', 'delta sigma', 'sigma delta']},
    {'id': 'pll', 'label': 'PLL / 锁相环', 'forms': ['PLL', '锁相环', '锁相环路', 'phase-locked loop']},
    {'id': 'adpll', 'label': 'ADPLL / 全数字锁相环', 'forms': ['ADPLL', '全数字锁相环', 'all-digital PLL']},
    {'id': 'dll', 'label': 'DLL / 延迟锁相环', 'forms': ['DLL', '延迟锁相环', '延时锁相环', 'delay-locked loop']},
    {'id': 'vco', 'label': 'VCO / 压控振荡器', 'forms': ['VCO', '压控振荡器', 'voltage-controlled oscillator']},
    {'id': 'lna', 'label': 'LNA / 低噪声放大器', 'forms': ['LNA', '低噪声放大器', 'low-noise amplifier']},
    {'id': 'pa', 'label': '功率放大器 / Power Amplifier', 'forms': ['功率放大器', 'power amplifier']},
    {'id': 'tia', 'label': 'TIA / 跨阻放大器', 'forms': ['TIA', '跨阻放大器', 'transimpedance amplifier']},
    {'id': 'ldo', 'label': 'LDO / 低压差线性稳压器', 'forms': ['LDO', '低压差线性稳压器', '低压差稳压器', 'low-dropout regulator']},
    {'id': 'opamp', 'label': '运算放大器 / Op-Amp', 'forms': ['运算放大器', '运放', 'op-amp', 'opamp', 'operational amplifier']},
    {'id': 'bandgap', 'label': '带隙基准 / Bandgap Reference', 'forms': ['带隙基准', '带隙基准源', '带隙电压基准', 'bandgap reference']},
    {'id': 'serdes', 'label': 'SerDes / 高速串行接口', 'forms': ['SerDes', '高速串行接口', '高速串行收发器']},
    {'id': 'cdr', 'label': 'CDR / 时钟数据恢复', 'forms': ['CDR', '时钟数据恢复', '时钟与数据恢复', 'clock and data recovery']},
    {'id': 'tdc', 'label': 'TDC / 时间数字转换器', 'forms': ['TDC', '时间数字转换器', 'time-to-digital converter']},
    {'id': 'cim', 'label': 'CIM / 存算一体', 'forms': ['存算一体', '存内计算', 'compute-in-memory', 'computing-in-memory']},
    {'id': 'sram', 'label': 'SRAM / 静态随机存储器', 'forms': ['SRAM', '静态随机存储器', '静态存储器']},
    {'id': 'dram', 'label': 'DRAM / 动态随机存储器', 'forms': ['DRAM', '动态随机存储器', '动态存储器']},
    {'id': 'cmos', 'label': 'CMOS', 'forms': ['CMOS', '互补金属氧化物半导体']},
    {'id': 'gan', 'label': 'GaN / 氮化镓', 'forms': ['GaN', '氮化镓']},
    {'id': 'sic', 'label': 'SiC / 碳化硅', 'forms': ['SiC', '碳化硅']},
    {'id': 'igzo', 'label': 'IGZO / 氧化铟镓锌', 'forms': ['IGZO', '氧化铟镓锌']},
    {'id': 'eda', 'label': 'EDA / 电子设计自动化', 'forms': ['EDA', '电子设计自动化']},
    {'id': 'fpga', 'label': 'FPGA / 现场可编程门阵列', 'forms': ['FPGA', '现场可编程门阵列']},
    {'id': 'ic', 'label': '集成电路 / Integrated Circuit', 'forms': ['集成电路', 'integrated circuit']},
    {'id': 'cryo-cmos', 'label': '低温CMOS / Cryo-CMOS', 'forms': ['低温CMOS', 'cryo-CMOS', 'cryogenic CMOS']},
]


def normalize(text):
    return unicodedata.normalize('NFKC', str(text or ''))


def fold(token):
    if token.isascii():
        return token.lower()
    return ''.join(c for c in unicodedata.normalize('NFKD', token) if not unicodedata.combining(c)).casefold()


def tokenize(text):
    """Split text into FTS5-safe tokens: single CJK characters and folded Latin/digit words."""
    result = []
    for match in SEGMENT.finditer(normalize(text)):
        chunk = match.group(0)
        if CJK_CHAR.match(chunk[0]):
            result.extend(chunk)
        else:
            for part in re.findall(r'[A-Za-z0-9]+', chunk):
                result.append(fold(part))
    return result


def index_text(text):
    """Prepare text for SQLite FTS5 unicode61 so 1-char, 2-char, and N-char CJK phrases match."""
    return ' '.join(tokenize(text))


def _compile():
    table = {}
    for concept in CONCEPTS:
        variants = []
        for form in concept['forms']:
            toks = tuple(tokenize(form))
            if toks and toks not in variants:
                variants.append(toks)
        compiled = {**concept, 'variants': variants}
        for variant in variants:
            table.setdefault(variant, compiled)
    return table


VARIANTS = _compile()
LONGEST = max((len(k) for k in VARIANTS), default=1)


def parse_query(query, terms='expand'):
    """Parse a bilingual search string into AND groups of FTS5 phrase alternatives."""
    if terms not in ('expand', 'exact'):
        raise ValueError('Invalid term mode')
    text = normalize(query).strip()
    if not text:
        return []
    groups = []
    for match in QUOTED.finditer(text):
        phrase = match.group(1) or match.group(2) or match.group(3) or ''
        toks = tokenize(phrase)
        if toks:
            groups.append({'kind': 'phrase', 'text': phrase.strip(), 'alternatives': [tuple(toks)]})
    remainder = QUOTED.sub(' ', text)
    # Match whole multi-token concepts across whitespace-delimited clauses first.
    for clause in [part for part in re.split(r'[\s,，;；]+', remainder) if part]:
        toks = tokenize(clause)
        if not toks:
            continue
        key = tuple(toks)
        concept = VARIANTS.get(key)
        if concept:
            alternatives = list(concept['variants']) if terms == 'expand' else [key]
            equivalents = [form for form in concept['forms'] if tuple(tokenize(form)) != key] if terms == 'expand' else []
            groups.append({
                'kind': 'concept', 'text': clause, 'concept': concept['id'], 'label': concept['label'],
                'alternatives': alternatives, 'equivalents': equivalents, 'related': [],
            })
            continue
        # Otherwise check if consecutive English+Chinese segments match a concept, or keep as tight phrase.
        groups.append({'kind': 'phrase' if len(toks) > 1 else 'word', 'text': clause, 'alternatives': [key]})
    # Also check adjacent 2-clause English concepts like "SAR ADC" or "op amp" when split by spaces.
    if len(groups) >= 2:
        merged = []
        i = 0
        while i < len(groups):
            found = None
            for span in (3, 2):
                if i + span <= len(groups) and all(g['kind'] in ('word', 'phrase') for g in groups[i:i + span]):
                    combined = tuple(tok for g in groups[i:i + span] for tok in g['alternatives'][0])
                    if combined in VARIANTS:
                        found = (span, combined, VARIANTS[combined])
                        break
            if found:
                span, key, concept = found
                typed = ' '.join(g['text'] for g in groups[i:i + span])
                alternatives = list(concept['variants']) if terms == 'expand' else [key]
                equivalents = [form for form in concept['forms'] if tuple(tokenize(form)) != key] if terms == 'expand' else []
                merged.append({
                    'kind': 'concept', 'text': typed, 'concept': concept['id'], 'label': concept['label'],
                    'alternatives': alternatives, 'equivalents': equivalents, 'related': [],
                })
                i += span
            else:
                merged.append(groups[i])
                i += 1
        groups = merged
    return groups[:30]


def fts_expression(groups, field=None):
    if not groups:
        raise ValueError('Enter a searchable word')
    parts = []
    for group in groups:
        options = ['"' + ' '.join(alt).replace('"', '""') + '"' for alt in group['alternatives'] if alt]
        if options:
            parts.append(options[0] if len(options) == 1 else '(' + ' OR '.join(options) + ')')
    if not parts:
        raise ValueError('Enter a searchable word')
    expr = ' AND '.join(parts)
    return field + ':(' + expr + ')' if field else expr


def describe(groups):
    result = []
    for group in groups:
        if group['kind'] == 'concept':
            result.append({
                'kind': 'concept', 'text': group['text'], 'label': group['label'],
                'alternatives': [' '.join(v) for v in group['alternatives']],
                'equivalents': group['equivalents'], 'related': group.get('related', []),
            })
        else:
            result.append({'kind': group['kind'], 'text': group['text']})
    return result
