import type { ComponentChildren } from 'preact';
import type { TtsCapabilities, TtsModelFile } from '../api';
import { fmtBytes } from '../ui';

const PURPOSE: Record<string, string> = {
  separation: '提人声', backing: '去和声', reverb: '去混响', denoise: '降噪',
  instrumental: '提伴奏', multi_stem: '多轨分离',
};

function purposeText(model: TtsCapabilities['separation'][number]): string {
  const purposes = model.purposes?.length ? model.purposes : [model.purpose ?? ''];
  return purposes
    .filter(Boolean)
    .map((purpose) => PURPOSE[purpose] ?? purpose)
    .join(' / ') || '用途未知';
}

function sizeText(bytes: number | null | undefined): string {
  return bytes == null ? '未上报' : fmtBytes(bytes);
}

/** 大小放列里，文件名与精确字节放悬停提示；不再额外挂一层折叠清单。 */
function sizeTitle(bytes: number | null | undefined, files?: TtsModelFile[]): string {
  const parts: string[] = [];
  if (bytes == null) parts.push('未上报大小');
  else parts.push(`${fmtBytes(bytes)}（${bytes.toLocaleString()} 字节）`);
  for (const file of files ?? []) {
    parts.push(`${file.name}：${file.bytes == null ? '未知' : `${fmtBytes(file.bytes)}（${file.bytes.toLocaleString()} 字节）`}`);
  }
  return parts.join('\n');
}

interface Cell {
  value: ComponentChildren;
  title?: string;
  mono?: boolean;
}

function ModelTable({ label, head, rows }: {
  label: string;
  head: string[];
  rows: { key: string; cells: Cell[]; muted?: boolean }[];
}) {
  return (
    <div class="tts-model-table" role="table" aria-label={label} data-cols={head.length}>
      <div class="tts-model-row tts-model-head" role="row">
        {head.map((text) => <div role="columnheader" key={text}>{text}</div>)}
      </div>
      {rows.map((row) => (
        <div class={`tts-model-row${row.muted ? ' is-muted' : ''}`} role="row" key={row.key}>
          {row.cells.map((cell, i) => (
            <div
              role="cell"
              key={`${row.key}-${i}`}
              data-label={head[i]}
              class={cell.mono ? 'tts-model-mono' : undefined}
              title={cell.title}
            >
              {cell.value}
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function gdText(model: TtsCapabilities['pretrained'][number]): string {
  if (model.g_present == null || model.d_present == null) return '未上报';
  if (model.g_present && model.d_present) return '完整';
  if (model.g_present) return '缺 D';
  if (model.d_present) return '缺 G';
  return '缺 G/D';
}

export function TtsModelPanel({ caps }: { caps: TtsCapabilities }) {
  const diskLow = caps.disk_free_bytes != null && caps.min_free_bytes != null
    && caps.disk_free_bytes < caps.min_free_bytes;

  return (
    <section class="tts-models-panel" id="tts-models-panel" aria-label="能力与模型库">
      <div class="tts-model-summary">
        <div><span>输出格式：</span><strong>{caps.formats.length ? caps.formats.join('、') : '未上报'}</strong></div>
        <div><span>模型库总大小：</span><strong>{sizeText(caps.model_library_bytes)}</strong></div>
        <div><span>工作机磁盘剩余：</span><strong>{sizeText(caps.disk_free_bytes)}</strong></div>
      </div>

      {diskLow && (
        <p class="tts-feedback tts-feedback-bad" role="status">
          工作机磁盘空间低于 {fmtBytes(caps.min_free_bytes)}，新训练可能无法保存检查点。
        </p>
      )}

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>分离模型</h4>
          <span>{caps.separation.length} 个</span>
        </div>
        {caps.separation.length === 0 ? (
          <p class="tts-empty-line">工作机尚未上报分离模型。</p>
        ) : (
          <ModelTable
            label="分离模型"
            head={['用途', '原始名', '架构', '大小', '速度']}
            rows={caps.separation.map((model) => ({
              key: model.id,
              cells: [
                { value: purposeText(model) },
                { value: model.label, mono: true, title: `${model.label}\n${model.id}` },
                { value: model.architecture ?? '未上报' },
                { value: sizeText(model.size_bytes), title: sizeTitle(model.size_bytes, model.files) },
                { value: model.usage_hint ?? '暂无速度参考' },
              ],
            }))}
          />
        )}
      </div>

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>声音模型</h4>
          <span>{caps.voice.length} 个</span>
        </div>
        {caps.voice.length === 0 ? (
          <p class="tts-empty-line">工作机尚未上报声音模型。</p>
        ) : (
          <ModelTable
            label="声音模型"
            head={['名称', '推理', '训练', '总量']}
            rows={caps.voice.map((model) => ({
              key: model.id,
              cells: [
                {
                  value: (
                    <>
                      {model.label}
                      {model.reviewed === false && <span class="tts-tag">未经试听挑选</span>}
                    </>
                  ),
                  title: `${model.label}\n${model.id}`,
                },
                { value: sizeText(model.inference_bytes), title: sizeTitle(model.inference_bytes, model.files?.filter((f) => f.role !== 'training')) },
                {
                  value: model.training_bytes === 0 ? '无' : sizeText(model.training_bytes),
                  title: sizeTitle(model.training_bytes, model.files?.filter((f) => f.role === 'training')),
                },
                { value: sizeText(model.total_bytes), title: sizeTitle(model.total_bytes, model.files) },
              ],
            }))}
          />
        )}
      </div>

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>预训练底模</h4>
          <span>{caps.pretrained.length} 个</span>
        </div>
        {caps.pretrained.length === 0 ? (
          <p class="tts-empty-line">工作机尚未上报底模清单。</p>
        ) : (
          <ModelTable
            label="预训练底模"
            head={['名称', '架构', '采样率', 'f0', 'G/D']}
            rows={caps.pretrained.map((model) => {
              const unsupported = model.compatible === false;
              return {
                key: model.id,
                muted: unsupported,
                cells: [
                  {
                    value: (
                      <>
                        {model.label}
                        {unsupported && <span class="tts-tag">暂不支持</span>}
                      </>
                    ),
                    title: unsupported ? '当前训练流程暂不支持这个底模' : undefined,
                  },
                  { value: model.architecture ?? '未上报' },
                  { value: model.sample_rate ? `${model.sample_rate / 1000} kHz` : '未上报' },
                  {
                    value: model.f0 == null ? '未上报' : model.f0 ? '带 f0' : '不带 f0',
                    title: model.f0 == null ? '工作机没有上报 f0 状态' : undefined,
                  },
                  {
                    value: gdText(model),
                    title: model.g_present == null || model.d_present == null ? '工作机没有上报 G/D 完整性' : undefined,
                  },
                ],
              };
            })}
          />
        )}
      </div>
    </section>
  );
}

/** 旧导出名保留给测试与其它页面引用；面板现在由 TtsPage 控制展开。 */
export const TtsModels = TtsModelPanel;
