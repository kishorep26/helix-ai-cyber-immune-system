import { useRef, useState, type FormEvent } from "react";

import { optOut } from "@/lib/api";
import { refusal } from "@/lib/explain";

interface Said {
  title: string;
  text: string;
}

/** Only the name, also when somebody pastes a whole address. */
export function hostOf(typed: string): string {
  const address = /^https?:\/\//i.test(typed) ? typed : `https://${typed}`;
  return URL.canParse(address) ? new URL(address).hostname : typed;
}

export function OptOut() {
  const box = useRef<HTMLInputElement>(null);
  const [asking, setAsking] = useState(false);
  const [said, setSaid] = useState<Said | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (asking) return;
    const typed = box.current?.value.trim() ?? "";
    if (!typed) {
      setSaid({ title: "Nothing to read yet.", text: "Type the name of your site first." });
      box.current?.focus();
      return;
    }
    setAsking(true);
    setSaid(null);
    const answer = await optOut(hostOf(typed));
    setAsking(false);
    if (answer.ok) {
      const { changed, message } = answer.value;
      setSaid({ title: changed ? "Done." : "Not done.", text: message });
      return;
    }
    const { code, message } = answer.problem;
    if (code === "address_not_allowed" || code === "bad_request") {
      setSaid({ title: "Helix cannot read a file there.", text: message });
      return;
    }
    const { title, what, next } = refusal(answer.problem);
    setSaid({ title: `${title}.`, text: `${what} ${next}` });
  }

  return (
    <form className="panel" onSubmit={submit} noValidate>
      <label className="label" htmlFor="host">
        Your site
      </label>
      <div className="row">
        <input
          className="field"
          id="host"
          ref={box}
          inputMode="url"
          autoCapitalize="off"
          autoComplete="off"
          spellCheck={false}
          placeholder="name.com"
        />
        <button className="btn" aria-disabled={asking || undefined}>
          {asking ? "Reading" : "Read my file"}
        </button>
      </div>
      <div className="answer" role="status">
        {said && (
          <p>
            <strong>{said.title}</strong> {said.text}
          </p>
        )}
      </div>
    </form>
  );
}
