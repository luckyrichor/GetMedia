import type { TtsCapabilities, TtsModelFile } from '../api';
import { fmtBytes } from '../ui';

const PURPOSE: Record<string, string> = {
  separation: '提人声', backing: '去和声', reverb: '去混响', denoise: '降噪',
  instrumental: '提伴奏', multi_stem: '多轨分离',
};

function size(bytes: number | null | undefined): string {
  return bytes == null ? '未知' : fmtBytes(bytes);
}

function Files({ rows }: { rows?: TtsModelFile[] }) {
  if (!rows?.length) return null;
  return (
    <details>
      <summary>文件大小</summary>
      <ul>
        {rows.map((file) => (
          <li key={file.role + file.name}>
            {file.name} · {size(file.bytes)}{file.bytes != null && <span>（{file.bytes.toLocaleString()} 字节）</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}

export function TtsModels({ caps }: { caps: TtsCapabilities }) {
  return (
    <details class="tts-model-library" aria-label="能力和模型库">
      <summary>能力与模型库</summary>
      <div class="tts-model-inventory">
        <p class="small muted">
          {caps.formats.length > 0 && <span>输出格式 {caps.formats.join('、')} · </span>}
          模型库 {size(caps.model_library_bytes)} · 工作机磁盘剩余 {size(caps.disk_free_bytes)}
        </p>
        {caps.disk_free_bytes != null && caps.min_free_bytes != null && caps.disk_free_bytes < caps.min_free_bytes && (
          <p class="tts-feedback tts-feedback-bad" role="status">工作机磁盘空间低于 {fmtBytes(caps.min_free_bytes)}，新训练可能无法保存检查点。</p>
        )}
        <section>
          <h3>分离模型</h3>
          <ul>
            {caps.separation.map((model) => (
              <li key={model.id}>
                <strong>{model.label}</strong> · {PURPOSE[model.purpose ?? ''] ?? '用途未知'} · {model.architecture ?? '架构未知'} · {size(model.size_bytes)}
                {model.usage_hint && <span class="small muted"> · {model.usage_hint}</span>}
                <Files rows={model.files} />
              </li>
            ))}
          </ul>
          {!caps.separation.length && <p class="small muted">工作机尚未上报分离模型。</p>}
        </section>
        <section>
          <h3>声音模型</h3>
          <ul>
            {caps.voice.map((model) => (
              <li key={model.id}>
                <strong>{model.label}</strong>{model.reviewed === false && <span>（未经试听挑选）</span>} · 推理 {size(model.inference_bytes)} · 训练状态 {model.training_bytes === 0 ? '无' : size(model.training_bytes)} · 总占用 {size(model.total_bytes)}
                <Files rows={model.files} />
              </li>
            ))}
          </ul>
          {!caps.voice.length && <p class="small muted">工作机尚未上报声音模型。</p>}
        </section>
        <section>
          <h3>预训练底模</h3>
          <ul>
            {caps.pretrained.map((model) => (
              <li key={model.id}>
                <strong>{model.label}</strong> · {model.architecture ?? '架构未知'} · {model.sample_rate ? model.sample_rate / 1000 + ' kHz' : '采样率未知'}
                {' · '}{model.f0 == null ? 'f0 未上报' : model.f0 ? '带 f0' : '不带 f0'}
                {' · '}{model.g_present == null || model.d_present == null
                  ? 'G/D 状态未上报'
                  : model.g_present && model.d_present ? 'G/D 完整' : model.g_present ? '缺 D' : model.d_present ? '缺 G' : '缺 G/D'}
                {model.compatible === false && <span class="small muted"> · 当前训练流程暂不支持</span>}
              </li>
            ))}
          </ul>
          {!caps.pretrained.length && <p class="small muted">工作机尚未上报底模清单。</p>}
        </section>
      </div>
    </details>
  );
}
