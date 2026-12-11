/** 严格解析策略推送时间，不静默丢弃超过上限的时段。 */
export function parsePushTimes(raw: string): string[] | null {
  const times = new Set<string>();
  for (const part of raw.split(/[,，;；\s]+/).filter(Boolean)) {
    const m = /^(\d{1,2}):(\d{2})$/.exec(part);
    if (!m || Number(m[1]) > 23 || Number(m[2]) > 59) return null;
    times.add(`${m[1].padStart(2, '0')}:${m[2]}`);
  }
  return times.size > 12 ? null : [...times].sort();
}
