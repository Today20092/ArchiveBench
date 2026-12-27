import { TriangleAlertIcon } from 'lucide-react';
import type { ReactNode } from 'react';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Spinner } from '@/components/ui/spinner';

/** One part of a step: what it is on the left, the work on the right, as on the other screens. */
export function Section({ title, about, children }: { title: string; about?: ReactNode; children: ReactNode }) {
  return (
    <section className="grid gap-x-12 gap-y-6 border-t py-10 first:border-t-0 first:pt-6 min-[1041px]:grid-cols-[224px_minmax(0,1fr)]">
      <div className="flex flex-col gap-2">
        <h3 className="text-xl font-semibold tracking-tight">{title}</h3>
        {about && <div className="max-w-[62ch] text-muted-foreground">{about}</div>}
      </div>
      <div className="flex min-w-0 flex-col gap-6">{children}</div>
    </section>
  );
}

export function Notice({
  title,
  children,
  error = false,
}: {
  title: string;
  children?: ReactNode;
  error?: boolean;
}) {
  return (
    <Alert variant={error ? 'destructive' : 'default'} role={error ? 'alert' : 'note'}>
      <TriangleAlertIcon className={error ? undefined : 'text-warning'} />
      <AlertTitle>{title}</AlertTitle>
      {children && <AlertDescription className="break-words">{children}</AlertDescription>}
    </Alert>
  );
}

export function Busy({ children }: { children: ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-3 text-muted-foreground">
      <Spinner role="presentation" aria-hidden />
      <span className="min-w-0 break-words">{children}</span>
    </p>
  );
}

export const message = (error: unknown) => (error instanceof Error ? error.message : String(error));
