import { DEFAULT_TABLE_PAGE_SIZE } from '@shared/table-pagination';
/** owner 通道的接口封装。
 *
 * 同源，但基址与公开页不同：`/getmedia/owner/api`（nginx 用 auth_request 先判断是否 owner）。
 * 边缘对"匿名"和"不是 owner"都回 404（与"路径不存在"完全一致），所以这里不能靠状态码区分原因；
 * 应用里的 `require_tier("owner")` 再校验一次，两层都在。
 *
 * 会话令牌仍然只在 HttpOnly Cookie 里，这里不接触、不保存任何令牌。
 */
import { createApi } from '@shared/api';
import type { Me } from '@shared/api';
import { ApiError, NetworkError } from '@shared/errors';

export interface OwnerConfig {
  cache_ttl_seconds: number;
  cache_quota_bytes: number;
  archive_quota_bytes: number;
  creator: { max_items: number; max_start: number };
  credential_vault: boolean;
}

/** 概览页那 5 项运行上限（唯一管理员可改）。口径：秒 / 字节 / 条，与 Settings 字段一致。 */
export interface OwnerLimits {
  cache_ttl_seconds: number;
  cache_quota_bytes: number;
  archive_quota_bytes: number;
  creator_max_items: number;
  creator_max_start: number;
  /** Agent 页：完整版用服务端密钥时的每日上限（管理员不限次） */
  llm_daily_cap: number;
}

export type LimitField = keyof OwnerLimits;

export interface OwnerLimitsState {
  values: OwnerLimits;
  /** 允许区间由服务端给（同一套口径），前端只负责换算成「天 / GB / 条」显示 */
  ranges: Record<LimitField, { min: number; max: number; hint: string }>;
  /** 网页改过的项；其余仍来自服务器环境变量 */
  overrides: LimitField[];
}

/** `/getmedia/owner/` → `/getmedia/owner`；Vite 的 base 保证部署前缀变了也不用改代码。 */
export const BASE = (import.meta.env.BASE_URL ?? '/').replace(/\/$/, '');
/** 公开站根：`/getmedia/`（登录页、退出后的落地页都在那边）。 */
export const PUBLIC_BASE = BASE.replace(/owner$/, '');

export const LOGIN_URL = `${PUBLIC_BASE}login?next=${encodeURIComponent('/owner/')}`;

export const SESSION_EXPIRED_EVENT = 'getmedia:owner-session-expired';
let checkingSession: Promise<void> | undefined;

export function checkOwnerSession(): Promise<void> {
  // Owner 404 can also be a missing object or an admin-only route. Check the public
  // session endpoint before interpreting the response as expired authentication.
  return checkingSession ??= (async () => {
    try {
      const response = await fetch(`${PUBLIC_BASE}api/account/me`, {
        credentials: 'same-origin', cache: 'no-store', referrerPolicy: 'no-referrer',
      });
      if (response.status === 401) window.dispatchEvent(new Event(SESSION_EXPIRED_EVENT));
    } catch {
      // Keep the original error if the session could not be checked.
    }
  })().finally(() => { checkingSession = undefined; });
}

const ownerFetch: typeof fetch = async (input, init) => {
  const response = await fetch(input, init);
  if (response.status === 401 || response.status === 404) await checkOwnerSession();
  return response;
};

const gateApi = createApi({ base: `${BASE}/api` });
const api = createApi({ base: `${BASE}/api`, fetch: ownerFetch });

/** 交给 `<audio>/<video>/<img>` 直接加载的地址（不是 fetch，所以单独拼）。 */
export const mediaUrl = (trackId: number) => `${BASE}/api/v2/media/${trackId}`;
/** 下载到本机：同一地址加 `download=1`，服务端按附件下发，文件名是条目标题。 */
export const downloadUrl = (trackId: number) => `${mediaUrl(trackId)}?download=1`;

// ---------------- 格式转换（schema v28） ----------------
/** 支持的输入扩展与按媒体类型可选的输出目标都由服务端给，界面不自己维护白名单。 */
export interface ConvertCapabilities {
  inputs: { audio: string[]; video: string[] };
  outputs: { audio: string[]; video: string[] };
  limits: {
    max_input_bytes: number;
    max_sources: number;
    max_output_bytes: number;
    max_total_output_bytes: number;
    max_duration_seconds: number;
    max_formats: number;
    max_active_jobs: number;
    concurrency: number;
    timeout_seconds: number;
  };
  /** 服务器暂存保留秒数（来自 cache_ttl_seconds），不是硬编码天数。 */
  ttl_seconds: number;
}

export interface ConvertSource {
  id: number;
  name: string;
  media_type: MediaType;
  bytes: number;
}

export interface ConvertOutput {
  source_id: number;
  id: number;
  format: string;
  media_type: MediaType;
  name: string;
  bytes: number;
  sha256: string;
}

export type ConvertStatus = 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'expired';

export interface ConvertJob {
  id: number;
  source_name: string;
  input_ext: string;
  media_type: MediaType | 'mixed';
  bytes: number;
  duration_sec: number | null;
  status: ConvertStatus;
  stage: string;
  formats: string[];
  sources: ConvertSource[];
  outputs: ConvertOutput[];
  done_count: number;
  total_count: number;
  error_code: string | null;
  error_detail: string | null;
  ttl_seconds: number;
  expires_at: number | null;
  acked_at: number | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
}
/** 批量任务里的单条作品：服务端用扫描时存下的播放地址转发，过期时 B 站会现解析。 */
export const creatorItemUrl = (jobId: number, videoId: string, fmt?: string) =>
  `${BASE}/api/v2/creators/jobs/${jobId}/items/${encodeURIComponent(videoId)}/file`
  + (fmt ? `?fmt=${encodeURIComponent(fmt)}` : '');
export const feedbackImageUrl = (id: string, index: number) =>
  `${BASE}/api/v2/feedback/${encodeURIComponent(id)}/images/${index}`;

// ---------------- 裁剪（trim，schema v25） ----------------
/** 裁剪来源：曲库条目，或者批量任务里的某一条作品。 */
export type TrimSource =
  | { kind: 'track'; track_id: number }
  | { kind: 'creator'; job_id: number; video_id: string; format?: string | null };

/** 时间轴派生数据（波形 / 缩略图）的查询串：两种来源拼法不同，统一在这里生成。 */
export const trimQuery = (s: TrimSource) => (
  s.kind === 'track'
    ? `track_id=${s.track_id}`
    : `job_id=${s.job_id}&video_id=${encodeURIComponent(s.video_id)}`
      + (s.format ? `&format=${encodeURIComponent(s.format)}` : '')
);
export const trimWaveformUrl = (s: TrimSource, buckets = 1200) =>
  `${BASE}/api/v2/trim/waveform?${trimQuery(s)}&buckets=${buckets}`;
export const trimThumbsUrl = (s: TrimSource, count = 20) =>
  `${BASE}/api/v2/trim/thumbs?${trimQuery(s)}&count=${count}`;

// ---------------- 权限管理 / 邀请码（仅 admin） ----------------
export type Tier = 'free' | 'full' | 'admin';
export type AccountStatus = 'active' | 'disabled' | 'pending_deletion';

export interface AdminDeletion {
  requested_at: number;
  execute_at: number;
  /** 剩余天数（向上取整，最小 0） */
  days_left: number;
}

export interface AdminAccount {
  id: string;
  login_name: string;
  tier: Tier;
  tier_expires_at: number | null;
  status: AccountStatus;
  created_at: number;
  last_seen_at: number | null;
  active_sessions: number;
  audio: number;
  video: number;
  media_total: number;
  playlists: number;
  bytes: number;
  deletion: AdminDeletion | null;
  admin: boolean;
}

export interface AdminSummary {
  free: number;
  full: number;
  admin: number;
  expiring_30d: number;
  disabled: number;
  pending_deletion: number;
}

export interface AdminAccountPage {
  total: number;
  page: number;
  size: number;
  summary: AdminSummary;
  items: AdminAccount[];
}

export interface AdminAccountsQuery {
  q?: string;
  tier?: string[];
  status?: string;
  expiry?: string;
  created_from?: number;
  created_to?: number;
  has_data?: boolean;
  sort?: string;
  order?: 'asc' | 'desc';
  page?: number;
}

export type InviteState = 'unused' | 'used' | 'expired';

export interface InviteItem {
  id: number;
  created_at: number;
  expires_at: number | null;
  used_at: number | null;
  used_by: string | null;
  state: InviteState;
}

export interface InvitePage {
  total: number;
  page: number;
  size: number;
  items: InviteItem[];
}

// ---------------- 反馈邮件箱 ----------------
export type FeedbackStatus = 'new' | 'handled' | 'ignored';

export interface FeedbackCounts {
  new: number;
  handled: number;
  ignored: number;
  all: number;
}

export interface FeedbackItem {
  id: string;
  created_at: number;
  /** 提交账号编号的前 8 位；接口不返回登录名 */
  user_ref: string;
  category: string;
  text: string;
  /** 是否留了联系方式（明文只在详情里） */
  contact: boolean;
  image_count: number;
  image_bytes: number;
  status: FeedbackStatus;
  mail_state: string;
  diag: Record<string, string>;
}

export interface FeedbackDetail {
  id: string;
  created_at: number;
  user_ref: string;
  category: string;
  text: string;
  contact: string;
  diag: Record<string, string>;
  images: { index: number; bytes: number }[];
  image_bytes: number;
  status: FeedbackStatus;
  mail_state: string;
}

export interface FeedbackPage {
  items: FeedbackItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  counts: FeedbackCounts;
}

export interface FeedbackQuery {
  /** `all` 与不传等价，服务端只按 new/handled/ignored 过滤 */
  status?: FeedbackStatus | 'all';
  /** 类别：bug / suggestion / account / other */
  category?: string;
  /** 邮件状态：pending / sent / failed / skipped */
  mail_state?: string;
  /** 是否带图片 */
  has_image?: boolean;
  /** 是否留了联系方式 */
  has_contact?: boolean;
  /** 提交时间范围（Unix 秒，闭区间） */
  date_from?: number;
  date_to?: number;
  /** 账号编号前缀（列表不返回登录名，只能按编号前 8 位筛） */
  user_prefix?: string;
  limit?: number;
  offset?: number;
}

// ---------------- 媒体库 ----------------
export type MediaType = 'audio' | 'video';

/** 批量提取要产出的格式：视频四种、音频四种（source = 平台给什么就存什么）。 */
export type FormatKey = 'source' | 'mp4' | 'mkv' | 'webm' | 'm4a' | 'mp3' | 'flac' | 'wav';

export interface Track {
  id: number;
  media_type: MediaType;
  platform: string;
  video_id: string;
  page: number;
  title: string;
  uploader: string | null;
  duration_sec: number | null;
  cover_url: string | null;
  source_url: string | null;
  storage: 'metadata' | 'archive' | 'cache';
  bytes: number;
  pinned: boolean;
  deleted: boolean;
  updated_seq: number;
  created_at: number;
  updated_at: number;
  cache_expires_at: number | null;
  has_file: boolean;
  availability?: 'metadata' | 'cache' | 'archive' | 'evicted' | 'expired' | 'removed';
  content_rev?: number;
}

/** 裁剪：另存为新条目（copy）还是覆盖源文件（overwrite）。 */
export type TrimMode = 'copy' | 'overwrite';
export type TrimState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled';

export interface TrimJob {
  id: number;
  status: TrimState;
  /** 正在做哪一步：fetch（取原件）/ trim（切）/ convert（转格式）/ save（落盘）。只在 running 时有意义。 */
  stage: string;
  mode: TrimMode;
  media_type: MediaType;
  title: string;
  bytes: number;
  duration_sec: number | null;
  /** 主产物：另存时是新建的那条；覆盖时是源条目本身。 */
  result_track_id: number | null;
  /** 这次产出的全部文件（一次可以勾多个格式）。覆盖批量条目时 track_id 为 null。 */
  results: TrimResult[];
  recovery_available?: boolean;
  error_code: string | null;
  error_detail: string | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
}

/** 裁剪产出的一个文件。`format` 是勾的格式名，`media_type` 决定它进媒体库哪个页签。 */
export interface TrimResult {
  track_id: number | null;
  format: string;
  media_type: MediaType;
  bytes: number;
}

export interface TrimWaveform {
  /** false = 服务器上没有文件（仅元数据），时间轴画一条等宽轨道即可。 */
  available: boolean;
  buckets: number[];
  duration_sec: number | null;
  cached: boolean;
  /** 源文件的实际容器（mp4 / m4a …），前端拿它当「默认输出格式」；仅元数据时是 null。 */
  format: string | null;
}

// ---------------- 提取（5d） ----------------
export type Storage = 'metadata' | 'archive' | 'cache';
/** 批量/定时允许的存储口径：phone 表示"手机上自己下载，服务器只记账"。 */
export type JobStorage = 'phone' | Storage;

export interface ResolvedMedia {
  platform: string;
  video_id: string;
  title: string;
  duration_sec: number | null;
  uploader: string | null;
  cover_url: string | null;
  source_url: string | null;
  estimated_bytes: number;
}

export type JobState = 'queued' | 'running' | 'done' | 'failed';

export interface ExtractionJob {
  id: number;
  status: JobState;
  media_type: MediaType;
  storage: string;
  input: string;
  /** 解析出来的标题与上传者：列表里要能看出提取的是谁的作品，也能按昵称筛 */
  title?: string | null;
  uploader?: string | null;
  /** 落盘后的实际字节数；「只存元数据」不落文件，所以是 0 */
  bytes?: number;
  /** 这条任务选了哪个输出格式。单条只存一份文件，所以数组里最多一个 */
  formats?: FormatKey[] | null;
  platform?: string | null;
  video_id?: string | null;
  track_id?: number | null;
  error_code?: string | null;
  error_detail?: string | null;
  created_at: number;
  started_at?: number | null;
  finished_at?: number | null;
}

// ---------------- 批量提取（5d） ----------------
export type SelectionMode = 'latest_n' | 'date_range' | 'all' | 'from_start';

export interface CreatorProfile {
  platform: string;
  creator_id: string;
  name: string;
  avatar_url: string | null;
  url: string;
  total_videos: number | null;
  follower_count: number | null;
  signature: string | null;
}

export interface CreatorVideo {
  position: number;
  video_id: string;
  title: string;
  source_url: string;
  cover_url: string | null;
  duration_sec: number | null;
  published_at: string | null;
  is_pinned: boolean;
  estimated_bytes: number;
}

export interface CreatorPreview {
  profile: CreatorProfile;
  items: CreatorVideo[];
  total: number | null;
  has_more: boolean;
  fetched_at: string;
  cookie_source: string;
  mode: string;
  estimated_bytes: number;
}

export interface CreatorJob {
  id: number;
  platform: string;
  creator_id: string;
  creator_name: string;
  source_url: string;
  mode: SelectionMode;
  since_ts: number | null;
  until_ts: number | null;
  limit_n: number | null;
  /** 指定起点的起点序号（普通作品，1=最新）与方向 */
  start_n: number | null;
  direction: 'newer' | 'older' | null;
  include_pinned: boolean;
  storage: string;
  media_type: MediaType;
  /** 这一批要产出哪些格式；老任务没有这个字段，按媒体类型给默认值 */
  formats: FormatKey[];
  /** 用户一开始填的内容（抖音号 / B 站号 / 主页链接），任务卡上用来交代「抓的是谁」 */
  source_input: string;
  status: 'pending' | 'running' | 'paused' | 'done' | 'failed' | 'cancelled';
  pause_reason: string | null;
  total: number;
  done: number;
  failed: number;
  estimated_bytes: number;
  /** 已经在服务器上的条目数与占用（缓存 / 存储才有） */
  stored: number;
  store_bytes: number;
  created_at: number;
  updated_at: number;
  started_at: number | null;
  finished_at: number | null;
}

export type ItemState = 'pending' | 'downloading' | 'done' | 'failed' | 'skipped';

export interface CreatorItem {
  id: number;
  video_id: string;
  platform: string;
  page: number;
  title: string;
  duration_sec: number | null;
  published_at: number | null;
  is_pinned: boolean;
  pinned_order: number | null;
  /** 普通作品在发布时间倒序里的全局序号（从 1 起）；置顶作品为 null */
  seq: number | null;
  cover_url: string | null;
  source_url: string;
  download_state: ItemState;
  track_id: number | null;
  error: string | null;
  /** 服务器上有没有这一份；有就点下载直接从服务器读 */
  stored: boolean;
  bytes: number;
  store_error: string | null;
  /** 服务器上每个格式对应哪个文件（{mp4: {path, bytes}}）；只记清单的任务是空的 */
  files: Record<string, { path: string; bytes: number }>;
  /** 条目入库时间（扫描到它的时候） */
  added_at: number | null;
  /** 落盘时间；没落盘就是 null */
  stored_at: number | null;
  file_revision?: string;
}

// ---------------- 定时（5d） ----------------
export interface Schedule {
  id: number;
  name: string;
  platform: string;
  input: string;
  mode: SelectionMode;
  since_ts: number | null;
  until_ts: number | null;
  limit_n: number | null;
  /** 指定起点的起点序号与方向（只在 mode='from_start' 时有值） */
  start_n?: number | null;
  direction?: 'newer' | 'older' | null;
  interval_minutes: number;
  include_pinned: boolean;
  storage: string;
  media_type: MediaType;
  /** 每次触发要产出哪些格式；v23 之前建的任务没有这个字段，服务端按媒体类型补默认值 */
  formats: FormatKey[];
  enabled: boolean;
  next_run: number | null;
  last_run: number | null;
  last_status: string | null;
  last_job_id: number | null;
  created_at: number;
  updated_at: number;
}

export interface ScheduleRun {
  id?: number;
  job_id?: number;
  status?: string;
  started_at?: number | null;
  finished_at?: number | null;
  [k: string]: unknown;
}

// ---------------- Agent（5d） ----------------
/** 用户自己保存的平台密钥。密钥本体永远不下发，只有后 4 位。 */
export interface AgentKey {
  id: number;
  provider: string;
  base_url: string;
  label: string;
  key_hint: string;
  models: string[];
  created_at: number;
  updated_at: number;
  last_used_at: number | null;
  last_error: string;
}

export interface AgentProvider {
  id: string;
  label: string;
  base_url: string;
  hint: string;
}

export interface AgentLimit {
  unlimited: boolean;
  cap: number;
  used: number;
  /** admin | own_key | tier */
  reason: string;
}

export interface AgentStatus {
  engine: 'model' | 'rules';
  models: string[];
  server_ready: boolean;
  calls_today: number;
  daily_cap: number;
  vault_ready: boolean;
  tier: string;
  limit: AgentLimit;
  selection: { source: 'server' | 'own'; key_id: number | null; model: string };
  keys: AgentKey[];
  providers: AgentProvider[];
  can_edit_cap: boolean;
  streaming?: boolean;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: number;
  updated_at: number;
}

export interface ActionOut {
  id: string;
  conversation_id: string;
  kind: string;
  platform: string;
  input_url: string;
  status: 'pending' | 'running' | 'done' | 'failed';
  mode: string | null;
  result: Record<string, unknown> | null;
  created_at: number;
  claimed_at: number | null;
  finished_at: number | null;
}

export type AgentMode = 'confirm_each' | 'autonomous' | 'full_access';
export type AgentDecision = 'allow' | 'allow_session' | 'deny';

export interface AgentConfirmation {
  confirmation_id: string;
  tool: string;
  args: Record<string, unknown>;
  targets?: Record<string, string>;
  risk: string;
  notices: string[];
  expires_at: number;
  allow_session: boolean;
}

export type AgentBrowserAction =
  | { kind: 'media'; track_id: number; media_type: 'video' | 'audio' }
  | { kind: 'convert' | 'invites' };

export type AgentBlock =
  | { type: 'tool_use'; id: string; name: string }
  | { type: 'tool_result'; call_id: string; tool: string; ok: boolean; summary: string; browser_action?: AgentBrowserAction }
  | { type: 'question'; question_id: string; text: string; options: string[] };

export interface AgentMessage {
  id: number;
  role: 'user' | 'assistant' | 'tool';
  blocks?: AgentBlock[];
  content: string;
  meta: { engine?: string; model?: string; reason?: string; action_id?: string; source?: string };
  created_at: number;
}

export interface ConversationDetail extends Conversation {
  mode?: AgentMode;
  pending_confirmation?: AgentConfirmation | null;
  expired_confirmation?: AgentConfirmation | null;
  active_run?: string | null;
  messages: AgentMessage[];
  actions: ActionOut[];
}

export interface Memory {
  key: string;
  value: string;
  created_at: number;
  updated_at: number;
}

export interface ChatReply {
  conversation_id: string;
  reply: string;
  created_at: number;
  engine: string;
  model: string | null;
  reason: string | null;
  action: ActionOut | null;
}

// ---------------- 平台授权（5e） ----------------
export interface PlatformInfo {
  platform: string;
  name: string;
  methods: string[];
  hint: string;
  oauth: string;
}

export interface Binding {
  platform: string;
  bound_at: number;
  source: string;
  status: string;
  label: string | null;
  updated_at: number | null;
}

/** 只有状态与数量，没有 Cookie 内容——服务端本来就不返回。 */
export interface CredentialState {
  platform: string;
  status: string;
  label: string;
  updated_at: number;
  decryptable: boolean;
}

export interface AuthSession {
  session_id: string;
  platform: string;
  method: string;
  status: string;
  expires_at: number;
  /** 仅 method='qr'：手机要扫的地址与画好的二维码（PNG data URI） */
  qr_url?: string;
  qr_image?: string;
  /** waiting（没扫）/ scanned（扫了没确认）/ done / expired */
  qr_state?: string;
  bound?: boolean;
  cookie_count?: number;
}

// ---------------- 库维护（5e） ----------------
export interface StorageReport {
  by_storage: Record<string, { tracks: number; bytes: number }>;
  /** 批量提取落在服务器上的文件：与曲库同一个配额池，单独列出只是便于看清构成。 */
  batch: Record<string, { items: number; bytes: number }>;
  /** AI 素材与产物：目录求和，已计入 used.archive，不能与 by_storage 相加。 */
  ai: { files: number; bytes: number };
  quota: { archive: number; cache: number };
  used: { archive: number; cache: number };
}

export interface DiagReport {
  id: number;
  platform: string;
  video_id: string;
  track_id: number | null;
  stage: string;
  error_code: string;
  detail: string;
  client_version: string;
  /** 手机端附了诊断全文时才有：服务端落盘的相对路径（<日期>/<时间>-…-r<上报号>-<随机>.log） */
  log_file: string;
  created_at: number;
}

// ---------------- AI 视频重建（5f） ----------------
export interface AiCapabilities {
  available: boolean;
  modes: string[];
  max_upload_bytes: number;
  /** 素材与产物的保留天数（服务端 GETMEDIA_AI_RETENTION_DAYS）。 */
  retention_days: number;
  /** 服务器库配额：used 已含 AI 自己的占用。 */
  storage: { quota: number; used: number; ai_bytes: number; ai_files: number };
  reason: string | null;
}

export type RunKind = 'analyze' | 'generate';
export type RunState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled';

export interface RecreationRun {
  id: number;
  kind: RunKind;
  status: RunState;
  progress: number | null;
  error_code: string | null;
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
}

export interface Recreation {
  id: number;
  title: string;
  source_track_id: number | null;
  source_path: string | null;
  description: string;
  status: string;
  created_at: number;
  updated_at: number;
  /** 保留期：到点由服务端的 gc 删文件、留记录（status 变 expired）。 */
  expires_at?: number;
  days_left?: number;
  retention_days?: number;
  runs?: RecreationRun[];
}

// ---------------- 语音合成（TTS，仅 admin 且 login_name=luckyrichor） ----------------
export type TtsFileKind = 'input' | 'output';
export type TtsTaskState =
  | 'created' | 'preparing' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';

export interface TtsFile {
  id: string;
  name: string;
  /** 服务端内部相对路径，对浏览器不透明；页面不解析、不拼接。 */
  path: string;
  size: number;
  sha256: string;
  ready: boolean;
  kind: TtsFileKind;
  job_id: string | null;
  staged: boolean;
  duration_seconds?: number;
  windows_only?: boolean;
  transfer_error?: string | null;
}

export type TtsJobKind = 'separate' | 'convert' | 'train';
export type TtsJobState =
  | 'queued' | 'preparing' | 'running' | 'uploading_result'
  | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';

export interface TtsJob {
  id: string;
  task_id: string;
  kind: TtsJobKind;
  status: TtsJobState;
  progress: number | null;
  phase: string;
  created_at: number;
  started_at: number | null;
  ended_at: number | null;
  error: string | null;
  params: Record<string, unknown>;
  input_ids: string[];
  /** 只有 `GET /jobs/{id}` 会带完整日志；列表里的 state 不带。 */
  log?: string;
  cancel_requested: boolean;
  registered_at?: number | null;
}

export interface TtsTask {
  id: string;
  name: string;
  created_at: number;
  files: TtsFile[];
  jobs: TtsJob[];
  status: TtsTaskState | string;
}

export interface TtsModelFile {
  name: string;
  bytes: number | null;
  role: string;
}

export interface TtsSeparation {
  id: string;
  label: string;
  stems: string[];
  purpose?: string;
  purposes?: string[];
  architecture?: string;
  usage_hint?: string;
  size_bytes?: number | null;
  files?: TtsModelFile[];
}

export interface TtsVoice {
  id: string;
  label: string;
  index: boolean;
  reviewed?: boolean | null;
  inference_bytes?: number | null;
  training_bytes?: number | null;
  total_bytes?: number | null;
  files?: TtsModelFile[];
}

export interface TtsPretrained {
  id: string;
  label: string;
  sample_rate: number;
  architecture?: string | null;
  compatible?: boolean;
  f0?: boolean | null;
  builtin?: boolean;
  g_present?: boolean;
  d_present?: boolean;
  available?: boolean;
  files?: { g: string; d: string };
  directory?: string;
}

export interface TtsCapabilities {
  separation: TtsSeparation[];
  voice: TtsVoice[];
  pretrained: TtsPretrained[];
  f0_methods: string[];
  formats: string[];
  model_library_bytes?: number | null;
  disk_free_bytes?: number | null;
  min_free_bytes?: number;
  /** 新工作机明确上报；旧工作机没有这个字段，按不支持处理。 */
  model_downloads?: boolean;
  model_catalog_version?: number | null;
}

export interface TtsDownloadCatalogEntry {
  key: string;
  kind: 'separation' | 'pretrained';
  label: string;
  architecture?: string | null;
  sample_rate?: number | null;
  supported: boolean;
  reason?: string | null;
}

export interface TtsDownloadItem {
  id: string;
  kind: 'separation' | 'pretrained';
  catalog_key: string;
  label: string;
  status: 'queued' | 'downloading' | 'validating' | 'done' | 'error' | string;
  downloaded_bytes: number;
  total_bytes: number | null;
  error: string | null;
  attempts: number;
  created_at: number;
  updated_at: number;
  done_at: number | null;
}

export interface TtsDownloads {
  supported: boolean;
  worker_catalog_version?: number | null;
  items: TtsDownloadItem[];
  catalog: TtsDownloadCatalogEntry[];
}

export interface TtsWorker {
  online: boolean;
  active_job: string | null;
  gpu: Record<string, unknown> | null;
  capabilities: TtsCapabilities;
}

export interface TtsState {
  worker: TtsWorker;
  tasks: TtsTask[];
  staging: { used: number; limit: number };
}

export interface TtsJobBody {
  kind: TtsJobKind;
  input_ids: string[];
  params: Record<string, unknown>;
}

// ---------------- 目标流水线（阶段 1，契约见 .agent-tasks/.../phase1.md） ----------------
export type TtsGoal = 'train' | 'cover' | 'train_cover' | 'vocals' | 'custom';
export type TtsPreset = 'fast' | 'standard' | 'quality';
export type TtsStepKind =
  | 'separate_vocals' | 'remove_backing' | 'remove_reverb'
  | 'preview_clip' | 'convert' | 'mix'
  | 'extract_audio' | 'prepare_dataset' | 'dataset_review' | 'train'
  | 'checkpoint_compare' | 'register_checkpoint' | 'denoise';

export interface TtsRunStep {
  id: string;
  kind: TtsStepKind | string;
  status: string;
  params: Record<string, unknown>;
  input_ids: string[];
  output_ids: string[];
  job_id: string | null;
  error: string | null;
  /** 关卡结论：skip = 手动跳过，manual = 试听后确认，auto = 关卡关闭自动通过。 */
  decision?: string | null;
}

export interface TtsRun {
  id: string;
  task_id: string;
  target: TtsGoal | string;
  preset: TtsPreset | string;
  status: string;
  input_ids: string[];
  cover_input_id?: string;
  steps: TtsRunStep[];
  training_disk_bytes?: number | null;
  checkpoints?: {
    id: string;
    epoch: number;
    step: number;
    inference: TtsFile;
    index: TtsFile;
    g: TtsFile;
    d: TtsFile;
  }[];
  created_at: number;
  updated_at: number;
}

export type TtsParamType = 'number' | 'integer' | 'boolean' | 'model' | 'select' | 'string';

export interface TtsParamSpec {
  key: string;
  label: string;
  type: TtsParamType;
  default: string | number | boolean | null;
  min?: number | null;
  max?: number | null;
  choices?: (string | { value: string; label: string })[] | null;
  group?: string | null;
  arch?: string;
  level: 'common' | 'advanced';
  description?: string | null;
}

export type TtsParamSchema = Partial<Record<TtsStepKind, TtsParamSpec[]>>;

export interface TtsPipeline {
  runs: TtsRun[];
  /** 已归档的项目（task id）。 */
  archived: string[];
  schema: TtsParamSchema;
  /** 服务端预设：形状按 target/step 合并，页面只挑认识的部分应用。 */
  presets?: Record<string, unknown>;
}

export interface TtsRunBody {
  target: TtsGoal;
  preset: TtsPreset;
  input_ids: string[];
  cover_input_id?: string;
  steps?: TtsStepKind[];
  skip_steps: string[];
  gate_enabled: boolean;
  gates?: Partial<Record<'dataset_review' | 'checkpoint_compare' | 'preview_clip', boolean>>;
  params: Record<string, Record<string, unknown>>;
}

export interface TtsControlBody {
  action: 'pause' | 'resume' | 'cancel' | 'retry' | 'continue' | 'skip' | 'preview' | 'cleanup';
  step_id?: string;
  params?: Record<string, unknown>;
}

/** 大上传/下载不走 `createApi`（它只处理 JSON 与 FormData），这里保留裸 fetch：
 *  Cookie 仍然由浏览器自动携带，写操作照旧带 CSRF 头。 */
async function rawRequest(path: string, init: RequestInit = {}): Promise<Response> {
  let res: Response;
  try {
    res = await ownerFetch(`${BASE}/api${path}`, {
      credentials: 'same-origin',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      ...init,
    });
  } catch {
    throw new NetworkError();
  }
  if (res.ok) return res;
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  const body = (data && typeof data === 'object' ? data : {}) as { detail?: unknown; code?: unknown };
  throw new ApiError(
    res.status,
    typeof body.code === 'string' ? body.code : `http_${res.status}`,
    typeof body.detail === 'string' && body.detail ? body.detail : '请求失败',
  );
}

export function openAgentStream(path: string, body: Record<string, unknown>, signal: AbortSignal) {
  return rawRequest(path, {
    method: 'POST', signal, body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-GetMedia-CSRF': '1', Accept: 'text/event-stream' },
  });
}

export const ownerApi = {
  enter: () => Promise.allSettled([gateApi.request<OwnerConfig>('GET', '/v2/config/owner'), gateApi.me()]),
  /** 认证探针：匿名与非 owner 在边缘都被回成 404，只有 owner 能拿到 200。 */
  config: () => api.request<OwnerConfig>('GET', '/v2/config/owner'),
  me: () => api.me(),
  logout: () => api.logout(),

  // 概览页的 5 项运行上限（仅 admin 且 login_name=luckyrichor）。
  // 保存后服务端先落 limits.json、再就地更新运行中的配置，下一个请求就按新值算。
  limits: () => api.request<OwnerLimitsState>('GET', '/v2/admin/limits'),
  setLimits: (patch: Partial<OwnerLimits>) =>
    api.request<OwnerLimitsState>('PUT', '/v2/admin/limits', patch),

  // 权限管理（仅 admin）。改等级/改密码/停用都会吊销目标账号的全部会话。
  adminAccounts: (q: AdminAccountsQuery = {}) => {
    const p = new URLSearchParams();
    if (q.q) p.set('q', q.q);
    if (q.tier?.length) p.set('tier', q.tier.join(','));
    if (q.status) p.set('status', q.status);
    if (q.expiry) p.set('expiry', q.expiry);
    if (q.created_from != null) p.set('created_from', String(q.created_from));
    if (q.created_to != null) p.set('created_to', String(q.created_to));
    if (q.has_data != null) p.set('has_data', q.has_data ? '1' : '0');
    p.set('sort', q.sort ?? 'created_at');
    p.set('order', q.order ?? 'desc');
    p.set('page', String(q.page ?? 1));
    p.set('size', String(DEFAULT_TABLE_PAGE_SIZE));
    return api.request<AdminAccountPage>('GET', `/v2/admin/accounts?${p.toString()}`);
  },
  adminSetTier: (id: string, tier: 'free' | 'full', duration: '6m' | 'permanent' = '6m') =>
    api.request<{ ok: boolean; tier: Tier; tier_expires_at: number | null; revoked_sessions: number }>(
      'POST', `/v2/admin/accounts/${encodeURIComponent(id)}/tier`, { tier, duration }),
  /** 只改有效期（精确到秒）：`null` = 永久。不吊销会话，下一个请求就按新有效期算等级。 */
  adminSetExpiry: (id: string, expiresAt: number | null) =>
    api.request<{ ok: boolean; tier: Tier; tier_expires_at: number | null }>(
      'POST', `/v2/admin/accounts/${encodeURIComponent(id)}/expiry`, { expires_at: expiresAt }),
  adminResetPassword: (id: string, password: string) =>
    api.request<{ ok: boolean; revoked_sessions: number }>(
      'POST', `/v2/admin/accounts/${encodeURIComponent(id)}/password`, { password }),
  adminSetStatus: (id: string, status: 'disabled' | 'active') =>
    api.request<{ ok: boolean; status: string; revoked_sessions: number }>(
      'POST', `/v2/admin/accounts/${encodeURIComponent(id)}/status`, { status }),
  adminRestoreDeletion: (id: string) =>
    api.request<{ ok: boolean; status: string }>(
      'POST', `/v2/admin/accounts/${encodeURIComponent(id)}/restore-deletion`, {}),

  // 邀请码（仅 admin）：明文只在生成响应里出现一次
  adminCreateInvites: (count: number) =>
    api.request<{ codes: string[]; count: number; expires_at: number }>('POST', '/v2/admin/invites', { count }),
  /** `size` 只给"只要一个 total"的场合用（分段控件上的各状态数量）：传 1 就只回一条。 */
  adminInvites: (status = '', page = 1, size?: number) => {
    const p = new URLSearchParams({ page: String(page) });
    if (status) p.set('status', status);
    if (size) p.set('size', String(size));
    return api.request<InvitePage>('GET', `/v2/admin/invites?${p.toString()}`);
  },

  // 反馈邮件箱（5c）。注意这条通道跨账号读，只在 owner 级存在。
  feedbackPage: (q: FeedbackQuery = {}) => {
    const status = q.status ?? 'all';
    const limit = q.limit ?? 30;
    const offset = q.offset ?? 0;
    const p = new URLSearchParams({ status, limit: String(limit), offset: String(offset) });
    if (q.category) p.set('category', q.category);
    if (q.mail_state) p.set('mail_state', q.mail_state);
    if (q.has_image != null) p.set('has_image', q.has_image ? 'true' : 'false');
    if (q.has_contact != null) p.set('has_contact', q.has_contact ? 'true' : 'false');
    if (q.date_from != null) p.set('date_from', String(q.date_from));
    if (q.date_to != null) p.set('date_to', String(q.date_to));
    if (q.user_prefix) p.set('user_prefix', q.user_prefix);
    return api.request<FeedbackPage>('GET', `/v2/feedback?${p.toString()}`);
  },
  feedbackDetail: (id: string) => api.request<FeedbackDetail>('GET', `/v2/feedback/${encodeURIComponent(id)}`),
  feedbackStatus: (id: string, status: FeedbackStatus) =>
    api.request<{ id: string; status: FeedbackStatus }>('POST', `/v2/feedback/${encodeURIComponent(id)}/status`, { status }),

  // 媒体库（5c）：列表与单条都按当前登录账号取，不跨账号。
  probeMedia: async (id: number, signal?: AbortSignal) => {
    const response = await rawRequest(`/v2/media/${id}`, { headers: { Range: 'bytes=0-0' }, signal });
    await response.body?.cancel().catch(() => undefined);
  },
  // 服务端按 updated_seq 递增翻页，这里顺着游标走完，页面再按时间倒序展示。
  tracks: async (): Promise<Track[]> => {
    const all: Track[] = [];
    let cursor = 0;
    for (let page = 0; page < 20; page++) {
      const out = await api.request<{ items: Track[]; count: number }>(
        'GET',
        `/v2/tracks?since_seq=${cursor}&limit=500`,
      );
      all.push(...out.items);
      if (out.items.length < 500) break;
      const last = out.items[out.items.length - 1];
      if (!last) break;
      cursor = last.updated_seq;
    }
    return all;
  },
  track: (id: number) => api.request<Track>('GET', `/v2/tracks/${id}`),
  renameTrack: (id: number, title: string, seq: number) =>
    api.request<Track>('PATCH', `/v2/tracks/${id}?expected_seq=${seq}`, { title }),
  trackHistory: (id: number) => api.request<{ versions: { id: string; saved_at: number; bytes: number }[] }>(
    'GET', `/v2/tracks/${id}/history`,
  ),
  restoreTrackFile: (id: number, version: string, seq: number) => api.request<Track>(
    'POST', `/v2/tracks/${id}/history/${encodeURIComponent(version)}/restore?expected_seq=${seq}`,
  ),
  trackDevices: (id: number) => api.request<{ devices: {
    device: string; checked_at: number; content_matches: boolean | null;
  }[] }>('GET', `/v2/tracks/${id}/devices`),
  archiveTrack: (id: number, seq: number) =>
    api.request<Track>('POST', `/v2/tracks/${id}/archive?expected_seq=${seq}`),
  dropFile: (id: number, seq: number) => api.request<Track>('DELETE', `/v2/tracks/${id}/file?expected_seq=${seq}`),
  deleteTrack: (id: number, seq: number) =>
    api.request<{ ok: boolean; id: number; deleted: boolean }>('DELETE', `/v2/tracks/${id}?expected_seq=${seq}`),
  /** 建一条「导入」条目（只写元数据，不落盘）。同键已存在时 `created=false`，既有行不改。 */
  createTrack: (b: {
    media_type: MediaType; platform: string; video_id: string; title: string;
    uploader?: string | null; duration_sec?: number | null; source_url?: string | null; page?: number;
  }) => api.request<{ track: Track; created: boolean }>('POST', '/v2/tracks', b),
  /** 把原件传上去（multipart，落 `archive` 池）。同一个文件重复传是幂等的。 */
  uploadTrackFile: (id: number, file: File) => {
    const form = new FormData();
    // 显式给 filename：部分浏览器对 File 的 name 会带路径
    form.append('file', file, file.name);
    return api.request<Track>('POST', `/v2/tracks/${id}/file`, form);
  },

  // ---------- 裁剪（v25） ----------
  /** 提交一次裁剪。段是**保留**的部分，单位毫秒；服务端立刻返回任务号，切完再查。 */
  trim: (b: { source: TrimSource; segments: [number, number][]; precise: boolean;
              mode: TrimMode; title: string; formats: string[];
              expected_seq?: number; expected_file_revision?: string }) =>
    api.request<TrimJob>('POST', '/v2/trim', b),
  trimJobs: () => api.request<{ items: TrimJob[] }>('GET', '/v2/trim?limit=100'),
  saveTrimCopy: (id: number) => api.request<TrimJob>('POST', `/v2/trim/${id}/save-copy`),
  trimJob: (id: number) => api.request<TrimJob>('GET', `/v2/trim/${id}`),
  trims: (limit = 20) => api.request<{ items: TrimJob[] }>('GET', `/v2/trim?limit=${limit}`),
  cancelTrim: (id: number) =>
    api.request<{ ok: boolean; job: TrimJob }>('POST', `/v2/trim/${id}/cancel`),
  trimWaveform: (s: TrimSource, buckets = 1200) =>
    api.request<TrimWaveform>('GET', `/v2/trim/waveform?${trimQuery(s)}&buckets=${buckets}`),

  // ---------- 格式转换（v28） ----------
  convertCapabilities: () => api.request<ConvertCapabilities>('GET', '/v2/convert/capabilities'),
  convertList: (limit = 20) => api.request<{ items: ConvertJob[] }>('GET', `/v2/convert?limit=${limit}`),
  convertJob: (id: number) => api.request<ConvertJob>('GET', `/v2/convert/${id}`),
  convertCreate: (files: File[], formats: string[]) => {
    const form = new FormData();
    for (const file of files) form.append('files', file, file.name);
    form.append('formats', formats.join(','));
    return api.request<ConvertJob>('POST', '/v2/convert', form);
  },
  convertDownload: (id: number, files: string[]) =>
    rawRequest(`/v2/convert/${id}/download`, {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-GetMedia-CSRF': '1' },
      body: JSON.stringify({ files }),
    }),
  convertAck: (id: number, b: { receipt: string; size: number; sha256: string }) =>
    api.request<{ ok: boolean; deleted?: boolean; already?: boolean }>('POST', `/v2/convert/${id}/ack`,
      { kind: 'selection', ...b }),
  cancelConvert: (id: number) =>
    api.request<{ ok: boolean; job: ConvertJob }>('POST', `/v2/convert/${id}/cancel`),
  retryConvert: (id: number) => api.request<ConvertJob>('POST', `/v2/convert/${id}/retry`),

  // ---------- 提取（5d） ----------
  resolve: (text: string, media_type: MediaType) =>
    api.request<ResolvedMedia>('POST', '/v2/resolve', { text, media_type }),
  extract: (input: string, media_type: MediaType, storage: Storage, formats?: FormatKey[]) =>
    api.request<{ id: number; status: JobState }>('POST', '/v2/extract', {
      input, media_type, storage,
      // 不传 = 服务端按媒体类型给默认值（视频原样、音频 m4a）
      ...(formats?.length ? { formats } : {}),
    }),
  extractionJobs: async (limit = 50): Promise<ExtractionJob[]> =>
    (await api.request<{ jobs: ExtractionJob[] }>('GET', `/v2/extraction-jobs?limit=${limit}`)).jobs,

  // ---------- 批量提取（5d） ----------
  creatorLimits: () => api.request<{ max_items: number; max_start: number }>('GET', '/v2/creators/limits'),
  creatorPreview: (body: {
    url: string; platform?: string | null; mode: SelectionMode;
    n?: number | null; since?: string | null; until?: string | null; include_pinned?: boolean;
    start_n?: number | null; direction?: 'newer' | 'older' | null;
    /** 只影响「预计占用」按音频还是视频码率算，不影响选哪些作品 */
    media_type?: MediaType;
  }) => api.request<CreatorPreview>('POST', '/v2/creators/preview', body),
  createCreatorJob: (body: {
    url: string; platform?: string | null; mode: SelectionMode; n?: number | null;
    since?: string | null; until?: string | null; include_pinned?: boolean;
    start_n?: number | null; direction?: 'newer' | 'older' | null;
    storage: JobStorage; media_type: MediaType; formats?: FormatKey[];
    /** 用户当初填的原始内容（抖音号 / B 站号 / 链接），任务卡上用来交代「抓的是谁」 */
    source_input?: string;
  }) => api.request<CreatorJob>('POST', '/v2/creators/jobs', body),
  creatorJobs: async (): Promise<CreatorJob[]> =>
    (await api.request<{ jobs: CreatorJob[] }>('GET', '/v2/creators/jobs?limit=50')).jobs,
  creatorJob: (id: number) => api.request<CreatorJob>('GET', `/v2/creators/jobs/${id}`),
  /** 条目分页：`limit` 是每页条数（服务端允许 1–500），`offset` 从 0 起。 */
  creatorItems: (id: number, offset = 0, limit = 10, state?: ItemState, grouped = false) => {
    const st = state ? `&state=${state}` : '';
    return api.request<{ items: CreatorItem[]; pinned?: CreatorItem[]; total: number; limit: number; offset: number }>(
      'GET', `/v2/creators/jobs/${id}/items?limit=${limit}&offset=${offset}${st}${grouped ? '&grouped=true' : ''}`);
  },
  pauseJob: (id: number) => api.request<CreatorJob>('POST', `/v2/creators/jobs/${id}/pause`),
  resumeJob: (id: number) => api.request<CreatorJob>('POST', `/v2/creators/jobs/${id}/resume`),
  cancelJob: (id: number) => api.request<CreatorJob>('POST', `/v2/creators/jobs/${id}/cancel`),
  retryJob: (id: number) => api.request<{ job: CreatorJob }>('POST', `/v2/creators/jobs/${id}/retry`),
  /** 把被配额清掉的一条重新存回服务器（服务端先校验余量，再后台下载） */
  restoreCreatorItem: (id: number, videoId: string) =>
    api.request<CreatorItem>('POST', `/v2/creators/jobs/${id}/items/${encodeURIComponent(videoId)}/restore`),

  // ---------- 定时（5d） ----------
  schedules: async (): Promise<Schedule[]> =>
    (await api.request<{ schedules: Schedule[] }>('GET', '/v2/schedules')).schedules,
  createSchedule: (body: {
    name: string; platform: string; input: string; mode: SelectionMode; interval_minutes: number;
    n?: number | null; since?: string | null; until?: string | null;
    start_n?: number | null; direction?: 'newer' | 'older' | null;
    include_pinned?: boolean; storage: JobStorage; media_type: MediaType; formats?: FormatKey[];
  }) => api.request<Schedule>('POST', '/v2/schedules', body),
  patchSchedule: (id: number, body: {
    enabled?: boolean; interval_minutes?: number; name?: string;
    media_type?: MediaType; formats?: FormatKey[];
  }) =>
    api.request<Schedule>('PATCH', `/v2/schedules/${id}`, body),
  deleteSchedule: (id: number) => api.request<void>('DELETE', `/v2/schedules/${id}`),
  scheduleRuns: async (id: number): Promise<ScheduleRun[]> =>
    (await api.request<{ runs: ScheduleRun[] }>('GET', `/v2/schedules/${id}/runs`)).runs,
  runSchedule: (id: number) => api.request<{ scheduled: boolean }>('POST', `/v2/schedules/${id}/run-once`),

  // ---------- Agent（5d） ----------
  agentStatus: () => api.request<AgentStatus>('GET', '/v2/agent/status'),
  conversations: async (): Promise<Conversation[]> =>
    (await api.request<{ conversations: Conversation[] }>('GET', '/v2/agent/conversations')).conversations,
  conversation: (id: string) =>
    api.request<ConversationDetail>('GET', `/v2/agent/conversations/${encodeURIComponent(id)}`),
  agentSession: (id: string) =>
    api.request<ConversationDetail>('GET', `/v2/agent/sessions/${encodeURIComponent(id)}`),
  agentMode: (id: string, mode: AgentMode) =>
    api.request<{ mode: AgentMode }>('PUT', `/v2/agent/sessions/${encodeURIComponent(id)}/mode`, { mode }),
  agentAbort: (id: string) =>
    api.request<{ ok: boolean }>('POST', `/v2/agent/runs/${encodeURIComponent(id)}/abort`, {}),
  newConversation: (title: string) =>
    api.request<Conversation>('POST', '/v2/agent/conversations', { title }),
  renameConversation: (id: string, title: string) =>
    api.request<Conversation>('PATCH', `/v2/agent/conversations/${encodeURIComponent(id)}`, { title }),
  dropConversation: (id: string) =>
    api.request<void>('DELETE', `/v2/agent/conversations/${encodeURIComponent(id)}`),
  chat: (message: string, conversation_id?: string | null) =>
    api.request<ChatReply>('POST', '/v2/agent/chat', conversation_id ? { message, conversation_id } : { message }),
  // 模型与密钥：密钥只上传一次，之后只回 key_hint（后 4 位）
  agentAddKey: (body: { provider: string; base_url: string; api_key: string; label?: string; models?: string[] }) =>
    api.request<{ key: AgentKey; warning: string }>('POST', '/v2/agent/keys', body),
  agentDeleteKey: (id: number) => api.request<void>('DELETE', `/v2/agent/keys/${id}`),
  agentRefreshModels: (id: number) =>
    api.request<{ models: string[]; key: AgentKey }>('POST', `/v2/agent/keys/${id}/models`),
  agentSaveModels: (id: number, models: string[]) =>
    api.request<{ key: AgentKey }>('PUT', `/v2/agent/keys/${id}/models`, { models }),
  agentChooseModel: (body: { source: 'server' | 'own'; key_id?: number | null; model?: string }) =>
    api.request<{ selection: AgentStatus['selection'] }>('PUT', '/v2/agent/model', body),
  memories: async (): Promise<Memory[]> =>
    (await api.request<{ memories: Memory[] }>('GET', '/v2/memories')).memories,
  putMemory: (key: string, value: string) =>
    api.request<Memory>('PUT', `/v2/memories/${encodeURIComponent(key)}`, { value }),
  dropMemory: (key: string) => api.request<void>('DELETE', `/v2/memories/${encodeURIComponent(key)}`),

  // ---------- 平台授权（5e） ----------
  // 这里经手的只有"状态"和"会话号"；Cookie 文本只在提交那一刻穿过内存，不落地、不回显。
  platforms: () =>
    api.request<{ platforms: PlatformInfo[]; oauth_configured: boolean }>('GET', '/account/platforms'),
  bindings: () =>
    api.request<{ bindings: Binding[]; credentials: CredentialState[] }>('GET', '/account/platform-bindings'),
  // qr=服务端出码扫码；app=App 内网页登录（App 自己交 Cookie）；cookie=这里粘贴
  startAuth: (platform: string, method: 'qr' | 'app' | 'cookie') =>
    api.request<AuthSession>('POST', '/account/platform-auth/start', { platform, method }),
  authStatus: (session_id: string) =>
    api.request<AuthSession>('POST', '/account/platform-auth/status', { session_id }),
  qrPoll: (session_id: string) =>
    api.request<AuthSession>('POST', '/account/platform-auth/qr/poll', { session_id }),
  submitCookie: (session_id: string, cookie: string) =>
    api.request<{ platform: string; status: string }>('POST', '/account/platform-auth/cookie', { session_id, cookie }),
  cancelAuth: (session_id: string) =>
    api.request<{ session_id: string; status: string }>('POST', '/account/platform-auth/cancel', { session_id }),
  unbind: (platform: string) =>
    api.request<{ platform: string; unbound: boolean }>(
      'POST', `/account/platform-bindings/${encodeURIComponent(platform)}/unbind`),

  // ---------- 库维护（5e） ----------
  storage: () => api.request<StorageReport>('GET', '/v2/maintenance/storage'),
  pruneCache: () => api.request<{ rows: number; bytes: number }>('POST', '/v2/maintenance/prune-cache'),
  purgeOrphans: () => api.request<{ removed: number }>('POST', '/v2/maintenance/orphans'),
  diagnostics: async (limit = 50): Promise<DiagReport[]> =>
    (await api.request<{ reports: DiagReport[] }>('GET', `/v2/diagnostics/extractions?limit=${limit}`)).reports,
  diagLog: (id: number) => api.request<{ id: number; log: string }>('GET', `/v2/diagnostics/extractions/${id}/log`),

  // ---------- AI 视频重建（5f） ----------
  aiCapabilities: () => api.request<AiCapabilities>('GET', '/v2/recreations/capabilities'),
  recreations: async (): Promise<Recreation[]> =>
    (await api.request<{ recreations: Recreation[] }>('GET', '/v2/recreations')).recreations,
  recreation: (id: number) => api.request<Recreation>('GET', `/v2/recreations/${id}`),
  uploadRecreation: (file: File) => {
    const form = new FormData();
    form.append('file', file);
    return api.request<Recreation>('POST', '/v2/recreations/upload', form);
  },
  recreationFromTrack: (trackId: number) =>
    api.request<Recreation>('POST', `/v2/recreations/from-track/${trackId}`),
  setDescription: (id: number, description: string) =>
    api.request<Recreation>('PUT', `/v2/recreations/${id}/description`, { description }),
  analyze: (id: number) =>
    api.request<{ recreation_id: number; run_id: number; kind: RunKind; status: string }>(
      'POST', `/v2/recreations/${id}/analyze`),
  generate: (id: number) =>
    api.request<{ recreation_id: number; run_id: number; kind: RunKind; status: string }>(
      'POST', `/v2/recreations/${id}/generate`),
  cancelRun: (id: number, rid: number) =>
    api.request<{ run_id: number; status: string }>('POST', `/v2/recreations/${id}/runs/${rid}/cancel`),
  saveOutput: (id: number, rid: number) =>
    api.request<{ saved: boolean; bytes: number }>('POST', `/v2/recreations/${id}/runs/${rid}/save`),
  /** 保留期清理：dry_run 只统计；不给 days 用服务端配置的 14 天。 */
  gcAi: (opts: { days?: number; dryRun?: boolean } = {}) => {
    // 查询串写在 ? 之后（契约测试按 "?" 归一，路径部分必须是字面量）
    const q = new URLSearchParams({ dry_run: String(Boolean(opts.dryRun)) });
    if (opts.days) q.set('days', String(opts.days));
    return api.request<{ projects: number; freed_bytes: number; days: number; dry_run: boolean }>(
      'POST', `/v2/recreations/gc?${q}`);
  },

  // ---------- 语音合成（TTS，仅 admin 且 login_name=luckyrichor） ----------
  // `/access` 固定 204（即使功能未开启），供边缘做页面级 auth_request；
  // 其余接口未配置时统一 503，页面据此显示「未开通」而不是当成故障。
  ttsAccess: () => api.request<void>('GET', '/v2/tts/access'),
  ttsState: () => api.request<TtsState>('GET', '/v2/tts/state'),
  ttsDownloads: () => api.request<TtsDownloads>('GET', '/v2/tts/downloads'),
  ttsCreateDownload: (kind: 'separation' | 'pretrained', key: string) =>
    api.request<TtsDownloadItem>('POST', '/v2/tts/downloads', { kind, key }),
  ttsCreateTask: (name: string) =>
    api.request<TtsTask>('POST', '/v2/tts/tasks', { name }),
  ttsCreateJob: (taskId: string, body: TtsJobBody) =>
    api.request<TtsJob>('POST', `/v2/tts/tasks/${encodeURIComponent(taskId)}/jobs`, body),
  ttsJob: (jobId: string) =>
    api.request<TtsJob>('GET', `/v2/tts/jobs/${encodeURIComponent(jobId)}`),
  ttsCancelJob: (jobId: string) =>
    api.request<{ ok: boolean }>('POST', `/v2/tts/jobs/${encodeURIComponent(jobId)}/cancel`),
  ttsRegister: (jobId: string, name: string) =>
    api.request<{ ok: boolean }>('POST', `/v2/tts/jobs/${encodeURIComponent(jobId)}/register`, { name }),
  ttsRestore: (fileId: string) =>
    api.request<{ ok: boolean }>('POST', `/v2/tts/files/${encodeURIComponent(fileId)}/restore`),
  ttsAck: (fileId: string, size: number, sha256: string) =>
    api.request<{ ok: boolean }>('POST', `/v2/tts/files/${encodeURIComponent(fileId)}/ack`, { size, sha256 }),
  ttsDeleteTask: (taskId: string) =>
    api.request<{ ok: boolean }>('DELETE', `/v2/tts/tasks/${encodeURIComponent(taskId)}?confirm=true`),
  ttsDeleteFile: (fileId: string) =>
    api.request<{ ok: boolean }>('DELETE', `/v2/tts/files/${encodeURIComponent(fileId)}?confirm=true`),
  /** 原始字节上传：`name` 走查询串，body 就是文件本身（不是 multipart）。 */
  ttsUploadFile: async (taskId: string, file: File): Promise<TtsFile> => {
    const res = await rawRequest(
      `/v2/tts/tasks/${encodeURIComponent(taskId)}/files?name=${encodeURIComponent(file.name)}`,
      {
        method: 'PUT',
        body: file,
        headers: { 'X-GetMedia-CSRF': '1', 'Content-Type': 'application/octet-stream' },
      },
    );
    return (await res.json()) as TtsFile;
  },
  /** 原始字节下载：调用方负责校验 sha256、落盘与 ack。 */
  ttsDownload: (fileId: string) =>
    rawRequest(`/v2/tts/files/${encodeURIComponent(fileId)}/download`),

  // ---------- 目标流水线（阶段 1） ----------
  ttsPipeline: () => api.request<TtsPipeline>('GET', '/v2/tts/pipeline'),
  ttsRun: (runId: string) =>
    api.request<TtsRun>('GET', `/v2/tts/runs/${encodeURIComponent(runId)}`),
  /** 只会在这里真正创建 Run；向导里的草稿不碰服务端。 */
  ttsCreateRun: (taskId: string, body: TtsRunBody) =>
    api.request<TtsRun>('POST', `/v2/tts/tasks/${encodeURIComponent(taskId)}/runs`, body),
  ttsArchiveTask: (taskId: string, archived: boolean) =>
    api.request<{ ok: boolean }>('POST', `/v2/tts/tasks/${encodeURIComponent(taskId)}/archive`, { archived }),
  ttsControlRun: (runId: string, body: TtsControlBody) =>
    api.request<TtsRun>('POST', `/v2/tts/runs/${encodeURIComponent(runId)}/control`, body),
};

/** 试听：经鉴权的可 Range 音频流，不会消费暂存、不发 ACK。 */
export const ttsFilePreviewUrl = (fileId: string) =>
  `${BASE}/api/v2/tts/files/${encodeURIComponent(fileId)}/preview`;

/** AI 产物与源视频：直接交给 `<video>` 播，不经过 fetch。 */
export const recreationVideoUrl = (id: number, rid: number) => `${BASE}/api/v2/recreations/${id}/runs/${rid}/video`;
export const recreationSourceUrl = (id: number) => `${BASE}/api/v2/recreations/${id}/source`;

export type { Me };
