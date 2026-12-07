/** 5d：单个提取（原「服务器提取」）。
 *
 * 一条作品链接或一段分享文案 → 服务端解析、下载、入库，页面只负责提交与轮询进度。
 * 两个入口：「只解析」走 `/v2/resolve`，先看一眼标题/时长/大小（不入库）；
 * 「开始提取」走 `/v2/extract`，建任务后由服务端在后台跑。
 *
 * 一条媒体记录只存一份文件，所以输出格式是**单选**（批量提取那边可以一次出多种）。
 * 下方任务列表按批量提取页的规范做成表格：状态分段 + 平台 / 类型 / 存放方式 / 昵称 / 发起时间筛选，
 * 视觉与「权限管理」「邀请码」「批量提取」同一套，见 styles.css 的「单个提取页」段。
 */
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  downloadUrl, ownerApi, type ExtractionJob, type FormatKey, type MediaType,
  type ResolvedMedia, type Storage,
} from '../api';
import { FORMAT, FORMATS_OF, FORMAT_TIP, STORAGE, STORAGE_DESC, platformName } from '../labels';
import { Select } from '../select';
import { TrimHost, prefetchTrim } from '../trim-host';
import type { TrimTarget } from '../trim';
import { KEYS, loadOnce, peek } from '../swr';
import {
  BytesCell, DateRange, DateTimeCell, ErrorBox, Loading, PageHead, Pager, Segmented,
  dayEndSec, dayStartSec,
  fmtBytes, fmtDateTime, fmtDuration, relTime, useToast,
} from '../ui';

/** 三种存放方式（旧的 phone 已并入「只记清单」，不再出现在选项里）。 */
const STORAGE_OPTS: Storage[] = ['metadata', 'cache', 'archive'];

/** 状态文案与色调：与批量提取页同一套取值，语气词不另起一套。
 *  running 用「处理中」而不是「解析/下载中」——六字标签会把 76px 的状态列顶出去。 */
const STATUS_LABEL: Record<string, string> = {
  queued: '排队中',
  running: '处理中',
  done: '已入库',
  failed: '失败',
};
const STATUS_TONE: Record<string, string> = {
  queued: 'idle',
  running: 'warn',
  done: 'ok',
  failed: 'bad',
};
const STATUS_KEYS = ['queued', 'running', 'done', 'failed'] as const;

/** 每页条数：默认 5 条，可选 5 / 10 / 20。
 *  任务是一次全量拉回来的（`/v2/extraction-jobs?limit=50`），所以分页纯在前端做，不动接口。
 *  选过的值记在 localStorage 里——刷新一次就跳回 5 条，等于这个设置白给了。 */
const PAGE_SIZES = [5, 10, 20] as const;
const PAGE_SIZE_DEFAULT = PAGE_SIZES[0];
const PAGE_SIZE_KEY = 'getmedia.extract.pageSize';

function readPageSize(): number {
  try {
    const n = Number(localStorage.getItem(PAGE_SIZE_KEY));
    return (PAGE_SIZES as readonly number[]).includes(n) ? n : PAGE_SIZE_DEFAULT;
  } catch {
    // 隐私模式下 localStorage 会抛，读不到就用默认值
    return PAGE_SIZE_DEFAULT;
  }
}

function savePageSize(n: number) {
  try {
    localStorage.setItem(PAGE_SIZE_KEY, String(n));
  } catch {
    /* 存不了就算了，不影响本次使用 */
  }
}

/** 写剪贴板：优先 Clipboard API；http、旧浏览器、权限被拒时退回 `execCommand`。
 *  返回 false 表示两条路都没成，调用方要给用户一个「手动选中复制」的提示。 */
async function writeClipboard(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    /* 落到下面的兜底 */
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none';
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand('copy');
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

/** 表格列。宽度由 styles.css 的 `--e-*` 变量给，`<col style="width: var(--e-*)">` 引用。 */
const COLS: { label: string; cls: string; mid?: boolean; tip?: string }[] = [
  { label: '序号', cls: 'e-no' },
  { label: '作品', cls: 'e-title' },
  { label: '作者', cls: 'e-who' },
  { label: '状态', cls: 'e-st' },
  { label: '存放', cls: 'e-store' },
  { label: '格式', cls: 'e-fmt' },
  { label: '占用', cls: 'e-bytes', mid: true, tip: '服务器上实际存下来的文件大小；只存元数据时没有文件' },
  { label: '发起时间', cls: 'e-at' },
  { label: '操作', cls: 'e-ops' },
];

/** 一条任务选过的输出格式；没选过格式的老任务按媒体类型的默认值显示。 */
function formatLabel(j: ExtractionJob): string {
  return (j.formats?.length ? j.formats : [FORMATS_OF[j.media_type]?.[0] ?? 'source'])
    .map((f) => FORMAT[f] ?? f)
    .join(' / ');
}

/** 「视频」/「音频」——格式列的第二行，不单独占一列。 */
const mediaTypeLabel = (j: ExtractionJob) => (j.media_type === 'audio' ? '音频' : '视频');

export function ExtractPage() {
  const { show: toast, node: toastNode } = useToast();

  // —— 提取表单 ——
  const [input, setInput] = useState('');
  const [mediaType, setMediaType] = useState<MediaType>('video');
  const [format, setFormat] = useState<FormatKey>('source');
  const [storage, setStorage] = useState<Storage>('metadata');
  const [resolved, setResolved] = useState<ResolvedMedia | null>(null);
  const [busy, setBusy] = useState<'' | 'resolve' | 'extract'>('');
  const [err, setErr] = useState('');

  // —— 任务列表 ——
  /** 上次拉到的任务：有就直接当初始值，切回本页立刻有内容，不用再等一个来回。 */
  const cachedJobs = peek<ExtractionJob[]>(KEYS.extractionJobs);
  const [jobs, setJobs] = useState<ExtractionJob[]>(cachedJobs ?? []);
  const [jobsPhase, setJobsPhase] = useState<'loading' | 'ok' | 'error'>(cachedJobs ? 'ok' : 'loading');
  const [jobsErr, setJobsErr] = useState('');

  /** 打开剪辑弹窗的目标（null = 关着）。只针对已入库的任务，按 track 取源。 */
  const [trimTargets, setTrimTargets] = useState<TrimTarget[] | null>(null);

  // —— 筛选：每项为空 = 不筛；多项之间是「且」关系 ——
  const [fStatus, setFStatus] = useState('');
  const [fNick, setFNick] = useState('');
  const [fPlatform, setFPlatform] = useState('');
  const [fMedia, setFMedia] = useState('');
  const [fStorage, setFStorage] = useState('');
  /** 发起时间两端默认都为空（空 = 不筛），只填一端也生效 */
  const [fSince, setFSince] = useState('');
  const [fUntil, setFUntil] = useState('');

  /** 第几页（1 起）与每页条数：筛选一变就回第 1 页，否则会停在一个已经不存在的页码上。 */
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(readPageSize);

  /** 展开了全文的作品行（按 job.id 记，轮询刷新不会丢）。 */
  const [openIds, setOpenIds] = useState<number[]>([]);
  const toggleOpen = (id: number) =>
    setOpenIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));

  /** 作品列的右键菜单：记住落点和那一行，菜单项按这一行「有什么」决定。
   *  用 fixed 定位跟着鼠标走——表格外面套着滚动容器，absolute 会被裁掉。 */
  const [copyMenu, setCopyMenu] = useState<{ x: number; y: number; job: ExtractionJob } | null>(null);

  /** 右击作品列。已经拖选了文字就放行浏览器原生菜单（系统自带的「复制」更好用）。 */
  function openCopyMenu(
    e: { clientX: number; clientY: number; preventDefault: () => void },
    j: ExtractionJob,
  ) {
    if ((window.getSelection()?.toString() ?? '') !== '') return;
    e.preventDefault();
    // 贴到右/下边时把菜单收回视口内（宽 168 + 边距 8；每项 36px，最多 4 项）
    const w = 176;
    const h = 12 + 36 * 4;
    setCopyMenu({
      x: Math.max(8, Math.min(e.clientX, window.innerWidth - w - 8)),
      y: Math.max(8, Math.min(e.clientY, window.innerHeight - h)),
      job: j,
    });
  }

  async function doCopy(text: string, label: string) {
    setCopyMenu(null);
    const ok = await writeClipboard(text);
    toast(ok ? `已复制${label}` : '复制失败：浏览器不允许写剪贴板，请手动选中后按 ⌘C / Ctrl+C',
      ok ? 'ok' : 'err');
  }

  // 点别处、滚动、Esc、改窗口大小都关掉右键菜单
  useEffect(() => {
    if (!copyMenu) return;
    const close = () => setCopyMenu(null);
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setCopyMenu(null); };
    document.addEventListener('mousedown', close);
    window.addEventListener('scroll', close, true);
    window.addEventListener('resize', close);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', close);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close);
      document.removeEventListener('keydown', onKey);
    };
  }, [copyMenu]);

  const timer = useRef<number | null>(null);

  async function loadJobs(silent = false) {
    if (!silent) setJobsPhase('loading');
    try {
      setJobs(await loadOnce(KEYS.extractionJobs, () => ownerApi.extractionJobs()));
      setJobsPhase('ok');
      setJobsErr('');
    } catch (e) {
      setJobsErr(messageFor(e));
      setJobsPhase('error');
    }
  }

  useEffect(() => {
    // 有缓存时静默刷新：列表先出来，再在背后对齐服务端
    void loadJobs(!!cachedJobs);
    return () => {
      if (timer.current) window.clearInterval(timer.current);
    };
  }, []);

  /** 筛选条件或每页条数一变就回第 1 页：留在第 3 页看新结果没有意义。 */
  useEffect(() => {
    setPage(1);
  }, [fStatus, fNick, fPlatform, fMedia, fStorage, fSince, fUntil, pageSize]);

  // 有在跑的任务才轮询，跑完就停（不留一个永远转的定时器）
  const active = jobs.some((j) => j.status === 'queued' || j.status === 'running');
  useEffect(() => {
    if (!active) {
      if (timer.current) {
        window.clearInterval(timer.current);
        timer.current = null;
      }
      return;
    }
    if (timer.current) return;
    timer.current = window.setInterval(() => void loadJobs(true), 2000);
    return () => {
      if (timer.current) {
        window.clearInterval(timer.current);
        timer.current = null;
      }
    };
  }, [active]);

  async function doResolve() {
    if (!input.trim()) {
      setErr('先把作品链接或分享文案贴进来');
      return;
    }
    setBusy('resolve');
    setErr('');
    setResolved(null);
    try {
      setResolved(await ownerApi.resolve(input.trim(), mediaType));
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy('');
    }
  }

  async function submit(text: string, media: MediaType, store: Storage, fmt: FormatKey) {
    await ownerApi.extract(text.trim(), media, store, [fmt]);
    await loadJobs(true);
  }

  async function doExtract() {
    if (!input.trim()) {
      setErr('先把作品链接或分享文案贴进来');
      return;
    }
    setBusy('extract');
    setErr('');
    try {
      await submit(input, mediaType, storage, format);
      setResolved(null);
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy('');
    }
  }

  /** 失败的任务原样再来一遍：链接、类型、存放方式、格式都沿用当时选的那套。 */
  async function retry(j: ExtractionJob) {
    const fmt = (j.formats?.[0] ?? FORMATS_OF[j.media_type]?.[0] ?? 'source') as FormatKey;
    try {
      await submit(j.input, j.media_type, j.storage as Storage, fmt);
      toast('已重新提交');
    } catch (e) {
      toast(messageFor(e), 'err');
    }
  }

  function resetFilters() {
    setFStatus('');
    setFNick('');
    setFPlatform('');
    setFMedia('');
    setFStorage('');
    setFSince('');
    setFUntil('');
  }

  /** 一条任务是否命中当前所有筛选条件；条件之间是「且」，空条件不参与。 */
  function matchesFilters(j: ExtractionJob): boolean {
    if (fStatus && j.status !== fStatus) return false;
    if (fPlatform && (j.platform ?? '') !== fPlatform) return false;
    if (fMedia && j.media_type !== fMedia) return false;
    if (fStorage && j.storage !== fStorage) return false;
    const nick = (j.uploader ?? '').trim();
    if (fNick.trim() && !nick.toLowerCase().includes(fNick.trim().toLowerCase())) return false;
    const sinceSec = dayStartSec(fSince);
    if (sinceSec != null && j.created_at < sinceSec) return false;
    const untilSec = dayEndSec(fUntil);
    if (untilSec != null && j.created_at > untilSec) return false;
    return true;
  }

  /** 过滤后的全部命中项（分页之前） */
  const filtered = jobs.filter(matchesFilters);
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
  /** 删到只剩一页 / 换了筛选条件时页码可能越界，渲染与翻页都按夹住后的页码来 */
  const pageSafe = Math.min(page, pages);
  /** 当前页真正渲染出来的那些行 */
  const shown = useMemo(
    () => filtered.slice((pageSafe - 1) * pageSize, pageSafe * pageSize),
    [filtered, pageSafe, pageSize],
  );
  const hasFilter = fStatus !== '' || fNick.trim() !== '' || fPlatform !== ''
    || fMedia !== '' || fStorage !== '' || fSince !== '' || fUntil !== '';
  /** 状态分段的每段数量：任务是一次全量拉回来的，所以这些数字是准的。 */
  const statusCount = (s: string) => jobs.filter((j) => j.status === s).length;

  /** 右键菜单项：只列这一行**真的有**的内容，避免「复制作品号」复制出一个「—」。
   *
   *  「复制标题」和「复制原始链接」是**二选一的兜底关系**，不是固定两项：
   *  schema v21 才给 `extract_jobs` 加 `title`，之前的老任务（以及解析失败的任务）
   *  这个字段是空的，列表第一行显示的其实是原始输入。这时再给一个「复制标题」
   *  就等于把同一段文字列两遍——而且用户会以为链接丢了。
   *  所以：有标题 → 「复制标题」(+ 标题与链接不同时再来一项「复制原始链接」)；
   *  没标题 → 直接给「复制原始链接」，名字说清楚复制的是什么。 */
  const copyItems: { text: string; value: string; label: string }[] = [];
  if (copyMenu) {
    const j = copyMenu.job;
    const fullTitle = (j.title ?? '').trim();
    // 顺序：内容本体（标题 / 链接）→ 作品号 → 报错，第一项永远是「这一条是什么」
    if (fullTitle) copyItems.push({ text: '复制标题', value: fullTitle, label: '标题' });
    if (j.input && j.input !== fullTitle) {
      copyItems.push({ text: '复制原始链接', value: j.input, label: '原始链接' });
    }
    if (j.video_id) copyItems.push({ text: '复制作品号', value: j.video_id, label: '作品号' });
    if (j.error_detail) copyItems.push({ text: '复制报错信息', value: j.error_detail, label: '报错信息' });
  }

  return (
    <>
      {toastNode}

      {copyMenu ? (
        <div
          class="menu-pop ctx-menu"
          role="menu"
          aria-label="复制作品信息"
          style={{ top: `${copyMenu.y}px`, left: `${copyMenu.x}px` }}
          onMouseDown={(e) => e.stopPropagation()}
        >
          {copyItems.map((it) => (
            <button
              type="button"
              role="menuitem"
              class="menu-item"
              onClick={() => void doCopy(it.value, it.label)}
            >
              {it.text}
            </button>
          ))}
        </div>
      ) : null}

      <PageHead title="单个提取" />

      {/* ---- 提取表单 ---- */}
      <div class="ext-form">
        <label class={err ? 'field is-bad' : 'field'}>
          <span>作品链接或分享文案</span>
          <textarea
            class="ext-area"
            rows={3}
            maxLength={4000}
            placeholder="粘贴 B 站/抖音的链接，或整段分享文案"
            aria-label="作品链接或分享文案"
            value={input}
            onInput={(e) => { setInput((e.target as HTMLTextAreaElement).value); setErr(''); }}
          />
        </label>

        <div class="ext-grid">
          <div class="field">
            <span>格式</span>
            <Select
              ariaLabel="格式"
              value={mediaType}
              options={[{ value: 'video', label: '视频' }, { value: 'audio', label: '音频' }]}
              onChange={(v) => {
                setMediaType(v as MediaType);
                // 两类格式没有交集：换类别时把输出格式收成那一类最常用的一个，不会留下无效组合
                setFormat((FORMATS_OF[v] ?? ['source'])[0] as FormatKey);
                setErr('');
              }}
            />
          </div>
          <div class="field">
            <span>输出格式</span>
            <Select
              ariaLabel="输出格式"
              value={format}
              options={(FORMATS_OF[mediaType] ?? ['source']).map((f) => ({
                value: f, label: FORMAT[f] ?? f, tip: FORMAT_TIP[f],
              }))}
              onChange={(v) => setFormat(v as FormatKey)}
            />
          </div>
          <div class="field">
            <span>存放方式</span>
            <Select
              ariaLabel="存放方式"
              value={storage}
              options={STORAGE_OPTS.map((s) => ({
                value: s, label: STORAGE[s]!, tip: STORAGE_DESC[s],
              }))}
              onChange={(v) => setStorage(v as Storage)}
            />
          </div>
        </div>

        {err ? <div class="info-bar bad" role="status">{err}</div> : null}

        {/* 解析结果：一条淡蓝信息条，点「只解析」才有；任何字段改动都会把它清掉 */}
        {resolved ? (
          <div class="info-bar" role="status">
            <div class="info-main">
              <strong>{resolved.title}</strong>
              <span class="info-who">
                {resolved.uploader || '未知 UP 主'} · {platformName(resolved.platform)} ·{' '}
                {fmtDuration(resolved.duration_sec)}
                {resolved.estimated_bytes > 0 ? ` · 约 ${fmtBytes(resolved.estimated_bytes)}` : ''}
              </span>
            </div>
            <div class="info-list">
              <span title={resolved.source_url ?? ''}>{resolved.video_id}</span>
              <span>只是「能解析」，还没有入库；要存下来点「开始提取」。</span>
            </div>
          </div>
        ) : null}

        <div class="ext-foot">
          <div class="ext-acts">
            <button type="button" class="btn btn-outline" disabled={busy !== ''} onClick={() => void doResolve()}>
              {busy === 'resolve' ? '解析中…' : '只解析，不入库'}
            </button>
            <button type="button" class="btn" disabled={busy !== ''} onClick={() => void doExtract()}>
              {busy === 'extract' ? '正在提交…' : '开始提取'}
            </button>
          </div>
        </div>
      </div>

      {/* ---- 提取任务 ---- */}
      <div class="sec-head">
        <h2>提取任务</h2>
        <span class="sec-n">共 {jobs.length} 条</span>
      </div>

      {/* 筛选栏：第一行状态分段 + 昵称，第二行平台 / 类型 / 存放方式 + 发起时间 + 重置 */}
      <div class="filter-box ex-filters">
        <div class="filter-line">
          <Segmented
            ariaLabel="按状态筛选"
            value={fStatus}
            onChange={setFStatus}
            items={[
              { key: '', label: '全部', n: jobs.length },
              ...STATUS_KEYS.map((s) => ({ key: s, label: STATUS_LABEL[s] ?? s, n: statusCount(s) })),
            ]}
          />
          <input
            class="search"
            type="search"
            placeholder="输入昵称"
            aria-label="搜索昵称"
            value={fNick}
            onInput={(e) => setFNick((e.target as HTMLInputElement).value)}
          />
        </div>
        <div class="filter-line">
          <span class="ctrl-fixed">
            <Select
              ariaLabel="筛选：平台"
              value={fPlatform}
              options={[
                { value: '', label: '全部平台' },
                { value: 'bilibili', label: 'B 站' },
                { value: 'douyin', label: '抖音' },
              ]}
              onChange={setFPlatform}
            />
          </span>
          <span class="ctrl-fixed">
            <Select
              ariaLabel="筛选：媒体类型"
              value={fMedia}
              options={[
                { value: '', label: '全部类型' },
                { value: 'video', label: '视频' },
                { value: 'audio', label: '音频' },
              ]}
              onChange={setFMedia}
            />
          </span>
          <span class="ctrl-fixed">
            <Select
              ariaLabel="筛选：存放方式"
              value={fStorage}
              options={[{ value: '', label: '全部存放' }].concat(
                STORAGE_OPTS.map((s) => ({ value: s, label: STORAGE[s] ?? s })),
              )}
              onChange={setFStorage}
            />
          </span>
          <DateRange
            label="发起时间"
            from={fSince}
            to={fUntil}
            onChange={(f, t) => { setFSince(f); setFUntil(t); }}
          />
          {hasFilter ? (
            <button type="button" class="text-btn filter-reset" onClick={resetFilters}>重置筛选</button>
          ) : null}
        </div>
      </div>

      <section class="box">
        {jobsPhase === 'loading' ? <Loading what="提取任务" /> : null}
        {jobsPhase === 'error' ? <ErrorBox message={jobsErr} retry={() => void loadJobs()} /> : null}

        {jobsPhase === 'ok' && filtered.length === 0 ? (
          <div class="empty-state">
            <p>{jobs.length === 0 ? '还没有提取任务' : '没有符合条件的任务'}</p>
            {jobs.length === 0 ? (
              <p class="small muted">上面贴一个链接，提交后任务会出现在这里，状态自动刷新。</p>
            ) : (
              <button type="button" class="btn small" onClick={resetFilters}>重置筛选</button>
            )}
          </div>
        ) : null}

        {shown.length > 0 ? (
          <div class="table-wrap">
            <table class="table cr-table ex-table">
              <colgroup>
                {COLS.map((c) => <col style={{ width: `var(--${c.cls})` }} />)}
              </colgroup>
              <thead>
                <tr>
                  {COLS.map((c) => (
                    <th class={[c.cls, c.mid ? 'mid' : ''].filter(Boolean).join(' ')} title={c.tip}>
                      {c.label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {shown.map((j, idx) => {
                  const downloadable = j.status === 'done' && !!j.track_id && j.storage !== 'metadata';
                  return (
                    <tr data-job={j.id}>
                      <td class="e-no muted">{(pageSafe - 1) * pageSize + idx + 1}</td>
                      <td class="e-title" onContextMenu={(e) => openCopyMenu(e, j)}>
                        {/* 标题默认两行、超出省略号，**点一下展开全文**（再点收起）。
                            不恢复横向滚动：格子里再套一个滚动条既跟表格本身的横滚打架，
                            滚轮划过还会把页面滚走；展开是整行变高，不新增第二层滚动。
                            这里用 div + role="button" 而不是 <button>：button 里的文字
                            选不中（浏览器默认不让），而这一格恰恰是用户最想复制的地方。
                            右击弹「复制」菜单，见下面的 .ctx-menu。 */}
                        <div
                          class="t-toggle"
                          role="button"
                          tabIndex={0}
                          aria-expanded={openIds.includes(j.id)}
                          title={`${j.title || j.input}（单击展开/收起，右击复制）`}
                          onClick={() => {
                            // 正在拖选文字就别顺手把行展开了
                            if ((window.getSelection()?.toString() ?? '') !== '') return;
                            toggleOpen(j.id);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              toggleOpen(j.id);
                            }
                          }}
                        >
                          <span class={openIds.includes(j.id) ? 't-main open' : 't-main'}>
                            {j.title || j.input}
                          </span>
                          {/* 失败的任务把原因写在这行（不藏在 tooltip 里）：这条列宽够，
                              而且失败时作品号没什么用，位置让给原因更值 */}
                          {j.status === 'failed' && j.error_detail ? (
                            <span
                              class={openIds.includes(j.id) ? 't-sub bad-text open' : 't-sub bad-text'}
                              title={j.error_detail}
                            >
                              {j.error_detail}
                            </span>
                          ) : (
                            <span class="t-sub">{j.video_id || '—'}</span>
                          )}
                        </div>
                      </td>
                      <td class="e-who">
                        <div class={j.uploader ? 'who-name' : 'who-name weak'} title={j.uploader ?? ''}>
                          {j.uploader || '昵称未知'}
                        </div>
                        <div class="who-sub">{platformName(j.platform)}</div>
                      </td>
                      <td>
                        <span class={`pill tone-${STATUS_TONE[j.status] ?? 'idle'}`} title={j.error_detail ?? undefined}>
                          {STATUS_LABEL[j.status] ?? j.status}
                        </span>
                      </td>
                      {/* 存放与格式拆成两列：以前挤在一格里（「服务器存储 / 视频 · mp4」），
                          扫一列「格式」找 mp4 得逐行读两行字。存放只有三种取值，窄列够用。 */}
                      <td class="e-store">{STORAGE[j.storage] ?? j.storage}</td>
                      <td class="e-fmt">
                        <div class="fmt" title={`${mediaTypeLabel(j)} · ${formatLabel(j)}`}>
                          {formatLabel(j)}
                        </div>
                        <div class="sub">{mediaTypeLabel(j)}</div>
                      </td>
                      <td class="e-bytes mid">
                        {j.bytes && j.bytes > 0
                          ? <BytesCell n={j.bytes} />
                          : <span class="muted">—</span>}
                      </td>
                      <td class="e-at" title={`发起于 ${fmtDateTime(j.created_at)}`}>
                        <DateTimeCell at={j.created_at} />
                        <div class="sub">{relTime(j.created_at)}</div>
                      </td>
                      <td class="e-ops">
                        <div class="row-ops">
                          {downloadable ? (
                            <a class="btn btn-ghost small" href={downloadUrl(j.track_id!)} download>下载</a>
                          ) : null}
                          {/* 已入库就能剪：仅元数据的条目服务端会先取回原件再切 */}
                          {j.status === 'done' && j.track_id ? (
                            <button
                              type="button"
                              class="btn btn-ghost small"
                              title="剪辑这一条（可以只留几段）"
                              onPointerEnter={prefetchTrim} onFocus={prefetchTrim}
                              onClick={async () => {
                                try {
                                  const track = await ownerApi.track(j.track_id!);
                                  setTrimTargets([{
                                    key: `track-${track.id}`,
                                    source: { kind: 'track', track_id: track.id },
                                    title: track.title,
                                    mediaType: track.media_type,
                                    durationSec: track.duration_sec,
                                    hasFile: track.has_file, expectedSeq: track.updated_seq,
                                  }]);
                                } catch (e) {
                                  setErr(messageFor(e));
                                }
                              }}
                            >
                              剪辑
                            </button>
                          ) : null}
                          {j.status === 'failed' ? (
                            <button type="button" class="btn btn-ghost small" onClick={() => void retry(j)}>重试</button>
                          ) : null}
                          {/* 已入库但「只存元数据」：服务端没有文件可下，这是预期行为不是漏了按钮，
                              所以写「无文件」并说明原因，而不是一个让人以为出错的「—」。 */}
                          {!downloadable && j.status === 'done' ? (
                            <span class="ops-none" title="这条只存了元数据，服务器上没有文件，无法下载">无文件</span>
                          ) : null}
                          {!downloadable && j.status !== 'done' && j.status !== 'failed'
                            ? <span class="muted">—</span>
                            : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : null}

        {filtered.length > 0 ? (
          <div class="box-foot">
            {/* 左边：总数 + 轮询提示；右边：分页器 + 每页条数（`.pager` 自己右推） */}
            <span class="small muted">共 {filtered.length} 条</span>
            {active ? <span class="small muted">有任务在跑，每 2 秒自动刷新</span> : null}
            <Pager
              page={pageSafe}
              pages={pages}
              onPage={setPage}
              label="提取任务分页"
              pageSize={pageSize}
              sizeOptions={PAGE_SIZES}
              onPageSize={(n) => {
                savePageSize(n);
                setPageSize(n);
              }}
            />
          </div>
        ) : null}
      </section>

      {trimTargets && (
        <TrimHost
          targets={trimTargets}
          onClose={() => setTrimTargets(null)}
          onDone={(msg) => {
            setTrimTargets(null);
            toast(msg, 'ok');
            void loadJobs(true);
          }}
        />
      )}
    </>
  );
}
