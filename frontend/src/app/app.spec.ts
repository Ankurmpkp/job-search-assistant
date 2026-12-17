import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { App } from './app';
import { Api, usd } from './api';

describe('App', () => {
  beforeEach(async () => {
    await TestBed.configureTestingModule({
      imports: [App],
      providers: [provideRouter([]), provideHttpClient(), provideHttpClientTesting()],
    }).compileComponents();
  });

  it('renders the navigation', async () => {
    const fixture = TestBed.createComponent(App);
    await fixture.whenStable();
    const links = Array.from((fixture.nativeElement as HTMLElement).querySelectorAll('nav a')).map((a) => a.textContent?.trim());
    expect(links).toEqual(['Triage', 'Agent', 'Daily prep', 'Tracker', 'Assistant', 'Cost', 'Resumes', 'Settings']);
  });
});

describe('Api', () => {
  it('posts triage requests to the backend', () => {
    TestBed.configureTestingModule({ providers: [provideHttpClient(), provideHttpClientTesting()] });
    const api = TestBed.inject(Api);
    const http = TestBed.inject(HttpTestingController);
    api.triage('job text', null).subscribe();
    const req = http.expectOne('/api/jobs/triage');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual({ text: 'job text', url: null, use_llm: true });
    req.flush({});
    http.verify();
  });
});

describe('usd', () => {
  it('shows small amounts with four decimals', () => {
    expect(usd(0)).toBe('$0');
    expect(usd(0.00042)).toBe('$0.0004');
    expect(usd(1.5)).toBe('$1.50');
  });
});
