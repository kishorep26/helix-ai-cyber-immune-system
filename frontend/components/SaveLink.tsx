import { useRef, useState, type RefObject } from "react";

/**
 * The private link, the one time it can be shown. It goes to the clipboard or into a file when
 * the visitor says so, and nowhere else.
 */
export function PrivateLink({ token, host }: { token: string; host: string }) {
  const link = `${location.origin}/manage#${token}`;
  const shown = useRef<HTMLElement>(null);
  const [said, setSaid] = useState("");
  return (
    <>
      <p>
        This link is the only way to change or delete the watch.{" "}
        <strong>If you lose it, nobody can recover it.</strong>
      </p>
      <code className="cmd" ref={shown}>
        {link}
      </code>
      <div className="row">
        <button type="button" className="btn second" onClick={async () => setSaid(await copy(link, shown))}>
          Copy the link
        </button>
        <button type="button" className="btn second" onClick={() => setSaid(download(link, host))}>
          Download it
        </button>
      </div>
      <p role="status">{said}</p>
    </>
  );
}

export function PublicLink({ publicId }: { publicId: string }) {
  const link = `${location.origin}/status/${publicId}`;
  const shown = useRef<HTMLElement>(null);
  const [said, setSaid] = useState("");
  return (
    <>
      <p>
        This second link is public. Share it with anyone who asks whether the site is up. It shows
        the name of the site, and nothing else of its address.
      </p>
      <code className="cmd" ref={shown}>
        {link}
      </code>
      <div className="row">
        <button type="button" className="btn second" onClick={async () => setSaid(await copy(link, shown))}>
          Copy the public link
        </button>
      </div>
      <p role="status">{said}</p>
    </>
  );
}

export async function copy(text: string, shown: RefObject<HTMLElement | null>): Promise<string> {
  try {
    await navigator.clipboard.writeText(text);
    return "Copied. Paste it somewhere you will find it again.";
  } catch {
    if (shown.current) getSelection()?.selectAllChildren(shown.current);
    return "Your browser did not allow copying. The text is selected: copy it yourself.";
  }
}

function download(link: string, host: string): string {
  const text = [
    `Private Helix link for ${host}`,
    link,
    "Anyone with this link can change or delete the watch. It cannot be recovered.",
    "",
  ].join("\n");
  const file = document.createElement("a");
  file.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
  file.download = "helix-link.txt";
  file.click();
  setTimeout(() => URL.revokeObjectURL(file.href), 1000);
  return "Saved as helix-link.txt.";
}
