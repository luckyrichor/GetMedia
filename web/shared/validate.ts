/**
 * 登录名与密码的前端提示校验。规则与服务端 server/getmedia/names.py 一致，
 * 但**只是体验上的提前提示**：服务端才是权威，前端校验通过不代表一定被接受。
 */

/** NFKC 规范化 + 去首尾空白 + 转小写（与服务端同一规则，全角字母会归一）。 */
export function normalizeLoginName(raw: string): string {
  return raw.normalize('NFKC').trim().toLowerCase();
}

export function loginNameProblem(norm: string): string | null {
  if (!/^[a-z0-9_-]{3,32}$/.test(norm)) return '登录名需为 3–32 位小写字母、数字、下划线或连字符';
  const digits = norm.replace(/[-_]/g, '');
  if (/^\d+$/.test(digits) && digits.length >= 7) return '登录名不能是手机号或纯长数字';
  return null;
}

export function passwordProblem(password: string, normName: string): string | null {
  // 服务端按字符数计长度（Python len），这里用码点数保持一致
  const n = [...password].length;
  if (n < 8 || n > 128) return '密码长度需为 8–128 位';
  if (password.includes('\u0000')) return '密码包含不允许的字符';
  if (normalizeLoginName(password) === normName) return '密码不能与登录名相同';
  return null;
}

/** 与 server/getmedia/tts.py 的 validate_task_name 同一套白名单：
 * 各语种文字、数字、组合记号、ASCII 空格、连字符、下划线和常见中点。
 * 不做裁剪或替换——坏名字直接报错，避免前后端对同一个输入理解不同。 */
const TASK_NAME_MAX = 120;
const TASK_NAME_DOTS = new Set(['·', '・', '‧', '•', '･', '⋅']);

export function taskNameProblem(name: string): string | null {
  if (!name) return '先给任务起个名字。';
  if ([...name].length > TASK_NAME_MAX) return '任务名最多 120 个字符。';
  if (name !== name.trim()) return '任务名首尾不能有空白。';
  let hasText = false;
  for (const ch of name) {
    if (/[\p{L}\p{N}]/u.test(ch)) {
      hasText = true;
      continue;
    }
    if (/\p{M}/u.test(ch)) continue;
    if (ch === ' ' || ch === '-' || ch === '_' || TASK_NAME_DOTS.has(ch)) continue;
    return '任务名只能包含文字、数字、空格、连字符、下划线和中点。';
  }
  return hasText ? null : '任务名不能只有符号或空格。';
}

/** 恢复码显示用：16 位 base32，4 位一组。输入时容忍空格、连字符与大小写。 */
export function cleanRecoveryCode(raw: string): string {
  return raw.replace(/[\s-]+/g, '').toUpperCase();
}

export function formatRecoveryCode(code: string): string {
  const c = cleanRecoveryCode(code);
  return c.replace(/(.{4})(?=.)/g, '$1-');
}
