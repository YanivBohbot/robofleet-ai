import { parseProblem, type Problem } from './types';

/** The server answered with a non-2xx status. `problem` is its RFC 9457 body, when it sent one. */
export class ApiError extends Error {
  readonly status: number;
  readonly problem: Problem | null;

  constructor(status: number, problem: Problem | null) {
    super(`HTTP ${String(status)}${problem?.title === undefined ? '' : `: ${problem.title}`}`);
    this.name = 'ApiError';
    this.status = status;
    this.problem = problem;
  }
}

/** The request never got an HTTP answer (server down, proxy target down, offline). */
export class NetworkError extends Error {
  constructor(cause: unknown) {
    super('The server could not be reached.', { cause });
    this.name = 'NetworkError';
  }
}

export interface RequestOptions {
  method?: 'GET' | 'POST';
  /** Sent as JSON. */
  body?: unknown;
  /** Access token. Kept in memory by the caller, never in storage. */
  token?: string | null;
  signal?: AbortSignal;
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text === '') {
    return null;
  }
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return null;
  }
}

/** A 2xx answer: its status (201 vs 200 matters for POST /robots) and its parsed JSON body. */
export interface JsonResponse {
  status: number;
  body: unknown;
}

/**
 * One fetch wrapper for every call (same-origin: the Vite dev server proxies /api and /assistant).
 * Resolves with the 2xx status and the parsed JSON body (unknown: the caller validates it) or
 * throws ApiError / NetworkError. An abort is rethrown as is, so TanStack Query can cancel quietly.
 */
export async function requestJsonWithStatus(
  path: string,
  options: RequestOptions = {},
): Promise<JsonResponse> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (options.body !== undefined) {
    headers['Content-Type'] = 'application/json';
  }
  if (options.token !== undefined && options.token !== null) {
    headers.Authorization = `Bearer ${options.token}`;
  }
  let response: Response;
  try {
    response = await fetch(path, {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? null : JSON.stringify(options.body),
      signal: options.signal ?? null,
      credentials: 'omit',
      cache: 'no-store',
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw error;
    }
    throw new NetworkError(error);
  }
  const body = await readJson(response);
  if (!response.ok) {
    throw new ApiError(response.status, parseProblem(body));
  }
  return { status: response.status, body };
}

/** `requestJsonWithStatus` for callers that only need the body. */
export async function requestJson(path: string, options: RequestOptions = {}): Promise<unknown> {
  return (await requestJsonWithStatus(path, options)).body;
}

export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401;
}
