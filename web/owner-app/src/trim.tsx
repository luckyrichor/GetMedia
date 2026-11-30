/** 剪辑弹窗：媒体库、单个提取、批量提取三处共用。
 *
 * 交互照手机端的 `MediaEditScreen` 长：时间轴 + 段列表 + 试听 + 另存/覆盖。
 * 三处页面只是"从哪一行打开"不同，弹窗本身不关心来源是曲库条目还是批量作品——
 * 它只拿 `TrimTarget`（来源、时长、有没有文件、媒体类型）。
 *
 * 几条刻意的取舍：
 *
 * - **段是"保留"的部分**，不是要删的。所以时间轴上被遮住的是要丢掉的区间，
 *   段列表叫「第 N 段」而不是「第 N 个删除」。
 * - **试听只出声**（`<audio>`），不内嵌视频画面：剪的时候要看的是波形/缩略图，
 *   不是播放器；手机端也是这样。
 * - **时间轴可以没有波形**：仅元数据的条目服务器上没文件，画一条等宽轨道，
 *   拖拽与时间输入照常能用，不为了画个波形去把 1 GB 原件取一遍。
 * - **批量是一次提交 N 个任务**，不是服务端的大任务：每个文件独立成败，
 *   一个失败不影响别的，进度也按文件显示。
 */
import { useEffect, useMemo, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  creatorItemUrl, mediaUrl, ownerApi, trimThumbsUrl, trimWaveformUrl,
  type MediaType, type TrimJob, type TrimSource, type TrimWaveform,
} from './api';
import { Modal } from './ui';

/** 弹窗要剪的一个文件。`key` 只在页面内唯一（批量时用来对齐标题输入框）。 */
export interface TrimTarget {
  key: string;
  source: TrimSource;
  title: string;
  mediaType: MediaType;
  durationSec: number | null;
  /** 服务器上有没有文件。没有 = 只能另存，而且时间轴画不出波形。 */
  hasFile: boolean;
}

interface Seg { start: number; end: number }
/** 进度表的一行：一个文件一条，各自成败。 */
interface Row { key: string; id: number | null; status: string; error: string }

const ZOOMS = [1, 2, 4, 8, 16, 32, 64];
/** 与服务端 `MIN_SEGMENT_MS` 一致：短于这个值切出来是爆音或空文件 */
const MIN_MS = 200;
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** 毫秒 → `mm:ss.mmm`（与手机端的时间输入格式一致）。 */
export function fmtMs(ms: number): string {
  const total = Math.max(0, Math.round(ms));
  const m = Math.floor(total / 60000);
  const s = Math.floor((total % 60000) / 1000);
  const milli = total % 1000;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(milli).padStart(3, '0')}`;
}

/** `mm:ss.mmm` / `ss.mmm` / `mm:ss` → 毫秒；认不出来返回 null（调用方回滚显示）。 */
export function parseMs(text: string): number | null {
  const t = text.trim().replace('：', ':');
  const m = /^(?:(\d+):)?(\d{1,2}(?:\.\d{1,3})?)$/.exec(t);
  if (!m) return null;
  const seconds = Number(m[2]);
  if (!Number.isFinite(seconds) || seconds >= 60) return null;
  return Math.round(((m[1] ? Number(m[1]) : 0) * 60 + seconds) * 1000);
}

/** 把某一段的起点/终点夹到"不越过邻居、不短于下限"的范围内。 */
function withBound(segs: Seg[], index: number, field: 'start' | 'end', value: number,
                    total: number): Seg[] {
  const out = segs.map((s) => ({ ...s }));
  const seg = out[index];
  if (!seg) return out;
  const prevEnd = index > 0 ? (out[index - 1]?.end ?? 0) : 0;
  const nextStart = index < out.length - 1 ? (out[index + 1]?.start ?? total) : total;
  if (field === 'start') {
    seg.start = Math.max(prevEnd, Math.min(value, seg.end - MIN_MS));
  } else {
    seg.end = Math.min(nextStart, Math.max(value, seg.start + MIN_MS));
  }
  return out;
}

function defaultTitle(t: TrimTarget): string {
  const base = (t.title || '').trim();
  return (base ? `${base}（剪辑）` : '剪辑').slice(0, 200);
}

const STAGE_LABEL: Record<string, string> = {
  fetch: '取原件', trim: '剪辑中', save: '保存中',
};

/** 空目标数组等于「没打开」：在这里挡掉，弹窗内部就可以安心认定 `first` 一定存在。 */
export function TrimDialog(props: {
  targets: TrimTarget[];
  onClose: () => void;
  onDone: (msg: string) => void;
}) {
  const first = props.targets[0];
  if (!first) return null;
  return <TrimBody {...props} first={first} />;
}

function TrimBody({ targets, first, onClose, onDone }: {
  targets: TrimTarget[];
  first: TrimTarget;
  onClose: () => void;
  onDone: (msg: string) => void;
}) {
  const single = targets.length === 1;
  const canOverwrite = targets.every((t) => t.hasFile);

  /** 总时长（毫秒）。页面没给就从波形的 `duration_sec` 补上；都拿不到就是 0。 */
  const [total, setTotal] = useState(() => {
    const secs = targets.map((t) => t.durationSec).filter((v): v is number => !!v && v > 0);
    return secs.length ? Math.round(Math.max(...secs) * 1000) : 0;
  });
  const [wave, setWave] = useState<TrimWaveform | null>(null);
  /** 缩略图加载完成时自增，用来触发重绘（`wave` 为 null 时也得重画一次）。 */
  const [imgTick, setImgTick] = useState(0);
  const [waveErr, setWaveErr] = useState('');
  const [segments, setSegments] = useState<Seg[]>([]);
  const [active, setActive] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [viewStart, setViewStart] = useState(0);
  const [position, setPosition] = useState(0);
  const [mode, setMode] = useState<'copy' | 'overwrite'>('copy');
  const [precise, setPrecise] = useState(false);
  const [titles, setTitles] = useState<string[]>(() => targets.map(defaultTitle));
  const [editStart, setEditStart] = useState('00:00.000');
  const [editEnd, setEditEnd] = useState('00:00.000');
  const [phase, setPhase] = useState<'edit' | 'running' | 'done'>('edit');
  const [rows, setRows] = useState<Row[]>([]);
  const [playMode, setPlayMode] = useState<'none' | 'all' | 'kept'>('none');
  const [err, setErr] = useState('');

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const mediaRef = useRef<HTMLAudioElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const dragRef = useRef<{ kind: 'start' | 'end' | 'move'; index: number; grabMs: number } | null>(null);
  const cancelRef = useRef(false);

  // ---- 时间轴数据 ------------------------------------------------------
  useEffect(() => {
    let alive = true;
    ownerApi.trimWaveform(first.source, 1200)
      .then((data) => {
        if (!alive) return;
        setWave(data);
        if (data.duration_sec && data.duration_sec > 0) {
          setTotal(Math.round(data.duration_sec * 1000));
        }
      })
      .catch((e) => { if (alive) setWaveErr(messageFor(e)); });
    return () => { alive = false; };
  }, [first.key]);

  useEffect(() => {
    if (first.mediaType !== 'video' || !first.hasFile) return;
    const img = new Image();
    img.onload = () => { imgRef.current = img; setImgTick((n) => n + 1); };
    img.onerror = () => { imgRef.current = null; };
    img.src = trimThumbsUrl(first.source, 20);
    return () => { img.onload = null; img.onerror = null; };
  }, [first.key]);

  // 第一次拿到总时长：默认"整段保留"，用户再往里改
  useEffect(() => {
    if (total <= 0 || segments.length > 0) return;
    setSegments([{ start: 0, end: total }]);
  }, [total]);

  // 选中段变化时刷新时间输入框
  const activeSeg = segments[active];
  useEffect(() => {
    if (!activeSeg) return;
    setEditStart(fmtMs(activeSeg.start));
    setEditEnd(fmtMs(activeSeg.end));
  }, [active, activeSeg?.start, activeSeg?.end]);

  const windowMs = total > 0 ? total / zoom : 0;
  useEffect(() => {
    // 缩放后把视窗夹回合法范围
    setViewStart((v) => Math.max(0, Math.min(v, Math.max(0, total - windowMs))));
  }, [zoom, total]);

  // ---- 画时间轴 --------------------------------------------------------
  useEffect(() => {
    const cv = canvasRef.current;
    if (!cv) return;
    const cssW = cv.clientWidth || 760;
    const cssH = 96;
    const dpr = window.devicePixelRatio || 1;
    cv.width = Math.round(cssW * dpr);
    cv.height = Math.round(cssH * dpr);
    const ctx = cv.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    // 颜色跟着主题走：画布不认 CSS 变量，只能在这里读一次
    const dark = window.matchMedia?.('(prefers-color-scheme: dark)').matches ?? false;
    const vars = getComputedStyle(document.documentElement);
    const read = (name: string, fallback: string) => vars.getPropertyValue(name).trim() || fallback;
    const cBg = read('--side', '#eef1f5');
    const cLine = read('--line', '#c8d1dc');
    const cMuted = read('--muted', '#98a2b3');
    const cAccent = read('--accent', '#2458d6');
    const cMask = dark ? 'rgba(0, 0, 0, 0.55)' : 'rgba(15, 23, 42, 0.42)';
    const cKept = dark ? 'rgba(122, 162, 255, 0.18)' : 'rgba(37, 99, 235, 0.16)';
    const cBar = dark ? '#4a5a72' : '#9db4cc';
    const cHead = dark ? '#f87171' : '#dc2626';
    ctx.fillStyle = cBg;
    ctx.fillRect(0, 0, cssW, cssH);
    if (total <= 0) {
      ctx.fillStyle = cMuted;
      ctx.font = '12px system-ui, sans-serif';
      ctx.fillText('这个文件没有时长信息，暂时画不出时间轴', 12, cssH / 2);
      return;
    }
    const win = windowMs || total;
    const xOf = (ms: number) => ((ms - viewStart) / win) * cssW;

    // 内容层：视频优先画缩略图条，音频画波形，都没有就留白
    const img = imgRef.current;
    if (img && img.width > 0) {
      const sx = Math.max(0, (viewStart / total) * img.width);
      const sw = Math.max(1, (win / total) * img.width);
      ctx.drawImage(img, sx, 0, sw, img.height, 0, 0, cssW, cssH);
    } else if (wave?.available && wave.buckets.length > 0) {
      const n = wave.buckets.length;
      const from = Math.max(0, Math.floor((viewStart / total) * n));
      const to = Math.min(n, Math.ceil(((viewStart + win) / total) * n));
      const barW = cssW / Math.max(1, to - from);
      ctx.fillStyle = cBar;
      for (let i = from; i < to; i++) {
        const h = Math.max(1, ((wave.buckets[i] ?? 0) / 1000) * (cssH - 8));
        ctx.fillRect((i - from) * barW, (cssH - h) / 2, Math.max(1, barW - 1), h);
      }
    } else {
      ctx.strokeStyle = cLine;
      ctx.setLineDash([4, 4]);
      ctx.beginPath();
      ctx.moveTo(0, cssH / 2);
      ctx.lineTo(cssW, cssH / 2);
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // 遮罩层：不在任何保留段里的部分是"要丢掉的"
    ctx.fillStyle = cMask;
    let cursor = viewStart;
    for (const seg of segments) {
      const a = Math.max(seg.start, viewStart);
      const b = Math.min(seg.end, viewStart + win);
      if (a > cursor) ctx.fillRect(xOf(cursor), 0, xOf(a) - xOf(cursor), cssH);
      cursor = Math.max(cursor, seg.end);
      if (b > a) {
        ctx.fillStyle = cKept;
        ctx.fillRect(xOf(a), 0, xOf(b) - xOf(a), cssH);
        ctx.fillStyle = cMask;
      }
    }
    if (cursor < viewStart + win) {
      ctx.fillRect(xOf(cursor), 0, cssW - xOf(cursor), cssH);
    }

    // 段的边框与两端手柄
    segments.forEach((seg, i) => {
      const x1 = xOf(seg.start);
      const x2 = xOf(seg.end);
      if (x2 < 0 || x1 > cssW) return;
      ctx.strokeStyle = i === active ? cAccent : cMuted;
      ctx.lineWidth = i === active ? 2 : 1;
      ctx.strokeRect(x1, 1, Math.max(2, x2 - x1), cssH - 2);
      ctx.fillStyle = ctx.strokeStyle;
      ctx.fillRect(x1 - 2, 0, 4, cssH);
      ctx.fillRect(x2 - 2, 0, 4, cssH);
    });

    // 播放头
    if (position >= viewStart && position <= viewStart + win) {
      ctx.strokeStyle = cHead;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(xOf(position), 0);
      ctx.lineTo(xOf(position), cssH);
      ctx.stroke();
    }
  }, [segments, active, zoom, viewStart, wave, total, position, windowMs, imgTick]);

  // ---- 拖动 ------------------------------------------------------------
  const msAt = (clientX: number): number => {
    const cv = canvasRef.current;
    if (!cv) return 0;
    const rect = cv.getBoundingClientRect();
    const win = windowMs || total || 1;
    return Math.max(0, Math.min(total, viewStart + ((clientX - rect.left) / rect.width) * win));
  };
  const pxPerMs = (): number => {
    const cv = canvasRef.current;
    const win = windowMs || total || 1;
    return (cv?.clientWidth || 760) / win;
  };

  function onDown(clientX: number, pointerId: number) {
    if (total <= 0) return;
    const ms = msAt(clientX);
    // 点哪儿播放头就挪到哪儿：这样「添加一段」才能在任意位置断开，
    // 而不是只有放完一段之后才知道播放头在哪。
    setPosition(ms);
    const near = 7 / Math.max(pxPerMs(), 0.0001);   // 7px 换算成毫秒
    for (let i = 0; i < segments.length; i++) {
      const seg = segments[i];
      if (!seg) continue;
      if (Math.abs(ms - seg.start) <= near) {
        setActive(i);
        dragRef.current = { kind: 'start', index: i, grabMs: ms };
        canvasRef.current?.setPointerCapture(pointerId);
        return;
      }
      if (Math.abs(ms - seg.end) <= near) {
        setActive(i);
        dragRef.current = { kind: 'end', index: i, grabMs: ms };
        canvasRef.current?.setPointerCapture(pointerId);
        return;
      }
    }
    const inside = segments.findIndex((s) => ms >= s.start && ms <= s.end);
    if (inside >= 0) {
      setActive(inside);
      dragRef.current = { kind: 'move', index: inside, grabMs: ms };
      canvasRef.current?.setPointerCapture(pointerId);
      return;
    }
    // 点在空档里：只挪播放头，顺手把试听也定位过去
    if (mediaRef.current) mediaRef.current.currentTime = ms / 1000;
  }

  function onMove(clientX: number) {
    const drag = dragRef.current;
    if (!drag) return;
    const ms = msAt(clientX);
    setSegments((prev) => {
      if (drag.kind === 'move') {
        const seg = prev[drag.index];
        if (!seg) return prev;
        const delta = ms - drag.grabMs;
        const prevEnd = drag.index > 0 ? (prev[drag.index - 1]?.end ?? 0) : 0;
        const nextStart = drag.index < prev.length - 1 ? (prev[drag.index + 1]?.start ?? total) : total;
        const len = seg.end - seg.start;
        const start = Math.max(prevEnd, Math.min(seg.start + delta, nextStart - len));
        const out = prev.map((s) => ({ ...s }));
        out[drag.index] = { start, end: start + len };
        drag.grabMs = ms;
        return out;
      }
      return withBound(prev, drag.index, drag.kind, ms, total);
    });
  }

  function onUp() {
    dragRef.current = null;
  }

  // ---- 试听 ------------------------------------------------------------
  const audioSrc = first.source.kind === 'track'
    ? mediaUrl(first.source.track_id)
    : creatorItemUrl(first.source.job_id, first.source.video_id, first.source.format ?? undefined);

  function playFrom(ms: number, kind: 'all' | 'kept') {
    const el = mediaRef.current;
    if (!el) return;
    el.currentTime = ms / 1000;
    setPlayMode(kind);
    void el.play().catch(() => setPlayMode('none'));
  }

  function stopPlay() {
    mediaRef.current?.pause();
    setPlayMode('none');
  }

  function onTimeUpdate() {
    const el = mediaRef.current;
    if (!el) return;
    const ms = el.currentTime * 1000;
    setPosition(ms);
    if (playMode !== 'kept') return;
    // 只放保留段：落到空档就跳到下一段，没有下一段就停
    if (segments.some((s) => ms >= s.start - 40 && ms < s.end)) return;
    const next = segments.find((s) => s.start > ms);
    if (next) {
      el.currentTime = next.start / 1000;
    } else {
      el.pause();
      setPlayMode('none');
    }
  }

  // ---- 段操作 ----------------------------------------------------------
  function addSegment() {
    if (total <= 0) return;
    const at = Math.min(Math.max(position, 0), total);
    const inside = segments.findIndex((s) => at > s.start + MIN_MS && at < s.end - MIN_MS);
    if (inside >= 0) {
      // 在段内按一下「添加」= 从这里断开，中间那段就剪掉了
      const seg = segments[inside];
      if (!seg) return;
      const out = segments.map((s) => ({ ...s }));
      out.splice(inside, 1, { start: seg.start, end: at }, { start: at, end: seg.end });
      setSegments(out);
      setActive(inside + 1);
      return;
    }
    const last = segments[segments.length - 1];
    const start = last ? Math.min(last.end, total - MIN_MS) : 0;
    const end = Math.min(total, start + Math.max(MIN_MS, 3000));
    setSegments([...segments, { start, end }]);
    setActive(segments.length);
  }

  function dropSegment(index: number) {
    if (segments.length <= 1) return;
    const out = segments.filter((_, i) => i !== index);
    setSegments(out);
    setActive(Math.max(0, Math.min(index, out.length - 1)));
  }

  function commitBound(field: 'start' | 'end', text: string) {
    const value = parseMs(text);
    if (value === null || !activeSeg) {
      if (activeSeg) {
        setEditStart(fmtMs(activeSeg.start));
        setEditEnd(fmtMs(activeSeg.end));
      }
      return;
    }
    setSegments((prev) => withBound(prev, active, field, value, total));
  }

  // ---- 提交 ------------------------------------------------------------
  async function start() {
    setErr('');
    const clean = segments
      .map((s) => [Math.round(s.start), Math.round(s.end)] as [number, number])
      .filter(([a, b]) => b - a >= MIN_MS);
    if (clean.length === 0) {
      setErr('至少要保留一段，且每段不短于 0.2 秒');
      return;
    }
    if (titles.some((t) => !t.trim())) {
      setErr('名称不能为空');
      return;
    }
    setPhase('running');
    cancelRef.current = false;
    const next: Row[] = targets.map((t) => ({ key: t.key, id: null, status: '排队中', error: '' }));
    const flush = () => setRows(next.map((r) => ({ ...r })));
    flush();
    const ids: number[] = [];
    for (let i = 0; i < targets.length; i++) {
      const target = targets[i];
      const row = next[i];
      if (cancelRef.current || !target || !row) break;
      try {
        const job = await ownerApi.trim({
          source: target.source, segments: clean, precise, mode, title: (titles[i] ?? '').trim(),
        });
        row.id = job.id;
        ids.push(job.id);
      } catch (e) {
        row.status = '失败';
        row.error = messageFor(e);
      }
      flush();
    }
    // 轮询到全部结束：一个文件一个状态，失败不影响别人
    let pending = new Set(ids);
    while (pending.size > 0) {
      await sleep(1200);
      const snapshot = [...pending];
      for (const id of snapshot) {
        try {
          const job: TrimJob = await ownerApi.trimJob(id);
          const row = next.find((r) => r.id === id);
          if (!row) continue;
          row.status = job.status === 'running'
            ? (STAGE_LABEL[job.stage] ?? '处理中')
            : ({ queued: '排队中', done: '完成', failed: '失败', cancelled: '已取消' } as Record<string, string>)[job.status] ?? job.status;
          row.error = job.error_detail ?? '';
          if (job.status === 'done' || job.status === 'failed' || job.status === 'cancelled') {
            pending.delete(id);
          }
        } catch {
          /* 单次查询失败不当作任务失败，下一轮再查 */
        }
      }
      flush();
      if (cancelRef.current) {
        for (const id of pending) void ownerApi.cancelTrim(id).catch(() => undefined);
        pending = new Set();
      }
    }
    setPhase('done');
  }

  const doneCount = rows.filter((r) => r.status === '完成').length;
  const failedCount = rows.filter((r) => r.status === '失败' || r.status === '已取消').length;

  /** 编辑阶段是「取消」，跑完是「完成」（顺带刷新列表）。 */
  function finish() {
    if (phase === 'done') {
      onDone(doneCount > 0
        ? `已剪辑 ${doneCount} 个文件${failedCount ? `，${failedCount} 个失败` : ''}`
        : '没有文件被剪辑');
      return;
    }
    onClose();
  }

  /** 任务已经在服务器上跑了，关窗口不该把它们掐掉。 */
  function closeKeepRunning() {
    onClose();
  }

  /** 真正取消还没跑完的那些。 */
  function cancelRest() {
    cancelRef.current = true;
  }

  const keepTotal = segments.reduce((sum, s) => sum + (s.end - s.start), 0);
  const title = single ? `剪辑 · ${first.title || '未命名'}` : `批量剪辑 · ${targets.length} 个文件`;

  return (
    <Modal title={title} onClose={phase === 'running' ? () => undefined : finish} wide>
      {phase === 'edit' ? (
        <div class="trim-body">
          {!single && (
            <p class="small muted">
              同一套裁剪方式会应用到下面每个文件；每个文件可以单独改名。
            </p>
          )}
          {waveErr && <p class="small muted">时间轴数据取不到：{waveErr}</p>}
          {total <= 0 && (
            <p class="small bad-text">这个文件没有时长信息，时间轴不可用，暂时无法剪辑。</p>
          )}

          <div class="trim-timeline">
            <canvas ref={canvasRef} class="trim-canvas"
                    onPointerDown={(e) => onDown(e.clientX, e.pointerId)}
                    onPointerMove={(e) => onMove(e.clientX)}
                    onPointerUp={onUp}
                    onPointerCancel={onUp} />
            <div class="trim-zoom">
              <button type="button" class="btn btn-ghost small"
                      disabled={playMode !== 'none'}
                      onClick={() => playFrom(0, 'all')}>
                播放原文件
              </button>
              <button type="button" class="btn btn-ghost small"
                      disabled={playMode !== 'none' || segments.length === 0}
                      onClick={() => playFrom(segments[0]?.start ?? 0, 'kept')}>
                播放保留片段
              </button>
              <button type="button" class="btn btn-ghost small" disabled={playMode === 'none'}
                      onClick={stopPlay}>
                停止
              </button>
              <span class="trim-pos">{fmtMs(position)}</span>
              <span class="trim-zoom-btns">
                {ZOOMS.map((z) => (
                  <button type="button" key={z}
                          class={z === zoom ? 'chip on' : 'chip'}
                          title={`放大到 ${z}×`}
                          onClick={() => {
                            setZoom(z);
                            // 以播放头为中心换视窗，不然放大后画面跳到开头
                            setViewStart(Math.max(0, Math.min(position - total / z / 2, total - total / z)));
                          }}>
                    {z}×
                  </button>
                ))}
              </span>
            </div>
            {zoom > 1 && (
              <input class="trim-scroll" type="range" min={0} max={Math.max(0, total - windowMs)}
                     step={Math.max(10, Math.round(windowMs / 200))}
                     value={viewStart} aria-label="时间轴位置"
                     onInput={(e) => setViewStart(Number((e.target as HTMLInputElement).value))} />
            )}
          </div>

          <div class="trim-segs">
            {segments.map((seg, i) => (
              <div class={i === active ? 'trim-seg on' : 'trim-seg'} key={i}>
                <button type="button" class="trim-seg-pick" onClick={() => setActive(i)}>
                  第 {i + 1} 段
                </button>
                <span class="trim-seg-range">{fmtMs(seg.start)} – {fmtMs(seg.end)}</span>
                <span class="small muted">{(seg.end - seg.start) / 1000 < 0.01 ? '' : `${((seg.end - seg.start) / 1000).toFixed(1)} 秒`}</span>
                <button type="button" class="btn btn-ghost small" disabled={segments.length <= 1}
                        onClick={() => dropSegment(i)}>
                  删除
                </button>
              </div>
            ))}
            <button type="button" class="btn btn-ghost small" disabled={total <= 0}
                    onClick={addSegment}>
              添加一段
            </button>
            <span class="small muted">
              保留 {fmtMs(keepTotal)}，剪掉 {fmtMs(Math.max(0, total - keepTotal))}
            </span>
          </div>

          {activeSeg && (
            <div class="trim-times">
              <label class="field">
                <span>起点</span>
                <input value={editStart} aria-label="第几段起点"
                       onInput={(e) => setEditStart((e.target as HTMLInputElement).value)}
                       onBlur={(e) => commitBound('start', (e.target as HTMLInputElement).value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') commitBound('start', (e.target as HTMLInputElement).value);
                       }} />
              </label>
              <label class="field">
                <span>终点</span>
                <input value={editEnd} aria-label="第几段终点"
                       onInput={(e) => setEditEnd((e.target as HTMLInputElement).value)}
                       onBlur={(e) => commitBound('end', (e.target as HTMLInputElement).value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') commitBound('end', (e.target as HTMLInputElement).value);
                       }} />
              </label>
              <span class="small muted">格式 mm:ss.mmm，拖动两端也行</span>
            </div>
          )}

          <div class="trim-mode">
            <label class="trim-radio">
              <input type="radio" name="trim-mode" checked={mode === 'copy'}
                     onChange={() => setMode('copy')} />
              另存为新条目
            </label>
            <label class={canOverwrite ? 'trim-radio' : 'trim-radio off'}
                   title={canOverwrite ? '' : '这些条目在服务器上没有文件（仅元数据），只能另存'}>
              <input type="radio" name="trim-mode" checked={mode === 'overwrite'}
                     disabled={!canOverwrite} onChange={() => setMode('overwrite')} />
              覆盖服务器文件
            </label>
            {first.mediaType === 'video' && (
              <label class="trim-radio" title="不勾选时按关键帧切，秒级完成；切点会对齐到关键帧，会多留一点画面">
                <input type="checkbox" checked={precise}
                       onChange={(e) => setPrecise((e.target as HTMLInputElement).checked)} />
                精确到帧（较慢）
              </label>
            )}
          </div>
          {first.mediaType === 'video' && !precise && (
            <p class="small muted">
              快速模式只能按关键帧切：切点会向外对齐，可能多留一两秒；要剪掉的间隔很短时服务端会
              提示改用「精确到帧」。
            </p>
          )}
          {mode === 'overwrite' && (
            <p class="small muted">
              覆盖只改服务器这一份；手机本地已有的文件不会跟着变，需要在手机上重新下载。
            </p>
          )}

          <div class="trim-titles">
            <span class="small muted">{single ? '名称' : '逐个改名（可以不一样）'}</span>
            {targets.map((t, i) => (
              <label class="trim-title-row" key={t.key}>
                {!single && <span class="trim-title-old" title={t.title}>{t.title || '未命名'}</span>}
                <input value={titles[i]} maxLength={200} aria-label={`${t.title || '文件'} 的名称`}
                       onInput={(e) => {
                         const v = (e.target as HTMLInputElement).value;
                         setTitles((prev) => prev.map((x, j) => (j === i ? v : x)));
                       }} />
              </label>
            ))}
          </div>

          {err && <p class="small bad-text">{err}</p>}

          <div class="modal-actions">
            <button type="button" class="btn btn-ghost" onClick={finish}>取消</button>
            <button type="button" class="btn" disabled={total <= 0} onClick={() => void start()}>
              开始剪辑{single ? '' : `（${targets.length} 个）`}
            </button>
          </div>
        </div>
      ) : (
        <div class="trim-body">
          <ul class="plain tight trim-progress">
            {rows.map((r) => (
              <li key={r.key} class="trim-progress-row">
                <span class="trim-progress-name" title={r.error || ''}>
                  {targets.find((t) => t.key === r.key)?.title || r.key}
                </span>
                <span class={r.status === '失败' || r.status === '已取消' ? 'small bad-text' : 'small muted'}>
                  {r.status}
                </span>
                {r.error && <span class="small bad-text trim-progress-err">{r.error}</span>}
              </li>
            ))}
          </ul>
          <p class="small muted">
            {phase === 'running'
              ? '剪辑在服务器上排队执行，可以关掉这个窗口——任务不会中断，结果会出现在媒体库里。'
              : `完成 ${doneCount} 个${failedCount ? `，失败 ${failedCount} 个` : ''}。`}
          </p>
          <div class="modal-actions">
            {phase === 'running' ? (
              <>
                <button type="button" class="btn btn-ghost" onClick={closeKeepRunning}>后台执行，关掉</button>
                <button type="button" class="btn btn-danger" onClick={cancelRest}>取消剩下的</button>
              </>
            ) : (
              <button type="button" class="btn" onClick={finish}>完成</button>
            )}
          </div>
        </div>
      )}
      <audio ref={mediaRef} src={audioSrc} preload="none"
             onTimeUpdate={onTimeUpdate}
             onEnded={() => setPlayMode('none')}
             onPause={() => setPlayMode('none')} />
    </Modal>
  );
}
