import { Component, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api, AgentRun, errorText, usd } from '../api';

@Component({
  selector: 'app-agent',
  imports: [RouterLink],
  template: `
    <h1>Application agent</h1>
    <div class="card">
      <p class="muted">Paste a posting. The agent decides what to prepare: tailored bullets, a cover letter, a tracker entry, or skip.
        Each decision is a small-model call; only tailoring uses the larger model. Capped per run by steps and cost.</p>
      <textarea style="min-height: 200px" placeholder="Job posting text" [value]="text()" (input)="text.set(val($event))"></textarea>
      <div class="row" style="margin-top: .5rem">
        <button (click)="go()" [disabled]="busy() || text().length < 50">{{ busy() ? 'Agent working…' : 'Run agent' }}</button>
        <label class="muted"><input type="checkbox" [checked]="letters()" (change)="letters.set(!letters())" /> allow cover letter</label>
        @if (error()) { <span class="error">{{ error() }}</span> }
      </div>
    </div>

    @if (run(); as r) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h2>{{ r.job?.title || 'Job' }}{{ r.job?.company ? ' · ' + r.job?.company : '' }}</h2>
          <span class="tag">{{ verdictLabel(r) }}</span>
        </div>
        @if (r.summary) { <p>{{ r.summary }}</p> }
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
          @if (r.generations?.['bullets']; as id) {
            <button (click)="pdf(id)">Download tailored resume (PDF)</button>
          }
          @if (r.generations?.['cover_letter']; as id) {
            <button class="ghost" (click)="pdf(id)">Download cover letter (PDF)</button>
          }
          @if (r.application_id) { <a routerLink="/tracker">Open tracker</a> }
          @if (r.job_id) { <a routerLink="/triage" [queryParams]="{ job: r.job_id }">See triage</a> }
        </div>
      </div>
    }

    @if (history().length) {
      <h2>Recent runs</h2>
      @for (h of history(); track h.id) {
        <div class="card">
          <div class="row" style="justify-content: space-between">
            <span>#{{ h.id }} · {{ verdictLabel(h) }} · {{ h.steps.length }} steps · {{ usd(h.cost_usd) }}</span>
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
  letters = signal(true);
  busy = signal(false);
  error = signal('');
  run = signal<AgentRun | null>(null);
  history = signal<AgentRun[]>([]);
  usd = usd;

  constructor() { this.loadHistory(); }

  val(e: Event) { return (e.target as HTMLTextAreaElement).value; }
  loadHistory() { this.api.agentRuns().subscribe((h) => this.history.set(h)); }

  verdictLabel(r: AgentRun) {
    return r.verdict ? { apply: 'Apply', maybe: 'Maybe', skip: 'Skip' }[r.verdict] : r.status;
  }

  go() {
    this.busy.set(true);
    this.error.set('');
    this.api.agentRun(this.text(), this.letters()).subscribe({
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
