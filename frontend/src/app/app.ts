import { Component } from '@angular/core';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive],
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  readonly links = [
    { path: '/triage', label: 'Triage' },
    { path: '/agent', label: 'Agent' },
    { path: '/prep', label: 'Daily prep' },
    { path: '/tracker', label: 'Tracker' },
    { path: '/chat', label: 'Assistant' },
    { path: '/usage', label: 'Cost' },
    { path: '/resumes', label: 'Resumes' },
    { path: '/settings', label: 'Settings' },
  ];
}
