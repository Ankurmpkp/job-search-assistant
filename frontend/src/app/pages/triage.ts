import { Component, computed, effect, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api, Job, TailorResult, Triage, errorText, usd } from '../api';

@Component({
  selector: 'app-triage',
  imports: [RouterLink],
  template: `
    <h1>Job triage</h1>
    <div class="card">
      <p class="muted">Paste a job posting. Skills, years and level are read by code for free; one small-model call fills in title, company and must-haves. A posting you've seen before costs nothing.</p>
      <textarea placeholder="Paste the full job description" [value]="text()" (input)="text.set(val($event))"></textarea>
      <div class="row" style="margin-top: .5rem">
        <input style="flex: 1" placeholder="Posting URL (optional)" [value]="url()" (input)="url.set(val($event))" />
        <label class="row muted" style="width: auto"><input type="checkbox" style="width: auto" [checked]="useLlm()" (change)="useLlm.set(!useLlm())" /> use model</label>
        <button (click)="analyse()" [disabled]="busy() || text().length < 50">{{ busy() ? 'Analysing…' : 'Analyse' }}</button>
      </div>
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>

    @if (result(); as r) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <div>
            <h2>{{ r.job.title || 'Untitled role' }}</h2>
            <div class="muted">
              {{ r.job.company || 'Company not stated' }} · {{ r.job.location || 'Location not stated' }} · {{ r.job.seniority }}
              @if (r.job.min_years) { · {{ r.job.min_years }}+ yrs }
              @if (r.job.remote === true) { · remote }
            </div>
          </div>
          <span class="tag">{{ r.cached ? 'from cache, $0' : 'extracted by ' + r.job.extracted_by }}</span>
        </div>
        @if (r.job.summary.length) { <ul>@for (s of r.job.summary; track $index) { <li>{{ s }}</li> }</ul> }
        @for (n of r.notes; track $index) { <p class="warnbox">{{ n }}</p> }

        @if (!r.fit.fits.length) {
          <p class="warnbox">No resume yet. <a routerLink="/resumes">Add one</a> to get a fit score.</p>
        }
        <div class="grid2">
          @for (f of r.fit.fits; track f.resume) {
            <div class="card" [style.borderColor]="f.resume === r.fit.recommended_resume ? 'var(--accent)' : null">
              <div class="row" style="justify-content: space-between">
                <strong>{{ f.resume }} resume</strong>
                @if (f.resume === r.fit.recommended_resume) { <span class="tag good">recommended</span> }
              </div>
              <div class="score" [class]="f.verdict">{{ f.score }}<span class="muted"> /100 · {{ f.verdict }}</span></div>
              <div>@for (s of f.matched; track s) { <span class="tag good">{{ s }}</span> }</div>
              <div>@for (s of f.gaps; track s) { <span class="tag bad">missing {{ s }}</span> }</div>
              @if (f.nice_matched.length) { <div class="muted">Bonus: {{ f.nice_matched.join(', ') }}</div> }
              @if (f.years_note) { <div class="muted">{{ f.years_note }}</div> }
            </div>
          }
        </div>
        <div class="row">
          <button (click)="tailor('bullets')" [disabled]="tailoring() || !r.fit.fits.length">Tailor bullets</button>
          <button (click)="tailor('cover_letter')" [disabled]="tailoring() || !r.fit.fits.length">Cover letter</button>
          <button class="ghost" (click)="track(r.job)" [disabled]="tracked()">{{ tracked() ? 'Tracked ✓' : 'Add to tracker' }}</button>
          @if (tailoring()) { <span class="muted">Writing…</span> }
        </div>
      </div>
    }

    @if (gen(); as g) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h2>{{ g.generation.kind === 'bullets' ? 'Tailored bullets' : 'Cover letter' }} · {{ g.resume }} resume</h2>
          <span class="tag">{{ g.cache_hit ? 'cached, $0' : cost(g.cost_usd) }}{{ g.downgraded ? ' · economy model' : '' }}</span>
        </div>
        @for (w of g.generation.warnings; track $index) { <p class="warnbox">Check: {{ w }}</p> }
        @if (g.generation.kind === 'bullets') {
          <table>
            <tr><th>Original</th><th>Tailored</th></tr>
            @for (b of g.generation.output.bullets; track $index) {
              <tr><td class="muted">{{ b.original }}</td><td>{{ b.text }}</td></tr>
            }
          </table>
          @if (g.generation.output.missing_requirements?.length) {
            <p><strong>Not shown on your resume:</strong> {{ g.generation.output.missing_requirements.join('; ') }}</p>
          }
        } @else {
          <p style="white-space: pre-wrap">{{ g.generation.output.letter }}</p>
        }
        <div class="row">
          <button (click)="downloadPdf(g.generation.id)" [disabled]="downloading()">
            {{ downloading() ? 'Building PDF…' : (g.generation.kind === 'bullets' ? 'Download tailored resume (PDF)' : 'Download cover letter (PDF)') }}
          </button>
          <button class="ghost" (click)="tailor(g.generation.kind, true)" [disabled]="tailoring()">Regenerate</button>
        </div>
        @if (g.generation.warnings.length && g.generation.kind === 'bullets') {
          <p class="muted">The PDF uses the tailored bullets as shown, including any flagged above. Regenerate or fix the resume first if a warning matters.</p>
        }
      </div>
    }

    <div class="card">
      <h2>Recent postings</h2>
      @for (j of jobs(); track j.id) {
        <div class="row" style="justify-content: space-between; border-bottom: 1px solid var(--border); padding: .4rem 0">
          <span>{{ j.title }} <span class="muted">{{ j.company }}</span></span>
          <button class="ghost" (click)="open(j.id)">Open</button>
        </div>
      } @empty { <p class="muted">None yet.</p> }
    </div>
  `,
})
export class TriagePage {
  private api = inject(Api);
  text = signal('');
  url = signal('');
  useLlm = signal(true);
  busy = signal(false);
  tailoring = signal(false);
  downloading = signal(false);
  error = signal('');
  result = signal<Triage | null>(null);
  gen = signal<TailorResult | null>(null);
  jobs = signal<Job[]>([]);
  trackedIds = signal<Set<number>>(new Set());
  tracked = computed(() => !!this.result() && this.trackedIds().has(this.result()!.job.id));
  cost = usd;
  /** ?job=ID opens a saved posting. */
  job = input<string>();

  constructor() {
    this.loadJobs();
    effect(() => {
      const id = Number(this.job());
      if (id) this.open(id);
    });
  }

  val(e: Event) { return (e.target as HTMLInputElement).value; }

  loadJobs() { this.api.jobs().subscribe((j) => this.jobs.set(j)); }

  analyse() {
    this.busy.set(true);
    this.error.set('');
    this.gen.set(null);
    this.api.triage(this.text(), this.url() || null, this.useLlm()).subscribe({
      next: (r) => { this.result.set(r); this.busy.set(false); this.loadJobs(); },
      error: (e) => { this.error.set(errorText(e)); this.busy.set(false); },
    });
  }

  open(id: number) {
    this.gen.set(null);
    this.api.job(id).subscribe((r) => this.result.set(r));
  }

  downloadPdf(id: number) {
    this.downloading.set(true);
    this.api.generationPdf(id).subscribe({
      next: (res) => {
        const cd = res.headers.get('Content-Disposition') ?? '';
        const name = /filename="([^"]+)"/.exec(cd)?.[1] ?? 'resume.pdf';
        const url = URL.createObjectURL(res.body as Blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = name;
        a.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        this.downloading.set(false);
      },
      error: (e) => { this.error.set(errorText(e)); this.downloading.set(false); },
    });
  }

  tailor(kind: 'bullets' | 'cover_letter', regenerate = false) {
    const r = this.result();
    if (!r) return;
    this.tailoring.set(true);
    this.error.set('');
    this.api.tailor(r.job.id, kind, r.fit.recommended_resume, regenerate).subscribe({
      next: (g) => { this.gen.set(g); this.tailoring.set(false); },
      error: (e) => { this.error.set(errorText(e)); this.tailoring.set(false); },
    });
  }

  track(job: Job) {
    const r = this.result();
    this.api
      .createApplication({ company: job.company || 'Unknown', role: job.title || 'Role', job_id: job.id, resume_variant: r?.fit.recommended_resume ?? null })
      .subscribe(() => this.trackedIds.update((s) => new Set(s).add(job.id)));
  }
}
