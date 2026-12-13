import { Component, inject, signal } from '@angular/core';
import { Api, Application, STAGES, errorText } from '../api';

const NEXT: Record<string, string[]> = {
  saved: ['applied', 'withdrawn'],
  applied: ['screening', 'interview', 'rejected', 'withdrawn'],
  screening: ['interview', 'rejected', 'withdrawn'],
  interview: ['interview', 'offer', 'rejected', 'withdrawn'],
  offer: ['rejected', 'withdrawn'],
  rejected: [],
  withdrawn: [],
};

@Component({
  selector: 'app-tracker',
  template: `
    <div class="row" style="justify-content: space-between">
      <h1>Application tracker</h1>
      @if (hasTsenta()) {
        <button class="ghost" (click)="sync()" [disabled]="syncing()">{{ syncing() ? 'Checking Tsenta…' : 'Sync Tsenta status' }}</button>
      }
    </div>
    @if (syncNote()) { <p class="muted">{{ syncNote() }}</p> }
    @if (due().length) {
      <div class="card" style="border-color: var(--warn)">
        <h2>Follow-ups due ({{ due().length }})</h2>
        @for (a of due(); track a.id) {
          <div class="row" style="justify-content: space-between; padding: .25rem 0">
            <span><strong>{{ a.company }}</strong> · {{ a.role }} <span class="tag">{{ a.stage }}</span> <span class="muted">due {{ a.follow_up_on }}</span></span>
            <span class="row"><button class="ghost" (click)="snooze(a, 3)">Snooze 3d</button></span>
          </div>
        }
      </div>
    }

    <div class="card">
      <h2>Add application</h2>
      <div class="row">
        <input style="flex: 1" placeholder="Company" [value]="company()" (input)="company.set(val($event))" />
        <input style="flex: 1" placeholder="Role" [value]="role()" (input)="role.set(val($event))" />
        <select style="width: 9rem" [value]="stage()" (change)="stage.set(val($event))">
          @for (s of stages.slice(0, 3); track s) { <option [value]="s">{{ s }}</option> }
        </select>
        <button (click)="add()" [disabled]="!company() || !role()">Add</button>
      </div>
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>

    <div class="card">
      <div class="row" style="margin-bottom: .5rem">
        @for (s of counts(); track s.stage) { <span class="tag">{{ s.stage }} {{ s.n }}</span> }
      </div>
      <table>
        <tr><th>Company</th><th>Role</th><th>Stage</th><th>Applied</th><th>Follow up</th><th>Move to</th><th></th></tr>
        @for (a of apps(); track a.id) {
          <tr>
            <td>{{ a.company }}</td>
            <td>{{ a.role }} @if (a.resume_variant) { <span class="muted">({{ a.resume_variant }})</span> }</td>
            <td><span class="tag">{{ a.stage }}</span>
              @if (a.external; as x) {
                <div class="muted">Tsenta: {{ x.status || 'sent' }}
                  @if (x.approval_url && !x.final) { · <a [href]="x.approval_url" target="_blank" rel="noopener">approve</a> }
                </div>
              }
            </td>
            <td class="muted">{{ a.applied_on ?? '-' }}</td>
            <td class="muted">{{ a.follow_up_on ?? '-' }}</td>
            <td>
              @if (next(a.stage).length) {
                <select style="width: 9rem" (change)="move(a, val($event)); reset($event)">
                  <option value="">choose…</option>
                  @for (s of next(a.stage); track s) { <option [value]="s">{{ s }}</option> }
                </select>
              }
            </td>
            <td><button class="ghost" (click)="remove(a)">✕</button></td>
          </tr>
        } @empty { <tr><td colspan="7" class="muted">No applications yet.</td></tr> }
      </table>
    </div>
  `,
})
export class TrackerPage {
  private api = inject(Api);
  stages = STAGES;
  apps = signal<Application[]>([]);
  due = signal<Application[]>([]);
  counts = signal<{ stage: string; n: number }[]>([]);
  company = signal('');
  role = signal('');
  stage = signal('saved');
  error = signal('');
  syncing = signal(false);
  syncNote = signal('');

  constructor() { this.load(); }

  hasTsenta() { return this.apps().some((a) => a.external?.service === 'tsenta'); }

  sync() {
    this.syncing.set(true);
    this.api.tsentaSync().subscribe({
      next: (r) => {
        const moved = r.results.filter((x) => x.moved_to_applied).length;
        this.syncNote.set(`Checked ${r.checked} Tsenta application(s); ${moved} moved to applied.`);
        this.syncing.set(false);
        this.load();
      },
      error: (e) => { this.syncing.set(false); this.error.set(errorText(e)); },
    });
  }

  val(e: Event) { return (e.target as HTMLInputElement).value; }
  reset(e: Event) { (e.target as HTMLSelectElement).value = ''; }
  next(stage: string) { return NEXT[stage] ?? []; }

  load() {
    this.api.applications().subscribe((a) => {
      this.apps.set(a);
      this.counts.set(STAGES.map((s) => ({ stage: s, n: a.filter((x) => x.stage === s).length })).filter((c) => c.n));
    });
    this.api.due().subscribe((d) => this.due.set(d));
  }

  add() {
    this.api.createApplication({ company: this.company(), role: this.role(), stage: this.stage() as any }).subscribe({
      next: () => { this.company.set(''); this.role.set(''); this.load(); },
      error: (e) => this.error.set(errorText(e)),
    });
  }

  move(a: Application, stage: string) {
    if (!stage) return;
    this.api.updateApplication(a.id, { stage }).subscribe({ next: () => this.load(), error: (e) => this.error.set(errorText(e)) });
  }

  snooze(a: Application, days: number) {
    this.api.updateApplication(a.id, { snooze_days: days }).subscribe(() => this.load());
  }

  remove(a: Application) {
    this.api.deleteApplication(a.id).subscribe(() => this.load());
  }
}
