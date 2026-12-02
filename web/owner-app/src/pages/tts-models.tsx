import { useEffect, useState } from 'preact/hooks';
import type { ComponentChildren } from 'preact';
import { messageFor } from '@shared/errors';
import {
  ownerApi,
  type TtsCapabilities,
  type TtsDownloadItem,
  type TtsDownloads,
  type TtsModelFile,
  type TtsSeparation,
} from '../api';
import { fmtBytes, Pager } from '../ui';
import separationCatalog from './tts-separation-catalog.json';
import pretrainedCatalog from './tts-pretrained-catalog.json';

const PURPOSE: Record<string, string> = {
  separation: '提人声', backing: '去和声', reverb: '去混响', denoise: '降噪',
  instrumental: '提伴奏', multi_stem: '多轨分离',
};

const PAGE_SIZES = [5, 10, 20] as const;

function purposeText(model: TtsSeparation): string {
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
  controls?: boolean;
}

function ModelTable({ label, head, rows, startIndex = 0 }: {
  label: string;
  head: string[];
  rows: { key: string; cells: Cell[]; muted?: boolean }[];
  startIndex?: number;
}) {
  // 序号由表格统一加：调用方只维护业务列，页码偏移在 PagedModelTable 里算。
  const columns = ['序号', ...head];
  return (
    <div class="tts-model-table" role="table" aria-label={label} data-cols={columns.length}>
      <div class="tts-model-row tts-model-head" role="row">
        {columns.map((text) => <div role="columnheader" key={text}>{text}</div>)}
      </div>
      {rows.map((row, rowIndex) => (
        <div class={`tts-model-row${row.muted ? ' is-muted' : ''}`} role="row" key={row.key}>
          <div role="cell" data-label="序号" class="tts-model-num">
            {startIndex + rowIndex + 1}
          </div>
          {row.cells.map((cell, i) => (
            <div
              role="cell"
              key={`${row.key}-${i}`}
              data-label={head[i]}
              class={cell.mono ? 'tts-model-mono' : undefined}
              title={cell.title}
              data-full={cell.title || undefined}
              tabIndex={cell.title ? 0 : undefined}
            >
              <span class={cell.controls ? undefined : 'tts-model-clamp'}>{cell.value}</span>
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

/** 分离 / 声音 / 预训练三组共用批量提取那套 Pager：每页 5 / 10 / 20，默认 10。
 *
 *  页码只跟当前行的数量与页大小走；3 秒轮询拿到同样的模型清单时页码不动，
 *  模型数量变少时把页码夹回有效范围，不会停在一个空页。行高固定，同一页大小下
 *  5/10/20 条的表体高度只由行数决定，不会因名字长短抖动。
 */
function PagedModelTable({ label, head, rows, empty }: {
  label: string;
  head: string[];
  rows: { key: string; cells: Cell[]; muted?: boolean }[];
  empty: string;
}) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const safePage = Math.min(page, pages);

  useEffect(() => {
    setPage((current) => Math.min(current, pages));
  }, [pages]);

  if (rows.length === 0) return <p class="tts-empty-line">{empty}</p>;
  const startIndex = (safePage - 1) * pageSize;
  const visible = rows.slice(startIndex, startIndex + pageSize);
  return (
    <>
      <ModelTable label={label} head={head} rows={visible} startIndex={startIndex} />
      {rows.length > PAGE_SIZES[0] && (
        <div class="tts-model-pager">
          <Pager
            page={safePage}
            pages={pages}
            total={rows.length}
            unit="个"
            label={`${label}分页`}
            pageSize={pageSize}
            sizeOptions={PAGE_SIZES}
            onPage={setPage}
            onPageSize={(size) => {
              setPageSize(size);
              setPage(1);
            }}
          />
        </div>
      )}
    </>
  );
}

export interface SeparationCatalogEntry {
  file: string;
  label: string;
  architecture: string;
}

export interface SeparationRow {
  key: string;
  installed: boolean;
  label: string;
  file: string;
  architecture: string;
  model?: TtsSeparation;
}

function catalogEntries(raw: unknown): SeparationCatalogEntry[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((item) => {
    if (!item || typeof item !== 'object') return [];
    const record = item as Record<string, unknown>;
    const file = typeof record.file === 'string' ? record.file.trim() : '';
    const label = typeof record.label === 'string' ? record.label.trim() : '';
    const architecture = typeof record.architecture === 'string' ? record.architecture.trim() : '';
    return file && label ? [{ file, label, architecture }] : [];
  });
}

const CATALOG = catalogEntries(separationCatalog);

/** 已安装模型来自 caps（提交选项也只认它）；目录只用来展示「未下载」项。 */
export function mergeSeparation(
  installed: readonly TtsSeparation[],
  catalog: readonly SeparationCatalogEntry[] = CATALOG,
): SeparationRow[] {
  const known = new Set<string>();
  const rows: SeparationRow[] = [];
  for (const model of installed) {
    const files = (model.files ?? []).map((file) => file.name);
    for (const name of [...files, model.label, model.id]) {
      if (name) known.add(name.toLocaleLowerCase());
    }
    rows.push({
      key: `installed:${model.id}`,
      installed: true,
      label: model.label,
      file: files[0] ?? model.label,
      architecture: model.architecture?.trim() || '未上报',
      model,
    });
  }
  const seenFiles = new Set<string>();
  for (const entry of catalog) {
    const file = entry.file.toLocaleLowerCase();
    const label = entry.label.toLocaleLowerCase();
    if (known.has(file) || known.has(label) || seenFiles.has(file)) continue;
    seenFiles.add(file);
    rows.push({
      key: `catalog:${file}`,
      installed: false,
      label: entry.label,
      file: entry.file,
      architecture: entry.architecture || '未上报',
    });
  }
  // 已下载优先；同组内保持 caps / 目录原有顺序（sort 是稳定的）。
  return rows.sort((a, b) => Number(b.installed) - Number(a.installed));
}

function gdText(model: TtsCapabilities['pretrained'][number]): string {
  if (model.g_present == null || model.d_present == null) return '未上报';
  if (model.g_present && model.d_present) return '完整';
  if (model.g_present) return '缺 D';
  if (model.d_present) return '缺 G';
  return '缺 G/D';
}

/** 缺什么、缺的文件名都写出来；不把缺失当成「未上报」糊过去。 */
function missingText(model: TtsCapabilities['pretrained'][number]): string {
  const parts: string[] = [];
  if (model.g_present === false) parts.push(`G ${model.files?.g?.trim() || '文件名未上报'}`);
  if (model.d_present === false) parts.push(`D ${model.files?.d?.trim() || '文件名未上报'}`);
  return parts.length ? `缺 ${parts.join(' · ')}` : '';
}

const DOWNLOAD_ACTIVE = new Set(['queued', 'downloading', 'validating']);

function showErr(error: unknown): string {
  if (error instanceof Error && error.message) return error.message;
  return messageFor(error);
}

/** 百分比只在真的拿到服务器总字节时才算；未知就是未知，不做假进度。 */
function downloadPercent(item: TtsDownloadItem): number | null {
  if (!item.total_bytes || item.total_bytes <= 0) return null;
  return Math.max(0, Math.min(100, Math.floor((item.downloaded_bytes / item.total_bytes) * 100)));
}

function DownloadProgress({ item }: { item: TtsDownloadItem }) {
  const pct = downloadPercent(item);
  if (item.status === 'queued') {
    return <span class="tts-dl tts-dl-queued">排队中</span>;
  }
  if (item.status === 'downloading') {
    return (
      <span class="tts-dl tts-dl-downloading">
        <span>
          下载中 {fmtBytes(item.downloaded_bytes)}
          {item.total_bytes ? ` / ${fmtBytes(item.total_bytes)}` : ''}
          {pct != null ? ` · ${pct}%` : ''}
        </span>
        {pct != null
          ? <progress class="tts-dl-bar" aria-label={`${item.label}下载进度`} value={pct} max={100} />
          : <progress class="tts-dl-bar" aria-label={`${item.label}下载进度`} />}
      </span>
    );
  }
  if (item.status === 'validating') {
    return (
      <span class="tts-dl tts-dl-validating">
        <span>校验中…</span>
        <progress class="tts-dl-bar" aria-label={`${item.label}校验进度`} />
      </span>
    );
  }
  if (item.status === 'done') {
    return <span class="tts-dl tts-dl-done">已完成 · {fmtBytes(item.downloaded_bytes)}</span>;
  }
  return <span class="tts-dl tts-dl-error">失败：{item.error || '下载失败'}</span>;
}

export function TtsModelPanel({ caps }: { caps: TtsCapabilities }) {
  const supported = caps.model_downloads === true;
  const [downloads, setDownloads] = useState<TtsDownloads | null>(null);
  const [downloadError, setDownloadError] = useState('');
  const [starting, setStarting] = useState<string | null>(null);

  // 只有工作机明确上报支持时才访问下载接口：旧工作机不会产生额外请求。
  useEffect(() => {
    if (!supported) {
      setDownloads(null);
      setDownloadError('');
      return;
    }
    let alive = true;
    let timer: number | null = null;
    async function pull() {
      try {
        const data = await ownerApi.ttsDownloads();
        if (!alive) return;
        setDownloads(data);
        setDownloadError('');
        const active = data.items.some((item) => DOWNLOAD_ACTIVE.has(item.status));
        timer = window.setTimeout(pull, active ? 1500 : 5000);
      } catch (error) {
        if (!alive) return;
        setDownloadError(showErr(error));
        timer = window.setTimeout(pull, 5000);
      }
    }
    void pull();
    return () => {
      alive = false;
      if (timer !== null) window.clearTimeout(timer);
    };
  }, [supported]);

  async function startDownload(kind: 'separation' | 'pretrained', key: string) {
    setStarting(key);
    setDownloadError('');
    try {
      const item = await ownerApi.ttsCreateDownload(kind, key);
      setDownloads((prev) => prev
        ? { ...prev, items: [item, ...prev.items.filter((row) => row.id !== item.id)] }
        : prev);
    } catch (error) {
      setDownloadError(showErr(error));
    } finally {
      setStarting(null);
    }
  }

  const catalog = new Map((downloads?.catalog ?? []).map((entry) => [entry.key, entry]));
  const items = new Map((downloads?.items ?? []).map((item) => [item.catalog_key, item]));
  const activeDownloads = (downloads?.items ?? []).filter((item) => DOWNLOAD_ACTIVE.has(item.status)).length;

  function downloadCell(kind: 'separation' | 'pretrained', key: string): Cell {
    const item = items.get(key);
    if (item) {
      return {
        controls: true,
        value: (
          <span class="tts-dl-cell">
            <DownloadProgress item={item} />
            {item.status === 'error' && (
              <button type="button" class="btn btn-ghost small" disabled={starting === key}
                      onClick={() => void startDownload(kind, key)}>
                {starting === key ? '提交中…' : '重试'}
              </button>
            )}
          </span>
        ),
      };
    }
    if (!supported) return { value: '工作机不支持下载' };
    const entry = catalog.get(key);
    if (!entry) return { value: '无下载源', title: '固定下载目录里没有这一项' };
    if (!entry.supported) return { value: '暂不支持', title: entry.reason || '当前流程暂不支持该模型' };
    return {
      controls: true,
      value: (
        <button type="button" class="btn btn-ghost small tts-dl-start" disabled={starting === key}
                onClick={() => void startDownload(kind, key)}>
          {starting === key ? '提交中…' : '下载'}
        </button>
      ),
    };
  }

  const diskLow = caps.disk_free_bytes != null && caps.min_free_bytes != null
    && caps.disk_free_bytes < caps.min_free_bytes;
  const separation = mergeSeparation(caps.separation ?? []);
  const installedSeparation = separation.filter((row) => row.installed).length;
  const knownPretrained = new Set(caps.pretrained.map((model) =>
    `${model.label.trim().toLowerCase()}:${model.sample_rate}`));
  const listedPretrained = pretrainedCatalog.filter((entry) =>
    !knownPretrained.has(`${entry.label.toLowerCase()}:${entry.sample_rate}`));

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

      {supported ? (
        <div class="tts-model-section tts-downloads-panel">
          <div class="tts-model-section-head">
            <h4>模型下载</h4>
            <span>
              {activeDownloads ? `${activeDownloads} 个进行中` : '只在点击下载时获取'}
              {downloads?.worker_catalog_version ? ` · 目录版本 ${downloads.worker_catalog_version}` : ''}
            </span>
          </div>
          {downloadError && <p class="tts-feedback tts-feedback-bad" role="status">{downloadError}</p>}
          {downloads && downloads.items.length > 0 ? (
            <ul class="tts-download-list" aria-label="模型下载队列">
              {downloads.items.slice(0, 8).map((item) => (
                <li key={item.id}>
                  <span class="tts-download-name">
                    {item.label}
                    <small>{item.kind === 'separation' ? '分离' : '预训练'}</small>
                  </span>
                  <DownloadProgress item={item} />
                </li>
              ))}
            </ul>
          ) : (
            <p class="small muted">还没有下载任务。目录项从这里明确发起下载，不会自动获取。</p>
          )}
        </div>
      ) : (
        <p class="tts-context small">
          当前工作机没有上报模型下载能力（旧版本或未配置下载目录），目录项只列出清单，不提供下载按钮。
        </p>
      )}

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>分离模型</h4>
          <span>
            {installedSeparation} 已下载
            {separation.length > installedSeparation ? ` · ${separation.length - installedSeparation} 未下载` : ''}
          </span>
        </div>
        <p class="small muted">
          目录取自工作机 audio-separator 0.48.0 与 UVR 清单。目录项需要下载、登记并验证与当前流程兼容后才可使用。
        </p>
        <PagedModelTable
          label="分离模型"
          head={['用途', '原始名', '架构', '大小', '速度']}
          empty="工作机尚未上报分离模型。"
          rows={separation.map((row) => {
            if (!row.installed || !row.model) {
              return {
                key: row.key,
                muted: true,
                cells: [
                  { value: '—（目录项）' },
                  {
                    value: (
                      <>
                        {row.label}
                        <span class="tts-tag">未下载</span>
                      </>
                    ),
                    mono: true,
                    title: `${row.label}\n${row.file}`,
                  },
                  { value: row.architecture },
                  { value: '—', title: '目录项尚未下载，大小未知' },
                  downloadCell('separation', `separation:${row.file}`),
                ],
              };
            }
            const model = row.model;
            return {
              key: row.key,
              cells: [
                { value: purposeText(model) },
                {
                  value: (
                    <>
                      {model.label}
                      <span class="tts-tag tts-tag-good">已下载</span>
                    </>
                  ),
                  mono: true,
                  title: `${model.label}\n${model.id}`,
                },
                { value: model.architecture ?? '未上报' },
                { value: sizeText(model.size_bytes), title: sizeTitle(model.size_bytes, model.files) },
                { value: model.usage_hint ?? '暂无速度参考' },
              ],
            };
          })}
        />
      </div>

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>声音模型</h4>
          <span>{caps.voice.length} 个</span>
        </div>
        <p class="small muted">
          只列出工作机上已登记的 RVC 声音模型；没有可列出的通用清单，也没有通用下载源，新增声音模型要先训练或登记。
        </p>
        <PagedModelTable
          label="声音模型"
          head={['名称', '推理', '训练', '总量']}
          empty="工作机尚未上报声音模型。"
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
      </div>

      <div class="tts-model-section">
        <div class="tts-model-section-head">
          <h4>预训练底模</h4>
          <span>{caps.pretrained.length} 已上报 · {listedPretrained.length} 目录项</span>
        </div>
        <p class="small muted">
          包含工作机已上报的底模和 Applio 自定义底模目录。未下载项需下载并登记完整 G/D，再验证兼容性。
        </p>
        <PagedModelTable
          label="预训练底模"
          head={['名称', '架构', '采样率', 'f0', 'G/D']}
          empty="工作机尚未上报底模清单。"
          rows={[...caps.pretrained.map((model) => {
            const unsupported = model.compatible === false;
            const missingPair = model.g_present === false || model.d_present === false;
            const missing = missingText(model);
            return {
              key: model.id,
              muted: unsupported,
              cells: [
                {
                  value: (
                    <>
                      {model.label}
                      {unsupported && <span class="tts-tag">暂不支持</span>}
                      {missingPair && <span class="tts-tag">{model.g_present || model.d_present ? '需要补齐' : '未下载'}</span>}
                    </>
                  ),
                  title: unsupported ? `${model.label}（当前训练流程暂不支持）` : model.label,
                },
                { value: model.architecture ?? '未上报' },
                { value: model.sample_rate ? `${model.sample_rate / 1000} kHz` : '未上报' },
                {
                  value: model.f0 == null ? '未上报' : model.f0 ? '带 f0' : '不带 f0',
                  title: model.f0 == null ? '工作机没有上报 f0 状态' : undefined,
                },
                {
                  ...(missingPair && !unsupported ? downloadCell('pretrained', `pretrained:${model.label}:${model.sample_rate}`) : { value: (
                    <>
                      {gdText(model)}
                      {missing && <span class="tts-model-missing">{missing}</span>}
                    </>
                  ),
                  title: model.g_present == null || model.d_present == null ? '工作机没有上报 G/D 完整性' : undefined }),
                },
              ],
            };
          }), ...listedPretrained.map((entry) => ({
            key: `catalog:${entry.label}:${entry.sample_rate}`,
            muted: true,
            cells: [
              { value: <>{entry.label}<span class="tts-tag">未下载</span></>, title: entry.label },
              { value: '自定义' },
              { value: `${entry.sample_rate / 1000} kHz` },
              { value: '未标明' },
              downloadCell('pretrained', `pretrained:${entry.label}:${entry.sample_rate}`),
            ],
          }))]}
        />
      </div>
    </section>
  );
}

/** 旧导出名保留给测试与其它页面引用；面板现在由 TtsPage 控制展开。 */
export const TtsModels = TtsModelPanel;
