import { QueryClientProvider } from '@tanstack/react-query';
import {
  createHashHistory,
  createRootRoute,
  createRoute,
  createRouter,
  Navigate,
  Outlet,
  RouterProvider,
  useLocation,
} from '@tanstack/react-router';
import { StrictMode, useLayoutEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { act, client, getHost, refresh, setHost, type Host, type Project, type View } from './api';
import { Home } from './home';
import { isView, ProjectPage, ProjectStart } from './project';

let last = '/';

function Root() {
  const { pathname } = useLocation();
  const tab = pathname === '/bench' ? 'bench' : pathname === '/library' ? 'library' : 'projects';
  useLayoutEffect(() => {
    if (tab === 'projects') last = pathname;
    getHost().showTab(tab);
  }, [tab, pathname]);
  return <Outlet />;
}

function Clips() {
  useLayoutEffect(() => {
    getHost().showArchive('clips');
    return () => getHost().showArchive(null);
  }, []);
  return (
    <div className="flex flex-col gap-1 pt-6">
      <h2 className="text-3xl font-semibold tracking-tight">Archive single clips</h2>
      <p className="text-muted-foreground">For a few clips instead of a whole project.</p>
    </div>
  );
}

const root = createRootRoute({ component: Root, notFoundComponent: () => <Navigate to="/" /> });
const project = createRoute({
  getParentRoute: () => root,
  path: '/project/$id',
  component: function Start() {
    return <ProjectStart id={project.useParams().id} />;
  },
});
const step = createRoute({
  getParentRoute: () => root,
  path: '/project/$id/$view',
  validateSearch: (search: Record<string, unknown>): { clip?: string; time?: number } => ({
    ...(typeof search.clip === 'string' ? { clip: search.clip } : {}),
    ...(typeof search.time === 'number' ? { time: search.time } : {}),
  }),
  component: function StepPage() {
    const { id, view } = step.useParams();
    const search = step.useSearch();
    if (!isView(view)) return <Navigate to="/project/$id" params={{ id }} />;
    return <ProjectPage key={id} id={id} view={view} {...search} />;
  },
});
const page = (path: '/' | '/clips' | '/bench' | '/library', component: () => React.ReactNode) =>
  createRoute({ getParentRoute: () => root, path, component });

const router = createRouter({
  routeTree: root.addChildren([
    page('/', Home),
    page('/clips', Clips),
    page('/bench', () => null),
    page('/library', () => null),
    project,
    step,
  ]),
  history: createHashHistory(),
});
declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}

/** Start the React pages. The returned functions are how the other screens reach them. */
export function mountProjects(element: HTMLElement, host: Host) {
  setHost(host);
  createRoot(element).render(
    <StrictMode>
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
  const toStep = (id: string, view: View) => router.navigate({ to: '/project/$id/$view', params: { id, view } });
  return {
    /** A second press on the Projects tab leaves the project. */
    tab(name: 'projects' | 'bench' | 'library') {
      const inside = !['/bench', '/library'].includes(router.state.location.pathname);
      return router.navigate({ to: name === 'projects' ? (inside ? '/' : last) : `/${name}` });
    },
    step: toStep,
    clips: () => router.navigate({ to: '/clips' }),
    /** Where the last project continues with a newly picked preset. */
    choose() {
      const id = /^\/project\/([^/]+)/.exec(last)?.[1];
      return id ? toStep(id, 'choose') : router.navigate({ to: '/' });
    },
    /** False when the path is a clip, which is not a project. */
    async open(path: string, view: View, archive = false) {
      const opened = await act<Project & { is_clip?: boolean }>('open', { path, archive });
      if (opened.is_clip) return false;
      await refresh();
      await toStep(opened.id, view);
      return true;
    },
    changed: () => refresh(),
    event(event: { type: string; id?: string; stage?: string; done?: number; total?: number }) {
      if (event.type === 'contents_progress') client.setQueryData(['progress'], event);
      else if (event.type === 'project_work') void refresh(event.id);
      else if (event.type === 'archive_done') void refresh();
    },
  };
}
