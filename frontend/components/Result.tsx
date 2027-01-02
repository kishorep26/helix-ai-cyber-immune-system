import type { Ref } from "react";

import { TimeBar } from "@/components/TimeBar";
import type { Fact, Refusal, View } from "@/lib/explain";
import { SETUP_GUIDE } from "@/lib/site";

/**
 * Parts of a result come from a site nobody has vetted. They are only ever children of an element,
 * which React writes as text. They are never made into markup, a link or a style.
 */
export function Result({
  view,
  reusedFrom,
  watchable = null,
  heading,
}: {
  view: View;
  /** When an earlier answer is shown again: when that check was made. */
  reusedFrom: string | null;
  /** The address as typed, when Helix can keep watching it. */
  watchable?: string | null;
  heading: Ref<HTMLHeadingElement>;
}) {
  return (
    <>
      <h2 className="verdict" tabIndex={-1} ref={heading}>
        <span className={`state ${view.kind}`}>{view.verdict}</span>
      </h2>
      <p className="about-what">{view.address}</p>
      {reusedFrom && (
        <p className="reused measure">
          This result is from {reusedFrom}. The same address was checked moments ago, so Helix did
          not ask the site again.
        </p>
      )}
      <div className="why">
        <div>
          <h3>Why</h3>
          <p className="cause">{view.why}</p>
          <p className="sure measure">{view.sure}</p>
        </div>
        <div>
          <h3>What to do next</h3>
          <p>{view.next}</p>
        </div>
      </div>
      <section className="part">
        <TimeBar bar={view.bar} kind={view.kind} note={view.timeNote} />
      </section>
      <section className="part">
        <h2>{view.kind === "none" ? "The rule" : "What Helix saw"}</h2>
        <Evidence facts={view.facts} />
      </section>
      <section className="part stack">
        {view.kind === "none" ? (
          <>
            <h2>Check it from inside your own network</h2>
            <p className="measure">
              Helix can look at private addresses too, if you{" "}
              <a href="/about-checks#run">run it yourself</a>.
            </p>
          </>
        ) : watchable ? (
          <>
            <h2>Watch this site</h2>
            <p className="measure">
              Helix can look again about every half hour and{" "}
              {view.kind === "fail"
                ? "tell you when it works again"
                : view.kind === "ok"
                  ? "tell you when it breaks, and why"
                  : "tell you if it finds a fault"}
              . No account and no email.
            </p>
            <p>
              <a className="btn second" href={`/watch#site=${encodeURIComponent(watchable)}`}>
                Watch this site
              </a>
            </p>
            <p className="measure">
              It can also run in a GitHub repository of yours.{" "}
              <a href={SETUP_GUIDE}>How to set it up</a>.
            </p>
          </>
        ) : (
          <>
            <h2>Keep looking, from your own repository</h2>
            <p className="measure">
              This page checks once. To have a site checked on a timer, run Helix in a GitHub
              repository of yours. It opens an issue when the site breaks, says why, and closes it
              when the site works again. It needs no server.
            </p>
            <p>
              <a className="btn second" href={SETUP_GUIDE}>
                Set it up on GitHub
              </a>
            </p>
          </>
        )}
      </section>
    </>
  );
}

export function Evidence({ facts }: { facts: Fact[] }) {
  return (
    <dl className="facts">
      {facts.map((fact) => (
        <div key={fact.label}>
          <dt>{fact.label}</dt>
          <dd>
            {fact.values.map((value, index) => (
              <span
                key={index}
                className={`${fact.exact ? "mono" : "val"}${fact.fault ? " hit" : ""}`}
              >
                {value}
              </span>
            ))}
            {fact.meaning && <span className="mean">{fact.meaning}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function Refused({
  refusal,
  heading,
}: {
  refusal: Refusal;
  heading: Ref<HTMLHeadingElement>;
}) {
  return (
    <>
      <h2 className="refused" tabIndex={-1} ref={heading}>
        {refusal.title}
      </h2>
      <div className="why">
        <div>
          <h3>What happened</h3>
          <p>{refusal.what}</p>
        </div>
        <div>
          <h3>What to do next</h3>
          <p>{refusal.next}</p>
        </div>
      </div>
      <p className="after">
        <a href="/about-checks#limits">All the limits</a>, or{" "}
        <a href="/about-checks#run">run Helix yourself</a>.
      </p>
    </>
  );
}
