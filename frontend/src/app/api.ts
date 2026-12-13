import { HttpClient } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';

export interface Resume {
  id: number;
  name: string;
  text: string;
  skills: string[];
  years_experience: number;
  updated_at: string;
  bullets: { id: number; section: string; text: string; skills: string[] }[];
}

export interface Job {
  id: number;
  url: string | null;
  title: string;
  company: string;
  location: string;
  seniority: string;
  remote: boolean | null;
  min_years: number | null;
  must_have: string[];
  nice_to_have: string[];
  summary: string[];
  extracted_by: string;
  created_at: string;
}

export interface AgentStep {
  thought: string;
  action: string;
  resume: string;
  observation: string;
  decision_cost_usd: number;
  action_cost_usd?: number;
}

export interface AgentRun {
  id: number;
  job_id: number | null;
  status: 'done' | 'stopped' | 'error' | 'running';
  verdict: '' | 'apply' | 'maybe' | 'skip';
  summary: string;
  steps: AgentStep[];
  cost_usd: number;
  created_at: string;
  job?: Job | null;
  fit?: { fits: Fit[]; recommended_resume: string | null } | null;
  generations?: Record<string, number>;
  application_id?: number | null;
  approval_url?: string | null;
  decision?: '' | 'applied' | 'skipped';
}

export interface ReviewMessage {
  role: 'user' | 'assistant';
  content: string;
  at: string;
  changed?: string[];
  cost_usd?: number;
}

export interface RunDetail {
  run: AgentRun;
  job: Job | null;
  fit: { fits: Fit[]; recommended_resume: string | null } | null;
  bullets: Generation | null;
  cover_letter: Generation | null;
  application: Application | null;
  messages: ReviewMessage[];
  resumes: string[];
}

export interface Fit {
  resume: string;
  score: number;
  verdict: 'strong' | 'possible' | 'stretch';
  matched: string[];
  gaps: string[];
  nice_matched: string[];
  years_note: string;
}

export interface Triage {
  job: Job;
  cached: boolean;
  notes: string[];
  fit: { fits: Fit[]; recommended_resume: string | null; frontend_share: number };
}

export interface Generation {
  id: number;
  job_id: number;
  kind: 'bullets' | 'cover_letter';
  output: any;
  warnings: string[];
  created_at: string;
}

export interface TailorResult {
  generation: Generation;
  resume: string;
  cost_usd: number;
  cache_hit: boolean;
  downgraded: boolean;
}

export const STAGES = ['saved', 'applied', 'screening', 'interview', 'offer', 'rejected', 'withdrawn'] as const;
export type Stage = (typeof STAGES)[number];

export interface Application {
  id: number;
  job_id: number | null;
  company: string;
  role: string;
  stage: Stage;
  resume_variant: string | null;
  applied_on: string | null;
  follow_up_on: string | null;
  notes: string;
  source?: 'manual' | 'agent';
  external?: {
    service: string; application_id: string; approval_url?: string; status?: string; final?: boolean;
    failed?: boolean; tracked_id?: string; tracker_status?: string; sync_error?: string;
  } | null;
  events: { from_stage: string | null; to_stage: string; note: string; created_at: string }[];
}

export interface ChatTurn {
  role: 'user' | 'assistant';
  content: string;
}

export interface ChatReply {
  reply: string;
  route: 'command' | 'refused' | 'model';
  gate: 'rules' | 'model' | 'none';
  cost_usd: number;
  model: string | null;
}

export interface UsageGroup {
  key: string;
  calls: number;
  cache_hits: number;
  input_tokens: number;
  cache_read_tokens: number;
  output_tokens: number;
  cost_usd: number;
  saved_usd: number;
}

export interface Usage {
  budget: {
    daily_usd: number;
    spent_today_usd: number;
    remaining_today_usd: number;
    soft_limit_usd: number;
    mode: 'normal' | 'economy' | 'blocked';
  };
  period_days: number;
  total_usd: number;
  saved_usd: number;
  downgraded_calls: number;
  per_day: { date: string; cost_usd: number; saved_usd: number; calls: number }[];
  by_feature: UsageGroup[];
  by_model: UsageGroup[];
  backend: string;
  models: { cheap: string; smart: string };
}

@Injectable({ providedIn: 'root' })
export class Api {
  private http = inject(HttpClient);
  private base = '/api';

  resumes() { return this.http.get<Resume[]>(`${this.base}/resumes`); }
  saveResume(name: string, text: string) { return this.http.put<Resume>(`${this.base}/resumes`, { name, text }); }
  uploadResume(name: string, file: File) {
    const form = new FormData();
    form.append('name', name);
    form.append('file', file);
    return this.http.post<Resume>(`${this.base}/resumes/upload`, form);
  }
  generationPdf(id: number) {
    return this.http.get(`${this.base}/generations/${id}/pdf`, { responseType: 'blob', observe: 'response' });
  }
  agentRun(body: { url?: string; text?: string; job_id?: number; allow_cover_letter: boolean; auto_apply?: boolean }) {
    return this.http.post<AgentRun>(`${this.base}/agent/run`, body);
  }
  agentRuns() { return this.http.get<AgentRun[]>(`${this.base}/agent/runs`); }
  runDetail(id: number) { return this.http.get<RunDetail>(`${this.base}/agent/runs/${id}`); }
  runMessage(id: number, message: string) {
    return this.http.post<RunDetail>(`${this.base}/agent/runs/${id}/messages`, { message });
  }
  runBullets(id: number, bullets: { source_id: number; text: string }[]) {
    return this.http.put<RunDetail>(`${this.base}/agent/runs/${id}/bullets`, { bullets });
  }
  runLetter(id: number, letter: string) { return this.http.put<RunDetail>(`${this.base}/agent/runs/${id}/letter`, { letter }); }
  runRetailor(id: number, kind: 'bullets' | 'cover_letter', resume?: string) {
    return this.http.post<RunDetail>(`${this.base}/agent/runs/${id}/retailor`, { kind, resume });
  }
  runDecision(id: number, decision: 'apply' | 'skip', include_letter = true) {
    return this.http.post<{ decision: string; application_id: number | null; approval_url: string | null; already_sent?: boolean }>(
      `${this.base}/agent/runs/${id}/decision`, { decision, include_letter });
  }
  tsentaStatus() { return this.http.get<{ connected: boolean; connected_at: string | null }>(`${this.base}/tsenta/status`); }
  tsentaConnect() { return this.http.post<{ authorize_url: string }>(`${this.base}/tsenta/connect`, {}); }
  tsentaDisconnect() { return this.http.post<void>(`${this.base}/tsenta/disconnect`, {}); }
  tsentaSync() { return this.http.post<{ checked: number; results: any[] }>(`${this.base}/tsenta/sync`, {}); }
  deleteResume(name: string) { return this.http.delete<void>(`${this.base}/resumes/${encodeURIComponent(name)}`); }

  triage(text: string, url: string | null, use_llm = true) {
    return this.http.post<Triage>(`${this.base}/jobs/triage`, { text, url, use_llm });
  }
  jobs() { return this.http.get<Job[]>(`${this.base}/jobs`); }
  job(id: number) { return this.http.get<Triage>(`${this.base}/jobs/${id}`); }
  tailor(id: number, kind: 'bullets' | 'cover_letter', resume: string | null, regenerate = false) {
    return this.http.post<TailorResult>(`${this.base}/jobs/${id}/tailor`, { kind, resume, regenerate });
  }

  applications() { return this.http.get<Application[]>(`${this.base}/applications`); }
  due() { return this.http.get<Application[]>(`${this.base}/applications/due`); }
  updateApplication(id: number, body: { stage?: string; note?: string; notes?: string; snooze_days?: number }) {
    return this.http.patch<Application>(`${this.base}/applications/${id}`, body);
  }
  deleteApplication(id: number) { return this.http.delete<void>(`${this.base}/applications/${id}`); }

  chat(message: string, history: ChatTurn[]) { return this.http.post<ChatReply>(`${this.base}/chat`, { message, history }); }
  usage(days = 7) { return this.http.get<Usage>(`${this.base}/usage`, { params: { days } }); }
}

export function errorText(err: any): string {
  return err?.error?.detail ? String(err.error.detail) : err?.message ?? 'Request failed';
}

export function usd(v: number): string {
  if (v === 0) return '$0';
  if (v < 0.01) return `$${v.toFixed(4)}`;
  return `$${v.toFixed(2)}`;
}
