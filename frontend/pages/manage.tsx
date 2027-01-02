import { useEffect, useRef, useState } from "react";

import { ChannelForm, CodeForm } from "@/components/Channels";
import { IncidentLog } from "@/components/IncidentLog";
import { Page } from "@/components/Page";
import { Facts, Halt, Section, State, Trouble } from "@/components/Parts";
import { Evidence } from "@/components/Result";
import { PrivateLink } from "@/components/SaveLink";
import { TimeBar } from "@/components/TimeBar";
import { useAbout } from "@/components/useAbout";
import { LOOK_AGAIN_MS } from "@/components/useStatus";
import { problem as because, type Answer, type Problem } from "@/lib/api";
import { explain, type Refusal } from "@/lib/explain";
import {
  CHANNEL_STATE,
  SERVICE,
  STATE,
  aboutChannel,
  aboutState,
  at,
  channelName,
  endsSoon,
  incidentState,
  incidentTitle,
  onDay,
  watchRefusal,
} from "@/lib/watch-words";
import {
  LOOKS,
  deleteWatch,
  openWatch,
  pauseWatch,
  removeChannel,
  renewWatch,
  replaceToken,
  resumeWatch,
  tokenIn,
  type AddedChannel,
  type Channel,
  type Watch,
} from "@/lib/watching";

type Found =
  | { at: "asking" }
  | { at: "problem"; problem: Problem }
  | { at: "open"; token: string; watch: Watch }
  | { at: "deleted"; host: string };

export default function Manage() {
  const [found, setFound] = useState<Found>({ at: "asking" });
  const turn = useRef(0);

  /** The token is read from the address each time, and kept only while this page is open. */
  async function look() {
    const mine = ++turn.current;
    const token = tokenIn(location.hash);
    const answer = token ? await openWatch(token) : await missing();
    if (mine !== turn.current) return;
    setFound(
      answer.ok && token
        ? { at: "open", token, watch: answer.value }
        : { at: "problem", problem: answer.ok ? because("link_not_valid") : answer.problem },
    );
  }
  /** An answer may come after the link was replaced or the watch deleted. It changes neither. */
  const fresher = (watch: Watch) =>
    setFound((now) =>
      now.at === "open" && now.watch.publicId === watch.publicId ? { ...now, watch } : now,
    );
  useEffect(() => {
    const again = () => {
      setFound({ at: "asking" });
      void look();
    };
    void look();
    addEventListener("hashchange", again);
    return () => removeEventListener("hashchange", again);
  }, []);

  return (
    <Page
      title="Manage a watch | Helix"
      description="Change, pause or delete a watch."
      keepFragment
    >
      <noscript>
        <p className="lead">This page needs JavaScript.</p>
      </noscript>
      <div className="any">
        {found.at === "asking" && <p role="status">Opening your watch.</p>}
        {found.at === "problem" && (
          <Halt refusal={watchRefusal(found.problem)}>
            {found.problem.code !== "link_not_valid" && (
              <button type="button" className="btn" onClick={look}>
                Try again
              </button>
            )}
            <a className={found.problem.code === "link_not_valid" ? "btn" : "btn second"} href="/">
              Check a site
            </a>
          </Halt>
        )}
        {found.at === "deleted" && (
          <Halt
            refusal={{
              title: "Deleted",
              what: `The watch on ${found.host} is gone, with its results, incidents and alerts. Both links stopped working.`,
              next: "The public page can still appear for about 30 seconds.",
            }}
          >
            <a className="btn" href="/">
              Check a site
            </a>
          </Halt>
        )}
        {found.at === "open" && (
          <Opened
            key={found.watch.publicId}
            token={found.token}
            watch={found.watch}
            onChange={setFound}
            onWatch={fresher}
          />
        )}
      </div>
    </Page>
  );
}

/** A malformed link is not worth a question to the API. */
const missing = (): Promise<Answer<Watch>> =>
  Promise.resolve({ ok: false, problem: because("link_not_valid") });

type Place = "checks" | "alerts" | "links" | "delete";
interface Said {
  place: Place;
  text?: string;
  trouble?: Refusal;
}

function Opened({
  token,
  watch,
  onChange,
  onWatch,
}: {
  token: string;
  watch: Watch;
  onChange: (found: Found) => void;
  onWatch: (watch: Watch) => void;
}) {
  const about = useAbout();
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said | null>(null);
  const [adding, setAdding] = useState(false);
  const [added, setAdded] = useState<AddedChannel | null>(null);
  const [replaced, setReplaced] = useState(false);

  const shown = useRef(0);

  function show(fresh: Watch) {
    shown.current++;
    onWatch(fresh);
  }
  /** What a button has brought in the meantime is newer. */
  async function refresh() {
    const before = shown.current;
    const fresh = await openWatch(token);
    if (fresh.ok && before === shown.current) show(fresh.value);
  }
  useEffect(() => {
    // A page that was left open must not go on saying "Working".
    const look = () => {
      if (document.visibilityState !== "hidden") void refresh();
    };
    const timer = setInterval(look, LOOK_AGAIN_MS);
    document.addEventListener("visibilitychange", look);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", look);
    };
  });

  /** One button at a time. What goes wrong is said next to the button. */
  async function run<T>(
    place: Place,
    request: (token: string) => Promise<Answer<T>>,
    done: (value: T) => string | void,
  ) {
    if (busy) return;
    setBusy(true);
    setSaid(null);
    const answer = await request(token);
    setBusy(false);
    if (answer.ok) {
      const text = done(answer.value);
      if (text) setSaid({ place, text });
      return;
    }
    const { problem } = answer;
    if (problem.code === "link_not_valid") return onChange({ at: "problem", problem });
    const trouble = watchRefusal(problem);
    if (place === "links") {
      trouble.next +=
        " If your link has stopped working by then, the answer with the new one got lost. Nobody can open the watch any more, and it ends by itself.";
    }
    setSaid({ place, trouble });
    if (problem.code === "watch_ended" || problem.code === "no_such_channel") {
      // What this page shows is out of date.
      const fresh = await openWatch(token);
      if (fresh.ok) show(fresh.value);
    }
  }
  const answers = (place: Place) => {
    const here = said?.place === place ? said : null;
    return (
      <>
        <p role="status">{here?.text}</p>
        {here?.trouble && <Trouble refusal={here.trouble} />}
      </>
    );
  };
  const button = (text: string, onClick: () => void, look = "btn second") => (
    <button type="button" className={look} aria-disabled={busy || undefined} onClick={onClick}>
      {text}
    </button>
  );

  const ended = watch.state === "ended";
  const soon = endsSoon(watch);
  const renew = () =>
    run("checks", renewWatch, (fresh) => {
      show(fresh);
      return `Renewed. The watch now ends on ${onDay(fresh.endsAt)}.`;
    });
  const last = watch.lastResult && explain(watch.lastResult, watch.address);
  const heard = watch.channels.some((channel) => channel.state === "active");
  const room = !about?.watching || watch.channels.length < about.watching.channelsPerWatch;

  return (
    <>
      <p className="quiet">Private page. Anyone with this link can change the watch.</p>
      <h1 className="close">{watch.host}</h1>
      <p className="lead">
        <State {...STATE[watch.state]} />
      </p>
      <p className="measure">{aboutState(watch)}</p>
      {soon && (
        <div className="notice measure">
          <p>
            <strong>This watch ends on {at(watch.endsAt)}.</strong> Renew it below to keep it for
            another 90 days.
          </p>
        </div>
      )}
      {ended && (
        <div className="notice measure">
          <p>
            <strong>Everything about it is deleted on {onDay(watch.dataDeletedAt)}.</strong> Until
            then you can bring it back, if there is a free place.
            {watch.endedBecause === "opted_out" &&
              " That works only after the owner of the site has allowed Helix again."}
            {watch.endedBecause === "robots" &&
              " It ends again at the next round if the rule in robots.txt is still there."}
          </p>
        </div>
      )}

      <Section title="The checks">
        <Facts
          rows={[
            ["Address", <span className="mono" key="address">{watch.address}</span>],
            ["Last check", watch.checkedAt ? at(watch.checkedAt) : "None yet"],
            [
              "Next check",
              watch.nextCheckAbout ? (
                <>
                  About {at(watch.nextCheckAbout)}
                  <span className="mean">Two checks are 15 to 45 minutes apart.</span>
                </>
              ) : ended ? (
                "None, the watch has ended"
              ) : (
                "None while the checks are paused"
              ),
            ],
            [
              ended ? "Ended" : "Ends",
              `${at(watch.endsAt)}${ended ? "" : ", unless you renew it"}`,
            ],
          ]}
        />
        {watch.state === "paused" && (
          <p className="measure">
            While it is paused you get no alerts. The watch still ends on the same day, and Helix
            does not send the reminder a week before.
          </p>
        )}
        <div className="row">
          {button(ended ? "Bring it back for 90 days" : "Renew for 90 days", renew, soon || ended ? "btn" : undefined)}
          {!ended &&
            (watch.state === "paused"
              ? button("Go on with the checks", () =>
                  run("checks", resumeWatch, (fresh) => {
                    show(fresh);
                    return "The checks go on. The next one comes within about 45 minutes.";
                  }),
                )
              : button("Pause the checks", () =>
                  run("checks", pauseWatch, (fresh) => {
                    show(fresh);
                    return "Paused. Helix no longer looks at the site, and sends no alerts.";
                  }),
                ))}
        </div>
        {answers("checks")}
      </Section>

      <Section title="Alerts">
        {watch.channels.length > 0 && (
          <dl className="facts">
            {watch.channels.map((channel) => (
              <div key={channel.id}>
                <dt>{channelName(channel, watch.channels)}</dt>
                <dd>
                  <State {...CHANNEL_STATE[channel.state]} />
                  <span className="mean">{aboutChannel(channel)}</span>
                  <div className="row few">
                    {channel.state === "waiting" &&
                      !ended &&
                      added?.channel.id !== channel.id &&
                      button("Type the code", () => {
                        setAdding(false);
                        setAdded({ channel, topic: null });
                      })}
                    <Ask
                      say="Remove"
                      about={channelName(channel, watch.channels)}
                      question={`Remove ${channelName(channel, watch.channels)}? No more alerts go there.`}
                      yes="Yes, remove it"
                      busy={busy}
                      onYes={() => remove(channel)}
                    />
                  </div>
                </dd>
              </div>
            ))}
          </dl>
        )}
        {!heard && (
          <p className="measure">
            <strong>You will not hear about the next failure</strong> until you add a channel and
            type its code.
            {!ended &&
              " Until then the watch can also lose its place after 7 days, if all places are taken."}
          </p>
        )}
        {answers("alerts")}
        {added ? (
          <>
            <h3>The code for {SERVICE[added.channel.kind]}</h3>
            <CodeForm
              key={added.channel.id}
              token={token}
              added={added}
              onConfirmed={(fresh) => {
                setAdded(null);
                show(fresh);
                setSaid({
                  place: "alerts",
                  text: `Confirmed. Alerts go to ${SERVICE[added.channel.kind]} from now on.`,
                });
              }}
              onGone={(fresh) => {
                setAdded(null);
                if (fresh) show(fresh);
                else void refresh();
              }}
            />
          </>
        ) : adding ? (
          <ChannelForm
            token={token}
            onAdded={(fresh) => {
              setAdding(false);
              setAdded(fresh);
              setSaid(null);
              void refresh();
            }}
          />
        ) : ended ? (
          <p>Renew the watch before you add a channel.</p>
        ) : room ? (
          <div className="row">
            {button(
              watch.channels.length ? "Add another channel" : "Add a channel",
              () => {
                setSaid(null);
                setAdding(true);
              },
              heard ? undefined : "btn",
            )}
          </div>
        ) : (
          <p>There is no room for another channel. Remove one first.</p>
        )}
      </Section>

      {last && (
        <Section title="The last check">
          <p>
            <State kind={last.kind} word={last.verdict} />
          </p>
          {!LOOKS.some((look) => look === watch.state) && watch.checkedAt && (
            <p className="measure">
              That was on {at(watch.checkedAt)}. How the site is doing now is not known.
            </p>
          )}
          <p className="measure">
            <strong>{last.why}</strong> {last.sure}
          </p>
          <p className="measure">What to do next: {last.next}</p>
          <Evidence facts={last.facts} />
        </Section>
      )}

      {last && (
        <section className="part">
          <TimeBar bar={last.bar} kind={last.kind} note={last.timeNote} />
        </section>
      )}

      <Section title="Incidents">
        {watch.incidents.length === 0 && <p>None so far.</p>}
        {watch.incidents.map((incident, index) => (
          <details key={incident.openedAt} open={index === 0 && !incident.closedAt}>
            <summary>
              <State {...incidentState(incident, watch.state)} />
              <span>
                {at(incident.openedAt)}. {incidentTitle(incident, watch.state)}.
              </span>
            </summary>
            <IncidentLog incident={incident} watch={watch} />
          </details>
        ))}
        {watch.incidents.length > 0 && (
          <p className="small quiet measure">
            These are the times when Helix looked. A fault may have started earlier, and ended
            sooner, than it saw.
          </p>
        )}
      </Section>

      <Section title="Links">
        <p className="measure">
          <a href={`/status/${watch.publicId}`}>The public page</a> shows the name of the site, how
          it is doing and its incidents. It shows no evidence and nothing of this page.
        </p>
        {replaced ? (
          <>
            <p className="measure">
              <strong>This is your new private link.</strong> The old one has stopped working. The
              public link is still the same.
            </p>
            <PrivateLink token={token} host={watch.host} />
          </>
        ) : (
          <>
            <p className="measure">
              If your private link got out, replace it. The old one stops working at once, and you
              have to save the new one.
            </p>
            <div className="row">
              {button("Replace the private link", () =>
                run("links", replaceToken, (fresh) => {
                  history.replaceState(null, "", `#${fresh}`);
                  onChange({ at: "open", token: fresh, watch });
                  setReplaced(true);
                }),
              )}
            </div>
          </>
        )}
        {answers("links")}
      </Section>

      <Section title="Delete">
        <p className="measure">
          Ends the watch and removes its address, results, incidents, alerts and both links. This
          cannot be undone.
        </p>
        <div className="row">
          <Ask
            say="Delete everything now"
            question={`Delete the watch on ${watch.host} and all its history?`}
            yes="Yes, delete it"
            busy={busy}
            danger
            onYes={() =>
              run("delete", deleteWatch, () => {
                history.replaceState(null, "", location.pathname);
                onChange({ at: "deleted", host: watch.host });
              })
            }
          />
        </div>
        {answers("delete")}
      </Section>
    </>
  );

  function remove(channel: Channel) {
    return run(
      "alerts",
      (key) => removeChannel(key, channel.id),
      (fresh) => {
        if (added?.channel.id === channel.id) setAdded(null);
        show(fresh);
        return "Removed.";
      },
    );
  }
}

/** A button that asks back before it does what cannot be undone. */
function Ask({
  say,
  about,
  question,
  yes,
  busy,
  danger,
  onYes,
}: {
  say: string;
  /** Said to screen readers, where several buttons have the same word. */
  about?: string;
  question: string;
  yes: string;
  busy: boolean;
  danger?: boolean;
  onYes: () => void;
}) {
  const [asking, setAsking] = useState(false);
  const text = useRef<HTMLParagraphElement>(null);
  const first = useRef<HTMLButtonElement>(null);
  const was = useRef(false);
  useEffect(() => {
    if (asking) text.current?.focus();
    else if (was.current) first.current?.focus();
    was.current = asking;
  }, [asking]);

  const look = danger ? "btn danger" : "btn second";
  if (!asking) {
    return (
      <button type="button" className={look} ref={first} onClick={() => setAsking(true)}>
        {say}{" "}
        {about && <span className="sr">{about}</span>}
      </button>
    );
  }
  return (
    <div className="stack">
      <p tabIndex={-1} ref={text}>
        <strong>{question}</strong>
      </p>
      <div className="row">
        <button type="button" className={look} aria-disabled={busy || undefined} onClick={onYes}>
          {yes}
        </button>
        <button type="button" className="btn second" onClick={() => setAsking(false)}>
          Keep it
        </button>
      </div>
    </div>
  );
}
