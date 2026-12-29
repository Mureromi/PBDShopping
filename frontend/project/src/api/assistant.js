import { apiClient, API_BASE_URL } from './client'

export async function fetchAssistantSessionsV1() {
  const res = await apiClient.get('/v1/assistant/sessions')
  return res.data
}

export async function fetchAssistantSessionDetailV1(sessionId) {
  const res = await apiClient.get(`/v1/assistant/sessions/${encodeURIComponent(sessionId)}`)
  return res.data
}

export async function deleteAssistantSessionV1(sessionId) {
  const res = await apiClient.delete(`/v1/assistant/sessions/${encodeURIComponent(sessionId)}`)
  return res.data
}

/**
 * Consume POST /api/v1/assistant/stream using Authorization Bearer header + ReadableStream.
 * Token MUST be passed explicitly from the verified session snapshot (never read directly from shared localStorage).
 */
export async function streamAssistantSSE({ message, sessionId, searchMode = 'auto', token = '', signal, onEvent }) {
  if (!token) {
    const err = new Error('当前会话未验证或已失效，无法发起导购请求')
    err.status = 401
    err.code = 'UNAUTHORIZED'
    throw err
  }
  const headers = {
    'Content-Type': 'application/json',
    Accept: 'text/event-stream',
    Authorization: `Bearer ${token}`
  }
  const resp = await fetch(`${API_BASE_URL}/v1/assistant/stream`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      message,
      session_id: sessionId || null,
      search_mode: searchMode
    }),
    signal
  })
  if (!resp.ok) {
    let errBody = null
    try {
      errBody = await resp.json()
    } catch (_) {
      errBody = null
    }
    const err = new Error(errBody?.message || `导购流请求失败（HTTP ${resp.status}）`)
    err.status = resp.status
    err.code = errBody?.code || `HTTP_${resp.status}`
    err.traceId = errBody?.trace_id || resp.headers.get('x-trace-id') || ''
    throw err
  }

  const reader = resp.body.getReader()
  const decoder = new TextDecoder('utf-8')
  let buffer = ''

  let streamDone = false
  while (!streamDone) {
    const { value, done } = await reader.read()
    if (done) {
      streamDone = true
      break
    }
    buffer += decoder.decode(value, { stream: true })
    const parts = buffer.split('\n\n')
    buffer = parts.pop() || ''
    for (const block of parts) {
      if (!block.trim()) continue
      let eventName = 'message'
      const dataLines = []
      for (const line of block.split('\n')) {
        if (line.startsWith('event:')) {
          eventName = line.slice(6).trim()
        } else if (line.startsWith('data:')) {
          dataLines.push(line.slice(5).trim())
        }
      }
      if (dataLines.length > 0) {
        const raw = dataLines.join('\n')
        try {
          onEvent(eventName, JSON.parse(raw))
        } catch (_) {
          onEvent(eventName, { text: raw })
        }
      }
    }
  }
}
