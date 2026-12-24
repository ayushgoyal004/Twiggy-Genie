const TOKEN_KEY = "twiggy_token";

export const auth = {
  token: () => localStorage.getItem(TOKEN_KEY) ?? "",
  set: (token: string) => localStorage.setItem(TOKEN_KEY, token),
  clear: () => localStorage.removeItem(TOKEN_KEY),
};

export class ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public status: number,
  ) {
    super(message);
  }
}

interface Options {
  method?: string;
  body?: unknown;
  headers?: Record<string, string>;
  signal?: AbortSignal;
}

async function request(path: string, { method, body, headers, signal }: Options): Promise<Response> {
  const token = auth.token();
  const response = await fetch(path, {
    method: method ?? (body === undefined ? "GET" : "POST"),
    signal,
    headers: {
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    const error = payload?.error;
    const detail = Array.isArray(payload?.detail) ? payload.detail[0] : null;
    throw new ApiError(
      error?.code ?? "REQUEST_FAILED",
      error?.message ?? (detail ? `${detail.loc?.at(-1)}: ${detail.msg}` : `Request failed (${response.status})`),
      response.status,
    );
  }
  return response;
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  return (await request(path, options)).json() as Promise<T>;
}

/** Reads a server-sent event stream with fetch, so the bearer token can go in a header. */
export async function sse(
  path: string,
  onMessage: (data: unknown, event: string) => void,
  options: Options = {},
): Promise<void> {
  const response = await request(path, options);
  const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() ?? "";
    for (const block of blocks) {
      let event = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trim());
      }
      if (data.length) onMessage(JSON.parse(data.join("\n")), event);
    }
  }
}
