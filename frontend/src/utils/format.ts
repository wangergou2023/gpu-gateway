export function fmtGB(mib: number): string {
  return (mib / 1024).toFixed(1) + ' GB'
}

export function fmtMiB(mib: number): string {
  return Math.round(mib).toLocaleString('en-US') + ' MiB'
}

export function pad2(n: number): string {
  return String(n).padStart(2, '0')
}

export function fmtClock(ts: number): string {
  const d = new Date(ts)
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
}

export function fmtShortTime(ts: number): string {
  const d = new Date(ts)
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`
}

/** 秒 -> "3:12" / "48s" */
export function fmtDur(sec: number): string {
  const s = Math.max(0, Math.round(sec))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  const rest = s % 60
  return `${m}:${pad2(rest)}`
}

/** 秒 -> "2h 14m" */
export function fmtUptime(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  if (d > 0) return `${d}d ${h}h`
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

export function fmtLatency(ms: number): string {
  return ms > 0 ? `${ms} ms` : '—'
}
