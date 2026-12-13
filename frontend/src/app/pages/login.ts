import { HttpClient } from '@angular/common/http';
import { Component, inject, input, signal } from '@angular/core';
import { Router } from '@angular/router';
import { tokenStore } from '../auth';

@Component({
  selector: 'app-login',
  template: `
    <h1>Sign in</h1>
    <div class="card" style="max-width: 480px">
      <p class="muted">This instance is protected. Enter the token set as API_TOKEN on the server (not your Anthropic key).</p>
      <input type="password" placeholder="API token" [value]="token()" (input)="token.set(val($event))" (keydown.enter)="save()" />
      @if (error()) { <p class="error" style="color: var(--bad)">{{ error() }}</p> }
      <div class="row" style="margin-top: .5rem"><button (click)="save()" [disabled]="!token() || busy()">Continue</button></div>
    </div>
  `,
})
export class LoginPage {
  private router = inject(Router);
  private http = inject(HttpClient);
  next = input<string>();
  token = signal('');
  error = signal('');
  busy = signal(false);

  val(e: Event) { return (e.target as HTMLInputElement).value; }

  save() {
    const t = this.token().trim();
    if (!t) return;
    if (t.startsWith('sk-ant-')) {
      this.error.set('That is an Anthropic API key. Use the API_TOKEN value you set on the server instead.');
      return;
    }
    this.busy.set(true);
    this.error.set('');
    this.http.get('/api/usage', { params: { days: 1 }, headers: { Authorization: `Bearer ${t}` } }).subscribe({
      next: () => {
        tokenStore.set(t);
        const dest = this.next();
        this.router.navigateByUrl(dest && !dest.startsWith('/login') ? dest : '/triage');
      },
      error: (e) => {
        this.busy.set(false);
        this.error.set(e.status === 401 ? 'Token does not match API_TOKEN on the server.' : `Server error (${e.status}). Try again in a few seconds.`);
      },
    });
  }
}
