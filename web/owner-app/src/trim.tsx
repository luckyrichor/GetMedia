/** 剪辑弹窗：媒体库、单个提取、批量提取三处共用。
 *
 * 版式照手机端的 `AudioEditScreen.kt`（`MediaEditScreen`）搬：画面/波形在上，
 * 下面依次是「当前位置」、三个播放控制、片段卡片、时间输入、保存卡片，
 * 最后是一条通栏的主按钮。手机端是整页 Dialog，网页端做成一个宽弹窗，滚动区域在里面。
 *
 * 几条刻意的取舍：
 *
 * - **段是"保留"的部分**，不是要删的。所以时间轴上被遮住的是要丢掉的区间，
 *   列表叫「片段 N」而不是「第 N 个删除」。
 * - **只有右上角的叉能关**：剪到一半点到遮罩就把选好的段全丢了，这个代价太大。
 *   Esc 仍然保留（等于手机端的返回键），但它不是"点到外面"。
 * - **视频有画面、音频只有声音**：同一条 `<video>`/`<audio>` 既当预览又当试听，
 *   不额外内嵌播放器——手机上也是一块画面 + 一条时间轴。
 * - **时间轴可以没有波形**：仅元数据的条目服务器上没文件，画一条等宽轨道，
 *   拖拽与时间输入照常能用，不为了画个波形去把 1 GB 原件取一遍。
 * - **批量是一次提交 N 个任务**，不是服务端的大任务：每个文件独立成败，
 *   一个失败不影响别的，进度也按文件显示。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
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

/** 缩放档位：手机端是「缩小 / 放大」两键，网页沿用同一套 1→64 的档。 */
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
  const isVideo = first.mediaType === 'video';
  const noun = isVideo ? '视频' : '音频';
  /** 有没有东西可播：服务器有文件，或者批量任务能现取原件。仅元数据的曲目流不出来。 */
  const canPreview = first.hasFile || first.source.kind === 'creator';

  /** 总时长（毫秒）。页面没给就从波形的 `duration_sec` 补上；都拿不到就是 0。 */
  const [total, setTotal] = useState(() => {
    const secs = targets.map((t) => t.durationSec).filter((v): v is number => !!v && v > 0);
    return secs.length ? Math.round(Math.max(...secs) * 1000) : 0;
  });
  const [wave, setWave] = useState<TrimWaveform | null>(null);
  /** 缩略图加载完成时自增，用来触发重绘（`wave` 为 null 时也得重画一次）。 */
  const [imgTick, setImgTick] = useState(0);
  const [waveLoading, setWaveLoading] = useState(true);
  const [waveErr, setWaveErr] = useState('');
  const [segments, setSegments] = useState<Seg[]>([]);
  const [active, setActive] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [viewStart, setViewStart] = useState(0);
  const [position, setPosition] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [mode, setMode] = useState<'copy' | 'overwrite'>('copy');
  const [precise, setPrecise] = useState(false);
  const [titles, setTitles] = useState<string[]>(() => targets.map(defaultTitle));
  const [editStart, setEditStart] = useState('00:00.000');
  const [editEnd, setEditEnd] = useState('00:00.000');
  const [phase, setPhase] = useState<'edit' | 'running' | 'done'>('edit');
  const [rows, setRows] = useState<Row[]>([]);
  const [playMode, setPlayMode] = useState<'none' | 'all' | 'kept'>('none');
  const [quickStart, setQuickStart] = useState('3');
  const [quickEnd, setQuickEnd] = useState('3');
  const [err, setErr] = useState('');

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const mediaRef = useRef<HTMLMediaElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  const dragRef = useRef<{
    kind: 'start' | 'end' | 'move';
    index: number;
    grabMs: number;
    /** 按下时的横坐标：用来判断「只点不拖」，见 `onMove` */
    downX: number;
    /** 已经超过抖动阈值，真正进入拖拽 */
    moved: boolean;
  } | null>(null);
  const cancelRef = useRef(false);

  // ---- 时间轴数据 ------------------------------------------------------
  useEffect(() => {
    let alive = true;
    setWaveLoading(true);
    ownerApi.trimWaveform(first.source, 1200)
      .then((data) => {
        if (!alive) return;
        setWave(data);
        if (data.duration_sec && data.duration_sec > 0) {
          setTotal(Math.round(data.duration_sec * 1000));
        }
      })
      .catch((e) => { if (alive) setWaveErr(messageFor(e)); })
      .finally(() => { if (alive) setWaveLoading(false); });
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
    // 点哪儿播放头就挪到哪儿，画面/声音也跟过去：这样「添加一段」能在任意位置断开，
    // 也能点着看某一帧。**必须先 seek 再判段**——只在空档里 seek 的话，
    // 点在保留段里（最常见的情况）画面就一直停在原处，看起来像没反应。
    setPosition(ms);
    seekMedia(ms);
    const near = 7 / Math.max(pxPerMs(), 0.0001);   // 7px 换算成毫秒
    for (let i = 0; i < segments.length; i++) {
      const seg = segments[i];
      if (!seg) continue;
      if (Math.abs(ms - seg.start) <= near) {
        setActive(i);
        dragRef.current = { kind: 'start', index: i, grabMs: ms, downX: clientX, moved: false };
        canvasRef.current?.setPointerCapture(pointerId);
        return;
      }
      if (Math.abs(ms - seg.end) <= near) {
        setActive(i);
        dragRef.current = { kind: 'end', index: i, grabMs: ms, downX: clientX, moved: false };
        canvasRef.current?.setPointerCapture(pointerId);
        return;
      }
    }
    const inside = segments.findIndex((s) => ms >= s.start && ms <= s.end);
    if (inside >= 0) {
      setActive(inside);
      dragRef.current = { kind: 'move', index: inside, grabMs: ms, downX: clientX, moved: false };
      canvasRef.current?.setPointerCapture(pointerId);
    }
  }

  function onMove(clientX: number) {
    const drag = dragRef.current;
    if (!drag) return;
    // 只点不拖：手指/鼠标抖个一两像素不该把整段挪走（点在段里本来就会 seek）
    if (!drag.moved) {
      if (Math.abs(clientX - drag.downX) < 4) return;
      drag.moved = true;
    }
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

  /** 把播放器（画面或声音）定位到某个时刻。点在时间轴上、拖动、快捷剪辑之后都走这里。
   *
   *  两个细节：
   *  - 播放中改 `currentTime` 会从新位置接着放，不用先暂停；
   *  - 正在「只放保留片段」时点到空档里，切回「播放原文件」——否则 `onTimeUpdate`
   *    会立刻把播放头拽到下一段开头，用户看到的就是「点了没反应」。
   */
  function seekMedia(ms: number) {
    const el = mediaRef.current;
    if (!el) return;
    const sec = Math.max(0, ms) / 1000;
    try {
      el.currentTime = sec;
    } catch {
      /* 没有可播放的源（仅元数据的条目）时浏览器会抛，忽略即可 */
    }
    if (playMode === 'kept' && !segments.some((s) => ms >= s.start && ms <= s.end)) {
      setPlayMode('all');
    }
  }

  function playFrom(ms: number, kind: 'all' | 'kept') {
    const el = mediaRef.current;
    if (!el) return;
    el.currentTime = ms / 1000;
    setPlayMode(kind);
    void el.play().catch(() => setPlayMode('none'));
  }

  /** 暂停/继续：手机端那个纯图标按钮。暂停不清 `playMode`，续播还在原来的模式里。 */
  function togglePlay() {
    const el = mediaRef.current;
    if (!el) return;
    if (el.paused) void el.play().catch(() => setPlayMode('none'));
    else el.pause();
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

  /** 「应用时间」：两个输入框一起提交，和手机端那颗同名按钮一致。 */
  function applyTimes() {
    const a = parseMs(editStart);
    const b = parseMs(editEnd);
    if (a === null || b === null || a >= b || b > total) {
      setErr('请填写有效的起点和终点（mm:ss.mmm）');
      return;
    }
    setErr('');
    setSegments((prev) => withBound(withBound(prev, active, 'start', a, total), active, 'end', b, total));
  }

  function setBoundAtPosition(field: 'start' | 'end') {
    setSegments((prev) => withBound(prev, active, field, Math.round(position), total));
  }

  /** 快捷剪辑：按秒掐头去尾，最常见的「去掉片头片尾」不用去拖两端手柄。
   *
   *  开头和结尾是**两个独立参数**（片头 2 秒、片尾 3 秒很常见，共用一个数做不到）。
   *  作用在**保留段的首尾**（第一段起点 / 最后一段终点），不是把整条重置成一段——
   *  这样已经排好的多段拼接不会被冲掉；连点两次就是各剪两倍。
   */
  function parseCut(text: string, label: string): number | null {
    const secs = Number(text.trim());
    if (!Number.isFinite(secs) || secs <= 0) {
      setErr(`快捷剪辑的「${label}」要先填一个大于 0 的秒数`);
      return null;
    }
    return Math.round(secs * 1000);
  }

  function quickTrim(where: 'start' | 'end' | 'both') {
    const wantStart = where !== 'end';
    const wantEnd = where !== 'start';
    const cutStart = wantStart ? parseCut(quickStart, '剪掉开头') : 0;
    if (cutStart === null) return;
    const cutEnd = wantEnd ? parseCut(quickEnd, '剪掉结尾') : 0;
    if (cutEnd === null) return;

    const out = segments.map((s) => ({ ...s }));
    const head = out[0];
    const tail = out[out.length - 1];
    if (!head || !tail) return;
    const single = head === tail;
    // 单段时头尾是同一个对象：两次剪都要算进去，否则会剪穿
    if (wantStart && head.end - head.start - cutStart < MIN_MS) {
      setErr(`开头只剩 ${((head.end - head.start) / 1000).toFixed(1)} 秒，剪不掉 ${cutStart / 1000} 秒`);
      return;
    }
    if (wantEnd && tail.end - tail.start - cutEnd - (single ? cutStart : 0) < MIN_MS) {
      setErr(`结尾只剩 ${((tail.end - tail.start) / 1000).toFixed(1)} 秒，剪不掉 ${cutEnd / 1000} 秒`);
      return;
    }
    setErr('');
    if (wantStart) head.start += cutStart;
    if (wantEnd) tail.end -= cutEnd;
    setSegments(out);
    // 播放头跟到刚剪出来的那一端，能立刻看到从哪开始 / 到哪结束
    const at = wantStart ? head.start : tail.end;
    setPosition(at);
    seekMedia(at);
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

  /** 右上角的叉：任务已经在服务器上跑了，关窗口不该把它们掐掉。 */
  function closeNow() {
    if (phase === 'running') {
      onClose();
      return;
    }
    finish();
  }

  /** 真正取消还没跑完的那些。 */
  function cancelRest() {
    cancelRef.current = true;
  }

  const keepTotal = segments.reduce((sum, s) => sum + (s.end - s.start), 0);
  const heading = single ? `剪辑${noun}` : '批量剪辑';
  const subtitle = single ? (first.title || '未命名') : `${targets.length} 个文件`;

  /** 缩放：以播放头为中心换视窗，不然放大后画面跳到开头。 */
  function applyZoom(next: number) {
    setZoom(next);
    setViewStart(Math.max(0, Math.min(position - total / next / 2, Math.max(0, total - total / next))));
  }
  const zoomIndex = Math.max(0, ZOOMS.indexOf(zoom));

  return (
    <Modal title={heading} subtitle={subtitle} onClose={closeNow} wide closeIcon maskClose={false}>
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

          {/* 画面：手机端视频在时间轴上方有一块预览，网页端用同一条 <video> 兼作试听源 */}
          {isVideo && canPreview && (
            <div class="trim-preview">
              <video
                ref={(el) => { mediaRef.current = el; }}
                src={audioSrc}
                /* metadata 时浏览器常常一帧都不解，点开弹窗就是一块黑；auto 会先缓冲
                   一小段，首帧能直接画出来。点时间轴 seek 之后也靠它立刻出画面。 */
                preload="auto"
                playsInline
                class="trim-video"
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
                onEnded={() => { setPlaying(false); setPlayMode('none'); }}
                onTimeUpdate={onTimeUpdate}
              />
            </div>
          )}

          <p class="small muted">选中的是保留部分 · 点时间轴定位，拖动两端调整范围</p>

          <div class="trim-card trim-timeline">
            <div class="trim-canvas-wrap">
              <canvas ref={canvasRef} class="trim-canvas"
                      onPointerDown={(e) => onDown(e.clientX, e.pointerId)}
                      onPointerMove={(e) => onMove(e.clientX)}
                      onPointerUp={onUp}
                      onPointerCancel={onUp} />
              {waveLoading && <span class="trim-wave-bar" aria-hidden="true"><i /></span>}
            </div>
            <div class="trim-zoom">
              <button type="button" class="trim-pill" disabled={zoomIndex <= 0}
                      onClick={() => applyZoom(ZOOMS[Math.max(0, zoomIndex - 1)] ?? 1)}>
                缩小
              </button>
              <button type="button" class="trim-pill" disabled={zoomIndex >= ZOOMS.length - 1}
                      onClick={() => applyZoom(ZOOMS[Math.min(ZOOMS.length - 1, zoomIndex + 1)] ?? 1)}>
                放大
              </button>
              <span class="trim-zoom-at">{zoom}×</span>
              <span class="trim-window">
                {fmtMs(viewStart)} — {fmtMs(Math.min(total, viewStart + windowMs))}
              </span>
            </div>
            {zoom > 1 && (
              <input class="trim-scroll" type="range" min={0} max={Math.max(0, total - windowMs)}
                     step={Math.max(10, Math.round(windowMs / 200))}
                     value={viewStart} aria-label="时间轴位置"
                     onInput={(e) => setViewStart(Number((e.target as HTMLInputElement).value))} />
            )}
          </div>

          {/* 当前位置：手机端是一块淡蓝的窄条，扫一眼就知道播放头在哪 */}
          <div class="trim-poscard">
            <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true">
              <circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="1.6" />
              <path d="M10 8.5l5.5 3.5L10 15.5z" fill="currentColor" />
            </svg>
            <strong>{fmtMs(position)}</strong>
            <span class="muted"> / {fmtMs(total)}</span>
          </div>

          <div class="trim-playrow">
            <button type="button" class="btn small" disabled={!canPreview || total <= 0}
                    title={canPreview ? '' : '服务器上没有文件，无法试听'}
                    onClick={() => playFrom(0, 'all')}>
              播放原{noun}
            </button>
            <button type="button" class="btn btn-outline small" disabled={!canPreview || segments.length === 0}
                    onClick={() => playFrom(segments[0]?.start ?? 0, 'kept')}>
              播放保留片段
            </button>
            <button type="button" class="trim-icon-btn" aria-label={playing ? '暂停' : '继续播放'}
                    title={playing ? '暂停' : '继续播放'}
                    disabled={!canPreview} onClick={togglePlay}>
              {playing ? (
                <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
                  <path d="M8 6h3v12H8zM13 6h3v12h-3z" fill="currentColor" />
                </svg>
              ) : (
                <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
                  <path d="M9 6l10 6-10 6z" fill="currentColor" />
                </svg>
              )}
            </button>
          </div>

          {/* 片段卡片：一行一段，点一行选中它，右侧的叉删掉它 */}
          <div class="trim-card trim-seglist">
            {segments.map((seg, i) => (
              <div class={i === active ? 'trim-seg on' : 'trim-seg'} key={i}>
                <button type="button" class="trim-seg-pick" onClick={() => setActive(i)}>
                  <span class="trim-seg-dot" aria-hidden="true" />
                  片段 {i + 1}
                </button>
                <span class="trim-seg-range">{fmtMs(seg.start)} — {fmtMs(seg.end)}</span>
                <span class="trim-seg-len">{(seg.end - seg.start) / 1000 < 0.01 ? '' : `${((seg.end - seg.start) / 1000).toFixed(1)} 秒`}</span>
                <button type="button" class="trim-x" disabled={segments.length <= 1}
                        aria-label={`移除片段 ${i + 1}`} title="移除这一段"
                        onClick={() => dropSegment(i)}>
                  <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
                    <path d="M6 6l12 12M18 6L6 18" fill="none" stroke="currentColor"
                          stroke-width="2" stroke-linecap="round" />
                  </svg>
                </button>
              </div>
            ))}
          </div>

          {activeSeg && (
            <div class="trim-times">
              <label class="field">
                <span>起点 分:秒.毫秒</span>
                <input type="text" value={editStart} aria-label="第几段起点" inputMode="numeric"
                       onInput={(e) => setEditStart((e.target as HTMLInputElement).value)}
                       onBlur={(e) => commitBound('start', (e.target as HTMLInputElement).value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') commitBound('start', (e.target as HTMLInputElement).value);
                       }} />
              </label>
              <label class="field">
                <span>终点 分:秒.毫秒</span>
                <input type="text" value={editEnd} aria-label="第几段终点" inputMode="numeric"
                       onInput={(e) => setEditEnd((e.target as HTMLInputElement).value)}
                       onBlur={(e) => commitBound('end', (e.target as HTMLInputElement).value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') commitBound('end', (e.target as HTMLInputElement).value);
                       }} />
              </label>
              <div class="trim-pills">
                <button type="button" class="trim-pill" onClick={applyTimes}>应用时间</button>
                <button type="button" class="trim-pill" disabled={position >= (activeSeg.end - MIN_MS)}
                        onClick={() => setBoundAtPosition('start')}>
                  当前位置为起点
                </button>
                <button type="button" class="trim-pill" disabled={position <= (activeSeg.start + MIN_MS)}
                        onClick={() => setBoundAtPosition('end')}>
                  当前位置为终点
                </button>
              </div>
            </div>
          )}

          <div class="trim-addrow">
            <button type="button" class="btn btn-outline small" disabled={total <= 0} onClick={addSegment}>
              添加一段
            </button>
            <span class={keepTotal > 0 ? 'small muted' : 'small bad-text'}>
              最终时长 {fmtMs(keepTotal)}（剪掉 {fmtMs(Math.max(0, total - keepTotal))}）· 多段按原顺序拼接
            </span>
          </div>

          {/* 快捷剪辑：掐头去尾是最常见的需求，不必去拖两端手柄；开头和结尾各一个参数 */}
          <div class="trim-card trim-quick">
            <span class="small muted">快捷剪辑 · 按秒掐头去尾（作用在保留段的首尾，连点就累加）</span>
            <div class="trim-quick-row">
              <label class="trim-quick-field">
                <span class="small muted">开头</span>
                <input type="number" min="0.1" step="0.5" value={quickStart}
                       aria-label="剪掉开头秒数" disabled={total <= 0}
                       onInput={(e) => setQuickStart((e.target as HTMLInputElement).value)} />
                <span class="small muted">秒</span>
              </label>
              <label class="trim-quick-field">
                <span class="small muted">结尾</span>
                <input type="number" min="0.1" step="0.5" value={quickEnd}
                       aria-label="剪掉结尾秒数" disabled={total <= 0}
                       onInput={(e) => setQuickEnd((e.target as HTMLInputElement).value)} />
                <span class="small muted">秒</span>
              </label>
              <button type="button" class="trim-pill" disabled={total <= 0}
                      onClick={() => quickTrim('start')}>
                剪掉开头
              </button>
              <button type="button" class="trim-pill" disabled={total <= 0}
                      onClick={() => quickTrim('end')}>
                剪掉结尾
              </button>
              <button type="button" class="trim-pill" disabled={total <= 0}
                      onClick={() => quickTrim('both')}>
                两头都剪
              </button>
            </div>
          </div>

          {/* 保存：另存还是覆盖、视频要不要精确切、叫什么名字 */}
          <div class="trim-card trim-save">
            <label class="trim-radio">
              <input type="radio" name="trim-mode" checked={mode === 'copy'}
                     onChange={() => setMode('copy')} />
              另存为新{noun}
            </label>
            <label class={canOverwrite ? 'trim-radio' : 'trim-radio off'}
                   title={canOverwrite ? '' : '这些条目在服务器上没有文件（仅元数据），只能另存'}>
              <input type="radio" name="trim-mode" checked={mode === 'overwrite'}
                     disabled={!canOverwrite} onChange={() => setMode('overwrite')} />
              覆盖服务器文件
            </label>
            {isVideo && (
              <label class="trim-radio" title="不勾选时按关键帧切，秒级完成；切点会对齐到关键帧，会多留一点画面">
                <input type="checkbox" checked={precise}
                       onChange={(e) => setPrecise((e.target as HTMLInputElement).checked)} />
                精确到帧（较慢）
              </label>
            )}
            {isVideo && !precise && (
              <p class="small muted trim-note">
                快速模式只能按关键帧切：切点会向外对齐，可能多留一两秒；要剪掉的间隔很短时服务端会
                提示改用「精确到帧」。
              </p>
            )}
            {mode === 'overwrite' && (
              <p class="small muted trim-note">
                覆盖只改服务器这一份；手机本地已有的文件不会跟着变，需要在手机上重新下载。
              </p>
            )}

            <div class="trim-titles">
              <span class="small muted">{single ? `${noun}名称` : '逐个改名（可以不一样）'}</span>
              {targets.map((t, i) => (
                <label class="trim-title-row" key={t.key}>
                  {!single && <span class="trim-title-old" title={t.title}>{t.title || '未命名'}</span>}
                  <input type="text" value={titles[i]} maxLength={200} aria-label={`${t.title || '文件'} 的名称`}
                         onInput={(e) => {
                           const v = (e.target as HTMLInputElement).value;
                           setTitles((prev) => prev.map((x, j) => (j === i ? v : x)));
                         }} />
                </label>
              ))}
            </div>
          </div>

          {err && <p class="small bad-text">{err}</p>}

          <button type="button" class="btn trim-submit" disabled={total <= 0} onClick={() => void start()}>
            开始剪辑{single ? '' : `（${targets.length} 个）`}
          </button>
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
                <button type="button" class="btn btn-ghost" onClick={closeNow}>后台执行，关掉</button>
                <button type="button" class="btn btn-danger" onClick={cancelRest}>取消剩下的</button>
              </>
            ) : (
              <button type="button" class="btn trim-submit" onClick={finish}>完成</button>
            )}
          </div>
        </div>
      )}
      {/* 音频没有画面，播放器留在这里；视频用的是上面那条 <video> */}
      {!isVideo && (
        <audio ref={(el) => { mediaRef.current = el; }} src={audioSrc} preload="none"
               onPlay={() => setPlaying(true)}
               onPause={() => setPlaying(false)}
               onTimeUpdate={onTimeUpdate}
               onEnded={() => { setPlaying(false); setPlayMode('none'); }} />
      )}
    </Modal>
  );
}
