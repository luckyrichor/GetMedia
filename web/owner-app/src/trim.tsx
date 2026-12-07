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
import { FORMAT } from './labels';
import { Modal } from './ui';

/** 弹窗要剪的一个文件。`key` 只在页面内唯一（批量时用来对齐标题输入框）。 */
export interface TrimTarget {
  key: string;
  source: TrimSource;
  expectedSeq?: number;
  expectedFileRevision?: string;
  title: string;
  mediaType: MediaType;
  durationSec: number | null;
  /** 服务器上有没有文件。没有 = 只能另存，而且时间轴画不出波形。 */
  hasFile: boolean;
  canResolveSource?: boolean;
  /** 置顶条目。逐个改名时置顶不占序号，那个位置改成「置顶」两个字
   *  （跟创作者页作品序号的算法一致：序号只数普通条目，所以不会跳号）。 */
  pinned?: boolean;
}

interface Seg { start: number; end: number }
/** 进度表的一行：一个文件一条，各自成败。 */
interface Row { key: string; id: number | null; status: string; error: string; recovery?: boolean }

/** 缩放档位：手机端是「缩小 / 放大」两键，网页沿用同一套 1→64 的档。 */
const ZOOMS = [1, 2, 4, 8, 16, 32, 64];
/** 与服务端 `MIN_SEGMENT_MS` 一致：短于这个值切出来是爆音或空文件 */
const MIN_MS = 200;
/** 快捷剪辑的两个框靠**上下箭头按 0.5 秒微调**，所以必须留 `type="number"`。
 *
 *  但 number 输入框并不拦负号（`min="0"` 只在表单校验/提交时生效，输入过程中照样能打），
 *  所以负号要在按键阶段就吃掉，见 `blockNegative`。
 *  别改成 `type="text"` 去自己写正则：那样会丢箭头，而且 `.5` 这种先敲小数点的写法
 *  会被自己的正则判成非法（小数点没了、剩下个 `5`，静默变成 5 秒）。 */
const NEGATIVE_KEYS = new Set(['-', '+', 'e', 'E']);
/** 裁剪能产出的格式：音频只给音频；视频两种都给（"剪一段顺便抽条音轨"）。 */
const VIDEO_OUT = ['mp4', 'mkv', 'webm'];
const AUDIO_OUT = ['m4a', 'mp3', 'flac', 'wav'];
/** 浏览器播不了的容器：只勾了这些（没勾任何能播的）时，胶囊上挂一条悬停提示。
 *  mkv（matroska）Chrome / Firefox / Safari 都不认；手机端 ExoPlayer 正常。
 *  以后再有这类容器（比如 avi / mov）加进来即可，其余格式默认当作能播。 */
const BROWSER_UNPLAYABLE = ['mkv'];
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

/** 原文件名（覆盖时「原文件名覆盖」用；空名退回「未命名」，因为空名称过不了校验）。 */
function originalTitle(t: TrimTarget): string {
  return (t.title || '').trim().slice(0, 200) || '未命名';
}

const STAGE_LABEL: Record<string, string> = {
  fetch: '取原件', trim: '剪辑中', convert: '转格式', save: '保存中',
};

/** 空目标数组等于「没打开」：在这里挡掉，弹窗内部就可以安心认定 `first` 一定存在。 */
export interface TrimProps {
  targets: TrimTarget[];
  onClose: () => void;
  onDone: (msg: string) => void;
}

export function TrimDialog(props: TrimProps) {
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
  const canOverwrite = targets.every((t) => t.hasFile || t.canResolveSource);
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
  /** 名称现在是不是某个预设值（`clip` = 原名（剪辑）、`orig` = 原名、`null` = 用户自己改过）。
   *  切模式时只有还停在预设上才跟着换，手改过的名字不动。 */
  const [namePreset, setNamePreset] = useState<'clip' | 'orig' | null>('clip');
  const [editStart, setEditStart] = useState('00:00.000');
  const [editEnd, setEditEnd] = useState('00:00.000');
  const [phase, setPhase] = useState<'edit' | 'running' | 'done'>('edit');
  const [rows, setRows] = useState<Row[]>([]);
  const [playMode, setPlayMode] = useState<'none' | 'all' | 'kept'>('none');
  /** 快捷剪辑的两个参数：开头剪几秒、结尾剪几秒。文本态单独存，才能输入 "0." 这种中间状态。 */
  const [headText, setHeadText] = useState('0');
  const [tailText, setTailText] = useState('0');
  /** 输出格式（可多选）。默认跟源文件一样，`wave.format` 回来之后才定得下来。 */
  const [formats, setFormats] = useState<string[]>(() => [isVideo ? 'mp4' : 'm4a']);
  const fmtTouched = useRef(false);
  const [err, setErr] = useState('');

  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const mediaRef = useRef<HTMLMediaElement | null>(null);
  const imgRef = useRef<HTMLImageElement | null>(null);
  /** 段的最新值：`onUp` 里要按它回填输入框，而那时闭包里的 `segments` 还差最后一下 */
  const segsRef = useRef<Seg[]>([]);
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

  // 波形回来才知道源文件是什么容器：默认输出格式跟它一样（用户改过就不再覆盖）
  useEffect(() => {
    if (fmtTouched.current) return;
    const src = (wave?.format ?? '').toLowerCase();
    const want = src && (isVideo ? [...VIDEO_OUT, ...AUDIO_OUT] : AUDIO_OUT).includes(src)
      ? src : (isVideo ? 'mp4' : 'm4a');
    setFormats([want]);
  }, [wave?.format, isVideo]);

  // 第一次拿到总时长：默认"整段保留"，用户再往里改
  useEffect(() => {
    if (total <= 0 || segments.length > 0) return;
    setSegments([{ start: 0, end: total }]);
  }, [total]);

  segsRef.current = segments;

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
    syncQuick(segsRef.current);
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
  /** 段变了就把两个快捷输入框回填成"现在剪了多少"（拖手柄、加段、改时间都走这里）。 */
  function syncQuick(segs: Seg[]) {
    const first = segs[0];
    const last = segs[segs.length - 1];
    if (!first || !last) return;
    const sec = (ms: number) => String(Math.round(ms / 100) / 10);
    setHeadText(sec(first.start));
    setTailText(sec(total - last.end));
  }

  /** 快捷剪辑：改哪个参数就改哪一端，不点按钮、不累加。
   *
   *  x 秒从开头去掉 → 第一段起点 = x；y 秒从结尾去掉 → 最后一段终点 = 总长 − y。
   *  两端各自独立（片头 2 秒、片尾 3 秒很常见），都可以是 0 或小数。
   */
  function applyQuick(which: 'head' | 'tail', raw: string) {
    if (which === 'head') setHeadText(raw); else setTailText(raw);
    const text = raw.trim();
    if (text === '') return;                 // 清空时先不动，失焦再回填
    const secs = Number(text);
    if (!Number.isFinite(secs) || secs < 0) return;
    const ms = Math.round(secs * 1000);
    setSegments((prev) => {
      if (prev.length === 0) return prev;
      return which === 'head'
        ? withBound(prev, 0, 'start', ms, total)
        : withBound(prev, prev.length - 1, 'end', total - ms, total);
    });
  }

  /** 负号在按键阶段就吃掉：`type="number"` 的 `min="0"` 拦不住打字，只拦表单校验。
   *  `+` 和 `e`/`E` 一起挡——指数写法（`1e3`）在秒数框里没有意义。 */
  function blockNegative(e: KeyboardEvent) {
    // 带修饰键的一律放过：否则 Ctrl+E / Cmd+E 这类浏览器快捷键会被这里吃掉
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (NEGATIVE_KEYS.has(e.key)) e.preventDefault();
  }

  /** 粘贴、输入法等绕过按键的路径：真拿到负数就夹到 0，不把脏值留在框里。
   *  （敲键盘走不到这里——`-` 在 `blockNegative` 就被吃掉了。） */
  function onQuickInput(which: 'head' | 'tail', el: HTMLInputElement) {
    const secs = el.valueAsNumber;
    if (Number.isFinite(secs) && secs < 0) {
      el.value = '0';
      applyQuick(which, '0');
      return;
    }
    applyQuick(which, el.value);
  }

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
    const out = [...segments, { start, end }];
    setSegments(out);
    setActive(segments.length);
  }

  function dropSegment(index: number) {
    if (segments.length <= 1) return;
    const out = segments.filter((_, i) => i !== index);
    setSegments(out);
    setActive(Math.max(0, Math.min(index, out.length - 1)));
    syncQuick(out);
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
    const out = withBound(segments, active, field, value, total);
    setSegments(out);
    syncQuick(out);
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
    const out = withBound(withBound(segments, active, 'start', a, total), active, 'end', b, total);
    setSegments(out);
    syncQuick(out);
  }

  function setBoundAtPosition(field: 'start' | 'end') {
    const out = withBound(segments, active, field, Math.round(position), total);
    setSegments(out);
    syncQuick(out);
  }

  // ---- 输出格式 --------------------------------------------------------
  /** 视频能给视频容器也能给音频；音频只给音频。默认跟源文件一样。 */
  const outFormats = isVideo ? [...VIDEO_OUT, ...AUDIO_OUT] : [...AUDIO_OUT];
  const sameTypeFormats = isVideo ? VIDEO_OUT : AUDIO_OUT;
  const defaultFormat = (): string => {
    const src = (wave?.format ?? '').toLowerCase();
    if (src && outFormats.includes(src)) return src;
    return isVideo ? 'mp4' : 'm4a';
  };

  function toggleFormat(fmt: string) {
    fmtTouched.current = true;
    setFormats((prev) => {
      if (prev.includes(fmt)) {
        // 至少留一个：全取消等于没格式可选
        return prev.length <= 1 ? prev : prev.filter((f) => f !== fmt);
      }
      return [...outFormats.filter((f) => prev.includes(f) || f === fmt)];
    });
  }

  // ---- 提交 ------------------------------------------------------------
  /** 把名称整体换成某个预设：`clip` = 原名（剪辑）、`orig` = 原文件名。 */
  function applyNamePreset(kind: 'clip' | 'orig') {
    setTitles(targets.map(kind === 'clip' ? defaultTitle : originalTitle));
    setNamePreset(kind);
  }

  /** 换保存方式。名称只要还停在「原文件名」这个预设上，切哪边都补回「（剪辑）」——
   *  也就是说默认永远是带后缀的名字，**只有**在覆盖里点「原文件名覆盖」才会变成原名。
   *  用户手改过的名字（`namePreset === null`）不跟着变。 */
  function switchMode(next: 'copy' | 'overwrite') {
    setMode(next);
    if (namePreset === 'orig') applyNamePreset('clip');
  }

  async function saveConflict(row: Row) {
    if (row.id === null) return;
    setRows((current) => current.map((item) => item.id === row.id ? { ...item, recovery: false } : item));
    try {
      await ownerApi.saveTrimCopy(row.id);
      setRows((current) => current.map((item) => item.id === row.id
        ? { ...item, status: '完成', error: '', recovery: false } : item));
    } catch (error) {
      setRows((current) => current.map((item) => item.id === row.id
        ? { ...item, error: messageFor(error), recovery: true } : item));
    }
  }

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
    if (formats.length === 0) {
      setErr('至少要选一个输出格式');
      return;
    }
    // 曲库条目只能放一个文件：覆盖时必须有同类型的一份，否则"覆盖"落不到任何东西上
    if (mode === 'overwrite' && first.source.kind === 'track'
        && !formats.some((f) => sameTypeFormats.includes(f))) {
      setErr('覆盖需要一个和原条目同类型的格式；只想要别的格式请用「另存为新文件」');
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
          source: target.source, segments: clean, precise, mode,
          title: (titles[i] ?? '').trim(), formats,
          ...(mode === 'overwrite' && { expected_seq: target.expectedSeq, expected_file_revision: target.expectedFileRevision }),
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
          row.recovery = job.recovery_available;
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
  /** 当前勾选里有没有浏览器能播的容器。一个都没有时，播不了的那几个胶囊要提示。
   *  用户只要勾了任意一个能播的（mp4 / webm / m4a / mp3 / flac / wav），就不再提示。 */
  const hasPlayable = formats.some((f) => !BROWSER_UNPLAYABLE.includes(f));
  /** 一个格式胶囊：点一下切换，至少留一个。 */
  const fmtChip = (fmt: string) => {
    const on = formats.includes(fmt);
    const tip = !hasPlayable && BROWSER_UNPLAYABLE.includes(fmt)
      ? `浏览器不支持播放 .${fmt}，建议先勾选浏览器能播的格式（如 .mp4）`
      : undefined;
    return (
      <button type="button" key={fmt} class={on ? 'trim-fmt on' : 'trim-fmt'}
              aria-pressed={on} aria-label={`输出格式 ${fmt}`}
              data-tip={tip}
              onClick={() => toggleFormat(fmt)}>
        {`.${fmt}`}
      </button>
    );
  };
  /** 覆盖时少了同类型格式就没法落盘，提交前就拦住（曲库条目只能放一个文件）。 */
  const overwriteBlocked = mode === 'overwrite' && first.source.kind === 'track'
    && !formats.some((f) => sameTypeFormats.includes(f));
  const heading = single ? `剪辑${noun}` : '批量剪辑';
  const subtitle = single ? (first.title || '未命名') : `${targets.length} 个文件`;

  /** 起点/终点框里的字认不出来时把边框染红。
   *
   *  失焦会 `commitBound` 回滚到当前段的值（不会把错值带进提交），但以前**一声不响**：
   *  填了 `1:99` 或者手滑打成 `1：2o`，框自己变回去了，用户不知道是格式问题。
   *  边框红着至少能告诉人「这格不对」。 */
  const startBad = parseMs(editStart) === null;
  const endBad = parseMs(editEnd) === null;

  /** 逐个改名的序号：只数普通条目，置顶那几行是 `null`（渲染成「置顶」）。
   *  跟创作者页的 `seq` 一个口径——置顶不占号，所以普通条目的序号是连续的、不跳号。 */
  const ordinals: (number | null)[] = (() => {
    let n = 0;
    return targets.map((t) => (t.pinned ? null : ++n));
  })();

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
              <label class={startBad ? 'field is-bad' : 'field'}>
                <span>起点 分:秒.毫秒</span>
                <input type="text" value={editStart} aria-label="第几段起点" inputMode="numeric"
                       aria-invalid={startBad || undefined}
                       title="格式是 mm:ss.mmm，比如 01:23.500；填错会退回原来的值"
                       onInput={(e) => setEditStart((e.target as HTMLInputElement).value)}
                       onBlur={(e) => commitBound('start', (e.target as HTMLInputElement).value)}
                       onKeyDown={(e) => {
                         if (e.key === 'Enter') commitBound('start', (e.target as HTMLInputElement).value);
                       }} />
              </label>
              <label class={endBad ? 'field is-bad' : 'field'}>
                <span>终点 分:秒.毫秒</span>
                <input type="text" value={editEnd} aria-label="第几段终点" inputMode="numeric"
                       aria-invalid={endBad || undefined}
                       title="格式是 mm:ss.mmm，比如 03:24.000；填错会退回原来的值"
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

          {/* 快捷剪辑：填两个数就行——开头剪掉几秒、结尾剪掉几秒，0 或小数都可以 */}
          <div class="trim-card trim-quick">
            <span class="small muted">快捷剪辑 · 按秒裁剪开头和结尾</span>
            <div class="trim-quick-row">
              <span>裁剪开头</span>
              <input type="number" min="0" step="0.5" inputMode="decimal" value={headText}
                     aria-label="裁剪开头秒数" disabled={total <= 0}
                     title="非负的秒数，可以带小数（小数点用半角 .）；按上下箭头每次 0.5 秒"
                     onKeyDown={blockNegative}
                     onInput={(e) => onQuickInput('head', e.currentTarget)}
                     onBlur={() => syncQuick(segments)} />
              <span>秒，结尾</span>
              <input type="number" min="0" step="0.5" inputMode="decimal" value={tailText}
                     aria-label="裁剪结尾秒数" disabled={total <= 0}
                     title="非负的秒数，可以带小数（小数点用半角 .）；按上下箭头每次 0.5 秒"
                     onKeyDown={blockNegative}
                     onInput={(e) => onQuickInput('tail', e.currentTarget)}
                     onBlur={() => syncQuick(segments)} />
              <span>秒</span>
            </div>
          </div>

          {/* 保存：另存还是覆盖、视频要不要精确切、叫什么名字 */}
          <div class="trim-card trim-save">
            <label class="trim-radio">
              <input type="radio" name="trim-mode" checked={mode === 'copy'}
                     onChange={() => switchMode('copy')} />
              另存为新文件
            </label>
            <label class={canOverwrite ? 'trim-radio' : 'trim-radio off'}
                   title={canOverwrite ? '' : '部分条目没有可供覆盖剪辑的文件或来源链接'}>
              <input type="radio" name="trim-mode" checked={mode === 'overwrite'}
                     disabled={!canOverwrite} onChange={() => switchMode('overwrite')} />
              覆盖原文件
            </label>

            {/* 输出格式：视频可以顺带抽一条音轨出来，所以两种都给 */}
            <div class="trim-formats">
              <span class="small muted">输出格式（可多选）</span>
              <div class="trim-fmt-row">
                {isVideo && <span class="trim-fmt-group">视频</span>}
                {(isVideo ? VIDEO_OUT : []).map((f) => fmtChip(f))}
                {isVideo && <span class="trim-fmt-group">音频</span>}
                {AUDIO_OUT.map((f) => fmtChip(f))}
              </div>
              {mode === 'overwrite' && formats.some((f) => !sameTypeFormats.includes(f)) && (
                <p class="small muted trim-note">
                  覆盖只替换同类型的文件；其它格式（比如 mp3）会另存为新条目。
                </p>
              )}
            </div>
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
              <div class="trim-titles-head">
                <span class="small muted">{single ? `${noun}名称` : '逐个改名'}</span>
                <span class="trim-titles-right">
                  {/* 批量时先说清一共几个：列表有滚动条，光看「开始剪辑（20 个）」得往下翻才知道 */}
                  {!single && <span class="small muted">共 {targets.length} 个文件</span>}
                  {/* 覆盖才会改到原条目：给一个"用回原文件名"的出口（默认是「原名（剪辑）」） */}
                  {mode === 'overwrite' && (
                    <button type="button" class="trim-pill trim-orig-name"
                            title="把名称改回原文件名，不带「（剪辑）」"
                            onClick={() => applyNamePreset('orig')}>
                      原文件名覆盖
                    </button>
                  )}
                </span>
              </div>
              {targets.map((t, i) => (
                <label class="trim-title-row" key={t.key}>
                  {!single && (
                    <span class={t.pinned ? 'trim-title-no pin' : 'trim-title-no'}>
                      {t.pinned ? '置顶' : ordinals[i]}
                    </span>
                  )}
                  {!single && <span class="trim-title-old" title={t.title}>{t.title || '未命名'}</span>}
                  <input type="text" value={titles[i]} maxLength={200} aria-label={`${t.title || '文件'} 的名称`}
                         onInput={(e) => {
                           const v = (e.target as HTMLInputElement).value;
                           setTitles((prev) => prev.map((x, j) => (j === i ? v : x)));
                           setNamePreset(null);   // 手改过就不再跟着模式走
                         }} />
                </label>
              ))}
            </div>
          </div>

          {err && <p class="small bad-text">{err}</p>}

          <button type="button" class="btn trim-submit"
                  disabled={total <= 0 || formats.length === 0 || overwriteBlocked}
                  onClick={() => void start()}>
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
                {phase === 'done' && r.recovery && <button type="button" class="btn btn-ghost small"
                                       onClick={() => void saveConflict(r)}>另存为副本</button>}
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
