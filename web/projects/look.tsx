import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { Button } from '@/components/ui/button';
import { Progress, ProgressLabel, ProgressValue } from '@/components/ui/progress';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { contentsQuery, useProgress, type Project } from './api';
import { bytes, plural } from './format';
import { message, Notice, Section } from './shared';

// The archive runner reads these groups; camera raw and other files without a read format stay.
const VIDEO = ['camera_clips', 'finished_exports', 'unknown'];

const GROUPS: Record<string, [string, string]> = {
  camera_clips: ['Camera clips', 'Can become smaller'],
  finished_exports: ['Finished exports', 'Can become smaller'],
  unknown: ['Unclear files', 'You decide in the next step'],
  proxies: ['Proxies', 'Stay unchanged'],
  audio: ['Audio', 'Stays unchanged'],
  subtitles: ['Subtitles', 'Stay unchanged'],
  project_files: ['Project files', 'Stay unchanged'],
  luts: ['LUTs', 'Stay unchanged'],
};

export function Look({ project }: { project: Project }) {
  const { data, error, refetch, isFetching } = useQuery({ ...contentsQuery(project.id), enabled: project.source_exists });
  const progress = useProgress();
  if (!project.source_exists)
    return (
      <Section title="What is inside">
        <Notice title="The project folder is not here">Connect its drive, then open the project again.</Notice>
      </Section>
    );
  if (error)
    return (
      <Section title="What is inside">
        <Notice error title="The folder could not be read">
          {message(error)}
        </Notice>
        <Button className="self-start" variant="outline" onClick={() => refetch()}>
          Try again
        </Button>
      </Section>
    );
  if (!data || isFetching)
    return (
      <Section title="What is inside" about="ArchiveBench reads every file name and looks into each video.">
        <Progress value={progress?.total ? Math.round((progress.done / progress.total) * 100) : null}>
          <ProgressLabel>{progress?.stage ?? 'Looking through the folder'}</ProgressLabel>
          <ProgressValue />
        </Progress>
      </Section>
    );

  const groups = Object.entries(data.groups)
    .filter(([, group]) => group.files)
    .sort(([, a], [, b]) => b.bytes - a.bytes);
  const unclear = data.files.filter((file) => file.group === 'unknown' && file.format);
  const repeated = data.files.filter((file) => file.same_data_as);
  const videos = data.files.filter((file) => VIDEO.includes(file.group) && file.format && !file.same_data_as);
  const changeable = videos.reduce((sum, file) => sum + file.bytes, 0);
  const effect = (name: string) =>
    VIDEO.includes(name) && !videos.some((file) => file.group === name) ? 'Stay unchanged' : GROUPS[name]?.[1];
  const share = data.known_bytes ? Math.round((changeable / data.known_bytes) * 100) : 0;

  return (
    <Section title="What is inside" about="Nothing is changed by looking.">
      <div className="flex flex-col gap-3">
        <p className="text-xl font-semibold tracking-tight tabular-nums">
          {changeable
            ? `${bytes(changeable)} of ${bytes(data.known_bytes)} is video that can become smaller`
            : `${bytes(data.known_bytes)}, and no video that can become smaller`}
        </p>
        <div aria-hidden className="flex h-3 gap-0.5 overflow-hidden rounded-full bg-muted">
          <span className="bg-primary" style={{ width: `${share}%` }} />
        </div>
      </div>
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>Kind</TableHead>
            <TableHead className="text-right">Files</TableHead>
            <TableHead className="text-right">Size</TableHead>
            <TableHead className="max-[520px]:hidden">What can happen</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {groups.map(([name, group]) => (
            <TableRow key={name}>
              <TableCell className="font-medium whitespace-normal">
                {GROUPS[name]?.[0] ?? name}
                <span className="block text-xs font-normal text-muted-foreground min-[521px]:hidden">{effect(name)}</span>
              </TableCell>
              <TableCell className="text-right tabular-nums">{group.files}</TableCell>
              <TableCell className="text-right tabular-nums">{bytes(group.bytes)}</TableCell>
              <TableCell className="text-muted-foreground max-[520px]:hidden">
                {effect(name)}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
      {!!unclear.length && (
        <Notice title={`${plural(unclear.length, 'video')} could be camera clips or exports`}>
          The names and details do not agree, for example {unclear[0].path}. The next step asks what to do with them.
        </Notice>
      )}
      {!!data.problems.length && (
        <Notice title={`${plural(data.problems.length, 'item')} could not be counted`}>
          {data.problems[0].path}: {data.problems[0].detail}
        </Notice>
      )}
      {!!repeated.length && (
        <Notice title={`${plural(repeated.length, 'file name')} point to data that is already counted`}>
          For example {repeated[0].path}. It takes no extra space.
        </Notice>
      )}
      <div className="flex flex-wrap gap-2">
        <Button render={<Link to="/project/$id/$view" params={{ id: project.id, view: 'choose' }} />}>
          Choose what gets smaller
        </Button>
        <Button variant="ghost" onClick={() => refetch()}>
          Look again
        </Button>
      </div>
    </Section>
  );
}
