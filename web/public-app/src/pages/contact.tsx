import { useEffect, useRef, useState } from 'preact/hooks';
import { api } from '@shared/api';
import { clientInfo } from '@shared/clientinfo';
import { formatBytes, shortId } from '@shared/format';
import { Alert, Button, Check, Page } from '../ui';
import { useSession } from '../session';

export const MAX_TEXT = 2000;
export const MAX_CONTACT = 200;
export const MAX_IMAGES = 3;
export const MAX_IMAGE_BYTES = 5 * 1024 * 1024;
export const MAX_TOTAL_BYTES = 12 * 1024 * 1024;
export const IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];

const CATEGORIES: [string, string][] = [
  ['bug', '功能问题'],
  ['suggestion', '建议'],
  ['account', '账号相关'],
  ['other', '其他'],
];

/** 客户端提前检查，给出明确提示；服务端仍会重新校验并重新编码图片。 */
export function imageProblem(files: File[]): string | null {
  if (files.length > MAX_IMAGES) return `最多添加 ${MAX_IMAGES} 张图片`;
  let total = 0;
  for (const f of files) {
    if (!IMAGE_TYPES.includes(f.type)) return '只支持 JPEG、PNG、WebP 图片';
    if (f.size > MAX_IMAGE_BYTES) return `单张图片不能超过 ${formatBytes(MAX_IMAGE_BYTES)}`;
    total += f.size;
  }
  if (total > MAX_TOTAL_BYTES) return `图片合计不能超过 ${formatBytes(MAX_TOTAL_BYTES)}`;
  return null;
}

const newKey = () => crypto.randomUUID();

// Decode the local image directly, so the preview works with the site's same-origin image policy.
function Thumbnail({ file }: { file: File }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    let mounted = true;
    if (typeof createImageBitmap === 'function') {
      void createImageBitmap(file, { resizeWidth: 160, resizeHeight: 160 }).then((image) => {
        try {
          if (mounted) canvas.current?.getContext('2d')?.drawImage(image, 0, 0);
        } finally {
          image.close();
        }
      }).catch(() => undefined);
    }
    return () => { mounted = false; };
  }, [file]);
  return <canvas ref={canvas} width={160} height={160} role="img" aria-label={file.name} />;
}

export function Contact() {
  const s = useSession();
  const [category, setCategory] = useState('bug');
  const [text, setText] = useState('');
  const [contact, setContact] = useState('');
  const [files, setFiles] = useState<File[]>([]);
  const [dragOver, setDragOver] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const [withDiag, setWithDiag] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [sent, setSent] = useState<string | null>(null);
  // 同一份内容重试时沿用同一个幂等键：第一次其实已送达只是响应丢了，也不会重复入库
  const [key, setKey] = useState(newKey);

  function appendFiles(incoming: File[]) {
    if (busy || !incoming.length) return;
    const next = [...files, ...incoming];
    const problem = imageProblem(next);
    setUploadError(problem);
    if (!problem) setFiles(next);
  }

  async function submit(e: Event) {
    e.preventDefault();
    setErr(null);
    if (!text.trim()) return setErr('请填写要反馈的内容');
    const problem = imageProblem(files);
    if (problem) return setErr(problem);
    const form = new FormData();
    form.set('text', text.trim());
    form.set('category', category);
    if (contact.trim()) form.set('contact', contact.trim());
    form.set('idempotency_key', key);
    if (withDiag) {
      const c = clientInfo();
      form.set('diagnostics', JSON.stringify({ app_version: c.app_version, os: c.os, device: c.device, channel: c.channel, locale: navigator.language }));
    }
    for (const f of files) form.append('images', f, f.name);
    setBusy(true);
    try {
      const r = await api.feedback(form);
      setSent(r.id);
      setText('');
      setContact('');
      setFiles([]);
      setUploadError(null);
      setKey(newKey());
    } catch (ex) {
      setErr(s.fail(ex));
    } finally {
      setBusy(false);
    }
  }

  if (sent) {
    return (
      <Page title="联系作者" layout="form">
        <Alert kind="ok">已收到你的反馈，编号 <code data-testid="feedback-id">{shortId(sent)}</code>。谢谢！</Alert>
        <Button variant="secondary" onClick={() => setSent(null)}>再写一条</Button>
      </Page>
    );
  }

  return (
    <Page title="联系作者" layout="contact" lead="问题、建议、账号数据更正或删除请求，都可以在这里写。">
      <form onSubmit={submit} noValidate>
        <div class="contact-fields">
        <div class="field">
          <label for="fb-cat">类别</label>
          <select id="fb-cat" value={category} onChange={(e) => setCategory((e.currentTarget as HTMLSelectElement).value)}>
            {CATEGORIES.map(([v, l]) => <option value={v} key={v}>{l}</option>)}
          </select>
        </div>
        <div class="field">
          <label for="fb-contact">联系方式（选填）</label>
          <input id="fb-contact" type="text" maxLength={MAX_CONTACT} value={contact} autoComplete="off" placeholder="邮箱或其他联系方式"
            onInput={(e) => setContact((e.currentTarget as HTMLInputElement).value)} />
        </div>
        </div>
        <div class="field">
          <label for="fb-text">内容</label>
          <div class="feedback-text">
            <textarea id="fb-text" rows={5} maxLength={MAX_TEXT} value={text} required
              onInput={(e) => setText(e.currentTarget.value)} />
            <span class="small muted feedback-count" data-testid="counter">{[...text].length} / {MAX_TEXT}</span>
          </div>
        </div>
        <div class="field">
          <label for="fb-img">图片（选填）</label>
          <input id="fb-img" ref={input} type="file" hidden accept={IMAGE_TYPES.join(',')} multiple disabled={busy}
            onChange={(e) => {
              appendFiles(Array.from(e.currentTarget.files ?? []));
              e.currentTarget.value = '';
            }} />
          <div class={dragOver ? 'feedback-drop is-dragging' : 'feedback-drop'}
            onClick={(e) => { if (!busy && files.length < MAX_IMAGES && !(e.target as Element).closest('button')) input.current?.click(); }}
            onDragOver={(e) => { e.preventDefault(); if (!busy) setDragOver(true); }}
            onDragLeave={(e) => {
              if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) setDragOver(false);
            }}
            onDrop={(e) => {
              e.preventDefault();
              setDragOver(false);
              appendFiles(Array.from(e.dataTransfer?.files ?? []));
            }}>
            {files.length > 0 ? (
              <ul class="feedback-thumbnails">
                {files.map((f, i) => (
                  <li key={`${f.name}-${f.lastModified}-${i}`}>
                    <Thumbnail file={f} />
                    <button type="button" class="btn thumbnail-remove" disabled={busy} aria-label={`移除 ${f.name}`}
                      onClick={() => { setFiles(files.filter((_, j) => i !== j)); setUploadError(null); }}>×</button>
                  </li>
                ))}
              </ul>
            ) : null}
            <div class="feedback-drop-actions">
              <Button type="button" variant="secondary" disabled={busy || files.length >= MAX_IMAGES}
                onClick={() => input.current?.click()}>{files.length ? '添加图片' : <>
                  <svg aria-hidden="true" viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 16V4m-4 4 4-4 4 4M4 15v5h16v-5" /></svg>
                  选择或拖入图片
                </>}</Button>
              <span class="small muted">{files.length} / {MAX_IMAGES}</span>
            </div>
            <p class="hint feedback-limit">最多 3 张，JPEG、PNG、WebP，单张 ≤ 5 MB</p>
          </div>
          {uploadError ? <p class="field-error" role="alert">{uploadError}</p> : null}
        </div>
        <Check checked={withDiag} onChange={setWithDiag}>附带诊断信息（网页版本、系统、浏览器、语言）</Check>
        {err ? <Alert>{err}</Alert> : null}
        <Button class="btn btn-primary feedback-submit" type="submit" busy={busy}>提交</Button>
      </form>
    </Page>
  );
}
