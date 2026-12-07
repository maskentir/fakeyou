type ErrorEnvelope = { error?: { code?: string; message?: string } };

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }

  static from(body: unknown, response: Response | undefined): ApiError {
    const envelope = (body ?? {}) as ErrorEnvelope;
    const status = response?.status ?? 0;
    const code = envelope.error?.code ?? (status === 0 ? "network.unreachable" : "unknown");
    const message = envelope.error?.message ?? (response?.statusText || "The request failed");
    return new ApiError(status, code, message);
  }

  get signedOut(): boolean {
    return this.status === 401;
  }
}

export function asApiError(error: unknown): ApiError {
  if (error instanceof ApiError) {
    return error;
  }
  const message = error instanceof Error ? error.message : "Something went wrong";
  return new ApiError(0, "unknown", message);
}
