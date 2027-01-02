import type { CSSProperties } from "react";

import type { Kind } from "@/lib/explain";
import { STEPS, describe, number, type Bar, type Part } from "@/lib/timing";

const css = (values: Record<`--${string}`, string>) => values as CSSProperties;
/** Longer checks are uncovered in this time. Shorter ones take as long as they really took. */
const LONGEST_DRAWING_MS = 1200;

/**
 * Where the time went, at true scale. The bar and the fan are for the eye only: the list of steps
 * under them says the same in words and numbers.
 */
export function TimeBar({ bar, kind, note }: { bar: Bar | null; kind: Kind; note: string }) {
  if (!bar) {
    return (
      <>
        <div className="time-head">
          <h2>Where the time went</h2>
        </div>
        <div className="scale empty">
          <div className="bar" />
        </div>
        <p className="time-note">{note}</p>
      </>
    );
  }
  const look = (part: Part) =>
    [
      `s${part.index}`,
      part.state === "failed" && (kind === "fail" ? "stop bad" : "stop"),
      (part.state === "not reached" || part.state === "not used") && "off",
    ]
      .filter(Boolean)
      .join(" ");
  const drawn = bar.parts.filter((part) => part.state === "done" || part.state === "failed");

  // Each ribbon leads from a step's true size on the bar to its column of text.
  const fan = (standing: boolean) =>
    drawn.map((part) => {
      const [a, b] = [part.from * 10, (part.from + part.size) * 10];
      const [c, d] = [(part.index + 1) * 200, part.index * 200];
      const points = standing
        ? `0,${a} 0,${b} 100,${c} 100,${d}`
        : `${a},0 ${b},0 ${c},100 ${d},100`;
      return <polygon key={part.index} className={look(part)} points={points} />;
    });

  return (
    <>
      <div className="time-head">
        <h2>Where the time went</h2>
        <p>{number(bar.total)} ms in all</p>
      </div>
      <div className="scale" style={css({ "--draw": `${Math.min(bar.total, LONGEST_DRAWING_MS)}ms` })}>
        <div className="ticks" aria-hidden="true">
          {bar.ticks.map(({ ms, at }) => (
            <span key={ms} style={css({ "--at": `${at}%` })}>
              {number(ms)} ms
            </span>
          ))}
        </div>
        <div className="bar" aria-hidden="true">
          {drawn.map((part) => (
            <i
              key={part.index}
              className={`${look(part)}${part.index && part.size > 2 ? " edge" : ""}`}
              style={css({ "--from": `${part.from}%`, "--size": `${part.size}%` })}
            />
          ))}
          <b />
        </div>
        <svg className="fan flat" aria-hidden="true" viewBox="0 0 1000 100" preserveAspectRatio="none">
          {fan(false)}
        </svg>
        <svg className="fan up" aria-hidden="true" viewBox="0 0 100 1000" preserveAspectRatio="none">
          {fan(true)}
        </svg>
        <ol className="cols">
          {bar.parts.map((part) => (
            <li key={part.index} className={look(part)}>
              <strong>{STEPS[part.index].name}</strong> <span className="ms">{label(part)}</span>{" "}
              <span className="what">{STEPS[part.index].what}</span>
            </li>
          ))}
        </ol>
      </div>
      <p className="time-note measure">
        {describe(bar)} {note}
      </p>
    </>
  );
}

function label({ state, ms }: Part): string {
  if (state === "not reached") return "Not reached";
  if (state === "not used") return "Not used";
  if (state === "failed") return "Failed";
  return ms < 1 ? "under 1 ms" : `${number(ms)} ms`;
}
