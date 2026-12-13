import { Component, inject, input, signal, untracked } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api, AgentRun, errorText, usd } from '../api';

@Component({
  selector: 'app-agent',
  imports: [RouterLink],
  template: `
    <h1>Application agent</h1>
    <div class="card">
      <p class="muted">Paste a job link. The agent fetches the posting, scores it against your resumes, and decides what to prepare:
        tailored bullets, a cover letter, a tracker entry, or skip. You review and click Submit on the company's site.</p>
      <div class="row">
        <input style="flex: 1" placeholder="https://job-boards.greenhouse.io/company/jobs/123" [value]="url()" (input)="url.set(val($event))" (keydown.enter)="go()" />
        <button (click)="go()" [disabled]="busy() || !canRun()">{{ busy() ? 'Agent working…' : 'Run agent' }}</button>
      </div>
      <div class="row" style="margin-top: .5rem">
        <label class="muted"><input type="checkbox" [checked]="letters()" (change)="letters.set(!letters())" /> allow cover letter</label>
        @if (tsentaConnected()) {
          <label class="muted"><input type="checkbox" [checked]="autoApply()" (change)="autoApply.set(!autoApply())" /> send strong matches to Tsenta</label>
        } @else {
          <a class="muted" routerLink="/settings">Connect Tsenta to apply automatically</a>
        }
        <button class="ghost" (click)="showPaste.set(!showPaste())">{{ showPaste() ? 'Hide text box' : 'Paste text instead' }}</button>
      </div>
      @if (showPaste()) {
        <textarea style="min-height: 180px; margin-top: .5rem" placeholder="Job posting text (for LinkedIn, Indeed or pages that block fetching)" [value]="text()" (input)="text.set(val($event))"></textarea>
      }
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>

    @if (run(); as r) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h2>{{ r.job?.title || 'Job' }}{{ r.job?.company ? ' · ' + r.job?.company : '' }}</h2>
          <span class="tag">{{ verdictLabel(r) }}</span>
        </div>
        @if (r.summary) { <p>{{ r.summary }}</p> }
        @if (r.approval_url) {
          <p class="warnbox">Sent to Tsenta. <a [href]="r.approval_url" target="_blank" rel="noopener"><strong>Approve it on Tsenta</strong></a>; nothing is sent until you do.</p>
        }
        <p class="muted">{{ r.steps.length }} steps · {{ usd(r.cost_usd) }} · {{ r.status }}</p>
        <ol>
          @for (s of r.steps; track $index) {
            <li style="margin-bottom: .4rem">
              <strong>{{ s.action }}</strong>{{ s.resume ? ' (' + s.resume + ')' : '' }}: {{ s.observation }}
              @if (s.thought) { <div class="muted">{{ s.thought }}</div> }
              <div class="muted">decision {{ usd(s.decision_cost_usd) }}@if (s.action_cost_usd) { · action {{ usd(s.action_cost_usd) }} }</div>
            </li>
          }
        </ol>
        <div class="row">
          <a routerLink="/agent/runs/{{ r.id }}"><strong>Review, edit and decide →</strong></a>
          @if (r.generations?.['bullets']; as id) {
            <button (click)="pdf(id)">Download tailored resume (PDF)</button>
          }
          @if (r.generations?.['cover_letter']; as id) {
            <button class="ghost" (click)="pdf(id)">Download cover letter (PDF)</button>
          }
          @if (r.job?.url) { <a [href]="r.job?.url" target="_blank" rel="noopener">Open application page</a> }
          @if (r.application_id) {
            @if (!r.approval_url) {
              @if (submitted()) { <span class="tag">Marked applied ✓</span> }
              @else { <button class="ghost" (click)="markApplied(r.application_id)">I submitted it</button> }
            }
            <a routerLink="/tracker">Open tracker</a>
          }
          @if (r.job_id) { <a routerLink="/triage" [queryParams]="{ job: r.job_id }">See triage</a> }
        </div>
      </div>
    }

    @if (history().length) {
      <h2>Recent runs</h2>
      @for (h of history(); track h.id) {
        <div class="card">
          <div class="row" style="justify-content: space-between">
            <span>
              @if (h.job_id) { <a routerLink="/agent/runs/{{ h.id }}">#{{ h.id }} {{ h.job?.title || '' }}</a> } @else { #{{ h.id }} }
              · {{ verdictLabel(h) }} · {{ h.steps.length }} steps · {{ usd(h.cost_usd) }}
              @if (h.decision) { · <span class="tag">{{ h.decision }}</span> }
            </span>
            <span class="muted">{{ h.created_at.slice(0, 16).replace('T', ' ') }}</span>
          </div>
          @if (h.summary) { <div class="muted">{{ h.summary }}</div> }
        </div>
      }
    }
  `,
})
export class AgentPage {
  private api = inject(Api);
  text = signal('');
  url = signal('');
  showPaste = signal(false);
  submitted = signal(false);
  letters = signal(true);
  autoApply = signal(true);
  tsentaConnected = signal(false);
  busy = signal(false);
  error = signal('');
  run = signal<AgentRun | null>(null);
  history = signal<AgentRun[]>([]);
  usd = usd;

  job = input<string>();  // /agent?job=ID from the Triage page runs the agent on that job

  constructor() {
    this.loadHistory();
    this.api.tsentaStatus().subscribe((s) => {
      this.tsentaConnected.set(s.connected);
      const id = Number(untracked(this.job));
      if (id) this.start({ job_id: id });
    });
  }

  val(e: Event) { return (e.target as HTMLTextAreaElement).value; }
  loadHistory() { this.api.agentRuns().subscribe((h) => this.history.set(h)); }

  verdictLabel(r: AgentRun) {
    return r.verdict ? { apply: 'Apply', maybe: 'Maybe', skip: 'Skip' }[r.verdict] : r.status;
  }

  canRun() { return /^https?:\/\//.test(this.url().trim()) || this.text().trim().length >= 50; }

  markApplied(id: number) {
    this.api.updateApplication(id, { stage: 'applied', note: 'Submitted after agent run' }).subscribe({
      next: () => this.submitted.set(true),
      error: (e) => this.error.set(errorText(e)),
    });
  }

  go() {
    if (!this.canRun()) return;
    const text = this.text().trim();
    const url = this.url().trim();
    this.start({ url: url || undefined, text: text.length >= 50 ? text : undefined });
  }

  start(target: { url?: string; text?: string; job_id?: number }) {
    this.busy.set(true);
    this.error.set('');
    this.submitted.set(false);
    this.api.agentRun({ ...target, allow_cover_letter: this.letters(),
      auto_apply: this.tsentaConnected() && this.autoApply() }).subscribe({
      next: (r) => { this.run.set(r); this.busy.set(false); this.loadHistory(); },
      error: (e) => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }

  pdf(id: number) {
    this.api.generationPdf(id).subscribe({
      next: (res) => {
        const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') ?? '')?.[1] ?? 'document.pdf';
        const url = URL.createObjectURL(res.body as Blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      },
      error: (e) => this.error.set(errorText(e)),
    });
  }
}
