import { useQuery } from '@tanstack/react-query';
import { Link, Navigate } from '@tanstack/react-router';
import { ArrowLeftIcon, CheckIcon } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { Button } from '@/components/ui/button';
import { cn } from 'cn';
import { act, getHost, projectQuery, refresh, type Project, type Step, type View } from './api';
import { Moments } from './check';
import { bytes, plural } from './format';
import { HealthView } from './health';
import { Look } from './look';
import { Reports } from './reports';
import { Busy, message, Notice } from './shared';

export const STEPS: [Step, string][] = [
  ['look', 'Look'],
  ['choose', 'Choose'],
  ['archive', 'Archive'],
  ['check', 'Check'],
  ['free', 'Free up space'],
];
const VIEWS: View[] = ['look', 'choose', 'archive', 'check', 'free', 'health', 'reports'];
export const isView = (value: string): value is View => VIEWS.includes(value as View);

const started = (project: Project) => project.files !== undefined;
const reached = (project: Project) =>
  project.step === 'done' ? STEPS.length : STEPS.findIndex(([step]) => step === project.step);

/** Opens the step that the project is at. */
export function ProjectStart({ id }: { id: string }) {
  const { data: project, error } = useQuery(projectQuery(id));
  if (error) return <Missing error={error} />;
  if (!project) return <Busy>Opening the project…</Busy>;
  const view = project.step === 'done' ? 'free' : project.step;
  return <Navigate to="/project/$id/$view" params={{ id, view }} replace />;
}

function Missing({ error }: { error: unknown }) {
  return (
    <div className="flex flex-col items-start gap-6 py-6">
      <Notice error title="This project did not open">
        {message(error)}
      </Notice>
      <Button variant="outline" render={<Link to="/" />}>
        All projects
      </Button>
    </div>
  );
}

function Stepper({ project, view }: { project: Project; view: View }) {
  // Looking needs no result, so the choice is next as soon as the person is there.
  const at = project.step === 'look' && view === 'choose' ? 1 : reached(project);
  return (
    <nav aria-label="Project steps" className="flex flex-wrap items-center justify-between gap-x-8 gap-y-3 border-y py-3">
      <ol className="grid w-full grid-cols-5 gap-1 min-[900px]:flex min-[900px]:w-auto min-[900px]:gap-2">
        {STEPS.map(([step, label], index) => (
          <li key={step} className="min-w-0">
            <Link
              to="/project/$id/$view"
              params={{ id: project.id, view: step }}
              aria-current={view === step ? 'step' : undefined}
              className={cn(
                'flex h-full flex-col items-center gap-1.5 rounded-lg px-1 py-2 text-center text-xs font-medium text-muted-foreground outline-none hover:bg-muted hover:text-foreground focus-visible:ring-3 focus-visible:ring-ring min-[900px]:flex-row min-[900px]:gap-2.5 min-[900px]:px-3 min-[900px]:text-sm',
                view === step && 'bg-muted text-foreground',
              )}
            >
              <span
                className={cn(
                  'grid size-6 shrink-0 place-items-center rounded-full border border-input text-xs tabular-nums',
                  index < at && 'border-transparent bg-primary/15 text-primary',
                  index === at && 'border-primary bg-primary text-primary-foreground',
                )}
              >
                {index < at ? <CheckIcon className="size-3.5" aria-hidden /> : index + 1}
              </span>
              <span>{label}</span>
              {index < at && <span className="sr-only">done</span>}
              {index === at && <span className="sr-only">next</span>}
            </Link>
          </li>
        ))}
      </ol>
      {started(project) && (
        <div className="flex flex-wrap gap-2">
          {(
            [
              ['health', 'Archive health'],
              ['reports', project.problems ? `Problems (${project.problems})` : 'Problems'],
            ] as const
          ).map(([to, label]) => (
            <Button
              key={to}
              variant={view === to ? 'secondary' : 'ghost'}
              render={
                <Link
                  to="/project/$id/$view"
                  params={{ id: project.id, view: to }}
                  aria-current={view === to ? 'page' : undefined}
                />
              }
            >
              {label}
            </Button>
          ))}
        </div>
      )}
    </nav>
  );
}

/** The archive screens of the page show themselves below; this gives them the right project. */
function useArchiveScreen(project: Project | undefined, view: View) {
  const wanted =
    project &&
    (view === 'choose' ||
      (view === 'archive' && (project.job_exists || started(project))) ||
      (view === 'check' && !!project.counts.copy_and_original) ||
      (view === 'free' && !!project.counts.copy_and_original && project.accepted && !project.client_rule))
      ? (view as Exclude<Step, 'look'>)
      : null;
  // Only a change of place shows the screen again; a background refresh keeps what was typed.
  const key = `${project?.id}|${project?.output}|${wanted}`;
  const latest = useRef(project);
  latest.current = project;
  useEffect(() => {
    getHost().showArchive(wanted, latest.current);
    return () => getHost().showArchive(null);
  }, [key]);
}

function Before({ title, children, to, id }: { title: string; children: string; to: View; id: string }) {
  return (
    <div className="flex flex-col items-start gap-4 py-10">
      <h3 className="text-xl font-semibold tracking-tight">{title}</h3>
      <p className="max-w-[62ch] text-muted-foreground">{children}</p>
      <Button render={<Link to="/project/$id/$view" params={{ id, view: to }} />}>
        {STEPS.find(([step]) => step === to)?.[1]}
      </Button>
    </div>
  );
}

function ArchiveSummary({ project }: { project: Project }) {
  const { counts, id } = project;
  const copies = (counts.copy_and_original ?? 0) + (counts.original_deleted ?? 0);
  const parts = [
    `${plural(copies, 'file')} archived`,
    counts.kept ? `${plural(counts.kept, 'file')} kept as original` : '',
    counts.skipped ? `${plural(counts.skipped, 'file')} skipped because the saving was too small` : '',
    counts.unfinished ? `${plural(counts.unfinished, 'file')} left` : '',
  ].filter(Boolean);
  return (
    <div className="flex flex-col items-start gap-4 pt-6">
      <p className="text-xl font-semibold tracking-tight">{parts.join(' · ')}</p>
      {!!project.source_bytes && (
        <p className="text-muted-foreground tabular-nums">
          {bytes(project.source_bytes)} became {bytes(project.copy_bytes)}.
          {!!counts.copy_and_original && ' The originals stay until you decide.'}
        </p>
      )}
      {!!counts.failed && (
        <Notice error title={`${plural(counts.failed, 'file')} failed`}>
          Their originals are untouched. Run the job again to retry them.
        </Notice>
      )}
      {!counts.unfinished && !!copies && (
        <Button render={<Link to="/project/$id/$view" params={{ id, view: 'check' }} />}>Check the copies</Button>
      )}
    </div>
  );
}

function FreeSummary({ project }: { project: Project }) {
  const { id, counts } = project;
  const left = counts.copy_and_original ?? 0;
  if (project.client_rule)
    return (
      <Notice title="These originals stay">
        A client rule in this job says to keep them. Nothing can be deleted here.
      </Notice>
    );
  if (!left)
    return (
      <div className="flex flex-col items-start gap-4 pt-6">
        <p className="text-xl font-semibold tracking-tight">
          {counts.original_deleted ? `Done. ${bytes(project.freed_bytes)} of originals removed` : 'No originals to remove'}
        </p>
        <p className="max-w-[62ch] text-muted-foreground">
          The copies are now what you have. Check them once in a while, so that you notice a damaged disk in time.
        </p>
        <Button render={<Link to="/project/$id/$view" params={{ id, view: 'health' }} />}>Archive health</Button>
      </div>
    );
  if (!project.accepted)
    return (
      <Before title="Check the copies first" to="check" id={id}>
        You can delete originals only after you looked at the copies and accepted them.
      </Before>
    );
  return (
    <p className="pt-6 text-xl font-semibold tracking-tight">
      You accepted the copies. {plural(left, 'original')} can go when you are ready
    </p>
  );
}

export function ProjectPage({ id, view, clip, time }: { id: string; view: View; clip?: string; time?: number }) {
  const { data: project, error } = useQuery(projectQuery(id));
  useArchiveScreen(project, view);
  const heading = useRef<HTMLHeadingElement>(null);
  const before = useRef(view);
  useEffect(() => {
    if (before.current === view) return;
    before.current = view;
    // A step starts at its top, and the keyboard continues from there.
    window.scrollTo(0, 0);
    if (!document.activeElement || document.activeElement === document.body) heading.current?.focus();
  }, [view]);

  if (error && !project) return <Missing error={error} />;
  if (!project) return <Busy>Opening the project…</Busy>;
  const has = started(project);
  const lost = project.output && !project.output_exists && !has && !project.job_exists;
  const relocate = () =>
    getHost().browse(async (path) => {
      try {
        await act('relocate', { id, path });
        await refresh(id);
      } catch (problem) {
        getHost().toast(message(problem));
      }
    });

  return (
    <div className="flex flex-col pt-2">
      <div className="flex flex-col gap-1 pb-6">
        <Link to="/" className="flex w-fit items-center gap-1.5 py-1 text-xs font-medium text-muted-foreground hover:text-foreground">
          <ArrowLeftIcon className="size-3.5" aria-hidden />
          All projects
        </Link>
        <h2 ref={heading} tabIndex={-1} className="text-3xl font-semibold tracking-tight break-words outline-none">
          {project.name}
        </h2>
        <p className="text-xs break-all text-muted-foreground">{project.source}</p>
      </div>
      <Stepper project={project} view={view} />
      {(project.error || lost || project.moved || !project.source_exists) && (
        <div className="flex flex-col items-start gap-3 pt-6">
          {project.error && (
            <Notice error title="The archive records cannot be read">
              {project.error}
            </Notice>
          )}
          {lost && (
            <Notice title="The archive folder was not found">
              It was at {project.output}. Connect its drive, or show where it is now.
            </Notice>
          )}
          {project.moved && (
            <Notice title="This archive was moved">
              Health checks and problem reports work here. To delete originals, move it back to where it was made.
            </Notice>
          )}
          {!project.source_exists && project.counts.copy_and_original !== undefined && (
            <Notice title="The project folder was not found">Connect its drive to compare copies with originals.</Notice>
          )}
          {lost && (
            <Button variant="outline" onClick={relocate}>
              Show where the archive is
            </Button>
          )}
        </div>
      )}
      {view === 'look' && <Look project={project} />}
      {view === 'choose' && has && (
        <div className="pt-6">
          <Notice title="This project already has an archive">
            New choices here make a second archive in another folder. The first one stays as it is.
          </Notice>
        </div>
      )}
      {view === 'archive' &&
        (has ? (
          <ArchiveSummary project={project} />
        ) : (
          !project.job_exists && (
            <Before title="No job yet" to="choose" id={id}>
              Choose what becomes smaller. That creates the job that you run here.
            </Before>
          )
        ))}
      {view === 'check' &&
        (has && project.counts.copy_and_original ? (
          <Moments project={project} />
        ) : (
          <Before title="Nothing to compare" to={has ? 'free' : 'archive'} id={id}>
            Here you compare copies with their originals. There is no copy that still has its original.
          </Before>
        ))}
      {view === 'free' && <FreeSummary project={project} />}
      {view === 'health' && (has ? <HealthView project={project} /> : <Navigate to="/project/$id" params={{ id }} />)}
      {view === 'reports' &&
        (has ? <Reports project={project} clip={clip} time={time} /> : <Navigate to="/project/$id" params={{ id }} />)}
    </div>
  );
}
