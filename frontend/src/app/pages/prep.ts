import { HttpClient } from '@angular/common/http';
import { Component, DestroyRef, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { errorText, usd } from '../api';

export interface PrepItem {
  id: number;
  company: string;
  external_id: string;
  title: string;
  location: string;
  url: string;
  posted_on: string | null;
  queued_on: string;
  fit: number | null;
  resume: string | null;
  why: string;
  status: 'new' | 'hold' | 'check' | 'approved' | 'applying' | 'needs_you' | 'failed' | 'applied' | 'skipped' | 'expired';
  apply_note: string;
  job_id: number | null;
  agent_run_id: number | null;
  application_id: number | null;
  updated_at: string;
}

export interface PrepSlots { sent: number; limit: number | null; window_days: number; open: number | null }

export interface PrepCompany {
  key: string;
  name: string;
  enabled: boolean;
  app_limit: number;
  window_days: number;
  per_run: number;
  min_fit: number;
  bot_pause: boolean;
  slots: PrepSlots;
  items: PrepItem[];
}

export interface PrepCompanyRun {
  name: string; listed: number; new: number; checked: number; kept: number; queued_new: number; queued_hold: number;
  check: number; expired: number; dropped: Record<string, number>; error: string; left_for_next_run: number;
  baseline?: number;
}

export interface PrepRun {
  id: number;
  started_at: string;
  finished_at: string | null;
  trigger: 'manual' | 'schedule';
  status: 'running' | 'done' | 'error';
  companies: Record<string, PrepCompanyRun>;
  agent_runs: number;
  cost_usd: number;
  email: string;
}

export interface PrepBot { online: boolean; last_seen: string | null; host: string }
interface Overview { companies: PrepCompany[]; last_run: PrepRun | null; email_configured: boolean; agent_runs_per_day: number; bot?: PrepBot }

@Component({
  selector: 'app-prep',
  imports: [RouterLink],
  template: `
    <div class="row" style="justify-content: space-between">
      <h1>Daily prep</h1>
      <button (click)="runNow()" [disabled]="running()">{{ running() ? 'Scanning careers sites… (a few minutes)' : 'Run now' }}</button>
    </div>
    <div class="card">
      <p class="muted" style="margin-top: 0">
        Every weekday evening the app checks Amazon, Microsoft, Apple and Meta for new US roles. It drops roles by title, level,
        more than 4 years required and clearance, scores the rest against your resumes, and queues the strong ones within each
        company's limit. The agent prepares a tailored resume for the top {{ data()?.agent_runs_per_day ?? 5 }}, and you get an
        email with the list. Click Approve on the roles you want: the apply bot on your Mac fills and submits those
        applications with the tailored resume (or stops before Submit, if "I click Submit" is ticked). Nothing is submitted without your Approve.
      </p>
      @if (data()?.last_run; as r) {
        <p style="margin-bottom: 0">
          Last run {{ when(r.started_at) }} ({{ r.trigger === 'schedule' ? 'scheduled' : 'manual' }}) · {{ r.status }} ·
          {{ r.agent_runs }} resumes prepared · {{ usd(r.cost_usd) }} ·
          email {{ r.email || 'not sent' }}
        </p>
      } @else { <p class="muted" style="margin-bottom: 0">No runs yet. Click Run now to fill the queue.</p> }
      @if (data()?.bot; as b) {
        @if (b.online) {
          <p class="muted" style="margin-bottom: 0">Apply bot running on {{ b.host || 'your Mac' }} · checked in {{ when(b.last_seen!) }}. Approved roles start within a minute.</p>
        } @else {
          <p class="warnbox">The apply bot on your Mac isn't running{{ b.last_seen ? ' (last seen ' + when(b.last_seen) + ')' : '' }}, so approved roles wait.
            Start it once with <code>python apply_bot.py install</code> in the apply_bot folder; after that it starts at every login.</p>
        }
      }
      @if (data() && !data()!.email_configured) {
        <p class="warnbox">The daily email is off: set SMTP_USER and SMTP_PASSWORD (a Gmail app password) on the server.</p>
      }
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>

    @for (c of data()?.companies ?? []; track c.key) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h2 style="margin: 0">{{ c.name }} @if (!c.enabled) { <span class="tag">off</span> }</h2>
          <span>
            <label class="muted" title="The bot fills the form and leaves Submit to you in its window">
              <input type="checkbox" style="width: auto" [checked]="c.bot_pause" (change)="setPause(c.key, $any($event.target).checked)" /> I click Submit
            </label>
            <span class="tag" [class.bad]="c.slots.open === 0">{{ slotText(c.slots) }}</span>
            <button class="ghost" (click)="toggleEdit(c.key)">Limits</button>
          </span>
        </div>
        @if (runLine(c.key); as line) { <p class="muted">{{ line }}</p> }
        @if (editing() === c.key) {
          <div class="row" style="margin: .5rem 0">
            <label class="muted"><input type="checkbox" style="width: auto" [checked]="c.enabled" #en /> scan</label>
            <label class="muted">limit <input type="number" style="width: 5rem" [value]="c.app_limit" #lim /></label>
            <label class="muted">window days (0 = open apps) <input type="number" style="width: 5rem" [value]="c.window_days" #win /></label>
            <label class="muted">new per run <input type="number" style="width: 5rem" [value]="c.per_run" #per /></label>
            <label class="muted">min fit <input type="number" style="width: 5rem" [value]="c.min_fit" #fit /></label>
            <button (click)="saveLimits(c.key, en.checked, +lim.value, +win.value, +per.value, +fit.value)">Save</button>
          </div>
        }
        @if (c.items.length) {
          <table>
            <tr><th>#</th><th class="num">Fit</th><th>Role</th><th>Location</th><th>Posted</th><th>Why / main gap</th><th>Status</th><th></th></tr>
            @for (it of c.items; track it.id; let i = $index) {
              <tr>
                <td>{{ i + 1 }}</td>
                <td class="num"><strong>{{ it.fit ?? '–' }}</strong></td>
                <td><a [href]="it.url" target="_blank" rel="noopener">{{ it.title }}</a><div class="muted">{{ it.external_id }}</div></td>
                <td class="muted">{{ it.location }}</td>
                <td class="muted" style="white-space: nowrap">{{ it.posted_on ?? '' }}</td>
                <td class="muted">{{ it.why }}</td>
                <td>
                  <span class="tag" [class.good]="it.status === 'new' || it.status === 'approved'"
                        [class.warn]="it.status === 'check' || it.status === 'needs_you'" [class.bad]="it.status === 'failed'">{{ label(it.status) }}</span>
                  @if (it.apply_note) { <div class="muted" style="max-width: 18rem">{{ it.apply_note }}</div> }
                </td>
                <td style="white-space: nowrap">
                  @if (it.agent_run_id) {
                    <a [routerLink]="['/agent/runs', it.agent_run_id]">Review resume</a>
                  } @else if (it.job_id) {
                    <button class="ghost" (click)="prepare(it)" [disabled]="busyId() === it.id">{{ busyId() === it.id ? 'Preparing…' : 'Prepare' }}</button>
                  }
                  @if (it.status === 'approved' || it.status === 'applying') {
                    <button class="ghost" (click)="act(it, 'unapprove')" [disabled]="busyId() === it.id">Cancel</button>
                  } @else {
                    <button (click)="act(it, 'approve')" [disabled]="busyId() === it.id">{{ busyId() === it.id ? 'Working…' : (it.status === 'needs_you' || it.status === 'failed' ? 'Retry' : 'Approve') }}</button>
                  }
                  <button class="ghost" (click)="act(it, 'applied')" [disabled]="busyId() === it.id">I applied</button>
                  <button class="ghost" (click)="act(it, 'skip')" [disabled]="busyId() === it.id">Skip</button>
                </td>
              </tr>
            }
          </table>
          <p class="muted">Approved roles are applied by the apply bot on your Mac (apply_bot/README.md). Don't send these through Tsenta: on Amazon it can submit for real.</p>
        } @else {
          <p class="muted">No roles waiting.</p>
        }
      </div>
    }

    <button class="ghost" (click)="toggleHistory()">{{ history() ? 'Hide history' : 'Show history' }}</button>
    @if (history(); as h) {
      <div class="card" style="margin-top: .75rem">
        @if (!h.length) { <p class="muted">Nothing applied, skipped or expired yet.</p> }
        <table>
          @for (it of h; track it.id) {
            <tr>
              <td>{{ it.company }}</td>
              <td><a [href]="it.url" target="_blank" rel="noopener">{{ it.title }}</a></td>
              <td class="num">{{ it.fit ?? '–' }}</td>
              <td><span class="tag">{{ it.status.toUpperCase() }}</span></td>
              <td class="muted">{{ it.updated_at.slice(0, 10) }}</td>
            </tr>
          }
        </table>
      </div>
    }
  `,
})
export class PrepPage {
  private http = inject(HttpClient);
  data = signal<Overview | null>(null);
  history = signal<PrepItem[] | null>(null);
  running = signal(false);
  busyId = signal<number | null>(null);
  editing = signal<string | null>(null);
  error = signal('');
  usd = usd;

  constructor() {
    this.load();
    // While the bot has work, refresh so APPROVED → APPLYING → APPLIED / NEEDS YOU shows up without reloading.
    const t = setInterval(() => { if (this.botBusy()) this.load(); }, 10000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  botBusy() {
    return (this.data()?.companies ?? []).some((c) => c.items.some((i) => i.status === 'approved' || i.status === 'applying'));
  }

  setPause(key: string, bot_pause: boolean) {
    this.http.patch(`/api/prep/companies/${key}`, { bot_pause }).subscribe({
      next: () => this.load(),
      error: (e) => this.error.set(errorText(e)),
    });
  }

  load() {
    this.http.get<Overview>('/api/prep').subscribe({
      next: (d) => this.data.set(d),
      error: (e) => this.error.set(errorText(e)),
    });
  }

  runNow() {
    this.running.set(true);
    this.error.set('');
    this.http.post<PrepRun>('/api/prep/run', {}).subscribe({
      next: () => { this.running.set(false); this.load(); },
      error: (e) => { this.running.set(false); this.error.set(errorText(e)); this.load(); },
    });
  }

  prepare(it: PrepItem) { this.rowCall(it, 'prepare'); }
  act(it: PrepItem, what: 'applied' | 'skip' | 'approve' | 'unapprove') { this.rowCall(it, what); }

  label(s: PrepItem['status']) {
    return ({ needs_you: 'NEEDS YOU', applying: 'APPLYING…', approved: 'APPROVED' } as Record<string, string>)[s] ?? s.toUpperCase();
  }

  private rowCall(it: PrepItem, what: string) {
    this.busyId.set(it.id);
    this.error.set('');
    this.http.post<PrepItem>(`/api/prep/items/${it.id}/${what}`, {}).subscribe({
      next: () => { this.busyId.set(null); this.load(); if (this.history()) this.loadHistory(); },
      error: (e) => { this.busyId.set(null); this.error.set(errorText(e)); },
    });
  }

  toggleEdit(key: string) { this.editing.set(this.editing() === key ? null : key); }

  saveLimits(key: string, enabled: boolean, app_limit: number, window_days: number, per_run: number, min_fit: number) {
    this.http.patch(`/api/prep/companies/${key}`, { enabled, app_limit, window_days, per_run, min_fit }).subscribe({
      next: () => { this.editing.set(null); this.load(); },
      error: (e) => this.error.set(errorText(e)),
    });
  }

  toggleHistory() { if (this.history()) this.history.set(null); else this.loadHistory(); }
  loadHistory() { this.http.get<PrepItem[]>('/api/prep/history').subscribe((h) => this.history.set(h)); }

  slotText(s: PrepSlots) {
    if (!s.limit) return `${s.sent} applied · no limit`;
    return s.window_days
      ? `${s.sent} of ${s.limit} in ${s.window_days} days · ${s.open} open`
      : `${s.sent} of ${s.limit} open apps · ${s.open} slots left`;
  }

  runLine(key: string) {
    const r = this.data()?.last_run?.companies?.[key];
    if (!r) return '';
    if (r.error) return `Last scan problem: ${r.error}`;
    const parts = [`Last run: ${r.new} new postings, ${r.checked} read in full, ${r.kept} kept`];
    if (r.expired) parts.push(`${r.expired} expired`);
    if (r.check) parts.push(`${r.check} to check by hand`);
    if (r.left_for_next_run) parts.push(`${r.left_for_next_run} left for the next run`);
    if (r.baseline) parts.push(`first run: ${r.baseline} existing roles marked as seen`);
    const drops = Object.entries(r.dropped ?? {}).sort((a, b) => b[1] - a[1]).slice(0, 4).map(([k, v]) => `${k} ${v}`);
    if (drops.length) parts.push(`dropped: ${drops.join(', ')}`);
    return parts.join(' · ');
  }

  when(iso: string) { return new Date(iso).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit', month: 'short', day: 'numeric' }); }
}
