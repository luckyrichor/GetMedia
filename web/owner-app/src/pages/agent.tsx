/** 5d：提取 Agent。
 *
 * 这里能做的：看模型是否生效、今天用了几次、开会话、发消息、看本轮回复、看偏好记忆（可增删改）。
 * 模型有两条路：**服务端密钥**（管理员不限次，完整版按每日上限）和**用户自己的密钥**
 * （自己付费，不计次）。服务端没配密钥时，用户可以在这一页填自己的，填完就能直接聊。
 * 这里故意**不做**的：领取动作。动作（`/v2/agent/actions/{id}/claim`）是"谁来干活"的约定——
 * 由手机端领取并回报结果，网页领取只会把状态推到 running 然后没人执行，所以只读展示。
 */
import { useEffect, useRef, useState } from 'preact/hooks';
import { messageFor } from '@shared/errors';
import {
  ownerApi, type AgentKey, type AgentStatus, type Conversation, type ConversationDetail, type Memory,
} from '../api';
import { ACTION } from '../labels';
import { Select } from '../select';
import { Empty, ErrorBox, fmtTime, Loading, relTime } from '../ui';

/** 一条可选的模型：来自服务端密钥，或某把自有密钥。 */
interface ModelEntry {
  key: string;
  source: 'server' | 'own';
  keyId?: number;
  model: string;
  label: string;
}

const providerLabel = (status: AgentStatus | null, id: string) =>
  status?.providers.find((p) => p.id === id)?.label ?? id;

export function AgentPage() {
  const [status, setStatus] = useState<AgentStatus | null>(null);
  const [statusErr, setStatusErr] = useState('');
  const [convs, setConvs] = useState<Conversation[]>([]);
  const [curId, setCurId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [detailErr, setDetailErr] = useState('');
  const [draft, setDraft] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [notice, setNotice] = useState('');
  const [memories, setMemories] = useState<Memory[]>([]);
  const [memKey, setMemKey] = useState('');
  const [memVal, setMemVal] = useState('');
  const bottom = useRef<HTMLDivElement | null>(null);

  // 添加密钥的表单
  const [adding, setAdding] = useState(false);
  const [form, setForm] = useState({ provider: 'openai', base_url: 'https://api.openai.com/v1',
                                     api_key: '', label: '', models: '' });
  // 某把密钥还没有模型时，手动填模型名
  const [manualFor, setManualFor] = useState<number | null>(null);
  const [manualText, setManualText] = useState('');
  // 管理员改"完整版每日上限"
  const [capDraft, setCapDraft] = useState('');

  async function loadStatus() {
    try {
      const st = await ownerApi.agentStatus();
      setStatus(st);
      setCapDraft(String(st.daily_cap));
      setStatusErr('');
    } catch (e) {
      setStatusErr(messageFor(e));
    }
  }

  async function loadConvs() {
    try {
      setConvs(await ownerApi.conversations());
    } catch (e) {
      setErr(messageFor(e));
    }
  }

  async function loadMemories() {
    try {
      setMemories(await ownerApi.memories());
    } catch (e) {
      setErr(messageFor(e));
    }
  }

  async function open(id: string) {
    setCurId(id);
    setDetail(null);
    setDetailErr('');
    try {
      setDetail(await ownerApi.conversation(id));
    } catch (e) {
      setDetailErr(messageFor(e));
    }
  }

  useEffect(() => {
    void loadStatus();
    void loadConvs();
    void loadMemories();
  }, []);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: 'nearest' });
  }, [detail?.messages.length]);

  async function send() {
    const message = draft.trim();
    if (!message) return;
    setBusy(true);
    setErr('');
    try {
      const out = await ownerApi.chat(message, curId);
      setDraft('');
      await loadConvs();
      await open(out.conversation_id);
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function newConv() {
    setBusy(true);
    setErr('');
    try {
      const c = await ownerApi.newConversation('');
      await loadConvs();
      await open(c.id);
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropConv(c: Conversation) {
    if (!confirm(`删除会话「${c.title || '未命名'}」？消息会一起删掉，记忆不受影响。`)) return;
    setBusy(true);
    setErr('');
    try {
      await ownerApi.dropConversation(c.id);
      if (curId === c.id) {
        setCurId(null);
        setDetail(null);
      }
      await loadConvs();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveMemory() {
    const key = memKey.trim();
    if (!key) {
      setErr('记忆的键不能为空');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await ownerApi.putMemory(key, memVal);
      setMemKey('');
      setMemVal('');
      await loadMemories();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropMemory(m: Memory) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.dropMemory(m.key);
      await loadMemories();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  // ---------- 模型与密钥 ----------
  function pickProvider(id: string) {
    const preset = status?.providers.find((p) => p.id === id);
    setForm((f) => ({ ...f, provider: id, base_url: preset?.base_url ?? f.base_url }));
  }

  async function submitKey() {
    setBusy(true);
    setErr('');
    setNotice('');
    try {
      const models = form.models.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
      const out = await ownerApi.agentAddKey({
        provider: form.provider, base_url: form.base_url.trim(), api_key: form.api_key.trim(),
        label: form.label.trim(), models,
      });
      setAdding(false);
      setForm((f) => ({ ...f, api_key: '', label: '', models: '' }));
      setNotice(out.warning
        ? `密钥已保存，但没能自动拿到模型列表：${out.warning}`
        : `已保存「${providerLabel(status, out.key.provider)}」的密钥，可以在下面选模型了。`);
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function dropKey(k: AgentKey) {
    if (!confirm(`删除「${providerLabel(status, k.provider)}」的密钥？删掉后这条路上的模型就不能用了。`)) return;
    setBusy(true);
    setErr('');
    setNotice('');
    try {
      await ownerApi.agentDeleteKey(k.id);
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function refreshModels(k: AgentKey) {
    setBusy(true);
    setErr('');
    setNotice('');
    try {
      const out = await ownerApi.agentRefreshModels(k.id);
      setNotice(`「${providerLabel(status, k.provider)}」拉到 ${out.models.length} 个模型。`);
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveManualModels(k: AgentKey) {
    const models = manualText.split(/[,，\s]+/).map((m) => m.trim()).filter(Boolean);
    if (models.length === 0) {
      setErr('至少填一个模型名');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await ownerApi.agentSaveModels(k.id, models);
      setManualFor(null);
      setManualText('');
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function choose(entry: ModelEntry) {
    setBusy(true);
    setErr('');
    try {
      await ownerApi.agentChooseModel(entry.source === 'own'
        ? { source: 'own', key_id: entry.keyId, model: entry.model }
        : { source: 'server', model: entry.model });
      await loadStatus();
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  async function saveCap() {
    const n = Number(capDraft);
    if (!Number.isFinite(n) || n < 0) {
      setErr('每日上限要填 0 或正整数');
      return;
    }
    setBusy(true);
    setErr('');
    try {
      await ownerApi.setLimits({ llm_daily_cap: Math.round(n) });
      await loadStatus();
      setNotice('完整版每日上限已保存。');
    } catch (e) {
      setErr(messageFor(e));
    } finally {
      setBusy(false);
    }
  }

  const entries: ModelEntry[] = [];
  if (status) {
    for (const m of status.models) {
      entries.push({ key: `server:${m}`, source: 'server', model: m, label: `服务端 · ${m}` });
    }
    for (const k of status.keys) {
      for (const m of k.models) {
        entries.push({ key: `own:${k.id}:${m}`, source: 'own', keyId: k.id, model: m,
                       label: `${providerLabel(status, k.provider)} · ${m}` });
      }
    }
  }
  const isOn = (e: ModelEntry) => status?.selection.source === e.source
    && status?.selection.model === e.model
    && (e.source === 'server' || status?.selection.key_id === e.keyId);
  const modelName = status?.selection.model || (status?.engine === 'model' ? '默认' : '—');
  const capText = !status ? ''
    : status.limit.unlimited
      ? (status.limit.reason === 'own_key' ? '不计次' : '不限次')
      : `${status.calls_today} / ${status.daily_cap}`;

  return (
    <>
      <h1>提取 Agent</h1>

      {statusErr && <div class="alert warn small">{statusErr}</div>}
      {status && (
        <div class="cards">
          <div class="metric">
            <div class="metric-k">应答引擎</div>
            <div class="metric-v">{status.engine === 'model' ? '模型' : '规则'}</div>
          </div>
          <div class="metric">
            <div class="metric-k">今日调用</div>
            <div class="metric-v">{capText}</div>
          </div>
          <div class="metric">
            <div class="metric-k">当前模型</div>
            <div class="metric-v small">{modelName}</div>
          </div>
          <div class="metric">
            <div class="metric-k">服务端密钥</div>
            <div class="metric-v">{status.server_ready ? '已配置' : '未配置'}</div>
          </div>
        </div>
      )}

      <h2>模型与密钥</h2>
      <p class="small muted">
        服务端没配密钥、或想用自己的额度时，可以在下面添加自己的 API Key。用它调用不计次；
        密钥只以密文保存在服务器，页面只显示后 4 位。
      </p>

      {status && (
        <div class="split">
          <div class="col">
            <div class="col-head">
              <strong>可用的模型</strong>
              <span class="small muted">{entries.length} 个</span>
            </div>
            {entries.length === 0 ? (
              <p class="small muted">
                还没有可用模型：服务端没配密钥，你也没添加自己的。添加后这里会出现可选项。
              </p>
            ) : (
              <ul class="plain tight">
                {entries.map((e) => (
                  <li class="item-row">
                    <button type="button" class={`tag ${isOn(e) ? 'ok' : ''}`} disabled={busy}
                            onClick={() => void choose(e)}>
                      {isOn(e) ? '使用中' : '切换'}
                    </button>
                    <span class="grow ellipsis" title={e.label}>{e.label}</span>
                  </li>
                ))}
              </ul>
            )}

            {status.can_edit_cap && (
              <>
                <h3>完整版每日上限</h3>
                <p class="small muted">
                  完整版用<strong>服务端密钥</strong>时每天能调用几次。管理员不限次；
                  用户用自己的密钥也不计次。0 = 关闭完整版调用。
                </p>
                <div class="row-actions">
                  <input class="search" type="number" min={0} max={100000} value={capDraft}
                         onInput={(e) => setCapDraft((e.target as HTMLInputElement).value)} />
                  <button type="button" class="btn small" disabled={busy} onClick={() => void saveCap()}>
                    保存上限
                  </button>
                </div>
              </>
            )}
          </div>

          <div class="col">
            <div class="col-head">
              <strong>我的密钥</strong>
              <button type="button" class="btn btn-ghost small" disabled={busy}
                      onClick={() => setAdding((v) => !v)}>
                {adding ? '收起' : '添加'}
              </button>
            </div>

            {status.keys.length === 0 && !adding && (
              <p class="small muted">还没有添加。点「添加」填平台、接口地址和 API Key。</p>
            )}

            {status.keys.length > 0 && (
              <ul class="plain tight">
                {status.keys.map((k) => (
                  <li class="mem">
                    <span class="grow ellipsis" title={`${k.base_url}`}>
                      {providerLabel(status, k.provider)}
                      <span class="small muted"> · {k.key_hint} · {k.models.length} 个模型</span>
                      {k.last_error ? <span class="small" style="color:#a4271c"> · 上次失败：{k.last_error}</span> : null}
                    </span>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => void refreshModels(k)}>刷新模型</button>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => { setManualFor(k.id); setManualText(k.models.join(', ')); }}>
                      手填模型
                    </button>
                    <button type="button" class="btn btn-ghost small" disabled={busy}
                            onClick={() => void dropKey(k)}>删</button>
                  </li>
                ))}
              </ul>
            )}

            {manualFor != null && (
              <div class="row-actions">
                <input class="search" placeholder="模型名，逗号分隔" value={manualText}
                       onInput={(e) => setManualText((e.target as HTMLInputElement).value)} />
                <button type="button" class="btn small" disabled={busy}
                        onClick={() => {
                          const k = status.keys.find((x) => x.id === manualFor);
                          if (k) void saveManualModels(k);
                        }}>保存模型</button>
                <button type="button" class="btn btn-ghost small" onClick={() => setManualFor(null)}>取消</button>
              </div>
            )}

            {adding && (
              <div class="agent-key-form">
                <label class="field">
                  <span>平台</span>
                  <Select value={form.provider} ariaLabel="平台"
                          options={status.providers.map((p) => ({ value: p.id, label: p.label, hint: p.hint }))}
                          onChange={pickProvider} />
                </label>
                <label class="field">
                  <span>接口地址（OpenAI 兼容，以 /v1 之类结尾）</span>
                  <input value={form.base_url} placeholder="https://…"
                         onInput={(e) => setForm((f) => ({ ...f, base_url: (e.target as HTMLInputElement).value }))} />
                </label>
                <label class="field">
                  <span>API Key</span>
                  <input type="password" value={form.api_key} autocomplete="off" placeholder="sk-…"
                         onInput={(e) => setForm((f) => ({ ...f, api_key: (e.target as HTMLInputElement).value }))} />
                </label>
                <label class="field">
                  <span>模型（可选，逗号分隔；留空会去平台自动拉取）</span>
                  <input value={form.models} placeholder="gpt-4o-mini, ep-2026…"
                         onInput={(e) => setForm((f) => ({ ...f, models: (e.target as HTMLInputElement).value }))} />
                </label>
                <label class="field">
                  <span>备注（可选）</span>
                  <input value={form.label} maxLength={60} placeholder="例如：自己的 OpenAI"
                         onInput={(e) => setForm((f) => ({ ...f, label: (e.target as HTMLInputElement).value }))} />
                </label>
                <div class="row-actions">
                  <button type="button" class="btn small" disabled={busy || !form.api_key.trim()}
                          onClick={() => void submitKey()}>保存密钥</button>
                  <span class="small muted">只支持 OpenAI 兼容接口（Bearer 头）</span>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {notice && <div class="alert info small">{notice}</div>}

      <div class="split">
        <div class="col">
          <div class="col-head">
            <strong>会话</strong>
            <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void newConv()}>
              新建
            </button>
          </div>
          {convs.length === 0 ? (
            <p class="small muted">还没有会话。直接发消息会自动建一个。</p>
          ) : (
            <ul class="convs">
              {convs.map((c) => (
                <li class={curId === c.id ? 'conv on' : 'conv'}>
                  <button type="button" class="conv-main" onClick={() => void open(c.id)}>
                    {/* 侧栏只有 320px，长标题按一行省略；完整标题进 tooltip
                        （这里不放横向滚动条：会把右边的相对时间挤成一条缝） */}
                    <span class="ellipsis" title={c.title || undefined}>{c.title || '未命名'}</span>
                    <span class="small muted nowrap">{relTime(c.updated_at)}</span>
                  </button>
                  <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void dropConv(c)}>
                    删
                  </button>
                </li>
              ))}
            </ul>
          )}

          <h2>偏好记忆</h2>
          <p class="small muted">键值对，会作为上下文交给 Agent。键最多 64 字，值最多 2000 字。</p>
          {memories.length === 0 ? (
            <p class="small muted">还没有记忆。</p>
          ) : (
            <ul class="mems">
              {memories.map((m) => (
                <li class="mem">
                  <code>{m.key}</code>
                  <span class="grow ellipsis" title={m.value}>{m.value}</span>
                  <button type="button" class="btn btn-ghost small" disabled={busy} onClick={() => void dropMemory(m)}>
                    删
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div class="row-actions">
            <input class="search" placeholder="键" maxLength={64} value={memKey}
                   onInput={(e) => setMemKey((e.target as HTMLInputElement).value)} />
            <input class="search" placeholder="值" maxLength={2000} value={memVal}
                   onInput={(e) => setMemVal((e.target as HTMLInputElement).value)} />
            <button type="button" class="btn small" disabled={busy} onClick={() => void saveMemory()}>保存记忆</button>
          </div>
        </div>

        <div class="col chat">
          <div class="col-head">
            <strong>{detail?.title || (curId ? '会话' : '新对话')}</strong>
            {detail && <span class="small muted">最后更新 {fmtTime(detail.updated_at)}</span>}
          </div>

          {detailErr && <ErrorBox message={detailErr} retry={() => curId && void open(curId)} />}
          {!detail && !detailErr && curId && <Loading what="会话消息" />}
          {!detail && !curId && (
            <Empty>
              <strong>发一句话开始</strong>
              <p class="small muted">例如："把最近 20 条里时长超过 10 分钟的发我"。带作品链接时，服务端会直接建一条待领取动作。</p>
            </Empty>
          )}

          {detail && (
            <>
              <div class="msgs">
                {detail.messages.length === 0 && <p class="small muted">这个会话还没有消息。</p>}
                {detail.messages.map((m) => (
                  <div class={`msg ${m.role}`}>
                    <div class="msg-body">{m.content}</div>
                    <div class="small muted">
                      {m.role === 'user' ? '你' : 'Agent'} · {fmtTime(m.created_at)}
                      {m.role === 'assistant' && m.meta?.engine ? ` · ${m.meta.engine === 'model' ? '模型' : '规则'}` : ''}
                      {m.meta?.model ? ` · ${m.meta.model}` : ''}
                      {m.meta?.source === 'own' ? ' · 我的密钥' : ''}
                      {m.meta?.reason ? ` · ${m.meta.reason}` : ''}
                    </div>
                  </div>
                ))}
                <div ref={bottom} />
              </div>

              {detail.actions.length > 0 && (
                <>
                  <h3>这一轮的动作</h3>
                  <ul class="plain tight">
                    {detail.actions.map((a) => (
                      <li class="item-row">
                        <span class={`tag ${a.status === 'done' ? 'ok' : a.status === 'failed' ? 'bad' : ''}`}>
                          {ACTION[a.status] ?? a.status}
                        </span>
                        <span class="grow ellipsis" title={a.input_url}>{a.input_url}</span>
                        <span class="small muted nowrap">{a.mode ? `由${a.mode === 'phone' ? '手机' : '服务器'}执行` : '未领取'}</span>
                      </li>
                    ))}
                  </ul>
                  <p class="small muted">
                    动作由手机端领取并回报结果；网页只读，不代领——代领会把状态推到"进行中"却没人执行。
                  </p>
                </>
              )}
            </>
          )}

          <div class="composer">
            <textarea
              rows={3}
              maxLength={4000}
              placeholder="说一句你要什么…（不要粘贴 Cookie 或令牌）"
              value={draft}
              onInput={(e) => setDraft((e.target as HTMLTextAreaElement).value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void send();
              }}
            />
            <div class="row-actions">
              <button type="button" class="btn" disabled={busy || !draft.trim()} onClick={() => void send()}>
                {busy ? '等待回复…' : '发送'}
              </button>
              <span class="small muted">Ctrl/⌘ + Enter 也能发</span>
            </div>
          </div>
          {err && <div class="alert warn small">{err}</div>}
        </div>
      </div>
    </>
  );
}
