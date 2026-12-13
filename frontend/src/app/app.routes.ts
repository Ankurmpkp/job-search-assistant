import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'triage' },
  { path: 'triage', loadComponent: () => import('./pages/triage').then((m) => m.TriagePage), title: 'Triage' },
  { path: 'agent/runs/:id', loadComponent: () => import('./pages/run-review').then((m) => m.RunReviewPage), title: 'Review run' },
  { path: 'agent', loadComponent: () => import('./pages/agent').then((m) => m.AgentPage), title: 'Agent' },
  { path: 'prep', loadComponent: () => import('./pages/prep').then((m) => m.PrepPage), title: 'Daily prep' },
  { path: 'tracker', loadComponent: () => import('./pages/tracker').then((m) => m.TrackerPage), title: 'Tracker' },
  { path: 'chat', loadComponent: () => import('./pages/chat').then((m) => m.ChatPage), title: 'Assistant' },
  { path: 'usage', loadComponent: () => import('./pages/usage').then((m) => m.UsagePage), title: 'Cost' },
  { path: 'resumes', loadComponent: () => import('./pages/resumes').then((m) => m.ResumesPage), title: 'Resumes' },
  { path: 'settings', loadComponent: () => import('./pages/settings').then((m) => m.SettingsPage), title: 'Settings' },
  { path: 'login', loadComponent: () => import('./pages/login').then((m) => m.LoginPage), title: 'Sign in' },
  { path: '**', redirectTo: 'triage' },
];
