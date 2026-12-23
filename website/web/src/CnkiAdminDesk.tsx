import {useCallback, useEffect, useId, useRef, useState, type DragEvent, type ReactNode} from 'react';
import {api} from './api';
import {fmt, statusNames, time} from './format';
import Icon from './Icon';
import {t} from './i18n';

const base = '/api/admin/cnki';
const chunkSize = 8 * 1024 * 1024;
const extensions = {
 exports: ['.xml', '.txt', '.jsonl', '.csv', '.xls', '.xlsx'],
 files: ['.caj', '.nh', '.kdh', '.pdf'],
};
const accept = [...extensions.exports, ...extensions.files].join(',');
const successfulJobs = new Set(['complete', 'completed', 'done', 'ingested', 'ok', 'processed', 'success', 'succeeded']);
const failedJobs = new Set(['error', 'failed', 'quarantined', 'rejected']);
const labels: Record<string, string> = {
 active: '运行中', backoff: '退避中', degraded: '运行异常', offline: '离线',
 idle: '空闲', working: '采集中', cooldown: '冷却中',
 challenge_paused: '验证挂起', route_blocked: '路由受阻', awaiting_coordinator: '待启动',
 pending: '待采集', empty_confirmed: '确认无数据', split: '待拆分',
 success: '已入库', ingested: '已入库', ok: '已入库', processed: '已入库', succeeded: '已入库',
 quarantined: '已隔离', error: '失败', rejected: '已拒绝',
};
const uploadErrors: Record<string, string> = {
 unsupported_file_extension: '不支持的文件扩展名。',
 cnki_admin_not_configured: '知网管理投递目录尚未配置。',
 invalid_filename: '文件名无效。',
 chunk_out_of_order: '文件分片顺序异常，请重新投递。',
 chunk_too_large: '单个上传分片不能超过 8 MiB。',
 file_too_large: '文件不能超过 512 MiB。',
 empty_file: '无法投递空文件。',
 csrf_rejected: '登录状态已变化，请刷新页面后重试。',
};

type Lane = keyof typeof extensions;
type Job = {
 kind?: string; filename?: string; status?: string; records?: number; paper_id?: string | number;
 error_code?: string; duration_ms?: number; completed_at?: string;
};
type Quarantine = {
 filename?: string; kind?: string; error_code?: string; diagnostic?: string; quarantined_at?: string;
};
type CoordinatorNode = {
 node_id: string; label: string; state: string; route_mode?: string | null; route_verified: boolean;
 active_shard?: string | null; last_seen_at?: string | null;
 active_task_kind?: 'fulltext_p0' | 'metadata_p1' | null;
 batches_uploaded: number; records_exported: number; empty_confirmed: number;
 challenge_reason?: string | null; takeover_available: boolean;
};
type CoordinatorStatus = {
 configured: boolean; service: string; status: string; paused: boolean;
 updated_at: string | null; leases_active: number;
 totals: {
  batches_received: number; records_received: number; empty_shards_confirmed: number;
  split_shards_reported: number; challenge_pauses: number;
 };
 nodes: CoordinatorNode[];
};
const fulltextLabels = {
 queued: '等待获取', downloading: '正在获取', staged: '等待转换', converting: '正在转换',
 ready_total: '已就绪', challenge_paused: '验证挂起', unsupported_drm: '受 DRM 保护',
 unavailable: '暂不可用', failed: '失败', not_configured: '全文按需获取尚未配置',
};
const fulltextCounts = ['queued', 'downloading', 'staged', 'converting', 'ready_total',
 'challenge_paused', 'unsupported_drm', 'unavailable', 'failed'] as const;
type FulltextRequest = {
 request_id?: string | null; paper_id: string | null; title?: string | null;
 state: string; error?: string | null; updated_at?: string | null;
};
type FulltextQueue = {configured: boolean; counts: Record<typeof fulltextCounts[number], number>; items: FulltextRequest[]};
type Overview = ({
 enabled: true;
 heartbeat: {
  status: string; updated_at: string | null;
  inbox: {exports_pending: number; files_pending: number; processing_count: number; processed_today: number};
  totals: {records_ingested: number; bundles_built: number};
 };
 coordinator?: CoordinatorStatus;
 recent_jobs: Job[];
 quarantine_errors: Quarantine[];
 shards_summary: {
  total: number; status_counts: {complete: number};
  by_group: {group: string; total: number; complete: number}[];
  by_year: {year: number}[];
 };
} | {enabled: false}) & {fulltext_queue?: FulltextQueue};
type Shard = {
 shard_id: string; db_code: string; year: number; status: string; db_filter_hint: string;
 collected_unique: number; expected_total: number | null; next_range_hint: string;
 kns_query_hint: string; suggested_filename_prefix: string;
};
type Ledger = {enabled: boolean; items: Shard[]; total: number};
type Upload = {
 id: string; name: string; lane?: Lane; progress: number;
 state: 'waiting' | 'uploading' | 'queued' | 'done' | 'failed';
 queuedName?: string; priorReceipts?: ReadonlySet<string>; receipt?: Job; error?: string;
};
type Filters = {scope: string; db_code: string; year: string; status: string};
type Option = [string, string];
const disciplines: Option[] = [['', '全部'], ['TN4', 'TN4 微电子'], ['TN3', 'TN3 半导体器件'], ['TN7', 'TN7 基本电子电路']];
const degrees: Option[] = [['', '全部'], ['CDFD', 'CDFD 博士'], ['CMFD', 'CMFD 硕士']];
const statuses: Option[] = [['incomplete', '未完成'], ['pending', '待采集'], ['partial', '部分完成'],
 ['complete', '已完成'], ['empty_confirmed', '确认无数据'], ['split', '待拆分'], ['all', '全部']];

function laneLabel(kind?: string) {
 if (kind && ['exports', 'export'].includes(kind)) return t('题录通道');
 if (kind && ['files', 'file'].includes(kind)) return t('全文通道');
 return kind || '—';
}

function StatusBadge({status}: {status: string}) {
 const style = successfulJobs.has(status) || ['active', 'working'].includes(status) ? 'complete'
  : failedJobs.has(status) || ['offline', 'challenge_paused', 'route_blocked'].includes(status) ? 'failed'
  : ['backoff', 'degraded', 'split', 'idle', 'cooldown', 'awaiting_coordinator'].includes(status) ? 'pending' : status;
 const label = labels[status] || statusNames[status] || status;
 return <span className={'badge ' + style}>{typeof label === 'string' ? t(label) : status}</span>;
}

function Card({label, value, detail}: {label: string; value: ReactNode; detail: ReactNode}) {
 return <section className="panel admin-summary">
  <h3>{label}</h3>
  <div className="admin-summary-value">{value}</div>
  <p className="muted">{detail}</p>
 </section>;
}

function Summary({value}: {value: Extract<Overview, {enabled: true}>}) {
 const {status, updated_at, inbox, totals} = value.heartbeat;
 const shards = value.shards_summary;
 return <div className="admin-summaries">
  <Card label={t('入库服务')} value={<StatusBadge status={status}/>}
   detail={t('最近心跳 {time}', {time: time(updated_at || undefined)})}/>
  <Card label={t('待处理队列')} value={fmt(inbox.exports_pending + inbox.files_pending)}
   detail={t('题录 {exports} · 全文 {files} · 处理中 {processing} · 今日已处理 {today}', {
    exports: fmt(inbox.exports_pending), files: fmt(inbox.files_pending),
    processing: fmt(inbox.processing_count), today: fmt(inbox.processed_today),
   })}/>
  <Card label={t('累计入库')} value={t('{count} 条题录', {count: fmt(totals.records_ingested)})}
   detail={t('{count} 份全文', {count: fmt(totals.bundles_built)})}/>
  <Card label={t('分片完成')} value={fmt(shards.status_counts.complete) + ' / ' + fmt(shards.total)}
   detail={shards.by_group.filter(group => group.group !== 'OTHER')
    .map(group => `${group.group} ${fmt(group.complete)}/${fmt(group.total)}`).join(' · ')}/>
 </div>;
}

function CoordinatorSection({value}: {value: Extract<Overview, {enabled: true}>}) {
 const coord = value.coordinator;
 return <section className="panel">
  <h2>{t('多节点采集协调器')}</h2>
  {!coord?.configured || !coord.nodes.length
   ? <p className="muted" role="status">{t('协调器未启动 / 暂无节点上报')}</p>
   : <>
    <div className="actions">
     <StatusBadge status={coord.paused ? 'paused' : coord.status}/>
     <span className="muted">
      {t('活跃租约 {leases} · 已接收 {batches} 批 / {records} 条 · 已确认空片 {empty} · 更新于 {time}', {
       leases: fmt(coord.leases_active), batches: fmt(coord.totals.batches_received),
       records: fmt(coord.totals.records_received), empty: fmt(coord.totals.empty_shards_confirmed),
       time: time(coord.updated_at || undefined),
      })}
     </span>
    </div>
    {coord.nodes.filter(node => node.state === 'challenge_paused' || node.state === 'route_blocked'
     || node.takeover_available).map(node =>
     <div key={node.node_id} className="error-box" role="alert">
      <strong>{node.node_id}</strong>{' · '}<StatusBadge status={node.state}/>
      {' · '}{node.challenge_reason || '—'}{' · takeover_available: '}{node.takeover_available ? 'true' : 'false'}
     </div>)}
    <div className="table-scroll" tabIndex={0} role="region" aria-label={t('多节点采集协调器')}>
     <table>
      <thead><tr>{['节点', '状态', '路由', '当前任务', '当前分片', '批次 / 记录 / 空片', '挂起 / 接管', '最近心跳']
       .map(label => <th key={label} scope="col">{t(label)}</th>)}</tr></thead>
      <tbody>{coord.nodes.map(node => <tr key={node.node_id}>
       <th scope="row">
        <code>{node.node_id}</code>
        {node.label !== node.node_id && <div className="muted">{node.label}</div>}
       </th>
       <td><StatusBadge status={node.state}/></td>
       <td>{node.route_mode || '—'} · {node.route_verified ? t('已验证') : t('未验证')}</td>
       <td>{node.active_task_kind==='fulltext_p0'?t('全文 P0'):node.active_task_kind==='metadata_p1'?t('题录 P1'):'—'}</td>
       <td>{node.active_shard ? <code>{node.active_shard}</code> : '—'}</td>
       <td>{fmt(node.batches_uploaded)} / {fmt(node.records_exported)} / {fmt(node.empty_confirmed)}</td>
       <td>
        {node.challenge_reason || '—'} · {node.takeover_available ? t('可接管') : t('不可接管')}
       </td>
       <td>{time(node.last_seen_at || undefined)}</td>
      </tr>)}</tbody>
     </table>
    </div>
   </>}
 </section>;
}

function receiptKey(job: Job) {
 return JSON.stringify([job.filename, job.kind, job.completed_at, job.status, job.paper_id, job.records]);
}

function matchReceipts(uploads: Upload[], jobs: Job[]): Upload[] {
 const assigned = new Set(uploads.flatMap(upload => upload.receipt ? [receiptKey(upload.receipt)] : []));
 return uploads.map(upload => {
  if (upload.state !== 'queued') return upload;
  const match = jobs.find(job => {
   const key = receiptKey(job);
   return job.filename === upload.queuedName
    && (!job.kind || laneLabel(job.kind) === laneLabel(upload.lane))
    && !upload.priorReceipts?.has(key) && !assigned.has(key)
    && (successfulJobs.has(job.status || '') || failedJobs.has(job.status || ''));
  });
  if (!match) return upload;
  assigned.add(receiptKey(match));
  return failedJobs.has(match.status || '')
   ? {...upload, receipt: match, state: 'failed', error: match.error_code || labels[match.status || ''] || '入库失败。'}
   : {...upload, receipt: match, state: 'done'};
 });
}

function UploadList({uploads}: {uploads: Upload[]}) {
 if (!uploads.length) return null;
 return <ul className="cnki-upload-list">
  {uploads.map(upload => <li key={upload.id}>
   <div className="actions">
    <strong>{upload.queuedName || upload.name}</strong>
    {upload.lane && <span className="badge">{laneLabel(upload.lane)}</span>}
   </div>
   <div className="cnki-progress-track">
    <progress className="cnki-progress-bar" max={100} value={upload.progress}
     aria-label={t('{file} 上传进度', {file: upload.name})}/>
    <span aria-hidden="true">{upload.progress}%</span>
   </div>
   <div role={upload.error ? 'alert' : 'status'} className={upload.error ? 'error-box' : 'muted'}>
    {upload.error ? t(upload.error) : t({
     waiting: '等待上传', uploading: '上传中', queued: '已投递，等待入库',
     done: upload.receipt?.records == null ? '已入库 ✓' : '已入库 ✓ (+{count} 条)', failed: '入库失败。',
    }[upload.state], {count: fmt(upload.receipt?.records)})}
   </div>
  </li>)}
 </ul>;
}

function Receipts({value, uploads}: {value: Extract<Overview, {enabled: true}>; uploads: Upload[]}) {
 const confirmed = new Set(uploads.flatMap(upload => upload.state === 'done' && upload.receipt
  ? [receiptKey(upload.receipt)] : []));
 return <section className="panel">
  <h2>{t('最近入库记录')}</h2>
  {!value.recent_jobs.length ? <p className="muted">{t('暂无记录。')}</p> :
   <div className="table-scroll" tabIndex={0} role="region" aria-label={t('最近入库记录')}>
    <table><thead><tr>{['通道', '文件名', '状态', '题录 / 论文 ID', '耗时', '完成时间']
     .map(label => <th key={label} scope="col">{t(label)}</th>)}</tr></thead>
     <tbody>{value.recent_jobs.map((job, index) => {
      const key = receiptKey(job);
      return <tr key={key + index} className={confirmed.has(key) ? 'cnki-job-done' : undefined}>
       <td>{laneLabel(job.kind)}</td><td>{job.filename || '—'}</td>
       <td><StatusBadge status={job.status || '—'}/></td>
       <td>{job.records == null ? job.paper_id ?? '—' : t('{count} 条', {count: fmt(job.records)})}</td>
       <td>{job.duration_ms == null ? '—' : fmt(job.duration_ms) + ' ms'}</td>
       <td>{time(job.completed_at)}</td>
      </tr>;
     })}</tbody>
    </table>
   </div>}
  {!!value.quarantine_errors.length && <details>
   <summary>{t('隔离记录')} ({fmt(value.quarantine_errors.length)})</summary>
   <div className="table-scroll" tabIndex={0} role="region" aria-label={t('隔离记录')}>
    <table><thead><tr>{['通道', '文件名', '错误代码', '诊断', '隔离时间']
     .map(label => <th key={label} scope="col">{t(label)}</th>)}</tr></thead>
     <tbody>{value.quarantine_errors.map((row, index) => <tr key={index}>
      <td>{laneLabel(row.kind)}</td><td>{row.filename || '—'}</td>
      <td>{row.error_code || '—'}</td><td>{row.diagnostic || '—'}</td>
      <td>{time(row.quarantined_at)}</td>
     </tr>)}</tbody>
    </table>
   </div>
  </details>}
 </section>;
}

function Filter({label, value, options, change}: {
 label: string; value: string; options: Option[]; change: (value: string) => void;
}) {
 const id = useId();
 return <div>
  <label htmlFor={id}>{t(label)}</label>
  <select id={id} value={value} onChange={event => change(event.target.value)}>
   {options.map(([key, name]) => <option value={key} key={key}>{t(name)}</option>)}
  </select>
 </div>;
}

function ShardLedger({overview, revision}: {overview: Extract<Overview, {enabled: true}>; revision: number}) {
 const [filters, setFilters] = useState<Filters>({scope: '', db_code: '', year: '', status: 'incomplete'});
 const [ledger, setLedger] = useState<Ledger | null>(null);
 const [error, setError] = useState('');
 const [copied, setCopied] = useState('');
 const [manual, setManual] = useState('');
 const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
 const manualField = useRef<HTMLInputElement>(null);
 const years = [...new Set([...Array.from({length: 12}, (_, i) => 2026 - i),
  ...overview.shards_summary.by_year.map(row => row.year)])].sort((a, b) => b - a);

 useEffect(() => {
  const controller = new AbortController();
  async function read() {
   const params = new URLSearchParams({status: filters.status, limit: '1000'});
   if (filters.scope) params.set('scope', filters.scope);
   if (filters.db_code) params.set('db_code', filters.db_code);
   if (filters.year) params.set('year', filters.year);
   try {
    const getPage = (offset: number): Promise<Ledger> => {
     params.set('offset', String(offset));
     return api(base + '/shards?' + params, 'GET', undefined, controller.signal);
    };
    const result = await getPage(0);
    const items = [...result.items];
    for (let offset = 1000; offset < result.total; offset += 1000) {
     const next = await getPage(offset);
     items.push(...next.items);
    }
    if (!controller.signal.aborted) {
     setLedger({...result, items});
     setError('');
    }
   } catch (problem) {
    if (!controller.signal.aborted) setError((problem as Error).message);
   }
  }
  void read();
  return () => controller.abort();
 }, [filters, revision]);
 useEffect(() => () => clearTimeout(timer.current), []);
 useEffect(() => {
  if (manual) {
   manualField.current?.focus();
   manualField.current?.select();
  }
 }, [manual]);

 function change(field: keyof Filters, value: string) {
  setLedger(null);
  setError('');
  setFilters(previous => ({...previous, [field]: value}));
 }
 async function copy(id: string, value: string) {
  clearTimeout(timer.current);
  setCopied('');
  setManual('');
  try {
   await navigator.clipboard.writeText(value);
   setCopied(id);
   timer.current = setTimeout(() => setCopied(''), 1600);
  } catch {
   setManual(value);
  }
 }
 function download() {
  if (!ledger) return;
  const url = URL.createObjectURL(new Blob([JSON.stringify(ledger, null, 2) + '\n'], {type: 'application/json'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = 'cnki-shards-export.json';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
 }

 return <section className="panel">
  <h2 id="cnki-ledger-heading">{t('分片台账')}</h2>
  <div className="cnki-filter-bar">
   <Filter label={t('学科')} value={filters.scope} options={disciplines} change={value => change('scope', value)}/>
   <Filter label={t('学位')} value={filters.db_code} options={degrees} change={value => change('db_code', value)}/>
   <Filter label={t('年份')} value={filters.year} options={[[ '', '全部'], ...years.map((year): Option => [String(year), year ? String(year) : '未标年份'])]}
    change={value => change('year', value)}/>
   <Filter label={t('状态')} value={filters.status} options={statuses} change={value => change('status', value)}/>
   <button type="button" className="compact" disabled={!ledger?.enabled || !!error} onClick={download}>
    <Icon name="download"/>{t('下载 JSON')}
   </button>
  </div>
  {error && <p className="error-box" role="alert">{t(error)}</p>}
  {manual && <label className="notice">{t('请手动复制所选文本。')}<input ref={manualField} readOnly value={manual}/></label>}
  <p className="muted" role="status">{ledger ? t('筛选结果 {matched} / {total} 个分片', {
   matched: fmt(ledger.total), total: fmt(overview.shards_summary.total),
  }) : error ? '' : t('正在读取…')}</p>
  {!!ledger?.items.length && <div className="table-scroll cnki-ledger-table" tabIndex={0} role="region" aria-labelledby="cnki-ledger-heading">
   <table><thead><tr>{['分片 ID', '学位', '年份', '状态', '已采 / 预期', '下批区间', '操作']
    .map(label => <th key={label} scope="col">{t(label)}</th>)}</tr></thead>
    <tbody>{ledger.items.map(item => <tr key={item.shard_id}>
     <th scope="row"><code>{item.shard_id}</code></th>
     <td title={item.db_filter_hint}>{item.db_code}</td><td>{item.year || '—'}</td>
     <td><StatusBadge status={item.status}/></td>
     <td>{fmt(item.collected_unique)} / {item.expected_total === null ? '—' : fmt(item.expected_total)}</td>
     <td>{item.next_range_hint || '—'}</td>
     <td><div className="actions">{([
      ['query', '复制检索式', item.kns_query_hint],
      ['filename', '复制标准包名', item.suggested_filename_prefix],
     ]).map(([key, label, value]) => {
      const id = item.shard_id + ':' + key;
      return <button key={key} type="button" className="compact" onClick={() => void copy(id, value)}>
       {t(copied === id ? '已复制' : label)}
      </button>;
     })}</div></td>
    </tr>)}</tbody>
   </table>
  </div>}
 </section>;
}

async function readCsrf(): Promise<string> {
 const session = await api('/api/auth/session');
 if (session.interface !== 'admin' || !session.user || !session.csrf) throw new Error(t('请重新登录管理端。'));
 return session.csrf;
}

function fulltextState(state: string) {
 const key = state === 'ready' ? 'ready_total' : state as keyof typeof fulltextLabels;
 return t(fulltextLabels[key] || state);
}

function FulltextQueueSection({value, refresh}: {value: FulltextQueue; refresh: () => Promise<void>}) {
 const [paperId, setPaperId] = useState('');
 const [selected, setSelected] = useState<string[]>([]);
 const [busy, setBusy] = useState(false);
 const [receipts, setReceipts] = useState<FulltextRequest[]>([]);
 const [error, setError] = useState('');
 const inputId = useId();
 const titleId = useId();
 const available = new Set(value.items.map(item => item.paper_id));
 const batch = selected.filter(id => available.has(id));
 const validId = (id: string | null) => !!id && /^[1-9][0-9]*$/.test(id) && Number.isSafeInteger(Number(id));
 async function submit(ids: string[], retry: boolean) {
  if (busy || !ids.length || !ids.every(validId)) return;
  setBusy(true); setError(''); setReceipts([]);
  try {
   const csrf = await readCsrf();
   const result = await fetch(base + '/fulltext/ensure', {
    method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf},
    body: JSON.stringify({...(ids.length === 1 ? {paper_id: Number(ids[0])} : {paper_ids: ids.map(Number)}), retry}),
   });
   if (!result.ok) throw Error(t('全文请求提交失败'));
   let reply: {items: FulltextRequest[]};
   try { reply = await result.json(); } catch { throw Error(t('全文请求提交失败')); }
   setReceipts(reply.items);
   setSelected([]);
   await refresh();
  } catch (problem) {
   setError((problem as Error).message);
  } finally {
   setBusy(false);
  }
 }
 return <section className="panel">
  <h2 id={titleId}>{t('全文按需队列')}</h2>
  {value.configured
   ? <p className="muted">{fulltextCounts.map(key => t(fulltextLabels[key]) + ' ' + fmt(value.counts[key])).join(' · ')}</p>
   : <p className="muted" role="status">{t('全文队列暂不可用')}</p>}
  <form className="actions" onSubmit={event => {event.preventDefault(); void submit([paperId.trim()], false);}}>
   <label htmlFor={inputId}>{t('论文 ID')}</label>
   <input id={inputId} inputMode="numeric" value={paperId} onChange={event => setPaperId(event.target.value)}/>
   <button type="submit" className="compact" disabled={busy || !value.configured || !validId(paperId.trim())}>{t('触发获取')}</button>
   <button type="button" className="compact" disabled={busy || !value.configured || !batch.length}
    onClick={() => void submit(batch, true)}>{t('批量重试')}</button>
  </form>
  <div role="status" aria-live="polite">{receipts.map(item =>
   <div key={item.paper_id}>{item.paper_id} · {fulltextState(item.state)}{item.error ? ' · ' + item.error : ''}</div>)}</div>
  {error && <p role="alert" className="error">{t(error)}</p>}
  {!!value.items.length && <div className="table-scroll" tabIndex={0} role="region" aria-labelledby={titleId}>
   <table aria-labelledby={titleId}>
    <thead><tr>
     <th scope="col">{t('选择')}</th><th scope="col">{t('论文 ID')}</th><th scope="col">{t('状态')}</th>
     <th scope="col">{t('更新时间')}</th><th scope="col">{t('操作')}</th>
    </tr></thead>
    <tbody>{value.items.map((item, index) => {
     const id = item.paper_id;
     return <tr key={item.request_id || index}>
      <td>{id && validId(id) && <input type="checkbox" aria-label={t('选择论文 {id}', {id})}
       checked={selected.includes(id)} disabled={busy} onChange={event => {
        const checked = event.target.checked;
        setSelected(previous => checked ? [...new Set([...previous, id])] : previous.filter(value => value !== id));
       }}/>}</td>
      <th scope="row">{id || '—'}{item.title && <div className="muted">{item.title}</div>}</th>
      <td>{fulltextState(item.state)}{item.error && <div className="muted">{item.error}</div>}</td>
      <td>{time(item.updated_at || undefined)}</td>
      <td>{id && validId(id) && <button type="button" className="compact" disabled={busy}
       aria-label={t('重试论文 {id}', {id})} onClick={() => void submit([id], true)}>{t('重试')}</button>}</td>
     </tr>;
    })}</tbody>
   </table>
  </div>}
 </section>;
}

async function postChunk(file: File, id: string, index: number, total: number, csrf: string) {
 const params = new URLSearchParams({
  filename: file.name, upload_id: id, chunk_index: String(index), total_chunks: String(total),
 });
 const result = await fetch(base + '/inbox/upload?' + params, {
  method: 'POST', credentials: 'same-origin',
  headers: {'Content-Type': 'application/octet-stream', 'X-CSRF-Token': csrf},
  body: file.slice(index * chunkSize, (index + 1) * chunkSize),
 });
 let value: any = {};
 try { value = await result.json(); } catch { value = {error: 'upload_http_' + result.status}; }
 return {status: result.status, ok: result.ok, value};
}

export default function CnkiAdminDesk() {
 const [overview, setOverview] = useState<Overview | null>(null);
 const [uploads, setUploads] = useState<Upload[]>([]);
 const [error, setError] = useState('');
 const [revision, setRevision] = useState(0);
 const [dragging, setDragging] = useState(false);
 const queue = useRef(Promise.resolve());
 const refreshRequest = useRef<Promise<void> | null>(null);
 const currentReceipts = useRef<ReadonlySet<string>>(new Set());
 const lastExportReceipt = useRef('');
 const picker = useRef<HTMLInputElement>(null);

 const refresh = useCallback(() => {
  if (!refreshRequest.current) {
   refreshRequest.current = (async () => {
    try {
     const value: Overview = await api(base + '/overview');
     setOverview(value);
     setError('');
     if (value.enabled) {
      currentReceipts.current = new Set(value.recent_jobs.map(receiptKey));
      setUploads(previous => matchReceipts(previous, value.recent_jobs));
      const job = value.recent_jobs.find(job => laneLabel(job.kind) === laneLabel('exports') && successfulJobs.has(job.status || ''));
      if (job) {
       const key = receiptKey(job);
       if (lastExportReceipt.current !== key) setRevision(previous => previous + 1);
       lastExportReceipt.current = key;
      }
     }
    } catch (problem) {
     setError((problem as Error).message);
    } finally {
     refreshRequest.current = null;
    }
   })();
  }
  return refreshRequest.current;
 }, []);

 useEffect(() => { void refresh(); }, [refresh]);
 const polling = uploads.some(upload => ['waiting', 'uploading', 'queued'].includes(upload.state));
 const refreshInterval = polling ? 3000 : overview ? 10000 : null;
 useEffect(() => {
  if (refreshInterval === null) return;
  const timer = setInterval(() => { if (!document.hidden) void refresh(); }, refreshInterval);
  return () => clearInterval(timer);
 }, [refreshInterval, refresh]);

 function update(id: string, patch: Partial<Upload>) {
  setUploads(previous => previous.map(upload => upload.id === id ? {...upload, ...patch} : upload));
 }

 async function uploadFile(file: File, id: string) {
  update(id, {state: 'uploading'});
  try {
   let csrf = await readCsrf();
   const total = Math.ceil(file.size / chunkSize);
   for (let index = 0; index < total; index++) {
    const priorReceipts = currentReceipts.current;
    let result = await postChunk(file, id, index, total, csrf);
    if (result.status === 403 && result.value.error === 'csrf_rejected') {
     csrf = await readCsrf();
     result = await postChunk(file, id, index, total, csrf);
    }
    if (result.status === 401) window.dispatchEvent(new Event('siftra-auth-expired'));
    if (!result.ok) throw new Error(uploadErrors[result.value.error] || result.value.message || '投递失败，请重试。');
    if (result.status === 201 && index === total - 1 && typeof result.value.filename === 'string') {
     update(id, {state: 'queued', progress: 100, queuedName: result.value.filename, priorReceipts});
     if (!document.hidden) void refresh();
    } else if (result.status === 202 && index < total - 1 && typeof result.value.bytes_received === 'number') {
     update(id, {progress: Math.floor(100 * result.value.bytes_received / file.size)});
    } else {
     throw new Error('投递服务返回了无效的确认。');
    }
   }
  } catch (problem) {
   update(id, {state: 'failed', error: (problem as Error).message});
  }
 }

 function addFiles(files: FileList) {
  for (const file of Array.from(files)) {
   const extension = file.name.toLowerCase().match(/\.[^.]+$/)?.[0] || '';
   const lane = (Object.keys(extensions) as Lane[]).find(key => extensions[key].includes(extension));
   const id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
   const problem = !lane ? uploadErrors.unsupported_file_extension : !file.size ? uploadErrors.empty_file
    : file.size > chunkSize * 64 ? uploadErrors.file_too_large : undefined;
   setUploads(previous => [...previous, {id, lane, name: file.name, progress: 0,
    state: problem ? 'failed' : 'waiting', error: problem}]);
   if (!problem) queue.current = queue.current.then(() => uploadFile(file, id));
  }
 }

 function drop(event: DragEvent<HTMLElement>) {
  event.preventDefault();
  setDragging(false);
  addFiles(event.dataTransfer.files);
 }

 return <div className="admin-stack">
  <div className="actions">
   <button type="button" className="compact" onClick={() => {
    void refresh();
    setRevision(previous => previous + 1);
   }}>{t('刷新')}</button>
  </div>
  {error && <div className="error-box" role="alert">{t(error)}</div>}
  {!overview && !error && <p className="muted" role="status">{t('正在读取…')}</p>}
  {overview?.enabled === false && <p className="notice" role="status">{t('知网管理投递目录尚未配置。')}</p>}
  {overview?.enabled && <><Summary value={overview}/><CoordinatorSection value={overview}/></>}
  {overview?.fulltext_queue && <FulltextQueueSection value={overview.fulltext_queue} refresh={refresh}/>}
  {overview?.enabled && <>
   <section className="panel">
    <h2>{t('投递文件')}</h2>
    <div className={'cnki-dropzone' + (dragging ? ' is-dragging' : '')}
     onDragOver={event => {
      if (!event.dataTransfer.types.includes('Files')) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
      setDragging(true);
     }}
     onDragLeave={event => {
      if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragging(false);
     }} onDrop={drop}>
     <p className="muted">{t('将题录文件或全文文件拖到这里。每个文件最多 512 MiB。')}</p>
     <p className="muted">{t('推荐使用知网「自定义导出 → 全选字段 (.xls/.xlsx/.csv/.txt)」或 NoteFirst (.xml)，可自动入库被引、下载、基金、优秀标识与专题全属性。')}</p>
     <button type="button" className="primary" onClick={() => picker.current?.click()}>
      <Icon name="file"/>{t('选择文件')}
     </button>
     <input ref={picker} type="file" multiple accept={accept} hidden onChange={event => {
      if (event.target.files) addFiles(event.target.files);
      event.target.value = '';
     }}/>
    </div>
    <UploadList uploads={uploads}/>
   </section>
   <Receipts value={overview} uploads={uploads}/>
   <ShardLedger overview={overview} revision={revision}/>
  </>}
 </div>;
}
