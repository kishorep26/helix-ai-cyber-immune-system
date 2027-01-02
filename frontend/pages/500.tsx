import { Page } from "@/components/Page";

export default function Broken() {
  return (
    <Page title="Something went wrong | Helix" description="Helix could not show this page.">
      <h1>Helix could not show this page</h1>
      <p className="lead">
        The fault is on this side, and says nothing about any site you checked. Opening the first
        page again usually helps.
      </p>
      <p className="after">
        <a className="btn" href="/">
          Start again
        </a>
      </p>
    </Page>
  );
}
