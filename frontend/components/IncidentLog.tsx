import { State } from "@/components/Parts";
import { sentence } from "@/lib/explain";
import { EVENT, STATE, at, causeOf, clock, onDay } from "@/lib/watch-words";
import type { Incident, WatchFacts } from "@/lib/watching";

/**
 * What happened, oldest first. The public page gets neither evidence nor next steps from the API,
 * so none appear there.
 */
export function IncidentLog({ incident, watch }: { incident: Incident; watch: WatchFacts }) {
  const { events } = incident;
  const last = events.at(-1)?.at ?? incident.openedAt;
  const seenSince = watch.checkedAt && Date.parse(watch.checkedAt) > Date.parse(last);
  return (
    <ol className="log">
      {events.map((event, index) => (
        <li key={index}>
          <Time iso={event.at} before={events[index - 1]?.at} />
          <div className="stack">
            <p>
              <State {...EVENT[event.kind]} />
            </p>
            <p className="measure">
              {event.cause && <strong>{sentence(event.summary)}</strong>}
              {event.cause ? ` ${causeOf(event)}` : sentence(event.summary)}
            </p>
            {event.nextStep && (
              <p className="measure">What to do next: {sentence(event.nextStep)}</p>
            )}
            {event.evidence.length > 0 && (
              <div>
                <p className="quiet">What gave it away</p>
                <ul className="evidence">
                  {event.evidence.map((line, place) => (
                    <li className="mono" key={place}>
                      {line}
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </li>
      ))}
      {!incident.closedAt && watch.state !== "broken" && (
        <li>
          <span>After that</span>
          <div className="stack">
            <p>
              <State {...STATE[watch.state]} />
            </p>
            <p className="measure">
              {watch.state === "working"
                ? "The site answers again. Helix closes the incident after two good answers in a row."
                : "Helix does not know how it went on."}
            </p>
          </div>
        </li>
      )}
      {!incident.closedAt && watch.state === "broken" && watch.checkedAt && seenSince && (
        <li>
          <Time iso={watch.checkedAt} before={last} />
          <div className="stack">
            <p>
              <State {...STATE.broken} />
            </p>
            <p className="measure">That was the last check. The incident is still open.</p>
          </div>
        </li>
      )}
    </ol>
  );
}

/** The day is said once, and again when it changes. */
function Time({ iso, before }: { iso: string; before?: string }) {
  const sameDay = before && onDay(before) === onDay(iso);
  return <time dateTime={iso}>{sameDay ? clock(iso) : at(iso)}</time>;
}
