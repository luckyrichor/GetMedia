import { PagedTableBody } from '@shared/table-pagination';
/** 训练目标 A 的网页模块：数据质检、检查点对照、底模筛选与训练结果。
 *
 * 这一组只做「展示 + 收集用户选择」，不请求接口、不改导航、不写文件：
 * 数据、试听地址和文件清单都由调用方整理成 typed props 传进来；每个动作只回报一份
 * 最小载荷，由后续接入层决定发哪个接口。清理必须经过二次确认，列表里没写到的文件
 * 一律不动——检查或复制失败时也不删。
 */
import { useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import type { TtsPretrained } from '../api';
import { Select } from '../select';
import { ConfirmDialog, fmtBytes, fmtDuration } from '../ui';

// ---------------- 数据质检（dataset_review） ----------------

export interface DatasetClip {
  id: string;
  name: string;
  /** prepare_dataset 实测的有效时长（秒）；未测量给 null，不按 0 计。 */
  durationSeconds: number | null;
  /** 由哪条已处理素材切出来（级联输入 ID），用于核对来源。 */
  sourceInputId: string;
  /** 实测响度（LUFS）。 */
  loudnessLufs?: number | null;
  /** 鉴权后的试听地址；没有就显示不可试听，组件不自己发请求。 */
  previewUrl?: string | null;
  player?: ComponentChildren;
}

export interface DatasetReviewProps {
  clips: readonly DatasetClip[];
  /** 已勾选排除的片段 ID。 */
  excludedIds: readonly string[];
  /** 只回报「排除哪些片段」；片段文件仍在训练目录，不删除。 */
  onChangeExcluded: (ids: string[]) => void;
  disabled?: boolean;
  title?: string;
}

function secondsOf(clips: readonly DatasetClip[], excluded: ReadonlySet<string>): number {
  let total = 0;
  for (const clip of clips) {
    if (excluded.has(clip.id)) continue;
    if (typeof clip.durationSeconds === 'number' && Number.isFinite(clip.durationSeconds)) {
      total += clip.durationSeconds;
    }
  }
  return total;
}

function lufsText(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(1)} LUFS` : '—';
}

/** 片段清单：试听、勾选排除，并实时算「训练实际用到的时长」。 */
export function DatasetReview({
  clips, excludedIds, onChangeExcluded, disabled, title = '数据质检',
}: DatasetReviewProps) {
  const excluded = new Set(excludedIds);
  const included = clips.filter((clip) => !excluded.has(clip.id));

  function toggle(clip: DatasetClip, on: boolean) {
    const next = new Set(excludedIds);
    if (on) next.add(clip.id);
    else next.delete(clip.id);
    // 按片段原始顺序回报，调用方不用自己再排一次。
    onChangeExcluded(clips.filter((item) => next.has(item.id)).map((item) => item.id));
  }

  return (
    <section class="card" aria-label={title}>
      <div class="tts-section-head">
        <h2>{title}</h2>
        <span class="tts-count">
          {clips.length} 段 · 训练使用 {included.length} 段
        </span>
      </div>
      <p class="small muted">
        排除只影响训练，片段文件仍留在训练目录，不会删除；有效总时长只算未排除的片段。
        <strong> 有效总时长 {fmtDuration(secondsOf(clips, excluded))}</strong>
      </p>

      {clips.length === 0 ? (
        <div class="tts-empty">
          <strong>还没有可质检的片段</strong>
          <span>prepare_dataset 完成后会在这里列出 clip-NNN.wav；质检只排除，不删除。</span>
        </div>
      ) : (
        <div class="table-wrap">
          <table class="tbl">
            <thead>
              <tr>
                <th>片段</th>
                <th>来源</th>
                <th>有效时长</th>
                <th>响度</th>
                <th>试听</th>
                <th>排除</th>
              </tr>
            </thead>
            <PagedTableBody columns={6} label="训练片段分页">
              {clips.map((clip) => {
                const off = excluded.has(clip.id);
                return (
                  <tr key={clip.id}>
                    <td>
                      <span class="tts-file-name" title={clip.name}>{clip.name}</span>
                      {off && <span class="tts-archived">不参与训练</span>}
                    </td>
                    <td class="small muted">{clip.sourceInputId || '—'}</td>
                    <td>
                      {typeof clip.durationSeconds === 'number' && Number.isFinite(clip.durationSeconds)
                        ? fmtDuration(clip.durationSeconds)
                        : '未测量'}
                    </td>
                    <td>{lufsText(clip.loudnessLufs)}</td>
                    <td>
                      {clip.player ?? (clip.previewUrl ? (
                        <audio
                          controls
                          preload="none"
                          src={clip.previewUrl}
                          class="tts-file-audio"
                          aria-label={`试听 ${clip.name}`}
                        />
                      ) : (
                        <span class="small muted">无试听</span>
                      ))}
                    </td>
                    <td>
                      <label class="small">
                        <input
                          type="checkbox"
                          checked={off}
                          disabled={disabled}
                          aria-label={`排除 ${clip.name}`}
                          onChange={(e) => toggle(clip, (e.target as HTMLInputElement).checked)}
                        />
                        {' '}排除
                      </label>
                    </td>
                  </tr>
                );
              })}
            </PagedTableBody>
          </table>
        </div>
      )}
    </section>
  );
}

// ---------------- 检查点对照（checkpoint_compare） ----------------

export type TrainingArtifactGroup = 'g' | 'd' | 'inference' | 'index' | 'preview' | 'other';

export interface TrainingArtifact {
  id: string;
  name: string;
  bytes: number | null;
  /** 用于分组；未知值归入同名分组，不丢文件。 */
  group?: TrainingArtifactGroup | string;
  /** 相对训练目录的路径，只用于展示与审计，组件不拼接也不读写。 */
  path?: string;
  /** 仅登记 Windows 元数据（例如完整状态超过缓存上限），不上传。 */
  metadataOnly?: boolean;
}

export interface TrainingCheckpoint {
  id: string;
  label: string;
  /** 训练轮次，仅用于显示。 */
  epoch?: number | null;
  /** 用同一参考音频、同一参数生成的试听。 */
  previewUrl?: string | null;
  player?: ComponentChildren;
  /** 这个检查点的完整文件清单；确认清理时只按这份清单处理。 */
  files: readonly TrainingArtifact[];
  /** 调用方可直接给合计；不给时组件按 files 求和。 */
  totalBytes?: number | null;
  /** 缺了必需文件（如 G 未生成）时写上，这样的检查点不可选。 */
  missing?: readonly string[];
}

export interface CheckpointReference {
  name: string;
  inputId?: string;
  previewUrl?: string | null;
  player?: ComponentChildren;
}

export interface CheckpointCleanupGroup {
  checkpointId: string;
  label: string;
  files: TrainingArtifact[];
  bytes: number;
}

export interface CheckpointDecision {
  checkpointId: string;
  /** 二次确认里列出的保留文件。 */
  keep: TrainingArtifact[];
  /** 二次确认里列出的清理文件；空数组表示不删任何东西。 */
  remove: TrainingArtifact[];
  keepBytes: number;
  removeBytes: number;
  /** 清理文件按检查点分组，审计时可以写明轮次。 */
  cleanupGroups: CheckpointCleanupGroup[];
}

export interface CheckpointSkip {
  /** 默认登记的最后一个完整检查点；没有完整检查点时为 null。 */
  checkpointId: string | null;
  label: string | null;
  reason: 'skip';
}

export interface CheckpointReviewProps {
  /** 所有试听共用的参考输入。 */
  reference: CheckpointReference;
  checkpoints: readonly TrainingCheckpoint[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  /** 用户二次确认后才调用；不会在选中时自动提交。 */
  onConfirm?: (decision: CheckpointDecision) => void;
  /** 跳过对比：登记最后一个完整检查点，标注未经试听挑选，所有文件保留。 */
  onSkip?: (skip: CheckpointSkip) => void;
  busy?: boolean;
  disabled?: boolean;
  error?: string;
  title?: string;
}

const GROUP_LABEL: Record<TrainingArtifactGroup, string> = {
  g: '生成器 G',
  d: '判别器 D',
  inference: '推理权重',
  index: '索引',
  preview: '试听',
  other: '其他',
};

const GROUP_ORDER: TrainingArtifactGroup[] = ['g', 'd', 'inference', 'index', 'preview', 'other'];

/** 只有检查点本体可以清理；试听与片段始终保留，不进入清理清单。 */
const CLEANABLE_GROUPS = new Set<string>(['g', 'd', 'inference', 'index']);

function groupKey(artifact: TrainingArtifact): string {
  return artifact.group?.trim() || 'other';
}

function groupLabel(group: string): string {
  return GROUP_LABEL[group as TrainingArtifactGroup] ?? group;
}

function bytesOf(items: readonly TrainingArtifact[]): number {
  let total = 0;
  for (const item of items) {
    if (typeof item.bytes === 'number' && Number.isFinite(item.bytes)) total += item.bytes;
  }
  return total;
}

function groupBytes(files: readonly TrainingArtifact[], group: string): number | null {
  const picked = files.filter((file) => groupKey(file) === group);
  return picked.length > 0 ? bytesOf(picked) : null;
}

function checkpointBytes(checkpoint: TrainingCheckpoint): number | null {
  if (typeof checkpoint.totalBytes === 'number' && Number.isFinite(checkpoint.totalBytes)) {
    return checkpoint.totalBytes;
  }
  return checkpoint.files.length > 0 ? bytesOf(checkpoint.files) : null;
}

/** 可试听、可登记的检查点必须有推理权重和索引；files 里缺了就直接标出来。 */
function checkpointMissing(checkpoint: TrainingCheckpoint): string[] {
  const missing = [...(checkpoint.missing ?? [])];
  if (checkpoint.files.length === 0) return missing;
  const groups = new Set(checkpoint.files.map(groupKey));
  if (!groups.has('inference') && !missing.some((item) => item.includes('推理'))) {
    missing.push('推理权重');
  }
  if (!groups.has('index') && !missing.some((item) => item.includes('索引'))) {
    missing.push('索引');
  }
  return missing;
}

function byteText(value: number | null): string {
  return value === null ? '—' : String(value);
}

/** 检查点对照：同一参考音频并排试听，选一个保留，清理清单要二次确认。 */
export function CheckpointReview({
  reference, checkpoints, selectedId, onSelect, onConfirm, onSkip,
  busy, disabled, error, title = '检查点对比',
}: CheckpointReviewProps) {
  const [confirming, setConfirming] = useState(false);
  const target = selectedId ? checkpoints.find((item) => item.id === selectedId) ?? null : null;
  const targetUsable = Boolean(target && checkpointMissing(target).length === 0);
  const lastComplete = [...checkpoints].reverse().find((item) => (
    checkpointMissing(item).length === 0 && item.files.length > 0
  )) ?? null;
  const canAct = !busy && !disabled;

  const keep = target ? [...target.files] : [];
  const protectedIds = new Set(keep.map((item) => item.id));
  const remove: TrainingArtifact[] = [];
  const cleanupGroups: CheckpointCleanupGroup[] = [];
  for (const checkpoint of checkpoints) {
    if (checkpoint.id === target?.id) continue;
    // 试听（以及任何非检查点产物）永远保留；清理只处理 G/D/推理权重/索引。
    const files = checkpoint.files.filter((file) => CLEANABLE_GROUPS.has(groupKey(file)) && !protectedIds.has(file.id));
    if (files.length === 0) continue;
    remove.push(...files);
    cleanupGroups.push({
      checkpointId: checkpoint.id,
      label: checkpoint.label,
      files: [...files],
      bytes: bytesOf(files),
    });
  }
  const keepBytes = bytesOf(keep);
  const removeBytes = bytesOf(remove);

  function confirm() {
    if (!target || !onConfirm) return;
    onConfirm({
      checkpointId: target.id,
      keep: [...keep],
      remove: [...remove],
      keepBytes,
      removeBytes,
      cleanupGroups: cleanupGroups.map((group) => ({ ...group, files: [...group.files] })),
    });
    setConfirming(false);
  }

  return (
    <section class="card" aria-label={title}>
      <div class="tts-section-head">
        <h2>{title}</h2>
        <span class="tts-count">{checkpoints.length} 个检查点</span>
      </div>

      {error && <div class="tts-feedback tts-feedback-bad" role="alert">{error}</div>}

      <figure class="tts-preview">
        <figcaption>
          <span>参考音频 · {reference.name}</span>
          <span>{reference.inputId ? `片段 ${reference.inputId}` : '同一参考输入'}</span>
        </figcaption>
        {reference.player ?? (reference.previewUrl ? (
          <audio
            controls
            preload="none"
            src={reference.previewUrl}
            aria-label={`试听参考音频 ${reference.name}`}
          />
        ) : (
          <p class="small muted">参考音频还没有可用的试听地址。</p>
        ))}
      </figure>

      <p class="small muted">
        所有试听使用同一参考音频、同一参数，按检查点并排列出；试听不消费缓存。
      </p>

      {checkpoints.length === 0 ? (
        <div class="tts-empty">
          <strong>还没有检查点</strong>
          <span>checkpoint_compare 生成试听后，这里会按轮次列出完整状态与文件大小。</span>
        </div>
      ) : (
        <div class="table-wrap">
          <table class="tbl">
            <thead>
              <tr>
                <th>选择</th>
                <th>检查点</th>
                <th>试听</th>
                <th>G</th>
                <th>D</th>
                <th>推理权重</th>
                <th>索引</th>
                <th>大小</th>
                <th>字节</th>
              </tr>
            </thead>
            <PagedTableBody columns={9} label="检查点分页">
              {checkpoints.map((checkpoint) => {
                const total = checkpointBytes(checkpoint);
                const missing = checkpointMissing(checkpoint);
                const unusable = missing.length > 0;
                return (
                  <tr key={checkpoint.id}>
                    <td>
                      <input
                        type="radio"
                        name="tts-checkpoint-review"
                        checked={checkpoint.id === selectedId}
                        disabled={!canAct || unusable}
                        aria-label={`选择检查点 ${checkpoint.label}`}
                        onChange={() => onSelect(checkpoint.id)}
                      />
                    </td>
                    <td>
                      <strong>{checkpoint.label}</strong>
                      {typeof checkpoint.epoch === 'number' && (
                        <span class="small muted"> · 第 {checkpoint.epoch} 轮</span>
                      )}
                      {unusable && <span class="tts-archived">缺 {missing.join(' / ')}</span>}
                    </td>
                    <td>
                      {checkpoint.player ?? (checkpoint.previewUrl ? (
                        <audio
                          controls
                          preload="none"
                          src={checkpoint.previewUrl}
                          class="tts-file-audio"
                          aria-label={`试听 ${checkpoint.label}`}
                        />
                      ) : (
                        <span class="small muted">无试听</span>
                      ))}
                    </td>
                    <td>{fmtBytes(groupBytes(checkpoint.files, 'g'))}</td>
                    <td>{fmtBytes(groupBytes(checkpoint.files, 'd'))}</td>
                    <td>{fmtBytes(groupBytes(checkpoint.files, 'inference'))}</td>
                    <td>{fmtBytes(groupBytes(checkpoint.files, 'index'))}</td>
                    <td>{fmtBytes(total)}</td>
                    <td class="small muted">{byteText(total)}</td>
                  </tr>
                );
              })}
            </PagedTableBody>
          </table>
        </div>
      )}

      {target && targetUsable ? (
        <p class="small muted">
          已选择「{target.label}」。确认后会保留它的完整状态、索引与试听，并清理下面列出的其余文件。
        </p>
      ) : (
        <div class="tts-context">
          <strong>没有选择检查点就是跳过对比。</strong>{' '}
          {lastComplete ? `登记「${lastComplete.label}」（最后一个完整检查点）` : '登记最后一个完整检查点'}，
          标注「未经试听挑选」；所有文件保留，不删任何文件。
        </div>
      )}

      <p class="small muted">
        任何检查或复制失败都不会删除文件；清理只处理二次确认里的精确清单，未列出的文件不动。
      </p>

      <div class="tts-wizard-foot">
        <span class="tts-muted">
          {keep.length > 0 ? `保留 ${keep.length} 个文件 · ${fmtBytes(keepBytes)}` : '尚未选择要保留的检查点'}
        </span>
        <div class="tts-wizard-acts">
          <button
            type="button"
            class="btn tts-secondary"
            disabled={!canAct || !onSkip}
            onClick={() => onSkip?.({
              checkpointId: lastComplete?.id ?? null,
              label: lastComplete?.label ?? null,
              reason: 'skip',
            })}
          >
            跳过对比（保留全部文件）
          </button>
          <button
            type="button"
            class="btn tts-primary"
            disabled={!canAct || !targetUsable || !onConfirm}
            onClick={() => setConfirming(true)}
          >
            保留并清理…
          </button>
        </div>
      </div>

      {confirming && target && (
        <ConfirmDialog
          title="确认保留并清理检查点"
          confirmText="确认保留并清理"
          danger
          busy={busy}
          onCancel={() => setConfirming(false)}
          onConfirm={confirm}
        >
          <p>
            保留「{target.label}」的完整训练状态、推理权重与索引。所有试听都保留。
            Worker 会先复制登记并实际加载验证，然后清理清单内的检查点。
          </p>
          <p class="tts-feedback tts-feedback-bad">
            此操作无法恢复。删除后将不能再对比或改选。如以后继续训练，只能从所选检查点接着训练。
          </p>

          <h4>保留清单（{keep.length} 个 · {fmtBytes(keepBytes)}）</h4>
          {keep.length > 0 ? (
            <ul class="small">
              {keep.map((file) => (
                <li key={file.id}>
                  {file.name}（{fmtBytes(file.bytes)}，{file.bytes?.toLocaleString() ?? "未知"} 字节）
                </li>
              ))}
            </ul>
          ) : (
            <p class="small muted">没有上报保留文件清单。</p>
          )}

          <h4>清理清单（{remove.length} 个 · {fmtBytes(removeBytes)}）</h4>
          {cleanupGroups.length > 0 ? (
            <div class="tts-param-groups">
              {cleanupGroups.map((group) => (
                <div class="tts-param-group" key={group.checkpointId}>
                  <strong>{group.label}（{group.files.length} 个 · {fmtBytes(group.bytes)}）</strong>
                  <ul class="small">
                    {group.files.map((file) => (
                      <li key={file.id}>
                        {file.name}（{fmtBytes(file.bytes)}，{file.bytes?.toLocaleString() ?? "未知"} 字节）
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          ) : (
            <p class="small muted">没有待清理文件；确认后只保留当前检查点。</p>
          )}
          <p class="small muted">
            清理按这份清单逐项执行，未列出的文件不会被删除；试听与片段始终保留，不进入清理清单。
            审计记录会写入轮次、文件、字节、身份和时间。
          </p>
        </ConfirmDialog>
      )}
    </section>
  );
}

// ---------------- 预训练底模（rate / architecture 筛选） ----------------

export interface TrainingPretrainedValue {
  sampleRate: number | null;
  architecture: string | null;
  /** 底模 ID；'none' = 从零训练，'' = 还没选。 */
  pretrainedId: string;
}

export interface TrainingPretrainedFieldProps {
  /** Worker 上报的底模清单（含 sample_rate / architecture / G / D 状态）。 */
  pretrained: readonly TtsPretrained[];
  value: TrainingPretrainedValue;
  onChange: (value: TrainingPretrainedValue) => void;
  disabled?: boolean;
  /** 是否显示「从零训练」；默认显示。 */
  allowFromScratch?: boolean;
}

function architectureOf(item: TtsPretrained): string {
  return item.architecture?.trim() || '';
}

function missingParts(item: TtsPretrained): string[] {
  const parts: string[] = [];
  if (item.g_present === false) parts.push('G');
  if (item.d_present === false) parts.push('D');
  if (item.available === false) parts.push('目录不可用');
  return parts;
}

function isComplete(item: TtsPretrained): boolean {
  return missingParts(item).length === 0;
}

/** 底模选择：先按 Worker 上报的采样率与架构筛选，只列 G/D 完整的配对。 */
export function TrainingPretrainedField({
  pretrained, value, onChange, disabled, allowFromScratch = true,
}: TrainingPretrainedFieldProps) {
  const rates = Array.from(new Set(pretrained.map((item) => item.sample_rate)))
    .filter((rate) => Number.isFinite(rate));
  if (typeof value.sampleRate === 'number' && Number.isFinite(value.sampleRate)
    && !rates.includes(value.sampleRate)) {
    rates.push(value.sampleRate);
  }
  rates.sort((a, b) => a - b);

  const architectures = Array.from(new Set(pretrained.map(architectureOf)))
    .filter((architecture) => architecture !== '');
  if (value.architecture && !architectures.includes(value.architecture)) {
    architectures.push(value.architecture);
  }
  architectures.sort((a, b) => a.localeCompare(b));

  const matching = pretrained.filter((item) => {
    if (typeof value.sampleRate === 'number' && item.sample_rate !== value.sampleRate) return false;
    if (value.architecture && architectureOf(item) !== value.architecture) return false;
    return true;
  });
  const available = matching.filter(isComplete);
  const incomplete = matching.filter((item) => !isComplete(item));
  const selected = pretrained.find((item) => item.id === value.pretrainedId) ?? null;
  const selectedMissing = selected ? missingParts(selected) : [];
  const selectedOutsideFilter = Boolean(
    selected && !matching.some((item) => item.id === selected.id),
  );

  const options = available.map((item) => ({
    value: item.id,
    label: item.label,
  }));
  if (allowFromScratch) {
    options.push({ value: 'none', label: '从零训练（不使用底模）' });
  }

  function emit(patch: Partial<TrainingPretrainedValue>) {
    onChange({ ...value, ...patch });
  }

  function changeRate(next: string) {
    const rate = Number(next);
    const sampleRate = Number.isFinite(rate) ? rate : null;
    const stillFits = value.pretrainedId === 'none' || matching.some((item) => (
      item.id === value.pretrainedId && (sampleRate === null || item.sample_rate === sampleRate)
    ));
    emit({ sampleRate, pretrainedId: stillFits ? value.pretrainedId : '' });
  }

  function changeArchitecture(next: string) {
    const architecture = next || null;
    const stillFits = value.pretrainedId === 'none' || matching.some((item) => (
      item.id === value.pretrainedId
      && (!architecture || architectureOf(item) === architecture)
    ));
    emit({ architecture, pretrainedId: stillFits ? value.pretrainedId : '' });
  }

  return (
    <section class="card" aria-label="预训练底模">
      <div class="tts-section-head">
        <h2>预训练底模</h2>
        <span class="tts-count">只列当前采样率与架构下 G/D 完整的配对</span>
      </div>

      <div class="tts-fields">
        <div class="field">
          <span>采样率</span>
          <Select
            ariaLabel="采样率"
            value={value.sampleRate === null ? '' : String(value.sampleRate)}
            options={rates.map((rate) => ({ value: String(rate), label: `${rate} Hz` }))}
            placeholder={rates.length > 0 ? '选择采样率' : 'Worker 未上报采样率'}
            disabled={disabled || rates.length === 0}
            onChange={changeRate}
          />
        </div>
        <div class="field">
          <span>架构</span>
          <Select
            ariaLabel="架构"
            value={value.architecture ?? ''}
            options={architectures.map((architecture) => ({
              value: architecture,
              label: architecture,
            }))}
            placeholder={architectures.length > 0 ? '选择架构' : 'Worker 未上报架构'}
            disabled={disabled || architectures.length === 0}
            onChange={changeArchitecture}
          />
        </div>
        <div class="field">
          <span>底模</span>
          <Select
            ariaLabel="预训练底模"
            value={value.pretrainedId}
            options={options}
            placeholder={available.length > 0 ? '选择底模或从零训练' : '没有完整配对，只能从零训练'}
            disabled={disabled || options.length === 0}
            onChange={(pretrainedId) => emit({ pretrainedId })}
          />
        </div>
      </div>

      {selectedMissing.length > 0 || selectedOutsideFilter ? (
        <div class="tts-context small" role="alert">
          <strong>当前选择的底模不可用于这组采样率与架构。</strong>{' '}
          {selectedOutsideFilter ? '它已被筛选条件排除。' : `缺少 ${selectedMissing.join(' / ')}。`}
          请重新选择，或改成从零训练。
        </div>
      ) : null}

      {incomplete.length > 0 && (
        <div class="tts-context small" role="alert">
          <strong>这些底模缺少 G 或 D，不会出现在可选列表里，也不会自动联网下载：</strong>
          <ul class="tts-pretrained" aria-label="缺少文件的底模">
            {incomplete.map((item) => {
              const parts = missingParts(item);
              const directory = item.directory?.trim() || '目录未上报';
              const gName = item.files?.g?.trim() || 'G 文件名未上报';
              const dName = item.files?.d?.trim() || 'D 文件名未上报';
              return (
                <li key={item.id}>
                  <span class="tts-pretrained-name" title={`${item.label}：缺 ${parts.join(' / ')}；${directory}`}>
                    {item.label} · 缺 {parts.join(' / ')} · {directory}
                  </span>
                  <span class="tts-pretrained-rate">G {gName} · D {dName}</span>
                </li>
              );
            })}
          </ul>
          <p class="small muted">
            请把缺失文件放回上述目录后刷新；只有「从零训练」不需要底模。
          </p>
        </div>
      )}

      {matching.length === 0 && (
        <div class="tts-empty">
          <strong>这组采样率与架构没有上报底模</strong>
          <span>可以改成从零训练，或换一个 Worker 已上报的采样率与架构。</span>
        </div>
      )}

      {available.length === 0 && matching.length > 0 && (
        <p class="small muted">
          这组条件下没有 G/D 完整的底模；只能从零训练，或补齐上面的文件。
        </p>
      )}
    </section>
  );
}

// ---------------- 训练结果（分组 + 总盘占） ----------------

const DEFAULT_STAGING_LIMIT = 100 * 1024 ** 2;

export interface TrainingResultsCardProps {
  artifacts: readonly TrainingArtifact[];
  title?: string;
  /** 服务端单文件缓存上限；默认 100 MiB（与现有缓存规则一致）。 */
  stagingLimitBytes?: number | null;
  /** Windows 报告的训练目录所在磁盘剩余；不传就不显示。 */
  diskFreeBytes?: number | null;
  diskUsedBytes?: number | null;
}

/** 训练结果卡：按 G / D / 推理权重 / 索引 / 试听分组，给出分组小计与总占用。 */
export function TrainingResultsCard({
  artifacts, title = '训练结果', stagingLimitBytes, diskFreeBytes, diskUsedBytes,
}: TrainingResultsCardProps) {
  const limit = typeof stagingLimitBytes === 'number' && Number.isFinite(stagingLimitBytes)
    ? stagingLimitBytes
    : DEFAULT_STAGING_LIMIT;

  const groups = new Map<string, TrainingArtifact[]>();
  for (const artifact of artifacts) {
    const key = groupKey(artifact);
    const list = groups.get(key);
    if (list) list.push(artifact);
    else groups.set(key, [artifact]);
  }
  const ordered = [
    ...GROUP_ORDER.filter((group) => groups.has(group)),
    ...[...groups.keys()].filter((group) => !GROUP_ORDER.includes(group as TrainingArtifactGroup)),
  ];
  const total = bytesOf(artifacts);
  const oversized = artifacts.filter((artifact) => (
    typeof artifact.bytes === 'number' && artifact.bytes > limit
  ));

  return (
    <section class="card" aria-label={title}>
      <div class="tts-section-head">
        <h2>{title}</h2>
        <span class="tts-count">共 {artifacts.length} 个文件 · 产物 {fmtBytes(total)}</span>
      </div>

      {diskUsedBytes !== undefined &&
        <p class="small muted">训练作业总占用 {diskUsedBytes === null ? '未知' : `${fmtBytes(diskUsedBytes)}（${diskUsedBytes.toLocaleString()} 字节）`}</p>}
      {artifacts.length === 0 ? (
        <div class="tts-empty">
          <strong>还没有训练结果</strong>
          <span>训练完成后按 G、D、推理权重、索引与试听分组列出，并给出总盘占。</span>
        </div>
      ) : (
        <>
          <ul class="tts-pretrained" aria-label="训练结果分组小计">
            {ordered.map((group) => {
              const items = groups.get(group) ?? [];
              return (
                <li key={group}>
                  <span class="tts-pretrained-check" aria-hidden="true">✓</span>
                  <span class="tts-pretrained-name">{groupLabel(group)}</span>
                  <span class="tts-pretrained-rate">
                    {items.length} 个 · {fmtBytes(bytesOf(items))}
                  </span>
                </li>
              );
            })}
          </ul>

          <div class="table-wrap">
            <table class="tbl">
              <thead>
                <tr>
                  <th>分组</th>
                  <th>文件</th>
                  <th>大小</th>
                  <th>存放</th>
                </tr>
              </thead>
              <PagedTableBody columns={4} label="训练产物分页">
                {artifacts.map((artifact) => {
                  const over = typeof artifact.bytes === 'number'
                    && artifact.bytes > limit
                    && !artifact.metadataOnly;
                  return (
                    <tr key={artifact.id}>
                      <td>{groupLabel(groupKey(artifact))}</td>
                      <td>
                        <span class="tts-file-name" title={artifact.path ?? artifact.name}>
                          {artifact.name}
                        </span>
                      </td>
                      <td>{fmtBytes(artifact.bytes)}</td>
                      <td class="small muted">
                        {artifact.metadataOnly
                          ? '仅登记元数据'
                          : over
                            ? '超过缓存上限'
                            : '上传 / 缓存'}
                      </td>
                    </tr>
                  );
                })}
              </PagedTableBody>
            </table>
          </div>
        </>
      )}

      <p class="small muted">
        总盘占 {fmtBytes(total)}
        {typeof diskFreeBytes === 'number' && Number.isFinite(diskFreeBytes)
          ? ` · 磁盘剩余 ${fmtBytes(diskFreeBytes)}`
          : ''}
      </p>

      {oversized.length > 0 && (
        <div class="tts-context small" role="alert">
          <strong>有 {oversized.length} 个文件超过服务端单文件缓存上限（{fmtBytes(limit)}）。</strong>{' '}
          这些文件不能上传，应只登记工作机元数据；服务端不会因此判训练失败，也不能绕开上传或缓存限额。
        </div>
      )}
    </section>
  );
}
