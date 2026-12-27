import { useMutation, useQuery } from '@tanstack/react-query';
import { useState, type FormEvent } from 'react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Field, FieldError, FieldGroup, FieldLabel } from '@/components/ui/field';
import { Input } from '@/components/ui/input';
import { Item, ItemActions, ItemContent, ItemDescription, ItemGroup, ItemTitle } from '@/components/ui/item';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Textarea } from '@/components/ui/textarea';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { act, client, getHost, refresh, reportsQuery, type Project, type Report } from './api';
import { clock, day, parseClock } from './format';
import { message, Notice, Section } from './shared';

const REASONS: Record<string, string> = {
  banding: 'Bands in smooth areas',
  blocking: 'Visible blocks',
  'lost-texture': 'Lost texture or detail',
  'shadow-noise': 'Noisy or dirty shadows',
  color: 'Wrong colour',
  audio: 'Sound problem',
  playback: 'Does not play well',
  'missing-assets': 'Something is missing',
  'corrupted-media': 'Damaged file',
};
const CAUSES: Record<string, string> = {
  unknown: 'I don’t know',
  'already-in-source': 'The original has it too',
  'added-by-compression': 'Only the copy has it',
  'editorial-choice': 'It is on purpose',
};

export function Reports({ project, clip: givenClip, time: givenTime }: { project: Project; clip?: string; time?: number }) {
  const clips = project.clips ?? [];
  const { data, error } = useQuery(reportsQuery(project.id));
  const [kind, setKind] = useState<'problem' | 'positive'>('problem');
  const [clip, setClip] = useState(givenClip ?? clips[0]?.name ?? '');
  const [time, setTime] = useState(givenTime === undefined ? '' : clock(givenTime));
  const [reason, setReason] = useState('');
  const [cause, setCause] = useState('unknown');
  const [note, setNote] = useState('');
  const [tried, setTried] = useState(false);
  const seconds = parseClock(time);
  const changed = () => Promise.all([client.invalidateQueries(reportsQuery(project.id)), refresh(project.id)]);
  const add = useMutation({
    mutationFn: () =>
      act('report', {
        id: project.id,
        clip,
        kind,
        fields: {
          ...(kind === 'problem' ? { time: seconds, reason, attribution: cause } : {}),
          ...(note.trim() ? { note: note.trim() } : {}),
        },
      }),
    onSuccess: async () => {
      setTime('');
      setReason('');
      setNote('');
      setTried(false);
      getHost().toast('Report saved.');
      await changed();
    },
  });
  const retract = useMutation({
    mutationFn: (report: Report) => act('retract', { id: project.id, number: report.id }),
    onSuccess: changed,
    onError: (problem) => getHost().toast(message(problem)),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (kind === 'positive' || (seconds !== null && reason)) add.mutate();
  };
  const badTime = tried && kind === 'problem' && seconds === null;
  const badReason = tried && kind === 'problem' && !reason;
  const standing = data?.reports.filter((report) => !report.history.at(-1)?.retracted).reverse() ?? [];

  return (
    <>
      <Section
        title="Add a report"
        about="Write down what you saw in a copy, now or years later. A report deletes and approves nothing."
      >
        <form noValidate onSubmit={submit} className="flex max-w-xl flex-col gap-6">
          <ToggleGroup
            aria-label="What did you see?"
            variant="outline"
            value={[kind]}
            onValueChange={(value: string[]) => value[0] && setKind(value[0] as 'problem' | 'positive')}
          >
            <ToggleGroupItem value="problem">A problem</ToggleGroupItem>
            <ToggleGroupItem value="positive">It looks good</ToggleGroupItem>
          </ToggleGroup>
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="report-clip">Clip</FieldLabel>
              <NativeSelect id="report-clip" className="w-full" value={clip} onChange={(event) => setClip(event.target.value)}>
                {clips.map((item) => (
                  <NativeSelectOption key={item.name} value={item.name}>
                    {item.name}
                  </NativeSelectOption>
                ))}
              </NativeSelect>
            </Field>
            {kind === 'problem' && (
              <>
                <Field data-invalid={badTime || undefined}>
                  <FieldLabel htmlFor="report-time">Time in the clip</FieldLabel>
                  <Input
                    id="report-time"
                    className="max-w-40"
                    placeholder="1:30"
                    value={time}
                    aria-invalid={badTime || undefined}
                    aria-describedby={badTime ? 'report-time-error' : undefined}
                    onChange={(event) => setTime(event.target.value)}
                  />
                  {badTime && <FieldError id="report-time-error">Write minutes and seconds, like 1:30</FieldError>}
                </Field>
                <Field data-invalid={badReason || undefined}>
                  <FieldLabel htmlFor="report-reason">What is wrong</FieldLabel>
                  <NativeSelect
                    id="report-reason"
                    className="w-full"
                    value={reason}
                    aria-invalid={badReason || undefined}
                    aria-describedby={badReason ? 'report-reason-error' : undefined}
                    onChange={(event) => setReason(event.target.value)}
                  >
                    <NativeSelectOption value="">Choose one</NativeSelectOption>
                    {Object.entries(REASONS).map(([value, label]) => (
                      <NativeSelectOption key={value} value={value}>
                        {label}
                      </NativeSelectOption>
                    ))}
                  </NativeSelect>
                  {badReason && <FieldError id="report-reason-error">Choose what is wrong</FieldError>}
                </Field>
                <Field>
                  <FieldLabel htmlFor="report-cause">Where does it come from</FieldLabel>
                  <NativeSelect id="report-cause" className="w-full" value={cause} onChange={(event) => setCause(event.target.value)}>
                    {Object.entries(CAUSES).map(([value, label]) => (
                      <NativeSelectOption key={value} value={value}>
                        {label}
                      </NativeSelectOption>
                    ))}
                  </NativeSelect>
                </Field>
              </>
            )}
            <Field>
              <FieldLabel htmlFor="report-note">Note (optional)</FieldLabel>
              <Textarea id="report-note" rows={2} value={note} onChange={(event) => setNote(event.target.value)} />
            </Field>
          </FieldGroup>
          {add.error && <Notice error title="The report was not saved">{message(add.error)}</Notice>}
          <Button type="submit" className="self-start" disabled={add.isPending || !clip}>
            {add.isPending ? 'Saving…' : 'Save report'}
          </Button>
        </form>
      </Section>
      <Section title="Reports" about="A clip without a report is unknown, not good.">
        {error && <Notice error title="The reports cannot be read">{message(error)}</Notice>}
        {data && !standing.length && <p className="text-muted-foreground">No reports yet.</p>}
        <ItemGroup>
          {standing.map((report) => {
            const now = report.history[report.history.length - 1];
            return (
              <Item key={report.id} role="listitem" variant="outline">
                <ItemContent className="min-w-0">
                  <ItemTitle className="flex-wrap">
                    <Badge variant={now.kind === 'problem' ? 'destructive' : 'secondary'}>
                      {now.kind === 'problem' ? (REASONS[now.reason ?? ''] ?? now.reason) : now.kind === 'positive' ? 'Looks good' : 'No difference seen'}
                    </Badge>
                    {now.time !== undefined && <span className="tabular-nums">at {clock(now.time)}</span>}
                  </ItemTitle>
                  <span className="text-sm break-all">{report.clip}</span>
                  <ItemDescription className="line-clamp-none">
                    {[now.attribution && now.attribution !== 'unknown' ? (CAUSES[now.attribution] ?? now.attribution) : '', now.note, day(now.recorded_at)]
                      .filter(Boolean)
                      .join(' · ')}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  <Button variant="outline" disabled={retract.isPending} aria-label={`Withdraw report ${report.id}`} onClick={() => retract.mutate(report)}>
                    Withdraw
                  </Button>
                </ItemActions>
              </Item>
            );
          })}
        </ItemGroup>
      </Section>
    </>
  );
}
