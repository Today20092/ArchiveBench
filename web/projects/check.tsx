import { useMutation } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { act, refresh, type ClipMoments, type Project } from './api';
import { clock, parseClock } from './format';
import { Busy, message, Notice, Section } from './shared';

const SIGNALS: Record<string, string> = {
  blocking: 'blocks',
  blur: 'softer edges',
  brightness: 'brightness',
  dark_level: 'dark areas',
  bright_level: 'bright areas',
  chroma_u: 'colour',
  chroma_v: 'colour',
  detail: 'fine detail',
  frame_change: 'grain or motion',
  banding: 'bands in smooth areas',
};

/** Original and copy in the same place: switching shows a difference that side by side hides. */
function Viewer({ clip, set, project }: { clip: ClipMoments; set: string; project: string }) {
  const [at, setAt] = useState(0);
  const [side, setSide] = useState<'source' | 'encode'>('encode');
  const moment = clip.moments[at];
  if (!moment)
    return (
      <div className="flex flex-col gap-1">
        <h4 className="font-semibold break-all">{clip.name}</h4>
        <p className="text-muted-foreground">
          Not compared: {clip.reason}. Play the copy and its original in your own player instead.
        </p>
      </div>
    );
  const what = [...new Set(moment.signals.map((signal) => SIGNALS[signal] ?? signal))].join(', ');
  return (
    <article className="flex flex-col gap-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h4 className="font-semibold break-all">{clip.name}</h4>
        <span className="text-xs text-muted-foreground tabular-nums">
          Compared {clock(clip.from ?? 0)} to {clock((clip.from ?? 0) + (clip.seconds ?? 0))}
        </span>
      </div>
      <div className="overflow-hidden rounded-lg bg-muted">
        {(['source', 'encode'] as const).map((name) => (
          <img
            key={name}
            hidden={side !== name}
            className="w-full"
            src={`/api/project-image?name=${set}/${moment.images[name]}`}
            alt={`${name === 'source' ? 'Original' : 'Copy'} at ${clock(moment.seconds)}`}
          />
        ))}
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <ToggleGroup
          aria-label="Picture"
          variant="outline"
          value={[side]}
          onValueChange={(value: string[]) => value[0] && setSide(value[0] as 'source' | 'encode')}
        >
          <ToggleGroupItem value="source">Original</ToggleGroupItem>
          <ToggleGroupItem value="encode">Copy</ToggleGroupItem>
        </ToggleGroup>
        <div className="flex items-center gap-2">
          <Button variant="outline" disabled={at === 0} onClick={() => setAt(at - 1)}>
            Previous
          </Button>
          <span role="status" className="text-sm text-muted-foreground tabular-nums">
            {at + 1} of {clip.moments.length}
          </span>
          <Button variant="outline" disabled={at === clip.moments.length - 1} onClick={() => setAt(at + 1)}>
            Next
          </Button>
        </div>
      </div>
      <p>
        At {clock(moment.seconds)}, look at: {what}.{' '}
        <Link
          className="text-muted-foreground underline underline-offset-4 hover:text-foreground"
          to="/project/$id/$view"
          params={{ id: project, view: 'reports' }}
          search={{ clip: clip.name, time: Math.floor(moment.seconds) }}
        >
          Report a problem here
        </Link>
      </p>
    </article>
  );
}

export function Moments({ project }: { project: Project }) {
  const work = project.work?.moments;
  const [clip, setClip] = useState('');
  const [start, setStart] = useState('');
  const seconds = start.trim() ? parseClock(start) : undefined;
  const run = useMutation({
    mutationFn: () => act('moments', { id: project.id, clip: clip || undefined, start: clip ? seconds : undefined }),
    onSettled: () => refresh(project.id),
  });
  const ready = work && work.status !== 'failed' ? work.result : undefined;
  const running = run.isPending || work?.status === 'running';
  const clips = project.clips?.filter((item) => item.original) ?? [];

  return (
    <Section
      title="Worst moments"
      about="ArchiveBench compares five seconds of a clip and shows where the copy differs most. You are the judge: it is a hint, not a verdict."
    >
      {ready && !!ready.clips.length && (
        <div className="flex flex-col gap-10">
          {ready.clips.map((item) => (
            <Viewer key={`${ready.set}-${item.name}`} clip={item} set={ready.set} project={project.id} />
          ))}
        </div>
      )}
      {work?.status === 'failed' && (
        <Notice error title="The comparison did not work">
          {work.error}
        </Notice>
      )}
      {run.error && <Notice error title="The comparison did not start">{message(run.error)}</Notice>}
      <FieldGroup className="min-[720px]:flex-row min-[720px]:items-start">
        <Field className="min-[720px]:max-w-md">
          <FieldLabel htmlFor="moments-clip">Compare</FieldLabel>
          <NativeSelect id="moments-clip" className="w-full" value={clip} onChange={(event) => setClip(event.target.value)}>
            <NativeSelectOption value="">Up to three clips that shrank most</NativeSelectOption>
            {clips.map((item) => (
              <NativeSelectOption key={item.name} value={item.name}>
                {item.name}
              </NativeSelectOption>
            ))}
          </NativeSelect>
        </Field>
        {clip && (
          <Field className="min-[720px]:max-w-40" data-invalid={seconds === null || undefined}>
            <FieldLabel htmlFor="moments-start">Start at</FieldLabel>
            <Input
              id="moments-start"
              placeholder="Middle"
              value={start}
              aria-invalid={seconds === null || undefined}
              aria-describedby="moments-start-help"
              onChange={(event) => setStart(event.target.value)}
            />
            {seconds === null ? (
              <FieldError id="moments-start-help">Write minutes and seconds, like 1:30</FieldError>
            ) : (
              <FieldDescription id="moments-start-help">Like 1:30</FieldDescription>
            )}
          </Field>
        )}
      </FieldGroup>
      <div className="flex flex-wrap items-center gap-4">
        <Button
          variant={work?.status === 'completed' ? 'outline' : 'default'}
          disabled={running || seconds === null}
          onClick={() => run.mutate()}
        >
          {work?.status === 'completed' ? 'Compare again' : 'Show the worst moments'}
        </Button>
        {running && (
          <Busy>
            Comparing {work?.status === 'running' && work.label ? work.label : 'the first clip'}. This takes up to a minute per
            clip.
          </Busy>
        )}
      </div>
    </Section>
  );
}
