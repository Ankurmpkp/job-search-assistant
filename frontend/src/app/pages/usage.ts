import { Component, computed, inject, signal } from '@angular/core';
import { Api, Usage, usd } from '../api';

@Component({
  selector: 'app-usage',
  template: `
    <h1>Model cost</h1>
    @if (u(); as u) {
      <div class="grid2">
        <div class="card">
          <h2>Today</h2>
          <div class="score" [class]="u.budget.mode === 'normal' ? 'strong' : u.budget.mode === 'economy' ? 'possible' : 'stretch'">
            {{ fmt(u.budget.spent_today_usd) }}<span class="muted"> of {{ fmt(u.budget.daily_usd) }}</span>
          </div>
          <div style="background: #eef0f3; border-radius: 6px; height: 10px; overflow: hidden; margin: .5rem 0">
            <div [style.width.%]="pct()" style="height: 100%; background: var(--accent)"></div>
          </div>
          <div class="muted">
            Mode: <strong>{{ u.budget.mode }}</strong>.
            Above {{ fmt(u.budget.soft_limit_usd) }} writing tasks drop to {{ u.models.cheap }}; at the cap model calls stop until tomorrow (UTC).
          </div>
        </div>
        <div class="card">
          <h2>Last {{ u.period_days }} days</h2>
          <div class="score strong">{{ fmt(u.total_usd) }}</div>
          <div class="muted">Saved by caching: {{ fmt(u.saved_usd) }} · downgraded calls: {{ u.downgraded_calls }}</div>
          <div class="muted">Backend: {{ u.backend }} · cheap: {{ u.models.cheap }} · smart: {{ u.models.smart }}</div>
        </div>
      </div>

      <div class="card">
        <h2>Per day</h2>
        <div style="display: flex; align-items: flex-end; gap: 6px; height: 120px">
          @for (d of u.per_day; track d.date) {
            <div style="flex: 1; display: flex; flex-direction: column; align-items: center; gap: 4px">
              <div [title]="d.date + ': ' + fmt(d.cost_usd) + ', ' + d.calls + ' calls'"
                   [style.height.px]="barHeight(d.cost_usd)" style="width: 100%; background: var(--accent); border-radius: 4px 4px 0 0; min-height: 2px"></div>
              <span class="muted" style="font-size: .7rem">{{ d.date.slice(5) }}</span>
            </div>
          }
        </div>
      </div>

      <div class="grid2">
        @for (g of [{ title: 'By feature', rows: u.by_feature }, { title: 'By model', rows: u.by_model }]; track g.title) {
          <div class="card">
            <h2>{{ g.title }}</h2>
            <table>
              <tr><th></th><th class="num">Calls</th><th class="num">Cache hits</th><th class="num">Tokens in/out</th><th class="num">Cost</th></tr>
              @for (r of g.rows; track r.key) {
                <tr>
                  <td>{{ r.key }}</td><td class="num">{{ r.calls }}</td><td class="num">{{ r.cache_hits }}</td>
                  <td class="num">{{ r.input_tokens + r.cache_read_tokens }}/{{ r.output_tokens }}</td><td class="num">{{ fmt(r.cost_usd) }}</td>
                </tr>
              } @empty { <tr><td colspan="5" class="muted">No calls yet.</td></tr> }
            </table>
          </div>
        }
      </div>
    } @else { <p class="muted">Loading…</p> }
  `,
})
export class UsagePage {
  private api = inject(Api);
  u = signal<Usage | null>(null);
  fmt = usd;
  pct = computed(() => {
    const b = this.u()?.budget;
    return b ? Math.min(100, (100 * b.spent_today_usd) / b.daily_usd) : 0;
  });
  private max = computed(() => Math.max(0.0001, ...(this.u()?.per_day.map((d) => d.cost_usd) ?? [0])));

  constructor() { this.api.usage(7).subscribe((u) => this.u.set(u)); }

  barHeight(v: number) { return Math.round((100 * v) / this.max()); }
}
