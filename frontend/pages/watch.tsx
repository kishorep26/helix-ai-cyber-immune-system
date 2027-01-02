import { useEffect, useRef, useState, type FormEvent } from "react";

import { ChannelForm, CodeForm } from "@/components/Channels";
import { Page } from "@/components/Page";
import { Halt, Section, Trouble } from "@/components/Parts";
import { PrivateLink, PublicLink } from "@/components/SaveLink";
import { useAbout } from "@/components/useAbout";
import { problem as because, type About, type Problem } from "@/lib/api";
import { place } from "@/lib/explain";
import { SERVICE, watchRefusal } from "@/lib/watch-words";
import { startWatch, tokenIn, type AddedChannel, type Watch } from "@/lib/watching";

export default function WatchASite() {
  return (
    <Page
      title="Watch a site | Helix"
      description="Helix looks about every half hour and tells you when the site breaks."
      keepFragment
    >
      <noscript>
        <p className="lead">This page needs JavaScript.</p>
      </noscript>
      <Setup />
    </Page>
  );
}

/**
 * Nothing starts before the button is pressed: opening a link only fills in the address.
 * The API makes the private link together with the watch, so saving it comes before the alerts.
 */
function Setup() {
  const about = useAbout();
  const [full, setFull] = useState<Problem | null>(null);

  useEffect(() => {
    // Started here earlier, and loaded again. The private page goes on from there.
    const token = tokenIn(new URLSearchParams(location.hash.slice(1)).get("token") ?? "");
    if (token) location.replace(`/manage#${token}`);
  }, []);

  if (about === undefined) return <p role="status">Asking Helix.</p>;
  if (!about?.watching) {
    return (
      <Halt refusal={watchRefusal(because(about ? "watching_off" : "unavailable"))}>
        <a className="btn" href="/">
          Check a site
        </a>
      </Halt>
    );
  }
  if (full) {
    return (
      <Halt refusal={watchRefusal(full)}>
        <a className="btn" href="/about-checks#run">
          Run it yourself
        </a>
        <a className="btn second" href="/">
          Check a site once
        </a>
      </Halt>
    );
  }
  return <Steps about={about} onFull={setFull} />;
}

interface Started {
  token: string;
  watch: Watch;
}

function Steps({ about, onFull }: { about: About; onFull: (problem: Problem) => void }) {
  const [started, setStarted] = useState<Started | null>(null);
  const [saved, setSaved] = useState(false);
  const [added, setAdded] = useState<AddedChannel | null>(null);
  const [done, setDone] = useState(false);
  const step = !started ? 1 : !saved ? 2 : !added ? 3 : !done ? 4 : 5;

  function start(fresh: Started) {
    // A reload would lose the only copy. After the # it stays in this tab and is sent nowhere.
    history.replaceState(null, "", `#token=${fresh.token}`);
    setStarted(fresh);
  }

  const title = (number: number, text: string) => ({
    title: `${number}. ${text}`,
    later: step < number,
    reached: step === number && number > 1,
  });
  return (
    <div className="any">
      <h1>Watch a site</h1>
      <p className="lead">
        Helix looks about every half hour and sends you a message when the site breaks, when the
        cause changes, and when it works again. No account and no email.
      </p>
      <Section {...title(1, "The site")}>
        {started ? (
          <p>{started.watch.address}</p>
        ) : (
          <AddressForm about={about} onStarted={start} onFull={onFull} />
        )}
      </Section>
      <Section {...title(2, "Save your link")}>
        {step === 2 && started && (
          <div className="panel stack">
            <p>
              <strong>Helix is watching {started.watch.host} now.</strong>
            </p>
            <PrivateLink token={started.token} host={started.watch.host} />
            <PublicLink publicId={started.watch.publicId} />
            <p className="after">
              <button type="button" className="btn" onClick={() => setSaved(true)}>
                I have saved it, go on
              </button>
            </p>
          </div>
        )}
        {step > 2 && <p>Saved by you. Helix does not show it again.</p>}
      </Section>
      <Section {...title(3, "Where to tell you")}>
        {step === 3 && started && (
          <>
            <ChannelForm token={started.token} onAdded={setAdded} />
            <p>
              Or <a href={`/manage#${started.token}`}>do this later</a> on your private page. Until
              then you hear nothing when the site breaks.
            </p>
          </>
        )}
        {added && <p>{SERVICE[added.channel.kind]}</p>}
      </Section>
      <Section {...title(4, "The code we sent")}>
        {step === 4 && started && added && (
          <CodeForm
            token={started.token}
            added={added}
            onConfirmed={() => setDone(true)}
            onGone={() => setAdded(null)}
          />
        )}
        {done && <p>Confirmed</p>}
      </Section>
      {done && started && added && (
        <Section title="All set" reached>
          <p className="measure">
            Helix tells you through {SERVICE[added.channel.kind]} when {started.watch.host} breaks.
            It tells you about changes, so if the site is broken already, the next message comes
            when it works again or the cause changes.
          </p>
          <div className="row">
            <a className="btn" href={`/manage#${started.token}`}>
              Open your private page
            </a>
            <a className="btn second" href={`/status/${started.watch.publicId}`}>
              Open the public page
            </a>
          </div>
        </Section>
      )}
    </div>
  );
}

const TYPED_WRONG = ["bad_request", "address_not_allowed", "address_has_secret"];

function AddressForm({
  about,
  onStarted,
  onFull,
}: {
  about: About;
  onStarted: (started: Started) => void;
  onFull: (problem: Problem) => void;
}) {
  // This is only ever drawn in the browser, after the first answer of the API.
  const [given] = useState(() => new URLSearchParams(location.hash.slice(1)).get("site") ?? "");
  const [asking, setAsking] = useState(false);
  const [trouble, setTrouble] = useState<Problem | null>(null);
  const box = useRef<HTMLInputElement>(null);
  const region = place(about.region);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (asking) return;
    const typed = box.current?.value.trim() ?? "";
    if (!typed) {
      setTrouble({ ...because("bad_request"), message: "There is no address yet." });
      return box.current?.focus();
    }
    setTrouble(null);
    setAsking(true);
    const answer = await startWatch(typed);
    setAsking(false);
    if (answer.ok) return onStarted(answer.value);
    if (answer.problem.code === "watches_full") return onFull(answer.problem);
    setTrouble(answer.problem);
    if (TYPED_WRONG.includes(answer.problem.code)) box.current?.focus();
  }

  const lost = trouble?.code === "unavailable" || trouble?.code === "offline";
  return (
    <form className="panel stack" onSubmit={submit} noValidate>
      <div>
        <label className="label" htmlFor="site">
          Address to watch
        </label>
        <input
          className="field"
          id="site"
          ref={box}
          defaultValue={given}
          inputMode="url"
          autoCapitalize="off"
          autoComplete="url"
          spellCheck={false}
          maxLength={4096}
          aria-invalid={trouble && TYPED_WRONG.includes(trouble.code) ? true : undefined}
        />
      </div>
      <h3>Before you start</h3>
      <ul className="plain">
        <li>
          <strong>You get a private link, and nobody can recover it if you lose it.</strong> It is
          the only way to change or delete the watch.
        </li>
        <li>
          Helix looks about every half hour, from one place{region && `: ${region}`}. It can miss a
          short failure in between.
        </li>
        <li>
          The watch ends after 90 days, unless you renew it with your private link. Without a
          confirmed channel for alerts it can lose its place after 7 days, if all places are taken.
        </li>
        <li>
          Anyone with the public link sees the name of the site and how it is doing, but not the
          rest of the address.
        </li>
        <li>
          Helix keeps the address, the results for 90 days, the incidents for a year, and your alert
          channels in encrypted form. All of it goes when you delete the watch, or 30 days after it
          ends.
        </li>
      </ul>
      {trouble && <Trouble refusal={watchRefusal(trouble)} />}
      {lost && (
        <p className="measure">
          If only the answer got lost, a watch was started that nobody can open. It sends no
          messages, and it ends by itself.
        </p>
      )}
      <div className="row">
        <button className="btn" aria-disabled={asking || undefined}>
          {asking ? "Checking the address" : "Start watching"}
        </button>
      </div>
      <p role="status">
        {asking &&
          `Helix checks the site once before it starts. That can take ${about.secondsInTotal} seconds, or ${about.secondsInTotalForSleepingSites} on onrender.com.`}
      </p>
    </form>
  );
}
