import { useEffect, useRef, type ReactNode } from "react";

import type { Kind, Refusal } from "@/lib/explain";

/** Small pieces that several pages use. Every text is a child of an element, never markup. */

export function Section({
  id,
  title,
  later,
  reached,
  children,
}: {
  id?: string;
  title: string;
  /** A step that is not open yet. */
  later?: boolean;
  /** A step that has just opened. The focus goes there, because the button before it is gone. */
  reached?: boolean;
  children?: ReactNode;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (reached) heading.current?.focus();
  }, [reached]);
  return (
    <section className={later ? "sect later" : "sect"} id={id}>
      <h2 tabIndex={reached ? -1 : undefined} ref={heading}>
        {title}
      </h2>
      <div className="stack">{children}</div>
    </section>
  );
}

export function Facts({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="facts">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Always a colour and a word. */
export function State({ word, kind, big }: { word: string; kind: Kind; big?: boolean }) {
  return <span className={`state ${kind}${big ? " big" : ""}`}>{word}</span>;
}

/** A whole page that only says why there is nothing else to see. */
export function Halt({ refusal, children }: { refusal: Refusal; children?: ReactNode }) {
  return (
    <>
      <h1>{refusal.title}</h1>
      <p className="lead">{refusal.what}</p>
      <p className="lead">{refusal.next}</p>
      <div className="row after">{children}</div>
    </>
  );
}

/** The same next to the button that did not work. */
export function Trouble({ refusal }: { refusal: Refusal }) {
  return (
    <div className="trouble measure" role="alert">
      <p className="err">{refusal.title}.</p>
      <p>
        {refusal.what} {refusal.next}
      </p>
    </div>
  );
}
