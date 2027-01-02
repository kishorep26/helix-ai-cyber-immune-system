import { useState } from "react";

import { Page } from "@/components/Page";
import { Facts, Halt, State } from "@/components/Parts";
import { TimeBar } from "@/components/TimeBar";
import { useStatus, useStatusPath } from "@/components/useStatus";
import { STEP_KEYS } from "@/lib/api";
import { number, timeBar } from "@/lib/timing";
import {
  STATE,
  aboutDays,
  aboutState,
  at,
  countsOf,
  incidentCause,
  incidentPath,
  incidentState,
  incidentTitle,
  lastDays,
  onDay,
  watchRefusal,
} from "@/lib/watch-words";
import type { Check, Status } from "@/lib/watching";

const SHOWN_FIRST = 8;

export default function PublicStatus() {
  const [id] = useStatusPath();
  const answer = useStatus(id);
  const name = answer?.ok
    ? `${answer.value.host}: ${STATE[answer.value.state].word}`
    : "Status of a site";
  return (
    <Page title={`${name} | Helix`} description="Whether a site works, as seen by Helix.">
      <noscript>
        <p className="lead">This page needs JavaScript.</p>
      </noscript>
      <div className="any">
        {!answer && <p role="status">Asking Helix.</p>}
        {answer && !answer.ok && (
          <Halt refusal={watchRefusal(answer.problem)}>
            <a className="btn" href="/">
              Check a site
            </a>
          </Halt>
        )}
        {answer?.ok && <Seen id={id} status={answer.value} />}
      </div>
    </Page>
  );
}

function Seen({ id, status }: { id: string; status: Status }) {
  const { incidents } = status;
  const ended = status.state === "ended";
  // After an opt-out or a rule in robots.txt the API sends no history at all.
  const empty = status.endedBecause === "opted_out" || status.endedBecause === "robots";
  return (
    <>
      <h1>{status.host}</h1>
      <p className="lead">
        <State {...STATE[status.state]} big />
      </p>
      <p className="measure">{aboutState(status)}</p>
      <div className="apart">
        <Facts
          rows={[
            ["Last check", status.checkedAt ? at(status.checkedAt) : "None yet"],
            ["Helix's own last run", status.lastRoundAt ? at(status.lastRoundAt) : "None yet"],
            [ended ? "Ended" : "Watched until", at(status.endsAt)],
          ]}
        />
      </div>
      {!empty && (
        <>
          <Days status={status} />
          <section className="part">
            <h2>Incidents</h2>
            {incidents.length === 0 ? (
              <p className="measure after">Helix has seen none.</p>
            ) : (
              <ul className="rows">
                {incidents.map((incident) => (
                  <li key={incident.openedAt}>
                    <State {...incidentState(incident, status.state)} />
                    <span>
                      <a href={incidentPath(id, incident)}>
                        {at(incident.openedAt)}: {incidentTitle(incident, status.state)}
                      </a>
                      <span className="mean">{incidentCause(incident)}</span>
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </section>
          <Checks results={status.results} />
        </>
      )}
      <p className="measure quiet far">
        Seen by Helix from one place, about every half hour. This page was not written by the
        site&apos;s owner, and a short failure between two checks can go unnoticed.
      </p>
    </>
  );
}

function Days({ status }: { status: Status }) {
  const marks = lastDays(status.days);
  const inside = status.days.filter((day) => marks.some((mark) => mark.day === day.day));
  return (
    <section className="part">
      <h2>The last 90 days</h2>
      <div className="days" aria-hidden="true">
        {marks.map((mark) => (
          <i key={mark.day} className={mark.look} />
        ))}
      </div>
      <p className="ends" aria-hidden="true">
        <span>{onDay(marks[0].day)}</span>
        <span>Today, {onDay(marks[marks.length - 1].day)}</span>
      </p>
      <ul className="legend" aria-hidden="true">
        <li className="good">Working at every look that could tell</li>
        <li className="bad">Broken at least once</li>
        <li className="unsure">Could not check</li>
        <li className="blank">Nobody looked</li>
      </ul>
      <p className="measure after">{aboutDays(marks)}</p>
      {inside.length > 0 && (
        <details>
          <summary>Day by day</summary>
          <Facts rows={inside.toReversed().map((day) => [onDay(day.day), countsOf(day)])} />
        </details>
      )}
    </section>
  );
}

/** The newest checks. Pressing one draws where its time went. */
function Checks({ results }: { results: Check[] }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  if (!results.length) return null;
  const check = results.find((result) => result.at === chosen) ?? results[0];
  const failed = check.stoppedAt ? STEP_KEYS.indexOf(check.stoppedAt) : -1;
  const bar = check.timings && timeBar(check.timings, failed);
  const state = STATE[check.verdict];
  return (
    <section className="part">
      <TimeBar
        key={check.at}
        bar={bar}
        kind={state.kind}
        note={
          bar
            ? `This is the check of ${at(check.at)}: ${state.word.toLowerCase()}.`
            : `No times were recorded for the check of ${at(check.at)}, so there is nothing to draw.`
        }
      />
      <h3 className="apart">Recent checks</h3>
      <p className="measure quiet">Choose one to see where its time went.</p>
      <ul className="rows">
        {results.slice(0, all ? undefined : SHOWN_FIRST).map((result) => (
          <li key={result.at}>
            <State {...STATE[result.verdict]} />
            <button
              type="button"
              className="link"
              aria-pressed={result === check}
              onClick={() => setChosen(result.at)}
            >
              {at(result.at)}
            </button>
            <span className="val quiet">{total(result)}</span>
          </li>
        ))}
      </ul>
      {results.length > SHOWN_FIRST && !all && (
        <p className="after">
          <button type="button" className="btn second" onClick={() => setAll(true)}>
            Show all {results.length}
          </button>
        </p>
      )}
    </section>
  );
}

function total({ timings }: Check): string {
  if (!timings) return "No times";
  const ms = STEP_KEYS.reduce((sum, key) => sum + timings[key], 0);
  return ms < 0.5 ? "under 1 ms" : `${number(ms)} ms`;
}
