import { useMutation, useQuery } from '@tanstack/react-query';
import { Link, useNavigate } from '@tanstack/react-router';
import { FolderOpenIcon, FolderPlusIcon, XIcon } from 'lucide-react';
import { useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from '@/components/ui/empty';
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from '@/components/ui/item';
import { act, client, getHost, projectsQuery, refresh, type Project } from './api';
import { bytes, plural } from './format';
import { Busy, message, Notice } from './shared';

export function useOpenProject() {
  const navigate = useNavigate();
  return async (path: string) => {
    try {
      const opened = await act<Project & { is_clip?: boolean }>('open', { path });
      if (opened.is_clip) return getHost().clip(path);
      await refresh();
      navigate({ to: '/project/$id', params: { id: opened.id } });
    } catch (error) {
      getHost().toast(message(error));
    }
  };
}

/** One sentence and one button: where the project stands and what comes next. */
export function next(project: Project): { text: string; label: string; done?: boolean } {
  const left = project.counts.unfinished ?? 0;
  if (project.error) return { text: 'Its records cannot be read', label: 'Open' };
  if (!project.source_exists && !project.output_exists)
    return { text: 'Folder not found. Is its drive connected?', label: 'Open' };
  switch (project.step) {
    case 'look':
      return { text: 'Nothing archived yet', label: 'Start' };
    case 'archive':
      return left && project.files
        ? { text: `${project.files - left} of ${plural(project.files, 'file')} archived`, label: 'Continue' }
        : { text: 'The job is ready to run', label: 'Continue' };
    case 'check':
      return { text: 'Copies are ready. Check them next', label: 'Check copies' };
    case 'free':
      return { text: 'Copies accepted. You can free up space', label: 'Free up space' };
    default:
      return { text: project.client_rule ? 'Finished. A client rule keeps the originals' : 'Finished', label: 'Open', done: true };
  }
}

function Row({ project, onForget }: { project: Project; onForget: () => void }) {
  const { text, label, done } = next(project);
  return (
    <Item role="listitem" variant="outline" className="bg-card px-6 py-5">
      <ItemContent className="min-w-0 basis-72">
        <ItemTitle className="text-base">
          <Link to="/project/$id" params={{ id: project.id }} className="break-words hover:underline">
            {project.name}
          </Link>
        </ItemTitle>
        <ItemDescription className="break-all text-xs">{project.source}</ItemDescription>
        <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
          <span>{text}</span>
          {project.copy_bytes != null && project.source_bytes != null && project.source_bytes > 0 && (
            <span className="text-muted-foreground tabular-nums">
              {bytes(project.source_bytes)} → {bytes(project.copy_bytes)}
            </span>
          )}
          {!!project.counts.failed && <Badge variant="destructive">{plural(project.counts.failed, 'file')} failed</Badge>}
          {!!project.problems && <Badge variant="secondary">{plural(project.problems, 'clip')} with a problem</Badge>}
          {project.health?.review_due && <Badge variant="secondary">Health check due</Badge>}
        </div>
      </ItemContent>
      <ItemActions>
        <Button
          variant={done ? 'outline' : 'default'}
          render={<Link to="/project/$id" params={{ id: project.id }} aria-label={`${label}: ${project.name}`} />}
        >
          {label}
        </Button>
        <Button variant="ghost" size="icon" aria-label={`Remove ${project.name} from this list`} onClick={onForget}>
          <XIcon />
        </Button>
      </ItemActions>
    </Item>
  );
}

export function Home() {
  const { data: projects, error } = useQuery(projectsQuery);
  const open = useOpenProject();
  const [leaving, setLeaving] = useState<Project | null>(null);
  const forget = useMutation({
    mutationFn: (project: Project) => act('forget', { id: project.id }),
    onSuccess: () => client.invalidateQueries(projectsQuery),
    onError: (problem) => getHost().toast(message(problem)),
    onSettled: () => setLeaving(null),
  });
  const browse = () => getHost().browse(open);
  const single = (
    <Button variant="ghost" render={<Link to="/clips" />}>
      Archive single clips
    </Button>
  );
  const archived = projects?.filter((project) => project.source_bytes && project.copy_bytes != null) ?? [];
  const total = (pick: (project: Project) => number | null | undefined) =>
    archived.reduce((sum, project) => sum + (pick(project) ?? 0), 0);

  return (
    <div className="flex flex-col gap-6 py-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div className="flex flex-col gap-1">
          <h2 className="text-3xl font-semibold tracking-tight">Projects</h2>
          {archived.length > 0 && (
            <p className="text-muted-foreground tabular-nums">
              {bytes(total((project) => project.source_bytes))} of footage has copies that use{' '}
              {bytes(total((project) => project.copy_bytes))}
            </p>
          )}
        </div>
        {!!projects?.length && (
          <div className="flex flex-wrap gap-2">
            {single}
            <Button onClick={browse}>
              <FolderPlusIcon data-icon="inline-start" />
              Open a project folder
            </Button>
          </div>
        )}
      </div>
      {error && (
        <Notice error title="The project list did not load">
          {message(error)}
        </Notice>
      )}
      {!projects && !error && <Busy>Loading your projects…</Busy>}
      {projects?.length === 0 && (
        <Empty className="border py-16">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <FolderOpenIcon />
            </EmptyMedia>
            <EmptyTitle className="text-base">Open a finished project</EmptyTitle>
            <EmptyDescription>
              Choose its folder. You see what is inside, make smaller copies, check them, and only then decide about the
              originals.
            </EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            <Button onClick={browse}>
              <FolderPlusIcon data-icon="inline-start" />
              Open a project folder
            </Button>
            {single}
          </EmptyContent>
        </Empty>
      )}
      {!!projects?.length && (
        <ItemGroup>
          {projects.map((project) => (
            <Row key={project.id} project={project} onForget={() => setLeaving(project)} />
          ))}
        </ItemGroup>
      )}
      <Dialog open={leaving !== null} onOpenChange={(isOpen: boolean) => !isOpen && setLeaving(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Remove “{leaving?.name}” from this list?</DialogTitle>
            <DialogDescription>
              No file is deleted. Open the folder again to get the project back with everything it had.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setLeaving(null)}>
              Cancel
            </Button>
            <Button disabled={forget.isPending} onClick={() => leaving && forget.mutate(leaving)}>
              Remove from list
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
