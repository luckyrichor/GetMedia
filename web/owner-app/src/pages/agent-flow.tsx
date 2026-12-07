import { useEffect, useState } from 'preact/hooks';
import { BASE, downloadUrl, mediaUrl, type AgentBlock, type AgentBrowserAction, type AgentConfirmation, type AgentDecision } from '../api';

interface FrameMap {
  message_start: { run_id: string; session_id: string };
  content_block_start: { index: number; content_block: { type: string; id?: string; name?: string } };
  content_block_delta: { index: number; delta: { type: string; text?: string; partial_json?: string } };
  content_block_stop: { index: number };
  tool_start: { tool: string; call_id: string };
  tool_end: Extract<AgentBlock, { type: 'tool_result' }>;
  confirmation_required: AgentConfirmation;
  question: Extract<AgentBlock, { type: 'question' }>;
  job_progress: { job_id: string | number; state?: string; progress?: number };
  message_stop: { status: string };
  error: { code: string; message: string };
}

export type AgentFrame = { [K in keyof FrameMap]: { event: K; data: FrameMap[K] } }[keyof FrameMap];

export async function readAgentStream(response: Response, receive: (frame: AgentFrame) => void) {
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('Agent 未返回消息流');
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let ended = false;
  try {
    while (!ended) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      if (buffer.length > 512_000) throw new Error('Agent 消息过长');
      for (let separator = buffer.match(/\r?\n\r?\n/); separator?.index !== undefined;
           separator = buffer.match(/\r?\n\r?\n/)) {
        const frame = buffer.slice(0, separator.index).split(/\r?\n/);
        buffer = buffer.slice(separator.index + separator[0].length);
        const event = frame.find((line) => line.startsWith('event:'))?.slice(6).trim();
        const payload = frame.filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart());
        if (!event || !payload.length) continue;
        receive({ event, data: JSON.parse(payload.join('\n')) } as AgentFrame);
        ended = event === 'message_stop';
        if (ended) break;
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined);
    reader.releaseLock();
  }
  if (!ended) throw new Error('消息流提前中断，可在会话中查看已保存的步骤');
}

const ARG_LABELS: Record<string, string> = {
  uid: '账号 ID', tier: '目标等级', id: '编号', job_id: '任务', status: '目标状态', duration: '有效期',
};
const WARNING: Record<string, string> = {
  tainted: '此操作发生在读取外部内容之后',
  target_from_untrusted: '目标没有出现在你发送的话里，请核对账号',
  high_risk: '此操作可能影响账号、存储或全站设置',
  confirmation_required: '请核对本次操作的参数',
};

export function AgentConfirmationCard({ card, expired, busy, decide }: {
  card: AgentConfirmation; expired: boolean; busy: boolean;
  decide: (decision: AgentDecision, reason?: string) => void;
}) {
  const [left, setLeft] = useState(() => Math.max(0, card.expires_at - Math.floor(Date.now() / 1000)));
  const [reason, setReason] = useState('');
  const [rejecting, setRejecting] = useState(false);
  useEffect(() => {
    const timer = window.setInterval(() =>
      setLeft(Math.max(0, card.expires_at - Math.floor(Date.now() / 1000))), 1000);
    return () => window.clearInterval(timer);
  }, [card.expires_at]);
  const closed = expired || left === 0;
  return <section class={closed ? 'agent-confirmation expired' : 'agent-confirmation'} aria-label="操作确认">
    <strong>{card.risk === 'high' ? '高危操作' : '等待确认'} · {card.tool}</strong>
    <dl class="agent-parameters">
      {Object.entries(card.targets ?? {}).map(([field, login]) =>
        <div key={field}><dt>目标账号</dt><dd>{login}</dd></div>)}
      {Object.entries(card.args).flatMap(([section, value]) =>
        value && typeof value === 'object' && !Array.isArray(value)
          ? Object.entries(value).map(([key, item]) => ({ field: `${section}.${key}`, key, item }))
          : [{ field: section, key: section, item: value }])
        .filter(({ field }) => !card.targets?.[field])
        .map(({ field, key, item }) => <div key={field}><dt>{ARG_LABELS[key] ?? key}</dt>
          <dd>{typeof item === 'string' ? item : JSON.stringify(item)}</dd></div>)}
    </dl>
    {card.notices.map((notice) => <p class="small" key={notice}>{WARNING[notice] ?? notice}</p>)}
    <p class="small muted">{closed ? '确认已过期' : `剩余 ${Math.floor(left / 60)} 分 ${left % 60} 秒`}</p>
    {rejecting && !closed && <label class="field">
      <span>拒绝理由（选填）</span>
      <input maxLength={500} value={reason} onInput={(e) => setReason(e.currentTarget.value)} />
    </label>}
    <div class="agent-flow-actions">
      <button type="button" class="btn" disabled={busy || closed} onClick={() => decide('allow')}>允许</button>
      {card.allow_session && <button type="button" class="btn btn-ghost" disabled={busy || closed}
        onClick={() => decide('allow_session')}>会话内同类免确认</button>}
      <button type="button" class="btn btn-ghost" disabled={busy || closed}
        onClick={() => rejecting ? decide('deny', reason.trim()) : setRejecting(true)}>
        {rejecting ? '确认拒绝' : '拒绝'}
      </button>
    </div>
  </section>;
}

export function AgentQuestion({ block, busy, answer }: {
  block: Extract<AgentBlock, { type: 'question' }>; busy: boolean; answer: (text: string) => void;
}) {
  const [other, setOther] = useState(false);
  const [value, setValue] = useState('');
  return <section class="agent-confirmation">
    <p>{block.text}</p>
    <div class="agent-flow-actions">
      {block.options.map((option, index) => <button type="button" class="btn btn-ghost" disabled={busy}
        key={index} onClick={() => answer(option)}>{String.fromCharCode(65 + index)}. {option}</button>)}
      <button type="button" class="btn btn-ghost" disabled={busy} onClick={() => setOther(!other)}>其他</button>
    </div>
    {other && <div class="agent-flow-actions">
      <input aria-label="其他回答" maxLength={4000} value={value} onInput={(e) => setValue(e.currentTarget.value)} />
      <button type="button" class="btn" disabled={busy || !value.trim()} onClick={() => answer(value)}>发送回答</button>
    </div>}
  </section>;
}

export function AgentStep({ name, state, summary, action }: {
  name: string; state: string; summary?: string; action?: AgentBrowserAction;
}) {
  const [player, setPlayer] = useState(false);
  const [mediaFailed, setMediaFailed] = useState(false);
  return <div>
    <details class="agent-acts agent-step">
      <summary>{name} · {state}</summary>
      {summary && <p class="agent-msg-body">{summary}</p>}
    </details>
    {action?.kind === 'media' && Number.isSafeInteger(action.track_id) && action.track_id > 0 && <>
      <div class="agent-flow-actions">
        <button type="button" class="btn btn-ghost small" aria-expanded={player}
          onClick={() => { setPlayer(!player); setMediaFailed(false); }}>{player ? '关闭播放器' : '打开播放器'}</button>
        <a class="btn btn-ghost small" href={downloadUrl(action.track_id)}>下载媒体</a>
      </div>
      {player && (action.media_type === 'video'
        ? <video class="agent-tool-video" controls preload="none" src={mediaUrl(action.track_id)} onError={() => setMediaFailed(true)} />
        : <audio controls preload="none" src={mediaUrl(action.track_id)} onError={() => setMediaFailed(true)} />)}
      {mediaFailed && <p class="small" role="alert">播放失败。可以到媒体库查看该条目的状态。</p>}
    </>}
    {action?.kind === 'convert' && <div class="agent-flow-actions">
      <a class="btn btn-ghost small" href={`${BASE}/convert`}>打开格式转换</a>
    </div>}
    {action?.kind === 'invites' && <div class="agent-flow-actions">
      <a class="btn btn-ghost small" href={`${BASE}/invites`}>打开邀请码页面</a>
    </div>}
  </div>;
}

function inlineMarkdown(content: string) {
  const tokens = content.split(/(!?\[[^\]\n]*\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>]+|\*\*[^*\n]+\*\*|`[^`\n]+`)/gi);
  return tokens.map((token, index) => {
    if (token.startsWith('![')) return token;
    if (token.startsWith('**') && token.endsWith('**') && token.length > 4) return <strong key={index}>{token.slice(2, -2)}</strong>;
    if (token.startsWith('`') && token.endsWith('`') && token.length > 2) return <code key={index}>{token.slice(1, -1)}</code>;
    const link = token.match(/^\[([^\]]*)\]\((https?:\/\/[^)]+)\)$/i);
    if (!link && !/^https?:\/\//i.test(token)) return token;
    try {
      const href = new URL(link?.[2] ?? token);
      if (!['https:', 'http:'].includes(href.protocol) || href.username || href.password) return token;
      return <a key={index} href={href.href} target="_blank" rel="noopener noreferrer">
        {link?.[1] ? `${link[1]} (${href.hostname})` : href.hostname}
      </a>;
    } catch {
      return token;
    }
  });
}


function tableCells(line: string): string[] {
  return line.trim().replace(/^\||\|$/g, '').split(/(?<!\\)\|/)
    .map((cell) => cell.trim().replace(/\\\|/g, '|'));
}

function isTableHeader(line: string, next?: string): boolean {
  if (!next || !line.includes('|')) return false;
  const separator = tableCells(next);
  return separator.length === tableCells(line).length &&
    separator.every((cell) => /^:?-{3,}:?$/.test(cell));
}

/** Render only supported Markdown nodes. Preact escapes raw HTML and link URLs are checked above. */
export function AgentText({ content }: { content: string }) {
  const lines = content.replace(/\r\n?/g, '\n').split('\n');
  const blocks = [];
  for (let i = 0; i < lines.length;) {
    const start = i;
    const line = lines[i++] ?? '';
    if (/^\s*```/.test(line)) {
      const code = [];
      while (i < lines.length && !/^\s*```\s*$/.test(lines[i] ?? '')) code.push(lines[i++] ?? '');
      if (i < lines.length) i++;
      blocks.push(<div key={start} class="agent-md-scroll"><pre><code>{code.join('\n')}</code></pre></div>);
    } else if (isTableHeader(line, lines[i])) {
      const headers = tableCells(line);
      i++;
      const rows = [];
      while (i < lines.length && lines[i]?.includes('|') && tableCells(lines[i] ?? '').length === headers.length) {
        rows.push(tableCells(lines[i++] ?? ''));
      }
      blocks.push(<div key={start} class="agent-md-scroll"><table>
        <thead><tr>{headers.map((cell, col) => <th key={col} scope="col">{inlineMarkdown(cell)}</th>)}</tr></thead>
        <tbody>{rows.map((row, index) => <tr key={index}>{row.map((cell, col) => <td key={col}>{inlineMarkdown(cell)}</td>)}</tr>)}</tbody>
      </table></div>);
    } else {
      const text = [line];
      while (i < lines.length && !/^\s*```/.test(lines[i] ?? '') && !isTableHeader(lines[i] ?? '', lines[i + 1])) {
        text.push(lines[i++] ?? '');
      }
      if (text.join('').trim()) blocks.push(<div key={start} class="agent-msg-body">{inlineMarkdown(text.join('\n'))}</div>);
    }
  }
  return <div class="agent-markdown">{blocks}</div>;
}
