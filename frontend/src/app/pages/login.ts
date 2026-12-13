import { Component, inject, input, signal } from '@angular/core';
import { Router } from '@angular/router';
import { tokenStore } from '../auth';

@Component({
  selector: 'app-login',
  template: `
    <h1>Sign in</h1>
    <div class="card" style="max-width: 480px">
      <p class="muted">This instance is protected. Enter the API token set as API_TOKEN on the server.</p>
      <input type="password" placeholder="API token" [value]="token()" (input)="token.set(val($event))" (keydown.enter)="save()" />
      <div class="row" style="margin-top: .5rem"><button (click)="save()" [disabled]="!token()">Continue</button></div>
    </div>
  `,
})
export class LoginPage {
  private router = inject(Router);
  next = input<string>();
  token = signal('');

  val(e: Event) { return (e.target as HTMLInputElement).value; }

  save() {
    tokenStore.set(this.token().trim());
    this.router.navigateByUrl(this.next() || '/triage');
  }
}
