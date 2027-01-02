import {
  useEffect,
  useRef,
  useState,
  type CSSProperties,
  type FormEvent,
  type ReactNode,
  type Ref,
} from "react";

import { Refused, Result } from "@/components/Result";
import { useAbout } from "@/components/useAbout";
import { checkAddress, type About, type CheckAnswer } from "@/lib/api";
import { explain, inUtc, notAllowed, place, refusal, visible } from "@/lib/explain";

type State =
  | { at: "start" }
  | { at: "checking"; typed: string }
  | { at: "done"; typed: string; answer: CheckAnswer };

/** What is plainly not an address is said at once. Everything else is for the API to judge. */
export function problemWith(typed: string): string | null {
  if (!typed) {
    return "Type or paste an address first, for example the one in your browser's address bar.";
  }
  const scheme = /^([a-z][a-z0-9+.-]*):\/\//i.exec(typed)?.[1];
  if (scheme && !/^https?$/i.test(scheme)) {
    return "Helix can only check addresses that start with http:// or https://.";
  }
  if (/\s/.test(typed) || !URL.canParse(scheme ? typed : `https://${typed}`)) {
    return "That does not look like a web address. It should look like name.com or https://name.com/page.";
  }
  return null;
}

/** The address box and what comes back. `children` is the page below it, until the first check. */
export function CheckSite({ children }: { children: ReactNode }) {
  const [state, setState] = useState<State>({ at: "start" });
  const [problem, setProblem] = useState<string | null>(null);
  const about = useAbout() ?? null;
  const box = useRef<HTMLInputElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (state.at === "done") heading.current?.focus({ preventScroll: true });
  }, [state]);

  function say(text: string) {
    setProblem(text);
    box.current?.focus();
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (state.at === "checking") return;
    const typed = box.current?.value.trim() ?? "";
    const wrong = problemWith(typed);
    if (wrong) return say(wrong);
    setProblem(null);
    setState({ at: "checking", typed });
    const answer = await checkAddress(typed);
    if (!answer.ok && answer.problem.code === "bad_request") {
      setState({ at: "start" });
      return say(answer.problem.message || "Helix could not read that address.");
    }
    setState({ at: "done", typed, answer });
  }

  const region = place(about?.region ?? null);
  return (
    <>
      <form className="ask" onSubmit={submit} noValidate>
        <label className="label" htmlFor="address">
          Address of the site
        </label>
        <div className="line">
          <input
            className="field"
            id="address"
            ref={box}
            type="text"
            inputMode="url"
            autoComplete="url"
            autoCapitalize="off"
            spellCheck={false}
            maxLength={4096}
            placeholder="https://"
            aria-describedby="honest"
            aria-invalid={problem ? true : undefined}
            onChange={() => setProblem(null)}
          />
          <button className="btn" aria-disabled={state.at === "checking" || undefined}>
            Check this site
          </button>
        </div>
        <div className="note" id="honest">
          {problem ? (
            <p className="err" role="alert">
              {problem}
            </p>
          ) : (
            <p>
              Helix asks for the page once, and once more if that fails. It shows the same result
              again for a minute, and keeps a scrambled count of visits for two days.
              {region && ` It asks from ${region}.`}
            </p>
          )}
        </div>
      </form>
      <p className="sr" role="status">
        {state.at === "checking" && `Checking ${state.typed}`}
      </p>
      <noscript>
        <p className="lead">This page needs JavaScript to run a check.</p>
      </noscript>
      {state.at === "start" ? (
        children
      ) : (
        <div className="result">
          {state.at === "checking" ? (
            <Checking typed={state.typed} about={about} />
          ) : (
            <Answer {...state} canWatch={Boolean(about?.watching)} heading={heading} />
          )}
        </div>
      )}
    </>
  );
}

function Checking({ typed, about }: { typed: string; about: About | null }) {
  const sleepy = /\.onrender\.com(?:[:/?#]|$)/i.test(typed);
  const limit =
    about && (sleepy ? about.secondsInTotalForSleepingSites : about.secondsInTotal);
  return (
    <>
      <h2 className="verdict">Checking</h2>
      <p className="about-what">{visible(typed)}</p>
      <div
        className={limit ? "wait go" : "wait"}
        style={{ "--limit": `${limit ?? 0}s` } as CSSProperties}
        aria-hidden="true"
      >
        <i />
      </div>
      <p className="ends" aria-hidden="true">
        {limit && (
          <>
            <span>0 s</span>
            <span>Helix gives up at {limit} s</span>
          </>
        )}
      </p>
      <p className="measure after">
        Asking for the page, the way a browser would. If the first try fails, Helix waits{" "}
        {about ? `${about.secondsBeforeSecondTry} seconds` : "a moment"} and tries once more,
        because one bad moment is not an outage.
        {sleepy && " Free services on Render sleep when nobody visits, and can take a minute to wake."}
      </p>
    </>
  );
}

function Answer({
  typed,
  answer,
  canWatch,
  heading,
}: {
  typed: string;
  answer: CheckAnswer;
  canWatch: boolean;
  heading: Ref<HTMLHeadingElement>;
}) {
  if (answer.ok) {
    const { result, reused } = answer;
    return (
      <Result
        view={explain(result, typed)}
        reusedFrom={reused ? inUtc(result.checkedAt) : null}
        watchable={canWatch ? typed : null}
        heading={heading}
      />
    );
  }
  if (answer.problem.code === "address_not_allowed") {
    return (
      <Result
        view={notAllowed(answer.problem.message, typed)}
        reusedFrom={null}
        heading={heading}
      />
    );
  }
  return <Refused refusal={refusal(answer.problem)} heading={heading} />;
}
