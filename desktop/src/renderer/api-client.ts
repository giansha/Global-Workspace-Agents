import type { ApprovalItem, AttachmentRef, DialogueMessage } from "../shared/types";

export interface StreamHandlers {
  onTranscript?: (data: { text: string; attachment_id?: string }) => void;
  onToken?: (token: string) => void;
  onToolCall?: (data: { name?: string; tool_name?: string }) => void;
  onToolResult?: (data: { name?: string; tool_name?: string; ok?: boolean }) => void;
  onAudioReady?: (data: { audio_url: string; attachment_id?: string; mime_type?: string }) => void;
  onVoiceError?: (data: { error: string }) => void;
  onDone?: (data: DialogueMessage) => void;
  onError?: (message: string) => void;
}

export class DaemonApiClient {
  constructor(private readonly baseUrl: string = "gwa-desktop://app/daemon") {}

  assetUrl(apiRelativePath: string): string {
    const clean = apiRelativePath.startsWith("/") ? apiRelativePath : `/${apiRelativePath}`;
    return `${this.baseUrl}${clean}`;
  }

  async getDialogue(limit: number = 20): Promise<DialogueMessage[]> {
    const resp = await fetch(`${this.baseUrl}/api/dialogue?limit=${limit}`);
    if (!resp.ok) throw new Error(`GET /api/dialogue failed (${resp.status})`);
    const data = (await resp.json()) as { messages?: DialogueMessage[] };
    return data.messages ?? [];
  }

  async ackDialogue(ids: number[]): Promise<void> {
    if (ids.length === 0) return;
    await fetch(`${this.baseUrl}/api/dialogue/ack`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ids }),
    });
  }

  async uploadMedia(blob: Blob, filename: string): Promise<AttachmentRef> {
    const form = new FormData();
    form.append("file", blob, filename);
    const resp = await fetch(`${this.baseUrl}/api/media/upload`, {
      method: "POST",
      body: form,
    });
    if (!resp.ok) {
      const detail = await resp.text();
      throw new Error(`Upload failed (${resp.status}): ${detail}`);
    }
    return (await resp.json()) as AttachmentRef;
  }

  async getThemeCss(themeId: string): Promise<string> {
    const resp = await fetch(`${this.baseUrl}/api/themes/${encodeURIComponent(themeId)}/css`);
    if (!resp.ok) {
      throw new Error(`Theme CSS fetch failed (${resp.status})`);
    }
    return await resp.text();
  }

  async resolveApproval(
    approvalId: string,
    decision: "approve" | "deny",
    remember: "once" | "rule",
  ): Promise<ApprovalItem> {
    const resp = await fetch(
      `${this.baseUrl}/api/approvals/${encodeURIComponent(approvalId)}/resolve`,
      {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ decision, remember, resolved_by: "desktop" }),
      },
    );
    if (!resp.ok) {
      const detail = await resp.text();
      throw new Error(`Approval resolve failed (${resp.status}): ${detail}`);
    }
    return (await resp.json()) as ApprovalItem;
  }

  async streamChat(
    params: { message: string; attachmentIds: string[]; speak: boolean },
    handlers: StreamHandlers,
  ): Promise<void> {
    const resp = await fetch(`${this.baseUrl}/api/chat`, {
      method: "POST",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify({
        message: params.message,
        attachment_ids: params.attachmentIds,
        speak: params.speak,
      }),
    });
    if (!resp.ok) {
      const detail = await resp.text();
      throw new Error(`Chat failed (${resp.status}): ${detail}`);
    }
    await this.consumeSseResponse(resp, handlers);
  }

  async streamVoiceChat(
    params: { wavBlob: Blob; attachmentIds: string[]; speak: boolean; language?: string },
    handlers: StreamHandlers,
  ): Promise<void> {
    const form = new FormData();
    form.append("file", params.wavBlob, "voice.wav");
    form.append("speak", params.speak ? "true" : "false");
    if (params.attachmentIds.length > 0) {
      form.append("attachment_ids", JSON.stringify(params.attachmentIds));
    }
    if (params.language) {
      form.append("language", params.language);
    }

    const resp = await fetch(`${this.baseUrl}/api/voice/chat`, {
      method: "POST",
      headers: { accept: "text/event-stream" },
      body: form,
    });
    if (!resp.ok) {
      let msg = `Voice chat failed (${resp.status})`;
      try {
        const errObj = (await resp.json()) as { detail?: string };
        if (errObj.detail) msg = errObj.detail;
      } catch {
        const txt = await resp.text();
        if (txt) msg = txt;
      }
      throw new Error(msg);
    }
    await this.consumeSseResponse(resp, handlers);
  }

  private async consumeSseResponse(resp: Response, handlers: StreamHandlers): Promise<void> {
    if (!resp.body) return;
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let curEvent = "message";
    let dataLines: string[] = [];

    const dispatch = () => {
      if (dataLines.length === 0) return;
      const raw = dataLines.join("\n");
      dataLines = [];
      const ev = curEvent;
      curEvent = "message";
      let payload: Record<string, unknown>;
      try {
        payload = JSON.parse(raw) as Record<string, unknown>;
      } catch {
        return;
      }
      if (ev === "transcript") {
        handlers.onTranscript?.({
          text: String(payload.text ?? ""),
          attachment_id:
            typeof payload.attachment_id === "string" ? payload.attachment_id : undefined,
        });
      } else if (ev === "token") {
        handlers.onToken?.(String(payload.token ?? ""));
      } else if (ev === "tool_call") {
        handlers.onToolCall?.({
          name: typeof payload.name === "string" ? payload.name : undefined,
          tool_name: typeof payload.tool_name === "string" ? payload.tool_name : undefined,
        });
      } else if (ev === "tool_result") {
        handlers.onToolResult?.({
          name: typeof payload.name === "string" ? payload.name : undefined,
          tool_name: typeof payload.tool_name === "string" ? payload.tool_name : undefined,
          ok: typeof payload.ok === "boolean" ? payload.ok : undefined,
        });
      } else if (ev === "audio_ready") {
        handlers.onAudioReady?.({
          audio_url: String(payload.audio_url ?? ""),
          attachment_id:
            typeof payload.attachment_id === "string" ? payload.attachment_id : undefined,
          mime_type: typeof payload.mime_type === "string" ? payload.mime_type : undefined,
        });
      } else if (ev === "voice_error") {
        handlers.onVoiceError?.({ error: String(payload.error ?? "Voice synthesis failed") });
      } else if (ev === "done") {
        handlers.onDone?.(payload as unknown as DialogueMessage);
      } else if (ev === "error") {
        handlers.onError?.(String(payload.error ?? "Unknown stream error"));
      }
    };

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (line === "") {
          dispatch();
        } else if (line.startsWith("event:")) {
          curEvent = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
    }
    dispatch();
  }
}
