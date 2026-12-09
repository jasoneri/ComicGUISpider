import mobileIspIconSrc from '../../../assets/img/icons/isp/mobile.png'
import telecomIspIconSrc from '../../../assets/img/icons/isp/telecom.png'
import unicomIspIconSrc from '../../../assets/img/icons/isp/unicom.png'
import copySiteAvatarSrc from '../../../assets/img/icons/website/copy.png'
import dm5SiteAvatarSrc from '../../../assets/img/icons/website/dm5.png'
import ehentaiSiteAvatarSrc from '../../../assets/img/icons/website/ehentai.png'
import hcomicSiteAvatarSrc from '../../../assets/img/icons/website/hcomic.png'
import hitomiSiteAvatarSrc from '../../../assets/img/icons/website/hitomi.png'
import jestfulSiteAvatarSrc from '../../../assets/img/icons/website/jf.svg'
import jmSiteAvatarSrc from '../../../assets/img/icons/website/jm.png'
import mangabzSiteAvatarSrc from '../../../assets/img/icons/website/mangabz.png'
import manhuaguiSiteAvatarSrc from '../../../assets/img/icons/website/mhg.png'
import nhentaiSiteAvatarSrc from '../../../assets/img/icons/website/nhentai.svg'
import wnacgSiteAvatarSrc from '../../../assets/img/icons/website/wnacg.png'

export type MonitorBoardLocale = 'zh' | 'en'

export type MonitorBoardIspKey = 'telecom' | 'mobile' | 'unicom'

export type MonitorBoardVotes = {
  up: number
  neutral: number
  down: number
}

export type MonitorBoardVoteKey = keyof MonitorBoardVotes

export type MonitorBoardVoteMatrixKey = `${MonitorBoardVoteKey}-${MonitorBoardIspKey}`

export type MonitorBoardVoteMatrix = Record<MonitorBoardVoteMatrixKey, number>

export type MonitorBoardUptimes = MonitorBoardVoteMatrix[]

export type MonitorBoardSite = {
  id: string
  name: string
  href: string
  avatarSrc: string
}

export type MonitorBoardIsp = {
  id: MonitorBoardIspKey
  name: string
  iconSrc: string
}

export type MonitorBoardLastVote = {
  action: MonitorBoardVoteKey
  state_isp: MonitorBoardIspKey
  at: string
}

export type MonitorBoardStagedVoteCandidate = {
  action: MonitorBoardVoteKey
  state_isp?: MonitorBoardIspKey
  completedAt: string
}

export type MonitorBoardChartSeries = {
  key: MonitorBoardVoteKey
  linePath: string
  isFlat: boolean
  layerIndex: number
}

export const MONITOR_CHART_MIN_VALUE = 0
export const MONITOR_CHART_EMA_DECAY = 0.75
export const MONITOR_LAST_VOTE_MAX_AGE_MS = 48 * 60 * 60 * 1000
export const MONITOR_LAST_VOTE_MAX_FUTURE_SKEW_MS = 10 * 60 * 1000

export type MonitorBoardLiveStatus = {
  uptimes: MonitorBoardUptimes
  votes: MonitorBoardVoteMatrix
  lastVote?: MonitorBoardLastVote
}

export type MonitorBoardStatusMap = Partial<Record<string, MonitorBoardLiveStatus>>

export type MonitorBoardRuntimeData = {
  resetDate: string
  resetStartedAt: string
  statusMap: Record<string, MonitorBoardLiveStatus>
}

export const needProxySites: readonly string[] = [
  'copy-manga',
  'ehentai',
  'h-comic',
  'nhentai',
  'manhuagui',
]

export const monitorBoardSites: MonitorBoardSite[] = [
  {
    id: 'copy-manga',
    name: '拷贝漫画',
    href: 'https://www.2026copy.com/',
    avatarSrc: copySiteAvatarSrc,
  },
  {
    id: 'mangabz',
    name: 'Māngabz',
    href: 'https://mangabz.com',
    avatarSrc: mangabzSiteAvatarSrc,
  },
  {
    id: '18comic',
    name: '18comic',
    href: 'https://18comic.vip/',
    avatarSrc: jmSiteAvatarSrc,
  },
  {
    id: 'wnacg',
    name: 'wnacg',
    href: 'https://www.wnacg.com/',
    avatarSrc: wnacgSiteAvatarSrc,
  },
  {
    id: 'ehentai',
    name: 'E-Hentai',
    href: 'https://exhentai.org/',
    avatarSrc: ehentaiSiteAvatarSrc,
  },
  {
    id: 'hitomi',
    name: 'Hitomi',
    href: 'https://hitomi.la/',
    avatarSrc: hitomiSiteAvatarSrc,
  },
  {
    id: 'h-comic',
    name: 'H-Comic',
    href: 'https://h-comic.com/',
    avatarSrc: hcomicSiteAvatarSrc,
  },
  {
    id: 'nhentai',
    name: 'Nhentai',
    href: 'https://nhentai.net/',
    avatarSrc: nhentaiSiteAvatarSrc,
  },
  {
    id: 'jestful',
    name: 'jestful',
    href: 'https://jestful.net/',
    avatarSrc: jestfulSiteAvatarSrc,
  },
  {
    id: 'manhuagui',
    name: '漫画柜',
    href: 'https://www.manhuagui.com/',
    avatarSrc: manhuaguiSiteAvatarSrc,
  },
  {
    id: 'dm5',
    name: 'dm5',
    href: 'https://tel.dm5.com/',
    avatarSrc: dm5SiteAvatarSrc,
  }
]

export const monitorBoardSiteNamesEn: Partial<Record<string, string>> = {
  'copy-manga': 'CopyManga',
  manhuagui: 'Manhuagui',
}

export function getMonitorBoardSiteName(
  site: MonitorBoardSite,
  locale: MonitorBoardLocale = 'zh',
): string {
  if (locale === 'en') {
    return monitorBoardSiteNamesEn[site.id] ?? site.name
  }
  return site.name
}

export const monitorBoardVoteKeys: MonitorBoardVoteKey[] = ['up', 'neutral', 'down']

export const monitorBoardIspKeys: MonitorBoardIspKey[] = ['telecom', 'mobile', 'unicom']

export const monitorBoardVoteMatrixKeys: MonitorBoardVoteMatrixKey[] = monitorBoardVoteKeys.flatMap((voteKey) => (
  monitorBoardIspKeys.map((ispKey) => `${voteKey}-${ispKey}` as MonitorBoardVoteMatrixKey)
))

export const monitorBoardIsps: MonitorBoardIsp[] = [
  {
    id: 'telecom',
    name: 'Telecom',
    iconSrc: telecomIspIconSrc,
  },
  {
    id: 'mobile',
    name: 'Mobile',
    iconSrc: mobileIspIconSrc,
  },
  {
    id: 'unicom',
    name: 'Unicom',
    iconSrc: unicomIspIconSrc,
  },
]

export const monitorBoardCopy = {
  zh: {
    title: '站点状态',
    syncing: '远端同步中',
    syncFailed: '远端同步失败',
    submitting: '提交中',
    submitSuccess: '已提交',
    submitFailed: '提交失败',
    retryHint: '请稍后重试',
    distribution: '社区反馈分布',
    lastVote: '最新反馈',
  },
  en: {
    title: 'Site Status',
    syncing: 'syncing',
    syncFailed: 'sync failed',
    submitting: 'submitting',
    submitSuccess: 'submitted',
    submitFailed: 'submit failed',
    retryHint: 'retry later',
    distribution: 'Community signal distribution',
    lastVote: 'latest',
  },
} as const

export function createEmptyMonitorBoardVoteMatrix(): MonitorBoardVoteMatrix {
  return Object.fromEntries(
    monitorBoardVoteMatrixKeys.map((key) => [key, 0]),
  ) as MonitorBoardVoteMatrix
}

export function getMonitorBoardVoteMatrixKey(
  voteKey: MonitorBoardVoteKey,
  ispKey: MonitorBoardIspKey,
): MonitorBoardVoteMatrixKey {
  return `${voteKey}-${ispKey}` as MonitorBoardVoteMatrixKey
}

export function getMonitorBoardVoteMatrixCell(
  votes: MonitorBoardVoteMatrix,
  voteKey: MonitorBoardVoteKey,
  ispKey: MonitorBoardIspKey,
): number {
  return votes[getMonitorBoardVoteMatrixKey(voteKey, ispKey)]
}

export function sumMonitorBoardVoteMatrixByVote(votes: MonitorBoardVoteMatrix): MonitorBoardVotes {
  return Object.fromEntries(
    monitorBoardVoteKeys.map((voteKey) => [
      voteKey,
      monitorBoardIspKeys.reduce((total, ispKey) => (
        total + getMonitorBoardVoteMatrixCell(votes, voteKey, ispKey)
      ), 0),
    ]),
  ) as MonitorBoardVotes
}

export function sumMonitorBoardVoteMatrixTotal(votes: MonitorBoardVoteMatrix): number {
  return monitorBoardVoteMatrixKeys.reduce((total, key) => total + votes[key], 0)
}

export const emptyMonitorBoardLiveStatus: MonitorBoardLiveStatus = {
  uptimes: [],
  votes: createEmptyMonitorBoardVoteMatrix(),
}

export function createEmptyMonitorBoardRuntimeData(
  resetDate = '---- ~',
  resetStartedAt = 'default',
): MonitorBoardRuntimeData {
  return {
    resetDate,
    resetStartedAt,
    statusMap: {},
  }
}

export function parseMonitorBoardTimestampMs(value: unknown): number | null {
  if (typeof value !== 'string') {
    return null
  }
  const trimmed = value.trim()
  if (trimmed === '') {
    return null
  }
  const parsed = Date.parse(trimmed)
  return Number.isFinite(parsed) ? parsed : null
}

export function isMonitorBoardTimestampFresh(
  atMs: number,
  nowMs: number,
  maxAgeMs = MONITOR_LAST_VOTE_MAX_AGE_MS,
  maxFutureSkewMs = MONITOR_LAST_VOTE_MAX_FUTURE_SKEW_MS,
): boolean {
  if (!Number.isFinite(atMs) || !Number.isFinite(nowMs)) {
    return false
  }
  const ageMs = nowMs - atMs
  return ageMs >= -maxFutureSkewMs && ageMs <= maxAgeMs
}

export function resolveMonitorBoardLastVote(
  remote: MonitorBoardLastVote | undefined,
  staged: MonitorBoardStagedVoteCandidate | undefined,
  nowMs: number,
): MonitorBoardLastVote | null {
  const remoteMs = remote
    && monitorBoardVoteKeys.includes(remote.action)
    && monitorBoardIspKeys.includes(remote.state_isp)
    ? parseMonitorBoardTimestampMs(remote.at)
    : null
  const validRemote = remote && remoteMs !== null && isMonitorBoardTimestampFresh(remoteMs, nowMs)
    ? {
        vote: { action: remote.action, state_isp: remote.state_isp, at: remote.at.trim() },
        atMs: remoteMs,
      }
    : null

  const stagedIsp = staged?.state_isp
  const stagedMs = staged
    && monitorBoardVoteKeys.includes(staged.action)
    && stagedIsp !== undefined
    && monitorBoardIspKeys.includes(stagedIsp)
    ? parseMonitorBoardTimestampMs(staged.completedAt)
    : null
  const validStaged = staged && stagedIsp && stagedMs !== null && isMonitorBoardTimestampFresh(stagedMs, nowMs)
    ? {
        vote: { action: staged.action, state_isp: stagedIsp, at: staged.completedAt.trim() },
        atMs: stagedMs,
      }
    : null

  if (validStaged && validRemote) {
    return validStaged.atMs >= validRemote.atMs ? validStaged.vote : validRemote.vote
  }

  return validStaged?.vote ?? validRemote?.vote ?? null
}

export function formatMonitorBoardLastVoteTitle(
  lastVote: MonitorBoardLastVote,
  locale: MonitorBoardLocale,
): string {
  const voteLabel = locale === 'zh'
    ? { up: '可用', neutral: '波动', down: '故障' }[lastVote.action]
    : { up: 'up', neutral: 'neutral', down: 'down' }[lastVote.action]
  const atMs = parseMonitorBoardTimestampMs(lastVote.at)
  if (atMs === null) {
    return voteLabel
  }
  const formattedTime = new Date(atMs).toLocaleString(locale === 'zh' ? 'zh-CN' : 'en-US', {
    hour12: false,
  })
  return `${voteLabel} · ${formattedTime}`
}

export function buildMonitorChartLinePath(
  values: readonly number[],
  chartMax: number,
  width = 112,
  height = 40,
  padding = 4,
): string {
  const safePadding = typeof padding === 'number' && Number.isFinite(padding) && padding >= 0 ? padding : 4
  const safeWidth = typeof width === 'number' && Number.isFinite(width) && width > safePadding * 2 ? width : 112
  const safeHeight = typeof height === 'number' && Number.isFinite(height) && height > safePadding * 2 ? height : 40
  const ceiling = safePadding
  const floor = safeHeight - safePadding
  const usableHeight = Math.max(floor - ceiling, 1)

  const sanitized = values.map((raw) => (
    typeof raw === 'number' && Number.isFinite(raw)
      ? Math.max(raw, MONITOR_CHART_MIN_VALUE)
      : MONITOR_CHART_MIN_VALUE
  ))
  const chartValues = sanitized.length === 0
    ? [MONITOR_CHART_MIN_VALUE, MONITOR_CHART_MIN_VALUE]
    : sanitized.length === 1
      ? [sanitized[0], sanitized[0]]
      : sanitized

  const safeMax = typeof chartMax === 'number' && Number.isFinite(chartMax)
    ? chartMax
    : MONITOR_CHART_MIN_VALUE
  const rawSpan = safeMax - MONITOR_CHART_MIN_VALUE
  const span = rawSpan > 0 ? rawSpan : 1
  const step = (safeWidth - safePadding * 2) / Math.max(chartValues.length - 1, 1)

  const points = chartValues.map((value, index) => {
    const x = safePadding + step * index
    const normalized = Math.min(1, Math.max(0, (value - MONITOR_CHART_MIN_VALUE) / span))
    const rawY = floor - normalized * usableHeight
    const clampedY = Math.min(floor, Math.max(ceiling, rawY))
    return {
      x: Number(x.toFixed(2)),
      y: Number(clampedY.toFixed(2)),
    }
  })

  const pointCount = points.length
  const segCount = pointCount - 1
  const slopes = new Array<number>(segCount)
  for (let k = 0; k < segCount; k++) {
    const deltaX = points[k + 1].x - points[k].x
    const deltaY = points[k + 1].y - points[k].y
    const safeDx = deltaX > 0 ? deltaX : 1
    // Snap asymptotic sub-pixel EMA drift (< 0.08px) to flat zero slope so
    // decayed zero-runs stay straight without micro-ripples.
    slopes[k] = Math.abs(deltaY) < 0.08 ? 0 : deltaY / safeDx
  }

  // Fritsch-Carlson monotone cubic Hermite tangents: guarantees zero Bezier
  // overshoot beyond [min(p0.y, p1.y), max(p0.y, p1.y)] subset of [ceiling, floor]
  // and C1-smooth horizontal transitions into and out of flat segments.
  const tangents = new Array<number>(pointCount).fill(0)
  tangents[0] = slopes[0]
  tangents[pointCount - 1] = slopes[segCount - 1]
  for (let k = 1; k < segCount; k++) {
    const prevSlope = slopes[k - 1]
    const nextSlope = slopes[k]
    if (prevSlope === 0 || nextSlope === 0 || (prevSlope > 0) !== (nextSlope > 0)) {
      tangents[k] = 0
    } else {
      tangents[k] = (prevSlope + nextSlope) / 2
    }
  }

  for (let k = 0; k < segCount; k++) {
    const slope = slopes[k]
    if (slope === 0) {
      tangents[k] = 0
      tangents[k + 1] = 0
      continue
    }
    const alpha = tangents[k] / slope
    const beta = tangents[k + 1] / slope
    const norm = Math.hypot(alpha, beta)
    if (norm > 3) {
      const tau = 3 / norm
      tangents[k] = tau * alpha * slope
      tangents[k + 1] = tau * beta * slope
    }
  }

  const segments: string[] = [`M ${points[0].x} ${points[0].y}`]
  for (let k = 0; k < segCount; k++) {
    const p0 = points[k]
    const p1 = points[k + 1]
    if (p0.y === p1.y || (slopes[k] === 0 && tangents[k] === 0 && tangents[k + 1] === 0)) {
      segments.push(`L ${p1.x} ${p1.y}`)
      continue
    }

    const segDx = p1.x - p0.x
    const minY = Math.min(p0.y, p1.y)
    const maxY = Math.max(p0.y, p1.y)
    const control1X = p0.x + segDx / 3
    const control2X = p1.x - segDx / 3
    const control1Y = Math.min(maxY, Math.max(minY, p0.y + (tangents[k] * segDx) / 3))
    const control2Y = Math.min(maxY, Math.max(minY, p1.y - (tangents[k + 1] * segDx) / 3))
    segments.push(
      `C ${Number(control1X.toFixed(2))} ${Number(control1Y.toFixed(2))} `
      + `${Number(control2X.toFixed(2))} ${Number(control2Y.toFixed(2))} `
      + `${p1.x} ${p1.y}`,
    )
  }

  return segments.join(' ')
}

function safeFiniteVoteCount(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) ? Math.max(0, value) : 0
}

export function buildMonitorChartSeries(cumulativeUptimes: MonitorBoardUptimes): MonitorBoardChartSeries[] {
  const flatFloorPath = buildMonitorChartLinePath([0, 0], 1)
  if (!Array.isArray(cumulativeUptimes) || cumulativeUptimes.length < 2) {
    return [{
      key: 'up',
      linePath: flatFloorPath,
      isFlat: true,
      layerIndex: 0,
    }]
  }

  const cumulativeVotes = cumulativeUptimes.map((sample) => sumMonitorBoardVoteMatrixByVote(sample))
  const intervalCount = cumulativeVotes.length - 1
  let prev = cumulativeVotes[0]
  const rawEmaSamples: MonitorBoardVotes[] = new Array(intervalCount)
  let emaUp = 0
  let emaNeutral = 0
  let emaDown = 0

  for (let i = 0; i < intervalCount; i++) {
    const curr = cumulativeVotes[i + 1]
    const diffUp = Math.max(0, safeFiniteVoteCount(curr.up) - safeFiniteVoteCount(prev.up))
    const diffNeutral = Math.max(0, safeFiniteVoteCount(curr.neutral) - safeFiniteVoteCount(prev.neutral))
    const diffDown = Math.max(0, safeFiniteVoteCount(curr.down) - safeFiniteVoteCount(prev.down))
    prev = curr

    emaUp = emaUp * MONITOR_CHART_EMA_DECAY + diffUp
    emaNeutral = emaNeutral * MONITOR_CHART_EMA_DECAY + diffNeutral
    emaDown = emaDown * MONITOR_CHART_EMA_DECAY + diffDown

    rawEmaSamples[i] = { up: emaUp, neutral: emaNeutral, down: emaDown }
  }

  // With only 2 cumulative snapshots (1 interval), prepend a zero origin so a
  // single active interval rises from baseline instead of drawing a flat ceiling line.
  const emaSamples = rawEmaSamples.length === 1
    ? [{ up: 0, neutral: 0, down: 0 }, rawEmaSamples[0]]
    : rawEmaSamples

  const latestSample = emaSamples[emaSamples.length - 1]
  const orderedKeys = [...monitorBoardVoteKeys].sort((leftKey, rightKey) => {
    const valueDelta = latestSample[leftKey] - latestSample[rightKey]
    if (valueDelta !== 0) {
      return valueDelta
    }
    return monitorBoardVoteKeys.indexOf(leftKey) - monitorBoardVoteKeys.indexOf(rightKey)
  })

  const activeSeries: MonitorBoardChartSeries[] = []
  let hasFlatBaseline = false

  orderedKeys.forEach((key, index) => {
    const samples = emaSamples.map((sample) => sample[key])
    const peak = Math.max(...samples)
    const allZero = !Number.isFinite(peak) || peak <= 0
    if (allZero) {
      if (!hasFlatBaseline) {
        hasFlatBaseline = true
        activeSeries.unshift({
          key,
          linePath: flatFloorPath,
          isFlat: true,
          layerIndex: 0,
        })
      }
      return
    }

    activeSeries.push({
      key,
      linePath: buildMonitorChartLinePath(samples, peak),
      isFlat: false,
      layerIndex: index,
    })
  })

  return activeSeries.map((series, idx) => ({
    ...series,
    layerIndex: idx,
  }))
}
