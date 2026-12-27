import { QueryClient, queryOptions, useQuery } from '@tanstack/react-query';

/** What the page around these screens gives them. `web/app.js` owns it. */
export type Host = {
  apiGet: <T>(url: string) => Promise<T>;
  apiPost: <T>(url: string, body?: object) => Promise<T>;
  browse: (onSelect: (path: string) => void, initialPath?: string) => void;
  toast: (message: string) => void;
  /** Take a single clip to the clip list. */
  clip: (path: string) => void;
  showTab: (name: 'projects' | 'bench' | 'library') => void;
  /** Show the archive screen that belongs to a step, or hide it. */
  showArchive: (step: 'clips' | 'choose' | 'archive' | 'check' | 'free' | null, project?: Project) => void;
};

export type Step = 'look' | 'choose' | 'archive' | 'check' | 'free';
export type View = Step | 'health' | 'reports';

export type Clip = {
  name: string;
  source: string;
  source_bytes: number | null;
  copy_bytes: number | null;
  original: boolean;
};

export type HealthFile = { source: string; output: string; state: string; decoding: string | null };
export type Health = {
  folder: string;
  missing: boolean;
  error?: string;
  checked_at?: string;
  checks?: number;
  next_review?: string | null;
  review_due?: boolean;
  files?: HealthFile[];
};

export type Moment = { seconds: number; signals: string[]; images: { source: string; encode: string } };
export type ClipMoments = {
  name: string;
  reason: string | null;
  from?: number;
  seconds?: number;
  moments: Moment[];
};
export type Moments = { clips: ClipMoments[]; set: string; caveat: string };

type WorkState<T> =
  | { status: 'running'; label: string; done: number; total: number; result?: T }
  | { status: 'completed'; result: T }
  | { status: 'failed'; error: string };
export type Work = {
  moments?: WorkState<Moments>;
  protect?: WorkState<{ ok: boolean }>;
  check?: WorkState<{ ok: boolean; archive: string; integrity: string; decoding: string }>;
  rehearse?: WorkState<{ ok: boolean; target: string; files: { file: string; status: string }[] }>;
};

export type Project = {
  id: string;
  name: string;
  source: string;
  output: string | null;
  recovery: string | null;
  source_exists: boolean;
  output_exists: boolean;
  job_exists: boolean;
  step: Step | 'done';
  counts: Record<string, number>;
  error: string | null;
  files?: number;
  source_bytes?: number | null;
  copy_bytes?: number | null;
  freed_bytes?: number | null;
  accepted?: boolean;
  client_rule?: string | null;
  moved?: boolean;
  problems?: number;
  clips?: Clip[];
  health?: Health | null;
  work?: Work;
};

export type Report = {
  id: number;
  clip: string;
  history: {
    kind: 'problem' | 'positive' | 'tie';
    time?: number;
    reason?: string;
    attribution?: string;
    note?: string;
    retracted?: boolean;
    recorded_at: string;
  }[];
};

export type Contents = {
  files_seen: number;
  known_bytes: number;
  groups: Record<string, { files: number; bytes: number }>;
  files: { path: string; group: string; bytes: number; format?: unknown; same_data_as?: string }[];
  problems: { path: string; detail: string }[];
};

export const client = new QueryClient({
  defaultOptions: { queries: { retry: false, refetchOnWindowFocus: true, staleTime: 2000 } },
});

let host: Host;
export const setHost = (value: Host) => {
  host = value;
};
export const getHost = () => host;

export const act = <T>(action: string, body: object) => host.apiPost<T>(`/api/project/${action}`, body);

export const projectsQuery = queryOptions({
  queryKey: ['projects'],
  queryFn: () => host.apiGet<{ projects: Project[] }>('/api/projects').then((data) => data.projects),
});
export const projectQuery = (id: string) =>
  queryOptions({ queryKey: ['project', id], queryFn: () => act<Project>('status', { id }) });
export const contentsQuery = (id: string) =>
  queryOptions({
    queryKey: ['contents', id],
    queryFn: () => act<Contents>('look', { id }),
    staleTime: Infinity,
    refetchOnWindowFocus: false,
  });
export const reportsQuery = (id: string) =>
  queryOptions({
    queryKey: ['reports', id],
    queryFn: () => act<{ reports: Report[]; caveat: string }>('reports', { id }),
  });

export const useProgress = () =>
  useQuery<{ stage: string; done: number; total: number } | null>({
    queryKey: ['progress'],
    queryFn: () => null,
    enabled: false,
    initialData: null,
  }).data;

export const refresh = (id?: string) =>
  Promise.all([
    client.invalidateQueries({ queryKey: ['projects'] }),
    client.invalidateQueries({ queryKey: id ? ['project', id] : ['project'] }),
  ]);
