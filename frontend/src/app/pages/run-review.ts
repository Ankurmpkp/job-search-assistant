import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api, RunDetail, errorText, usd } from '../api';

interface EditBullet { source_id: number; text: string; original: string; }

@Component({
  selector: 'app-run-review',
  imports: [RouterLink],
  template: `
    <p><a routerLink="/agent">← Agent</a></p>
    @if (error()) { <p class="error">{{ error() }}</p> }
    @if (d(); as d) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h1 style="margin: 0">{{ d.job?.title || 'Job' }}{{ d.job?.company ? ' · ' + d.job?.company : '' }}</h1>
          <span class="tag">{{ verdictLabel() }}</span>
        </div>
        @if (d.run.summary) { <p>{{ d.run.summary }}</p> }
        <div class="row">
          @for (f of d.fit?.fits ?? []; track f.resume) {
            <span class="tag">{{ f.resume }}: {{ f.score }}</span>
          }
          @if (d.job?.url) { <a [href]="d.job?.url" target="_blank" rel="noopener">Open posting</a> }
          <span class="muted">run cost so far {{ usd(d.run.cost_usd) }}</span>
        </div>
        @if (bestFit(); as f) {
          @if (f.gaps.length) { <p class="muted">Not on your resume: {{ f.gaps.join(', ') }}</p> }
          @if (f.years_note) { <p class="muted">{{ f.years_note }}</p> }
        }
      </div>

      <div class="card">
        <h2>Your decision</h2>
        @if (d.run.decision === 'applied' || d.application?.external?.application_id) {
          <p class="warnbox">Sent to Tsenta.
            @if (approvalUrl()) { <a [href]="approvalUrl()" target="_blank" rel="noopener"><strong>Approve it on Tsenta</strong></a>; nothing goes out until you do. }
          </p>
        } @else if (d.run.decision === 'skipped') {
          <p>You skipped this one. <button class="ghost" (click)="decide('apply')" [disabled]="busy()">Apply anyway</button></p>
        } @else {
          <p class="muted">The agent's verdict is advice. Applying here ignores the fit score and sends the current
            resume version below{{ d.cover_letter ? ' and cover letter' : '' }} to Tsenta for your approval.</p>
          @if (d.bullets?.warnings?.length) {
            <p class="warnbox">The current bullets have {{ d.bullets?.warnings?.length }} fabrication warning(s). Fix them or apply knowing they are there.</p>
          }
          <div class="row">
            <button (click)="decide('apply')" [disabled]="busy() || !d.bullets">Apply via Tsenta</button>
            @if (d.cover_letter) {
              <label class="muted"><input type="checkbox" [checked]="withLetter()" (change)="withLetter.set(!withLetter())" /> include cover letter</label>
            }
            <button class="ghost" (click)="decide('skip')" [disabled]="busy()">Skip this job</button>
            <a routerLink="/settings" class="muted">Tsenta settings</a>
          </div>
        }
        @if (d.application) {
          <p class="muted">Tracker: {{ d.application.stage }}{{ d.application.external?.status ? ' · Tsenta: ' + d.application.external?.status : '' }}
            · <a routerLink="/tracker">open tracker</a></p>
        }
      </div>

      <div class="grid2">
        <div class="card">
          <div class="row" style="justify-content: space-between">
            <h2 style="margin: 0">Tailored bullets</h2>
            @if (d.bullets) { <button class="ghost" (click)="pdf(d.bullets.id)">Download PDF</button> }
          </div>
          @if (d.bullets; as b) {
            <p class="muted">Version #{{ b.id }}{{ b.output?.note ? ' · ' + b.output.note : '' }}</p>
            @for (w of b.warnings; track $index) { <p class="warnbox">{{ w }}</p> }
            @if (editing()) {
              @for (x of draft(); track x.source_id; let i = $index) {
                <div style="margin-bottom: .6rem">
                  <div class="muted">Original: {{ x.original }}</div>
                  <textarea style="min-height: 52px" [value]="x.text" (input)="setDraft(i, val($event))"></textarea>
                </div>
              }
              <p class="muted">Clear a box to keep that original line unchanged in the PDF.</p>
              <div class="row">
                <button (click)="saveBullets()" [disabled]="busy()">Save as new version</button>
                <button class="ghost" (click)="editing.set(false)">Cancel</button>
              </div>
            } @else {
              <ul>
                @for (x of b.output?.bullets ?? []; track x.source_id) {
                  <li style="margin-bottom: .4rem">{{ x.text }} <div class="muted">was: {{ x.original }}</div></li>
                }
              </ul>
              <div class="row">
                <button class="ghost" (click)="startEdit()">Edit by hand</button>
                <select [value]="resumeChoice()" (change)="resumeChoice.set(val($event))">
                  @for (r of d.resumes; track r) { <option [value]="r">{{ r }}</option> }
                </select>
                <button class="ghost" (click)="retailor('bullets')" [disabled]="busy()">Fresh draft</button>
              </div>
            }
          } @else {
            <p class="muted">No tailored bullets yet.</p>
            <button (click)="retailor('bullets')" [disabled]="busy()">Tailor bullets</button>
          }
        </div>

        <div class="card">
          <div class="row" style="justify-content: space-between">
            <h2 style="margin: 0">Cover letter</h2>
            @if (d.cover_letter) { <button class="ghost" (click)="pdf(d.cover_letter.id)">Download PDF</button> }
          </div>
          @if (d.cover_letter; as l) {
            <p class="muted">Version #{{ l.id }}{{ l.output?.note ? ' · ' + l.output.note : '' }}</p>
            @for (w of l.warnings; track $index) { <p class="warnbox">{{ w }}</p> }
            @if (editingLetter()) {
              <textarea style="min-height: 260px" [value]="letterDraft()" (input)="letterDraft.set(val($event))"></textarea>
              <div class="row">
                <button (click)="saveLetter()" [disabled]="busy()">Save as new version</button>
                <button class="ghost" (click)="editingLetter.set(false)">Cancel</button>
              </div>
            } @else {
              <p style="white-space: pre-wrap">{{ l.output?.letter }}</p>
              <div class="row">
                <button class="ghost" (click)="letterDraft.set(l.output?.letter ?? ''); editingLetter.set(true)">Edit by hand</button>
                <button class="ghost" (click)="retailor('cover_letter')" [disabled]="busy()">Fresh draft</button>
              </div>
            }
          } @else {
            <p class="muted">No cover letter. Ask for one below or draft it now.</p>
            <button class="ghost" (click)="retailor('cover_letter')" [disabled]="busy()">Write cover letter</button>
          }
        </div>
      </div>

      <div class="card">
        <h2>Talk it through</h2>
        <p class="muted">Ask about fit or gaps, or ask for changes ("lead with Python", "make it shorter", "optimize for ATS").
          Changes are saved as a new version; nothing is invented that your resume can't back.</p>
        @for (m of d.messages; track $index) {
          <div class="bubble" [class.me]="m.role === 'user'">
            <div style="white-space: pre-wrap">{{ m.content }}</div>
            @if (m.changed?.length) { <div class="muted">Updated: {{ m.changed?.join(', ') }}</div> }
          </div>
        }
        <div class="row" style="margin-top: .5rem">
          <input style="flex: 1" placeholder="e.g. Emphasize my AWS and API work, and say less about Angular"
                 [value]="msg()" (input)="msg.set(val($event))" (keydown.enter)="send()" />
          <button (click)="send()" [disabled]="busy() || !msg().trim()">{{ busy() ? 'Working…' : 'Send' }}</button>
        </div>
      </div>

      <details class="card">
        <summary>Agent steps ({{ d.run.steps.length }})</summary>
        <ol>
          @for (s of d.run.steps; track $index) {
            <li><strong>{{ s.action }}</strong>{{ s.resume ? ' (' + s.resume + ')' : '' }}: {{ s.observation }}
              @if (s.thought) { <div class="muted">{{ s.thought }}</div> }</li>
          }
        </ol>
      </details>
    } @else if (!error()) {
      <p class="muted">Loading…</p>
    }
  `,
  styles: [`
    .grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 1rem; }
    .bubble { padding: .5rem .75rem; border-radius: 8px; background: var(--panel-2, #f3f4f6); margin: .4rem 0; max-width: 85%; }
    .bubble.me { margin-left: auto; background: var(--accent-soft, #e0ecff); }
  `],
})
export class RunReviewPage {
  private api = inject(Api);
  id = input.required<string>();
  d = signal<RunDetail | null>(null);
  error = signal('');
  busy = signal(false);
  msg = signal('');
  editing = signal(false);
  draft = signal<EditBullet[]>([]);
  editingLetter = signal(false);
  letterDraft = signal('');
  withLetter = signal(true);
  resumeChoice = signal('');
  approval = signal<string | null>(null);
  usd = usd;

  bestFit = computed(() => {
    const fits = this.d()?.fit?.fits ?? [];
    return fits.length ? fits.reduce((a, b) => (b.score > a.score ? b : a)) : null;
  });
  approvalUrl = computed(() => this.approval() ?? this.d()?.application?.external?.approval_url ?? null);

  constructor() {
    effect(() => this.load(Number(this.id())));
  }

  val(e: Event) { return (e.target as HTMLInputElement).value; }

  verdictLabel() {
    const r = this.d()?.run;
    return r?.verdict ? { apply: 'Agent: apply', maybe: 'Agent: maybe', skip: 'Agent: skip' }[r.verdict] : r?.status ?? '';
  }

  private set(d: RunDetail) {
    this.d.set(d);
    this.busy.set(false);
    const used = d.application?.resume_variant;
    if (!this.resumeChoice()) this.resumeChoice.set(used && d.resumes.includes(used) ? used : d.fit?.recommended_resume ?? d.resumes[0] ?? '');
  }

  private fail(e: unknown) { this.error.set(errorText(e)); this.busy.set(false); }

  private call(obs: import('rxjs').Observable<RunDetail>, after?: () => void) {
    this.busy.set(true);
    this.error.set('');
    obs.subscribe({ next: (d) => { this.set(d); after?.(); }, error: (e) => this.fail(e) });
  }

  load(id: number) { this.call(this.api.runDetail(id)); }

  send() {
    const m = this.msg().trim();
    if (!m || this.busy()) return;
    this.call(this.api.runMessage(this.d()!.run.id, m), () => this.msg.set(''));
  }

  startEdit() {
    const b = this.d()?.bullets?.output?.bullets ?? [];
    this.draft.set(b.map((x: EditBullet) => ({ ...x })));
    this.editing.set(true);
  }

  setDraft(i: number, text: string) {
    this.draft.update((xs) => xs.map((x, j) => (j === i ? { ...x, text } : x)));
  }

  saveBullets() {
    const items = this.draft().map(({ source_id, text }) => ({ source_id, text }));
    this.call(this.api.runBullets(this.d()!.run.id, items), () => this.editing.set(false));
  }

  saveLetter() { this.call(this.api.runLetter(this.d()!.run.id, this.letterDraft()), () => this.editingLetter.set(false)); }

  retailor(kind: 'bullets' | 'cover_letter') {
    this.call(this.api.runRetailor(this.d()!.run.id, kind, this.resumeChoice() || undefined));
  }

  decide(decision: 'apply' | 'skip') {
    const id = this.d()!.run.id;
    this.busy.set(true);
    this.error.set('');
    this.api.runDecision(id, decision, this.withLetter()).subscribe({
      next: (r) => { this.approval.set(r.approval_url); this.load(id); },
      error: (e) => this.fail(e),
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
