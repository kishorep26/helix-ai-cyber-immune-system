import { Page } from "@/components/Page";

export default function NotFound() {
  return (
    <Page title="Page not found | Helix" description="This page does not exist.">
      <h1>There is no page here</h1>
      <p className="lead">The link may be old or mistyped.</p>
      <p className="after">
        <a className="btn" href="/">
          Check a site
        </a>
      </p>
    </Page>
  );
}
