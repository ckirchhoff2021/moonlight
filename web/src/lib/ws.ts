import type {
  ApprovalDecision,
  AttachmentRef,
  PermissionMode,
  SessionWSServerMsg,
  TaskWSServerMsg,
  TestWSServerMsg,
} from './types';

function wsBaseUrl(): string {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  return `${proto}//${window.location.host}`;
}

export class ReconnectingSocket<TServer> {
  private url: string;
  private ws: WebSocket | null = null;
  private closedByUser = false;
  private reconnectTimer: number | null = null;
  private pingTimer: number | null = null;
  private backoffMs = 800;
  private autoReconnect: boolean;
  private onMessage: (msg: TServer) => void;
  private onStatus?: (connected: boolean) => void;
  private openWaiters: Array<(ok: boolean) => void> = [];

  constructor(
    path: string,
    onMessage: (msg: TServer) => void,
    options?: { autoReconnect?: boolean; onStatus?: (connected: boolean) => void },
  ) {
    this.url = `${wsBaseUrl()}${path}`;
    this.onMessage = onMessage;
    this.autoReconnect = options?.autoReconnect ?? true;
    this.onStatus = options?.onStatus;
    this.connect();
  }

  private resolveWaiters(ok: boolean) {
    if (this.openWaiters.length === 0) return;
    const waiters = this.openWaiters.splice(0, this.openWaiters.length);
    for (const resolve of waiters) resolve(ok);
  }

  isOpen(): boolean {
    return this.ws?.readyState === WebSocket.OPEN;
  }

  waitForOpen(timeoutMs = 1500): Promise<boolean> {
    if (this.ws?.readyState === WebSocket.OPEN) {
      return Promise.resolve(true);
    }
    if (this.closedByUser) {
      return Promise.resolve(false);
    }
    return new Promise((resolve) => {
      let settled = false;
      const done = (ok: boolean) => {
        if (settled) return;
        settled = true;
        window.clearTimeout(timer);
        resolve(ok);
      };
      const timer = window.setTimeout(() => done(this.isOpen()), timeoutMs);
      this.openWaiters.push(done);
    });
  }

  private connect() {
    if (this.closedByUser) return;
    try {
      this.ws = new WebSocket(this.url);
    } catch {
      this.resolveWaiters(false);
      this.scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      this.backoffMs = 800;
      this.onStatus?.(true);
      this.resolveWaiters(true);
      this.startPing();
    };

    this.ws.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(String(ev.data)) as TServer;
        this.onMessage(parsed);
      } catch {
        // Ignore malformed frame
      }
    };

    this.ws.onerror = () => {
      this.onStatus?.(false);
    };

    this.ws.onclose = (ev) => {
      this.stopPing();
      this.onStatus?.(false);
      this.resolveWaiters(false);
      const isPermanentClientError =
        ev.code === 1008 || ev.code === 4404 || (ev.code >= 4000 && ev.code <= 4499);
      if (!this.closedByUser && this.autoReconnect && !isPermanentClientError) {
        this.scheduleReconnect();
      }
    };
  }

  private startPing() {
    this.stopPing();
    this.pingTimer = window.setInterval(() => {
      if (this.ws?.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ type: 'ping' }));
      }
    }, 25000);
  }

  private stopPing() {
    if (this.pingTimer !== null) {
      window.clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private scheduleReconnect() {
    if (this.reconnectTimer !== null || this.closedByUser) return;
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = null;
      this.backoffMs = Math.min(this.backoffMs * 1.5, 8000);
      this.connect();
    }, this.backoffMs);
  }

  send(payload: unknown): boolean {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(payload));
      return true;
    }
    return false;
  }

  close() {
    this.closedByUser = true;
    this.stopPing();
    this.resolveWaiters(false);
    if (this.reconnectTimer !== null) {
      window.clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
  }
}

export class SessionSocket extends ReconnectingSocket<SessionWSServerMsg> {
  constructor(
    sessionId: string,
    onMessage: (msg: SessionWSServerMsg) => void,
    onStatus?: (connected: boolean) => void,
  ) {
    super(`/ws/sessions/${encodeURIComponent(sessionId)}`, onMessage, {
      autoReconnect: true,
      onStatus,
    });
  }

  sendMessage(payload: {
    content: string;
    attachments?: AttachmentRef[];
    mode?: PermissionMode;
    model_override?: string | null;
  }): boolean {
    return this.send({ type: 'message.send', ...payload });
  }

  respondApproval(approvalId: string, decision: ApprovalDecision, reason?: string): boolean {
    return this.send({
      type: 'approval.respond',
      approval_id: approvalId,
      decision,
      reason,
    });
  }

  cancelTurn(turnId?: string): boolean {
    return this.send({ type: 'turn.cancel', turn_id: turnId });
  }
}

export function connectTaskSocket(
  taskId: string,
  onMessage: (msg: TaskWSServerMsg) => void,
  onStatus?: (connected: boolean) => void,
): ReconnectingSocket<TaskWSServerMsg> {
  return new ReconnectingSocket<TaskWSServerMsg>(
    `/ws/tasks/${encodeURIComponent(taskId)}`,
    onMessage,
    { autoReconnect: false, onStatus },
  );
}

export function connectTestSocket(
  runId: string,
  onMessage: (msg: TestWSServerMsg) => void,
  onStatus?: (connected: boolean) => void,
): ReconnectingSocket<TestWSServerMsg> {
  return new ReconnectingSocket<TestWSServerMsg>(
    `/ws/tests/${encodeURIComponent(runId)}`,
    onMessage,
    { autoReconnect: false, onStatus },
  );
}
