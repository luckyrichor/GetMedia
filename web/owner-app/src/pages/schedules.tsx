/** 5d：定时抓取。
 *
 * 服务端用 `interval_minutes` 而不是 cron：网页可安全改写，不需要解析器；每次触发只是建一个批量任务，
 * 进度要去「批量提取」看。页面负责：建、开关、立刻跑一次、看历史、删。
 */
import { useEffect, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi, type FormatKey, type JobStorage, type MediaType, type Schedule, type ScheduleRun,
  type SelectionMode,
} from '../api';
import { FORMAT, FORMATS_OF, FORMAT_TIP, SELECTION, STORAGE, intervalText, platformName } from '../labels';
import { MultiSelect, Select } from '../select';
import { DateInput, Empty, ErrorBox, fmtTime, Loading, relTime } from '../ui';

const INTERVALS = [60, 360, 720, 1440, 4320, 10080];
/** 跟批量提取页同一套上限：条数上限是页面自己的约束，起点上限来自服务端
 *  `creator_max_start`（默认 500，超了会 `bad_range`）。 */
const MAX_N = 100000;
const MAX_START = 500;
/** 正整数判定：`Number('2.5') > 0` 也成立，光比大小会把小数放进请求里，
 *  服务端按 int 解析直接 422，用户看到的是一句读不懂的报错。 */
const isPosInt = (v: string, max: number) => /^\d+$/.test(v.trim())
  && Number(v) >= 1 && Number(v) <= max;

/** 一条定时任务每次会产出哪些格式；v23 之前建的老任务没有 formats，按媒体类型给默认值。 */
function formatsText(s: Schedule): string {
  const list = s.formats?.length ? s.formats : [FORMATS_OF[s.media_type]?.[0] ?? 'source'];
  return list.map((f) => FORMAT[f] ?? f).join(' / ');
}

export function SchedulesPage() {
  const [rows, setRows] = useState<Schedule[]>([]);
  const [phase, setPhase] = useState<'loading' | 'ok' | 'error'>('loading');
  const [err, setErr] = useState('');
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);

  const [name, setName] = useState('');
  const [platform, setPlatform] = useState('bilibili');
  const [input, setInput] = useState('');
  const [mode, setMode] = useState<SelectionMode>('latest_n');
  const [n, setN] = useState('20');
  const [since, setSince] = useState('');
  const [until, setUntil] = useState('');
  /** 指定起点：起点序号（剔除置顶，1=最新）与方向，跟批量提取页同一套参数 */
  const [startNo, setStartNo] = useState('1');
  const [direction, setDirection] = useState<'older' | 'newer'>('older');
  const [every, setEvery] = useState('1440');
  const [storage, setStorage] = useState<JobStorage>('metadata');
  const [mediaType, setMediaType] = useState<MediaType>('video');
  /** 输出格式可多选，跟批量提取页同一套：每次触发都按这几个格式出文件 */
  const [formats, setFormats] = useState<FormatKey[]>(['source']);
  const [pinned, setPinned] = useState(true);

  async function load() {
    setPhase('loading');
    try {
      setRows(await ownerApi.schedules());
      setPhase('ok');
      setErr('');
    } catch (e) {
      setErr(messageFor(e));
      setPhase('error');
    }
  }

  useEffect(() => {
    void load();
  }, []);

  async function create() {
    if (!name.trim() || !input.trim()) {
      setErr('名字和博主要都填');
      return;
    }
    if (mode === 'latest_n' && !isPosInt(n, MAX_N)) {
      setErr(`最近 N 条要填 1–${MAX_N} 之间的整数`);
      return;
    }
    if (mode === 'from_start' && !isPosInt(startNo, MAX_START)) {
      setErr(`起点序号要填 1–${MAX_START} 之间的整数`);
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await ownerApi.createSchedule({
        name: name.trim(),
        platform,
        input: input.trim(),
        mode,
        interval_minutes: Number(every),
        n: mode === 'latest_n' ? Number(n) : null,
        since: mode === 'date_range' ? since || null : null,
        until: mode === 'date_range' ? until || null : null,
        start_n: mode === 'from_start' ? Number(startNo) : null,
        direction: mode === 'from_start' ? direction : null,
        include_pinned: pinned,
        storage,
        media_type: mediaType,
        formats,
      });
      setName('');
      setInput('');
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function toggle(s: Schedule) {
    setBusy(true);
    setErr('');
    try {
      const next = await ownerApi.patchSchedule(s.id, { enabled: !s.enabled });
      setRows((prev) => prev.map((x) => (x.id === next.id ? next : x)));
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function runOnce(s: Schedule) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.runSchedule(s.id);
      await load();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(s: Schedule) {
    if (!confirm(`删除定时任务「${s.name}」？已经跑出来的批量任务不受影响。`)) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.deleteSchedule(s.id);
      setRows((prev) => prev.filter((x) => x.id !== s.id));
      if (openId === s.id) setOpenId(null);
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <h1>定时任务</h1>
      <p class="lead">
        给一个博主设"每 N 小时/天检查一次，有新作品就建批量任务"。触发只是建任务，
        下载进度和失败条目去「批量提取」看。下一次执行时间由服务端算，页面只显示。
      </p>

      <div class="panel-card">
        <div class="field-row">
          <label class="field">
            <span>名字（唯一）</span>
            <input type="text" maxLength={80} value={name} onInput={(e) => setName((e.target as HTMLInputElement).value)} />
          </label>
          <div class="field">
            <span>平台</span>
            <Select
              ariaLabel="平台"
              value={platform}
              options={[{ value: 'bilibili', label: 'B 站' }, { value: 'douyin', label: '抖音' }]}
              onChange={setPlatform}
            />
          </div>
          <div class="field">
            <span>间隔</span>
            <Select
              ariaLabel="间隔"
              value={every}
              options={INTERVALS.map((m) => ({ value: String(m), label: intervalText(m) }))}
              onChange={setEvery}
            />
          </div>
        </div>

        <label class="field">
          <span>博主主页链接 / UID / 抖音号</span>
          <input type="text" maxLength={2000} value={input} onInput={(e) => setInput((e.target as HTMLInputElement).value)} />
        </label>

        <div class="field-row">
          <div class="field">
            <span>选取方式</span>
            <Select
              ariaLabel="选取方式"
              value={mode}
              options={(['latest_n', 'date_range', 'all', 'from_start'] as SelectionMode[])
                .map((m) => ({ value: m, label: SELECTION[m] ?? m }))}
              onChange={(v) => setMode(v as SelectionMode)}
            />
          </div>
          {mode === 'latest_n' && (
            <label class="field">
              <span>条数</span>
              <input type="number" min={1} value={n} onInput={(e) => setN((e.target as HTMLInputElement).value)} />
            </label>
          )}
          {mode === 'from_start' && (
            <div class="field">
              <span>起点序号</span>
              <div class="field-inline">
                <input
                  type="number"
                  min={1}
                  aria-label="起点序号"
                  value={startNo}
                  onInput={(e) => setStartNo((e.target as HTMLInputElement).value)}
                />
                <Select
                  ariaLabel="提取方向"
                  value={direction}
                  options={[{ value: 'older', label: '往更久' }, { value: 'newer', label: '往最新' }]}
                  onChange={(v) => setDirection(v as 'older' | 'newer')}
                />
              </div>
            </div>
          )}
          {mode === 'date_range' && (
            <>
              <label class="field">
                <span>开始日期</span>
                <DateInput label="开始日期" value={since} onInput={setSince} />
              </label>
              <label class="field">
                <span>结束日期（可空）</span>
                <DateInput label="结束日期（可空）" value={until} onInput={setUntil} />
              </label>
            </>
          )}
          <div class="field">
            <span>存放</span>
            <Select
              ariaLabel="存放方式"
              value={storage}
              options={(['metadata', 'cache', 'archive'] as JobStorage[])
                .map((s) => ({ value: s, label: STORAGE[s]! }))}
              onChange={(v) => setStorage(v as JobStorage)}
            />
          </div>
          <div class="field">
            <span>格式</span>
            <Select
              ariaLabel="格式"
              value={mediaType}
              options={[{ value: 'video', label: '视频' }, { value: 'audio', label: '音频' }]}
              onChange={(v) => {
                setMediaType(v as MediaType);
                // 两类格式没有交集：换类别时把输出格式收成那一类最常用的一个，不会留下无效组合
                setFormats([(FORMATS_OF[v] ?? ['source'])[0] as FormatKey]);
              }}
            />
          </div>
          <div class="field">
            <span>输出格式</span>
            <MultiSelect
              ariaLabel="输出格式"
              values={formats}
              options={(FORMATS_OF[mediaType] ?? ['source']).map((f) => ({
                value: f, label: FORMAT[f] ?? f, tip: FORMAT_TIP[f],
              }))}
              onChange={(v) => setFormats(v as FormatKey[])}
            />
          </div>
        </div>

        {/* 包含置顶作品单独一行：它跟上面的选项不是一类东西，挤在同一行时最后总被折到下一行 */}
        <label class="check">
          <input type="checkbox" checked={pinned} onChange={(e) => setPinned((e.target as HTMLInputElement).checked)} />
          <span>包含置顶作品</span>
        </label>

        <div class="row-actions">
          <button type="button" class="btn" disabled={busy} onClick={() => void create()}>新建定时任务</button>
        </div>
        <p class="small muted">
          间隔最短 15 分钟、最长 7 天。
        </p>
        {err && <div class="alert warn small">{err}</div>}
      </div>

      <h2>已有定时任务</h2>
      {phase === 'loading' && <Loading what="定时任务" />}
      {phase === 'error' && <ErrorBox message={err} retry={() => void load()} />}
      {phase === 'ok' && rows.length === 0 && (
        <Empty>
          <strong>还没有定时任务</strong>
          <p class="small muted">上面建一个，最快下一次就是一小时后（或你选的间隔）。</p>
        </Empty>
      )}
      {phase === 'ok' && rows.length > 0 && (
        <ul class="jobs">
          {rows.map((s) => (
            <li class={s.enabled ? 'job' : 'job off'}>
              <div class="job-head">
                <span class={`tag ${s.enabled ? 'ok' : ''}`}>{s.enabled ? '已启用' : '已停用'}</span>
                <span class="grow ellipsis" title={s.name}>{s.name}</span>
                <span class="small muted nowrap">{intervalText(s.interval_minutes)}</span>
              </div>
              <div class="small muted">
                {platformName(s.platform)} · {SELECTION[s.mode] ?? s.mode}
                {s.mode === 'from_start' && s.start_n
                  ? `（第 ${s.start_n} 条${s.direction === 'newer' ? '往最新' : '往更久'}）`
                  : s.limit_n ? `（${s.limit_n} 条）` : ''}
                {' · '}{STORAGE[s.storage] ?? s.storage}
                {' · '}{s.media_type === 'audio' ? '音频' : '视频'}
                {' · '}{formatsText(s)}
              </div>
              <div class="small">
                下次执行：{s.enabled ? (s.next_run ? `${fmtTime(s.next_run)}（${relTime(s.next_run)}）` : '未排期') : '已停用，不会执行'}
                {s.last_run ? ` · 上次：${fmtTime(s.last_run)}${s.last_status ? `（${s.last_status}）` : ''}` : ''}
                {s.last_job_id ? ` · 上次任务 #${s.last_job_id}` : ''}
              </div>
              <div class="row-actions">
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void toggle(s)}>
                  {s.enabled ? '停用' : '启用'}
                </button>
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void runOnce(s)}>
                  立刻跑一次
                </button>
                <button type="button" class="btn btn-ghost small" onClick={() => setOpenId(openId === s.id ? null : s.id)}>
                  {openId === s.id ? '收起历史' : '执行历史'}
                </button>
                <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void remove(s)}>
                  删除
                </button>
              </div>
              {openId === s.id && <Runs id={s.id} />}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

function Runs({ id }: { id: number }) {
  const [runs, setRuns] = useState<ScheduleRun[] | null>(null);
  const [err, setErr] = useState('');

  useEffect(() => {
    let alive = true;
    ownerApi.scheduleRuns(id).then(
      (r) => alive && setRuns(r),
      (e) => alive && setErr(messageFor(e)),
    );
    return () => {
      alive = false;
    };
  }, [id]);

  if (err) return <div class="alert warn small">{err}</div>;
  if (!runs) return <Loading what="执行历史" />;
  if (runs.length === 0) return <p class="small muted">还没有执行记录。</p>;

  return (
    <ul class="plain tight">
      {runs.map((r, i) => (
        <li class="item-row">
          <span class="tag">{String(r.status ?? '—')}</span>
          <span class="grow small">
            {r.job_id != null ? `任务 #${r.job_id}` : `第 ${i + 1} 次`}
            {r.started_at ? ` · 开始 ${fmtTime(r.started_at as number)}` : ''}
            {r.finished_at ? ` · 结束 ${fmtTime(r.finished_at as number)}` : ''}
          </span>
        </li>
      ))}
    </ul>
  );
}
