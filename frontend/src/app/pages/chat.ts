import { Component, inject, signal } from '@angular/core';
import { Api, ChatReply, ChatTurn, errorText, usd } from '../api';

interface Line extends ChatTurn { meta?: string }

@Component({
  selector: 'app-chat',
  template: `
    <h1>Assistant</h1>
    <div class="card">
      <p class="muted">Job-search questions only. "What's due?" and "pipeline status" are answered by code for free; off-topic messages are declined before any model call.</p>
      <div style="display: flex; flex-direction: column; gap: .5rem; min-height: 200px">
        @for (l of lines(); track $index) {
          <div [style.alignSelf]="l.role === 'user' ? 'flex-end' : 'flex-start'"
               [style.background]="l.role === 'user' ? 'var(--accent-soft)' : '#f1f2f4'"
               style="padding: .5rem .75rem; border-radius: 8px; max-width: 80%; white-space: pre-wrap">
            {{ l.content }}
            @if (l.meta) { <div class="muted" style="font-size: .75rem; margin-top: .25rem">{{ l.meta }}</div> }
          </div>
        }
        @if (busy()) { <div class="muted">Thinking…</div> }
      </div>
      <div class="row" style="margin-top: .75rem">
        <input style="flex: 1" placeholder="Ask about your applications, a role, interview prep…" [value]="msg()"
               (input)="msg.set(val($event))" (keydown.enter)="send()" />
        <button (click)="send()" [disabled]="busy() || !msg().trim()">Send</button>
      </div>
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>
  `,
})
export class ChatPage {
  private api = inject(Api);
  lines = signal<Line[]>([]);
  msg = signal('');
  busy = signal(false);
  error = signal('');

  val(e: Event) { return (e.target as HTMLInputElement).value; }

  send() {
    const text = this.msg().trim();
    if (!text || this.busy()) return;
    const history: ChatTurn[] = this.lines().map(({ role, content }) => ({ role, content }));
    this.lines.update((l) => [...l, { role: 'user', content: text }]);
    this.msg.set('');
    this.busy.set(true);
    this.error.set('');
    this.api.chat(text, history).subscribe({
      next: (r) => {
        this.lines.update((l) => [...l, { role: 'assistant', content: r.reply, meta: this.meta(r) }]);
        this.busy.set(false);
      },
      error: (e) => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }

  meta(r: ChatReply): string {
    const route = r.route === 'command' ? 'answered by code' : r.route === 'refused' ? `declined (gate: ${r.gate})` : r.model ?? 'model';
    return `${route} · ${usd(r.cost_usd)}`;
  }
}
