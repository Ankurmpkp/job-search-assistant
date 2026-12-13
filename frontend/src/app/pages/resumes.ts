import { Component, inject, signal } from '@angular/core';
import { Api, Resume, errorText } from '../api';

@Component({
  selector: 'app-resumes',
  template: `
    <h1>Resumes</h1>
    <div class="card">
      <p class="muted">Upload each resume variant as a PDF (or .txt/.md), or paste the text. Triage scores every variant and recommends one; tailoring only uses facts from the chosen resume.</p>
      <div class="row" style="margin-bottom: .5rem">
        <input style="max-width: 16rem" placeholder="Variant name, e.g. backend" [value]="name()" (input)="name.set(val($event))" />
        <label class="button ghost" style="cursor: pointer">
          {{ uploading() ? 'Reading…' : 'Upload PDF' }}
          <input type="file" accept=".pdf,.txt,.md,application/pdf,text/plain,text/markdown" hidden
                 [disabled]="!name().trim() || uploading()" (change)="upload($event)" />
        </label>
        @if (notice()) { <span class="muted">{{ notice() }}</span> }
      </div>
      <details [open]="text().length > 0">
        <summary class="muted">Or paste text</summary>
      <textarea style="min-height: 260px" placeholder="Resume text" [value]="text()" (input)="text.set(val($event))"></textarea>
      <div class="row" style="margin-top: .5rem">
        <button (click)="save()" [disabled]="!name().trim() || text().length < 20">Save</button>
      </div>
      </details>
      @if (error()) { <p class="error">{{ error() }}</p> }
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
  notice = signal('');
  uploading = signal(false);

  constructor() { this.load(); }

  val(e: Event) { return (e.target as HTMLInputElement).value; }
  load() { this.api.resumes().subscribe((r) => this.resumes.set(r)); }

  save() {
    this.api.saveResume(this.name().trim(), this.text()).subscribe({
      next: () => { this.text.set(''); this.load(); },
      error: (e) => this.error.set(errorText(e)),
    });
  }

  upload(e: Event) {
    const input = e.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file || !this.name().trim()) return;
    this.error.set('');
    this.notice.set('');
    this.uploading.set(true);
    this.api.uploadResume(this.name().trim(), file).subscribe({
      next: (r) => {
        this.uploading.set(false);
        this.notice.set(`Saved "${r.name}": ${r.bullets.length} bullets, ${r.skills.length} skills found. Use Edit to fix anything the PDF mangled.`);
        this.load();
      },
      error: (err) => { this.uploading.set(false); this.error.set(errorText(err)); },
    });
  }

  edit(r: Resume) {
    this.name.set(r.name);
    this.text.set(r.text);
  }

  remove(r: Resume) { this.api.deleteResume(r.name).subscribe(() => this.load()); }
}
