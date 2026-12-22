import test from 'node:test';
import assert from 'node:assert/strict';
import {buildCitations} from '../src/citations.ts';
import {cnkiCitationRecord} from '../src/cnkiCitations.ts';

test('formats doctoral and master CNKI theses in GB/T 7714, BibTeX, and IEEE', () => {
  const phd = cnkiCitationRecord({
    paper_id: '1',
    cnki_id: 'CDFD:1024839201.nh',
    degree: 'doctoral',
    title: '基于28nm CMOS工艺的毫米波低噪声放大器研究',
    author: '张明远',
    advisors: ['王立新'],
    institution: '上海交通大学',
    major: '微电子学与固体电子学',
    degree_year: 2024,
    cnki_url: 'https://kns.cnki.net/kcms2/article/abstract?dbcode=CDFD&filename=1024839201.nh',
  });
  const out = buildCitations(phd, '1', '2026-11-26');
  assert.match(out.values.bibtex, /^@phdthesis\{cnkiCDFD_1024839201_nh,/);
  assert.match(out.values.bibtex, /school = \{\{上海交通大学\}\}/);
  assert.match(out.values.gbt2025, /张明远\. 基于28nm CMOS工艺的毫米波低噪声放大器研究\[D\]\. 上海交通大学, 2024\./);
  assert.match(out.values.ieee, /Ph\.D\. dissertation, 上海交通大学, 2024/);

  const master = cnkiCitationRecord({
    paper_id: '2',
    cnki_id: 'CMFD:1023718402.nh',
    degree: 'master',
    title: '高精度逐次逼近型模数转换器关键技术研究',
    author: '李思涵',
    institution: '清华大学',
    degree_year: 2023,
  });
  const mOut = buildCitations(master, '2', '2026-11-26');
  assert.match(mOut.values.bibtex, /^@mastersthesis\{/);
  assert.match(mOut.values.ieee, /M\.S\. thesis, 清华大学, 2023/);
});
