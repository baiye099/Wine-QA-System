export class ApiError extends Error {
  constructor(code, message) {
    super(message)
    this.code = code
  }
}

async function request(path, payload) {
  let response
  try {
    response = await fetch(path, {
      method: payload === undefined ? 'GET' : 'POST',
      headers: payload === undefined ? {} : { 'Content-Type': 'application/json' },
      body: payload === undefined ? undefined : JSON.stringify(payload),
      cache: 'no-store',
    })
  } catch {
    throw new ApiError('unreachable', '暂时无法连接问答服务，请稍后重试。')
  }
  const data = await response.json().catch(() => null)
  if (!response.ok || !data) {
    throw new ApiError(
      data?.detail?.code ?? 'request_failed',
      data?.detail?.message ?? '问答请求暂未完成，请检查服务状态后重试。',
    )
  }
  return data
}

export const getHealth = () => request('/api/health')
export const createConversation = () => request('/api/conversations', {})
export const askQuestion = (conversationId, requestId, question) =>
  request('/api/ask', { conversation_id: conversationId, request_id: requestId, question })
