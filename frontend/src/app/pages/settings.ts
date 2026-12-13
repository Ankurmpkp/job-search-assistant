import { Component, inject, input, signal } from '@angular/core';
import { Api, errorText } from '../api';

@Component({
  selector: 'app-settings',
  template: `
    <h1>Settings</h1>
    <div class="card">
      <h2>Tsenta (apply service)</h2>
      <p class="muted">Connect your Tsenta account so the agent can send a tailored resume to Tsenta for you.
        Every application still waits for your approval on Tsenta before anything is sent.</p>
      @if (tsenta() === 'connected') { <p class="tag">Connected just now</p> }
      @if (tsenta() === 'error') { <p class="error">Connection failed: {{ reason() }}</p> }
      @if (status(); as s) {
        @if (s.connected) {
          <p>Connected{{ s.connected_at ? ' since ' + s.connected_at.slice(0, 10) : '' }}.</p>
          <button class="ghost" (click)="disconnect()">Disconnect</button>
        } @else {
          <button (click)="connect()" [disabled]="busy()">{{ busy() ? 'Opening Tsenta…' : 'Connect Tsenta' }}</button>
        }
      }
      @if (error()) { <p class="error">{{ error() }}</p> }
    </div>
  `,
})
export class SettingsPage {
  private api = inject(Api);
  tsenta = input<string>();
  reason = input<string>();
  status = signal<{ connected: boolean; connected_at: string | null } | null>(null);
  busy = signal(false);
  error = signal('');

  constructor() { this.load(); }
  load() { this.api.tsentaStatus().subscribe((s) => this.status.set(s)); }

  connect() {
    this.busy.set(true);
    this.api.tsentaConnect().subscribe({
      next: (r) => { window.location.href = r.authorize_url; },
      error: (e) => { this.busy.set(false); this.error.set(errorText(e)); },
    });
  }

  disconnect() { this.api.tsentaDisconnect().subscribe(() => this.load()); }
}
