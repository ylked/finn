export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

function ledgerHeader(): Record<string, string> {
  try {
    const id = localStorage.getItem('finn.ledger')
    return id ? { 'X-Ledger-Id': id } : {}
  } catch {
    return {}
  }
}

/** `anonymous`: a 401 is an answer (not logged in), not a reason to send the browser to the login. */
async function request<T>(method: string, url: string, body?: unknown, { anonymous = false } = {}): Promise<T> {
  const isForm = body instanceof FormData
  const res = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers: {
      'X-Finn': '1',
      ...ledgerHeader(),
      ...(body !== undefined && !isForm ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
  })
  if (res.status === 401 && !anonymous) {
    window.location.href = '/api/auth/login'
    throw new ApiError(401, 'Not authenticated')
  }
  if (!res.ok) {
    let msg = res.statusText
    try {
      const j = await res.json()
      msg = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, msg)
  }
  if (res.status === 204) return undefined as T
  return res.json() as Promise<T>
}

export const api = {
  get: <T>(url: string, opts?: { anonymous?: boolean }) => request<T>('GET', url, undefined, opts),
  post: <T>(url: string, body?: unknown) => request<T>('POST', url, body ?? {}),
  put: <T>(url: string, body: unknown) => request<T>('PUT', url, body),
  patch: <T>(url: string, body: unknown) => request<T>('PATCH', url, body),
  del: <T>(url: string) => request<T>('DELETE', url),
}

export function qs(params: Record<string, string | number | boolean | undefined | null | (string | number)[]>) {
  const u = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v === undefined || v === null || v === '' || v === false) continue
    if (Array.isArray(v)) v.forEach((x) => u.append(k, String(x)))
    else u.append(k, String(v))
  }
  const s = u.toString()
  return s ? `?${s}` : ''
}

/** Download a file from an authenticated GET endpoint (PDF/CSV exports). */
export async function download(url: string) {
  const res = await fetch(url, { credentials: 'same-origin', headers: ledgerHeader() })
  if (!res.ok) throw new ApiError(res.status, await res.text())
  const blob = await res.blob()
  const cd = res.headers.get('Content-Disposition') || ''
  const name = /filename="([^"]+)"/.exec(cd)?.[1] || 'export'
  const href = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = href
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(href), 10_000)
}
