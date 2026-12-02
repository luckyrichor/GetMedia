/** TTS 页面共用的文案、状态色、动态参数与草稿模型。
 *
 * 只放「TTS 自己」的东西：标签、步骤顺序、参数编辑器、草稿的默认值与序列化。
 * 页面、项目卡、Run 卡、向导都从这里拿同一套定义，避免各写一份同义词。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { Select } from '../select';
import { fmtBytes } from '../ui';
import type {
  TtsCapabilities,
  TtsFile,
  TtsGoal,
  TtsParamSchema,
  TtsParamSpec,
  TtsPreset,
  TtsRun,
  TtsStepKind,
} from '../api';

export const GOAL_LABEL: Record<TtsGoal, string> = {
  train: '训练声音模型',
  cover: '用已有模型翻唱',
  train_cover: '训练并翻唱',
  vocals: '只处理人声',
  custom: '自定义流水线',
};

export const GOAL_DESC: Record<TtsGoal, string> = {
  train: '用素材训练一个新音色，训练完成后登记为可用模型。',
  cover: '把人声换成已有模型的声音，保留伴奏并混出成品。',
  train_cover: '先训练新音色，再用它翻唱指定歌曲。',
  vocals: '只做人声分离与清理，不转换音色。',
  custom: '自己挑步骤和参数，适合排查问题或做特殊处理。',
};

/** 顺序按用户给的入口顺序：训练、翻唱、训练并翻唱、只处理人声、自定义。 */
export const GOAL_ORDER: TtsGoal[] = ['train', 'cover', 'train_cover', 'vocals', 'custom'];

export const PRESET_LABEL: Record<TtsPreset, string> = {
  fast: '快速',
  standard: '标准',
  quality: '高质量',
};

export const PRESET_NOTE: Record<TtsPreset, string> = {
  fast: '抽样更快、试听更短，适合先看效果。',
  standard: '速度与效果折中，默认用它。',
  quality: '更慢、更细，正式成品再选。',
};

export const STEP_LABEL: Record<TtsStepKind, string> = {
  separate_vocals: '分离人声',
  remove_backing: '去和声',
  remove_reverb: '去混响',
  preview_clip: '试听关卡',
  convert: '转换音色',
  mix: '混音',
  extract_audio: '提取音轨',
  prepare_dataset: '准备数据集',
  dataset_review: '质检试听',
  train: '训练模型',
  checkpoint_compare: '检查点对比',
  register_checkpoint: '登记模型',
  denoise: '降噪',
};

/** 契约里固定的步骤顺序；Run 卡按这个顺序画步骤条。 */
export const STEP_ORDER: TtsStepKind[] = [
  'separate_vocals', 'remove_backing', 'remove_reverb', 'preview_clip', 'convert', 'mix',
];

export const TRAIN_STEP_ORDER: TtsStepKind[] = [
  'extract_audio', 'separate_vocals', 'remove_backing', 'remove_reverb',
  'prepare_dataset', 'dataset_review', 'train', 'checkpoint_compare', 'register_checkpoint',
];
export const VOCAL_STEP_ORDER: TtsStepKind[] = [
  'extract_audio', 'separate_vocals', 'remove_backing', 'remove_reverb', 'denoise',
];
export const CUSTOM_STEP_ORDER: TtsStepKind[] = [...VOCAL_STEP_ORDER, 'convert', 'mix'];
export const ALL_STEP_KINDS = [...new Set([...STEP_ORDER, ...TRAIN_STEP_ORDER, 'denoise' as const])];

/** 可被「跳过步骤」勾掉的步骤（关卡是单独的开关，不在这里）。 */
export const SKIPPABLE = new Set<TtsStepKind>(['remove_backing', 'remove_reverb']);

export const GATE_STEP: TtsStepKind = 'preview_clip';

export const JOB_LABEL: Record<string, string> = {
  separate: '分离音轨',
  convert: '转换音色',
  train: '训练模型',
  separate_vocals: '分离人声',
  remove_backing: '去和声',
  remove_reverb: '去混响',
  preview_clip: '试听片段',
  mix: '混音',
};

/** 项目 / 运行 / 作业 / 步骤共用同一套状态词，避免同一件事在不同层级叫法不同。 */
const STATE_TEXT: Record<string, string> = {
  draft: '草稿',
  created: '已创建',
  ready: '就绪',
  pending: '待开始',
  queued: '排队中',
  preparing: '准备中',
  running: '进行中',
  uploading_result: '回传结果',
  waiting: '等待确认',
  waiting_user: '等待确认',
  awaiting: '等待确认',
  awaiting_confirmation: '等待确认',
  gate: '等待确认',
  paused: '已暂停',
  succeeded: '已完成',
  done: '已完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
  skipped: '已跳过',
};

export const JOB_STATE = STATE_TEXT;
export const TASK_STATE = STATE_TEXT;
export const RUN_STATE = STATE_TEXT;
export const STEP_STATE = STATE_TEXT;

/** Worker / 任务返回的英文错误包一层中文；原文永远保留在详情里，不丢信息。 */
export function ttsErrorText(raw: string | null | undefined): string {
  const value = (raw ?? '').trim();
  if (!value) return '';
  const lower = value.toLowerCase();
  if (lower.includes('worker restarted before the job finished')) {
    return '工作机在任务完成前重启了，任务已中断。';
  }
  if (lower.includes('cancelled by user') || lower.includes('canceled by user')) {
    return '任务已被取消。';
  }
  if (lower.includes('out of memory') || lower.includes('cuda oom')) {
    return '显卡显存不足，任务已失败。';
  }
  if (lower.includes('no space left on device') || lower.includes('disk full')) {
    return '工作机磁盘空间不足，任务已失败。';
  }
  if (lower.includes('file not found') || lower.includes('no such file')) {
    return '工作机找不到任务需要的文件。';
  }
  if (lower.includes('connection reset') || lower.includes('timed out') || lower.includes('timeout')) {
    return '与工作机通信超时，任务已中断。';
  }
  // 已经是中文的 detail 直接展示；纯英文才退回通用说明。
  return /[\u4e00-\u9fff]/.test(value) ? value : '任务执行失败，原始错误见下方详情。';
}

export type Tone = 'good' | 'active' | 'waiting' | 'danger' | 'neutral';

export function stateTone(status: string | null | undefined): Tone {
  switch (status) {
    case 'ready': case 'done': case 'succeeded': return 'good';
    case 'preparing': case 'running': case 'uploading_result': return 'active';
    case 'queued': case 'waiting': case 'waiting_user': case 'paused': return 'waiting';
    case 'failed': case 'interrupted': return 'danger';
    default: return 'neutral';
  }
}

export function Status({ tone, children }: { tone: Tone; children: string }) {
  return <span class={`tts-status tts-status-${tone}`}>{children}</span>;
}

export type FlashTone = 'ok' | 'warn';
export interface FlashMessage { text: string; tone: FlashTone }

/** TTS 自己的即时提示：成功绿色、提醒黄色，可手关，5 秒自动收起。
 *
 *  只用于「刚才做了什么」的一次性回执；持续风险（离线、缺文件、超限）仍放在静态
 *  说明或状态标识里，避免 3 秒轮询时反复弹出同一句话。
 */
export function useTtsFlash(timeout = 5000) {
  const [flash, setFlash] = useState<FlashMessage | null>(null);
  const timer = useRef<number | null>(null);

  function clearTimer() {
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
  }

  function show(text: string, tone: FlashTone = 'ok') {
    clearTimer();
    setFlash({ text, tone });
    timer.current = window.setTimeout(() => {
      timer.current = null;
      setFlash(null);
    }, timeout);
  }

  function dismiss() {
    clearTimer();
    setFlash(null);
  }

  useEffect(() => clearTimer, []);

  return { flash, show, dismiss };
}

export function TtsFlash({ flash, onClose }: { flash: FlashMessage; onClose: () => void }) {
  return (
    <div
      class={`tts-feedback tts-notice tts-flash ${flash.tone === 'warn' ? 'tts-feedback-notice' : 'tts-feedback-ok'}`}
      role="status"
    >
      <span>{flash.text}</span>
      <button type="button" class="tts-notice-close" aria-label="关闭提示" onClick={onClose}>×</button>
    </div>
  );
}

/** 服务端可能把「等关卡确认」写成 waiting / waiting_user / awaiting / gate 之一，页面统一按等待处理。 */
export function isWaitingStatus(status: string | null | undefined): boolean {
  return status === 'waiting' || status === 'waiting_user' || status === 'awaiting'
    || status === 'awaiting_confirmation' || status === 'gate';
}

export function isActiveStatus(status: string | null | undefined): boolean {
  return status === 'queued' || status === 'preparing' || status === 'running'
    || status === 'uploading_result' || status === 'paused' || isWaitingStatus(status);
}

export function isRunActive(run: TtsRun): boolean {
  return isActiveStatus(run.status);
}

/** 文件类型图标：只表达「音频 / 视频 / 压缩包 / 其他」，不做配色以外的装饰。 */
export function FileTypeIcon({ name }: { name: string }) {
  const lower = name.toLowerCase();
  const kind = /\.(wav|flac|mp3|m4a|ogg|aac|opus|aiff|wma)$/.test(lower) ? 'audio'
    : /\.(mp4|mkv|webm|mov)$/.test(lower) ? 'video'
    : /\.zip$/.test(lower) ? 'archive' : 'other';
  return (
    <span class={`tts-file-ico tts-file-ico-${kind}`} aria-hidden="true">
      <svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor"
           stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
        {kind === 'audio' && (
          <>
            <path d="M4 13v-2M8 17V7M12 20V4M16 17V7M20 13v-2" />
          </>
        )}
        {kind === 'video' && (
          <>
            <rect x="3" y="5" width="18" height="14" rx="2.5" />
            <path d="M10 9.5l5 2.5-5 2.5z" />
          </>
        )}
        {kind === 'archive' && (
          <>
            <path d="M4 8.5V19a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19V8.5" />
            <path d="M3 5h18v3.5H3zM10 12h4" />
          </>
        )}
        {kind === 'other' && (
          <>
            <path d="M6 3.5h8l4 4V20a1.5 1.5 0 0 1-1.5 1.5h-10A1.5 1.5 0 0 1 5 20V5A1.5 1.5 0 0 1 6.5 3.5z" />
            <path d="M14 3.5V8h4M8.5 13h7M8.5 16.5h7" />
          </>
        )}
      </svg>
    </span>
  );
}

/** 素材与产物里把「人声 / 伴奏」排在一起，其他文件按名字稳定排序。 */
export function fileOrder(name: string): number {
  const lower = name.toLowerCase();
  if (/^vocals?\b/.test(lower)) return 0;
  if (/^instrumental\b/.test(lower)) return 1;
  if (/^mix\b/.test(lower) || /^converted\b/.test(lower)) return 2;
  return 10;
}

/** 中间省略文件名：末 12 个字符固定露出来，扩展名不会消失。 */
export function FileName({ name }: { name: string }) {
  const characters = Array.from(name);
  const tailLength = characters.length > 20 ? 12 : 0;
  const head = tailLength ? characters.slice(0, -tailLength).join('') : name;
  const tail = tailLength ? characters.slice(-tailLength).join('') : '';
  return <span class="tts-file-name" title={name}><span>{head}</span>{tail && <span>{tail}</span>}</span>;
}

export const AUDIO_RE = /\.(wav|flac|mp3|m4a|ogg|aac|opus|aiff|wma)$/i;
export const VIDEO_RE = /\.(mp4|mkv|webm|mov)$/i;
export const TRAIN_RE = /\.(wav|flac|mp3|m4a|ogg|aac|opus|aiff|wma|zip)$/i;

export function isAudio(name: string): boolean {
  return AUDIO_RE.test(name);
}

/** 关卡结论 → 人话。auto 是「关卡关闭自动通过」，skip 是用户主动跳过。 */
export function decisionText(decision: string | null | undefined): string {
  switch (decision) {
    case 'skip': case 'skipped': return '已手动跳过';
    case 'manual': case 'confirm': case 'confirmed': return '试听后确认';
    case 'auto': return '关卡关闭，自动通过';
    default: return '';
  }
}

/** 草稿里的一份素材。选进来就立刻上传：先建项目、再传文件，但**不建 Run**。
 *  `pending` 表示还没拿到有效项目名；`syncing` 表示服务端已收下、等工作机同步为 ready。 */
export interface TtsDraftUpload {
  key: string;
  file: File;
  fileId: string | null;
  status: 'pending' | 'uploading' | 'syncing' | 'ready' | 'error';
  error: string;
}

export interface TtsDraft {
  name: string;
  goal: TtsGoal;
  /** 已有项目里选中的就绪素材。 */
  selectedIds: string[];
  coverInputId: string | null;
  chosenSteps: TtsStepKind[];
  /** 新项目草稿：第一次有有效名称和文件时创建的任务；取消后也保留为未提交草稿。 */
  taskId: string | null;
  uploads: TtsDraftUpload[];
  preset: TtsPreset;
  gate: boolean;
  trainingGates: Record<'dataset_review' | 'checkpoint_compare', boolean>;
  skipSteps: string[];
  values: Record<string, Record<string, string>>;
  step: 'target' | 'material' | 'settings';
}

export function uploadKey(f: File): string {
  return `${f.name}:${f.size}`;
}

function specDefault(spec: TtsParamSpec): string {
  const d = spec.default;
  if (typeof d === 'boolean') return d ? 'true' : 'false';
  if (d === null || d === undefined) return '';
  return String(d);
}

export function defaultValues(
  schema: TtsParamSchema,
  kinds: TtsStepKind[],
): Record<string, Record<string, string>> {
  const out: Record<string, Record<string, string>> = {};
  for (const kind of kinds) {
    const specs = schema[kind] ?? [];
    const row: Record<string, string> = {};
    for (const spec of specs) row[spec.key] = specDefault(spec);
    out[kind] = row;
  }
  return out;
}

/** 服务端没给 presets 时的兜底：只改 schema 里真实存在的键，不会凭空塞参数。 */
const FALLBACK_PRESET: Record<TtsPreset, Partial<Record<TtsStepKind, Record<string, string>>>> = {
  fast: { convert: { index_rate: '0.5' }, preview_clip: { duration_seconds: '15' } },
  standard: { convert: { index_rate: '0.75' }, preview_clip: { duration_seconds: '30' } },
  quality: { convert: { index_rate: '1' }, preview_clip: { duration_seconds: '60' } },
};

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function overlay(
  base: Record<string, Record<string, string>>,
  source: Record<string, unknown> | null,
): void {
  if (!source) return;
  for (const [kind, params] of Object.entries(source)) {
    const row = base[kind];
    const values = asRecord(params);
    if (!row || !values) continue;
    for (const [key, value] of Object.entries(values)) {
      if (!(key in row)) continue;
      if (value === null || value === undefined) continue;
      row[key] = typeof value === 'boolean' ? (value ? 'true' : 'false') : String(value);
    }
  }
}

/** 切换预设时重建参数：默认值 → 内置兜底 → 服务端同名预设（后者优先）。 */
export function presetValues(
  presets: Record<string, unknown> | undefined,
  preset: TtsPreset,
  schema: TtsParamSchema,
  kinds: TtsStepKind[],
): Record<string, Record<string, string>> {
  const values = defaultValues(schema, kinds);
  overlay(values, (FALLBACK_PRESET[preset] ?? null) as Record<string, unknown> | null);
  const raw = asRecord(presets?.[preset]);
  const source = asRecord(raw?.params) ?? raw;
  overlay(values, source);
  return values;
}

export function toParamsPayload(
  schema: TtsParamSchema,
  values: Record<string, Record<string, string>>,
  kinds: TtsStepKind[],
): Record<string, Record<string, unknown>> {
  const out: Record<string, Record<string, unknown>> = {};
  for (const kind of kinds) {
    const specs = schema[kind] ?? [];
    const row = values[kind];
    if (!row || specs.length === 0) continue;
    const params: Record<string, unknown> = {};
    for (const spec of specs) {
      const raw = row[spec.key];
      if (raw === undefined) continue;
      if (spec.type === 'number' || spec.type === 'integer') {
        const n = Number(raw);
        if (Number.isFinite(n) && raw !== '') params[spec.key] = n;
      } else if (spec.type === 'boolean') {
        params[spec.key] = raw === 'true' || raw === '1';
      } else if (kind === 'train' && spec.key === 'sample_rate' && raw !== '') {
        params[spec.key] = Number(raw);
      } else if (raw !== '') {
        params[spec.key] = raw;
      }
    }
    out[kind] = params;
  }
  return out;
}

export function paramsForStep(schema: TtsParamSchema, step: TtsStepKind): TtsParamSpec[] {
  return schema[step] ?? [];
}

/** Run 步骤条用的进度：已成功的步骤 / 总步骤（跳过算完成）。 */
export function runProgress(run: TtsRun): { done: number; total: number } {
  const total = run.steps.length;
  const done = run.steps.filter((s) => s.status === 'succeeded' || s.status === 'skipped').length;
  return { done, total };
}

export function newDraft(schema: TtsParamSchema, goal: TtsGoal = 'cover'): TtsDraft {
  return {
    name: '',
    goal,
    selectedIds: [],
    coverInputId: null,
    chosenSteps: ['extract_audio', 'separate_vocals'],
    taskId: null,
    uploads: [],
    preset: 'standard',
    gate: true,
    trainingGates: { dataset_review: true, checkpoint_compare: true },
    skipSteps: [],
    values: presetValues(undefined, 'standard', schema, ALL_STEP_KINDS),
    step: 'target',
  };
}

export function goalOf(target: string | null | undefined): TtsGoal {
  return (GOAL_ORDER as string[]).includes(target ?? '') ? target as TtsGoal : 'cover';
}

/** 浏览器端 SHA-256。只用 WebCrypto，不引第三方实现。 */
export async function sha256Hex(bytes: ArrayBuffer | Uint8Array): Promise<string> {
  const data = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new Error('当前浏览器不支持 SHA-256 校验，已停止保存与 ack。');
  const digest = await subtle.digest('SHA-256', data as BufferSource);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
}

export function gpuText(gpu: Record<string, unknown> | null): string {
  if (!gpu) return '未上报';
  const name = typeof gpu.name === 'string'
    ? gpu.name
    : typeof gpu.device === 'string' ? gpu.device : null;
  const used = typeof gpu.memory_used === 'number' ? `${fmtBytes(gpu.memory_used)} / ` : '';
  const mem = typeof gpu.memory_total === 'number' ? ` · ${used}${fmtBytes(gpu.memory_total)}` : '';
  if (name) return `${name}${mem}`;
  const raw = JSON.stringify(gpu);
  return raw.length > 140 ? `${raw.slice(0, 137)}…` : raw;
}

/** 开关：复选行与「开关按钮」共用同一副外观。 */
export function Toggle({ checked, onChange, label, hint, disabled }: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: string;
  hint?: string;
  disabled?: boolean;
}) {
  return (
    <label class={checked ? 'tts-check on' : 'tts-check'}>
      <input type="checkbox" checked={checked} disabled={disabled}
             onChange={(e) => onChange((e.target as HTMLInputElement).checked)} />
      <span>
        <strong>{label}</strong>
        {hint ? <small>{hint}</small> : null}
      </span>
    </label>
  );
}

export function choicesFor(
  spec: TtsParamSpec,
  caps: TtsCapabilities,
  step: TtsStepKind,
): { value: string; label: string }[] {
  const requested = spec.choices;
  if (spec.type === 'model') {
    if (step === 'convert' || step === 'preview_clip') {
      return caps.voice.filter((item) => !requested || requested.includes(item.id))
        .map((item) => ({ value: item.id, label: item.label }));
    }
    const purpose = ({ separate_vocals: 'separation', remove_backing: 'backing',
      remove_reverb: 'reverb', denoise: 'denoise' } as Partial<Record<TtsStepKind, string>>)[step];
    if (purpose) {
      return caps.separation.filter((item) => requested
        ? requested.includes(item.id) : (item.purposes ?? [item.purpose]).includes(purpose))
        .map((item) => ({ value: item.id, label: item.label }));
    }
  }
  return (requested ?? []).map((item) => typeof item === 'string' ? { value: item, label: item } : item);
}

export function ParamField({ spec, step, value, onChange, caps, disabled }: {
  spec: TtsParamSpec;
  step: TtsStepKind;
  value: string;
  onChange: (v: string) => void;
  caps: TtsCapabilities;
  disabled?: boolean;
}) {
  const hint = spec.description ?? undefined;
  if (spec.type === 'boolean') {
    return (
      <div class="field tts-param">
        <Toggle checked={value === 'true'} onChange={(v) => onChange(v ? 'true' : 'false')}
                label={spec.label} hint={hint} disabled={disabled} />
      </div>
    );
  }
  if (spec.type === 'select' || spec.type === 'model') {
    const options = choicesFor(spec, caps, step);
    return (
      <div class="field tts-param">
        <span title={hint}>{spec.label}</span>
        <Select
          ariaLabel={spec.label}
          value={value}
          options={options}
          disabled={disabled}
          placeholder={options.length ? '请选择' : '没有可用选项'}
          onChange={onChange}
        />
      </div>
    );
  }
  if (spec.type === 'number' || spec.type === 'integer') {
    return (
      <label class="field tts-param">
        <span title={hint}>{spec.label}</span>
        <input
          type="number"
          value={value}
          disabled={disabled}
          min={spec.min ?? undefined}
          max={spec.max ?? undefined}
          step={spec.type === 'integer' ? 1 : 'any'}
          onInput={(e) => onChange((e.target as HTMLInputElement).value)}
        />
      </label>
    );
  }
  return (
    <label class="field tts-param">
      <span title={hint}>{spec.label}</span>
      <input
        type="text"
        value={value}
        disabled={disabled}
        onInput={(e) => onChange((e.target as HTMLInputElement).value)}
      />
    </label>
  );
}

/** 动态参数：常用直接铺开，高级收进 details；按步骤分组，没有参数的步骤不占位。 */
export function ParamsEditor({ schema, kinds, values, onChange, caps, disabled }: {
  schema: TtsParamSchema;
  kinds: TtsStepKind[];
  values: Record<string, Record<string, string>>;
  onChange: (kind: TtsStepKind, key: string, value: string) => void;
  caps: TtsCapabilities;
  disabled?: boolean;
}) {
  const [search, setSearch] = useState('');
  const query = search.trim().toLowerCase();
  const groups = kinds
    .map((kind) => ({ kind, specs: schema[kind] ?? [] }))
    .filter((g) => g.specs.length > 0);
  if (groups.length === 0) {
    return <p class="small muted">服务端还没有提供这一步的参数；会使用默认值。</p>;
  }
  return (
    <div class="tts-param-groups">
      {groups.map(({ kind, specs }) => {
        const common = specs.filter((s) => s.level !== 'advanced');
        const row = values[kind] ?? {};
        const selected = row.model ?? specs.find((spec) => spec.key === 'model')?.default;
        const architecture = caps.separation.find((model) => model.id === selected)?.architecture?.toLowerCase();
        const family = architecture === 'mdx-net' ? 'mdx'
          : architecture === 'mdx-c' || architecture === 'mdxc' ? 'mdxc'
          : architecture?.includes('vr') ? 'vr' : architecture;
        const advanced = specs.filter((item) => item.level === 'advanced' && (!item.arch || item.arch === family));
        return (
          <section class="tts-param-group" key={kind}>
            <h5>{STEP_LABEL[kind]}</h5>
            {common.length > 0 && (
              <div class="tts-fields">
                {common.map((spec) => (
                  <ParamField key={spec.key} spec={spec} step={kind} caps={caps} disabled={disabled}
                              value={row[spec.key] ?? specDefault(spec)}
                              onChange={(v) => onChange(kind, spec.key, v)} />
                ))}
              </div>
            )}
            {advanced.length > 0 && (
              <details class="tts-advanced">
                <summary>高级参数（{advanced.length}）</summary>
                <label class="field">
                  <span>搜索高级参数</span>
                  <input value={search} type="search" onInput={(event) => setSearch(event.currentTarget.value)} />
                </label>
                {Array.from(new Set(advanced.map((spec) => spec.group ?? '其他'))).map((group) => {
                  const matches = advanced.filter((spec) => (spec.group ?? '其他') === group &&
                    [spec.key, spec.label, spec.description].some((text) => text?.toLowerCase().includes(query)));
                  if (!matches.length) return null;
                  return <details key={group} open={Boolean(query) || undefined}>
                    <summary>{group}</summary>
                    <div class="tts-fields">
                      {matches.map((spec) => (
                        <div key={spec.key}>
                          <ParamField spec={spec} step={kind} caps={caps} disabled={disabled}
                                      value={row[spec.key] ?? specDefault(spec)}
                                      onChange={(v) => onChange(kind, spec.key, v)} />
                          <small class="muted">{spec.description} 默认 {specDefault(spec) || '空白'}</small>
                          <button type="button" class="text-btn small" disabled={disabled}
                                  onClick={() => onChange(kind, spec.key, specDefault(spec))}>恢复默认</button>
                        </div>
                      ))}
                    </div>
                  </details>;
                })}
              </details>
            )}
          </section>
        );
      })}
    </div>
  );
}

/** 按处理目标进入向导。 */
export function GoalPicker({ goal, onChange, disabled }: {
  goal: TtsGoal;
  onChange: (g: TtsGoal) => void;
  disabled?: boolean;
}) {
  return (
    <div class="tts-goals" role="radiogroup" aria-label="处理目标">
      {GOAL_ORDER.map((g) => {
        const on = goal === g;
        return (
          <button
            type="button"
            role="radio"
            aria-checked={on}
            data-goal={g}
            class={on ? 'tts-goal on' : 'tts-goal'}
            disabled={disabled}
            onClick={() => onChange(g)}
          >
            <span class="tts-goal-name">{GOAL_LABEL[g]}</span>
            <span class="tts-goal-desc">{GOAL_DESC[g]}</span>
          </button>
        );
      })}
    </div>
  );
}

/** 预训练底模清单：Worker 上报什么就列什么；为空时明确说「没有可用底模」。 */
export function PretrainedList({ caps }: { caps: TtsCapabilities }) {
  if (caps.pretrained.length === 0) {
    return (
      <div class="tts-pretrained empty">
        <strong>没有可用的预训练底模</strong>
        <span>工作机没有上报底模清单，训练目标暂时无法提交。</span>
      </div>
    );
  }
  return (
    <ul class="tts-pretrained" aria-label="预训练底模清单">
      {caps.pretrained.map((p) => (
        <li key={p.id}>
          <span class="tts-pretrained-check" aria-hidden="true">✓</span>
          <span class="tts-pretrained-name">{p.label}</span>
          <span class="tts-pretrained-rate">{p.sample_rate} Hz</span>
        </li>
      ))}
    </ul>
  );
}
