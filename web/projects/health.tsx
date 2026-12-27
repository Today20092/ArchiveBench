import { useMutation } from '@tanstack/react-query';
import {
  createSortedRowModel,
  rowSelectionFeature,
  rowSortingFeature,
  sortFns,
  tableFeatures,
  useTable,
  type ColumnDef,
} from '@tanstack/react-table';
import { ArrowDownIcon, ArrowUpIcon } from 'lucide-react';
import { useState } from 'react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Field, FieldDescription, FieldContent, FieldGroup, FieldLabel } from '@/components/ui/field';
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { act, getHost, refresh, type HealthFile, type Project, type Work } from './api';
import { day, plural } from './format';
import { Busy, message, Notice, Section } from './shared';

const STATES: Record<string, [string, 'secondary' | 'destructive' | 'outline']> = {
  match: ['Unchanged', 'secondary'],
  changed: ['Changed or damaged', 'destructive'],
  missing: ['Missing', 'destructive'],
  'not mounted': ['Drive not connected', 'outline'],
  unknown: ['Could not be read', 'outline'],
};
const DECODING: Record<string, string> = {
  'decodes now': 'Plays to the end',
  fails: 'Does not play',
  'cannot check here': 'Cannot check here',
};

const features = tableFeatures({
  rowSortingFeature,
  rowSelectionFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns,
});
const columns: ColumnDef<typeof features, HealthFile>[] = [
  { accessorKey: 'source', header: 'File' },
  { accessorFn: (file) => STATES[file.state]?.[0] ?? file.state, id: 'state', header: 'Last check' },
];

function useWork<K extends keyof Work>(project: Project, kind: K) {
  const start = useMutation({
    mutationFn: (body: object) => act(kind, { id: project.id, ...body }),
    onError: (error) => getHost().toast(message(error)),
    onSettled: () => refresh(project.id),
  });
  const state: Work[K] = project.work?.[kind];
  return { start: start.mutate, state, running: start.isPending || state?.status === 'running' };
}

function Files({ files, selected, onSelect }: { files: HealthFile[]; selected: string[]; onSelect: (names: string[]) => void }) {
  const rowSelection: Record<string, true> = Object.fromEntries(selected.map((name) => [name, true as const]));
  const table = useTable({
    features,
    columns,
    data: files,
    getRowId: (file: HealthFile) => file.source,
    state: { rowSelection },
    onRowSelectionChange: (change) => {
      const value = typeof change === 'function' ? change(rowSelection) : change;
      onSelect(Object.keys(value));
    },
  });
  return (
    <Table>
      <TableHeader>
        {table.getHeaderGroups().map((group) => (
          <TableRow key={group.id}>
            <TableHead className="w-10">
              <span className="sr-only">Restore</span>
            </TableHead>
            {group.headers.map((header) => {
              const sorted = header.column.getIsSorted();
              return (
                <TableHead key={header.id} aria-sort={sorted ? (sorted === 'asc' ? 'ascending' : 'descending') : undefined}>
                  <Button variant="ghost" size="sm" className="-ml-2.5" onClick={header.column.getToggleSortingHandler()}>
                    <table.FlexRender header={header} />
                    {sorted === 'asc' && <ArrowUpIcon data-icon="inline-end" />}
                    {sorted === 'desc' && <ArrowDownIcon data-icon="inline-end" />}
                  </Button>
                </TableHead>
              );
            })}
          </TableRow>
        ))}
      </TableHeader>
      <TableBody>
        {table.getRowModel().rows.map((row) => {
          const file = row.original;
          const [label, variant] = STATES[file.state] ?? [file.state, 'outline'];
          return (
            <TableRow key={row.id}>
              <TableCell>
                <Checkbox
                  aria-label={`Choose ${file.source} for the restore test`}
                  checked={row.getIsSelected()}
                  onCheckedChange={(checked) => row.toggleSelected(checked === true)}
                />
              </TableCell>
              <TableCell className="break-all whitespace-normal">{file.source}</TableCell>
              <TableCell>
                <span className="flex flex-wrap items-center gap-2">
                  <Badge variant={variant}>{label}</Badge>
                  {file.decoding && DECODING[file.decoding] && (
                    <Badge variant={file.decoding === 'fails' ? 'destructive' : 'outline'}>{DECODING[file.decoding]}</Badge>
                  )}
                </span>
              </TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

const inMonths = (months: number) => {
  const date = new Date();
  date.setMonth(date.getMonth() + months);
  return date.toISOString().slice(0, 10);
};

export function HealthView({ project }: { project: Project }) {
  const protect = useWork(project, 'protect');
  const check = useWork(project, 'check');
  const rehearse = useWork(project, 'rehearse');
  const [decode, setDecode] = useState(false);
  const [remind, setRemind] = useState('6');
  const [selected, setSelected] = useState<string[]>([]);
  const { health } = project;
  const busy = protect.running || check.running || rehearse.running || project.work?.moments?.status === 'running';

  if (!health || health.missing)
    return (
      <Section
        title="Archive health"
        about="A recovery folder lists every copy with its fingerprint. Later checks show if a file changed or went missing."
      >
        {health?.missing && (
          <Notice title="The recovery folder was not found">It was at {health.folder}. Connect its drive, or make a new one.</Notice>
        )}
        {protect.state?.status === 'failed' && (
          <Notice error title="The recovery folder was not made">
            {protect.state.error}
          </Notice>
        )}
        <p className="max-w-[62ch]">It is made beside your folders. It holds text files only, so it is small. Copy it to another drive.</p>
        {protect.running ? (
          <Busy>Reading every copy once. This takes about as long as copying the archive.</Busy>
        ) : (
          <Button className="self-start" disabled={busy} onClick={() => protect.start({})}>
            Make a recovery folder
          </Button>
        )}
      </Section>
    );
  if (health.error)
    return (
      <Section title="Archive health">
        <Notice error title="The recovery folder cannot be read">
          {health.error}
        </Notice>
      </Section>
    );

  const files = health.files ?? [];
  const bad = files.filter((file) => file.state === 'changed' || file.state === 'missing' || file.decoding === 'fails');
  const unread = files.filter((file) => file.state === 'not mounted' || file.state === 'unknown');
  const restore = () =>
    getHost().browse((path) => rehearse.start({ path, names: selected }));

  return (
    <>
      <Section title="Archive health" about={<>Last read {day(health.checked_at ?? '')}. A check never repairs or changes a file.</>}>
        <p className="text-xl font-semibold tracking-tight">
          {bad.length
            ? `${plural(bad.length, 'file')} need your attention`
            : unread.length
              ? `${plural(unread.length, 'file')} could not be read`
              : `All ${plural(files.length, 'file')} were unchanged`}
        </p>
        {!!bad.length && (
          <Notice error title="Restore these from another copy">
            Do not delete any original or backup of {bad[0].source}
            {bad.length > 1 && ` and ${bad.length - 1} more`}.
          </Notice>
        )}
        {health.review_due && <Notice title="A new check is due">You planned it for {day(health.next_review ?? '')}.</Notice>}
        {check.state?.status === 'failed' && (
          <Notice error title="The check did not finish">
            {check.state.error}
          </Notice>
        )}
        <FieldGroup>
          <Field orientation="horizontal">
            <Checkbox id="health-decode" checked={decode} onCheckedChange={(value) => setDecode(value === true)} />
            <FieldContent>
              <FieldLabel htmlFor="health-decode">Also play every file to the end</FieldLabel>
              <FieldDescription>Finds a file that never played correctly. Much slower.</FieldDescription>
            </FieldContent>
          </Field>
          <Field className="max-w-60">
            <FieldLabel htmlFor="health-remind">Next check</FieldLabel>
            <NativeSelect id="health-remind" className="w-full" value={remind} onChange={(event) => setRemind(event.target.value)}>
              <NativeSelectOption value="6">In 6 months</NativeSelectOption>
              <NativeSelectOption value="12">In a year</NativeSelectOption>
              <NativeSelectOption value="">No reminder</NativeSelectOption>
            </NativeSelect>
            <FieldDescription>Shown in your project list</FieldDescription>
          </Field>
        </FieldGroup>
        {check.running ? (
          <Busy>Reading every copy. You can leave this page open and do something else.</Busy>
        ) : (
          <Button
            className="self-start"
            disabled={busy}
            onClick={() => check.start({ decode, next_review: remind ? inMonths(Number(remind)) : undefined })}
          >
            Check all files now
          </Button>
        )}
      </Section>
      <Section title="Files" about="Tick a few files to practise a restore. They are copied to a new folder and checked there.">
        <Files files={files} selected={selected} onSelect={setSelected} />
        {rehearse.state?.status === 'completed' && (
          <Notice title={rehearse.state.result.ok ? 'The restore test worked' : 'The restore test found a problem'} error={!rehearse.state.result.ok}>
            {rehearse.state.result.ok
              ? `The copies are in ${rehearse.state.result.target}. You can delete that folder.`
              : rehearse.state.result.files.filter((file) => file.status !== 'verified').map((file) => `${file.file}: ${file.status}`).join('; ')}
          </Notice>
        )}
        {rehearse.state?.status === 'failed' && (
          <Notice error title="The restore test did not work">
            {rehearse.state.error}
          </Notice>
        )}
        {rehearse.running ? (
          <Busy>Copying and checking…</Busy>
        ) : (
          <Button variant="outline" className="self-start" disabled={busy || !selected.length} onClick={restore}>
            {selected.length ? `Test a restore of ${plural(selected.length, 'file')}` : 'Test a restore'}
          </Button>
        )}
        <p className="text-xs break-all text-muted-foreground">Recovery folder: {health.folder}</p>
      </Section>
    </>
  );
}
