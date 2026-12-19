import type {
  MonitorBoardIspKey,
  MonitorBoardLastVote,
  MonitorBoardLiveStatus,
  MonitorBoardRuntimeData,
  MonitorBoardUptimes,
  MonitorBoardVoteMatrix,
  MonitorBoardVoteKey,
} from './monitorStatusBoardSource'
import {
  createEmptyMonitorBoardVoteMatrix,
  monitorBoardIspKeys,
  monitorBoardVoteMatrixKeys,
  parseMonitorBoardTimestampMs,
} from './monitorStatusBoardSource'
import { normalizeMonitorApiBaseUrl } from '../../shared/urls'

export type MonitorBoardVoteSubmission = {
  siteId: string
  action: MonitorBoardVoteKey
  state_isp: MonitorBoardIspKey
  delta: number
}

export type MonitorBoardRequestOptions = {
  signal?: AbortSignal
  timeoutMs?: number
}

const DEFAULT_MONITOR_REQUEST_TIMEOUT_MS = 15_000

export class MonitorBoardApiError extends Error {
  readonly status: number

  constructor(message: string, status = 500) {
    super(message)
    this.name = 'MonitorBoardApiError'
    this.status = status
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function isVoteKey(value: unknown): value is MonitorBoardVoteKey {
  return value === 'up' || value === 'neutral' || value === 'down'
}

function isIspKey(value: unknown): value is MonitorBoardIspKey {
  return typeof value === 'string' && monitorBoardIspKeys.includes(value as MonitorBoardIspKey)
}

function readJsonErrorMessage(payload: unknown, fallback: string): string {
  if (!isRecord(payload)) {
    return fallback
  }

  const message = payload.message
  return typeof message === 'string' && message.trim() !== '' ? message : fallback
}

function normalizeVotes(value: unknown): MonitorBoardVoteMatrix {
  if (value === undefined || value === null) {
    return createEmptyMonitorBoardVoteMatrix()
  }
  if (!isRecord(value)) {
    throw new TypeError('Monitor board votes payload must be an object.')
  }

  return Object.fromEntries(
    monitorBoardVoteMatrixKeys.map((key) => {
      const entry = value[key]
      if (entry === undefined || entry === null) {
        return [key, 0]
      }
      if (typeof entry !== 'number' || !Number.isFinite(entry)) {
        throw new TypeError(`Monitor board votes payload must contain finite numeric ${key} field.`)
      }
      return [key, Math.max(0, entry)]
    }),
  ) as MonitorBoardVoteMatrix
}

function normalizeUptimes(value: unknown): MonitorBoardUptimes {
  if (value === undefined || value === null) {
    return []
  }
  if (!Array.isArray(value)) {
    throw new TypeError('Monitor board uptimes payload must be an array of vote snapshots.')
  }

  const snapshots: MonitorBoardUptimes = []
  for (const entry of value) {
    if (entry === undefined || entry === null) {
      continue
    }
    snapshots.push(normalizeVotes(entry))
  }
  return snapshots
}

export function normalizeMonitorBoardLastVote(value: unknown): MonitorBoardLastVote | undefined {
  if (!isRecord(value)) {
    return undefined
  }

  const { action, state_isp, at } = value
  if (!isVoteKey(action) || !isIspKey(state_isp) || typeof at !== 'string') {
    return undefined
  }

  const trimmedAt = at.trim()
  if (trimmedAt === '' || parseMonitorBoardTimestampMs(trimmedAt) === null) {
    return undefined
  }

  return { action, state_isp, at: trimmedAt }
}

export function normalizeMonitorBoardLiveStatus(value: unknown): MonitorBoardLiveStatus {
  if (!isRecord(value)) {
    throw new TypeError('Monitor board live status payload must be an object.')
  }

  const status: MonitorBoardLiveStatus = {
    uptimes: normalizeUptimes(value.uptimes),
    votes: normalizeVotes(value.votes),
  }
  const lastVote = normalizeMonitorBoardLastVote(value.lastVote)
  if (lastVote !== undefined) {
    status.lastVote = lastVote
  }
  return status
}

export function normalizeMonitorBoardRuntimeData(value: unknown): MonitorBoardRuntimeData {
  if (!isRecord(value)) {
    throw new TypeError('Monitor board runtime payload must be an object.')
  }

  const resetDate = value.resetDate
  const resetStartedAt = value.resetStartedAt
  if (typeof resetDate !== 'string' || resetDate.trim() === '') {
    throw new TypeError('Monitor board runtime payload requires a non-empty resetDate string.')
  }
  if (typeof resetStartedAt !== 'string' || resetStartedAt.trim() === '') {
    throw new TypeError('Monitor board runtime payload requires a non-empty resetStartedAt string.')
  }

  const statusMap = value.statusMap
  if (!isRecord(statusMap)) {
    throw new TypeError('Monitor board runtime payload requires an object statusMap.')
  }

  const normalizedEntries: Array<[string, MonitorBoardLiveStatus]> = []
  let firstError: unknown = null
  let nonNullEntryCount = 0

  for (const [siteId, liveStatus] of Object.entries(statusMap)) {
    if (liveStatus === undefined || liveStatus === null) {
      continue
    }
    nonNullEntryCount += 1
    try {
      normalizedEntries.push([siteId, normalizeMonitorBoardLiveStatus(liveStatus)])
    } catch (error) {
      if (firstError === null) {
        firstError = error
      }
    }
  }

  if (nonNullEntryCount > 0 && normalizedEntries.length === 0 && firstError !== null) {
    throw firstError
  }

  return {
    resetDate: resetDate.trim(),
    resetStartedAt: resetStartedAt.trim(),
    statusMap: Object.fromEntries(normalizedEntries),
  }
}

async function parseJsonResponse(response: Response): Promise<unknown> {
  const rawBody = await response.text()
  if (rawBody.trim() === '') {
    return null
  }

  try {
    return JSON.parse(rawBody) as unknown
  } catch {
    throw new MonitorBoardApiError(
      `Monitor API returned non-JSON content (status ${response.status}).`,
      response.status || 500,
    )
  }
}

function normalizeApiBaseUrl(apiBaseUrl: string | undefined): string {
  if (typeof apiBaseUrl !== 'string' || apiBaseUrl.trim() === '') {
    throw new TypeError('Monitor API base URL is required.')
  }

  return normalizeMonitorApiBaseUrl(apiBaseUrl.trim(), 'Monitor API base URL')
}

async function fetchWithTimeout(
  input: string,
  init: RequestInit,
  options?: MonitorBoardRequestOptions,
): Promise<Response> {
  const timeoutMs = options?.timeoutMs ?? DEFAULT_MONITOR_REQUEST_TIMEOUT_MS
  const controller = new AbortController()
  const externalSignal = options?.signal

  if (externalSignal?.aborted) {
    controller.abort(externalSignal.reason)
  }
  const onExternalAbort = () => controller.abort(externalSignal?.reason)
  externalSignal?.addEventListener('abort', onExternalAbort, { once: true })

  const timer = timeoutMs > 0
    ? setTimeout(() => {
        controller.abort(new MonitorBoardApiError(`Monitor request timed out after ${timeoutMs}ms.`, 504))
      }, timeoutMs)
    : null

  try {
    return await fetch(input, {
      ...init,
      signal: controller.signal,
    })
  } finally {
    if (timer !== null) {
      clearTimeout(timer)
    }
    externalSignal?.removeEventListener('abort', onExternalAbort)
  }
}

export async function fetchMonitorBoardRuntimeData(
  apiBaseUrl?: string,
  options?: MonitorBoardRequestOptions,
): Promise<MonitorBoardRuntimeData> {
  const response = await fetchWithTimeout(
    normalizeApiBaseUrl(apiBaseUrl),
    {
      headers: {
        accept: 'application/json',
      },
    },
    options,
  )
  const payload = await parseJsonResponse(response)

  if (!response.ok) {
    throw new MonitorBoardApiError(
      readJsonErrorMessage(payload, `Monitor data request failed with status ${response.status}.`),
      response.status,
    )
  }

  if (payload === null) {
    throw new MonitorBoardApiError('Monitor API returned an empty response body.', 502)
  }

  return normalizeMonitorBoardRuntimeData(payload)
}

export async function submitMonitorBoardVote(
  submission: MonitorBoardVoteSubmission,
  apiBaseUrl?: string,
  options?: MonitorBoardRequestOptions,
): Promise<MonitorBoardLastVote | undefined> {
  const { siteId, action, state_isp, delta } = submission
  if (typeof siteId !== 'string' || siteId.trim() === '') {
    throw new TypeError('Monitor vote submission requires a non-empty siteId string.')
  }
  if (!isVoteKey(action)) {
    throw new TypeError('Monitor vote submission action must be one of up/neutral/down.')
  }
  if (!isIspKey(state_isp)) {
    throw new TypeError('Monitor vote submission state_isp must be one of telecom/mobile/unicom.')
  }
  if (!Number.isInteger(delta) || delta <= 0) {
    throw new TypeError('Monitor vote submission delta must be a positive integer.')
  }

  const response = await fetchWithTimeout(
    `${normalizeApiBaseUrl(apiBaseUrl)}/vote`,
    {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        accept: 'application/json',
      },
      body: JSON.stringify({
        siteId,
        action,
        state_isp,
        delta,
      }),
    },
    options,
  )
  const payload = await parseJsonResponse(response)

  if (!response.ok) {
    throw new MonitorBoardApiError(
      readJsonErrorMessage(payload, `Monitor vote request failed with status ${response.status}.`),
      response.status,
    )
  }

  return isRecord(payload)
    ? normalizeMonitorBoardLastVote(payload.lastVote)
    : undefined
}
