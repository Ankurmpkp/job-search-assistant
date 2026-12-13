import { Component, inject, signal } from '@angular/core';
import { Api, Resume, errorText } from '../api';

@Component({
  selector: 'app-resumes',
  template: `
    <h1>Resumes</h1>
    <div class="card">
      <p class="muted">Paste each resume variant as plain text or Markdown, one bullet per line. Triage scores every variant and recommends one; tailoring only uses facts from the chosen resume.</p>
      <div class="row" style="margin-bottom: .5rem">
        <input style="max-width: 16rem" placeholder="Variant name, e.g. backend" [value]="name()" (input)="name.set(val($event))" />
      </div>
      <textarea style="min-height: 260px" placeholder="Resume text" [value]="text()" (input)="text.set(val($event))"></textarea>
      <div class="row" style="margin-top: .5rem">
        <button (click)="save()" [disabled]="!name().trim() || text().length < 20">Save</button>
        @if (error()) { <span class="error">{{ error() }}</span> }
      </div>
    </div>
    @for (r of resumes(); track r.id) {
      <div class="card">
        <div class="row" style="justify-content: space-between">
          <h2>{{ r.name }}</h2>
          <span class="row">
            <button class="ghost" (click)="edit(r)">Edit</button>
            <button class="ghost" (click)="remove(r)">Delete</button>
          </span>
        </div>
        <div class="muted">{{ r.bullets.length }} bullets · about {{ r.years_experience }} years</div>
        <div>@for (s of r.skills; track s) { <span class="tag">{{ s }}</span> }</div>
      </div>
    }
  `,
})
export class ResumesPage {
  private api = inject(Api);
  resumes = signal<Resume[]>([]);
  name = signal('backend');
  text = signal('');
  error = signal('');

  constructor() { this.load(); }

  val(e: Event) { return (e.target as HTMLInputElement).value; }
  load() { this.api.resumes().subscribe((r) => this.resumes.set(r)); }

  save() {
    this.api.saveResume(this.name().trim(), this.text()).subscribe({
      next: () => { this.text.set(''); this.load(); },
      error: (e) => this.error.set(errorText(e)),
    });
  }

  edit(r: Resume) {
    this.name.set(r.name);
    this.text.set(r.text);
  }

  remove(r: Resume) { this.api.deleteResume(r.name).subscribe(() => this.load()); }
}
