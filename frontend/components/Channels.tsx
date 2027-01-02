import { useRef, useState, type FormEvent } from "react";

import { Trouble } from "@/components/Parts";
import { copy } from "@/components/SaveLink";
import type { Answer, ProblemCode } from "@/lib/api";
import type { Refusal } from "@/lib/explain";
import { SERVICE, watchRefusal } from "@/lib/watch-words";
import {
  KINDS,
  addChannel,
  confirmChannel,
  removeChannel,
  sendNewCode,
  type AddedChannel,
  type ChannelKind,
  type Watch,
} from "@/lib/watching";

const ABOUT: Record<ChannelKind, string> = {
  ntfy: "A free app for phone and computer. No account there either.",
  discord: "A message in a channel you choose.",
  slack: "A message in a channel you choose. You need to create a small Slack app first.",
};
const WEBHOOK: Record<Exclude<ChannelKind, "ntfy">, { where: string; starts: string }> = {
  discord: {
    where:
      "In Discord, open the settings of the channel, then Integrations, then Webhooks. Make a new one and copy its address.",
    starts: "https://discord.com/api/webhooks/",
  },
  slack: {
    where:
      "On api.slack.com, create an app for your workspace, switch on Incoming Webhooks, add one for the channel, and copy its address.",
    starts: "https://hooks.slack.com/services/",
  },
};

/** Where alerts should go. Helix sends a code there, and `onAdded` asks for it. */
export function ChannelForm({
  token,
  onAdded,
}: {
  token: string;
  onAdded: (added: AddedChannel) => void;
}) {
  const [kind, setKind] = useState<ChannelKind>("ntfy");
  const [asking, setAsking] = useState(false);
  const [trouble, setTrouble] = useState<Refusal | null>(null);
  const box = useRef<HTMLInputElement>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (asking) return;
    const webhook = box.current?.value.trim() ?? "";
    if (kind !== "ntfy" && !webhook) {
      box.current?.focus();
      return setTrouble({
        title: "Nothing to send to yet",
        what: `Paste the address of a ${SERVICE[kind]} webhook first.`,
        next: "",
      });
    }
    setAsking(true);
    setTrouble(null);
    const answer = await addChannel(token, kind, webhook);
    setAsking(false);
    if (answer.ok) return onAdded(answer.value);
    setTrouble(watchRefusal(answer.problem));
  }

  return (
    <form className="panel stack" onSubmit={submit} noValidate>
      <fieldset>
        <legend className="sr">Where alerts go</legend>
        {KINDS.map((each) => (
          <label className="choice" key={each}>
            <input
              type="radio"
              name="kind"
              value={each}
              checked={kind === each}
              onChange={() => {
                setKind(each);
                setTrouble(null);
              }}
            />
            <span>
              <b>{SERVICE[each]}</b>
              <span className="small quiet">{ABOUT[each]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {kind === "ntfy" ? (
        <p>Helix makes up a name to subscribe to, and shows it in the next step.</p>
      ) : (
        <div>
          <label className="label" htmlFor="webhook">
            Address of the {SERVICE[kind]} webhook
          </label>
          <input
            key={kind}
            className="field"
            id="webhook"
            ref={box}
            inputMode="url"
            autoCapitalize="off"
            autoComplete="off"
            spellCheck={false}
            placeholder={WEBHOOK[kind].starts}
            aria-describedby="webhook-note"
          />
          <p className="small quiet note" id="webhook-note">
            {WEBHOOK[kind].where} Helix keeps it encrypted and never shows it again.
          </p>
        </div>
      )}
      {trouble && <Trouble refusal={trouble} />}
      <div className="row">
        <button className="btn" aria-disabled={asking || undefined}>
          {asking ? "Sending" : "Send a test code"}
        </button>
      </div>
    </form>
  );
}

/** The proof that alerts reach the person who asked for them, and not a stranger. */
export function CodeForm({
  token,
  added: { channel, topic },
  onConfirmed,
  onGone,
}: {
  token: string;
  added: AddedChannel;
  onConfirmed: (watch: Watch) => void;
  /** The channel was removed. Null when it was gone before. */
  onGone: (watch: Watch | null) => void;
}) {
  const [asking, setAsking] = useState(false);
  const [trouble, setTrouble] = useState<Refusal | null>(null);
  const [said, setSaid] = useState("");
  const box = useRef<HTMLInputElement>(null);
  const name = useRef<HTMLElement>(null);
  const service = SERVICE[channel.kind];

  /** True when it worked. */
  async function run<T>(
    request: () => Promise<Answer<T>>,
    done: (value: T) => void,
    isDone: (code: ProblemCode) => boolean = () => false,
  ): Promise<boolean> {
    if (asking) return true;
    setAsking(true);
    setTrouble(null);
    setSaid("");
    const answer = await request();
    setAsking(false);
    if (answer.ok) done(answer.value);
    else if (isDone(answer.problem.code)) onGone(null);
    else setTrouble(watchRefusal(answer.problem));
    return answer.ok;
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const done = await run(
      () => confirmChannel(token, channel.id, box.current?.value ?? ""),
      onConfirmed,
    );
    if (!done) box.current?.focus();
  }

  return (
    <form className="panel stack" onSubmit={submit} noValidate>
      {topic && (
        <>
          <p>
            Install the ntfy app, press the plus sign, and subscribe to this name. Or open it in
            your browser: <a href={`https://ntfy.sh/${topic}`}>ntfy.sh/{topic}</a>
          </p>
          <code className="cmd" ref={name}>
            {topic}
          </code>
          <div className="row">
            <button
              type="button"
              className="btn second"
              onClick={async () => setSaid(await copy(topic, name))}
            >
              Copy the name
            </button>
          </div>
          <p className="small quiet">
            Anyone who knows this name can read the alerts, so do not share it. Helix shows it only
            now.
          </p>
        </>
      )}
      <p>
        Helix sent a code with six digits to {service}. Typing it here proves that alerts will reach
        you, and that nobody can send them to a stranger. It works for 15 minutes.
      </p>
      <div>
        <label className="label" htmlFor="code">
          Code
        </label>
        <input
          className="field code"
          id="code"
          ref={box}
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={12}
        />
      </div>
      {trouble && <Trouble refusal={trouble} />}
      <p role="status">{said}</p>
      <div className="row">
        <button className="btn" aria-disabled={asking || undefined}>
          Confirm
        </button>
        <button
          type="button"
          className="btn second"
          aria-disabled={asking || undefined}
          onClick={() =>
            run(
              () => sendNewCode(token, channel.id),
              () => setSaid("A new code is on its way. The old one no longer works."),
            )
          }
        >
          Send a new code
        </button>
        <button
          type="button"
          className="btn second"
          aria-disabled={asking || undefined}
          onClick={() =>
            run(
              () => removeChannel(token, channel.id),
              onGone,
              (code) => code === "no_such_channel",
            )
          }
        >
          Remove this channel
        </button>
      </div>
    </form>
  );
}
