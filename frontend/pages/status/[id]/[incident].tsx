import { IncidentLog } from "@/components/IncidentLog";
import { Page } from "@/components/Page";
import { Halt, Section, State } from "@/components/Parts";
import { useStatus, useStatusPath } from "@/components/useStatus";
import {
  incidentPath,
  incidentState,
  incidentTimes,
  incidentTitle,
  watchRefusal,
} from "@/lib/watch-words";

export default function OneIncident() {
  const [id, opened] = useStatusPath();
  const answer = useStatus(id);
  const status = answer?.ok ? answer.value : null;
  const incident = status?.incidents.find(
    (each) => incidentPath(id, each) === `/status/${id}/${opened}`,
  );
  return (
    <Page
      title={status ? `An incident on ${status.host} | Helix` : "An incident | Helix"}
      description="What Helix saw when a site was broken."
    >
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
        {status && !incident && (
          <Halt
            refusal={{
              title: "This incident is not here",
              what: "Helix shows the 20 newest incidents of a site, and keeps each for a year.",
              next: "The link may also be mistyped.",
            }}
          >
            <a className="btn" href={`/status/${id}`}>
              All about {status.host}
            </a>
          </Halt>
        )}
        {status && incident && (
          <>
            <p className="quiet">
              <a href={`/status/${id}`}>{status.host}</a>
            </p>
            <h1 className="close">{incidentTitle(incident, status.state)}</h1>
            <p className="lead">
              <State {...incidentState(incident, status.state)} />
            </p>
            <p className="measure">{incidentTimes(incident)}</p>
            <Section title="What happened">
              <IncidentLog incident={incident} watch={status} />
            </Section>
            {incident.events.every((event) => !event.evidence.length) && (
              <Section title="What Helix saw">
                <p className="measure">
                  The evidence is not public, because it can quote the site. Whoever started the
                  watch finds it on their private page.
                </p>
              </Section>
            )}
          </>
        )}
      </div>
    </Page>
  );
}
